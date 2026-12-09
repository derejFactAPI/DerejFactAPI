from django.core.exceptions import ValidationError
from django.db import DatabaseError, transaction
from django.test import TestCase
from unittest.mock import MagicMock, patch

from .models import Comprobante


class TestEstadoDGIIMachine(TestCase):
    """Transiciones de estado_dgii — lógica pura sin DB."""

    def _validar(self, desde, hasta, debe_funcionar=True):
        try:
            transiciones = Comprobante.TRANSICIONES_ESTADO_DGII
            permitidas = transiciones.get(desde, set())
            if hasta not in permitidas:
                raise ValidationError("invalida")
            return True
        except ValidationError:
            if debe_funcionar:
                raise
            return False

    def test_sin_enviar_a_enviado(self):
        assert self._validar("SIN_ENVIAR", "ENVIADO")

    def test_sin_enviar_a_incierto(self):
        assert self._validar("SIN_ENVIAR", "INCIERTO")

    def test_sin_enviar_a_error_red(self):
        assert self._validar("SIN_ENVIAR", "ERROR_RED")

    def test_sin_enviar_a_contingencia(self):
        assert self._validar("SIN_ENVIAR", "CONTINGENCIA")

    def test_enviado_a_en_proceso(self):
        assert self._validar("ENVIADO", "EN_PROCESO")

    def test_enviado_a_aceptado(self):
        assert self._validar("ENVIADO", "ACEPTADO")

    def test_enviado_a_aceptado_condicional(self):
        assert self._validar("ENVIADO", "ACEPTADO_CONDICIONAL")

    def test_enviado_a_rechazado(self):
        assert self._validar("ENVIADO", "RECHAZADO")

    def test_enviado_a_error_red(self):
        assert self._validar("ENVIADO", "ERROR_RED")

    def test_enviado_a_incierto(self):
        assert self._validar("ENVIADO", "INCIERTO")

    def test_en_proceso_a_aceptado(self):
        assert self._validar("EN_PROCESO", "ACEPTADO")

    def test_en_proceso_a_aceptado_condicional(self):
        assert self._validar("EN_PROCESO", "ACEPTADO_CONDICIONAL")

    def test_en_proceso_a_rechazado(self):
        assert self._validar("EN_PROCESO", "RECHAZADO")

    def test_incierto_a_enviado(self):
        # Solo lo usa aplicar_resultado_dgii tras una consulta que confirma que el
        # e-NCF existe en DGII. emitir_ecf() nunca reenvía desde INCIERTO.
        assert self._validar("INCIERTO", "ENVIADO")

    def test_incierto_a_error_red(self):
        assert self._validar("INCIERTO", "ERROR_RED")

    def test_error_red_a_enviado(self):
        assert self._validar("ERROR_RED", "ENVIADO")

    def test_error_red_a_incierto(self):
        assert self._validar("ERROR_RED", "INCIERTO")

    def test_error_red_a_contingencia(self):
        assert self._validar("ERROR_RED", "CONTINGENCIA")

    def test_contingencia_a_enviado(self):
        assert self._validar("CONTINGENCIA", "ENVIADO")

    def test_contingencia_a_incierto(self):
        assert self._validar("CONTINGENCIA", "INCIERTO")

    def test_rechazado_a_enviado(self):
        assert self._validar("RECHAZADO", "ENVIADO")

    def test_aceptado_es_terminal(self):
        transiciones = Comprobante.TRANSICIONES_ESTADO_DGII
        assert transiciones.get("ACEPTADO") == set()

    def test_aceptado_condicional_es_terminal(self):
        transiciones = Comprobante.TRANSICIONES_ESTADO_DGII
        assert transiciones.get("ACEPTADO_CONDICIONAL") == set()

    def test_transiciones_prohibidas_dgii(self):
        assert not self._validar("ACEPTADO", "RECHAZADO", debe_funcionar=False)
        assert not self._validar("ACEPTADO", "ENVIADO", debe_funcionar=False)
        assert not self._validar("ACEPTADO_CONDICIONAL", "RECHAZADO", debe_funcionar=False)

        assert not self._validar("SIN_ENVIAR", "ACEPTADO", debe_funcionar=False)
        assert not self._validar("SIN_ENVIAR", "RECHAZADO", debe_funcionar=False)
        assert not self._validar("SIN_ENVIAR", "EN_PROCESO", debe_funcionar=False)

        assert not self._validar("INCIERTO", "ACEPTADO", debe_funcionar=False)
        assert not self._validar("INCIERTO", "RECHAZADO", debe_funcionar=False)
        assert not self._validar("INCIERTO", "CONTINGENCIA", debe_funcionar=False)

    def test_transiciones_estado_emitido_no_puede_ir_a_anulado(self):
        transiciones = Comprobante.TRANSICIONES_PERMITIDAS
        assert "ANULADO" not in transiciones.get("EMITIDO")
        assert "ANULADO" not in transiciones.get("ACEPTADO")


