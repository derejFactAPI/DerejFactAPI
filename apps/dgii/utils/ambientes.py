"""
Configuración de ambientes DGII, mapa centralizado de rutas y candado de instancia.

NOTA DE RIESGO (Sandbox DGII):
No está confirmado si el servidor DGII distingue mayúsculas y minúsculas en los
segmentos de servicio/ruta. Toda la capitalización de rutas DGII queda centralizada
en `RUTAS_DGII` dentro de este módulo para poder ajustarla en un único lugar tras
verificarla en `testecf`.
"""
import logging
import os
import threading
from urllib.parse import urlencode, urlsplit

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.db import DEFAULT_DB_ALIAS, DatabaseError, connections, transaction

from dgii.exceptions import CandadoAmbienteError, OperacionDgiiPendienteError

logger = logging.getLogger(__name__)

AMBIENTE_SIMULADO = "simulado"
AMBIENTE_TEST = "testecf"
AMBIENTE_CERT = "certecf"
AMBIENTE_PROD = "ecf"

AMBIENTES_DGII = (
    AMBIENTE_SIMULADO,
    AMBIENTE_TEST,
    AMBIENTE_CERT,
    AMBIENTE_PROD,
)

AMBIENTES_DGII_CHOICES = [
    (AMBIENTE_SIMULADO, "Simulado"),
    (AMBIENTE_TEST, "Test"),
    (AMBIENTE_CERT, "Certificación"),
    (AMBIENTE_PROD, "Producción"),
]

CLASE_SIMULADO = "SIMULADO"
CLASE_NO_PRODUCTIVO = "NO_PRODUCTIVO"
CLASE_PRODUCTIVO = "PRODUCTIVO"

CLASES_AMBIENTE = {
    AMBIENTE_SIMULADO: CLASE_SIMULADO,
    AMBIENTE_TEST: CLASE_NO_PRODUCTIVO,
    AMBIENTE_CERT: CLASE_NO_PRODUCTIVO,
    AMBIENTE_PROD: CLASE_PRODUCTIVO,
}

AMBIENTES_NO_PRODUCTIVOS = {AMBIENTE_TEST, AMBIENTE_CERT}
LOOPBACK_HOSTS = {"127.0.0.1", "localhost"}

HOST_ECF_DGII = "https://ecf.dgii.gov.do"
HOST_FC_DGII = "https://fc.dgii.gov.do"

# Mapa único y centralizado de rutas y capitalización DGII.
RUTAS_DGII = {
    "semilla": {
        "method": "GET",
        "path": "/autenticacion/api/autenticacion/semilla",
        "host": HOST_ECF_DGII,
        "estado": "CONFIRMADA",
    },
    "validar_semilla": {
        "method": "POST",
        "path": "/autenticacion/api/autenticacion/validarsemilla",
        "host": HOST_ECF_DGII,
        "estado": "CONFIRMADA",
    },
    "recepcion_ecf": {
        "method": "POST",
        "path": "/recepcion/api/facturaselectronicas",
        "host": HOST_ECF_DGII,
        "estado": "CONFIRMADA",
    },
    "consulta_resultado": {
        "method": "GET",
        "path": "/consultaresultado/api/consultas/estado",
        "host": HOST_ECF_DGII,
        "estado": "CONFIRMADA",
    },
    "consulta_estado": {
        "method": "GET",
        "path": None,
        "prefijo": "consultaestado",
        "host": HOST_ECF_DGII,
        "estado": "PENDIENTE_OPENAPI",
        "nota": "Operación pendiente de confirmar con la especificación OpenAPI oficial de DGII.",
    },
    "consulta_trackids": {
        "method": "GET",
        "path": None,
        "prefijo": "consultatrackids",
        "host": HOST_ECF_DGII,
        "estado": "PENDIENTE_OPENAPI",
        "nota": "Operación pendiente de confirmar con la especificación OpenAPI oficial de DGII.",
    },
    "recepcion_fc": {
        "method": "POST",
        "path": None,
        "prefijo": "recepcionfc",
        "host": HOST_FC_DGII,
        "estado": "RESERVADA_F7",
        "nota": "Reservada para emisión RFCE en F7; no implementada en esta unidad.",
    },
}

