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
        self, comprobante_e31, certificado_digital, xml_e31_firmado, xml_base
    ):
        visto = {}

        def _enviar(xml):
            actual = Comprobante.objects.get(pk=comprobante_e31.pk)
            visto["estado_dgii"] = actual.estado_dgii
            visto["xml_path"] = actual.xml_path
            return {"track_id": "TRACK-1", "estado": "ACEPTADO"}

        with patch("dgii.services.build_ecf_xml", return_value=xml_e31_firmado), patch(
            "dgii.services.sign_xml", return_value=xml_e31_firmado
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
        self, comprobante_e31, certificado_digital, xml_e31_firmado, xml_base
    ):
        with patch("dgii.services.build_ecf_xml", return_value=xml_e31_firmado), patch(
            "dgii.services.sign_xml", return_value=xml_e31_firmado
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
        self, comprobante_e31, certificado_digital, xml_e31_firmado, xml_base
    ):
        comprobante_e31.estado = Comprobante.ESTADO_EMITIDO
        comprobante_e31.estado_dgii = Comprobante.ESTADO_DGII_ERROR_RED
        comprobante_e31.save(update_fields=["estado", "estado_dgii", "actualizado_at"])

        with patch("dgii.services.build_ecf_xml", return_value=xml_e31_firmado), patch(
            "dgii.services.sign_xml", return_value=xml_e31_firmado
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
        self, comprobante_e31, certificado_digital, xml_e31_firmado, xml_base
    ):
        error = DgiiClientError(
            "HTTPSConnectionPool: Read timed out. (read timeout=20)"
        )

        with patch("dgii.services.build_ecf_xml", return_value=xml_e31_firmado), patch(
            "dgii.services.sign_xml", return_value=xml_e31_firmado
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


# ─── F3: Firma real, fecha_hora_firma, código seguridad, reintentos y secretos ───


class TestFirmaRealYReintentos:
    def test_preparar_y_emitir_persiste_fecha_firma_codigo_y_certificado(
        self, comprobante_e31, certificado_digital, xml_base
    ):
        from lxml import etree

        with patch("dgii.services.DgiiClient") as cliente:
            cliente.return_value.timeout = 20
            cliente.return_value.enviar_ecf.return_value = {
                "track_id": "TRACK-F3-1",
                "estado": "ACEPTADO",
            }
            resultado = services.emitir_ecf(str(comprobante_e31.id))

        resultado.refresh_from_db()
        assert resultado.fecha_hora_firma is not None
        assert resultado.fecha_hora_firma.microsecond == 0
        assert resultado.certificado_usado_id == certificado_digital.pk
        assert len(resultado.codigo_seguridad_dgii) == 6

        xml_guardado = Path(resultado.xml_path).read_bytes()
        root = etree.fromstring(xml_guardado)
        ns = {"ds": "http://www.w3.org/2000/09/xmldsig#"}
        sv = root.find(".//ds:SignatureValue", ns)
        assert sv is not None and sv.text
        assert resultado.codigo_seguridad_dgii == "".join(sv.text.split())[:6]

        from dgii.utils.xml_signer import formatear_fecha_hora_rd

        assert root.findtext("FechaHoraFirma") == formatear_fecha_hora_rd(
            resultado.fecha_hora_firma
        )

    def test_reintento_reutiliza_xml_guardado_sin_refirmar_aunque_certificado_haya_vencido(
        self, comprobante_e31, certificado_digital, xml_base
    ):
        from datetime import timedelta
        from django.utils import timezone
        from tests.dgii.conftest import generar_p12_memoria
        from django.core.files.base import ContentFile

        # Primera llamada falla con error de red después de preparar y guardar XML firmado.
        with patch("dgii.services.DgiiClient") as cliente:
            cliente.return_value.timeout = 20
            cliente.return_value.enviar_ecf.side_effect = DgiiClientError("Connection reset")
            with pytest.raises(DgiiClientError):
                services.emitir_ecf(str(comprobante_e31.id))

        comprobante_e31.refresh_from_db()
        assert comprobante_e31.estado_dgii == Comprobante.ESTADO_DGII_ERROR_RED
        fecha_orig = comprobante_e31.fecha_hora_firma
        codigo_orig = comprobante_e31.codigo_seguridad_dgii
        hash_orig = comprobante_e31.xml_hash
        xml_orig = Path(comprobante_e31.xml_path).read_bytes()

        # Simular que el certificado venció después de la firma original.
        p12_vencido, _, _ = generar_p12_memoria(
            not_valid_before=timezone.now() - timedelta(days=30),
            not_valid_after=timezone.now() - timedelta(days=1),
        )
        certificado_digital.archivo.save("vencido.p12", ContentFile(p12_vencido))

        with patch("dgii.services.sign_xml") as firmar, patch(
            "dgii.services.DgiiClient"
        ) as cliente:
            cliente.return_value.timeout = 20
            cliente.return_value.enviar_ecf.return_value = {
                "track_id": "TRACK-RETRY",
                "estado": "ACEPTADO",
            }
            resultado = services.emitir_ecf(
                str(comprobante_e31.id), forzar_reintento=True
            )

        firmar.assert_not_called()
        cliente.return_value.enviar_ecf.assert_called_once_with(xml_orig)
        resultado.refresh_from_db()
        assert resultado.fecha_hora_firma == fecha_orig
        assert resultado.codigo_seguridad_dgii == codigo_orig
        assert resultado.xml_hash == hash_orig
        assert resultado.estado_dgii == Comprobante.ESTADO_DGII_ACEPTADO

    def test_reintento_falla_si_xml_guardado_fue_alterado(
        self, comprobante_e31, certificado_digital, xml_base
    ):
        with patch("dgii.services.DgiiClient") as cliente:
            cliente.return_value.timeout = 20
            cliente.return_value.enviar_ecf.side_effect = DgiiClientError("Connection reset")
            with pytest.raises(DgiiClientError):
                services.emitir_ecf(str(comprobante_e31.id))

        comprobante_e31.refresh_from_db()
        Path(comprobante_e31.xml_path).write_bytes(b"<ECF><alterado/></ECF>")

        with patch("dgii.services.DgiiClient") as cliente:
            with pytest.raises(ValueError, match="hash|integridad"):
                services.emitir_ecf(str(comprobante_e31.id), forzar_reintento=True)

        cliente.assert_not_called()

    def test_rechaza_certificado_embebido_distinto_al_elegido(
        self, comprobante_e31, certificado_digital, xml_base
    ):
        from dgii.utils.xml_builder import build_ecf_xml
        from dgii.utils.xml_signer import XmlSigningError, sign_xml
        from tests.dgii.conftest import generar_p12_memoria

        otro_p12, _, _ = generar_p12_memoria(pin=b"otro", cn="Otro Cert")
        xml_base_bytes = build_ecf_xml(comprobante_e31, comprobante_e31.detalles.all())
        xml_con_otro_cert = sign_xml(xml_base_bytes, otro_p12, "otro")

        with patch("dgii.services.sign_xml", return_value=xml_con_otro_cert), patch(
            "dgii.services.DgiiClient"
        ) as cliente:
            with pytest.raises(XmlSigningError, match="corresponde|certificado"):
                services.emitir_ecf(str(comprobante_e31.id))

        cliente.assert_not_called()

    def test_xml_firmado_sin_x509_certificate_falla_sin_guardar_ni_cambiar_estado(
        self, comprobante_e31, certificado_digital, xml_e31_firmado, xml_base
    ):
        from lxml import etree
        from dgii.utils.xml_signer import DS_NS, XmlSigningError

        root = etree.fromstring(xml_e31_firmado)
        x509_data = root.find(f".//{{{DS_NS}}}X509Data")
        assert x509_data is not None
        x509_data.getparent().remove(x509_data)
        sin_cert = etree.tostring(root, xml_declaration=True, encoding="UTF-8")

        with patch("dgii.services.sign_xml", return_value=sin_cert), patch(
            "dgii.services.DgiiClient"
        ) as cliente:
            with pytest.raises(XmlSigningError, match="X509Certificate"):
                services.emitir_ecf(str(comprobante_e31.id))

        cliente.assert_not_called()
        comprobante_e31.refresh_from_db()
        assert comprobante_e31.estado == Comprobante.ESTADO_BORRADOR
        assert comprobante_e31.estado_dgii == Comprobante.ESTADO_DGII_SIN_ENVIAR
        assert comprobante_e31.xml_path == ""
        assert comprobante_e31.xml_hash == ""
        assert list(xml_base.rglob("*.xml")) == []

    def test_xml_firmado_sin_signature_value_falla_sin_guardar_ni_cambiar_estado(
        self, comprobante_e31, certificado_digital, xml_e31_firmado, xml_base
    ):
        from lxml import etree
        from dgii.utils.xml_signer import DS_NS, XmlSigningError

        root = etree.fromstring(xml_e31_firmado)
        sv = root.find(f".//{{{DS_NS}}}SignatureValue")
        assert sv is not None
        sv.getparent().remove(sv)
        sin_sv = etree.tostring(root, xml_declaration=True, encoding="UTF-8")

        with patch("dgii.services.sign_xml", return_value=sin_sv), patch(
            "dgii.services.DgiiClient"
        ) as cliente:
            with pytest.raises(XmlSigningError, match="SignatureValue"):
                services.emitir_ecf(str(comprobante_e31.id))

        cliente.assert_not_called()
        comprobante_e31.refresh_from_db()
        assert comprobante_e31.estado == Comprobante.ESTADO_BORRADOR
        assert comprobante_e31.estado_dgii == Comprobante.ESTADO_DGII_SIN_ENVIAR
        assert comprobante_e31.xml_path == ""
        assert comprobante_e31.xml_hash == ""
        assert list(xml_base.rglob("*.xml")) == []

    def test_fallo_firma_pin_incorrecto_no_filtra_secretos_ni_deja_archivo_ni_cambia_estado(
        self, comprobante_e31, certificado_digital, xml_base, fernet_key, caplog
    ):
        import logging
        from cryptography.fernet import Fernet
        from dgii.models import DGIILog
        from dgii.utils.xml_signer import XmlSigningError

        pin_secreto = "SUPER_SECRET_PIN_XYZ"
        certificado_digital.pin_cifrado = Fernet(fernet_key).encrypt(pin_secreto.encode()).decode()
        certificado_digital.save(update_fields=["pin_cifrado"])

        with caplog.at_level(logging.DEBUG), patch("dgii.services.DgiiClient") as cliente:
            with pytest.raises(XmlSigningError):
                services.emitir_ecf(str(comprobante_e31.id))

        cliente.assert_not_called()
        comprobante_e31.refresh_from_db()
        assert comprobante_e31.estado == Comprobante.ESTADO_BORRADOR
        assert comprobante_e31.estado_dgii == Comprobante.ESTADO_DGII_SIN_ENVIAR
        assert comprobante_e31.xml_path == ""
        assert comprobante_e31.fecha_hora_firma is None
        assert comprobante_e31.codigo_seguridad_dgii == ""
        assert comprobante_e31.certificado_usado_id is None
        assert list(xml_base.rglob("*.xml")) == []
        assert pin_secreto not in caplog.text
        assert "PRIVATE KEY" not in caplog.text
        assert pin_secreto not in comprobante_e31.ultimo_error
        assert "PRIVATE KEY" not in comprobante_e31.ultimo_error
        assert DGIILog.objects.count() == 0

    def test_fallo_certificado_vencido_no_filtra_secretos_ni_deja_archivo_ni_cambia_estado(
        self, comprobante_e31, certificado_digital, xml_base, caplog
    ):
        import logging
        from datetime import timedelta
        from django.core.files.base import ContentFile
        from django.utils import timezone
        from dgii.models import DGIILog
        from dgii.utils.xml_signer import XmlSigningError
        from tests.dgii.conftest import generar_p12_memoria

        p12_vencido, _, _ = generar_p12_memoria(
            not_valid_before=timezone.now() - timedelta(days=30),
            not_valid_after=timezone.now() - timedelta(days=1),
        )
        certificado_digital.archivo.save("vencido.p12", ContentFile(p12_vencido))

        with caplog.at_level(logging.DEBUG), patch("dgii.services.DgiiClient") as cliente:
            with pytest.raises(XmlSigningError):
                services.emitir_ecf(str(comprobante_e31.id))

        cliente.assert_not_called()
        comprobante_e31.refresh_from_db()
        assert comprobante_e31.estado == Comprobante.ESTADO_BORRADOR
        assert comprobante_e31.estado_dgii == Comprobante.ESTADO_DGII_SIN_ENVIAR
        assert comprobante_e31.xml_path == ""
        assert comprobante_e31.fecha_hora_firma is None
        assert comprobante_e31.codigo_seguridad_dgii == ""
        assert comprobante_e31.certificado_usado_id is None
        assert list(xml_base.rglob("*.xml")) == []
        assert "test1234" not in caplog.text
        assert "PRIVATE KEY" not in caplog.text
        assert "test1234" not in comprobante_e31.ultimo_error
        assert "PRIVATE KEY" not in comprobante_e31.ultimo_error
        assert DGIILog.objects.count() == 0


class TestFechaHoraFirmaSerializerYAdmin:
    def test_fecha_hora_firma_readonly_en_serializers_y_admin(self, comprobante_e31):
        from datetime import datetime, timezone as dt_timezone
        from django.contrib import admin
        from comprobantes.serializers import (
            ComprobanteCreateSerializer,
            ComprobanteReadSerializer,
        )

        assert "fecha_hora_firma" in ComprobanteCreateSerializer.Meta.read_only_fields
        assert "fecha_hora_firma" in ComprobanteReadSerializer.Meta.fields
        assert "fecha_hora_firma" in ComprobanteReadSerializer.Meta.read_only_fields

        comprobante_e31.fecha_hora_firma = datetime(2026, 12, 8, 18, 0, 0, tzinfo=dt_timezone.utc)
        comprobante_e31.save(update_fields=["fecha_hora_firma"])
        data = ComprobanteReadSerializer(comprobante_e31).data
        assert "fecha_hora_firma" in data

        model_admin = admin.site._registry[Comprobante]
        assert "fecha_hora_firma" in model_admin.readonly_fields
