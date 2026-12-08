# ─── XSD_VALIDATOR.PY — apps/dgii/utils/xsd_validator.py ───
"""
Validación local de e-CF contra los XSD oficiales de DGII (vendorizados en apps/dgii/schemas).

El XSD exige un elemento final por `xs:any minOccurs="1"`: la firma. Por eso se valida el
XML **ya firmado**, que es exactamente el artefacto que se envía a DGII.
"""
import threading
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from lxml import etree

SCHEMAS_DIR = Path(__file__).resolve().parent.parent / "schemas"
TIPOS_SOPORTADOS = (31, 32, 34)

_parser_seguro = dict(resolve_entities=False, no_network=True, load_dtd=False)
_local = threading.local()


class XsdValidationError(Exception):
    """El XML no cumple el XSD del tipo de e-CF (o el tipo no está soportado)."""

    def __init__(self, tipo_ecf, mensajes):
        self.tipo_ecf = tipo_ecf
        self.mensajes = tuple(mensajes)
        detalle = "; ".join(self.mensajes) if self.mensajes else "sin detalle"
        super().__init__(f"e-CF tipo {tipo_ecf} no válido contra XSD: {detalle}")


def _ruta_esquema(tipo_ecf: int) -> Path:
    return SCHEMAS_DIR / f"ecf-{tipo_ecf}-v1.0.xsd"


def esquema_para(tipo_ecf: int) -> etree.XMLSchema:
    """Compila y cachea el esquema del tipo. Caché por hilo: XMLSchema no es thread-safe."""
    try:
        tipo = int(tipo_ecf)
    except (TypeError, ValueError):
        raise XsdValidationError(tipo_ecf, [f"Tipo e-CF inválido: {tipo_ecf!r}"])

    if tipo not in TIPOS_SOPORTADOS:
        soportados = ", ".join(str(t) for t in TIPOS_SOPORTADOS)
        raise XsdValidationError(
            tipo, [f"Tipo e-CF {tipo} no soportado. Tipos soportados: {soportados}."]
        )

    cache = getattr(_local, "esquemas", None)
    if cache is None:
        cache = _local.esquemas = {}

    esquema = cache.get(tipo)
    if esquema is None:
        ruta = _ruta_esquema(tipo)
        if not ruta.is_file():
            raise XsdValidationError(
                tipo, [f"No se encontró el XSD del tipo {tipo}: {ruta}"]
            )
        parser = etree.XMLParser(**_parser_seguro)
        esquema = etree.XMLSchema(etree.parse(str(ruta), parser))
        cache[tipo] = esquema

    return esquema


def _validar_nodo(nodo, tipo_ecf) -> None:
    esquema = esquema_para(tipo_ecf)
    if esquema.validate(nodo):
        return

    mensajes = [f"línea {error.line}: {error.message}" for error in esquema.error_log]
    raise XsdValidationError(tipo_ecf, mensajes or ["el documento no cumple el XSD"])


def validar_ecf(xml, tipo_ecf: int) -> None:
    """Valida un e-CF firmado. Lanza `XsdValidationError` con mensajes legibles."""
    if isinstance(xml, str):
        xml = xml.encode("utf-8")

    parser = etree.XMLParser(**_parser_seguro)
    try:
        nodo = etree.fromstring(xml, parser)
    except etree.XMLSyntaxError as exc:
        raise XsdValidationError(tipo_ecf, [f"XML mal formado: {exc}"]) from exc

    _validar_nodo(nodo, tipo_ecf)


def validar_ecf_estructura(xml, tipo_ecf: int) -> None:
    """
    Valida estructura de un e-CF **sin firmar** (chequeo pre-firma).

    El XSD exige `FechaHoraFirma` y un elemento final por `xs:any minOccurs=1`
    (la firma). Como el builder no emite ninguno de los dos, aquí se inyectan
    placeholders en una copia en memoria: alcanza para detectar XML inválido
    antes de pagar el costo de firmar.
    """
    if isinstance(xml, str):
        xml = xml.encode("utf-8")

    parser = etree.XMLParser(**_parser_seguro)
    try:
        nodo = etree.fromstring(xml, parser)
    except etree.XMLSyntaxError as exc:
        raise XsdValidationError(tipo_ecf, [f"XML mal formado: {exc}"]) from exc

    if nodo.find("FechaHoraFirma") is None:
        fecha = datetime.now(ZoneInfo("America/Santo_Domingo")).strftime(
            "%d-%m-%Y %H:%M:%S"
        )
        etree.SubElement(nodo, "FechaHoraFirma").text = fecha

    nombres = [etree.QName(hijo).localname for hijo in nodo]
    if "Signature" not in nombres:
        etree.SubElement(nodo, "Signature")

    _validar_nodo(nodo, tipo_ecf)

