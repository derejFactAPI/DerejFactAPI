import re
import tempfile
from datetime import datetime, timedelta, timezone as dt_timezone

import pytest
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives.serialization import pkcs12
from lxml import etree

from tests.dgii.conftest import generar_p12_memoria

MINIMAL_ECF_XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<ECF>
  <Encabezado>
    <Version>1.0</Version>
    <IdDoc>
      <TipoeCF>31</TipoeCF>
      <eNCF>E310000000001</eNCF>
    </IdDoc>
    <Emisor>
      <RNCEmisor>12345678901</RNCEmisor>
      <FechaEmision>08-12-2026</FechaEmision>
    </Emisor>
    <Comprador>
      <RNCComprador>99999999999</RNCComprador>
      <RazonSocialComprador>Comprador Test</RazonSocialComprador>
    </Comprador>
    <Totales>
      <MontoGravadoTotal>1000.00</MontoGravadoTotal>
      <MontoExento>0.00</MontoExento>
      <TotalITBIS>180.00</TotalITBIS>
      <MontoTotal>1180.00</MontoTotal>
    </Totales>
  </Encabezado>
  <DetallesItems>
    <Item>
      <NumeroLinea>1</NumeroLinea>
      <NombreItem>Producto de prueba</NombreItem>
      <CantidadItem>1.00</CantidadItem>
      <PrecioUnitarioItem>1000.00</PrecioUnitarioItem>
      <MontoItem>1000.00</MontoItem>
    </Item>
  </DetallesItems>
