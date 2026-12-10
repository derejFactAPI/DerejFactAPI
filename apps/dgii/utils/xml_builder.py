# ─── XML_BUILDER.PY — apps/dgii/utils/xml_builder.py ───
"""
Construcción del XML e-CF alineado al XSD oficial de DGII.

Reglas fijas (ver docs/feature/002-builder-ecf-xsd.md):

- El elemento raíz `ECF` no lleva namespace ni atributos: el XSD no declara
  `targetNamespace` y `ECF` no admite atributos.
- El orden de los hijos es el del XSD; los nodos opcionales sin dato se omiten.
- Fechas en `dd-MM-AAAA` / `dd-MM-AAAA HH:mm:ss`, en hora de República Dominicana
  (`America/Santo_Domingo`), aunque el proyecto corra en UTC.
- Montos con 1–2 decimales (`ROUND_HALF_UP`); precios unitarios con hasta 4.
- `FechaHoraFirma` y la firma no las escribe el builder: las inyecta el firmador (F3).
  El chequeo pre-firma de `xsd_validator.validar_ecf_estructura()` usa placeholders.
"""
from datetime import datetime, timezone as dt_timezone
from decimal import Decimal, ROUND_HALF_UP
from zoneinfo import ZoneInfo

from lxml import etree

from comprobantes.totals import TASAS_ITBIS, calcular_totales

TIPO_INGRESOS_OPERACIONES = "01"
ZONA_RD = ZoneInfo("America/Santo_Domingo")
_CENTAVOS = Decimal("0.01")
_DIEZMILESIMOS = Decimal("0.0001")

TIPO_PAGO_POR_CONDICION = {
    "CONTADO": "1",
    "CREDITO": "2",
}


class EcfBuilderError(Exception):
    """Los datos del comprobante no permiten construir un e-CF válido."""


def _a_hora_rd(valor: datetime) -> datetime:
    if valor.tzinfo is None:
        valor = valor.replace(tzinfo=dt_timezone.utc)
    return valor.astimezone(ZONA_RD)


def _fecha(valor: datetime) -> str:
    return _a_hora_rd(valor).strftime("%d-%m-%Y")


def _monto(valor) -> str:
    return str(Decimal(valor).quantize(_CENTAVOS, rounding=ROUND_HALF_UP))


def _cantidad(valor) -> str:
    cantidad = Decimal(valor)
    if cantidad != cantidad.quantize(_CENTAVOS, rounding=ROUND_HALF_UP):
        raise EcfBuilderError(
            f"CantidadItem={cantidad} no es representable con 1-2 decimales "
            "según el XSD de DGII."
        )
    if cantidad <= 0:
        raise EcfBuilderError(f"CantidadItem debe ser mayor que cero (recibido {cantidad}).")
    return str(cantidad.quantize(_CENTAVOS))


def _precio(valor) -> str:
    precio = Decimal(valor)
    if precio == precio.quantize(_CENTAVOS, rounding=ROUND_HALF_UP):
        return str(precio.quantize(_CENTAVOS))
    return str(precio.quantize(_DIEZMILESIMOS))


def _texto(valor, campo, *, maximo=None) -> str:
    texto = "" if valor is None else str(valor).strip()
    if not texto:
        raise EcfBuilderError(f"Falta el campo obligatorio {campo}.")
    if maximo is not None and len(texto) > maximo:
        raise EcfBuilderError(
            f"{campo} excede el máximo de {maximo} caracteres ({len(texto)})."
        )
    return texto


def _agregar(padre: etree._Element, tag: str, texto) -> etree._Element:
    nodo = etree.SubElement(padre, tag)
    nodo.text = texto
    return nodo


def _tipo_pago(comprobante) -> str:
    condicion = (comprobante.condicion_pago or "").upper()
    try:
        return TIPO_PAGO_POR_CONDICION[condicion]
    except KeyError:
        raise EcfBuilderError(
            f"condicion_pago={comprobante.condicion_pago!r} no tiene equivalente "
            "TipoPago en el XSD (CONTADO=1, CREDITO=2)."
        )


def _secuencial(comprobante):
    from sequences.models import Secuencial

    return Secuencial.objects.filter(
        empresa_id=comprobante.empresa_id,
        tipo_ecf=comprobante.tipo_ecf,
    ).first()


# ─── Bloques del XML ───────────────────────────────────────────────────


def _referencia_nota(comprobante):
    referencia = comprobante.comprobante_referencia
    if referencia is None:
        raise EcfBuilderError(
            "El tipo 34 exige comprobante_referencia (comprobante que se modifica)."
        )
    return referencia