class TestEstadoDGIIMachineSave(TestCase):
    """Validación real a través de save() — requiere DB."""

    def setUp(self):
        from empresas.models import Empresa
        self.empresa = Empresa.objects.create(
            rnc="999999999",
            razon_social="Test SA",
            ambiente="testecf",
            correo="test@test.com",
        )

    def _crear_comprobante(self, **kwargs):
        valores = dict(
            empresa=self.empresa,
            tipo_ecf=32,
            rnc_emisor=self.empresa.rnc,
            monto_total=1000,
            estado=Comprobante.ESTADO_BORRADOR,
            estado_dgii=Comprobante.ESTADO_DGII_SIN_ENVIAR,
        )
        valores.update(kwargs)
        return Comprobante.objects.create(**valores)

    def test_crear_con_sin_enviar_por_defecto(self):
        c = self._crear_comprobante()
        assert c.estado_dgii == Comprobante.ESTADO_DGII_SIN_ENVIAR

    def test_mutar_a_enviado_ok(self):
        c = self._crear_comprobante()
        c.estado_dgii = Comprobante.ESTADO_DGII_ENVIADO
        c.estado = Comprobante.ESTADO_EMITIDO
        c.save()
        assert c.estado_dgii == Comprobante.ESTADO_DGII_ENVIADO

    def test_emitido_ok(self):
        c = self._crear_comprobante()
        c.estado = Comprobante.ESTADO_EMITIDO
        c.estado_dgii = Comprobante.ESTADO_DGII_ENVIADO
        c.save()
        assert c.estado == Comprobante.ESTADO_EMITIDO

    def test_saltar_directo_a_aceptado_rechazado(self):
        c = self._crear_comprobante()
        c.estado = Comprobante.ESTADO_EMITIDO
        c.estado_dgii = Comprobante.ESTADO_DGII_ENVIADO
        c.save()
        c.estado_dgii = Comprobante.ESTADO_DGII_ACEPTADO
        c.save()
        assert c.estado_dgii == "ACEPTADO"

    def test_transicion_invalida_lanza_error(self):
        c = self._crear_comprobante()
        c.estado = Comprobante.ESTADO_EMITIDO
        c.estado_dgii = Comprobante.ESTADO_DGII_ENVIADO
        c.save()
        c.estado_dgii = Comprobante.ESTADO_DGII_ACEPTADO
        c.save()
        c.estado_dgii = Comprobante.ESTADO_DGII_RECHAZADO
        with self.assertRaises(ValidationError):
            c.save()

    def test_aceptado_terminal_no_permite_mas_cambios(self):
        c = self._crear_comprobante()
        c.estado = Comprobante.ESTADO_EMITIDO
        c.estado_dgii = Comprobante.ESTADO_DGII_ENVIADO
        c.save()
        c.estado_dgii = Comprobante.ESTADO_DGII_ACEPTADO
        c.save()
        for destino in [Comprobante.ESTADO_DGII_RECHAZADO,
                        Comprobante.ESTADO_DGII_CONTINGENCIA,
                        Comprobante.ESTADO_DGII_INCIERTO,
                        Comprobante.ESTADO_DGII_EN_PROCESO,
                        Comprobante.ESTADO_DGII_ERROR_RED]:
            c.estado_dgii = destino
            with self.assertRaises(ValidationError):
                c.save()