_UNSET = object()
_CANDADO_LOCK = threading.Lock()
# Caché por proceso: {(pid, db_id, ambiente_settings): ambiente_verificado}
_CANDADO_CACHE: dict[tuple[int, str, str], str] = {}


def clase_para_ambiente(ambiente: str) -> str:
    if ambiente not in CLASES_AMBIENTE:
        raise ImproperlyConfigured(
            f"DGII_AMBIENTE inválido: {ambiente!r}. Valores válidos: {', '.join(AMBIENTES_DGII)}."
        )
    return CLASES_AMBIENTE[ambiente]


def validar_url_simulado(url: str) -> str:
    """Exige URL HTTP/HTTPS apuntando exclusivamente a 127.0.0.1 o localhost."""
    if not isinstance(url, str) or not url.strip():
        raise ImproperlyConfigured(
            "DGII_SIMULADO_URL es obligatoria cuando DGII_AMBIENTE='simulado'."
        )
    limpia = url.strip()
    parsed = urlsplit(limpia)
    if parsed.scheme not in ("http", "https"):
        raise ImproperlyConfigured(
            f"DGII_SIMULADO_URL debe usar esquema http o https (recibido: {limpia!r})."
        )
    if parsed.username is not None or parsed.password is not None:
        raise ImproperlyConfigured(
            "DGII_SIMULADO_URL no debe incluir credenciales embebidas."
        )
    try:
        _ = parsed.port
    except ValueError as exc:
        raise ImproperlyConfigured(f"Puerto inválido en DGII_SIMULADO_URL: {exc}") from exc

    host = (parsed.hostname or "").lower()
    if host not in LOOPBACK_HOSTS:
        raise ImproperlyConfigured(
            f"DGII_SIMULADO_URL debe apuntar a loopback (127.0.0.1 o localhost); recibido: {host!r}."
        )
    if parsed.query or parsed.fragment or (parsed.path and parsed.path != "/"):
        raise ImproperlyConfigured(
            "DGII_SIMULADO_URL debe ser una URL base sin path, query ni fragmento."
        )
    return limpia.rstrip("/")


def validar_configuracion_dgii(ambiente=_UNSET, simulado_url=_UNSET) -> tuple[str, str]:
    """
    Valida `DGII_AMBIENTE` y `DGII_SIMULADO_URL` sin tocar la base de datos.
    """
    if ambiente is _UNSET:
        ambiente = getattr(settings, "DGII_AMBIENTE", None)
    if simulado_url is _UNSET:
        simulado_url = getattr(settings, "DGII_SIMULADO_URL", "")

    if not isinstance(ambiente, str) or ambiente not in AMBIENTES_DGII:
        raise ImproperlyConfigured(
            f"DGII_AMBIENTE inválido o ausente: {ambiente!r}. "
            f"Valores permitidos: {', '.join(AMBIENTES_DGII)}."
        )

    url_validada = ""
    if ambiente == AMBIENTE_SIMULADO or (isinstance(simulado_url, str) and simulado_url.strip()):
        url_validada = validar_url_simulado(simulado_url or "")

    return ambiente, url_validada


def get_dgii_ambiente() -> str:
    ambiente, _ = validar_configuracion_dgii()
    return ambiente


def base_url_para_ambiente(ambiente: str | None = None) -> str:
    amb_activo, url_sim = validar_configuracion_dgii(
        ambiente=ambiente if ambiente is not None else _UNSET
    )
    if amb_activo == AMBIENTE_SIMULADO:
        return url_sim
    return f"{HOST_ECF_DGII}/{amb_activo}"


