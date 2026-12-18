"""Fase 1 — Mínimo autorizado DGII, preview/asignación y protección del contador."""
import threading
from concurrent.futures import ThreadPoolExecutor

from django.contrib import admin as django_admin
from django.core.exceptions import ValidationError
from django.db import connections
from django.test import RequestFactory, TestCase, TransactionTestCase
from rest_framework.test import APIClient

from empresas.models import Empresa
from users.models import Usuario

from .models import MovimientoSecuencial, Secuencial
from .services import (
    SecuencialAgotadoError,
    TipoECFBloqueadoError,
    obtener_proximo_encf,
)


def _crear_empresa(rnc="12345678901", razon_social="Empresa Fase 1 SRL"):
    return Empresa.objects.create(
        rnc=rnc,
        razon_social=razon_social,
        ambiente=Empresa.AMBIENTE_TEST,
        estado=Empresa.ESTADO_ACTIVA,
    )


def _crear_admin(empresa, email="admin.fase1@test.com"):
    return Usuario.objects.create_user(
        email=email,
        password="Test123456",
        nombre="Admin",
        apellido="Fase1",
        empresa=empresa,
        rol=Usuario.ROL_ADMIN_EMPRESA,
    )


class SecuencialMinimoModeloTest(TestCase):
    def setUp(self):
        self.empresa = _crear_empresa()

    def test_crear_con_minimo_500_normaliza_contador_a_499(self):
        secuencial = Secuencial.objects.create(
            empresa=self.empresa,
            tipo_ecf=31,
            minimo_asignado=500,
            maximo_asignado=1000,
        )

        self.assertEqual(secuencial.ultimo_numero, 499)
        self.assertEqual(secuencial.proximo_encf(), "E310000000500")

    def test_crear_con_minimo_1_conserva_contador_en_0(self):
        secuencial = Secuencial.objects.create(
            empresa=self.empresa,
            tipo_ecf=31,
            minimo_asignado=1,
            maximo_asignado=10,
        )

        self.assertEqual(secuencial.ultimo_numero, 0)
        self.assertEqual(secuencial.proximo_encf(), "E310000000001")

    def test_crear_con_contador_existente_sobre_minimo_no_retrocede(self):
        secuencial = Secuencial.objects.create(
            empresa=self.empresa,
            tipo_ecf=31,
            minimo_asignado=500,
            maximo_asignado=1000,
            ultimo_numero=600,
        )

        self.assertEqual(secuencial.ultimo_numero, 600)
        self.assertEqual(secuencial.proximo_encf(), "E310000000601")

    def test_clean_rechaza_contador_por_debajo_de_minimo_menos_uno(self):
        secuencial = Secuencial(
            empresa=self.empresa,
            tipo_ecf=31,
            minimo_asignado=500,
            maximo_asignado=1000,
            ultimo_numero=400,
        )

        with self.assertRaises(ValidationError) as ctx:
            secuencial.clean()
        self.assertIn("ultimo_numero", str(ctx.exception))

    def test_save_existente_rechaza_retroceso_del_contador(self):
        secuencial = Secuencial.objects.create(
            empresa=self.empresa,
            tipo_ecf=31,
            minimo_asignado=500,
            maximo_asignado=1000,
        )
        obtener_proximo_encf(self.empresa, 31)
        secuencial.refresh_from_db()
        self.assertEqual(secuencial.ultimo_numero, 500)

        secuencial.ultimo_numero = 499
        with self.assertRaises(ValidationError) as ctx:
            secuencial.save()
        self.assertIn("ultimo_numero", str(ctx.exception))

        secuencial.refresh_from_db()
        self.assertEqual(secuencial.ultimo_numero, 500)

    def test_save_existente_rechaza_cambio_de_empresa_y_tipo(self):
        otra_empresa = _crear_empresa(
            rnc="12345678902", razon_social="Otra Empresa Fase 1 SRL"
        )
        secuencial = Secuencial.objects.create(
            empresa=self.empresa,
            tipo_ecf=31,
            minimo_asignado=1,
            maximo_asignado=10,
        )

        secuencial.empresa = otra_empresa
        with self.assertRaises(ValidationError) as ctx:
            secuencial.save()
        self.assertIn("empresa", str(ctx.exception))

        secuencial.refresh_from_db()
        secuencial.tipo_ecf = 32
        with self.assertRaises(ValidationError) as ctx:
            secuencial.save()
        self.assertIn("tipo_ecf", str(ctx.exception))

        secuencial.refresh_from_db()
        self.assertEqual(secuencial.empresa_id, self.empresa.id)
        self.assertEqual(secuencial.tipo_ecf, 31)

    def test_modelo_rechaza_maximo_mayor_a_diez_digitos(self):
        secuencial = Secuencial(
            empresa=self.empresa,
            tipo_ecf=31,
            minimo_asignado=1,
            maximo_asignado=10_000_000_000,
        )

        with self.assertRaises(ValidationError) as ctx:
            secuencial.clean()
        self.assertIn("maximo_asignado", str(ctx.exception))

        with self.assertRaises(ValidationError):
            Secuencial.objects.create(
                empresa=self.empresa,
                tipo_ecf=31,
                minimo_asignado=1,
                maximo_asignado=10_000_000_000,
            )

    def test_preview_agotado_lanza_error(self):
        secuencial = Secuencial.objects.create(
            empresa=self.empresa,
            tipo_ecf=31,
            minimo_asignado=500,
            maximo_asignado=501,
        )
        obtener_proximo_encf(self.empresa, 31)
        obtener_proximo_encf(self.empresa, 31)
        secuencial.refresh_from_db()

        with self.assertRaises(SecuencialAgotadoError):
            secuencial.proximo_encf()

    def test_preview_bloqueado_lanza_error(self):
        secuencial = Secuencial.objects.create(
            empresa=self.empresa,
            tipo_ecf=31,
            minimo_asignado=1,
            maximo_asignado=10,
            bloqueado=True,
            motivo_bloqueo="Mantenimiento",
        )

        with self.assertRaises(TipoECFBloqueadoError):
            secuencial.proximo_encf()


