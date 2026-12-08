from django.db import migrations

SQL_UPDATE_TRIGGERS = """
-- Actualizar función para permitir transiciones legítimas pero blindar columnas fiscales
CREATE OR REPLACE FUNCTION prevent_comprobante_update()
RETURNS TRIGGER AS $$
BEGIN
    -- Estados terminales inmutables
    IF OLD.estado IN ('ACEPTADO', 'ANULADO') THEN
        RAISE EXCEPTION
            'Comprobante % está en estado % y no puede ser modificado.',
            OLD.id, OLD.estado;
    END IF;

    -- Estados enviados/procesados: las columnas fiscales son inmutables
    IF OLD.estado IN ('EMITIDO', 'RECHAZADO') THEN
        IF (OLD.empresa_id IS DISTINCT FROM NEW.empresa_id) OR
           (OLD.tipo_ecf IS DISTINCT FROM NEW.tipo_ecf) OR
           (OLD.encf IS DISTINCT FROM NEW.encf) OR
           (OLD.fecha_emision IS DISTINCT FROM NEW.fecha_emision) OR
           (OLD.monto_total IS DISTINCT FROM NEW.monto_total) OR
           (OLD.monto_gravado IS DISTINCT FROM NEW.monto_gravado) OR
           (OLD.monto_exento IS DISTINCT FROM NEW.monto_exento) OR
           (OLD.monto_itbis IS DISTINCT FROM NEW.monto_itbis) OR
           (OLD.cliente_id IS DISTINCT FROM NEW.cliente_id) THEN
            RAISE EXCEPTION
                'No se pueden modificar los datos fiscales del comprobante % en estado %.',
                OLD.id, OLD.estado;
        END IF;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

-- Detalle inmutable si el padre está EMITIDO, ACEPTADO, RECHAZADO o ANULADO
CREATE OR REPLACE FUNCTION prevent_detalle_update()
RETURNS TRIGGER AS $$
DECLARE
    estado_padre VARCHAR(15);
BEGIN
    SELECT estado INTO estado_padre FROM comprobantes WHERE id = OLD.comprobante_id;
    IF estado_padre IN ('EMITIDO', 'ACEPTADO', 'RECHAZADO', 'ANULADO') THEN
        RAISE EXCEPTION
            'No se puede modificar el detalle del comprobante % en estado %.',
            OLD.comprobante_id, estado_padre;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

-- Impedir DELETE de comprobantes en estados enviados o terminales
CREATE OR REPLACE FUNCTION prevent_comprobante_delete()
RETURNS TRIGGER AS $$
BEGIN
    IF OLD.estado IN ('EMITIDO', 'ACEPTADO', 'RECHAZADO', 'ANULADO') THEN
        RAISE EXCEPTION
            'Comprobante % en estado % no puede ser eliminado.',
            OLD.id, OLD.estado;
    END IF;
    RETURN OLD;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_comprobante_delete_immutable ON comprobantes;
CREATE TRIGGER trg_comprobante_delete_immutable
    BEFORE DELETE ON comprobantes
    FOR EACH ROW EXECUTE FUNCTION prevent_comprobante_delete();
"""

SQL_REVERT_TRIGGERS = """
DROP TRIGGER IF EXISTS trg_comprobante_delete_immutable ON comprobantes;
DROP FUNCTION IF EXISTS prevent_comprobante_delete();

CREATE OR REPLACE FUNCTION prevent_comprobante_update()
RETURNS TRIGGER AS $$
BEGIN
    IF OLD.estado IN ('ACEPTADO', 'ANULADO') THEN
        RAISE EXCEPTION
            'Comprobante % está en estado % y no puede ser modificado.',
            OLD.id, OLD.estado;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE OR REPLACE FUNCTION prevent_detalle_update()
RETURNS TRIGGER AS $$
DECLARE
    estado_padre VARCHAR(15);
BEGIN
    SELECT estado INTO estado_padre FROM comprobantes WHERE id = OLD.comprobante_id;
    IF estado_padre IN ('ACEPTADO', 'ANULADO') THEN
        RAISE EXCEPTION
            'No se puede modificar el detalle del comprobante % en estado %.',
            OLD.comprobante_id, estado_padre;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
"""


class Migration(migrations.Migration):

    dependencies = [
        ('comprobantes', '0008_comprobante_celery_task_id_comprobante_estado_dgii_and_more'),
    ]

    operations = [
        migrations.RunSQL(
            sql=SQL_UPDATE_TRIGGERS,
            reverse_sql=SQL_REVERT_TRIGGERS,
        ),
    ]
