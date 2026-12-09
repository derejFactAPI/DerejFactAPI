# ─── TOTALS.PY — apps/comprobantes/totals.py ───
"""
Cálculo único de totales e ITBIS de un e-CF.

Lo usan el serializer (para validar que los montos declarados cuadren) y el builder de XML
(para emitir `Totales` y el desglose por tasa). Una sola fuente evita que la validación y
el XML firmado calculen distinto.

Regla DGII: `indicador_facturacion` 1/2/3 corresponden a ITBIS 18/16/0 % y 4 es exento.
Si `indicador_monto_gravado == 1`, los montos de línea incluyen ITBIS.
"""
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP

CENTAVOS = Decimal("0.01")
TASAS_ITBIS = {1: Decimal("0.18"), 2: Decimal("0.16"), 3: Decimal("0.00")}
INDICADOR_EXENTO = 4


def _centavos(valor) -> Decimal:
    return Decimal(valor).quantize(CENTAVOS, rounding=ROUND_HALF_UP)


def _campo(item, nombre):
    return item[nombre] if isinstance(item, dict) else getattr(item, nombre)


@dataclass(frozen=True)
class TotalesEcf:
    monto_gravado_total: Decimal
    monto_exento: Decimal
    total_itbis: Decimal
    monto_impuesto_adicional: Decimal
    monto_total: Decimal
    base_por_indicador: dict
    itbis_por_indicador: dict


def calcular_totales(
    items,
    *,
    indicador_monto_gravado=0,
    monto_impuesto_adicional=Decimal("0"),
) -> TotalesEcf:
    """Calcula totales y desglose por indicador a partir de los ítems del comprobante."""
    monto_gravado = Decimal("0")
    monto_exento = Decimal("0")
    total_itbis = Decimal("0")
    base_por_indicador = {}
    itbis_por_indicador = {}

    for item in items:
        monto = _centavos(_campo(item, "monto_item"))
        indicador = int(_campo(item, "indicador_facturacion"))

        if indicador in TASAS_ITBIS:
            tasa = TASAS_ITBIS[indicador]
            if indicador_monto_gravado == 1:
                base = _centavos(monto / (1 + tasa))
            else:
                base = monto
            itbis = _centavos(base * tasa)

            monto_gravado += base
            total_itbis += itbis
            base_por_indicador[indicador] = (
                base_por_indicador.get(indicador, Decimal("0")) + base
            )
            itbis_por_indicador[indicador] = (
                itbis_por_indicador.get(indicador, Decimal("0")) + itbis
            )
        elif indicador == INDICADOR_EXENTO:
            monto_exento += monto

    adicional = _centavos(monto_impuesto_adicional)

    return TotalesEcf(
        monto_gravado_total=_centavos(monto_gravado),
        monto_exento=_centavos(monto_exento),
        total_itbis=_centavos(total_itbis),
        monto_impuesto_adicional=adicional,
        monto_total=_centavos(monto_gravado + monto_exento + total_itbis + adicional),
        base_por_indicador=base_por_indicador,
        itbis_por_indicador=itbis_por_indicador,
    )