def resolver_ruta_dgii(
    operacion: str,
    *,
    ambiente: str | None = None,
    query_params: dict | None = None,
) -> tuple[str, str, str]:
    """
    Resuelve `(method, endpoint_relativo, url_completa)` desde el mapa centralizado.
    Falla explícitamente para operaciones pendientes de OpenAPI o reservadas.
    """
    if operacion not in RUTAS_DGII:
        raise ValueError(f"Operación DGII desconocida en mapa de rutas: {operacion!r}")

    spec = RUTAS_DGII[operacion]
    estado = spec["estado"]
    if estado == "PENDIENTE_OPENAPI":
        raise OperacionDgiiPendienteError(
            f"Operación DGII '{spec.get('prefijo', operacion)}' no disponible: "
            f"{spec['nota']}"
        )
    if estado != "CONFIRMADA":
        raise OperacionDgiiPendienteError(
            f"Operación DGII '{spec.get('prefijo', operacion)}' reservada ({estado}): "
            f"{spec['nota']}"
        )

    base_url = base_url_para_ambiente(ambiente=ambiente)
    endpoint = spec["path"]
    if query_params:
        endpoint = f"{endpoint}?{urlencode(query_params)}"
    return spec["method"], endpoint, f"{base_url}{endpoint}"


def _db_cache_id() -> str:
    conn = connections[DEFAULT_DB_ALIAS]
    name = conn.settings_dict.get("NAME", "")
    return str(name)


def limpiar_cache_candado() -> None:
    with _CANDADO_LOCK:
        _CANDADO_CACHE.clear()


def _error_candado(actual: str, destino: str) -> CandadoAmbienteError:
    clase_actual = clase_para_ambiente(actual)
    clase_destino = clase_para_ambiente(destino)
    if clase_actual == CLASE_NO_PRODUCTIVO and clase_destino == CLASE_NO_PRODUCTIVO:
        return CandadoAmbienteError(
            f"Candado de ambiente bloqueado: la base de datos está fijada en '{actual}', "
            f"pero DGII_AMBIENTE='{destino}'. Para cambiar entre testecf y certecf ejecute "
            f"`python manage.py cambiar_ambiente_dgii {destino} --motivo \"...\" --confirmar`."
        )
    return CandadoAmbienteError(
        f"Candado de ambiente violado: la base de datos pertenece a '{actual}' "
        f"({clase_actual}) y DGII_AMBIENTE='{destino}' ({clase_destino}). "
        f"No se permite cambiar entre clases ni desde/hacia 'ecf' sobre la misma base."
    )


def asegurar_candado_ambiente(*, usar_cache: bool = True) -> str:
    """
    Garantiza que `settings.DGII_AMBIENTE` coincide con el candado en BD antes de
    cualquier llamada DGII. Usa caché por proceso tras validar en BD.
    """
    from dgii.models import EstadoAmbienteDGII, HistorialCambioAmbienteDGII

    ambiente_settings, _ = validar_configuracion_dgii()
    cache_key = (os.getpid(), _db_cache_id(), ambiente_settings)

    if usar_cache:
        with _CANDADO_LOCK:
            if cache_key in _CANDADO_CACHE:
                return _CANDADO_CACHE[cache_key]

    with transaction.atomic():
        estado = (
            EstadoAmbienteDGII.objects
            .select_for_update()
            .filter(singleton_key=1)
            .first()
        )
        if estado is None:
            estado = EstadoAmbienteDGII.objects.create(
                singleton_key=1,
                ambiente_actual=ambiente_settings,
            )
            HistorialCambioAmbienteDGII.objects.create(
                ambiente_anterior="",
                ambiente_nuevo=ambiente_settings,
                clase_anterior="",
                clase_nueva=clase_para_ambiente(ambiente_settings),
                motivo="Inicialización automática del candado de ambiente DGII.",
                ejecutado_por="sistema",
            )
        elif estado.ambiente_actual != ambiente_settings:
            raise _error_candado(estado.ambiente_actual, ambiente_settings)

    with _CANDADO_LOCK:
        _CANDADO_CACHE[cache_key] = ambiente_settings
    return ambiente_settings


