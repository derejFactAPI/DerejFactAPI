# ─── SERVICES.PY — apps/subscriptions/services.py ───
"""
Servicios transaccionales de suscripciones y consumo/reversión de cuotas.

Reglas de negocio:
- La empresa debe tener una suscripción en estado ACTIVA y vigente (incluidos días de gracia).
- Los paquetes se consumen en orden FIFO (fecha_compra, creado_at, id).
- Se excluyen paquetes vencidos, agotados o asociados a suscripciones no vigentes.
- Toda operación crítica usa transaction.atomic() y select_for_update() (sin joins nullable).
- Evita consumos duplicados cuando se provee un Comprobante ya vinculado a un paquete.
- La reversión es idempotente y no permite revertir si el comprobante ya tiene e-NCF asignado.
"""
from django.db import transaction

from .models import PaqueteComprobantes, Suscripcion


class SubscriptionError(Exception):
    """Excepción base del módulo de suscripciones."""


class SuscripcionNoActivaError(SubscriptionError):
    """La empresa no tiene una suscripción activa y vigente."""


class CuotaAgotadaError(SubscriptionError):
    """No existen paquetes con cuota disponible y vigente."""


class TipoECFNoPermitidoError(SubscriptionError):
    """El plan activo no habilita el tipo de e-CF solicitado."""


class IntegridadSuscripcionError(SubscriptionError):
    """Inconsistencia de pertenencia entre empresa, suscripción, paquete o comprobante."""


class ReversionNoPermitidaError(SubscriptionError):
    """No se permite revertir la cuota (ej. el comprobante ya tiene e-NCF asignado)."""


def _empresa_habilitada(empresa) -> bool:
    return bool(
        empresa is not None
        and getattr(empresa, "activa", False)
        and getattr(empresa, "deleted_at", None) is None
    )


def obtener_suscripcion_activa(empresa) -> Suscripcion | None:
    """
    Retorna la suscripción activa y vigente más reciente de la empresa, o None.
    """
    if not _empresa_habilitada(empresa):
        return None

    suscripciones = (
        Suscripcion.objects
        .select_related("plan", "empresa")
        .filter(empresa=empresa, estado=Suscripcion.ESTADO_ACTIVA)
        .order_by("-fecha_renovacion", "-creado_at", "-pk")
    )
    for suscripcion in suscripciones:
        if suscripcion.esta_activa:
            return suscripcion
    return None


def validar_suscripcion_activa(empresa, tipo_ecf: int | None = None) -> Suscripcion:
    """
    Valida que la empresa posea una suscripción ACTIVA y vigente (y opcionalmente
    que su plan permita el tipo_ecf indicado).
    """
    suscripcion = obtener_suscripcion_activa(empresa)
    if not suscripcion:
        raise SuscripcionNoActivaError(
            "La empresa no tiene una suscripción activa y vigente."
        )

    if tipo_ecf is not None and suscripcion.plan.tipos_ecf_permitidos is not None:
        if tipo_ecf not in suscripcion.plan.tipos_ecf_permitidos:
            raise TipoECFNoPermitidoError(
                f"El plan '{suscripcion.plan.nombre}' no permite el tipo e-CF {tipo_ecf}."
            )

    return suscripcion


def seleccionar_paquetes_disponibles(empresa, *, for_update: bool = False) -> list[PaqueteComprobantes]:
    """
    Retorna los paquetes válidos y disponibles de la empresa en orden FIFO.
    Si for_update=True, bloquea las filas sin joins nullable (compatible PostgreSQL).
    """
    if not _empresa_habilitada(empresa):
        return []

    qs = PaqueteComprobantes.objects.filter(
        empresa=empresa,
        estado=PaqueteComprobantes.ESTADO_ACTIVO,
    ).order_by("fecha_compra", "creado_at", "pk")

    if for_update:
        qs = qs.select_for_update()

    disponibles = []
    for paquete in qs:
        if paquete.disponible:
            disponibles.append(paquete)
    return disponibles


