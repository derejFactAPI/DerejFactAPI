from celery import shared_task
from django.utils import timezone

from dgii.services import emitir_ecf
from webhooks.services import backoff_con_jitter


@shared_task(bind=True, max_retries=5)
def reintentar_envio_ecf(self, comprobante_id):
    try:
        from comprobantes.models import Comprobante
        comprobante = Comprobante.objects.get(pk=comprobante_id)
        comprobante.celery_task_id = self.request.id
        comprobante.save(update_fields=["celery_task_id"])
        emitir_ecf(comprobante_id, forzar_reintento=True)
    except Exception as exc:
        intento = min(self.request.retries, 4)
        countdown = backoff_con_jitter(intento)
        raise self.retry(exc=exc, countdown=countdown)


@shared_task(name="dgii.reintentar_contingencia")
def reintentar_contingencia():
    from comprobantes.models import Comprobante

    comprobantes = (
        Comprobante.objects
        .filter(estado="CONTINGENCIA")
        # INCIERTO solo se resuelve consultando; nunca por reenvío automático.
        .exclude(estado_dgii=Comprobante.ESTADO_DGII_INCIERTO)
    )
    for c in comprobantes:
        reintentar_envio_ecf.delay(str(c.id))
