"""F1 (commit final) — Estados y preparación del envío DGII.

Reglas que se fijan aquí:

* La preparación (build + gates + firma + guardado del XML) ocurre **antes** de marcar
  `estado_dgii = ENVIADO`. Si falla, el comprobante conserva su estado y deja evento.
* El paso a `ENVIADO` y el envío HTTP nunca se duplican: una segunda llamada sobre un
  comprobante `ENVIADO` o `INCIERTO` retorna sin preparar ni enviar.
* Un timeout del HTTP deja el comprobante en `INCIERTO` (nunca `CONTINGENCIA`): hay que
  consultar antes de reenviar.
"""
from pathlib import Path
from unittest.mock import patch

import pytest

from comprobantes.models import Comprobante, ComprobanteEvento
from dgii import services
from dgii.utils.dgii_client import DgiiClientError
from dgii.utils.xsd_validator import XsdValidationError

FIXTURES_ECF = Path(__file__).resolve().parents[1] / "fixtures" / "ecf"
XML_VALIDO_E31 = (FIXTURES_ECF / "e31-valido.xml").read_bytes()


@pytest.fixture
def xml_base(settings, tmp_path):
    settings.XML_BASE_PATH = str(tmp_path)
    return tmp_path


def _evento_de_fallo(comprobante):
    return ComprobanteEvento.objects.filter(
        comprobante=comprobante, mensaje__contains="Fallo al preparar"
    )


class TestPreparacionAntesDeEnviado:
    def test_fallo_build_no_marca_enviado(
        self, comprobante_e31, certificado_digital, xml_base
    ):
        with patch(
            "dgii.services.build_ecf_xml", side_effect=ValueError("boom build")
        ), patch("dgii.services.sign_xml") as firmar, patch(
            "dgii.services.DgiiClient"
        ) as cliente:
            with pytest.raises(ValueError, match="boom build"):
                services.emitir_ecf(str(comprobante_e31.id))

        comprobante_e31.refresh_from_db()
        assert comprobante_e31.estado == Comprobante.ESTADO_BORRADOR
        assert comprobante_e31.estado_dgii == Comprobante.ESTADO_DGII_SIN_ENVIAR
        assert comprobante_e31.xml_path == ""
        assert "boom build" in comprobante_e31.ultimo_error
        assert _evento_de_fallo(comprobante_e31).exists()
        firmar.assert_not_called()
        cliente.assert_not_called()

    def test_xml_invalido_no_marca_enviado(
        self, comprobante_e31, certificado_digital, xml_base
    ):
        invalido = b"<ECF><Encabezado/></ECF>"

        with patch("dgii.services.build_ecf_xml", return_value=invalido), patch(
            "dgii.services.sign_xml"
        ) as firmar, patch("dgii.services.DgiiClient") as cliente:
            with pytest.raises(XsdValidationError):
                services.emitir_ecf(str(comprobante_e31.id))

        comprobante_e31.refresh_from_db()
        assert comprobante_e31.estado_dgii == Comprobante.ESTADO_DGII_SIN_ENVIAR
        assert comprobante_e31.xml_path == ""
        assert _evento_de_fallo(comprobante_e31).exists()
        firmar.assert_not_called()
        cliente.assert_not_called()

    def test_fallo_firma_no_marca_enviado(
        self, comprobante_e31, certificado_digital, xml_base
    ):
        with patch(
            "dgii.services.build_ecf_xml", return_value=XML_VALIDO_E31
        ), patch(
            "dgii.services.sign_xml", side_effect=RuntimeError("firma rota")
        ), patch("dgii.services.DgiiClient") as cliente:
            with pytest.raises(RuntimeError, match="firma rota"):
                services.emitir_ecf(str(comprobante_e31.id))

        comprobante_e31.refresh_from_db()
        assert comprobante_e31.estado_dgii == Comprobante.ESTADO_DGII_SIN_ENVIAR
        assert "firma rota" in comprobante_e31.ultimo_error
        assert _evento_de_fallo(comprobante_e31).exists()
        cliente.assert_not_called()

    def test_envio_exitoso_marca_enviado_antes_del_http_y_guarda_xml(
        self, comprobante_e31, certificado_digital, xml_base
    ):
        visto = {}

        def _enviar(xml):
            actual = Comprobante.objects.get(pk=comprobante_e31.pk)
            visto["estado_dgii"] = actual.estado_dgii
            visto["xml_path"] = actual.xml_path
            return {"track_id": "TRACK-1", "estado": "ACEPTADO"}

        with patch("dgii.services.build_ecf_xml", return_value=XML_VALIDO_E31), patch(
            "dgii.services.sign_xml", return_value=XML_VALIDO_E31
        ), patch("dgii.services.DgiiClient") as cliente:
            cliente.return_value.timeout = 20
            cliente.return_value.enviar_ecf.side_effect = _enviar

            resultado = services.emitir_ecf(str(comprobante_e31.id))

        assert visto["estado_dgii"] == Comprobante.ESTADO_DGII_ENVIADO
        assert visto["xml_path"], "el XML debe estar guardado antes del HTTP"

        resultado.refresh_from_db()
        assert resultado.estado_dgii == Comprobante.ESTADO_DGII_ACEPTADO
        assert resultado.xml_hash
        assert resultado.track_id_dgii == "TRACK-1"
        assert Path(resultado.xml_path).exists()
        assert ComprobanteEvento.objects.filter(
            comprobante=resultado, mensaje__contains="Inicio de envio"
        ).exists()


