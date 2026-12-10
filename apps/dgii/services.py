# ─── SERVICES.PY — apps/dgii/services.py ───
"""
Servicios de integracion con DGII y manejo de contingencia.
"""
import hashlib
import logging
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.db import transaction

from comprobantes.models import Comprobante, ComprobanteEvento
from empresas.models import Empresa
from sequences.services import obtener_proximo_encf

from dgii.exceptions import CandadoAmbienteError
from dgii.utils.ambientes import (
    asegurar_candado_ambiente,
    resolver_ruta_dgii,
)
from dgii.utils.dgii_client import DgiiClient, DgiiClientError
from dgii.utils.xml_builder import build_ecf_xml
from dgii.utils.xml_signer import (
    XmlSigningError,
    cargar_pkcs12_memoria,
    extraer_certificado_der,
    extraer_codigo_seguridad,
    normalizar_fecha_hora_firma,
    sign_xml,
)
from dgii.utils.xsd_validator import validar_ecf, validar_ecf_estructura

logger = logging.getLogger(__name__)

# Los E32 por debajo de este monto se emiten como RFCE (F7), no como e-CF.
UMBRAL_E32_RFCE = Decimal("250000.00")


class EnvioE32NoPermitidoError(Exception):
    """Un e-CF tipo 32 por debajo del umbral debe emitirse como RFCE (F7)."""


def validar_reglas_de_envio(comprobante: Comprobante) -> None:
    """Reglas de negocio que impiden enviar un comprobante a DGII."""
    if int(comprobante.tipo_ecf) == 32 and Decimal(comprobante.monto_total) < UMBRAL_E32_RFCE:
        raise EnvioE32NoPermitidoError(
            "Los e-CF tipo 32 con monto total menor a RD$250,000.00 deben emitirse "
            "como RFCE (F7). Envío bloqueado; no se firmó ni se contactó a DGII."
        )


def _validar_comprobante_en_ambiente(comprobante: Comprobante) -> str:
    """Verifica candado de instancia y pertenencia del comprobante al ambiente activo."""
    ambiente_activo = asegurar_candado_ambiente()
    if comprobante.ambiente != ambiente_activo:
        raise CandadoAmbienteError(
            f"El comprobante {comprobante.id} pertenece al ambiente '{comprobante.ambiente}', "
            f"incompatible con la instancia actual ('{ambiente_activo}')."
        )
    return ambiente_activo


def _crear_evento(comprobante, estado_anterior, estado_nuevo, mensaje=""):
    ComprobanteEvento.objects.create(
        comprobante=comprobante,
        estado_anterior=estado_anterior or "",
        estado_nuevo=estado_nuevo,
        mensaje=mensaje or "",
    )


def _get_certificado_activo(empresa: Empresa):
    """
    Obtiene el certificado activo de la empresa desde CertificadoDigital.
    """
    from empresas.models import CertificadoDigital

    cert = CertificadoDigital.objects.filter(
        empresa=empresa, activo=True
    ).first()
    if not cert:
        raise ValueError(
            f"No hay certificado activo para empresa {empresa.rnc}"
        )
    if not cert.archivo:
        raise ValueError(
            f"El certificado activo de {empresa.rnc} no tiene archivo .p12"
        )
    if not cert.pin_cifrado:
        raise ValueError(
            f"El certificado activo de {empresa.rnc} no tiene PIN configurado"
        )
    return cert


def _cargar_p12_bytes(cert) -> bytes:
    """Lee el archivo .p12 en memoria sin escribir ni exponer rutas locales."""
    with cert.archivo.open("rb") as handle:
        return handle.read()


def _get_cert_pin(empresa: Empresa, *, cert=None) -> str:
    """
    Obtiene el PIN del certificado descifrándolo desde CertificadoDigital.
    El PIN se descifra en memoria con Fernet y se descarta tras usarlo.
    """
    from empresas.crypto import descifrar

    cert = cert or _get_certificado_activo(empresa)
    return descifrar(cert.pin_cifrado)


