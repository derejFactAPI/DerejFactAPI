from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
import time

from django.core.exceptions import ValidationError
from django.db import close_old_connections, connection, transaction
from django.test import TestCase, TransactionTestCase
from django.utils import timezone

from comprobantes.models import Comprobante
from empresas.models import Empresa
from .models import PaqueteComprobantes, Plan, Suscripcion
from .serializers import SuscripcionSerializer
from .services import (
    CuotaAgotadaError,
    IntegridadSuscripcionError,
    ReversionNoPermitidaError,
    SuscripcionNoActivaError,
    TipoECFNoPermitidoError,
    consumir_cuota,
    obtener_resumen_cuota,
    obtener_suscripcion_activa,
    revertir_consumo_cuota,
    seleccionar_paquetes_disponibles,
    validar_suscripcion_activa,
)


class PlanModelTest(TestCase):
    def test_crear_plan_minimo(self):
        plan = Plan.objects.create(
            nombre="Plan Básico",
            limite_comprobantes=500,
            precio_mensual=Decimal("500.00"),
            ciclo_disponible=Plan.CICLO_MENSUAL,
        )
        self.assertEqual(plan.nombre, "Plan Básico")
        self.assertEqual(plan.limite_comprobantes, 500)
        self.assertTrue(plan.activo)

    def test_plan_mensual_sin_precio_error(self):
        plan = Plan(
            nombre="Plan Sin Precio",
            limite_comprobantes=100,
            ciclo_disponible=Plan.CICLO_MENSUAL,
            precio_mensual=None,
        )
        with self.assertRaises(ValidationError) as ctx:
            plan.clean()
        self.assertIn("precio_mensual", str(ctx.exception))

    def test_plan_anual_sin_precio_error(self):
        plan = Plan(
            nombre="Plan Sin Precio Anual",
            limite_comprobantes=100,
            ciclo_disponible=Plan.CICLO_ANUAL,
            precio_anual=None,
        )
        with self.assertRaises(ValidationError) as ctx:
            plan.clean()
        self.assertIn("precio_anual", str(ctx.exception))

    def test_plan_ambos_sin_precios_error(self):
        plan = Plan(
            nombre="Plan Sin Precios",
            limite_comprobantes=100,
            ciclo_disponible=Plan.CICLO_AMBOS,
        )
        with self.assertRaises(ValidationError):
            plan.clean()

    def test_plan_tipos_ecf_permitidos_invalido(self):
        plan = Plan(
            nombre="Plan Tipos Invalidos",
            limite_comprobantes=100,
            precio_mensual=Decimal("500.00"),
            ciclo_disponible=Plan.CICLO_MENSUAL,
            tipos_ecf_permitidos=["31"],
        )
        with self.assertRaises(ValidationError) as ctx:
            plan.clean()
        self.assertIn("tipos_ecf_permitidos", str(ctx.exception))


