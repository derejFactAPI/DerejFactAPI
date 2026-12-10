"""Tests en rojo para 004: mapa centralizado de rutas DGII y DgiiClient."""
from datetime import datetime, timedelta, timezone as dt_timezone
from unittest.mock import MagicMock, patch

import pytest
import requests
from django.test import override_settings

from empresas.crypto import cifrar
from empresas.models import Empresa, TokenDGII


@pytest.mark.django_db
class TestMapaRutasYClienteDGII:
    def test_base_urls_por_ambiente(self):
        from dgii.utils.ambientes import base_url_para_ambiente

        with override_settings(DGII_AMBIENTE="simulado", DGII_SIMULADO_URL="http://127.0.0.1:8080/"):
            assert base_url_para_ambiente() == "http://127.0.0.1:8080"
        with override_settings(DGII_AMBIENTE="testecf"):
            assert base_url_para_ambiente() == "https://ecf.dgii.gov.do/testecf"
        with override_settings(DGII_AMBIENTE="certecf"):
            assert base_url_para_ambiente() == "https://ecf.dgii.gov.do/certecf"
        with override_settings(DGII_AMBIENTE="ecf"):
            assert base_url_para_ambiente() == "https://ecf.dgii.gov.do/ecf"

    def test_rutas_confirmadas_y_reserva_recepcionfc(self):
        from dgii.utils.ambientes import RUTAS_DGII, resolver_ruta_dgii

        with override_settings(DGII_AMBIENTE="testecf"):
            assert resolver_ruta_dgii("semilla") == (
                "GET",
                "/autenticacion/api/autenticacion/semilla",
                "https://ecf.dgii.gov.do/testecf/autenticacion/api/autenticacion/semilla",
            )
            assert resolver_ruta_dgii("validar_semilla") == (
                "POST",
                "/autenticacion/api/autenticacion/validarsemilla",
                "https://ecf.dgii.gov.do/testecf/autenticacion/api/autenticacion/validarsemilla",
            )
            assert resolver_ruta_dgii("recepcion_ecf") == (
                "POST",
                "/recepcion/api/facturaselectronicas",
                "https://ecf.dgii.gov.do/testecf/recepcion/api/facturaselectronicas",
            )
            assert resolver_ruta_dgii("consulta_resultado", query_params={"trackid": "TRK-123"}) == (
                "GET",
                "/consultaresultado/api/consultas/estado?trackid=TRK-123",
                "https://ecf.dgii.gov.do/testecf/consultaresultado/api/consultas/estado?trackid=TRK-123",
            )

        assert RUTAS_DGII["recepcion_fc"]["host"] == "https://fc.dgii.gov.do"
        assert RUTAS_DGII["recepcion_fc"]["estado"] == "RESERVADA_F7"

    @pytest.mark.parametrize("op_pendiente", ["consulta_estado", "consulta_trackids"])
    def test_operaciones_pendientes_fallan_con_error_explicito(self, op_pendiente):
        from dgii.utils.ambientes import OperacionDgiiPendienteError, resolver_ruta_dgii

        with override_settings(DGII_AMBIENTE="testecf"):
            with pytest.raises(OperacionDgiiPendienteError, match="OpenAPI"):
                resolver_ruta_dgii(op_pendiente)

    def test_dgii_client_ignora_empresa_ambiente_y_usa_consulta_resultado_correcta(self, empresa):
        from dgii.models import EstadoAmbienteDGII
        from dgii.utils.ambientes import limpiar_cache_candado
        from dgii.utils.dgii_client import DgiiClient

        empresa.ambiente = Empresa.AMBIENTE_PROD  # debe ser ignorado
        empresa.save(update_fields=["ambiente"])
        EstadoAmbienteDGII.objects.create(ambiente_actual="certecf")
        limpiar_cache_candado()

        now = datetime.now(dt_timezone.utc)
        TokenDGII.objects.create(
            empresa=empresa,
            ambiente="certecf",
            token_cifrado=cifrar("jwt-demo"),
            expedido_at=now,
            expira_at=now + timedelta(hours=1),
            activo=True,
        )

        mock_resp = MagicMock(status_code=200, text="<Respuesta><Estado>ACEPTADO</Estado></Respuesta>")
        with override_settings(DGII_AMBIENTE="certecf"):
            with patch("dgii.utils.dgii_client.requests.request", return_value=mock_resp) as req:
                client = DgiiClient(empresa)
                assert client.ambiente == "certecf"
                res = client.consultar_estado("ABC-999")

        assert res["estado"] == "ACEPTADO"
        req.assert_called_once()
        assert req.call_args.args[0] == "GET"
        assert (
            req.call_args.args[1]
            == "https://ecf.dgii.gov.do/certecf/consultaresultado/api/consultas/estado?trackid=ABC-999"
        )

    def test_simulado_sin_servidor_devuelve_error_claro(self, empresa):
        from dgii.models import DGIILog, EstadoAmbienteDGII
        from dgii.utils.ambientes import limpiar_cache_candado
        from dgii.utils.dgii_client import DgiiClient, DgiiClientError

        EstadoAmbienteDGII.objects.create(ambiente_actual="simulado")
        limpiar_cache_candado()

        now = datetime.now(dt_timezone.utc)
        TokenDGII.objects.create(
            empresa=empresa,
            ambiente="simulado",
            token_cifrado=cifrar("jwt-sim"),
            expedido_at=now,
            expira_at=now + timedelta(hours=1),
            activo=True,
        )

        with override_settings(DGII_AMBIENTE="simulado", DGII_SIMULADO_URL="http://127.0.0.1:59999"):
            with patch(
                "dgii.utils.dgii_client.requests.request",
                side_effect=requests.ConnectionError("Connection refused"),
            ):
                client = DgiiClient(empresa)
                with pytest.raises(DgiiClientError, match="simulado"):
                    client.enviar_ecf(b"<ECF/>")

        log = DGIILog.objects.filter(empresa=empresa).latest("creado_at")
        assert log.ambiente == "simulado"
        assert log.tipo_operacion == DGIILog.TIPO_ENVIO
