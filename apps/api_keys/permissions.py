from rest_framework import permissions

from .models import ApiKey

COMPROBANTE_ACTION_SCOPES = {
    "list": "comprobantes:consultar",
    "retrieve": "comprobantes:consultar",
    "create": "comprobantes:crear",
    "partial_update": "comprobantes:modificar",
    "update": "comprobantes:modificar",
    "destroy": "comprobantes:anular",
    "emitir": "comprobantes:emitir",
    "reintentar": "comprobantes:reintentar",
    "consultar_dgii": "comprobantes:consultar_dgii",
}


class HasApiKeyScope(permissions.BasePermission):
    """
    Valida que la API Key autenticada posea el scope requerido para la vista/acción.
    Permite pasar peticiones no autenticadas por ApiKey (ej. JWT) para que
    otros permisos de la vista resuelvan su autorización.
    """

    message = "No tiene permisos suficientes para esta operación."

    def has_permission(self, request, view):
        if not isinstance(request.auth, ApiKey):
            return True

        scope_map = getattr(view, "scope_map", None)
        if scope_map is not None:
            action = getattr(view, "action", None)
            required_scope = scope_map.get(action)
            if not required_scope:
                return False
            return request.auth.tiene_scope(required_scope)

        required_scope = getattr(view, "required_scope", None)
        if required_scope:
            return request.auth.tiene_scope(required_scope)

        return True