class SuscripcionModelTest(TestCase):
    def setUp(self):
        self.empresa = Empresa.objects.create(
            rnc="12345678901",
            razon_social="Empresa Test",
            ambiente=Empresa.AMBIENTE_TEST,
            estado=Empresa.ESTADO_ACTIVA,
        )
        self.plan = Plan.objects.create(
            nombre="Plan Básico",
            limite_comprobantes=500,
            precio_mensual=Decimal("500.00"),
            ciclo_disponible=Plan.CICLO_MENSUAL,
            dias_gracia=5,
        )

    def test_suscripcion_activa(self):
        suscripcion = Suscripcion.objects.create(
            empresa=self.empresa,
            plan=self.plan,
            ciclo=Suscripcion.CICLO_MENSUAL,
            fecha_inicio=timezone.now().date() - timedelta(days=10),
            fecha_renovacion=timezone.now().date() + timedelta(days=20),
        )
        self.assertTrue(suscripcion.esta_activa)

    def test_suscripcion_vencida_sin_gracia(self):
        self.plan.dias_gracia = 0
        self.plan.save()
        suscripcion = Suscripcion.objects.create(
            empresa=self.empresa,
            plan=self.plan,
            ciclo=Suscripcion.CICLO_MENSUAL,
            fecha_inicio=timezone.now().date() - timedelta(days=60),
            fecha_renovacion=timezone.now().date() - timedelta(days=1),
        )
        self.assertFalse(suscripcion.esta_activa)

    def test_suscripcion_en_gracia(self):
        suscripcion = Suscripcion.objects.create(
            empresa=self.empresa,
            plan=self.plan,
            ciclo=Suscripcion.CICLO_MENSUAL,
            fecha_inicio=timezone.now().date() - timedelta(days=30),
            fecha_renovacion=timezone.now().date() - timedelta(days=2),
        )
        self.assertTrue(suscripcion.esta_activa)

    def test_suscripcion_fuera_gracia(self):
        suscripcion = Suscripcion.objects.create(
            empresa=self.empresa,
            plan=self.plan,
            ciclo=Suscripcion.CICLO_MENSUAL,
            fecha_inicio=timezone.now().date() - timedelta(days=30),
            fecha_renovacion=timezone.now().date() - timedelta(days=10),
        )
        self.assertFalse(suscripcion.esta_activa)

    def test_suscripcion_cancelada_no_activa(self):
        suscripcion = Suscripcion.objects.create(
            empresa=self.empresa,
            plan=self.plan,
            ciclo=Suscripcion.CICLO_MENSUAL,
            fecha_inicio=timezone.now().date(),
            fecha_renovacion=timezone.now().date() + timedelta(days=30),
            estado=Suscripcion.ESTADO_CANCELADA,
        )
        self.assertFalse(suscripcion.esta_activa)

    def test_suscripcion_serializer_incluye_fecha_corte_y_valida_fechas(self):
        hoy = timezone.now().date()
        serializer = SuscripcionSerializer(data={
            "empresa": str(self.empresa.id),
            "plan": str(self.plan.id),
            "ciclo": Suscripcion.CICLO_MENSUAL,
            "estado": Suscripcion.ESTADO_ACTIVA,
            "fecha_inicio": str(hoy),
            "fecha_renovacion": str(hoy + timedelta(days=30)),
            "fecha_corte": 15,
        })
        self.assertTrue(serializer.is_valid(), serializer.errors)
        instancia = serializer.save()
        self.assertEqual(instancia.fecha_corte, 15)
        self.assertIn("fecha_corte", SuscripcionSerializer(instancia).data)

        bad = SuscripcionSerializer(data={
            "empresa": str(self.empresa.id),
            "plan": str(self.plan.id),
            "ciclo": Suscripcion.CICLO_MENSUAL,
            "estado": Suscripcion.ESTADO_ACTIVA,
            "fecha_inicio": str(hoy),
            "fecha_renovacion": str(hoy - timedelta(days=1)),
            "fecha_corte": 0,
        })
        self.assertFalse(bad.is_valid())


