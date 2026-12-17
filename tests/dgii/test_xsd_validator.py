"""F2 — Validación local de e-CF contra los XSD oficiales de DGII.

Los fixtures de `tests/fixtures/ecf/` son documentos **estructuralmente** válidos:
la `<Signature>` va vacía a propósito, porque el XSD la exige (`xs:any minOccurs="1"`)
pero no valida su contenido. La verificación criptográfica es de F3.
"""
import hashlib
import re
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import pytest
from django.utils import timezone
from lxml import etree

from comprobantes.models import Comprobante
from dgii import services
from dgii.utils.xsd_validator import (
    SCHEMAS_DIR,
    TIPOS_SOPORTADOS,
    XsdValidationError,
    esquema_para,
    validar_ecf,
)

RAIZ = Path(__file__).resolve().parents[2]
FIXTURES_ECF = RAIZ / "tests" / "fixtures" / "ecf"
ORIGINALES = SCHEMAS_DIR / "originales"

TYPO_E31 = b'name=" IndicadorServicioTodoIncluidoType"'
CORRECTO_E31 = b'name="IndicadorServicioTodoIncluidoType"'


def _fixture(tipo: int) -> bytes:
    return (FIXTURES_ECF / f"e{tipo}-valido.xml").read_bytes()


def _mutar(xml: bytes, viejo: bytes, nuevo: bytes) -> bytes:
    assert viejo in xml, f"la mutación no aplica: {viejo!r}"
    return xml.replace(viejo, nuevo)


def _mensajes(exc_info) -> str:
    return " | ".join(exc_info.value.mensajes)


# ─── Esquemas vendorizados ────────────────────────────────────────────────────

@pytest.mark.parametrize("tipo", TIPOS_SOPORTADOS)
def test_esquema_compila(tipo):
    assert esquema_para(tipo) is not None


def test_e31_vendorizado_corrige_el_typo():
    vendorizado = (SCHEMAS_DIR / "ecf-31-v1.0.xsd").read_bytes()
    assert TYPO_E31 not in vendorizado
    assert CORRECTO_E31 in vendorizado


def test_parche_e31_es_la_unica_diferencia():
    original = (ORIGINALES / "ecf-31-v1.0.xsd").read_bytes()
    vendorizado = (SCHEMAS_DIR / "ecf-31-v1.0.xsd").read_bytes()
    esperado = original.replace(TYPO_E31, CORRECTO_E31)

    assert original != vendorizado
    assert vendorizado == esperado


@pytest.mark.parametrize("tipo", (32, 34))
def test_e32_y_e34_son_copias_exactas(tipo):
    original = (ORIGINALES / f"ecf-{tipo}-v1.0.xsd").read_bytes()
    vendorizado = (SCHEMAS_DIR / f"ecf-{tipo}-v1.0.xsd").read_bytes()
    assert vendorizado == original


def test_hash_de_originales_coincide_con_el_readme():
    readme = (SCHEMAS_DIR / "README.md").read_text(encoding="utf-8")
    pares = re.findall(r"([0-9a-f]{64})\s+(ecf-\d+-v1\.0\.xsd)", readme)

    assert pares, "el README no documenta ningún hash"
    assert {nombre for _, nombre in pares} == {
        f"ecf-{tipo}-v1.0.xsd" for tipo in TIPOS_SOPORTADOS
    }
    for hash_documentado, nombre in pares:
        real = hashlib.sha256((ORIGINALES / nombre).read_bytes()).hexdigest()
        assert real == hash_documentado, f"hash documentado no coincide para {nombre}"


def test_semilla_vendorizada_es_copia_exacta_y_hash_documentado():
    original = (ORIGINALES / "semilla-v1.0.xsd").read_bytes()
    vendorizado = (SCHEMAS_DIR / "semilla-v1.0.xsd").read_bytes()
    readme = (SCHEMAS_DIR / "README.md").read_text(encoding="utf-8")

    assert vendorizado == original
    hash_real = hashlib.sha256(original).hexdigest()
    assert hash_real == "bebef2033c930a30c8cef45b513db00403423125a7f3f48e100a73e3e355f67e"
    assert hash_real in readme


# ─── XML que sí valida ────────────────────────────────────────────────────────

@pytest.mark.parametrize("tipo", TIPOS_SOPORTADOS)
def test_xml_valido_valida(tipo):
    validar_ecf(_fixture(tipo), tipo)


# ─── XML que no valida ────────────────────────────────────────────────────────

def test_sin_fecha_hora_firma_falla():
    nodo = etree.fromstring(_fixture(31))
    firma_hora = nodo.find("FechaHoraFirma")
    assert firma_hora is not None
    nodo.remove(firma_hora)

    with pytest.raises(XsdValidationError) as exc:
        validar_ecf(etree.tostring(nodo), 31)

    assert "FechaHoraFirma" in _mensajes(exc)


