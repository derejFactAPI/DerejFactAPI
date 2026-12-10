"""Tests en rojo para 004: DGII_AMBIENTE, DGII_SIMULADO_URL, candado, checks y comando."""
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone as dt_timezone
from io import StringIO
from pathlib import Path
from unittest.mock import patch

import pytest
from django.core.checks import run_checks
from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import override_settings

from empresas.models import Empresa, TokenDGII

BASE_DIR = Path(__file__).resolve().parents[2]


class TestConfiguracionAmbienteDGII:
    def test_acepta_cuatro_ambientes_validos(self):
        from dgii.utils.ambientes import validar_configuracion_dgii

        for amb in ("simulado", "testecf", "certecf", "ecf"):
            url = "http://127.0.0.1:8080" if amb == "simulado" else ""
            res_amb, _ = validar_configuracion_dgii(amb, url)
            assert res_amb == amb

    @pytest.mark.parametrize("amb_invalido", ["", None, "prod", "TESTECF", "sandbox", "local"])
    def test_rechaza_ambiente_invalido_al_arrancar(self, amb_invalido):
        from dgii.utils.ambientes import validar_configuracion_dgii

        with pytest.raises(ImproperlyConfigured):
            validar_configuracion_dgii(amb_invalido, "http://127.0.0.1:8080")

    @pytest.mark.parametrize(
        "url_valida",
        [
            "http://127.0.0.1:8080",
            "http://127.0.0.1",
            "https://127.0.0.1:8443",
            "http://localhost:9000",
            "https://localhost",
        ],
    )
    def test_simulado_url_acepta_loopback(self, url_valida):
        from dgii.utils.ambientes import validar_configuracion_dgii

        amb, url = validar_configuracion_dgii("simulado", url_valida)
        assert amb == "simulado"
        assert url == url_valida.rstrip("/")

    @pytest.mark.parametrize(
        "url_invalida",
        [
            "",
            "http://0.0.0.0:8080",
            "https://ecf.dgii.gov.do",
            "http://192.168.1.50:8080",
            "http://10.0.0.1:8080",
            "ftp://127.0.0.1:8080",
            "http://user:pass@127.0.0.1:8080",
            "localhost:8080",
        ],
    )
    def test_simulado_url_rechaza_no_loopback_o_invalida(self, url_invalida):
        from dgii.utils.ambientes import validar_configuracion_dgii

        with pytest.raises(ImproperlyConfigured):
            validar_configuracion_dgii("simulado", url_invalida)

    def test_simulado_url_invalida_falla_incluso_en_otro_ambiente(self):
        from dgii.utils.ambientes import validar_configuracion_dgii

        with pytest.raises(ImproperlyConfigured):
            validar_configuracion_dgii("testecf", "https://evil.example.com")

    def test_development_tiene_default_simulado_y_produccion_exige_dgii_ambiente(self):
        """En desarrollo el default es simulado; en producción sin DGII_AMBIENTE falla al arrancar."""
        from django.conf import settings

        assert settings.DGII_AMBIENTE == "simulado"

        env = os.environ.copy()
        env.pop("DGII_AMBIENTE", None)
        env["DGII_AMBIENTE"] = ""
        # Subproceso aislado para importar core.settings.production sin afectar el proceso actual
        code = (
            "import os; "
            "os.environ.pop('DGII_AMBIENTE', None); "
            "import core.settings.production"
        )
        # Simular un entorno sin DGII_AMBIENTE en .env ni en os.environ
        proc = subprocess.run(
            [sys.executable, "-c", code],
            cwd=str(BASE_DIR),
            env={k: v for k, v in os.environ.items() if k != "DGII_AMBIENTE"},
            capture_output=True,
            text=True,
            timeout=20,
        )
        assert proc.returncode != 0
        assert "DGII_AMBIENTE" in (proc.stderr + proc.stdout)

    def test_produccion_rechaza_dgii_ambiente_simulado(self):
        code = "import core.settings.production"
        env = {**os.environ, "DGII_AMBIENTE": "simulado", "DGII_SIMULADO_URL": "http://127.0.0.1:8080"}
        proc = subprocess.run(
            [sys.executable, "-c", code],
            cwd=str(BASE_DIR),
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
        )
        assert proc.returncode != 0
        assert "ImproperlyConfigured" in (proc.stderr + proc.stdout)
        assert "simulado" in (proc.stderr + proc.stdout)