class TestAplicarResultadoDGIITablaCompleta(TestCase):
    """
    Prueba exhaustiva de la tabla completa de derivación de estados y aplicar_resultado_dgii.
    """

    def setUp(self):
        from empresas.models import Empresa
        self.empresa = Empresa.objects.create(
            rnc="131793916",
            razon_social="Tabla DGII Test SRL",
            ambiente="testecf",
            correo="tabla@test.com",
        )

    def _crear(self, estado="BORRADOR", estado_dgii="SIN_ENVIAR", encf="E320000000001"):
        return Comprobante.objects.create(
            empresa=self.empresa,
            tipo_ecf=32,
            encf=encf,
            rnc_emisor=self.empresa.rnc,
            monto_total=1000,
            monto_gravado=0,
            monto_exento=1000,
            monto_itbis=0,
            estado=estado,
            estado_dgii=estado_dgii,
        )

    def test_fila_1_post_devuelve_track_id(self):
        from comprobantes.services import aplicar_resultado_dgii
        c = self._crear(estado="BORRADOR", estado_dgii="SIN_ENVIAR")
        c = aplicar_resultado_dgii(c, {"estado_dgii": "ENVIADO", "track_id": "TRK-001"})
        self.assertEqual(c.estado_dgii, "ENVIADO")
        self.assertEqual(c.estado, "EMITIDO")
        self.assertEqual(c.track_id_dgii, "TRK-001")

    def test_fila_2_timeout_o_corte_en_post(self):
        from comprobantes.services import aplicar_resultado_dgii
        c = self._crear(estado="BORRADOR", estado_dgii="SIN_ENVIAR")
        c = aplicar_resultado_dgii(c, {"estado_dgii": "INCIERTO", "error": "ReadTimeout"})
        self.assertEqual(c.estado_dgii, "INCIERTO")
        self.assertEqual(c.estado, "EMITIDO")
        self.assertEqual(c.ultimo_error, "ReadTimeout")

    def test_fila_3_consulta_rnc_encf_no_existe(self):
        from comprobantes.services import aplicar_resultado_dgii
        c = self._crear(estado="EMITIDO", estado_dgii="INCIERTO")
        c = aplicar_resultado_dgii(c, {"estado_dgii": "ERROR_RED", "error": "e-NCF no encontrado en DGII"})
        self.assertEqual(c.estado_dgii, "ERROR_RED")
        self.assertEqual(c.estado, "EMITIDO")

    def test_fila_4_consulta_rnc_encf_existe(self):
        from comprobantes.services import aplicar_resultado_dgii
        c = self._crear(estado="EMITIDO", estado_dgii="INCIERTO")
        c = aplicar_resultado_dgii(c, {"estado_dgii": "ENVIADO", "track_id": "TRK-CONSULTADO-999"})
        self.assertEqual(c.estado_dgii, "ENVIADO")
        self.assertEqual(c.estado, "EMITIDO")
        self.assertEqual(c.track_id_dgii, "TRK-CONSULTADO-999")

    def test_fila_5_en_proceso(self):
        from comprobantes.services import aplicar_resultado_dgii
        c = self._crear(estado="EMITIDO", estado_dgii="ENVIADO")
        c = aplicar_resultado_dgii(c, "EN_PROCESO")
        self.assertEqual(c.estado_dgii, "EN_PROCESO")
        self.assertEqual(c.estado, "EMITIDO")

    def test_fila_6_aceptado(self):
        from comprobantes.services import aplicar_resultado_dgii
        c = self._crear(estado="EMITIDO", estado_dgii="ENVIADO")
        c = aplicar_resultado_dgii(c, "ACEPTADO")
        self.assertEqual(c.estado_dgii, "ACEPTADO")
        self.assertEqual(c.estado, "ACEPTADO")

    def test_fila_7_aceptado_condicional_persiste_mensajes(self):
        from comprobantes.services import aplicar_resultado_dgii
        c = self._crear(estado="EMITIDO", estado_dgii="EN_PROCESO")
        mensajes = [{"codigo": "100", "valor": "RNC con advertencia pero aceptado"}]
        c = aplicar_resultado_dgii(c, {"estado_dgii": "ACEPTADO_CONDICIONAL", "mensajes": mensajes})
        self.assertEqual(c.estado_dgii, "ACEPTADO_CONDICIONAL")
        self.assertEqual(c.estado, "ACEPTADO")
        self.assertEqual(c.mensajes_dgii, mensajes)

    def test_fila_8_rechazado_persiste_mensajes(self):
        from comprobantes.services import aplicar_resultado_dgii
        c = self._crear(estado="EMITIDO", estado_dgii="ENVIADO")
        mensajes = [{"codigo": "205", "valor": "Secuencia no pertenece al emisor"}]
        c = aplicar_resultado_dgii(c, {"estado_dgii": "RECHAZADO", "mensajes": mensajes})
        self.assertEqual(c.estado_dgii, "RECHAZADO")
        self.assertEqual(c.estado, "RECHAZADO")
        self.assertEqual(c.mensajes_dgii, mensajes)

    def test_fila_9_contingencia_dgii_no_disponible(self):
        from comprobantes.services import aplicar_resultado_dgii
        c = self._crear(estado="BORRADOR", estado_dgii="SIN_ENVIAR")
        c = aplicar_resultado_dgii(c, "CONTINGENCIA")
        self.assertEqual(c.estado_dgii, "CONTINGENCIA")
        self.assertEqual(c.estado, "CONTINGENCIA")

    def test_fila_10_error_previo_al_envio(self):
        from comprobantes.services import aplicar_resultado_dgii
        c = self._crear(estado="BORRADOR", estado_dgii="SIN_ENVIAR")
        c = aplicar_resultado_dgii(c, {"estado_dgii": "SIN_ENVIAR", "estado": "ERROR", "error": "Schema XSD inválido"})
        self.assertEqual(c.estado_dgii, "SIN_ENVIAR")
        self.assertEqual(c.estado, "ERROR")
        self.assertEqual(c.ultimo_error, "Schema XSD inválido")

    def test_idempotencia_aplicar_resultado_dgii(self):
        from comprobantes.services import aplicar_resultado_dgii
        c = self._crear(estado="EMITIDO", estado_dgii="ENVIADO")
        c = aplicar_resultado_dgii(c, "ACEPTADO")
        # Segunda llamada con ACEPTADO no debe lanzar error ni cambiar estado
        c2 = aplicar_resultado_dgii(c, "ACEPTADO")
        self.assertEqual(c2.estado, "ACEPTADO")
        self.assertEqual(c2.estado_dgii, "ACEPTADO")

    def test_transicion_prohibida_lanza_validation_error(self):
        from comprobantes.services import aplicar_resultado_dgii
        c = self._crear(estado="ACEPTADO", estado_dgii="ACEPTADO")
        with self.assertRaises(ValidationError):
            aplicar_resultado_dgii(c, "RECHAZADO")
        with self.assertRaises(ValidationError):
            aplicar_resultado_dgii(c, "ENVIADO")