class PaqueteComprobantesTest(TestCase):
    def setUp(self):
        self.empresa = Empresa.objects.create(
            rnc="12345678901",
            razon_social="Empresa Test",
            ambiente=Empresa.AMBIENTE_TEST,
            estado=Empresa.ESTADO_ACTIVA,
        )
        self.plan = Plan.objects.create(
            nombre="Plan Básico",
            limite_comprobantes=500,
            precio_mensual=Decimal("500.00"),
            ciclo_disponible=Plan.CICLO_MENSUAL,
        )

    def test_crear_paquete(self):
        paquete = PaqueteComprobantes.objects.create(
            empresa=self.empresa,
            plan=self.plan,
            total_comprobantes=100,
        )
        self.assertEqual(paquete.comprobantes_restantes, 100)
        self.assertTrue(paquete.disponible)
        self.assertEqual(paquete.estado, PaqueteComprobantes.ESTADO_ACTIVO)

    def test_consumir_comprobante_exitoso(self):
        paquete = PaqueteComprobantes.objects.create(
            empresa=self.empresa,
            plan=self.plan,
            total_comprobantes=10,
        )
        with transaction.atomic():
            p = PaqueteComprobantes.objects.select_for_update().get(pk=paquete.pk)
            self.assertTrue(p.consumir_comprobante())
        p.refresh_from_db()
        self.assertEqual(p.comprobantes_usados, 1)
        self.assertEqual(p.comprobantes_restantes, 9)
        self.assertEqual(p.estado, PaqueteComprobantes.ESTADO_ACTIVO)

    def test_consumir_comprobante_agota_paquete(self):
        paquete = PaqueteComprobantes.objects.create(
            empresa=self.empresa,
            plan=self.plan,
            total_comprobantes=1,
        )
        with transaction.atomic():
            p = PaqueteComprobantes.objects.select_for_update().get(pk=paquete.pk)
            self.assertTrue(p.consumir_comprobante())
        p.refresh_from_db()
        self.assertEqual(p.estado, PaqueteComprobantes.ESTADO_AGOTADO)
        self.assertFalse(p.disponible)
        self.assertFalse(p.consumir_comprobante())

    def test_consumir_comprobante_paquete_agotado_false(self):
        paquete = PaqueteComprobantes.objects.create(
            empresa=self.empresa,
            plan=self.plan,
            total_comprobantes=0,
            estado=PaqueteComprobantes.ESTADO_AGOTADO,
        )
        self.assertFalse(paquete.disponible)
        with transaction.atomic():
            p = PaqueteComprobantes.objects.select_for_update().get(pk=paquete.pk)
            self.assertFalse(p.consumir_comprobante())

    def test_revertir_consumo_restaura_paquete(self):
        paquete = PaqueteComprobantes.objects.create(
            empresa=self.empresa,
            plan=self.plan,
            total_comprobantes=1,
        )
        with transaction.atomic():
            p = PaqueteComprobantes.objects.select_for_update().get(pk=paquete.pk)
            p.consumir_comprobante()
        with transaction.atomic():
            p = PaqueteComprobantes.objects.select_for_update().get(pk=paquete.pk)
            self.assertTrue(p.revertir_consumo())
        p.refresh_from_db()
        self.assertEqual(p.comprobantes_usados, 0)
        self.assertEqual(p.estado, PaqueteComprobantes.ESTADO_ACTIVO)

    def test_revertir_consumo_sin_consumo_previo(self):
        paquete = PaqueteComprobantes.objects.create(
            empresa=self.empresa,
            plan=self.plan,
            total_comprobantes=10,
        )
        with transaction.atomic():
            p = PaqueteComprobantes.objects.select_for_update().get(pk=paquete.pk)
            self.assertFalse(p.revertir_consumo())
        p.refresh_from_db()
        self.assertEqual(p.comprobantes_usados, 0)

    def test_paquete_clean_excede_plan_error(self):
        paquete = PaqueteComprobantes(
            empresa=self.empresa,
            plan=self.plan,
            total_comprobantes=999999,
        )
        with self.assertRaises(ValidationError) as ctx:
            paquete.clean()
        self.assertIn("total_comprobantes", str(ctx.exception))

    def test_paquete_integridad_usados_superan_total_y_empresa_suscripcion(self):
        otra_empresa = Empresa.objects.create(
            rnc="98765432101",
            razon_social="Otra Empresa",
            ambiente=Empresa.AMBIENTE_TEST,
            estado=Empresa.ESTADO_ACTIVA,
        )
        hoy = timezone.now().date()
        suscripcion_otra = Suscripcion.objects.create(
            empresa=otra_empresa,
            plan=self.plan,
            ciclo=Suscripcion.CICLO_MENSUAL,
            fecha_inicio=hoy,
            fecha_renovacion=hoy + timedelta(days=30),
        )

        with self.assertRaises(ValidationError):
            PaqueteComprobantes.objects.create(
                empresa=self.empresa,
                plan=self.plan,
                total_comprobantes=10,
                comprobantes_usados=11,
            )

        with self.assertRaises(ValidationError):
            PaqueteComprobantes.objects.create(
                empresa=self.empresa,
                suscripcion=suscripcion_otra,
                plan=self.plan,
                total_comprobantes=10,
            )

    def test_paquete_fifo_ordering(self):
        p1 = PaqueteComprobantes.objects.create(
            empresa=self.empresa, plan=self.plan, total_comprobantes=10,
        )
        p2 = PaqueteComprobantes.objects.create(
            empresa=self.empresa, plan=self.plan, total_comprobantes=20,
        )
        paquetes = list(PaqueteComprobantes.objects.all())
        self.assertEqual(paquetes[0].pk, p1.pk)
        self.assertEqual(paquetes[1].pk, p2.pk)

    def test_paquete_vencido_no_disponible(self):
        paquete = PaqueteComprobantes.objects.create(
            empresa=self.empresa,
            plan=self.plan,
            total_comprobantes=10,
            fecha_vencimiento=timezone.now() - timedelta(days=1),
            estado=PaqueteComprobantes.ESTADO_ACTIVO,
        )
        self.assertFalse(paquete.disponible)

    def test_paquete_cancelado_no_disponible(self):
        paquete = PaqueteComprobantes.objects.create(
            empresa=self.empresa,
            plan=self.plan,
            total_comprobantes=10,
            estado=PaqueteComprobantes.ESTADO_CANCELADO,
        )
        self.assertFalse(paquete.disponible)

    def test_paquete_disponible_considera_vigencia_de_suscripcion(self):
        hoy = timezone.now().date()
        suscripcion_cancelada = Suscripcion.objects.create(
            empresa=self.empresa,
            plan=self.plan,
            ciclo=Suscripcion.CICLO_MENSUAL,
            estado=Suscripcion.ESTADO_CANCELADA,
            fecha_inicio=hoy,
            fecha_renovacion=hoy + timedelta(days=30),
        )
        paquete = PaqueteComprobantes.objects.create(
            empresa=self.empresa,
            suscripcion=suscripcion_cancelada,
            plan=self.plan,
            total_comprobantes=10,
            fecha_vencimiento=None,
        )
        self.assertFalse(paquete.disponible)


