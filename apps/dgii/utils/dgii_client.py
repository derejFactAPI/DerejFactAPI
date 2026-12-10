# ─── DGII_CLIENT.PY — apps/dgii/utils/dgii_client.py ───
"""
Cliente DGII (autenticacion, envio, consulta, anulacion).
"""
from datetime import datetime, timedelta, timezone
import requests

from django.conf import settings

from empresas.models import TokenDGII
from empresas.crypto import cifrar, descifrar
from dgii.exceptions import DgiiClientError
from dgii.models import DGIILog
from dgii.utils.ambientes import (
    AMBIENTE_SIMULADO,
    asegurar_candado_ambiente,
    base_url_para_ambiente,
    resolver_ruta_dgii,
)


class DgiiClient:
    def __init__(self, empresa):
        self.empresa = empresa
        # El ambiente lo fija la instancia (DGII_AMBIENTE + candado), nunca empresa.ambiente.
        self.ambiente = asegurar_candado_ambiente()
        self.base_url = base_url_para_ambiente(self.ambiente)
        self.timeout = getattr(settings, "DGII_TIMEOUT", 20)

    def _base_url_for_ambiente(self, ambiente: str) -> str:
        return base_url_para_ambiente(ambiente)

    def _log(self, tipo, endpoint, *, http_status=None, request_xml="", response_xml="",
             exitoso=False, mensaje="", duracion_ms=None,
             estado_respuesta="", codigo_dgii="", mensaje_dgii="",
             respuesta_raw=None, celery_task_id="", comprobante=None):
        try:
            DGIILog.objects.create(
                empresa=self.empresa,
                comprobante=comprobante,
                ambiente=self.ambiente,
                tipo_operacion=tipo,
                endpoint=endpoint,
                http_status=http_status,
                request_xml_cifrado=cifrar(request_xml) if request_xml else "",
                response_xml_cifrado=cifrar(response_xml) if response_xml else "",
                exitoso=exitoso,
                mensaje=mensaje or "",
                duracion_ms=duracion_ms,
                estado_respuesta=estado_respuesta,
                codigo_dgii=codigo_dgii,
                mensaje_dgii=mensaje_dgii,
                respuesta_raw=respuesta_raw,
                celery_task_id=celery_task_id,
            )
        except Exception:
            pass

    def _request(
        self,
        method,
        endpoint,
        headers=None,
        data=None,
        *,
        tipo_operacion=DGIILog.TIPO_ENVIO,
        url_override=None,
    ):
        # Garantía obligatoria: ninguna llamada HTTP sale sin pasar el candado.
        asegurar_candado_ambiente()
        url = url_override or f"{self.base_url}{endpoint}"
        start = datetime.now(tz=timezone.utc)
        try:
            response = requests.request(
                method,
                url,
                headers=headers or {},
                data=data,
                timeout=self.timeout,
            )
        except requests.RequestException as exc:
            self._log(tipo_operacion, endpoint, mensaje=str(exc))
            if self.ambiente == AMBIENTE_SIMULADO:
                raise DgiiClientError(
                    f"Error de conexión en modo simulado ({self.base_url}): "
                    f"no hay servidor simulado disponible o no responde. Detalle: {exc}"
                ) from exc
            raise DgiiClientError(str(exc)) from exc
        duracion_ms = int((datetime.now(tz=timezone.utc) - start).total_seconds() * 1000)
        return response, duracion_ms

    def _get_token(self) -> str:
        ahora = datetime.now(tz=timezone.utc)
        token = (
            TokenDGII.objects
            .filter(empresa=self.empresa, ambiente=self.ambiente, activo=True)
            .order_by("-expira_at")
            .first()
        )
        if token and token.expira_at > ahora + timedelta(minutes=1):
            return descifrar(token.token_cifrado)

        return self._autenticar()

    def _autenticar(self) -> str:
        method, semilla_endpoint, semilla_url = resolver_ruta_dgii(
            "semilla", ambiente=self.ambiente
        )
        response, duracion_ms = self._request(
            method,
            semilla_endpoint,
            tipo_operacion=DGIILog.TIPO_SEMILLA,
            url_override=semilla_url,
        )
        if response.status_code != 200:
            self._log(
                DGIILog.TIPO_SEMILLA,
                semilla_endpoint,
                http_status=response.status_code,
                request_xml=response.text,
                response_xml=response.text,
                exitoso=False,
                mensaje="Error semilla",
                duracion_ms=duracion_ms,
            )
            raise DgiiClientError("Error obteniendo semilla DGII")

        semilla_xml = response.text
        self._log(
            DGIILog.TIPO_SEMILLA,
            semilla_endpoint,
            http_status=response.status_code,
            request_xml=semilla_xml,
            response_xml=response.text,
            exitoso=True,
            mensaje="Semilla OK",
            duracion_ms=duracion_ms,
        )

        raise DgiiClientError("ValidarSemilla no implementado en dgii_client.py")

    def enviar_ecf(self, xml_firmado: bytes) -> dict:
        token = self._get_token()
        method, endpoint, url = resolver_ruta_dgii(
            "recepcion_ecf", ambiente=self.ambiente
        )
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/xml",
        }
        response, duracion_ms = self._request(
            method,
            endpoint,
            headers=headers,
            data=xml_firmado,
            tipo_operacion=DGIILog.TIPO_ENVIO,
            url_override=url,
        )
        exitoso = response.status_code == 200
        self._log(
            DGIILog.TIPO_ENVIO,
            endpoint,
            http_status=response.status_code,
            request_xml=xml_firmado.decode(errors="ignore"),
            response_xml=response.text,
            exitoso=exitoso,
            duracion_ms=duracion_ms,
        )

        if not exitoso:
            raise DgiiClientError(f"DGII envio e-CF fallo: {response.status_code}")

        return {
            "track_id": _extraer_track_id(response.text),
            "estado": None,
        }

    def consultar_estado(self, track_id: str) -> dict:
        token = self._get_token()
        method, endpoint, url = resolver_ruta_dgii(
            "consulta_resultado",
            ambiente=self.ambiente,
            query_params={"trackid": track_id},
        )
        headers = {"Authorization": f"Bearer {token}"}
        response, duracion_ms = self._request(
            method,
            endpoint,
            headers=headers,
            tipo_operacion=DGIILog.TIPO_CONSULTA,
            url_override=url,
        )
        exitoso = response.status_code == 200
        self._log(
            DGIILog.TIPO_CONSULTA,
            endpoint,
            http_status=response.status_code,
            response_xml=response.text,
            exitoso=exitoso,
            duracion_ms=duracion_ms,
        )
        if not exitoso:
            raise DgiiClientError(f"DGII consulta estado fallo: {response.status_code}")
        return {
            "estado": _extraer_estado(response.text),
        }


def _extraer_track_id(xml_text: str) -> str:
    import re

    match = re.search(r"<TrackId>([^<]+)</TrackId>", xml_text)
    if match:
        return match.group(1)
    return ""


def _extraer_estado(xml_text: str) -> str:
    import re

    match = re.search(r"<Estado>([^<]+)</Estado>", xml_text)
    if match:
        return match.group(1)
    return ""