class SecuencialMinimoServicioTest(TestCase):
    def setUp(self):
        self.empresa = _crear_empresa()

    def test_servicio_respeta_minimo_500_y_asigna_500(self):
        secuencial = Secuencial.objects.create(
            empresa=self.empresa,
            tipo_ecf=31,
            minimo_asignado=500,
            maximo_asignado=1000,
        )

        encf = obtener_proximo_encf(self.empresa, 31)

        self.assertEqual(encf, "E310000000500")
        secuencial.refresh_from_db()
        self.assertEqual(secuencial.ultimo_numero, 500)
        movimiento = MovimientoSecuencial.objects.get(secuencial=secuencial)
        self.assertEqual(movimiento.numero_asignado, 500)
        self.assertEqual(movimiento.encf_generado, "E310000000500")

    def test_preview_minimo_500_no_consume_numero(self):
        secuencial = Secuencial.objects.create(
            empresa=self.empresa,
            tipo_ecf=31,
            minimo_asignado=500,
            maximo_asignado=1000,
        )

        self.assertEqual(secuencial.proximo_encf(), "E310000000500")
        secuencial.refresh_from_db()
        self.assertEqual(secuencial.ultimo_numero, 499)
        self.assertEqual(MovimientoSecuencial.objects.count(), 0)

    def test_servicio_contador_historico_bajo_minimo_asigna_minimo(self):
        secuencial = Secuencial.objects.create(
            empresa=self.empresa,
            tipo_ecf=31,
            minimo_asignado=500,
            maximo_asignado=1000,
        )
        # Simula una fila histórica incoherente sin pasar por save().
        Secuencial.objects.filter(pk=secuencial.pk).update(ultimo_numero=0)
        secuencial.refresh_from_db()
        self.assertEqual(secuencial.ultimo_numero, 0)

        self.assertEqual(secuencial.proximo_encf(), "E310000000500")
        encf = obtener_proximo_encf(self.empresa, 31)

        self.assertEqual(encf, "E310000000500")
        secuencial.refresh_from_db()
        self.assertEqual(secuencial.ultimo_numero, 500)

    def test_servicio_contador_coincide_con_minimo_sigue_con_siguiente(self):
        secuencial = Secuencial.objects.create(
            empresa=self.empresa,
            tipo_ecf=31,
            minimo_asignado=500,
            maximo_asignado=1000,
        )

        primero = obtener_proximo_encf(self.empresa, 31)
        secuencial.refresh_from_db()
        self.assertEqual(primero, "E310000000500")
        self.assertEqual(secuencial.ultimo_numero, 500)
        self.assertEqual(secuencial.proximo_encf(), "E310000000501")

        segundo = obtener_proximo_encf(self.empresa, 31)
        self.assertEqual(segundo, "E310000000501")
        self.assertEqual(
            list(
                MovimientoSecuencial.objects.filter(secuencial=secuencial)
                .order_by("numero_asignado")
                .values_list("numero_asignado", flat=True)
            ),
            [500, 501],
        )

    def test_servicio_no_reutiliza_numero_ya_asignado(self):
        from .exceptions import SecuencialInconsistenteError

        secuencial = Secuencial.objects.create(
            empresa=self.empresa,
            tipo_ecf=31,
            minimo_asignado=1,
            maximo_asignado=10,
        )
        self.assertEqual(obtener_proximo_encf(self.empresa, 31), "E310000000001")

        # Simula manipulación externa del contador que intentaría reasignar el 1.
        Secuencial.objects.filter(pk=secuencial.pk).update(ultimo_numero=0)

        with self.assertRaises(SecuencialInconsistenteError):
            obtener_proximo_encf(self.empresa, 31)

        secuencial.refresh_from_db()
        self.assertEqual(secuencial.ultimo_numero, 0)
        self.assertEqual(
            MovimientoSecuencial.objects.filter(secuencial=secuencial).count(), 1
        )

    def test_servicio_respeta_ultimo_numero_y_agota_en_maximo(self):
        secuencial = Secuencial.objects.create(
            empresa=self.empresa,
            tipo_ecf=31,
            minimo_asignado=500,
            maximo_asignado=501,
        )

        self.assertEqual(obtener_proximo_encf(self.empresa, 31), "E310000000500")
        self.assertEqual(obtener_proximo_encf(self.empresa, 31), "E310000000501")
        with self.assertRaises(SecuencialAgotadoError):
            obtener_proximo_encf(self.empresa, 31)

        secuencial.refresh_from_db()
        self.assertEqual(secuencial.ultimo_numero, 501)
        self.assertEqual(
            MovimientoSecuencial.objects.filter(secuencial=secuencial).count(), 2
        )


