"""Cálculo único de totales de e-CF: helper compartido y caracterización del serializer."""
from decimal import Decimal
from types import SimpleNamespace

import pytest
from rest_framework.exceptions import ValidationError

from comprobantes.serializers import ComprobanteCreateSerializer
from comprobantes.totals import TASAS_ITBIS, calcular_totales


def _item(monto, indicador=1):
    return {"monto_item": Decimal(monto), "indicador_facturacion": indicador}


class TestSerializerTotalesSinCambios:
    """Fija el comportamiento de `_validar_totales` para que el refactor no lo altere."""

    def _validar(self, detalles, monto_total, *, incluido=0, adicional="0"):
        ComprobanteCreateSerializer()._validar_totales(
            {
                "detalles": detalles,
                "monto_total": Decimal(monto_total),
                "indicador_monto_gravado": incluido,
                "monto_impuesto_adicional": Decimal(adicional),
            }
        )

    def test_acepta_18_por_ciento(self):
        self._validar([_item("1000.00")], "1180.00")

    def test_acepta_montos_con_itbis_incluido(self):
        self._validar([_item("1180.00")], "1180.00", incluido=1)

    def test_acepta_16_por_ciento(self):
        self._validar([_item("1000.00", 2)], "1160.00")

    def test_acepta_exento(self):
        self._validar([_item("1000.00", 4)], "1000.00")

    def test_acepta_impuesto_adicional(self):
        self._validar([_item("1000.00")], "1230.00", adicional="50.00")

    def test_rechaza_total_incorrecto(self):
        with pytest.raises(ValidationError) as exc:
            self._validar([_item("1000.00")], "1000.00")

        assert "no coincide" in str(exc.value)

    def test_redondeo_half_up_en_itbis(self):
        # 0.25 * 18% = 0.045 -> ROUND_HALF_UP = 0.05 (HALF_EVEN daría 0.04)
        self._validar([_item("0.25")], "0.30")


class TestCalcularTotales:
    def test_tasas_del_xsd(self):
        assert TASAS_ITBIS == {
            1: Decimal("0.18"),
            2: Decimal("0.16"),
            3: Decimal("0.00"),
        }

    def test_desglose_por_tasa(self):
        totales = calcular_totales(
            [_item("1000.00", 1), _item("500.00", 2), _item("200.00", 4)]
        )

        assert totales.base_por_indicador[1] == Decimal("1000.00")
        assert totales.itbis_por_indicador[1] == Decimal("180.00")
        assert totales.base_por_indicador[2] == Decimal("500.00")
        assert totales.itbis_por_indicador[2] == Decimal("80.00")
        assert totales.monto_gravado_total == Decimal("1500.00")
        assert totales.total_itbis == Decimal("260.00")
        assert totales.monto_exento == Decimal("200.00")
        assert totales.monto_total == Decimal("1960.00")

    def test_montos_con_itbis_incluido(self):
        totales = calcular_totales([_item("1180.00")], indicador_monto_gravado=1)

        assert totales.base_por_indicador[1] == Decimal("1000.00")
        assert totales.itbis_por_indicador[1] == Decimal("180.00")
        assert totales.monto_total == Decimal("1180.00")

    def test_redondeo_half_up(self):
        totales = calcular_totales([_item("0.25")])

        assert totales.itbis_por_indicador[1] == Decimal("0.05")
        assert totales.monto_total == Decimal("0.30")

    def test_acepta_objetos_con_atributos(self):
        totales = calcular_totales(
            [SimpleNamespace(monto_item=Decimal("1000.00"), indicador_facturacion=1)]
        )

        assert totales.monto_total == Decimal("1180.00")

    def test_serializer_y_helper_coinciden(self):
        detalles = [_item("1000.00", 1), _item("500.00", 2), _item("200.00", 4)]
        totales = calcular_totales(detalles)

        ComprobanteCreateSerializer()._validar_totales(
            {
                "detalles": detalles,
                "monto_total": totales.monto_total,
                "indicador_monto_gravado": 0,
                "monto_impuesto_adicional": Decimal("0"),
            }
        )