def _leer_xml_guardado_si_existe(comprobante: Comprobante) -> bytes | None:
    """
    Si el comprobante ya tiene un XML firmado guardado, verifica su SHA-256
    contra `xml_hash` y devuelve exactamente esos bytes para reutilizarlos sin re-firmar.
    """
    if not comprobante.xml_path:
        return None
    if not comprobante.xml_hash:
        raise ValueError(
            "El comprobante tiene xml_path sin xml_hash registrado; integridad no verificable."
        )
    ruta = Path(comprobante.xml_path)
    if not ruta.is_file():
        raise ValueError(
            "El XML firmado guardado no se encuentra en almacenamiento."
        )
    xml_bytes = ruta.read_bytes()
    hash_actual = hashlib.sha256(xml_bytes).hexdigest()
    if hash_actual != comprobante.xml_hash:
        raise ValueError(
            "El hash SHA-256 del XML firmado guardado no coincide con xml_hash."
        )
    return xml_bytes


def _xml_path_for_comprobante(comprobante: Comprobante) -> str:
    base = getattr(settings, "XML_BASE_PATH", None) or ""
    if not base:
        base = "/var/derejfact/xmls/"
    year = comprobante.fecha_emision.year
    nombre = comprobante.encf or f"{comprobante.id}"
    return f"{base.rstrip('/')}/{comprobante.empresa_id}/ecf/{year}/{nombre}.xml"


def _save_xml(xml_bytes: bytes, path: str) -> str:
    import os

    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as handle:
        handle.write(xml_bytes)
    return hashlib.sha256(xml_bytes).hexdigest()


def _verificar_certificado_embebido_coincide(
    xml_firmado: bytes, p12_bytes: bytes, cert_pin: str
) -> None:
    """
    Comprueba de forma obligatoria que el XML firmado contiene <ds:X509Certificate>
    y que su certificado DER coincide byte a byte con el .p12 seleccionado.
    """
    from cryptography.hazmat.primitives import serialization

    der_embebido = extraer_certificado_der(xml_firmado)
    if der_embebido is None:
        raise XmlSigningError(
            "El XML firmado no contiene <ds:X509Certificate>; no se puede verificar identidad."
        )
    _, cert_esperado = cargar_pkcs12_memoria(p12_bytes, cert_pin)
    der_esperado = cert_esperado.public_bytes(serialization.Encoding.DER)
    if der_embebido != der_esperado:
        raise XmlSigningError(
            "El certificado embebido en el XML firmado no corresponde al certificado activo seleccionado."
        )


def _preparar_envio(comprobante: Comprobante) -> bytes:
    """
    Build + gate pre-firma + firma + gate XSD + guardado del XML.

    Si el XML firmado ya estaba guardado (reintento), reutiliza esos bytes tras
    verificar `xml_hash` sin volver a firmar.
    No cambia estados: devuelve el XML firmado y persiste xml_path/xml_hash/fecha_hora_firma/
    codigo_seguridad_dgii/certificado_usado. El paso a ENVIADO lo hace emitir_ecf() bajo lock.
    """
    validar_reglas_de_envio(comprobante)

    xml_reutilizado = _leer_xml_guardado_si_existe(comprobante)
    if xml_reutilizado is not None:
        return xml_reutilizado

    detalles = list(comprobante.detalles.all())
    xml_bytes = build_ecf_xml(comprobante, detalles)

    # Gate F1 (pre-firma): detecta XML inválido antes de firmar. No cuesta criptografía
    # y evita gastar el certificado en un documento que la DGII rechazaría por estructura.
    validar_ecf_estructura(xml_bytes, comprobante.tipo_ecf)

    cert = _get_certificado_activo(comprobante.empresa)
    p12_bytes = _cargar_p12_bytes(cert)
    cert_pin = _get_cert_pin(comprobante.empresa, cert=cert)
    fecha_firma = normalizar_fecha_hora_firma()
    xml_firmado = sign_xml(
        xml_bytes,
        p12_bytes,
        cert_pin,
        fecha_hora_firma=fecha_firma,
    )

    _verificar_certificado_embebido_coincide(xml_firmado, p12_bytes, cert_pin)
    codigo_seguridad = extraer_codigo_seguridad(xml_firmado)

    # Gate F2: el XSD de DGII exige la firma (xs:any minOccurs=1), así que se valida el
    # XML ya firmado, que es el artefacto exacto que se envía. Un XML inválido no se
    # guarda ni sale a la red.
    validar_ecf(xml_firmado, comprobante.tipo_ecf)

    xml_path = _xml_path_for_comprobante(comprobante)
    xml_hash = _save_xml(xml_firmado, xml_path)

    with transaction.atomic():
        c = Comprobante.objects.select_for_update().get(pk=comprobante.id)
        c.xml_path = xml_path
        c.xml_hash = xml_hash
        c.xml_version = "1.0"
        c.fecha_hora_firma = fecha_firma
        c.codigo_seguridad_dgii = codigo_seguridad
        c.certificado_usado = cert
        c.save(
            update_fields=[
                "xml_path",
                "xml_hash",
                "xml_version",
                "fecha_hora_firma",
                "codigo_seguridad_dgii",
                "certificado_usado",
                "actualizado_at",
            ]
        )

    return xml_firmado