@pytest.mark.django_db
class TestCandadoAmbienteDGII:
    def test_inicializa_candado_y_registra_historial_en_primera_ejecucion(self):
        from dgii.models import EstadoAmbienteDGII, HistorialCambioAmbienteDGII
        from dgii.utils.ambientes import asegurar_candado_ambiente, limpiar_cache_candado

        limpiar_cache_candado()
        with override_settings(DGII_AMBIENTE="testecf"):
            amb = asegurar_candado_ambiente()

        assert amb == "testecf"
        estado = EstadoAmbienteDGII.objects.get()
        assert estado.ambiente_actual == "testecf"
        historial = HistorialCambioAmbienteDGII.objects.get()
        assert historial.ambiente_nuevo == "testecf"
        assert historial.clase_nueva == "NO_PRODUCTIVO"

    def test_bloquea_en_runtime_cambio_entre_testecf_y_certecf_sin_comando(self):
        from dgii.models import EstadoAmbienteDGII
        from dgii.utils.ambientes import (
            CandadoAmbienteError,
            asegurar_candado_ambiente,
            limpiar_cache_candado,
        )

        EstadoAmbienteDGII.objects.create(ambiente_actual="testecf")
        limpiar_cache_candado()

        with override_settings(DGII_AMBIENTE="certecf"):
            with pytest.raises(CandadoAmbienteError, match="cambiar_ambiente_dgii"):
                asegurar_candado_ambiente()

    @pytest.mark.parametrize(
        "amb_bd,amb_settings",
        [
            ("simulado", "testecf"),
            ("simulado", "certecf"),
            ("simulado", "ecf"),
            ("testecf", "simulado"),
            ("testecf", "ecf"),
            ("certecf", "ecf"),
            ("ecf", "testecf"),
            ("ecf", "certecf"),
            ("ecf", "simulado"),
        ],
    )
    def test_bloquea_siempre_transiciones_entre_clases_o_hacia_desde_ecf(
        self, amb_bd, amb_settings
    ):
        from dgii.models import EstadoAmbienteDGII
        from dgii.utils.ambientes import (
            CandadoAmbienteError,
            asegurar_candado_ambiente,
            limpiar_cache_candado,
        )

        EstadoAmbienteDGII.objects.create(ambiente_actual=amb_bd)
        limpiar_cache_candado()

        with override_settings(DGII_AMBIENTE=amb_settings):
            with pytest.raises(CandadoAmbienteError):
                asegurar_candado_ambiente()

    def test_cache_por_proceso_evita_queries_repetidas_y_candado_fallido_cero_http(
        self, empresa, django_assert_num_queries
    ):
        from dgii.models import EstadoAmbienteDGII
        from dgii.utils.ambientes import (
            CandadoAmbienteError,
            asegurar_candado_ambiente,
            limpiar_cache_candado,
        )
        from dgii.utils.dgii_client import DgiiClient

        EstadoAmbienteDGII.objects.create(ambiente_actual="testecf")
        limpiar_cache_candado()

        with override_settings(DGII_AMBIENTE="testecf"):
            # Primera verificación consulta BD
            assert asegurar_candado_ambiente() == "testecf"
            # Siguientes llamadas en el mismo proceso no consultan BD
            with django_assert_num_queries(0):
                assert asegurar_candado_ambiente() == "testecf"

        # Si cambia a otro ambiente incompatible, NO hace ninguna llamada HTTP
        with override_settings(DGII_AMBIENTE="ecf"):
            with patch("dgii.utils.dgii_client.requests.request") as mock_req:
                with pytest.raises(CandadoAmbienteError):
                    client = DgiiClient(empresa)
                    client.enviar_ecf(b"<ECF/>")
                mock_req.assert_not_called()

    def test_system_check_detecta_mismatch_de_candado(self):
        from dgii.models import EstadoAmbienteDGII
        from dgii.utils.ambientes import limpiar_cache_candado

        EstadoAmbienteDGII.objects.create(ambiente_actual="testecf")
        limpiar_cache_candado()

        with override_settings(DGII_AMBIENTE="ecf"):
            errors = run_checks()
            ids = {e.id for e in errors}
            assert "dgii.E003" in ids

    def test_verificar_candado_en_arranque_aborta_wsgi_y_celery_si_hay_mismatch(self):
        from dgii.models import EstadoAmbienteDGII
        from dgii.utils.ambientes import (
            CandadoAmbienteError,
            limpiar_cache_candado,
            verificar_candado_en_arranque,
        )

        EstadoAmbienteDGII.objects.create(ambiente_actual="testecf")
        limpiar_cache_candado()

        with override_settings(DGII_AMBIENTE="ecf"):
            with pytest.raises(CandadoAmbienteError):
                verificar_candado_en_arranque()

        with override_settings(DGII_AMBIENTE="testecf"):
            verificar_candado_en_arranque()

    def test_base_vacia_sin_tabla_o_sin_registro_permite_arranque_y_check(self):
        from django.db import connection
        from dgii.models import EstadoAmbienteDGII
        from dgii.utils.ambientes import verificar_candado_en_arranque

        # Tabla creada tras migrate pero sin filas aún (base recién migrada)
        assert EstadoAmbienteDGII.objects.count() == 0
        verificar_candado_en_arranque()
        assert [e for e in run_checks() if e.id == "dgii.E003"] == []

        # Base completamente vacía antes de migrate (dgii_estado_ambiente no existe)
        with patch.object(connection.introspection, "table_names", return_value=[]):
            verificar_candado_en_arranque()
            assert [e for e in run_checks() if e.id == "dgii.E003"] == []

    def test_dgiilog_acepta_simulado_y_servicios_ignoran_empresa_ambiente(
        self, comprobante_e31, certificado_digital, xml_e31_firmado, settings, tmp_path
    ):
        from dgii.models import DGIILog
        from dgii.services import emitir_ecf
        from dgii.utils.ambientes import limpiar_cache_candado

        settings.XML_BASE_PATH = str(tmp_path)
        limpiar_cache_candado()

        # Aunque Empresa.ambiente diga ecf, la instancia manda (simulado)
        comprobante_e31.empresa.ambiente = Empresa.AMBIENTE_PROD
        comprobante_e31.empresa.save(update_fields=["ambiente"])

        with override_settings(DGII_AMBIENTE="simulado", DGII_SIMULADO_URL="http://127.0.0.1:8080"):
            with patch("dgii.services._preparar_envio", return_value=xml_e31_firmado), patch(
                "dgii.services.DgiiClient"
            ) as cliente:
                cliente.return_value.timeout = 20
                cliente.return_value.enviar_ecf.return_value = {
                    "track_id": "TRK-SIM-1",
                    "estado": "ACEPTADO",
                }
                emitir_ecf(str(comprobante_e31.id))

        log = DGIILog.objects.get(comprobante=comprobante_e31)
        assert log.ambiente == "simulado"