def _indicador_nota_credito(comprobante) -> str:
    """0 si la nota se emite dentro de 30 días calendario de la referencia; 1 si no."""
    referencia = _referencia_nota(comprobante)
    dias = (
        _a_hora_rd(comprobante.fecha_emision).date()
        - _a_hora_rd(referencia.fecha_emision).date()
    ).days
    return "0" if dias <= 30 else "1"


def _construir_iddoc(comprobante, tipo_ecf):
    iddoc = etree.Element("IdDoc")
    _agregar(iddoc, "TipoeCF", str(tipo_ecf))
    _agregar(iddoc, "eNCF", _texto(comprobante.encf, "eNCF", maximo=13))

    if tipo_ecf == 34:
        _agregar(iddoc, "IndicadorNotaCredito", _indicador_nota_credito(comprobante))
    elif tipo_ecf == 31:
        secuencial = _secuencial(comprobante)
        vencimiento = getattr(secuencial, "fecha_vencimiento_secuencia", None)
        if vencimiento is None:
            raise EcfBuilderError(
                "El tipo 31 exige fecha_vencimiento_secuencia en el Secuencial "
                f"de la empresa {comprobante.empresa_id}."
            )
        _agregar(iddoc, "FechaVencimientoSecuencia", vencimiento.strftime("%d-%m-%Y"))

    _agregar(
        iddoc,
        "IndicadorMontoGravado",
        "1" if comprobante.indicador_monto_gravado == 1 else "0",
    )
    _agregar(iddoc, "TipoIngresos", TIPO_INGRESOS_OPERACIONES)
    _agregar(iddoc, "TipoPago", _tipo_pago(comprobante))
    return iddoc


def _construir_emisor(comprobante):
    empresa = comprobante.empresa
    emisor = etree.Element("Emisor")
    _agregar(
        emisor,
        "RNCEmisor",
        _texto(comprobante.rnc_emisor or empresa.rnc, "RNCEmisor", maximo=11),
    )
    _agregar(emisor, "RazonSocialEmisor", _texto(empresa.razon_social, "RazonSocialEmisor"))
    if empresa.nombre_comercial:
        _agregar(emisor, "NombreComercial", empresa.nombre_comercial.strip())
    _agregar(emisor, "DireccionEmisor", _texto(empresa.direccion, "DireccionEmisor"))
    _agregar(emisor, "FechaEmision", _fecha(comprobante.fecha_emision))
    return emisor


def _construir_comprador(comprobante, tipo_ecf):
    comprador = etree.Element("Comprador")
    rnc = comprobante.rnc_comprador or comprobante.cedula_comprador
    razon = comprobante.razon_social_comprador

    if tipo_ecf == 31:
        # E31 exige ambos hijos.
        _agregar(
            comprador,
            "RNCComprador",
            _texto(rnc, "Comprador (RNCComprador)", maximo=11),
        )
        _agregar(
            comprador,
            "RazonSocialComprador",
            _texto(razon, "Comprador (RazonSocialComprador)"),
        )
        return comprador

    # E34 omite Comprador si no hay datos; E32 lo emite vacío a propósito.
    if tipo_ecf == 34 and not (rnc or razon or comprobante.direccion_comprador):
        return None

    # E32 admite <Comprador/>: todos los hijos son opcionales.
    if rnc:
        _agregar(comprador, "RNCComprador", str(rnc).strip())
    if razon:
        _agregar(comprador, "RazonSocialComprador", str(razon).strip())
    if comprobante.direccion_comprador:
        _agregar(
            comprador, "DireccionComprador", str(comprobante.direccion_comprador).strip()
        )
    return comprador


def _construir_totales(comprobante):
    totales = calcular_totales(
        comprobante.detalles.all(),
        indicador_monto_gravado=comprobante.indicador_monto_gravado,
        monto_impuesto_adicional=comprobante.monto_impuesto_adicional,
    )

    nodo = etree.Element("Totales")
    _agregar(nodo, "MontoGravadoTotal", _monto(totales.monto_gravado_total))
    for indicador in (1, 2, 3):
        if indicador in totales.base_por_indicador:
            _agregar(nodo, f"MontoGravadoI{indicador}", _monto(totales.base_por_indicador[indicador]))
    _agregar(nodo, "MontoExento", _monto(totales.monto_exento))
    for indicador in (1, 2, 3):
        if indicador in totales.itbis_por_indicador:
            _agregar(nodo, f"ITBIS{indicador}", str(int(TASAS_ITBIS[indicador] * 100)))
    _agregar(nodo, "TotalITBIS", _monto(totales.total_itbis))
    for indicador in (1, 2, 3):
        if indicador in totales.itbis_por_indicador:
            _agregar(nodo, f"TotalITBIS{indicador}", _monto(totales.itbis_por_indicador[indicador]))
    if totales.monto_impuesto_adicional > 0:
        _agregar(nodo, "MontoImpuestoAdicional", _monto(totales.monto_impuesto_adicional))
    _agregar(nodo, "MontoTotal", _monto(totales.monto_total))
    return nodo