def _enviar_xml(comprobante: Comprobante, xml_firmado: bytes) -> tuple[dict, int]:
    """Envía por HTTP un XML ya preparado. No toca estados."""
    client = DgiiClient(comprobante.empresa)
    respuesta = client.enviar_ecf(xml_firmado)
    return respuesta, client.timeout


def _ejecutar_envio(comprobante: Comprobante) -> tuple[dict, int]:
    """
    Pipeline completo (preparar + enviar) sin tocar estados.

    Se conserva para pruebas y llamadas directas. emitir_ecf() usa
    _preparar_envio() + _enviar_xml() para marcar ENVIADO entre ambos pasos.
    """
    xml_firmado = _preparar_envio(comprobante)
    return _enviar_xml(comprobante, xml_firmado)


def _registrar_fallo_preparacion(comprobante_id: str, error: Exception) -> None:
    """
    Deja visible un fallo de preparación sin cambiar el estado del comprobante.

    Se ejecuta en su propia transacción, después de que la preparación fallida ya
    se revirtió. `ultimo_error` y el evento quedan persistidos.
    """
    try:
        with transaction.atomic():
            comprobante = Comprobante.objects.select_for_update().get(pk=comprobante_id)
            comprobante.ultimo_error = str(error)[:2000]
            comprobante.save(update_fields=["ultimo_error", "actualizado_at"])
            _crear_evento(
                comprobante,
                comprobante.estado,
                comprobante.estado,
                f"Fallo al preparar envío DGII: {error}",
            )
    except Exception:
        # Nunca enmascarar el error original del envío por un fallo al registrarlo.
        logger.exception(
            "No se pudo registrar el fallo de preparación del comprobante %s",
            comprobante_id,
        )


