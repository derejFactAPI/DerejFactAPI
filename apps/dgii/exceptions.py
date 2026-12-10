"""Excepciones del dominio DGII."""


class DgiiClientError(Exception):
    """Error en la comunicación o configuración del cliente DGII."""


class OperacionDgiiPendienteError(DgiiClientError):
    """Operación DGII pendiente de confirmar contra especificación OpenAPI oficial."""


class CandadoAmbienteError(DgiiClientError):
    """El ambiente configurado es incompatible con el candado de la base de datos."""