def _construir_item(detalle):
    item = etree.Element("Item")
    _agregar(item, "NumeroLinea", str(detalle.numero_linea))
    _agregar(item, "IndicadorFacturacion", str(detalle.indicador_facturacion))
    _agregar(item, "NombreItem", _texto(detalle.nombre_item or detalle.descripcion, "NombreItem"))
    _agregar(item, "IndicadorBienoServicio", str(detalle.indicador_bien_servicio))
    _agregar(item, "CantidadItem", _cantidad(detalle.cantidad))
    _agregar(item, "UnidadMedida", str(detalle.unidad_medida))
    _agregar(item, "PrecioUnitarioItem", _precio(detalle.precio_unitario_item))
    if detalle.descuento_monto and Decimal(detalle.descuento_monto) > 0:
        _agregar(item, "DescuentoMonto", _monto(detalle.descuento_monto))
    _agregar(item, "MontoItem", _monto(detalle.monto_item))
    return item


def _construir_detalles(detalles):
    if not detalles:
        raise EcfBuilderError("El comprobante no tiene detalles (DetallesItems).")
    contenedor = etree.Element("DetallesItems")
    for detalle in detalles:
        contenedor.append(_construir_item(detalle))
    return contenedor


def _construir_informacion_referencia(comprobante):
    referencia = _referencia_nota(comprobante)
    ncf = _texto(referencia.encf, "NCFModificado (referencia.encf)", maximo=19)
    if len(ncf) < 11:
        raise EcfBuilderError(
            f"NCFModificado debe tener entre 11 y 19 caracteres (recibido {len(ncf)})."
        )

    codigo = comprobante.codigo_modificacion
    if codigo not in (1, 2, 3, 4, 5):
        raise EcfBuilderError(
            "El tipo 34 exige codigo_modificacion en {1,2,3,4,5} "
            f"(recibido {codigo!r})."
        )

    info = etree.Element("InformacionReferencia")
    _agregar(info, "NCFModificado", ncf)
    _agregar(info, "FechaNCFModificado", _fecha(referencia.fecha_emision))
    _agregar(info, "CodigoModificacion", str(codigo))
    if comprobante.razon_modificacion:
        _agregar(info, "RazonModificacion", comprobante.razon_modificacion.strip())
    return info


# ─── API pública ───────────────────────────────────────────────────────


def build_ecf_xml(comprobante, detalles=None) -> bytes:
    """Construye el e-CF (sin firma) para el comprobante indicado."""
    try:
        tipo_ecf = int(comprobante.tipo_ecf)
    except (TypeError, ValueError):
        raise EcfBuilderError(f"tipo_ecf inválido: {comprobante.tipo_ecf!r}")

    if tipo_ecf not in (31, 32, 34):
        raise EcfBuilderError(
            f"Tipo e-CF {tipo_ecf} no soportado por el builder todavía (E31/E32/E34)."
        )

    if detalles is None:
        detalles = list(comprobante.detalles.all())
    else:
        detalles = list(detalles)

    if not comprobante.fecha_emision:
        raise EcfBuilderError("Falta fecha_emision del comprobante.")

    root = etree.Element("ECF")

    encabezado = etree.SubElement(root, "Encabezado")
    _agregar(encabezado, "Version", "1.0")
    encabezado.append(_construir_iddoc(comprobante, tipo_ecf))
    encabezado.append(_construir_emisor(comprobante))
    comprador = _construir_comprador(comprobante, tipo_ecf)
    if comprador is not None:
        encabezado.append(comprador)
    encabezado.append(_construir_totales(comprobante))

    root.append(_construir_detalles(detalles))
    if tipo_ecf == 34:
        root.append(_construir_informacion_referencia(comprobante))

    return etree.tostring(root, xml_declaration=True, encoding="UTF-8")