def consumir_cuota(empresa, *, comprobante=None, tipo_ecf: int | None = None) -> PaqueteComprobantes:
    """
    Consume de forma atómica y concurrentemente segura 1 comprobante de la empresa
    seleccionando el primer paquete disponible en orden FIFO.

    - Si se pasa `comprobante` y ya tiene `paquete` asignado, retorna ese paquete
      sin volver a consumir (protección contra consumos duplicados).
    - Exige suscripción en estado ACTIVA y vigente.
    - Excluye paquetes vencidos, agotados o ligados a suscripciones no vigentes.
    """
    if not _empresa_habilitada(empresa):
        raise SuscripcionNoActivaError("La empresa está inactiva o eliminada.")

    with transaction.atomic():
        if comprobante is not None:
            if comprobante.empresa_id != empresa.pk:
                raise IntegridadSuscripcionError(
                    "El comprobante no pertenece a la empresa indicada."
                )
            if comprobante.pk:
                from comprobantes.models import Comprobante
                comprobante = Comprobante.objects.select_for_update().get(pk=comprobante.pk)
                if comprobante.paquete_id is not None:
                    return PaqueteComprobantes.objects.get(pk=comprobante.paquete_id)

        suscripcion = validar_suscripcion_activa(empresa, tipo_ecf=tipo_ecf)
        # Bloquea la suscripción activa durante la transacción para evitar race con cancelación
        Suscripcion.objects.select_for_update().get(pk=suscripcion.pk)
        if not suscripcion.esta_activa:
            raise SuscripcionNoActivaError(
                "La suscripción de la empresa no se encuentra vigente."
            )

        candidatos = (
            PaqueteComprobantes.objects
            .select_for_update()
            .filter(empresa=empresa, estado=PaqueteComprobantes.ESTADO_ACTIVO)
            .order_by("fecha_compra", "creado_at", "pk")
        )

        for paquete in candidatos:
            if paquete.suscripcion_id is not None:
                if paquete.suscripcion.empresa_id != empresa.pk:
                    continue
                if not paquete.suscripcion.esta_activa:
                    continue

            if paquete.esta_vencido:
                paquete.estado = PaqueteComprobantes.ESTADO_VENCIDO
                paquete.save(update_fields=["estado"])
                continue

            if paquete.comprobantes_restantes <= 0:
                paquete.estado = PaqueteComprobantes.ESTADO_AGOTADO
                paquete.save(update_fields=["estado"])
                continue

            if paquete.consumir_comprobante():
                if comprobante is not None and comprobante.pk:
                    comprobante.paquete = paquete
                    comprobante.save(update_fields=["paquete", "actualizado_at"])
                return paquete

        raise CuotaAgotadaError(
            "La empresa no cuenta con paquetes de comprobantes disponibles."
        )


def revertir_consumo_cuota(comprobante) -> bool:
    """
    Revierte de forma idempotente y atómica la cuota consumida por `comprobante`.

    Reglas:
    - Si `comprobante.paquete` es None, retorna False (idempotente).
    - Si `comprobante.encf` ya fue asignado, lanza ReversionNoPermitidaError
      (un rechazo DGII o error posterior al e-NCF NO devuelve cuota automáticamente).
    - Si aún no tiene e-NCF asignado, devuelve 1 unidad al paquete y desvincula `paquete`.
    """
    from comprobantes.models import Comprobante

    comprobante_id = getattr(comprobante, "pk", comprobante)

    with transaction.atomic():
        comp = Comprobante.objects.select_for_update().get(pk=comprobante_id)

        if comp.paquete_id is None:
            return False

        if comp.encf:
            raise ReversionNoPermitidaError(
                "No se puede revertir la cuota de un comprobante con e-NCF ya asignado."
            )

        paquete = PaqueteComprobantes.objects.select_for_update().get(pk=comp.paquete_id)
        if paquete.empresa_id != comp.empresa_id:
            raise IntegridadSuscripcionError(
                "El paquete asociado no pertenece a la empresa del comprobante."
            )

        revirtio = paquete.revertir_consumo()
        comp.paquete = None
        comp.save(update_fields=["paquete", "actualizado_at"])
        return revirtio


def obtener_resumen_cuota(empresa) -> dict:
    """
    Retorna el estado consolidado de suscripción y cuota disponible para una empresa.
    """
    suscripcion = obtener_suscripcion_activa(empresa)
    if not suscripcion:
        return {
            "suscripcion_activa": False,
            "suscripcion_id": None,
            "paquetes_disponibles": 0,
            "comprobantes_disponibles": 0,
        }

    paquetes = seleccionar_paquetes_disponibles(empresa, for_update=False)
    return {
        "suscripcion_activa": True,
        "suscripcion_id": str(suscripcion.pk),
        "paquetes_disponibles": len(paquetes),
        "comprobantes_disponibles": sum(p.comprobantes_restantes for p in paquetes),
    }
