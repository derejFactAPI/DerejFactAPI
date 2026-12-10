"""System checks de Django para configuración y candado de ambiente DGII."""
from django.core.checks import Error, Tags, register
from django.core.exceptions import ImproperlyConfigured
from django.db import DEFAULT_DB_ALIAS, DatabaseError, connections

from dgii.exceptions import CandadoAmbienteError
from dgii.utils.ambientes import validar_configuracion_dgii, verificar_candado_en_arranque


@register(Tags.compatibility)
def check_ambiente_dgii(app_configs, **kwargs):
    errores = []
    try:
        validar_configuracion_dgii()
    except ImproperlyConfigured as exc:
        errores.append(
            Error(
                str(exc),
                id="dgii.E001",
            )
        )
        return errores

    try:
        connections[DEFAULT_DB_ALIAS].ensure_connection()
        verificar_candado_en_arranque()
    except CandadoAmbienteError as exc:
        errores.append(
            Error(
                str(exc),
                id="dgii.E003",
            )
        )
    except DatabaseError:
        # Si la BD aún no es alcanzable o no ha corrido migrate, no bloquear `check`/`migrate`.
        pass

    return errores
