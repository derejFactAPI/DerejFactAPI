from django.db import migrations, models
from django.db.models import Count


def _desactivar_duplicados_activos(apps, schema_editor):
    """
    Defensivo: si por cualquier motivo existen varios tokens activos para el
    mismo (empresa, ambiente), conserva el más reciente y desactiva el resto.

    El orden importa: esta operación corre después de eliminar el antiguo
    unique_together y antes de crear el UniqueConstraint parcial.
    """
    TokenDGII = apps.get_model("empresas", "TokenDGII")
    duplicados = (
        TokenDGII.objects
        .filter(activo=True)
        .values("empresa_id", "ambiente")
        .annotate(total=Count("id"))
        .filter(total__gt=1)
    )
    for grupo in duplicados:
        ids = list(
            TokenDGII.objects
            .filter(
                empresa_id=grupo["empresa_id"],
                ambiente=grupo["ambiente"],
                activo=True,
            )
            .order_by("-creado_at", "-id")
            .values_list("id", flat=True)
        )
        TokenDGII.objects.filter(id__in=ids[1:]).update(activo=False)


def _consolidar_inactivos_para_reversa(apps, schema_editor):
    """
    Reversa simétrica: el unique_together legado solo admite un registro por
    (empresa, ambiente, activo). Antes de restaurarlo, conserva el token
    inactivo más reciente de cada grupo y elimina los duplicados históricos.
    """
    TokenDGII = apps.get_model("empresas", "TokenDGII")
    duplicados = (
        TokenDGII.objects
        .filter(activo=False)
        .values("empresa_id", "ambiente")
        .annotate(total=Count("id"))
        .filter(total__gt=1)
    )
    for grupo in duplicados:
        ids = list(
            TokenDGII.objects
            .filter(
                empresa_id=grupo["empresa_id"],
                ambiente=grupo["ambiente"],
                activo=False,
            )
            .order_by("-creado_at", "-id")
            .values_list("id", flat=True)
        )
        TokenDGII.objects.filter(id__in=ids[1:]).delete()


class Migration(migrations.Migration):

    dependencies = [
        ("empresas", "0004_fase1_onboarding_bloqueado"),
    ]

    operations = [
        # 1) Eliminar primero la restricción antigua que impide el historial.
        migrations.AlterUniqueTogether(
            name="tokendgii",
            unique_together=set(),
        ),
        # 2) "simulado" también es un ambiente válido para el token.
        migrations.AlterField(
            model_name="tokendgii",
            name="ambiente",
            field=models.CharField(
                choices=[
                    ("testecf", "Desarrollo / Test"),
                    ("certecf", "Certificación"),
                    ("ecf", "Producción"),
                    ("simulado", "Simulado"),
                ],
                max_length=20,
            ),
        ),
        # 3) Defensivo ante duplicados activos / consolidación en reversa.
        migrations.RunPython(
            _desactivar_duplicados_activos,
            _consolidar_inactivos_para_reversa,
        ),
        # 4) Garantía final: un único activo por (empresa, ambiente).
        migrations.AddConstraint(
            model_name="tokendgii",
            constraint=models.UniqueConstraint(
                condition=models.Q(("activo", True)),
                fields=("empresa", "ambiente"),
                name="uq_token_dgii_activo_empresa_ambiente",
            ),
        ),
    ]