def emitir_ecf(comprobante_id: str, forzar_reintento=False) -> Comprobante:
    """
    Emite un e-CF contra DGII.

    La preparación (XML, gates, firma) ocurre dentro del lock y ANTES de marcar
    `estado_dgii = ENVIADO`. Si falla, el comprobante conserva su estado y deja un
    `ComprobanteEvento` con el error. Una segunda llamada sobre ENVIADO o INCIERTO
    retorna sin preparar ni enviar (sin doble envío ni reenvío sin consulta).
    """
    try:
        with transaction.atomic():
            comprobante = (
                Comprobante.objects
                .select_for_update()
                .select_related("empresa")
                .get(pk=comprobante_id)
            )

            if comprobante.estado_dgii == Comprobante.ESTADO_DGII_ACEPTADO:
                return comprobante

            if comprobante.estado_dgii == Comprobante.ESTADO_DGII_RECHAZADO and not forzar_reintento:
                return comprobante

            # ENVIADO ya está preparado o en vuelo; INCIERTO exige consulta antes de
            # reenviar (F5). En ambos casos se retorna sin preparar ni llamar a DGII.
            if comprobante.estado_dgii in (
                Comprobante.ESTADO_DGII_ENVIADO,
                Comprobante.ESTADO_DGII_INCIERTO,
            ):
                return comprobante

            # Se valida candado y reglas antes de mutar cualquier estado.
            _validar_comprobante_en_ambiente(comprobante)
            validar_reglas_de_envio(comprobante)

            if not comprobante.encf:
                comprobante.encf = obtener_proximo_encf(
                    comprobante.empresa,
                    comprobante.tipo_ecf,
                    comprobante=comprobante,
                )
                comprobante.save(update_fields=["encf", "actualizado_at"])

            estado_anterior = comprobante.estado

            # Preparación bajo el mismo lock: si build/gate/firma fallan, la transacción
            # se revierte y el comprobante conserva estado. Una segunda llamada espera
            # el lock y luego ve ENVIADO, así que no prepara en paralelo.
            xml_firmado = _preparar_envio(comprobante)

            comprobante.estado = Comprobante.ESTADO_EMITIDO
            comprobante.estado_dgii = Comprobante.ESTADO_DGII_ENVIADO
            comprobante.save(update_fields=[
                "encf", "estado", "estado_dgii", "actualizado_at",
            ])

            _crear_evento(comprobante, estado_anterior,
                          comprobante.estado, "Inicio de envio DGII")
    except (EnvioE32NoPermitidoError, CandadoAmbienteError):
        raise
    except Exception as exc:
        _registrar_fallo_preparacion(comprobante_id, exc)
        raise

    try:
        respuesta, _timeout = _enviar_xml(comprobante, xml_firmado)
    except DgiiClientError as exc:
        es_timeout = "timeout" in str(exc).lower() or "timed out" in str(exc).lower()
        if es_timeout:
            # Un timeout deja el resultado fiscal desconocido: hay que consultar antes
            # de reenviar. Nunca se marca CONTINGENCIA por timeout (evita auto-reenvío).
            _marcar_incierto(comprobante_id, str(exc))
        else:
            _marcar_error_red(comprobante_id, str(exc))
        raise

    track_id = respuesta.get("track_id") or ""
    estado_dgii_final_str = respuesta.get("estado") or ""

    with transaction.atomic():
        comprobante = Comprobante.objects.select_for_update().get(pk=comprobante_id)
        estado_dgii_anterior = comprobante.estado_dgii

        comprobante.track_id_dgii = track_id
        comprobante.intentos_envio = comprobante.intentos_envio + 1
        comprobante.ultimo_error = ""

        if estado_dgii_final_str == "ACEPTADO":
            comprobante.estado_dgii = Comprobante.ESTADO_DGII_ACEPTADO
        elif estado_dgii_final_str == "RECHAZADO":
            comprobante.estado_dgii = Comprobante.ESTADO_DGII_RECHAZADO

        comprobante.save(update_fields=[
            "track_id_dgii", "estado_dgii",
            "intentos_envio", "ultimo_error", "actualizado_at",
        ])

        _crear_evento(comprobante, estado_dgii_anterior,
                      comprobante.estado_dgii, "Envio DGII completado")

        _crear_dgiilog_envio(comprobante, track_id, estado_dgii_final_str)

    from webhooks.services import disparar_webhook
    if comprobante.estado_dgii in (
        Comprobante.ESTADO_DGII_ACEPTADO,
        Comprobante.ESTADO_DGII_RECHAZADO,
    ):
        disparar_webhook(
            comprobante.empresa,
            f"comprobante.{comprobante.estado_dgii.lower()}",
            {
                "comprobante_id": str(comprobante.id),
                "encf": comprobante.encf,
                "estado": comprobante.estado_dgii,
                "rnc": comprobante.empresa.rnc,
                "fecha_emision": comprobante.fecha_emision.isoformat(),
            },
        )

    return comprobante


def _crear_dgiilog_envio(comprobante, track_id, estado_final):
    from dgii.models import DGIILog
    ambiente_activo = asegurar_candado_ambiente()
    _, endpoint, _ = resolver_ruta_dgii("recepcion_ecf", ambiente=ambiente_activo)
    DGIILog.objects.create(
        empresa=comprobante.empresa,
        comprobante=comprobante,
        ambiente=ambiente_activo,
        tipo_operacion="ENVIO_ECF",
        endpoint=endpoint,
        estado_respuesta=estado_final or "",
        codigo_dgii=track_id[:50],
        exitoso=estado_final == "ACEPTADO",
    )


