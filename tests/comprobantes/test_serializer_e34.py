"""F1/E34 — Validaciones de la nota de crédito en el serializer."""
from datetime import datetime, timezone as dt_timezone
from decimal import Decimal

import pytest
from rest_framework.exceptions import ValidationError

from comprobantes.models import Comprobante
from comprobantes.serializers import ComprobanteCreateSerializer
from empresas.models import Empresa


@pytest.fixture
def empresa(db):
    return Empresa.objects.create(
        rnc="99999999999",
        razon_social="Test Empresa DGII",
        ambiente=Empresa.AMBIENTE_TEST,
        estado=Empresa.ESTADO_ACTIVA,
    )


def _referencia(empresa):
    return Comprobante.objects.create(
        empresa=empresa,
        tipo_ecf=31,
        encf="E310000000009",
        fecha_emision=datetime(2026, 12, 8, 14, 35, tzinfo=dt_timezone.utc),
        monto_total=Decimal("1180.00"),
    )


def _attrs(referencia, **extra):
    base = {
        "tipo_ecf": 34,
        "comprobante_referencia": referencia,
        "codigo_modificacion": 3,
    }
    base.update(extra)
    return base


@pytest.mark.django_db
class TestSerializerE34:
    def test_acepta_referencia_de_la_misma_empresa(self, empresa):
        serializer = ComprobanteCreateSerializer(context={"empresa": empresa})

        serializer._validar_nota_modificacion(_attrs(_referencia(empresa)))

    def test_exige_comprobante_referencia(self, empresa):
        serializer = ComprobanteCreateSerializer(context={"empresa": empresa})

        with pytest.raises(ValidationError, match="comprobante_referencia"):
            serializer._validar_nota_modificacion(_attrs(None))

    def test_exige_codigo_modificacion(self, empresa):
        serializer = ComprobanteCreateSerializer(context={"empresa": empresa})
        referencia = _referencia(empresa)

        with pytest.raises(ValidationError, match="codigo_modificacion"):
            serializer._validar_nota_modificacion(_attrs(referencia, codigo_modificacion=None))

    def test_codigo_modificacion_fuera_de_rango(self, empresa):
        serializer = ComprobanteCreateSerializer(context={"empresa": empresa})
        referencia = _referencia(empresa)

        with pytest.raises(ValidationError, match="codigo_modificacion"):
            serializer._validar_nota_modificacion(_attrs(referencia, codigo_modificacion=6))

    def test_referencia_de_otra_empresa_falla(self, empresa):
        otra = Empresa.objects.create(
            rnc="88888888888",
            razon_social="Otra Empresa SRL",
            ambiente=Empresa.AMBIENTE_TEST,
            estado=Empresa.ESTADO_ACTIVA,
        )
        serializer = ComprobanteCreateSerializer(context={"empresa": empresa})

        with pytest.raises(ValidationError, match="misma empresa"):
            serializer._validar_nota_modificacion(_attrs(_referencia(otra)))
