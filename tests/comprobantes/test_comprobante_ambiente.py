"""Tests en rojo para 004: Comprobante.ambiente, migración 0013, Empresa.ambiente y rechazo en servicios."""
from datetime import datetime, timezone as dt_timezone
from decimal import Decimal
from unittest.mock import patch

import pytest
from django.core.exceptions import ValidationError
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import override_settings

from comprobantes.models import Comprobante
from comprobantes.serializers import ComprobanteCreateSerializer, ComprobanteReadSerializer
from empresas.models import Empresa
from empresas.serializers import EmpresaWriteSerializer


@pytest.mark.django_db
class TestComprobanteYEmpresaAmbiente:
    def test_nuevo_comprobante_toma_dgii_ambiente_e_ignora_empresa_ambiente(self):
        empresa = Empresa.objects.create(
            rnc="131793916",
            razon_social="Empresa Demo SRL",
            ambiente=Empresa.AMBIENTE_PROD,
            estado=Empresa.ESTADO_ACTIVA,
        )
        with override_settings(DGII_AMBIENTE="testecf"):
            comp = Comprobante.objects.create(
                empresa=empresa,
                tipo_ecf=32,
                rnc_emisor=empresa.rnc,
                monto_gravado=Decimal("0.00"),
                monto_exento=Decimal("100.00"),
                monto_itbis=Decimal("0.00"),
                monto_total=Decimal("100.00"),
            )
        assert comp.ambiente == "testecf"

    def test_save_bloquea_cambio_de_ambiente_en_emitido_y_rechazado(self):
        empresa = Empresa.objects.create(
            rnc="131793917",
            razon_social="Empresa Protegida SRL",
            estado=Empresa.ESTADO_ACTIVA,
        )
        for estado in (Comprobante.ESTADO_EMITIDO, Comprobante.ESTADO_RECHAZADO):
            comp = Comprobante.objects.create(
                empresa=empresa,
                tipo_ecf=32,
                rnc_emisor=empresa.rnc,
                monto_exento=Decimal("100.00"),
                monto_total=Decimal("100.00"),
                estado=estado,
                estado_dgii=Comprobante.ESTADO_DGII_ENVIADO,
                ambiente="testecf",
            )
            comp.ambiente = "certecf"
            with pytest.raises(ValidationError):
                comp.save()

    def test_serializers_comprobante_ambiente_solo_lectura_y_empresa_ignora_ambiente(self):
        assert "ambiente" in ComprobanteCreateSerializer.Meta.read_only_fields
        assert "ambiente" in ComprobanteReadSerializer.Meta.fields
        assert "ambiente" in ComprobanteReadSerializer.Meta.read_only_fields

        empresa = Empresa.objects.create(
            rnc="131793918",
            razon_social="Empresa RO SRL",
            ambiente="testecf",
            estado=Empresa.ESTADO_ACTIVA,
        )
        serializer = EmpresaWriteSerializer(
            instance=empresa,
            data={"razon_social": "Empresa RO SRL", "ambiente": "ecf"},
            partial=True,
        )
        assert serializer.is_valid(), serializer.errors
        serializer.save()
        empresa.refresh_from_db()
        assert empresa.ambiente == "testecf"

    def test_emitir_y_consultar_rechazan_comprobante_de_otro_ambiente(self):
        from dgii.models import EstadoAmbienteDGII
        from dgii.services import consultar_estado, emitir_ecf
        from dgii.utils.ambientes import CandadoAmbienteError, limpiar_cache_candado

        empresa = Empresa.objects.create(
            rnc="131793919",
            razon_social="Empresa Mismatch SRL",
            estado=Empresa.ESTADO_ACTIVA,
        )
        EstadoAmbienteDGII.objects.create(ambiente_actual="certecf")
        limpiar_cache_candado()

        comp = Comprobante.objects.create(
            empresa=empresa,
            tipo_ecf=31,
            encf="E310000000001",
            rnc_emisor=empresa.rnc,
            rnc_comprador="101000002",
            razon_social_comprador="Cliente Demo",
            monto_gravado=Decimal("100.00"),
            monto_itbis=Decimal("18.00"),
            monto_total=Decimal("118.00"),
            track_id_dgii="TRK-1",
            ambiente="testecf",
        )

        with override_settings(DGII_AMBIENTE="certecf"):
            with patch("dgii.services.DgiiClient") as cliente:
                with pytest.raises(CandadoAmbienteError):
                    emitir_ecf(str(comp.id))
                with pytest.raises(CandadoAmbienteError):
                    consultar_estado(str(comp.id))
                cliente.assert_not_called()


@pytest.mark.django_db(transaction=True)
class TestMigracion0013ComprobanteAmbiente:
    def test_migracion_0013_backfill_sin_disparar_trigger_0009_y_drop_default(self):
        empresa = Empresa.objects.create(
            rnc="131793920",
            razon_social="Empresa Migracion SRL",
            ambiente="ecf",  # debe ser ignorado en backfill
            estado=Empresa.ESTADO_ACTIVA,
        )

        executor = MigrationExecutor(connection)
        migrate_from = [("comprobantes", "0012_comprobante_fecha_hora_firma")]
        migrate_to = [("comprobantes", "0013_comprobante_ambiente")]

        # Revertir comprobantes a 0012 (ejercita también reverse_sql de 0013)
        executor.migrate(migrate_from)
        old_apps = executor.loader.project_state(migrate_from).apps
        ComprobanteOld = old_apps.get_model("comprobantes", "Comprobante")

        comp_aceptado = ComprobanteOld.objects.create(
            empresa_id=empresa.pk,
            tipo_ecf=32,
            rnc_emisor=empresa.rnc,
            fecha_emision=datetime(2026, 12, 8, tzinfo=dt_timezone.utc),
            monto_total=Decimal("100.00"),
            estado="ACEPTADO",
        )
        comp_anulado = ComprobanteOld.objects.create(
            empresa_id=empresa.pk,
            tipo_ecf=32,
            rnc_emisor=empresa.rnc,
            fecha_emision=datetime(2026, 12, 8, tzinfo=dt_timezone.utc),
            monto_total=Decimal("100.00"),
            estado="ANULADO",
        )

        executor.loader.build_graph()
        with override_settings(DGII_AMBIENTE="testecf"):
            executor.migrate(migrate_to)

        new_apps = executor.loader.project_state(migrate_to).apps
        ComprobanteNew = new_apps.get_model("comprobantes", "Comprobante")
        assert ComprobanteNew.objects.get(pk=comp_aceptado.pk).ambiente == "testecf"
        assert ComprobanteNew.objects.get(pk=comp_anulado.pk).ambiente == "testecf"

        # Verificar que la columna no conservó DEFAULT en PostgreSQL
        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT column_default
                FROM information_schema.columns
                WHERE table_name = 'comprobantes' AND column_name = 'ambiente'
                """
            )
            row = cursor.fetchone()
            assert row is not None and row[0] is None