</ECF>
"""

DS_NS = {"ds": "http://www.w3.org/2000/09/xmldsig#"}
C14N_INCLUSIVO = "http://www.w3.org/TR/2001/REC-xml-c14n-20010315"
RSA_SHA256 = "http://www.w3.org/2001/04/xmldsig-more#rsa-sha256"
SHA256 = "http://www.w3.org/2001/04/xmlenc#sha256"
ENVELOPED = "http://www.w3.org/2000/09/xmldsig#enveloped-signature"


def extraer_codigo_seguridad(signature_value: str) -> str:
    """Primeros 6 caracteres del base64 estándar de SignatureValue, sin espacios ni saltos."""
    limpio = "".join(signature_value.split())
    return limpio[:6]


class TestCargaCertificado:
    def test_private_key_extraida_sin_error(self, p12_bytes, p12_pin):
        key, _cert, _cas = pkcs12.load_key_and_certificates(p12_bytes, p12_pin)
        assert key is not None

    def test_certificado_cn_esperado(self, p12_bytes, p12_pin):
        _key, cert, _cas = pkcs12.load_key_and_certificates(p12_bytes, p12_pin)
        cn = cert.subject.rfc4514_string()
        assert "Test DGII Cert" in cn

    def test_pin_descifrado_con_fernet(self, p12_pin_encrypted, fernet_key):
        f = Fernet(fernet_key)
        pin_plano = f.decrypt(p12_pin_encrypted.encode()).decode()
        assert pin_plano == "test1234"


class TestPerfilXMLDSig:
    def test_firma_en_perfil_dgii_completo(self, p12_bytes, p12_pin):
        from dgii.utils.xml_signer import sign_xml

        fecha = datetime(2026, 12, 9, 2, 30, 45, 999999, tzinfo=dt_timezone.utc)
        xml_firmado = sign_xml(
            MINIMAL_ECF_XML,
            p12_bytes,
            p12_pin.decode(),
            fecha_hora_firma=fecha,
        )

        # Sin BOM UTF-8 y con declaración XML
        assert not xml_firmado.startswith(b"\xef\xbb\xbf")
        assert xml_firmado.startswith(b"<?xml ")

        root = etree.fromstring(xml_firmado)
        assert root.tag == "ECF"
        assert "Id" not in root.attrib

        hijos = [etree.QName(h).localname for h in root]
        assert hijos[-2:] == ["FechaHoraFirma", "Signature"]

        # 2026-12-09 02:30:45 UTC == 2026-12-08 22:30:45 America/Santo_Domingo (GMT-4)
        assert root.findtext("FechaHoraFirma") == "08-12-2026 22:30:45"

        sig = root.find("ds:Signature", DS_NS)
        assert sig is not None
        assert sig.prefix == "ds"

        c14n = sig.find("ds:SignedInfo/ds:CanonicalizationMethod", DS_NS)
        assert c14n is not None and c14n.get("Algorithm") == C14N_INCLUSIVO

        sig_method = sig.find("ds:SignedInfo/ds:SignatureMethod", DS_NS)
        assert sig_method is not None and sig_method.get("Algorithm") == RSA_SHA256

        ref = sig.find("ds:SignedInfo/ds:Reference", DS_NS)
        assert ref is not None and ref.get("URI") == ""

        transforms = [t.get("Algorithm") for t in ref.findall("ds:Transforms/ds:Transform", DS_NS)]
        assert transforms == [ENVELOPED]

        digest = ref.find("ds:DigestMethod", DS_NS)
        assert digest is not None and digest.get("Algorithm") == SHA256

        sv = sig.find("ds:SignatureValue", DS_NS)
        assert sv is not None and sv.text and sv.text.strip()

        x509_cert = sig.find(".//ds:X509Certificate", DS_NS)
        assert x509_cert is not None and x509_cert.text and x509_cert.text.strip()

        # XML compacto: sin nodos de texto en blanco fuera de elementos hoja
        for elem in root.iter():
            if len(elem):
                assert elem.text is None or elem.text == "", (
                    f"Elemento contenedor {elem.tag} conserva texto en blanco: {elem.text!r}"
                )
            if elem is not root:
                assert elem.tail is None or elem.tail == "", (
                    f"Elemento {elem.tag} conserva tail en blanco: {elem.tail!r}"
                )

    def test_recibe_solo_bytes_p12_y_rechaza_ruta(self, p12_pin):
        from dgii.utils.xml_signer import XmlSigningError, sign_xml

        with pytest.raises((TypeError, XmlSigningError)):
            sign_xml(MINIMAL_ECF_XML, "/tmp/no-usar-rutas.p12", p12_pin.decode())

    def test_no_escribe_archivos_temporales_en_disco(self, p12_bytes, p12_pin, monkeypatch):
        from dgii.utils.xml_signer import sign_xml

        def _prohibido(*args, **kwargs):
            raise AssertionError("No debe crear archivos temporales al firmar")

        monkeypatch.setattr(tempfile, "NamedTemporaryFile", _prohibido)
        monkeypatch.setattr(tempfile, "mkstemp", _prohibido)

        xml_firmado = sign_xml(MINIMAL_ECF_XML, p12_bytes, p12_pin.decode())
        assert b"<ds:Signature" in xml_firmado

    def test_no_permite_refirmar_xml_ya_firmado(self, p12_bytes, p12_pin):
        from dgii.utils.xml_signer import XmlSigningError, sign_xml

        primero = sign_xml(MINIMAL_ECF_XML, p12_bytes, p12_pin.decode())
        with pytest.raises(XmlSigningError, match="ya"):
            sign_xml(primero, p12_bytes, p12_pin.decode())

        # Tampoco si trae FechaHoraFirma sin Signature
        con_fecha = MINIMAL_ECF_XML.replace(
            b"</ECF>", b"<FechaHoraFirma>08-12-2026 10:00:00</FechaHoraFirma></ECF>"
        )
        with pytest.raises(XmlSigningError, match="FechaHoraFirma"):
            sign_xml(con_fecha, p12_bytes, p12_pin.decode())


class TestValidacionesCertificadoYSeguridad:
    def test_rechaza_rsa_menor_a_2048_bits(self):
        from dgii.utils.xml_signer import XmlSigningError, sign_xml

        p12_debil, _, _ = generar_p12_memoria(key_size=1024)
        with pytest.raises(XmlSigningError, match="2048"):
            sign_xml(MINIMAL_ECF_XML, p12_debil, "test1234")

    def test_rechaza_clave_no_rsa(self):
        from dgii.utils.xml_signer import XmlSigningError, sign_xml

        p12_ec, _, _ = generar_p12_memoria(algorithm="ec")
        with pytest.raises(XmlSigningError, match="RSA"):
            sign_xml(MINIMAL_ECF_XML, p12_ec, "test1234")

    def test_rechaza_certificado_vencido_con_reloj_inyectable(self):
        from dgii.utils.xml_signer import XmlSigningError, sign_xml

        inicio = datetime(2024, 1, 1, tzinfo=dt_timezone.utc)
        fin = datetime(2025, 1, 1, tzinfo=dt_timezone.utc)
        p12_exp, _, _ = generar_p12_memoria(not_valid_before=inicio, not_valid_after=fin)

        ahora = datetime(2026, 6, 1, tzinfo=dt_timezone.utc)
        with pytest.raises(XmlSigningError, match="vigente|vencido|expirado"):
            sign_xml(MINIMAL_ECF_XML, p12_exp, "test1234", now=ahora)

    def test_rechaza_certificado_aun_no_valido_con_reloj_inyectable(self):
        from dgii.utils.xml_signer import XmlSigningError, sign_xml

        inicio = datetime(2027, 1, 1, tzinfo=dt_timezone.utc)
        fin = datetime(2028, 1, 1, tzinfo=dt_timezone.utc)
        p12_fut, _, _ = generar_p12_memoria(not_valid_before=inicio, not_valid_after=fin)

        ahora = datetime(2026, 12, 8, tzinfo=dt_timezone.utc)
        with pytest.raises(XmlSigningError, match="vigente|válido|aún"):
            sign_xml(MINIMAL_ECF_XML, p12_fut, "test1234", now=ahora)

    def test_pin_incorrecto_no_filtra_secretos(self, p12_bytes):
        from dgii.utils.xml_signer import XmlSigningError, sign_xml

        pin_secreto = "PIN_SECRETO_NO_FILTRAR_987"
        with pytest.raises(XmlSigningError) as excinfo:
            sign_xml(MINIMAL_ECF_XML, p12_bytes, pin_secreto)
        msg = str(excinfo.value)
        assert msg
        assert pin_secreto not in msg
        assert "PRIVATE KEY" not in msg

    def test_bloquea_xxe_entidades_externas(self, p12_bytes, p12_pin):
        from dgii.utils.xml_signer import XmlSigningError, sign_xml

        xml_xxe = b'<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><ECF><A>&xxe;</A></ECF>'
        with pytest.raises((XmlSigningError, etree.XMLSyntaxError)):
            sign_xml(xml_xxe, p12_bytes, p12_pin.decode())


class TestCodigoSeguridad:
    def test_primeros_6_caracteres_base64_estandar(self, p12_bytes, p12_pin):
        from dgii.utils.xml_signer import extraer_codigo_seguridad as extraer_prod
        from dgii.utils.xml_signer import sign_xml

        xml_firmado = sign_xml(MINIMAL_ECF_XML, p12_bytes, p12_pin.decode())
        root = etree.fromstring(xml_firmado)
        sv = root.find(".//ds:SignatureValue", DS_NS)
        assert sv is not None and sv.text

        codigo = extraer_prod(xml_firmado)
        assert len(codigo) == 6
        assert codigo == extraer_codigo_seguridad(sv.text)
        assert re.fullmatch(r"[A-Za-z0-9+/]{6}", codigo)


class TestVerificacionIndependienteYMutacion:
    def test_verify_xml_valida_firma_real(self, p12_bytes, p12_pin):
        from dgii.utils.xml_signer import sign_xml, verify_xml

        xml_firmado = sign_xml(MINIMAL_ECF_XML, p12_bytes, p12_pin.decode())
        verify_xml(xml_firmado)

    @pytest.mark.parametrize(
        "original,mutado",
        [
            (b"<MontoTotal>1180.00</MontoTotal>", b"<MontoTotal>1181.00</MontoTotal>"),
            (b"<eNCF>E310000000001</eNCF>", b"<eNCF>E310000000002</eNCF>"),
        ],
    )
    def test_mutacion_campos_rompe_verificacion(self, p12_bytes, p12_pin, original, mutado):
        from dgii.utils.xml_signer import XmlSignatureVerificationError, sign_xml, verify_xml

        xml_firmado = sign_xml(MINIMAL_ECF_XML, p12_bytes, p12_pin.decode())
        alterado = xml_firmado.replace(original, mutado)
        assert alterado != xml_firmado

        with pytest.raises(XmlSignatureVerificationError):
            verify_xml(alterado)

    def test_mutacion_fecha_hora_firma_rompe_verificacion(self, p12_bytes, p12_pin):
        from dgii.utils.xml_signer import XmlSignatureVerificationError, sign_xml, verify_xml

        fecha = datetime(2026, 12, 8, 18, 0, 0, tzinfo=dt_timezone.utc)
        xml_firmado = sign_xml(MINIMAL_ECF_XML, p12_bytes, p12_pin.decode(), fecha_hora_firma=fecha)
        alterado = xml_firmado.replace(
            b"<FechaHoraFirma>08-12-2026 14:00:00</FechaHoraFirma>",
            b"<FechaHoraFirma>08-12-2026 14:00:01</FechaHoraFirma>",
        )
        assert alterado != xml_firmado

        with pytest.raises(XmlSignatureVerificationError):
            verify_xml(alterado)

    def test_verify_xml_no_remueve_espacios_en_blanco(self, p12_bytes, p12_pin):
        from dgii.utils.xml_signer import XmlSignatureVerificationError, sign_xml, verify_xml

        xml_firmado = sign_xml(MINIMAL_ECF_XML, p12_bytes, p12_pin.decode())
        # Re-formatear añadiendo salto de línea rompe C14N inclusivo; verify_xml debe rechazarlo.
        re_indentado = xml_firmado.replace(b"</Encabezado>", b"</Encabezado>\n  ")
        assert re_indentado != xml_firmado

        with pytest.raises(XmlSignatureVerificationError):
            verify_xml(re_indentado)


@pytest.mark.django_db
@pytest.mark.parametrize("tipo_fixture", ["comprobante_e31", "comprobante_e32", "comprobante_e34"])
def test_build_firma_real_y_valida_xsd(request, tipo_fixture, p12_bytes, p12_pin):
    from dgii.utils.xml_builder import build_ecf_xml
    from dgii.utils.xml_signer import sign_xml, verify_xml
    from dgii.utils.xsd_validator import validar_ecf

    comprobante = request.getfixturevalue(tipo_fixture)
    xml_bytes = build_ecf_xml(comprobante, comprobante.detalles.all())
    xml_firmado = sign_xml(xml_bytes, p12_bytes, p12_pin.decode())

    verify_xml(xml_firmado)
    validar_ecf(xml_firmado, comprobante.tipo_ecf)