def test_namespace_en_el_root_falla():
    invalido = _mutar(_fixture(31), b"<ECF>", b'<ECF xmlns="http://dgii.gov.do/ecf">')

    with pytest.raises(XsdValidationError) as exc:
        validar_ecf(invalido, 31)

    assert "No matching global declaration" in _mensajes(exc)


def test_atributo_en_el_root_falla():
    invalido = _mutar(_fixture(31), b"<ECF>", b'<ECF Id="ECF">')

    with pytest.raises(XsdValidationError) as exc:
        validar_ecf(invalido, 31)

    assert "'Id'" in _mensajes(exc)


def test_detalleitems_singular_falla():
    invalido = _mutar(_fixture(31), b"<DetallesItems>", b"<DetalleItems>")
    invalido = _mutar(invalido, b"</DetallesItems>", b"</DetalleItems>")

    with pytest.raises(XsdValidationError) as exc:
        validar_ecf(invalido, 31)

    assert "DetallesItems" in _mensajes(exc)


def test_fecha_en_formato_iso_falla():
    invalido = _mutar(
        _fixture(31),
        b"<FechaEmision>08-12-2026</FechaEmision>",
        b"<FechaEmision>2026-12-08</FechaEmision>",
    )

    with pytest.raises(XsdValidationError) as exc:
        validar_ecf(invalido, 31)

    assert "pattern" in _mensajes(exc)


def test_monto_con_tres_decimales_falla():
    invalido = _mutar(
        _fixture(31), b"<MontoTotal>1180.00</MontoTotal>", b"<MontoTotal>1180.000</MontoTotal>"
    )

    with pytest.raises(XsdValidationError) as exc:
        validar_ecf(invalido, 31)

    assert "pattern" in _mensajes(exc)


def test_xml_mal_formado_lanza_error_claro():
    with pytest.raises(XsdValidationError) as exc:
        validar_ecf(b"<ECF><Encabezado>", 31)

    assert "mal formado" in _mensajes(exc).lower()


def test_tipo_no_soportado_lanza_error_claro():
    with pytest.raises(XsdValidationError) as exc:
        validar_ecf(_fixture(31), 33)

    mensaje = _mensajes(exc)
    assert "33" in mensaje
    assert "soportad" in mensaje.lower()


def test_el_error_expone_lista_de_mensajes():
    invalido = _mutar(_fixture(31), b"<ECF>", b'<ECF xmlns="http://dgii.gov.do/ecf">')

    with pytest.raises(XsdValidationError) as exc:
        validar_ecf(invalido, 31)

    assert isinstance(exc.value.mensajes, tuple)
    assert exc.value.mensajes
    assert exc.value.mensajes[0] in str(exc.value)


# ─── Gate en el pipeline de envío ─────────────────────────────────────────────

@pytest.fixture
def comprobante(empresa):
    return Comprobante.objects.create(
        empresa=empresa,
        tipo_ecf=31,
        fecha_emision=timezone.now(),
        monto_gravado=Decimal("1000.00"),
        monto_itbis=Decimal("180.00"),
        monto_total=Decimal("1180.00"),
    )


@pytest.mark.django_db
def test_gate_bloquea_envio_si_xml_invalido(
    comprobante, certificado_digital, settings, tmp_path
):
    settings.XML_BASE_PATH = str(tmp_path)
    invalido = _mutar(_fixture(31), b"<ECF>", b'<ECF xmlns="http://dgii.gov.do/ecf">')

    with patch("dgii.services.build_ecf_xml", return_value=invalido), patch(
        "dgii.services.sign_xml", side_effect=lambda xml, *args, **kwargs: xml
    ), patch("dgii.services.DgiiClient") as cliente, patch(
        "dgii.services._save_xml"
    ) as guardar:
        with pytest.raises(XsdValidationError):
            services._ejecutar_envio(comprobante)

    cliente.assert_not_called()
    guardar.assert_not_called()


@pytest.mark.django_db
def test_gate_permite_envio_si_xml_valido(
    comprobante, certificado_digital, xml_e31_firmado, settings, tmp_path
):
    settings.XML_BASE_PATH = str(tmp_path)
    valido = xml_e31_firmado

    with patch("dgii.services.build_ecf_xml", return_value=valido), patch(
        "dgii.services.sign_xml", side_effect=lambda xml, *args, **kwargs: xml
    ), patch("dgii.services.DgiiClient") as cliente:
        cliente.return_value.timeout = 20
        cliente.return_value.enviar_ecf.return_value = {"track_id": "TRACK-1", "estado": None}

        respuesta, timeout = services._ejecutar_envio(comprobante)

    cliente.return_value.enviar_ecf.assert_called_once_with(valido)
    assert respuesta["track_id"] == "TRACK-1"
    assert timeout == 20
    assert list(tmp_path.rglob("*.xml")), "el XML firmado no se guardó"
