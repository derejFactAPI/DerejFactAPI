# Generated manually for unit 004 (Ambientes DGII).
from django.db import migrations, models

import dgii.utils.ambientes


class _AddComprobanteAmbienteSQL(migrations.RunSQL):
    """
    Backfill con el DGII_AMBIENTE de la instancia (no empresa.ambiente) mediante
    ADD COLUMN ... DEFAULT seguido de DROP DEFAULT.

    Decisión de diseño: se evita `UPDATE comprobantes SET ambiente = ...` porque
    el trigger SQL `0009` (`trg_comprobante_immutable` / `prevent_comprobante_update`)
    rechaza cualquier UPDATE sobre comprobantes en estado ACEPTADO o ANULADO.
    Con `ADD COLUMN ... DEFAULT` PostgreSQL asigna el valor en catálogo sin
    disparar triggers BEFORE UPDATE, y `DROP DEFAULT` deja la columna alineada
    con el modelo Django (default en Python, sin DEFAULT permanente en BD).
    """

    def database_forwards(self, app_label, schema_editor, from_state, to_state):
        ambiente = dgii.utils.ambientes.get_dgii_ambiente()
        if ambiente not in {"simulado", "testecf", "certecf", "ecf"}:
            raise ValueError(f"DGII_AMBIENTE inválido en migración 0013: {ambiente!r}")
        self.sql = [
            f"ALTER TABLE comprobantes ADD COLUMN ambiente varchar(20) NOT NULL DEFAULT '{ambiente}';",
            "ALTER TABLE comprobantes ALTER COLUMN ambiente DROP DEFAULT;",
        ]
        super().database_forwards(app_label, schema_editor, from_state, to_state)


class Migration(migrations.Migration):

    dependencies = [
        ("comprobantes", "0012_comprobante_fecha_hora_firma"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.AddField(
                    model_name="comprobante",
                    name="ambiente",
                    field=models.CharField(
                        choices=[
                            ("simulado", "Simulado"),
                            ("testecf", "Test"),
                            ("certecf", "Certificación"),
                            ("ecf", "Producción"),
                        ],
                        default=dgii.utils.ambientes.get_dgii_ambiente,
                        help_text="Ambiente DGII de la instancia en que se creó/emitió el comprobante.",
                        max_length=20,
                    ),
                ),
            ],
            database_operations=[
                _AddComprobanteAmbienteSQL(
                    sql=migrations.RunSQL.noop,
                    reverse_sql="ALTER TABLE comprobantes DROP COLUMN IF EXISTS ambiente;",
                ),
            ],
        ),
    ]