class TestDobleEnvio:
    def test_segunda_llamada_sobre_enviado_no_reprepara_ni_reenvia(
        self, comprobante_e31, certificado_digital, xml_base
    ):
        with patch("dgii.services.build_ecf_xml", return_value=XML_VALIDO_E31), patch(
            "dgii.services.sign_xml", return_value=XML_VALIDO_E31
        ), patch("dgii.services.DgiiClient") as cliente:
            cliente.return_value.timeout = 20
            # Sin veredicto fiscal: el comprobante queda ENVIADO tras la primera llamada.
            cliente.return_value.enviar_ecf.return_value = {"track_id": "T1", "estado": None}
            services.emitir_ecf(str(comprobante_e31.id))

        assert Comprobante.objects.get(pk=comprobante_e31.pk).estado_dgii == (
            Comprobante.ESTADO_DGII_ENVIADO
        )

        with patch("dgii.services.build_ecf_xml") as construir, patch(
            "dgii.services.sign_xml"
        ) as firmar, patch("dgii.services.DgiiClient") as cliente:
            resultado = services.emitir_ecf(str(comprobante_e31.id))

        assert resultado.estado_dgii == Comprobante.ESTADO_DGII_ENVIADO
        construir.assert_not_called()
        firmar.assert_not_called()
        cliente.assert_not_called()

    def test_reintento_forzado_desde_error_red_si_envia(
        self, comprobante_e31, certificado_digital, xml_base
    ):
        comprobante_e31.estado = Comprobante.ESTADO_EMITIDO
        comprobante_e31.estado_dgii = Comprobante.ESTADO_DGII_ERROR_RED
        comprobante_e31.save(update_fields=["estado", "estado_dgii", "actualizado_at"])

        with patch("dgii.services.build_ecf_xml", return_value=XML_VALIDO_E31), patch(
            "dgii.services.sign_xml", return_value=XML_VALIDO_E31
        ), patch("dgii.services.DgiiClient") as cliente:
            cliente.return_value.timeout = 20
            cliente.return_value.enviar_ecf.return_value = {
                "track_id": "T2",
                "estado": "ACEPTADO",
            }
            resultado = services.emitir_ecf(
                str(comprobante_e31.id), forzar_reintento=True
            )

        cliente.return_value.enviar_ecf.assert_called_once()
        assert resultado.estado_dgii == Comprobante.ESTADO_DGII_ACEPTADO


