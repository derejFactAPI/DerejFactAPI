"""
Simulador HTTP local mínimo de los servicios de autenticación DGII.

IMPORTANTE: este simulador verifica la firma con `verify_xml` (lxml + cryptography),
la misma base técnica que usa el firmador. Por tanto comprueba **consistencia
interna** del cliente, no la aceptación real de los servidores de la DGII. La
validación definitiva del perfil se hace en el sandbox `testecf`.

Endpoints:
  GET  /autenticacion/api/autenticacion/semilla
  POST /autenticacion/api/autenticacion/validarsemilla   (multipart, campo `xml`)
  POST /recepcion/api/facturaselectronicas               (Bearer obligatorio)
"""
from __future__ import annotations

import json
import threading
import uuid
from datetime import datetime, timedelta, timezone
from email.parser import BytesParser
from email.policy import HTTP
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from dgii.utils.xsd_validator import XsdValidationError, validar_semilla
from dgii.utils.xml_signer import XmlSignatureVerificationError, verify_xml

SEMILLA_PATH = "/autenticacion/api/autenticacion/semilla"
VALIDAR_SEMILLA_PATH = "/autenticacion/api/autenticacion/validarsemilla"
RECEPCION_PATH = "/recepcion/api/facturaselectronicas"


def _formatear_utc(valor: datetime) -> str:
    return valor.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _extraer_campo_xml(content_type: str, cuerpo: bytes) -> bytes | None:
    if "multipart/form-data" not in content_type.lower():
        return None
    mensaje = BytesParser(policy=HTTP).parsebytes(
        b"Content-Type: "
        + content_type.encode("latin-1")
        + b"\r\nMIME-Version: 1.0\r\n\r\n"
        + cuerpo
    )
    if not mensaje.is_multipart():
        return None
    for parte in mensaje.iter_parts():
        if parte.get_param("name", header="content-disposition") == "xml":
            return parte.get_payload(decode=True)
    return None


class SimuladorDGII:
    """Servidor HTTP en un hilo, ligado a 127.0.0.1 en un puerto efímero."""

    def __init__(self):
        self.semillas_emitidas: dict[str, str] = {}
        self.tokens_validos: dict[str, datetime] = {}
        self.firmas_validas = 0
        self._lock = threading.Lock()
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self._server.daemon_threads = True
        self._server.simulador = self
        self._thread: threading.Thread | None = None

    @property
    def url(self) -> str:
        host, puerto = self._server.server_address
        return f"http://{host}:{puerto}"

    def start(self) -> "SimuladorDGII":
        if self._thread is None:
            self._thread = threading.Thread(
                target=self._server.serve_forever,
                name="simulador-dgii",
                daemon=True,
            )
            self._thread.start()
        return self

    def stop(self) -> None:
        if self._thread is None:
            return
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)
        self._thread = None

    def __enter__(self) -> "SimuladorDGII":
        return self.start()

    def __exit__(self, exc_type, exc, tb) -> None:
        self.stop()

    # ─── Estado del simulador ──────────────────────────────────────────────

    def emitir_semilla(self) -> tuple[str, str]:
        valor = str(uuid.uuid4())
        fecha = (
            datetime.now(timezone.utc)
            .astimezone(ZoneInfo("America/Santo_Domingo"))
            .isoformat(timespec="seconds")
        )
        with self._lock:
            self.semillas_emitidas[valor] = fecha
        return valor, fecha

    def construir_semilla(self, valor: str, fecha: str) -> bytes:
        return (
            '<?xml version="1.0" encoding="utf-8"?>\n'
            "<SemillaModel>\n"
            f"  <valor>{valor}</valor>\n"
            f"  <fecha>{fecha}</fecha>\n"
            "</SemillaModel>"
        ).encode("utf-8")

    def registrar_firma_valida(self) -> str:
        token = f"sim.{uuid.uuid4().hex}.{uuid.uuid4().hex}"
        with self._lock:
            self.firmas_validas += 1
            self.tokens_validos[token] = datetime.now(timezone.utc) + timedelta(hours=1)
        return token

    def token_valido(self, token: str) -> bool:
        with self._lock:
            expira = self.tokens_validos.get(token)
        return expira is not None and expira > datetime.now(timezone.utc)


