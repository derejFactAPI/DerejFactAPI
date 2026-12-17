"""F4 Bloque 3 — validación local de la semilla contra `semilla-v1.0.xsd`."""
import pytest
from lxml import etree

from dgii.utils.xsd_validator import XsdValidationError, validar_semilla

SEMILLA_SIN_FIRMA = (
    b'<?xml version="1.0" encoding="utf-8"?>'
    b"<SemillaModel>"
    b"<valor>0000000-0000-0000-0000-000000000000</valor>"
    b"<fecha>2019-03-13T14:33:32.8617792-04:00</fecha>"
    b"</SemillaModel>"
)
FIRMA = b'<ds:Signature xmlns:ds="http://www.w3.org/2000/09/xmldsig#"/>'
SEMILLA_FIRMADA = SEMILLA_SIN_FIRMA.replace(b"</SemillaModel>", FIRMA + b"</SemillaModel>")


def _mutar(xml: bytes, viejo: bytes, nuevo: bytes) -> bytes:
    assert viejo in xml, f"la mutación no aplica: {viejo!r}"
    return xml.replace(viejo, nuevo)


def _mensajes(exc_info) -> str:
    return " | ".join(exc_info.value.mensajes)


def test_semilla_firmada_valida():
    assert validar_semilla(SEMILLA_FIRMADA) is None


def test_semilla_acepta_str():
    assert validar_semilla(SEMILLA_FIRMADA.decode("utf-8")) is None


def test_semilla_sin_firma_falla_por_falta_de_xs_any():
    with pytest.raises(XsdValidationError) as exc:
        validar_semilla(SEMILLA_SIN_FIRMA)

    assert "semilla" in _mensajes(exc).lower()


def test_semilla_sin_valor_falla():
    invalida = _mutar(
        SEMILLA_FIRMADA,
        b"<valor>0000000-0000-0000-0000-000000000000</valor>",
        b"",
    )

    with pytest.raises(XsdValidationError) as exc:
        validar_semilla(invalida)

    assert "valor" in _mensajes(exc)


def test_semilla_sin_fecha_falla():
    invalida = _mutar(
        SEMILLA_FIRMADA,
        b"<fecha>2019-03-13T14:33:32.8617792-04:00</fecha>",
        b"",
    )

    with pytest.raises(XsdValidationError) as exc:
        validar_semilla(invalida)

    assert "fecha" in _mensajes(exc)


def test_fecha_que_no_es_datetime_falla():
    invalida = _mutar(
        SEMILLA_FIRMADA,
        b"<fecha>2019-03-13T14:33:32.8617792-04:00</fecha>",
        b"<fecha>2019-03-13</fecha>",
    )

    with pytest.raises(XsdValidationError) as exc:
        validar_semilla(invalida)

    assert "dateTime" in _mensajes(exc) or "fecha" in _mensajes(exc)


def test_raiz_con_namespace_falla():
    invalida = _mutar(
        SEMILLA_FIRMADA,
        b"<SemillaModel>",
        b'<SemillaModel xmlns="http://dgii.gov.do/semilla">',
    )

    with pytest.raises(XsdValidationError) as exc:
        validar_semilla(invalida)

    assert "No matching global declaration" in _mensajes(exc)


def test_dos_firmas_fallan_por_max_occurs():
    invalida = SEMILLA_FIRMADA.replace(
        b"</SemillaModel>", FIRMA + FIRMA + b"</SemillaModel>"
    )

    with pytest.raises(XsdValidationError) as exc:
        validar_semilla(invalida)

    assert "not expected" in _mensajes(exc).lower()


def test_xml_mal_formado_lanza_error_claro():
    with pytest.raises(XsdValidationError) as exc:
        validar_semilla(b"<SemillaModel><valor>")

    assert "mal formado" in _mensajes(exc).lower()


def test_el_validador_no_reconstruye_ni_muta_la_semilla():
    antes = etree.tostring(etree.fromstring(SEMILLA_FIRMADA))
    validar_semilla(SEMILLA_FIRMADA)
    despues = etree.tostring(etree.fromstring(SEMILLA_FIRMADA))
    assert despues == antes