class SubscriptionServicesTest(TestCase):
    def setUp(self):
        self.empresa = Empresa.objects.create(
            rnc="131793916",
            razon_social="Empresa Servicios SRL",
            ambiente=Empresa.AMBIENTE_TEST,
            estado=Empresa.ESTADO_ACTIVA,
            activa=True,
        )
        self.otra_empresa = Empresa.objects.create(
            rnc="131793999",
            razon_social="Otra Empresa SRL",
            ambiente=Empresa.AMBIENTE_TEST,
            estado=Empresa.ESTADO_ACTIVA,
            activa=True,
        )
        self.plan = Plan.objects.create(
            nombre="Plan Pro",
            limite_comprobantes=100,
            precio_mensual=Decimal("1500.00"),
            ciclo_disponible=Plan.CICLO_MENSUAL,
            dias_gracia=3,
            tipos_ecf_permitidos=[31, 32],
        )
        hoy = timezone.now().date()
        self.suscripcion = Suscripcion.objects.create(
            empresa=self.empresa,
            plan=self.plan,
            ciclo=Suscripcion.CICLO_MENSUAL,
            estado=Suscripcion.ESTADO_ACTIVA,
            fecha_inicio=hoy - timedelta(days=5),
            fecha_renovacion=hoy + timedelta(days=25),
        )

    def test_suscripcion_activa_y_vigente(self):
        activa = obtener_suscripcion_activa(self.empresa)
        self.assertIsNotNone(activa)
        self.assertEqual(activa.pk, self.suscripcion.pk)
        validada = validar_suscripcion_activa(self.empresa, tipo_ecf=31)
        self.assertEqual(validada.pk, self.suscripcion.pk)

        with self.assertRaises(TipoECFNoPermitidoError):
            validar_suscripcion_activa(self.empresa, tipo_ecf=41)

    def test_suscripcion_vencida_no_permite_consumo(self):
        self.suscripcion.fecha_renovacion = timezone.now().date() - timedelta(days=10)
        self.suscripcion.save()

        PaqueteComprobantes.objects.create(
            empresa=self.empresa,
            plan=self.plan,
            total_comprobantes=10,
            fecha_vencimiento=None,
        )

        self.assertIsNone(obtener_suscripcion_activa(self.empresa))
        with self.assertRaises(SuscripcionNoActivaError):
            consumir_cuota(self.empresa)

    def test_suscripcion_cancelada_no_permite_consumo(self):
        self.suscripcion.estado = Suscripcion.ESTADO_CANCELADA
        self.suscripcion.save()

        PaqueteComprobantes.objects.create(
            empresa=self.empresa,
            suscripcion=self.suscripcion,
            plan=self.plan,
            total_comprobantes=10,
            fecha_vencimiento=timezone.now() + timedelta(days=20),
        )

        self.assertIsNone(obtener_suscripcion_activa(self.empresa))
        with self.assertRaises(SuscripcionNoActivaError):
            consumir_cuota(self.empresa)

    def test_seleccion_fifo_entre_paquetes_validos_y_exclusion_vencidos(self):
        paquete_vencido = PaqueteComprobantes.objects.create(
            empresa=self.empresa,
            suscripcion=self.suscripcion,
            plan=self.plan,
            total_comprobantes=10,
            fecha_vencimiento=timezone.now() - timedelta(days=5),
        )
        time.sleep(0.01)
        paquete_1 = PaqueteComprobantes.objects.create(
            empresa=self.empresa,
            suscripcion=self.suscripcion,
            plan=self.plan,
            total_comprobantes=2,
            fecha_vencimiento=timezone.now() + timedelta(days=10),
        )
        time.sleep(0.01)
        paquete_2 = PaqueteComprobantes.objects.create(
            empresa=self.empresa,
            suscripcion=self.suscripcion,
            plan=self.plan,
            total_comprobantes=5,
            origen=PaqueteComprobantes.ORIGEN_ADICIONAL,
            fecha_vencimiento=None,
        )

        disponibles = seleccionar_paquetes_disponibles(self.empresa)
        self.assertEqual([p.pk for p in disponibles], [paquete_1.pk, paquete_2.pk])

        # Consume 2 del paquete_1 (salta el vencido y lo marca VENCIDO)
        usado_1 = consumir_cuota(self.empresa)
        usado_2 = consumir_cuota(self.empresa)
        self.assertEqual(usado_1.pk, paquete_1.pk)
        self.assertEqual(usado_2.pk, paquete_1.pk)

        paquete_vencido.refresh_from_db()
        paquete_1.refresh_from_db()
        self.assertEqual(paquete_vencido.estado, PaqueteComprobantes.ESTADO_VENCIDO)
        self.assertEqual(paquete_1.estado, PaqueteComprobantes.ESTADO_AGOTADO)
        self.assertEqual(paquete_1.comprobantes_usados, 2)

        # El 3er consumo pasa automáticamente al paquete_2 en orden FIFO
        usado_3 = consumir_cuota(self.empresa)
        self.assertEqual(usado_3.pk, paquete_2.pk)
        paquete_2.refresh_from_db()
        self.assertEqual(paquete_2.comprobantes_usados, 1)

        resumen = obtener_resumen_cuota(self.empresa)
        self.assertTrue(resumen["suscripcion_activa"])
        self.assertEqual(resumen["paquetes_disponibles"], 1)
        self.assertEqual(resumen["comprobantes_disponibles"], 4)

    def test_consumo_con_comprobante_evita_duplicados(self):
        paquete = PaqueteComprobantes.objects.create(
            empresa=self.empresa,
            suscripcion=self.suscripcion,
            plan=self.plan,
            total_comprobantes=5,
        )
        comp = Comprobante.objects.create(
            empresa=self.empresa,
            tipo_ecf=31,
            rnc_emisor=self.empresa.rnc,
            monto_total=Decimal("100.00"),
        )

        p_primero = consumir_cuota(self.empresa, comprobante=comp, tipo_ecf=31)
        p_segundo = consumir_cuota(self.empresa, comprobante=comp, tipo_ecf=31)
        self.assertEqual(p_primero.pk, paquete.pk)
        self.assertEqual(p_segundo.pk, paquete.pk)

        paquete.refresh_from_db()
        comp.refresh_from_db()
        self.assertEqual(paquete.comprobantes_usados, 1)
        self.assertEqual(comp.paquete_id, paquete.pk)

    def test_reversion_idempotente_antes_de_encf_y_bloqueo_con_encf(self):
        paquete = PaqueteComprobantes.objects.create(
            empresa=self.empresa,
            suscripcion=self.suscripcion,
            plan=self.plan,
            total_comprobantes=1,
        )
        comp = Comprobante.objects.create(
            empresa=self.empresa,
            tipo_ecf=32,
            rnc_emisor=self.empresa.rnc,
            monto_total=Decimal("100.00"),
        )

        consumir_cuota(self.empresa, comprobante=comp, tipo_ecf=32)
        paquete.refresh_from_db()
        self.assertEqual(paquete.estado, PaqueteComprobantes.ESTADO_AGOTADO)
        self.assertEqual(paquete.comprobantes_usados, 1)

        # Primera reversión (sin e-NCF) devuelve la cuota y desvincula paquete
        self.assertTrue(revertir_consumo_cuota(comp))
        paquete.refresh_from_db()
        comp.refresh_from_db()
        self.assertEqual(paquete.comprobantes_usados, 0)
        self.assertEqual(paquete.estado, PaqueteComprobantes.ESTADO_ACTIVO)
        self.assertIsNone(comp.paquete_id)

        # Segunda reversión repetida es idempotente: no devuelve otra unidad
        self.assertFalse(revertir_consumo_cuota(comp))
        paquete.refresh_from_db()
        self.assertEqual(paquete.comprobantes_usados, 0)

        # Si ya tiene e-NCF asignado, NO revierte cuota
        consumir_cuota(self.empresa, comprobante=comp, tipo_ecf=32)
        comp.refresh_from_db()
        comp.encf = "E320000000001"
        comp.save(update_fields=["encf"])

        with self.assertRaises(ReversionNoPermitidaError):
            revertir_consumo_cuota(comp)
        paquete.refresh_from_db()
        self.assertEqual(paquete.comprobantes_usados, 1)
        self.assertEqual(paquete.estado, PaqueteComprobantes.ESTADO_AGOTADO)

    def test_limites_consumo_y_integridad_empresa_comprobante(self):
        PaqueteComprobantes.objects.create(
            empresa=self.empresa,
            suscripcion=self.suscripcion,
            plan=self.plan,
            total_comprobantes=1,
        )
        consumir_cuota(self.empresa)
        with self.assertRaises(CuotaAgotadaError):
            consumir_cuota(self.empresa)

        comp_otra = Comprobante.objects.create(
            empresa=self.otra_empresa,
            tipo_ecf=32,
            rnc_emisor=self.otra_empresa.rnc,
            monto_total=Decimal("100.00"),
        )
        with self.assertRaises(IntegridadSuscripcionError):
            consumir_cuota(self.empresa, comprobante=comp_otra)