class TestTimeoutYEstadoIncierto:
    def test_timeout_marca_incierto_y_no_reenvia(
        self, comprobante_e31, certificado_digital, xml_base
    ):
        error = DgiiClientError(
            "HTTPSConnectionPool: Read timed out. (read timeout=20)"
        )

        with patch("dgii.services.build_ecf_xml", return_value=XML_VALIDO_E31), patch(
            "dgii.services.sign_xml", return_value=XML_VALIDO_E31
        ), patch("dgii.services.DgiiClient") as cliente:
            cliente.return_value.timeout = 20
            cliente.return_value.enviar_ecf.side_effect = error
            with pytest.raises(DgiiClientError):
                services.emitir_ecf(str(comprobante_e31.id))

        comprobante_e31.refresh_from_db()
        assert comprobante_e31.estado_dgii == Comprobante.ESTADO_DGII_INCIERTO
        assert comprobante_e31.estado == Comprobante.ESTADO_EMITIDO
        assert "timed out" in comprobante_e31.ultimo_error

        # Sin consulta previa no se puede reenviar.
        with patch("dgii.services.build_ecf_xml") as construir, patch(
            "dgii.services.sign_xml"
        ) as firmar, patch("dgii.services.DgiiClient") as cliente:
            resultado = services.emitir_ecf(str(comprobante_e31.id))

        assert resultado.estado_dgii == Comprobante.ESTADO_DGII_INCIERTO
        construir.assert_not_called()
        firmar.assert_not_called()
        cliente.assert_not_called()


def test_emitir_aceptado_no_prepara_ni_envia(
    empresa, comprobante_e31, certificado_digital, xml_base
):
    aceptado = Comprobante.objects.create(
        empresa=empresa,
        tipo_ecf=31,
        encf="E310000000999",
        estado=Comprobante.ESTADO_ACEPTADO,
        estado_dgii=Comprobante.ESTADO_DGII_ACEPTADO,
        monto_total=1180,
    )

    with patch("dgii.services.build_ecf_xml") as construir, patch(
        "dgii.services.sign_xml"
    ) as firmar, patch("dgii.services.DgiiClient") as cliente:
        resultado = services.emitir_ecf(str(aceptado.id))

    assert resultado.estado_dgii == Comprobante.ESTADO_DGII_ACEPTADO
    construir.assert_not_called()
    firmar.assert_not_called()
    cliente.assert_not_called()


# ─── Puertas laterales de INCIERTO ────────────────────────────────────────────

class TestReintentosRechazanIncierto:
    def test_tarea_de_reenvio_no_prepara_ni_envia_desde_incierto(
        self, comprobante_e31, certificado_digital, xml_base
    ):
        from dgii.tasks import reintentar_envio_ecf

        comprobante_e31.estado = Comprobante.ESTADO_EMITIDO
        comprobante_e31.estado_dgii = Comprobante.ESTADO_DGII_INCIERTO
        comprobante_e31.save(update_fields=["estado", "estado_dgii", "actualizado_at"])

        with patch("dgii.services.build_ecf_xml") as construir, patch(
            "dgii.services.sign_xml"
        ) as firmar, patch("dgii.services.DgiiClient") as cliente:
            reintentar_envio_ecf.apply(args=[str(comprobante_e31.id)]).get()

        construir.assert_not_called()
        firmar.assert_not_called()
        cliente.assert_not_called()

        comprobante_e31.refresh_from_db()
        assert comprobante_e31.estado_dgii == Comprobante.ESTADO_DGII_INCIERTO

    def test_barrido_de_contingencia_no_encola_incierto(self, empresa):
        from dgii.tasks import reintentar_contingencia

        cont = Comprobante.objects.create(
            empresa=empresa,
            tipo_ecf=31,
            encf="E310000000201",
            estado=Comprobante.ESTADO_CONTINGENCIA,
            estado_dgii=Comprobante.ESTADO_DGII_CONTINGENCIA,
            monto_total=1180,
        )
        incierto = Comprobante.objects.create(
            empresa=empresa,
            tipo_ecf=31,
            encf="E310000000202",
            estado=Comprobante.ESTADO_CONTINGENCIA,
            estado_dgii=Comprobante.ESTADO_DGII_INCIERTO,
            monto_total=1180,
        )

        with patch("dgii.tasks.reintentar_envio_ecf.delay") as delay:
            reintentar_contingencia()

        delay.assert_called_once_with(str(cont.id))