class SecuencialAPIProteccionTest(TestCase):
    def setUp(self):
        self.empresa = _crear_empresa()
        self.admin = _crear_admin(self.empresa)
        self.client = APIClient()
        self.client.force_authenticate(user=self.admin)

    def _payload(self, **overrides):
        data = {
            "empresa": str(self.empresa.id),
            "tipo_ecf": 31,
            "minimo_asignado": 500,
            "maximo_asignado": 1000,
        }
        data.update(overrides)
        return data

    def test_api_crear_inicializa_en_499_y_preview_500(self):
        respuesta = self.client.post(
            "/api/v1/secuenciales/", self._payload(), format="json"
        )

        self.assertEqual(respuesta.status_code, 201, respuesta.data)
        self.assertEqual(respuesta.data["ultimo_numero"], 499)
        self.assertEqual(respuesta.data["proximo_encf"], "E310000000500")

        secuencial = Secuencial.objects.get(pk=respuesta.data["id"])
        self.assertEqual(secuencial.ultimo_numero, 499)
        self.assertEqual(secuencial.proximo_encf(), "E310000000500")

    def test_api_rechaza_enviar_ultimo_numero_al_crear(self):
        respuesta = self.client.post(
            "/api/v1/secuenciales/",
            self._payload(ultimo_numero=600),
            format="json",
        )

        self.assertEqual(respuesta.status_code, 400)
        self.assertIn("ultimo_numero", respuesta.data)
        self.assertEqual(Secuencial.objects.count(), 0)

    def test_api_preview_no_consume_numero(self):
        secuencial = Secuencial.objects.create(
            empresa=self.empresa,
            tipo_ecf=31,
            minimo_asignado=500,
            maximo_asignado=1000,
        )

        respuesta = self.client.get(
            f"/api/v1/secuenciales/{secuencial.id}/preview/"
        )

        self.assertEqual(respuesta.status_code, 200)
        self.assertEqual(respuesta.data["proximo_encf"], "E310000000500")
        secuencial.refresh_from_db()
        self.assertEqual(secuencial.ultimo_numero, 499)
        self.assertEqual(MovimientoSecuencial.objects.count(), 0)

    def test_api_rechaza_modificar_ultimo_numero(self):
        secuencial = Secuencial.objects.create(
            empresa=self.empresa,
            tipo_ecf=31,
            minimo_asignado=500,
            maximo_asignado=1000,
        )

        respuesta = self.client.patch(
            f"/api/v1/secuenciales/{secuencial.id}/",
            {"ultimo_numero": 600},
            format="json",
        )

        self.assertEqual(respuesta.status_code, 400)
        self.assertIn("ultimo_numero", respuesta.data)
        secuencial.refresh_from_db()
        self.assertEqual(secuencial.ultimo_numero, 499)

    def test_api_rechaza_modificar_empresa_tipo_y_rango_en_actualizacion(self):
        secuencial = Secuencial.objects.create(
            empresa=self.empresa,
            tipo_ecf=31,
            minimo_asignado=500,
            maximo_asignado=1000,
        )
        otra_empresa = _crear_empresa(
            rnc="12345678903", razon_social="Tercera Empresa Fase 1 SRL"
        )
        cambios = [
            ("empresa", str(otra_empresa.id)),
            ("tipo_ecf", 32),
            ("minimo_asignado", 300),
            ("maximo_asignado", 2000),
        ]

        for campo, valor in cambios:
            with self.subTest(campo=campo):
                respuesta = self.client.patch(
                    f"/api/v1/secuenciales/{secuencial.id}/",
                    {campo: valor},
                    format="json",
                )
                self.assertEqual(respuesta.status_code, 400)

        secuencial.refresh_from_db()
        self.assertEqual(secuencial.empresa_id, self.empresa.id)
        self.assertEqual(secuencial.tipo_ecf, 31)
        self.assertEqual(secuencial.minimo_asignado, 500)
        self.assertEqual(secuencial.maximo_asignado, 1000)

    def test_api_preview_agotado_responde_409_y_serializer_null(self):
        secuencial = Secuencial.objects.create(
            empresa=self.empresa,
            tipo_ecf=31,
            minimo_asignado=500,
            maximo_asignado=501,
        )
        obtener_proximo_encf(self.empresa, 31)
        obtener_proximo_encf(self.empresa, 31)

        preview = self.client.get(
            f"/api/v1/secuenciales/{secuencial.id}/preview/"
        )
        detalle = self.client.get(f"/api/v1/secuenciales/{secuencial.id}/")

        self.assertEqual(preview.status_code, 409)
        self.assertEqual(detalle.status_code, 200)
        self.assertIsNone(detalle.data["proximo_encf"])

    def test_api_preview_bloqueado_responde_409(self):
        secuencial = Secuencial.objects.create(
            empresa=self.empresa,
            tipo_ecf=31,
            minimo_asignado=500,
            maximo_asignado=1000,
            bloqueado=True,
            motivo_bloqueo="Mantenimiento",
        )

        respuesta = self.client.get(
            f"/api/v1/secuenciales/{secuencial.id}/preview/"
        )

        self.assertEqual(respuesta.status_code, 409)

    def test_api_no_permite_acceder_secuencia_de_otra_empresa(self):
        secuencial = Secuencial.objects.create(
            empresa=self.empresa,
            tipo_ecf=31,
            minimo_asignado=500,
            maximo_asignado=1000,
        )
        otra_empresa = _crear_empresa(
            rnc="12345678904", razon_social="Empresa Ajena Fase 1 SRL"
        )
        admin_ajeno = _crear_admin(
            otra_empresa, email="admin.ajeno.fase1@test.com"
        )
        self.client.force_authenticate(user=admin_ajeno)

        preview = self.client.get(
            f"/api/v1/secuenciales/{secuencial.id}/preview/"
        )
        patch = self.client.patch(
            f"/api/v1/secuenciales/{secuencial.id}/",
            {"motivo_bloqueo": "Intento ajeno"},
            format="json",
        )

        self.assertEqual(preview.status_code, 404)
        self.assertEqual(patch.status_code, 404)
        secuencial.refresh_from_db()
        self.assertEqual(secuencial.motivo_bloqueo, "")


