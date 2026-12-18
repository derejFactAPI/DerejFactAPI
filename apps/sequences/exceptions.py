"""Errores de dominio para la gestión de secuencias fiscales."""


class SecuencialAgotadoError(Exception):
    """El rango autorizado de la secuencia se ha agotado."""


class TipoECFBloqueadoError(Exception):
    """El tipo de e-CF está bloqueado temporalmente."""


class SecuencialInconsistenteError(Exception):
    """El contador no concuerda con los movimientos ya asignados."""


class TipoECFNoExisteError(Exception):
    """No hay secuencial configurado para este tipo en esta empresa."""
