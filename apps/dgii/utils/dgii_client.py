# ─── DGII_CLIENT.PY — apps/dgii/utils/dgii_client.py ───
"""
Cliente DGII (autenticación, envío, consulta, anulación).

Autenticación F4:
  GET semilla → firma XMLDSig en memoria → POST ValidarSemilla → TokenDGII.

La renovación de tokens está serializada con un lock consultivo de PostgreSQL
por (empresa, ambiente). Nunca se bloquea la fila de Empresa.
"""
import hashlib
import json
import logging
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

import requests
from django.conf import settings
from django.db import connection, transaction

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

logger = logging.getLogger(__name__)

_DEFAULT_TOKEN_MARGEN_SEGUNDOS = 60
_CAMPOS_AUTH = {"token", "expedido", "expira"}
_PATRON_TOKEN_XML = re.compile(
    r"(<(?:[A-Za-z0-9_]+:)?token\b[^>]*>)(.*?)(</(?:[A-Za-z0-9_]+:)?token\s*>)",
    re.IGNORECASE | re.DOTALL,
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

    # ─── Logging seguro ────────────────────────────────────────────────────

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
            # El logging nunca debe tumbar el flujo fiscal.
            pass

    # ─── HTTP ──────────────────────────────────────────────────────────────

    def _request(
        self,
        method,
        endpoint,
        headers=None,
        data=None,
        *,
        files=None,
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
                files=files,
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

    # ─── Firma de semilla ──────────────────────────────────────────────────

    def _firmar_semilla(self, semilla_bytes: bytes) -> bytes:
        """
        Firma los bytes exactos recibidos de GET /semilla, sin reconstruir nodos.

        El certificado activo y su PIN se cargan/descifran solo en memoria. La
        firma se valida después contra `semilla-v1.0.xsd`.
        """
        from dgii.utils.certificados import (
            cargar_p12_bytes,
            get_cert_pin,
            get_certificado_activo,
        )
        from dgii.utils.xml_signer import firmar_semilla

        cert = get_certificado_activo(self.empresa)
        p12_bytes = cargar_p12_bytes(cert)
        cert_pin = get_cert_pin(self.empresa, cert=cert)
        return firmar_semilla(semilla_bytes, p12_bytes, cert_pin)

    # ─── Tokens / autenticación ────────────────────────────────────────────

    def _margen_segundos(self) -> int:
        valor = getattr(settings, "DGII_TOKEN_MARGEN_SEGUNDOS", _DEFAULT_TOKEN_MARGEN_SEGUNDOS)
        try:
            return max(0, int(valor))
        except (TypeError, ValueError):
            return _DEFAULT_TOKEN_MARGEN_SEGUNDOS

    def _clave_lock_consultivo(self) -> int:
        """Clave determinística de 64 bits por (empresa, ambiente)."""
        raw = f"{self.empresa.pk}:{self.ambiente}".encode("utf-8")
        return int.from_bytes(hashlib.blake2b(raw, digest_size=8).digest(), "big", signed=True)

    def _adquirir_lock_consultivo(self) -> None:
        """
        Toma `pg_advisory_xact_lock` por (empresa, ambiente).

        Debe llamarse dentro de `transaction.atomic()`: el lock se libera al
        hacer commit/rollback. No se bloquea la fila de Empresa.
        """
        if connection.vendor != "postgresql":
            return
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT pg_advisory_xact_lock(%s)",
                [self._clave_lock_consultivo()],
            )

    def _buscar_token_vigente(self):
        ahora = datetime.now(tz=timezone.utc)
        token = (
            TokenDGII.objects
            .filter(empresa=self.empresa, ambiente=self.ambiente, activo=True)
            .order_by("-expira_at")
            .first()
        )
        if token and token.expira_at > ahora + timedelta(seconds=self._margen_segundos()):
            return token
        return None

    def _get_token(self) -> str:
        _token_id, token_plano = self._get_token_con_id()
        return token_plano

    def _get_token_con_id(self) -> tuple:
        token = self._buscar_token_vigente()
        if token is not None:
            return token.pk, descifrar(token.token_cifrado)
        return self._autenticar_con_id()

    def _autenticar(self) -> str:
        _token_id, token_plano = self._autenticar_con_id()
        return token_plano

    def _autenticar_con_id(self) -> tuple:
        """
        Autentica bajo `pg_advisory_xact_lock`, con doble verificación del token
        vigente y persistencia en la misma transacción.
        """
        with transaction.atomic():
            self._adquirir_lock_consultivo()

            vigente = self._buscar_token_vigente()
            if vigente is not None:
                return vigente.pk, descifrar(vigente.token_cifrado)

            token_plano, expedido_at, expira_at = self._solicitar_token()

            TokenDGII.objects.filter(
                empresa=self.empresa,
                ambiente=self.ambiente,
                activo=True,
            ).update(activo=False)

            token = TokenDGII.objects.create(
                empresa=self.empresa,
                ambiente=self.ambiente,
                token_cifrado=cifrar(token_plano),
                expedido_at=expedido_at,
                expira_at=expira_at,
                activo=True,
            )
            return token.pk, token_plano

    def _refrescar_por_401(self, token_usado_id) -> tuple:
        """
        Refresca una sola vez tras un 401. Solo invalida el token que usó esa
        petición si todavía es el activo; si otro worker ya lo reemplazó, se
        conserva y reutiliza el token nuevo.
        """
        with transaction.atomic():
            self._adquirir_lock_consultivo()

            activo = self._buscar_token_vigente()
            if activo is not None and activo.pk != token_usado_id:
                return activo.pk, descifrar(activo.token_cifrado)
            if activo is not None and activo.pk == token_usado_id:
                activo.invalidar()

            return self._autenticar_con_id()

    def _solicitar_token(self) -> tuple:
        """GET semilla + firma + POST ValidarSemilla. Devuelve (token, expedido, expira)."""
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
            # OBTENER_SEMILLA: request vacío, respuesta cifrada.
            self._log(
                DGIILog.TIPO_SEMILLA,
                semilla_endpoint,
                http_status=response.status_code,
                request_xml="",
                response_xml=response.text,
                exitoso=False,
                mensaje="Error semilla",
                duracion_ms=duracion_ms,
            )
            raise DgiiClientError("Error obteniendo semilla DGII")

        semilla_texto = response.text or ""
        semilla_bytes = getattr(response, "content", None)
        if not isinstance(semilla_bytes, (bytes, bytearray)) or not semilla_bytes:
            semilla_bytes = semilla_texto.encode("utf-8")

        # La semilla se firma tal como llega: bytes exactos, sin reconstruir nodos.
        self._log(
            DGIILog.TIPO_SEMILLA,
            semilla_endpoint,
            http_status=response.status_code,
            request_xml="",
            response_xml=semilla_texto,
            exitoso=True,
            mensaje="Semilla OK",
            duracion_ms=duracion_ms,
        )

        semilla_firmada = self._firmar_semilla(bytes(semilla_bytes))
        return self._validar_semilla(semilla_firmada)

    def _validar_semilla(self, semilla_firmada: bytes) -> tuple:
        method, endpoint, url = resolver_ruta_dgii(
            "validar_semilla", ambiente=self.ambiente
        )
        headers = {"Accept": "application/json"}
        files = {"xml": ("semilla.xml", semilla_firmada, "text/xml")}

        response, duracion_ms = self._request(
            method,
            endpoint,
            headers=headers,
            files=files,
            tipo_operacion=DGIILog.TIPO_AUTENTICACION,
            url_override=url,
        )

        datos, texto = _parsear_respuesta_auth(response)
        datos_redactados = _redactar_datos(datos)
        texto_redactado = _redactar_texto_respuesta(texto, datos)

        token = datos.get("token")
        expedido_at = _parsear_fecha(datos.get("expedido"))
        expira_at = _parsear_fecha(datos.get("expira"))

        if response.status_code != 200 or not token or expira_at is None:
            self._log(
                DGIILog.TIPO_AUTENTICACION,
                endpoint,
                http_status=response.status_code,
                request_xml="",
                response_xml=texto_redactado,
                exitoso=False,
                mensaje="ValidarSemilla fallo",
                duracion_ms=duracion_ms,
                respuesta_raw=datos_redactados,
            )
            raise DgiiClientError(
                f"DGII ValidarSemilla fallo: {response.status_code}"
            )

        # El token NUNCA se registra en claro en DGIILog ni en logs.
        self._log(
            DGIILog.TIPO_AUTENTICACION,
            endpoint,
            http_status=response.status_code,
            request_xml="",
            response_xml=texto_redactado,
            exitoso=True,
            mensaje="ValidarSemilla OK",
            duracion_ms=duracion_ms,
            respuesta_raw=datos_redactados,
        )

        return token, expedido_at or datetime.now(tz=timezone.utc), expira_at

    # ─── Peticiones autenticadas con refresh único en 401 ──────────────────

    def _request_con_token(self, method, endpoint, *, headers=None, data=None,
                           files=None, tipo_operacion=DGIILog.TIPO_ENVIO,
                           url_override=None):
        token_id, token_plano = self._get_token_con_id()

        def _enviar(token_actual):
            cabeceras = dict(headers or {})
            cabeceras["Authorization"] = f"Bearer {token_actual}"
            return self._request(
                method,
                endpoint,
                headers=cabeceras,
                data=data,
                files=files,
                tipo_operacion=tipo_operacion,
                url_override=url_override,
            )

        response, duracion_ms = _enviar(token_plano)
        if response.status_code != 401:
            return response, duracion_ms

        # Un único reintento. Si otro worker ya rotó el token, no lo desactivamos.
        _token_id_nuevo, token_nuevo = self._refrescar_por_401(token_id)
        response, duracion_ms = _enviar(token_nuevo)
        if response.status_code == 401:
            raise DgiiClientError(
                f"DGII {endpoint} fallo: 401 tras refrescar el token"
            )
        return response, duracion_ms

    def enviar_ecf(self, xml_firmado: bytes) -> dict:
        method, endpoint, url = resolver_ruta_dgii(
            "recepcion_ecf", ambiente=self.ambiente
        )
        response, duracion_ms = self._request_con_token(
            method,
            endpoint,
            headers={"Content-Type": "application/xml"},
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
        method, endpoint, url = resolver_ruta_dgii(
            "consulta_resultado",
            ambiente=self.ambiente,
            query_params={"trackid": track_id},
        )
        response, duracion_ms = self._request_con_token(
            method,
            endpoint,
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


# ─── Helpers de parseo y redacción ─────────────────────────────────────────


def _parsear_respuesta_auth(response) -> tuple[dict, str]:
    """Parsea la respuesta de ValidarSemilla (JSON o XML) sin asumir nodos extra."""
    texto = response.text or ""
    datos = None
    try:
        datos = response.json()
    except Exception:
        datos = None

    if not isinstance(datos, dict):
        datos = _parsear_xml_datos(texto)
    return datos or {}, texto


def _parsear_xml_datos(texto: str) -> dict:
    """Extrae solo token/expedido/expira por nombre local, sin reconstruir el XML."""
    if not texto:
        return {}
    try:
        root = ET.fromstring(texto)
    except ET.ParseError:
        return {}

    datos = {}
    for nodo in root.iter():
        clave = nodo.tag.split("}")[-1].lower()
        if clave in _CAMPOS_AUTH and nodo.text:
            datos[clave] = nodo.text.strip()
    return datos


def _parsear_fecha(valor):
    """Interpreta fechas ISO. Sin zona horaria se asumen UTC (riesgo de sandbox)."""
    if valor is None or valor == "":
        return None

    if isinstance(valor, datetime):
        fecha = valor
    else:
        texto = str(valor).strip()
        if texto.endswith("Z"):
            texto = f"{texto[:-1]}+00:00"
        try:
            fecha = datetime.fromisoformat(texto)
        except ValueError:
            return None

    if fecha.tzinfo is None:
        fecha = fecha.replace(tzinfo=timezone.utc)
    return fecha.astimezone(timezone.utc)


def _redactar_datos(datos):
    """Redacta recursivamente cualquier campo cuyo nombre contenga 'token'."""
    if isinstance(datos, dict):
        redactado = {}
        for clave, valor in datos.items():
            if "token" in str(clave).lower():
                redactado[clave] = "[REDACTED]"
            else:
                redactado[clave] = _redactar_datos(valor)
        return redactado
    if isinstance(datos, list):
        return [_redactar_datos(item) for item in datos]
    return datos


def _redactar_texto_respuesta(texto: str, datos: dict) -> str:
    """Devuelve una representación segura de la respuesta para cifrar en DGIILog."""
    if not texto:
        return ""
    if datos:
        try:
            return json.dumps(_redactar_datos(datos), ensure_ascii=False)
        except (TypeError, ValueError):
            pass
    return _PATRON_TOKEN_XML.sub(r"\1[REDACTED]\3", texto)


def _extraer_track_id(xml_text: str) -> str:
    match = re.search(r"<TrackId>([^<]+)</TrackId>", xml_text)
    if match:
        return match.group(1)
    return ""


def _extraer_estado(xml_text: str) -> str:
    match = re.search(r"<Estado>([^<]+)</Estado>", xml_text)
    if match:
        return match.group(1)
    return ""
