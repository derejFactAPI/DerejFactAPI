from decimal import Decimal
from django.db import transaction
from subscriptions.models import PaqueteComprobantes
from sequences.services import (
    obtener_proximo_encf,
    SecuencialAgotadoError,
)


class InsufficientQuotaError(Exception):
    """No hay comprobantes disponibles en el paquete."""


class ComprobantesService:
    @staticmethod
    def create_comprobante(data, empresa):
        """
        Flujo POS atómico:
        1. Verificar suscripción y consumir balance
        2. Reservar e-NCF
        3. Calcular ValorPagar
        4. Guardar BORRADOR
        5. Firmar XML
        6. Mutar a PENDIENTE
        """
        from .models import Comprobante, ComprobanteDetalle

        detalles_data = data.pop("detalles", [])
        emitir_inmediatamente = data.pop("emitir_inmediatamente", True)

        tipo_ecf = data["tipo_ecf"]

        with transaction.atomic():
            paquete = (
                PaqueteComprobantes.objects.select_for_update()
                .filter(empresa=empresa, estado="ACTIVO")
                .first()
            )
            if not paquete or not paquete.consumir_comprobante():
                raise InsufficientQuotaError("Cuota agotada.")

            try:
                encf = obtener_proximo_encf(
                    empresa=empresa, tipo_ecf=tipo_ecf
                )
            except SecuencialAgotadoError:
                empresa.onboarding_bloqueado = True
                empresa.save(update_fields=["onboarding_bloqueado"])
                paquete.revertir_consumo()
                raise

            monto_total = data.get("monto_total", Decimal("0"))
            monto_avance_pago = data.get("monto_avance_pago", Decimal("0"))
            saldo_anterior = data.get("saldo_anterior", Decimal("0"))
            valor_pagar = monto_total - monto_avance_pago + saldo_anterior
            data["valor_pagar"] = valor_pagar

            comprobante = Comprobante.objects.create(
                empresa=empresa,
                paquete=paquete,
                encf=encf,
                estado="BORRADOR",
                **data,
            )

            detalles = []
            for item in detalles_data:
                detalles.append(
                    ComprobanteDetalle(
                        comprobante=comprobante,
                        **item,
                    )
                )
            ComprobanteDetalle.objects.bulk_create(detalles)

            if emitir_inmediatamente:
                comprobante.estado = "PENDIENTE"
                comprobante.save(update_fields=["estado", "actualizado_at"])

        return {
            "uuid": str(comprobante.id),
            "e_ncf": comprobante.encf,
            "server_timestamp": comprobante.creado_at.isoformat(),
            "codigo_seguridad": comprobante.codigo_seguridad_dgii or "",
            "valor_pagar": str(valor_pagar),
            "sequence_status": "consumed",
        }