@pytest.mark.django_db
class TestComandoCambiarAmbienteDGII:
    def test_exige_confirmar_y_motivo(self):
        from dgii.models import EstadoAmbienteDGII

        EstadoAmbienteDGII.objects.create(ambiente_actual="testecf")

        with pytest.raises(CommandError):
            call_command("cambiar_ambiente_dgii", "certecf", motivo="Paso a cert")

        with pytest.raises(CommandError):
            call_command("cambiar_ambiente_dgii", "certecf", confirmar=True, motivo="   ")

    def test_cambia_testecf_a_certecf_desactiva_tokens_registra_auditoria_y_advierte(self, empresa):
        from dgii.models import EstadoAmbienteDGII, HistorialCambioAmbienteDGII

        EstadoAmbienteDGII.objects.create(ambiente_actual="testecf")
        now = datetime.now(dt_timezone.utc)
        # Token viejo inactivo previo + token activo actual para probar que no choca con unique_together
        TokenDGII.objects.create(
            empresa=empresa,
            ambiente="testecf",
            token_cifrado="old",
            expedido_at=now - timedelta(days=2),
            expira_at=now - timedelta(days=1),
            activo=False,
        )
        token_activo = TokenDGII.objects.create(
            empresa=empresa,
            ambiente="testecf",
            token_cifrado="active",
            expedido_at=now,
            expira_at=now + timedelta(hours=1),
            activo=True,
        )

        out = StringIO()
        call_command(
            "cambiar_ambiente_dgii",
            "certecf",
            motivo="Inicio de certificación oficial",
            confirmar=True,
            stdout=out,
        )

        assert EstadoAmbienteDGII.objects.get().ambiente_actual == "certecf"
        token_activo.refresh_from_db()
        assert token_activo.activo is False

        hist = HistorialCambioAmbienteDGII.objects.get()
        assert hist.ambiente_anterior == "testecf"
        assert hist.ambiente_nuevo == "certecf"
        assert hist.clase_anterior == "NO_PRODUCTIVO"
        assert hist.clase_nueva == "NO_PRODUCTIVO"
        assert "certificación" in hist.motivo

        # Append-only
        hist.motivo = "manipulado"
        with pytest.raises(ValidationError):
            hist.save()
        with pytest.raises(ValidationError):
            hist.delete()

        salida = out.getvalue().lower()
        assert "secuencial" in salida
        assert "certificado" in salida
        assert "gunicorn" in salida
        assert "celery worker" in salida
        assert "celery beat" in salida

    @pytest.mark.parametrize(
        "origen,destino",
        [
            ("testecf", "ecf"),
            ("certecf", "ecf"),
            ("ecf", "certecf"),
            ("ecf", "testecf"),
            ("simulado", "testecf"),
            ("testecf", "simulado"),
        ],
    )
    def test_comando_nunca_permite_pasar_de_o_hacia_ecf_ni_simulado(self, origen, destino):
        from dgii.models import EstadoAmbienteDGII

        EstadoAmbienteDGII.objects.create(ambiente_actual=origen)

        with pytest.raises(CommandError):
            call_command(
                "cambiar_ambiente_dgii",
                destino,
                motivo="Intento prohibido",
                confirmar=True,
            )

        assert EstadoAmbienteDGII.objects.get().ambiente_actual == origen