class TestReintentarEndpoint(TestCase):
    """El reintento debe usar un estado_dgii válido dentro de la máquina nueva."""

    def setUp(self):
        from empresas.models import Empresa
        from api_keys.models import ApiKey
        from users.models import Usuario
        from rest_framework.test import APIClient

        self.superadmin = Usuario.objects.create_superuser(
            email="admin_reintento@test.com",
            password="AdminPassword123",
            nombre="Admin",
            apellido="Test",
        )
        self.empresa = Empresa.objects.create(
            rnc="131793916",
            razon_social="Empresa Reintento SRL",
            ambiente="testecf",
            correo="reintento@test.com",
        )
        _, self.token = ApiKey.crear(
            empresa=self.empresa,
            nombre="POS Reintento",
            creado_por=self.superadmin,
            scopes=["comprobantes:reintentar", "comprobantes:consultar"],
            allowed_ips=[],
        )
        self.client = APIClient()
        self.client.credentials(HTTP_AUTHORIZATION=f"Api-Key {self.token}")

    def test_reintentar_desde_contingencia_no_marca_enviado_antes_de_preparar(self):
        from unittest.mock import MagicMock

        c = Comprobante.objects.create(
            empresa=self.empresa,
            tipo_ecf=32,
            rnc_emisor=self.empresa.rnc,
            monto_total=1000,
            monto_gravado=0,
            monto_exento=1000,
            monto_itbis=0,
            estado=Comprobante.ESTADO_CONTINGENCIA,
            estado_dgii=Comprobante.ESTADO_DGII_CONTINGENCIA,
        )

        with patch("comprobantes.views.reintentar_envio_ecf.delay") as delay:
            delay.return_value = MagicMock(id="task-123")
            resp = self.client.post(f"/api/v1/comprobantes/{c.id}/reintentar/")

        self.assertEqual(resp.status_code, 202)
        c.refresh_from_db()
        # El reintento ya no adelanta ENVIADO: la tarea lo marca recién después de
        # preparar el XML. Si la preparación falla, el comprobante sigue reintentable.
        self.assertEqual(c.estado_dgii, Comprobante.ESTADO_DGII_CONTINGENCIA)
        self.assertEqual(c.celery_task_id, "task-123")

    def test_no_reintenta_desde_incierto(self):
        c = Comprobante.objects.create(
            empresa=self.empresa,
            tipo_ecf=31,
            rnc_emisor=self.empresa.rnc,
            monto_total=1180,
            estado=Comprobante.ESTADO_EMITIDO,
            estado_dgii=Comprobante.ESTADO_DGII_INCIERTO,
        )

        with patch("comprobantes.views.reintentar_envio_ecf.delay") as delay:
            resp = self.client.post(f"/api/v1/comprobantes/{c.id}/reintentar/")

        self.assertEqual(resp.status_code, 400)
        delay.assert_not_called()
        c.refresh_from_db()
        self.assertEqual(c.estado_dgii, Comprobante.ESTADO_DGII_INCIERTO)

    def test_puede_reintentarse_excluye_incierto(self):
        c_incierto = Comprobante(
            empresa=self.empresa,
            tipo_ecf=31,
            rnc_emisor=self.empresa.rnc,
            monto_total=1180,
            estado=Comprobante.ESTADO_CONTINGENCIA,
            estado_dgii=Comprobante.ESTADO_DGII_INCIERTO,
        )
        c_contingencia = Comprobante(
            empresa=self.empresa,
            tipo_ecf=31,
            rnc_emisor=self.empresa.rnc,
            monto_total=1180,
            estado=Comprobante.ESTADO_CONTINGENCIA,
            estado_dgii=Comprobante.ESTADO_DGII_CONTINGENCIA,
        )

        self.assertFalse(c_incierto.puede_reintentarse)
        self.assertTrue(c_contingencia.puede_reintentarse)