class SecuencialAdminProteccionTest(TestCase):
    def setUp(self):
        self.empresa = _crear_empresa()
        self.secuencial = Secuencial.objects.create(
            empresa=self.empresa,
            tipo_ecf=31,
            minimo_asignado=500,
            maximo_asignado=1000,
        )
        self.admin_model = django_admin.site._registry[Secuencial]
        self.request = RequestFactory().get("/admin/sequences/secuencial/")
        self.request.user = Usuario.objects.create_superuser(
            email="superadmin.fase1@test.com",
            password="Test123456",
            nombre="Super",
            apellido="Admin",
        )

    def test_admin_en_edicion_bloquea_campos_operativos(self):
        readonly = self.admin_model.get_readonly_fields(
            self.request, obj=self.secuencial
        )

        for campo in (
            "empresa",
            "tipo_ecf",
            "ultimo_numero",
            "minimo_asignado",
            "maximo_asignado",
        ):
            self.assertIn(campo, readonly)

    def test_admin_en_alta_permite_configurar_secuencia_nueva(self):
        readonly = self.admin_model.get_readonly_fields(
            self.request, obj=None
        )

        for campo in (
            "empresa",
            "tipo_ecf",
            "ultimo_numero",
            "minimo_asignado",
            "maximo_asignado",
        ):
            self.assertNotIn(campo, readonly)


