# ─── SERVICES.PY — apps/sequences/services.py ───
"""
apps/sequences/services.py

Servicio para obtener el próximo e-NCF de forma atómica.

DISEÑO DE SEGURIDAD:
- La única forma de obtener un número es a través de obtener_proximo_encf().
- El SELECT FOR UPDATE está en este servicio — es el único punto de entrada.
- Nunca llamar secuencial.save() directamente desde fuera de este servicio
  para modificar ultimo_numero.
"""
from django.db import transaction
from django.utils import timezone
from .exceptions import (
    SecuencialAgotadoError,
    SecuencialInconsistenteError,
    TipoECFBloqueadoError,
    TipoECFNoExisteError,
)
from .models import Secuencial, MovimientoSecuencial, TIPOS_ECF


def obtener_proximo_encf(empresa, tipo_ecf: int, comprobante=None, usuario=None) -> str:
    """
    Obtiene y reserva el próximo número e-NCF para la empresa y tipo dado.

    ATÓMICO: Usa SELECT FOR UPDATE para evitar que dos workers obtengan
    el mismo número. Llama siempre dentro de un contexto de transacción
    más amplio (el de la emisión del comprobante).

    Args:
        empresa: instancia de Empresa
        tipo_ecf: int, tipo de comprobante (31, 32, 41, etc.)
        comprobante: opcional, instancia de Comprobante para auditoría
        usuario: opcional, instancia de Usuario para auditoría

    Returns:
        str: el e-NCF formateado, ej: "E310000001"

    Raises:
        TipoECFNoExisteError: si no hay secuencial configurado
        TipoECFBloqueadoError: si el tipo está bloqueado
        SecuencialAgotadoError: si se agotó el rango
    """
    if tipo_ecf not in TIPOS_ECF:
        raise ValueError(f"Tipo e-CF inválido: {tipo_ecf}")

    try:
        with transaction.atomic():
            try:
                secuencial = Secuencial.objects.select_for_update().get(
                    empresa=empresa,
                    tipo_ecf=tipo_ecf,
                )
            except Secuencial.DoesNotExist:
                raise TipoECFNoExisteError(
                    f"No hay secuencial configurado para tipo {tipo_ecf} "
                    f"en la empresa {empresa.rnc}."
                )

            proximo = secuencial.validar_disponibilidad()

            if MovimientoSecuencial.objects.filter(
                secuencial=secuencial,
                numero_asignado=proximo,
            ).exists():
                raise SecuencialInconsistenteError(
                    f"El número {proximo} ya fue asignado en un movimiento de la "
                    f"secuencia {secuencial.pk}; el contador está inconsistente."
                )

            secuencial.ultimo_numero = proximo
            secuencial.save(update_fields=["ultimo_numero", "actualizado_at"])

            encf = secuencial._formatear_encf(proximo)

            MovimientoSecuencial.objects.create(
                secuencial=secuencial,
                empresa=empresa,
                tipo_ecf=tipo_ecf,
                numero_asignado=proximo,
                encf_generado=encf,
                comprobante=comprobante,
                usuario=usuario,
            )

            return encf
    except SecuencialAgotadoError:
        with transaction.atomic():
            Secuencial.objects.filter(
                empresa=empresa, tipo_ecf=tipo_ecf,
            ).update(
                bloqueado=True,
                motivo_bloqueo="Rango agotado automáticamente.",
                fecha_bloqueo=timezone.now(),
            )
        raise