def _marcar_incierto(comprobante_id: str, error: str):
    """Timeout de red: el resultado fiscal es desconocido. Exige consulta previa."""
    with transaction.atomic():
        comprobante = Comprobante.objects.select_for_update().get(pk=comprobante_id)
        estado_dgii_anterior = comprobante.estado_dgii
        comprobante.estado = Comprobante.ESTADO_EMITIDO
        comprobante.estado_dgii = Comprobante.ESTADO_DGII_INCIERTO
        comprobante.intentos_envio = comprobante.intentos_envio + 1
        comprobante.ultimo_error = error[:2000]
        comprobante.save(update_fields=[
            "estado", "estado_dgii", "intentos_envio", "ultimo_error", "actualizado_at",
        ])
        _crear_evento(comprobante, estado_dgii_anterior,
                      comprobante.estado_dgii, "Timeout DGII: estado incierto")


def _marcar_error_red(comprobante_id: str, error: str):
    with transaction.atomic():
        comprobante = Comprobante.objects.select_for_update().get(pk=comprobante_id)
        estado_dgii_anterior = comprobante.estado_dgii
        comprobante.estado_dgii = Comprobante.ESTADO_DGII_ERROR_RED
        comprobante.intentos_envio = comprobante.intentos_envio + 1
        comprobante.ultimo_error = error[:2000]
        comprobante.save(update_fields=[
            "estado_dgii", "intentos_envio", "ultimo_error", "actualizado_at",
        ])
        _crear_evento(comprobante, estado_dgii_anterior,
                      comprobante.estado_dgii, "Error de red DGII")


def marcar_error_tecnico(comprobante_id: str, error: str):
    with transaction.atomic():
        comprobante = Comprobante.objects.select_for_update().get(pk=comprobante_id)
        estado_anterior = comprobante.estado
        comprobante.estado = Comprobante.ESTADO_ERROR
        comprobante.intentos_envio = comprobante.intentos_envio + 1
        comprobante.ultimo_error = error[:2000]
        comprobante.save(
            update_fields=["estado", "intentos_envio", "ultimo_error", "actualizado_at"])
        _crear_evento(comprobante, estado_anterior,
                      comprobante.estado, "Error tecnico DGII")


def consultar_estado(comprobante_id: str) -> Comprobante:
    comprobante = Comprobante.objects.select_related(
        "empresa").get(pk=comprobante_id)
    ambiente_activo = _validar_comprobante_en_ambiente(comprobante)
    if not comprobante.track_id_dgii:
        return comprobante

    client = DgiiClient(comprobante.empresa)
    respuesta = client.consultar_estado(comprobante.track_id_dgii)
    estado = respuesta.get("estado")
    if not estado:
        return comprobante

    with transaction.atomic():
        comprobante = Comprobante.objects.select_for_update().get(pk=comprobante_id)
        estado_dgii_anterior = comprobante.estado_dgii
        comprobante.estado_dgii = estado
        comprobante.save(update_fields=["estado_dgii", "actualizado_at"])
        _crear_evento(comprobante, estado_dgii_anterior,
                      comprobante.estado_dgii, "Consulta estado DGII")

    from dgii.models import DGIILog
    _, endpoint, _ = resolver_ruta_dgii(
        "consulta_resultado",
        ambiente=ambiente_activo,
        query_params={"trackid": comprobante.track_id_dgii},
    )
    DGIILog.objects.create(
        empresa=comprobante.empresa,
        comprobante=comprobante,
        ambiente=ambiente_activo,
        tipo_operacion="CONSULTA_ESTADO",
        endpoint=endpoint,
        estado_respuesta=estado,
        exitoso=estado == "ACEPTADO",
    )

    from webhooks.services import disparar_webhook
    if estado in (
        "ACEPTADO",
        "RECHAZADO",
    ):
        disparar_webhook(
            comprobante.empresa,
            f"comprobante.{estado.lower()}",
            {
                "comprobante_id": str(comprobante.id),
                "encf": comprobante.encf,
                "estado": estado,
                "rnc": comprobante.empresa.rnc,
                "fecha_emision": comprobante.fecha_emision.isoformat(),
            },
        )

    return comprobante


def _parse_jwt_exp(token: str):
    import jwt

    try:
        data = jwt.decode(token, options={"verify_signature": False})
    except Exception:
        return None
    exp = data.get("exp")
    if not exp:
        return None
    return datetime.fromtimestamp(exp, tz=timezone.utc)