class SecuencialConcurrenciaTest(TransactionTestCase):
    reset_sequences = True

    def test_25_asignaciones_concurrentes_desde_minimo_500_sin_duplicados(self):
        empresa = _crear_empresa()
        Secuencial.objects.create(
            empresa=empresa,
            tipo_ecf=31,
            minimo_asignado=500,
            maximo_asignado=1000,
        )
        empresa_id = empresa.pk
        total = 25
        barrera = threading.Barrier(total)
        resultados = []
        errores = []
        candado = threading.Lock()

        def worker():
            try:
                barrera.wait(timeout=10)
                empresa_hilo = Empresa.objects.get(pk=empresa_id)
                encf = obtener_proximo_encf(empresa_hilo, 31)
                with candado:
                    resultados.append(encf)
            except Exception as exc:  # pragma: no cover - se reporta en assertion
                with candado:
                    errores.append(repr(exc))
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=total) as executor:
            futuros = [executor.submit(worker) for _ in range(total)]
            for futuro in futuros:
                futuro.result(timeout=30)

        self.assertEqual(errores, [])
        esperados = [f"E31{numero:010d}" for numero in range(500, 525)]
        self.assertEqual(sorted(resultados), esperados)

        secuencial = Secuencial.objects.get(empresa_id=empresa_id, tipo_ecf=31)
        self.assertEqual(secuencial.ultimo_numero, 524)
        numeros = list(
            MovimientoSecuencial.objects.filter(secuencial=secuencial)
            .order_by("numero_asignado")
            .values_list("numero_asignado", flat=True)
        )
        self.assertEqual(numeros, list(range(500, 525)))
        self.assertEqual(len(set(numeros)), total)
