"""Fase 2 — Conexión e idempotencia de POST /api/v1/secuencias/."""
import threading
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

from django.db import connections
from django.test import TestCase, TransactionTestCase
from django.utils import timezone
from rest_framework.test import APIClient

from empresas.models import Empresa
from subscriptions.models import Plan, Suscripcion
from users.models import Usuario

from .models import MovimientoSecuencial, Secuencial
from .services import obtener_proximo_encf


def _crear_empresa(*, rnc="12345678901", razon_social="Empresa Fase 2 SRL", onboarding_bloqueado=False):
    return Empresa.objects.create(
        rnc=rnc,
        razon_social=razon_social,
        ambiente=Empresa.AMBIENTE_TEST,
        estado=Empresa.ESTADO_ACTIVA,
        onboarding_bloqueado=onboarding_bloqueado,
    )


def _crear_plan(*, limite=1000):
    return Plan.objects.create(
        nombre=f"Plan {limite}",
        limite_comprobantes=limite,
        precio_mensual=Decimal("500.00"),
        ciclo_disponible=Plan.CICLO_MENSUAL,
    )


def _crear_suscripcion(empresa, plan):
    hoy = timezone.now().date()
    return Suscripcion.objects.create(
        empresa=empresa,
        plan=plan,
        ciclo=Suscripcion.CICLO_MENSUAL,
        fecha_inicio=hoy - timezone.timedelta(days=30),
        fecha_renovacion=hoy + timezone.timedelta(days=30),
    )


def _crear_usuario(empresa, *, rol, email, password="Test123456"):
    return Usuario.objects.create_user(
        email=email,
        password=password,
        nombre="Usuario",
        apellido="Fase2",
        empresa=empresa,
        rol=rol,
    )


def _payload(*, desde="E310000000001", hasta="E310000000050", extra=None):
    item = {"desde": desde, "hasta": hasta}
    if extra:
        item.update(extra)
    return {"secuencias": [item]}