def verificar_candado_en_arranque() -> None:
    """
    Hook seguro de arranque para Gunicorn (`wsgi.py`) y Celery (`celery.py`).
    Valida configuración y verifica coincidencia si la tabla de candado ya existe.
    """
    from dgii.models import EstadoAmbienteDGII

    ambiente_settings, _ = validar_configuracion_dgii()
    try:
        conn = connections[DEFAULT_DB_ALIAS]
        tablas = conn.introspection.table_names()
        if EstadoAmbienteDGII._meta.db_table not in tablas:
            return
        estado = EstadoAmbienteDGII.objects.filter(singleton_key=1).first()
    except DatabaseError:
        return

    if estado is not None and estado.ambiente_actual != ambiente_settings:
        raise _error_candado(estado.ambiente_actual, ambiente_settings)


def cambiar_ambiente_instancia(
    destino: str,
    *,
    motivo: str,
    confirmar: bool,
    ejecutado_por: str = "",
) -> tuple[str, str]:
    """
    Cambia el candado de instancia exclusivamente entre `testecf` y `certecf`,
    desactiva tokens activos del ambiente anterior y registra auditoría en `dgii`.
    """
    from dgii.models import EstadoAmbienteDGII, HistorialCambioAmbienteDGII
    from empresas.models import TokenDGII

    if not confirmar:
        raise CandadoAmbienteError(
            "Debe confirmar explícitamente el cambio de ambiente con `--confirmar`."
        )
    if not isinstance(motivo, str) or not motivo.strip():
        raise CandadoAmbienteError("Debe indicar un `--motivo` no vacío.")
    if destino not in AMBIENTES_NO_PRODUCTIVOS:
        raise CandadoAmbienteError(
            f"Transición prohibida hacia '{destino}'. El comando solo permite cambiar "
            f"entre 'testecf' y 'certecf'; nunca hacia 'ecf' ni 'simulado'."
        )

    with transaction.atomic():
        estado = (
            EstadoAmbienteDGII.objects
            .select_for_update()
            .filter(singleton_key=1)
            .first()
        )
        if estado is None:
            actual = get_dgii_ambiente()
            estado = EstadoAmbienteDGII.objects.create(
                singleton_key=1,
                ambiente_actual=actual,
            )
        else:
            actual = estado.ambiente_actual

        if actual not in AMBIENTES_NO_PRODUCTIVOS:
            raise CandadoAmbienteError(
                f"Transición prohibida desde '{actual}'. No se puede salir de 'ecf' ni de 'simulado'."
            )
        if actual == destino:
            raise CandadoAmbienteError(
                f"La instancia ya se encuentra en el ambiente '{destino}'."
            )

        # Desactivar tokens activos del ambiente anterior sin chocar con el
        # unique_together legado (empresa, ambiente, activo) pendiente de F4.
        tokens_activos = list(
            TokenDGII.objects.select_for_update().filter(ambiente=actual, activo=True)
        )
        for token in tokens_activos:
            TokenDGII.objects.filter(
                empresa=token.empresa, ambiente=actual, activo=False
            ).delete()
            token.invalidar()

        estado.ambiente_actual = destino
        estado.save(update_fields=["ambiente_actual", "actualizado_at"])

        HistorialCambioAmbienteDGII.objects.create(
            ambiente_anterior=actual,
            ambiente_nuevo=destino,
            clase_anterior=clase_para_ambiente(actual),
            clase_nueva=clase_para_ambiente(destino),
            motivo=motivo.strip(),
            ejecutado_por=ejecutado_por.strip() or "cli",
        )

    limpiar_cache_candado()
    logger.warning(
        "Cambio de ambiente DGII de instancia: %s -> %s (por=%s, motivo=%s)",
        actual,
        destino,
        ejecutado_por or "cli",
        motivo.strip(),
    )
    return actual, destino
