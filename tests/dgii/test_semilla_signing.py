"""F4 Bloque 3 — firma de la semilla con el perfil XMLDSig de DGII."""
from datetime import datetime, timezone as dt_timezone
from unittest.mock import patch

import pytest
from lxml import etree

from dgii.utils.xsd_validator import validar_semilla
from dgii.utils.xml_signer import (
    XmlSigningError,
    firmar_semilla,
    verify_xml,
)

DS_NS = {"ds": "http://www.w3.org/2000/09/xmldsig#"}
C14N_INCLUSIVO = "http://www.w3.org/TR/2001/REC-xml-c14n-20010315"
RSA_SHA256 = "http://www.w3.org/2001/04/xmldsig-more#rsa-sha256"
SHA256 = "http://www.w3.org/2001/04/xmlenc#sha256"
ENVELOPED = "http://www.w3.org/2000/09/xmldsig#enveloped-signature"

SEMILLA_XML = (
    b'<?xml version="1.0" encoding="utf-8"?>'
    b"<SemillaModel>"
    b"<valor>0000000-0000-0000-0000-000000000000</valor>"
    b"<fecha>2019-03-13T14:33:32.8617792-04:00</fecha>"
    b"</SemillaModel>"
)


def test_firma_semilla_sin_fecha_hora_firma_y_con_firma_como_tercer_hijo(p12_bytes, p12_pin):
    xml_firmado = firmar_semilla(SEMILLA_XML, p12_bytes, p12_pin.decode())

    root = etree.fromstring(xml_firmado)
    assert root.tag == "SemillaModel"
    hijos = [etree.QName(hijo).localname for hijo in root]
    assert hijos == ["valor", "fecha", "Signature"]
    assert "FechaHoraFirma" not in hijos

    assert root.findtext("valor") == "0000000-0000-0000-0000-000000000000"
    assert root.findtext("fecha") == "2019-03-13T14:33:32.8617792-04:00"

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

    assert sig.find(".//ds:X509Certificate", DS_NS) is not None


def test_semilla_firmada_valida_contra_xsd_y_verifica_criptograficamente(p12_bytes, p12_pin):
    xml_firmado = firmar_semilla(SEMILLA_XML, p12_bytes, p12_pin.decode())

    validar_semilla(xml_firmado)
    verify_xml(xml_firmado)


def test_firma_semilla_conserva_los_bytes_declarados_en_valor_y_fecha(p12_bytes, p12_pin):
    xml_firmado = firmar_semilla(SEMILLA_XML, p12_bytes, p12_pin.decode())
    root = etree.fromstring(xml_firmado)

    assert root.findtext("valor").encode() == b"0000000-0000-0000-0000-000000000000"
    assert root.findtext("fecha").encode() == b"2019-03-13T14:33:32.8617792-04:00"


def test_firma_semilla_no_reconstruye_la_raiz(p12_bytes, p12_pin):
    con_raiz_alternativa = (
        b'<?xml version="1.0" encoding="utf-8"?>'
        b"<SemillaModel><valor>x</valor><fecha>2019-03-13T14:33:32-04:00</fecha>"
        b"</SemillaModel>"
    )
    xml_firmado = firmar_semilla(con_raiz_alternativa, p12_bytes, p12_pin.decode())
    assert etree.fromstring(xml_firmado).tag == "SemillaModel"


def test_firmar_semilla_ya_firmada_falla(p12_bytes, p12_pin):
    xml_firmado = firmar_semilla(SEMILLA_XML, p12_bytes, p12_pin.decode())

    with pytest.raises(XmlSigningError, match="firmar"):
        firmar_semilla(xml_firmado, p12_bytes, p12_pin.decode())


def test_firmar_semilla_con_pin_incorrecto_no_expone_el_pin(p12_bytes):
    with pytest.raises(XmlSigningError) as exc:
        firmar_semilla(SEMILLA_XML, p12_bytes, "pin-incorrecto")

    assert "pin-incorrecto" not in str(exc.value)


@pytest.mark.django_db
def test_dgii_client_firma_semilla_con_certificado_activo(empresa, certificado_digital):
    from django.test import override_settings

    from dgii.utils.dgii_client import DgiiClient

    with override_settings(DGII_AMBIENTE="testecf"):
        client = DgiiClient(empresa)
        xml_firmado = client._firmar_semilla(SEMILLA_XML)

    validar_semilla(xml_firmado)
    verify_xml(xml_firmado)
    assert etree.fromstring(xml_firmado).find("FechaHoraFirma") is None