class OnboardingFase2ApiTest(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.empresa = _crear_empresa()
        self.plan = _crear_plan(limite=1000)
        _crear_suscripcion(self.empresa, self.plan)
        self.admin = _crear_usuario(
            self.empresa,
            rol=Usuario.ROL_ADMIN_EMPRESA,
            email="admin.fase2@test.com",
        )

    def test_ruta_onboarding_conectada(self):
        self.client.force_authenticate(user=self.admin)
        response = self.client.post("/api/v1/secuencias/", _payload(), format="json")
        self.assertNotEqual(response.status_code, 404)

    def test_creacion_correcta_devuelve_201_y_normaliza_contador(self):
        self.client.force_authenticate(user=self.admin)
        payload = {
            "secuencias": [
                {"desde": "E310000000500", "hasta": "E310000001000"},
                {"desde": "E320000000001", "hasta": "E320000000050"},
            ]
        }

        response = self.client.post("/api/v1/secuencias/", payload, format="json")

        self.assertEqual(response.status_code, 201)
        self.assertEqual(Secuencial.objects.filter(empresa=self.empresa).count(), 2)
        sec31 = Secuencial.objects.get(empresa=self.empresa, tipo_ecf=31)
        sec32 = Secuencial.objects.get(empresa=self.empresa, tipo_ecf=32)
        self.assertEqual((sec31.minimo_asignado, sec31.maximo_asignado, sec31.ultimo_numero), (500, 1000, 499))
        self.assertEqual((sec32.minimo_asignado, sec32.maximo_asignado, sec32.ultimo_numero), (1, 50, 0))
        self.assertEqual(response.data["total_asignado"], 551)

    def test_repeticion_exacta_es_idempotente_y_no_toca_contador(self):
        self.client.force_authenticate(user=self.admin)
        payload = _payload(desde="E310000000500", hasta="E310000001000")

        r1 = self.client.post("/api/v1/secuencias/", payload, format="json")
        sec = Secuencial.objects.get(empresa=self.empresa, tipo_ecf=31)
        sec.ultimo_numero = 505
        sec.save(update_fields=["ultimo_numero", "actualizado_at"])
        movimientos_antes = MovimientoSecuencial.objects.count()

        r2 = self.client.post("/api/v1/secuencias/", payload, format="json")

        self.assertEqual(r1.status_code, 201)
        self.assertEqual(r2.status_code, 200)
        sec.refresh_from_db()
        self.assertEqual(sec.ultimo_numero, 505)
        self.assertEqual(Secuencial.objects.filter(empresa=self.empresa, tipo_ecf=31).count(), 1)
        self.assertEqual(MovimientoSecuencial.objects.count(), movimientos_antes)

    def test_repeticion_tras_avance_real_no_retrocede_ni_crea_movimientos(self):
        self.client.force_authenticate(user=self.admin)
        payload = _payload(desde="E310000000500", hasta="E310000001000")
        self.client.post("/api/v1/secuencias/", payload, format="json")

        encf1 = obtener_proximo_encf(self.empresa, 31)
        encf2 = obtener_proximo_encf(self.empresa, 31)
        self.assertEqual((encf1, encf2), ("E310000000500", "E310000000501"))
        movimientos_antes = MovimientoSecuencial.objects.count()

        response = self.client.post("/api/v1/secuencias/", payload, format="json")

        self.assertEqual(response.status_code, 200)
        sec = Secuencial.objects.get(empresa=self.empresa, tipo_ecf=31)
        self.assertEqual(sec.ultimo_numero, 501)
        self.assertEqual(MovimientoSecuencial.objects.count(), movimientos_antes)

    def test_conflicto_mismo_tipo_rango_distinto_devuelve_409_sin_mutacion(self):
        self.client.force_authenticate(user=self.admin)
        self.client.post("/api/v1/secuencias/", _payload(desde="E310000000001", hasta="E310000000050"), format="json")

        response = self.client.post(
            "/api/v1/secuencias/",
            _payload(desde="E310000000001", hasta="E310000000060"),
            format="json",
        )

        self.assertEqual(response.status_code, 409)
        sec = Secuencial.objects.get(empresa=self.empresa, tipo_ecf=31)
        self.assertEqual((sec.minimo_asignado, sec.maximo_asignado), (1, 50))

    def test_conflicto_no_deja_creaciones_parciales(self):
        self.client.force_authenticate(user=self.admin)
        Secuencial.objects.create(
            empresa=self.empresa, tipo_ecf=31, minimo_asignado=1, maximo_asignado=50
        )
        payload = {
            "secuencias": [
                {"desde": "E310000000001", "hasta": "E310000000060"},  # conflicto
                {"desde": "E320000000001", "hasta": "E320000000050"},  # nuevo
            ]
        }

        response = self.client.post("/api/v1/secuencias/", payload, format="json")

        self.assertEqual(response.status_code, 409)
        self.assertFalse(Secuencial.objects.filter(empresa=self.empresa, tipo_ecf=32).exists())
        sec31 = Secuencial.objects.get(empresa=self.empresa, tipo_ecf=31)
        self.assertEqual(sec31.maximo_asignado, 50)

    def test_empresa_otra_no_es_afectada_por_usuario_autenticado(self):
        otra = _crear_empresa(rnc="10987654321", razon_social="Otra Empresa SRL")
        _crear_suscripcion(otra, self.plan)
        Secuencial.objects.create(
            empresa=otra, tipo_ecf=31, minimo_asignado=1, maximo_asignado=50
        )

        self.client.force_authenticate(user=self.admin)  # admin de self.empresa
        response = self.client.post(
            "/api/v1/secuencias/",
            _payload(desde="E310000000001", hasta="E310000000050"),
            format="json",
        )

        self.assertIn(response.status_code, (200, 201))
        sec_otra = Secuencial.objects.get(empresa=otra, tipo_ecf=31)
        self.assertEqual((sec_otra.minimo_asignado, sec_otra.maximo_asignado, sec_otra.ultimo_numero), (1, 50, 0))
        self.assertTrue(Secuencial.objects.filter(empresa=self.empresa, tipo_ecf=31).exists())

    def test_usuario_jwt_sin_permisos_admin_recibe_403(self):
        usuario = _crear_usuario(
            self.empresa,
            rol=Usuario.ROL_USUARIO_EMPRESA,
            email="usuario.fase2@test.com",
        )
        self.client.force_authenticate(user=usuario)

        response = self.client.post("/api/v1/secuencias/", _payload(), format="json")

        self.assertEqual(response.status_code, 403)
        self.assertEqual(Secuencial.objects.filter(empresa=self.empresa).count(), 0)

    def test_tipo_ecf_invalido_devuelve_400(self):
        self.client.force_authenticate(user=self.admin)
        payload = {"secuencias": [{"desde": "E990000000001", "hasta": "E990000000050"}]}

        response = self.client.post("/api/v1/secuencias/", payload, format="json")

        self.assertEqual(response.status_code, 400)

    def test_rango_invalido_desde_mayor_hasta_devuelve_400(self):
        self.client.force_authenticate(user=self.admin)
        payload = {"secuencias": [{"desde": "E310000000050", "hasta": "E310000000001"}]}

        response = self.client.post("/api/v1/secuencias/", payload, format="json")

        self.assertEqual(response.status_code, 400)

    def test_actualizar_certificado_true_devuelve_400_controlado(self):
        self.client.force_authenticate(user=self.admin)
        payload = {
            "actualizar_certificado": True,
            "secuencias": [{"desde": "E310000000001", "hasta": "E310000000050"}],
        }

        response = self.client.post("/api/v1/secuencias/", payload, format="json")

        self.assertEqual(response.status_code, 400)
        self.assertIn("certificado", str(response.data).lower())
        self.assertEqual(Secuencial.objects.filter(empresa=self.empresa).count(), 0)

    def test_certificado_contradictorio_con_flag_false_devuelve_400(self):
        self.client.force_authenticate(user=self.admin)
        payload = {
            "actualizar_certificado": False,
            "pin_texto_plano": "1234",
            "secuencias": [{"desde": "E310000000001", "hasta": "E310000000050"}],
        }

        response = self.client.post("/api/v1/secuencias/", payload, format="json")

        self.assertEqual(response.status_code, 400)
        self.assertEqual(Secuencial.objects.filter(empresa=self.empresa).count(), 0)

    def test_onboarding_bloqueado_devuelve_403(self):
        self.empresa.onboarding_bloqueado = True
        self.empresa.save(update_fields=["onboarding_bloqueado"])
        self.client.force_authenticate(user=self.admin)

        response = self.client.post("/api/v1/secuencias/", _payload(), format="json")

        self.assertEqual(response.status_code, 403)

    def test_sin_suscripcion_activa_devuelve_403(self):
        Suscripcion.objects.filter(empresa=self.empresa).delete()
        self.client.force_authenticate(user=self.admin)

        response = self.client.post("/api/v1/secuencias/", _payload(), format="json")

        self.assertEqual(response.status_code, 403)

    def test_volumen_excede_plan_devuelve_403(self):
        self.client.force_authenticate(user=self.admin)
        payload = {"secuencias": [{"desde": "E310000000001", "hasta": "E310000010000"}]}

        response = self.client.post("/api/v1/secuencias/", payload, format="json")

        self.assertEqual(response.status_code, 403)

    def test_regresion_ruta_secuenciales_listado_sigue_funcionando(self):
        Secuencial.objects.create(empresa=self.empresa, tipo_ecf=31, minimo_asignado=1, maximo_asignado=10)
        self.client.force_authenticate(user=self.admin)

        response = self.client.get("/api/v1/secuenciales/")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data["results"]) if isinstance(response.data, dict) and "results" in response.data else len(response.data), 1)

    def test_compatibilidad_fase1_creacion_por_onboarding_respeta_minimo(self):
        self.client.force_authenticate(user=self.admin)
        payload = {"secuencias": [{"desde": "E310000000500", "hasta": "E310000001000"}]}

        response = self.client.post("/api/v1/secuencias/", payload, format="json")

        self.assertEqual(response.status_code, 201)
        sec = Secuencial.objects.get(empresa=self.empresa, tipo_ecf=31)
        self.assertEqual(sec.ultimo_numero, 499)
        self.assertEqual(sec.siguiente_numero_disponible(), 500)