class _Handler(BaseHTTPRequestHandler):
    server_version = "SimuladorDGII/1.0"

    @property
    def sim(self) -> SimuladorDGII:
        return self.server.simulador

    def log_message(self, format, *args):  # noqa: A003 - API de BaseHTTPRequestHandler
        return

    # ─── Respuestas ────────────────────────────────────────────────────────

    def _json(self, status: int, payload: dict) -> None:
        cuerpo = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(cuerpo)))
        self.end_headers()
        self.wfile.write(cuerpo)

    def _xml(self, status: int, cuerpo: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", "text/xml; charset=utf-8")
        self.send_header("Content-Length", str(len(cuerpo)))
        self.end_headers()
        self.wfile.write(cuerpo)

    def _ruta(self) -> str:
        ruta = urlsplit(self.path).path
        # Permite probar con URL base que incluya /testecf o /certecf.
        for prefijo in ("/testecf", "/certecf"):
            if ruta.startswith(prefijo):
                return ruta[len(prefijo):]
        return ruta

    # ─── GET ───────────────────────────────────────────────────────────────

    def do_GET(self):
        if self._ruta() == SEMILLA_PATH:
            valor, fecha = self.sim.emitir_semilla()
            self._xml(200, self.sim.construir_semilla(valor, fecha))
            return
        self._json(404, {"error": "Recurso no encontrado"})

    # ─── POST ──────────────────────────────────────────────────────────────

    def do_POST(self):
        ruta = self._ruta()
        if ruta == VALIDAR_SEMILLA_PATH:
            self._validar_semilla()
            return
        if ruta == RECEPCION_PATH:
            self._recepcion()
            return
        self._json(404, {"error": "Recurso no encontrado"})

    def _validar_semilla(self):
        largo = int(self.headers.get("Content-Length", "0") or 0)
        cuerpo = self.rfile.read(largo)
        xml = _extraer_campo_xml(self.headers.get("Content-Type", ""), cuerpo)
        if not xml:
            self._json(400, {"error": "Campo multipart 'xml' ausente o vacío"})
            return

        try:
            validar_semilla(xml)
            verify_xml(xml)
        except (XsdValidationError, XmlSignatureVerificationError) as exc:
            self._json(
                400,
                {"error": f"Semilla inválida: falta firma o estructura incorrecta. {exc}"},
            )
            return

        token = self.sim.registrar_firma_valida()
        ahora = datetime.now(timezone.utc)
        payload = {
            "token": token,
            "expedido": _formatear_utc(ahora),
            "expira": _formatear_utc(ahora + timedelta(hours=1)),
        }
        if "application/json" in self.headers.get("Accept", "").lower():
            self._json(200, payload)
            return

        cuerpo_xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            "<RespuestaAutenticacion>"
            f"<token>{payload['token']}</token>"
            f"<expira>{payload['expira']}</expira>"
            f"<expedido>{payload['expedido']}</expedido>"
            "</RespuestaAutenticacion>"
        ).encode("utf-8")
        self._xml(200, cuerpo_xml)

    def _recepcion(self):
        autorizacion = self.headers.get("Authorization", "")
        token = (
            autorizacion[7:]
            if autorizacion.lower().startswith("bearer ")
            else ""
        )
        if not token or not self.sim.token_valido(token):
            self._json(401, {"error": "Unauthorized"})
            return

        # Consumir el cuerpo para no romper keep-alive.
        largo = int(self.headers.get("Content-Length", "0") or 0)
        if largo:
            self.rfile.read(largo)

        track_id = f"SIM-{uuid.uuid4().hex[:12].upper()}"
        self._xml(
            200,
            (
                '<?xml version="1.0" encoding="UTF-8"?>'
                f"<Respuesta><TrackId>{track_id}</TrackId></Respuesta>"
            ).encode("utf-8"),
        )