class SubscriptionConcurrencyTest(TransactionTestCase):
    def test_consumo_concurrente_no_excede_limite_paquete(self):
        if connection.vendor == "sqlite":
            # En SQLite en memoria los hilos comparten bloqueo de escritura distinto al row lock de PostgreSQL;
            # aun así verificamos que el UPDATE condicional atómico del modelo nunca supera total_comprobantes.
            pass

        empresa = Empresa.objects.create(
            rnc="131793918",
            razon_social="Empresa Concurrencia SRL",
            ambiente=Empresa.AMBIENTE_TEST,
            estado=Empresa.ESTADO_ACTIVA,
            activa=True,
        )
        plan = Plan.objects.create(
            nombre="Plan Concurrencia",
            limite_comprobantes=10,
            precio_mensual=Decimal("500.00"),
            ciclo_disponible=Plan.CICLO_MENSUAL,
        )
        hoy = timezone.now().date()
        suscripcion = Suscripcion.objects.create(
            empresa=empresa,
            plan=plan,
            ciclo=Suscripcion.CICLO_MENSUAL,
            estado=Suscripcion.ESTADO_ACTIVA,
            fecha_inicio=hoy,
            fecha_renovacion=hoy + timedelta(days=30),
        )
        paquete = PaqueteComprobantes.objects.create(
            empresa=empresa,
            suscripcion=suscripcion,
            plan=plan,
            total_comprobantes=3,
        )

        def worker(_):
            close_old_connections()
            try:
                p = PaqueteComprobantes.objects.get(pk=paquete.pk)
                return p.consumir_comprobante()
            except Exception:
                return False
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=6) as executor:
            resultados = list(executor.map(worker, range(6)))

        paquete.refresh_from_db()
        self.assertGreaterEqual(paquete.comprobantes_usados, 1)
        self.assertLessEqual(paquete.comprobantes_usados, 3)
        self.assertEqual(sum(1 for r in resultados if r), paquete.comprobantes_usados)