@transaction.atomic
def aplicar_resultado_dgii(comprobante, resultado):
    """
    Aplica el veredicto o estado fiscal DGII de forma atómica e idempotente.
    `comprobante`: instancia de Comprobante o ID (str/UUID).
    `resultado`: str con `estado_dgii` o dict con:
      - estado_dgii (requerido)
      - estado (opcional, se deriva automáticamente si no se provee)
      - track_id (opcional)
      - mensajes (opcional, lista de dicts o strings con código + valor)
      - error (opcional)
      - codigo_seguridad (opcional)
    """
    from django.core.exceptions import ValidationError
    from comprobantes.models import Comprobante, ComprobanteEvento

    comp_id = comprobante.pk if hasattr(comprobante, "pk") else comprobante
    c = Comprobante.objects.select_for_update().get(pk=comp_id)

    if isinstance(resultado, str):
        res_dict = {"estado_dgii": resultado}
    else:
        res_dict = dict(resultado)

    nuevo_estado_dgii = res_dict.get("estado_dgii")
    if not nuevo_estado_dgii:
        raise ValueError("El resultado debe especificar 'estado_dgii'.")

    # Idempotencia: si ya es terminal en ese mismo estado_dgii, no hacer nada
    if c.estado_dgii == nuevo_estado_dgii and nuevo_estado_dgii in (
        Comprobante.ESTADO_DGII_ACEPTADO,
        Comprobante.ESTADO_DGII_ACEPTADO_CONDICIONAL,
    ):
        return c

    # Validar transición de estado_dgii si cambia
    if c.estado_dgii != nuevo_estado_dgii:
        permitidas_dgii = Comprobante.TRANSICIONES_ESTADO_DGII.get(c.estado_dgii, set())
        if nuevo_estado_dgii not in permitidas_dgii:
            raise ValidationError(
                f"Transición inválida de estado_dgii: {c.estado_dgii} -> {nuevo_estado_dgii}"
            )

    # Derivar estado a partir de estado_dgii
    nuevo_estado = res_dict.get("estado")
    if not nuevo_estado:
        nuevo_estado = Comprobante.derivar_estado_desde_dgii(nuevo_estado_dgii, estado_actual=c.estado)

    # Validar transición de estado si cambia
    if c.estado != nuevo_estado:
        permitidas_estado = Comprobante.TRANSICIONES_PERMITIDAS.get(c.estado, set())
        if nuevo_estado not in permitidas_estado:
            raise ValidationError(
                f"Transición inválida de estado: {c.estado} -> {nuevo_estado}"
            )

    estado_anterior = c.estado
    estado_dgii_anterior = c.estado_dgii

    c.estado = nuevo_estado
    c.estado_dgii = nuevo_estado_dgii

    update_fields = ["estado", "estado_dgii", "actualizado_at"]

    if "track_id" in res_dict and res_dict["track_id"]:
        c.track_id_dgii = res_dict["track_id"]
        update_fields.append("track_id_dgii")

    if "mensajes" in res_dict and res_dict["mensajes"] is not None:
        c.mensajes_dgii = res_dict["mensajes"]
        update_fields.append("mensajes_dgii")

    if "error" in res_dict:
        c.ultimo_error = res_dict["error"] or ""
        update_fields.append("ultimo_error")

    if "codigo_seguridad" in res_dict and res_dict["codigo_seguridad"]:
        c.codigo_seguridad_dgii = res_dict["codigo_seguridad"]
        update_fields.append("codigo_seguridad_dgii")

    c.save(update_fields=update_fields)

    # Registrar evento en bitácora append-only de eventos de comprobante
    if c.estado != estado_anterior or c.estado_dgii != estado_dgii_anterior:
        ComprobanteEvento.objects.create(
            comprobante=c,
            estado_anterior=estado_anterior,
            estado_nuevo=c.estado,
            mensaje=res_dict.get("mensaje", f"DGII: {estado_dgii_anterior} -> {c.estado_dgii}"),
            datos_extra={
                "estado_dgii_anterior": estado_dgii_anterior,
                "estado_dgii_nuevo": c.estado_dgii,
                "mensajes": c.mensajes_dgii,
            },
        )

    # Webhooks para veredictos finales
    if c.estado_dgii in (Comprobante.ESTADO_DGII_ACEPTADO, Comprobante.ESTADO_DGII_ACEPTADO_CONDICIONAL):
        try:
            from webhooks.services import disparar_webhook
            disparar_webhook(c.empresa, "comprobante.aceptado", {
                "comprobante_id": str(c.id),
                "encf": c.encf,
                "estado_dgii": c.estado_dgii,
            })
        except Exception:
            pass
    elif c.estado_dgii == Comprobante.ESTADO_DGII_RECHAZADO:
        try:
            from webhooks.services import disparar_webhook
            disparar_webhook(c.empresa, "comprobante.rechazado", {
                "comprobante_id": str(c.id),
                "encf": c.encf,
                "estado_dgii": c.estado_dgii,
                "mensajes": c.mensajes_dgii,
            })
        except Exception:
            pass

    return c