class OnboardingFase2ConcurrenciaTest(TransactionTestCase):
    def setUp(self):
        self.empresa = _crear_empresa(rnc="13100000001", razon_social="Empresa Concurrente SRL")
        self.plan = _crear_plan(limite=5000)
        _crear_suscripcion(self.empresa, self.plan)
        self.admin = _crear_usuario(
            self.empresa,
            rol=Usuario.ROL_ADMIN_EMPRESA,
            email="admin.concurrente@test.com",
        )
        self.payload = {
            "secuencias": [
                {"desde": "E310000000001", "hasta": "E310000000100"},
                {"desde": "E320000000001", "hasta": "E320000000100"},
            ]
        }

    def _post_onboarding(self, barrier):
        try:
            client = APIClient()
            client.force_authenticate(user=self.admin)
            barrier.wait(timeout=10)
            response = client.post("/api/v1/secuencias/", self.payload, format="json")
            return response.status_code
        finally:
            connections.close_all()

    def test_solicitudes_concurrentes_no_duplican_y_responden_controlado(self):
        workers = 5
        barrier = threading.Barrier(workers)

        with ThreadPoolExecutor(max_workers=workers) as executor:
            futures = [executor.submit(self._post_onboarding, barrier) for _ in range(workers)]
            statuses = [f.result(timeout=30) for f in futures]

        self.assertTrue(all(s in (200, 201) for s in statuses), statuses)
        self.assertEqual(statuses.count(201), 1)
        self.assertEqual(statuses.count(200), workers - 1)
        self.assertEqual(Secuencial.objects.filter(empresa=self.empresa, tipo_ecf=31).count(), 1)
        self.assertEqual(Secuencial.objects.filter(empresa=self.empresa, tipo_ecf=32).count(), 1)
        sec31 = Secuencial.objects.get(empresa=self.empresa, tipo_ecf=31)
        sec32 = Secuencial.objects.get(empresa=self.empresa, tipo_ecf=32)
        self.assertEqual(sec31.ultimo_numero, 0)
        self.assertEqual(sec32.ultimo_numero, 0)