class TestInmutabilidadComprobantes(TestCase):
    """Pruebas de inmutabilidad real tanto a nivel de modelo como de API (409 Conflict)."""

    def setUp(self):
        from empresas.models import Empresa
        from api_keys.models import ApiKey
        from users.models import Usuario
        from rest_framework.test import APIClient

        self.superadmin = Usuario.objects.create_superuser(
            email="admin_inmutabilidad@test.com",
            password="AdminPassword123",
            nombre="Admin",
            apellido="Test",
        )
        self.empresa = Empresa.objects.create(
            rnc="131793916",
            razon_social="Empresa Inmutable SRL",
            ambiente="testecf",
            correo="inmutable@test.com",
        )
        self.api_key, self.token = ApiKey.crear(
            empresa=self.empresa,
            nombre="POS Key",
            creado_por=self.superadmin,
            scopes=[
                "comprobantes:crear",
                "comprobantes:consultar",
                "comprobantes:modificar",
                "comprobantes:eliminar",
            ],
            allowed_ips=[],
        )
        self.client = APIClient()
        self.client.credentials(HTTP_AUTHORIZATION=f"Api-Key {self.token}")

    def _crear_comprobante(self, estado, estado_dgii="ENVIADO"):
        return Comprobante.objects.create(
            empresa=self.empresa,
            tipo_ecf=32,
            rnc_emisor=self.empresa.rnc,
            monto_total=1000,
            monto_gravado=0,
            monto_exento=1000,
            monto_itbis=0,
            estado=estado,
            estado_dgii=estado_dgii,
        )

    def test_modelo_inmutabilidad_emitido_bloquea_cambio_datos_fiscales(self):
        c = self._crear_comprobante(Comprobante.ESTADO_EMITIDO)
        c.monto_total = 2500
        with self.assertRaises(ValidationError):
            c.save()

    def test_modelo_inmutabilidad_rechazado_bloquea_cambio_datos_fiscales(self):
        c = self._crear_comprobante(Comprobante.ESTADO_RECHAZADO, estado_dgii=Comprobante.ESTADO_DGII_RECHAZADO)
        c.monto_total = 2500
        with self.assertRaises(ValidationError):
            c.save()

    def test_modelo_inmutabilidad_permite_transicion_legitima_estado(self):
        c = self._crear_comprobante(Comprobante.ESTADO_EMITIDO, estado_dgii=Comprobante.ESTADO_DGII_ENVIADO)
        c.estado = Comprobante.ESTADO_CONTINGENCIA
        c.save()
        c.refresh_from_db()
        self.assertEqual(c.estado, Comprobante.ESTADO_CONTINGENCIA)

    def test_modelo_inmutabilidad_bloquea_delete(self):
        for estado in [
            Comprobante.ESTADO_EMITIDO,
            Comprobante.ESTADO_ACEPTADO,
            Comprobante.ESTADO_RECHAZADO,
            Comprobante.ESTADO_ANULADO,
        ]:
            c = self._crear_comprobante(estado)
            with self.assertRaises(ValidationError):
                c.delete()

    def test_trigger_postgres_bloquea_update_que_evade_save(self):
        """`.update()` no llama a save(): el blindaje debe estar en la base."""
        c = self._crear_comprobante(Comprobante.ESTADO_EMITIDO)
        with self.assertRaises(DatabaseError):
            with transaction.atomic():
                Comprobante.objects.filter(pk=c.pk).update(monto_total=2500)
        c.refresh_from_db()
        self.assertEqual(c.monto_total, 1000)

    def test_trigger_postgres_bloquea_delete_que_evade_modelo(self):
        c = self._crear_comprobante(Comprobante.ESTADO_EMITIDO)
        with self.assertRaises(DatabaseError):
            with transaction.atomic():
                Comprobante.objects.filter(pk=c.pk).delete()
        self.assertTrue(Comprobante.objects.filter(pk=c.pk).exists())

    def test_api_put_patch_delete_responden_409_en_estados_inmutables(self):
        for estado in [
            Comprobante.ESTADO_EMITIDO,
            Comprobante.ESTADO_ACEPTADO,
            Comprobante.ESTADO_RECHAZADO,
            Comprobante.ESTADO_ANULADO,
        ]:
            c = self._crear_comprobante(estado)
            url = f"/api/v1/comprobantes/{c.id}/"

            put_resp = self.client.put(url, {"monto_total": 500}, format="json")
            self.assertEqual(
                put_resp.status_code,
                409,
                f"PUT en estado {estado} esperaba 409, obtuvo {put_resp.status_code}",
            )

            patch_resp = self.client.patch(url, {"monto_total": 500}, format="json")
            self.assertEqual(
                patch_resp.status_code,
                409,
                f"PATCH en estado {estado} esperaba 409, obtuvo {patch_resp.status_code}",
            )

            del_resp = self.client.delete(url)
            self.assertEqual(
                del_resp.status_code,
                409,
                f"DELETE en estado {estado} esperaba 409, obtuvo {del_resp.status_code}",
            )

