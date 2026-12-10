"""
Firma y verificación XMLDSig de comprobantes electrónicos e-CF en perfil DGII.

Reglas del perfil DGII (ver docs/feature/003-firma-perfil-dgii.md):
- Canonicalización: C14N inclusivo (http://www.w3.org/TR/2001/REC-xml-c14n-20010315).
- Algoritmo de firma: RSA-SHA256; digest: SHA-256; transform: ENVELOPED.
- Referencia: URI="" (sin atributo Id en <ECF>); prefijo de firma: ns="ds".
- <FechaHoraFirma> en hora RD (America/Santo_Domingo, dd-MM-AAAA HH:mm:ss) justo
  antes de <ds:Signature>, con <ds:Signature> como último hijo del root.
- Parser seguro (sin entidades ni red) con remove_blank_text=True SOLO al firmar
  (XML compacto); verify_xml parsea SIN remove_blank_text para no aceptar XML
  alterados por indentación/espacios.
- .p12 y PIN solo en memoria; nunca a disco, logs ni mensajes de error.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
from copy import deepcopy
from datetime import datetime, timezone as dt_timezone
from zoneinfo import ZoneInfo

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.serialization import pkcs12
from lxml import etree
import xmlsec

ZONA_RD = ZoneInfo("America/Santo_Domingo")
DS_NS = "http://www.w3.org/2000/09/xmldsig#"
C14N_INCLUSIVO_URI = "http://www.w3.org/TR/2001/REC-xml-c14n-20010315"
RSA_SHA256_URI = "http://www.w3.org/2001/04/xmldsig-more#rsa-sha256"
SHA256_URI = "http://www.w3.org/2001/04/xmlenc#sha256"
ENVELOPED_URI = "http://www.w3.org/2000/09/xmldsig#enveloped-signature"
MIN_RSA_BITS = 2048

_PARSER_SEGURO_COMPACTO = dict(
    resolve_entities=False,
    no_network=True,
    load_dtd=False,
    remove_blank_text=True,
)
_PARSER_SEGURO_ESTRICTO = dict(
    resolve_entities=False,
    no_network=True,
    load_dtd=False,
)


class XmlSigningError(Exception):
    """Error al cargar credenciales, validar certificado o firmar el XML."""


class XmlSignatureVerificationError(Exception):
    """La firma XMLDSig no es válida o no cumple el perfil DGII."""


def normalizar_fecha_hora_firma(valor: datetime | None = None) -> datetime:
    """Devuelve un datetime aware en hora RD con microsecond=0."""
    if valor is None:
        valor = datetime.now(dt_timezone.utc)
    if valor.tzinfo is None:
        valor = valor.replace(tzinfo=dt_timezone.utc)
    return valor.astimezone(ZONA_RD).replace(microsecond=0)


def formatear_fecha_hora_rd(valor: datetime) -> str:
    """Formatea un datetime en hora RD (America/Santo_Domingo) como dd-MM-AAAA HH:mm:ss."""
    return normalizar_fecha_hora_firma(valor).strftime("%d-%m-%Y %H:%M:%S")


def _validar_hora(now: datetime | None) -> datetime:
    if now is None:
        return datetime.now(dt_timezone.utc)
    if now.tzinfo is None:
        return now.replace(tzinfo=dt_timezone.utc)
    return now.astimezone(dt_timezone.utc)


def cargar_pkcs12_memoria(
    p12_bytes: bytes,
    cert_pin: str | bytes,
    *,
    now: datetime | None = None,
) -> tuple[rsa.RSAPrivateKey, x509.Certificate]:
    """
    Carga y valida un PKCS#12 exclusivamente desde bytes en memoria.

    Valida: algoritmo RSA, longitud >= 2048 bits y vigencia X.509 contra `now`.
    Nunca incluye PIN ni material PEM en los mensajes de error.
    """
    if not isinstance(p12_bytes, (bytes, bytearray)) or not p12_bytes:
        raise XmlSigningError(
            "El certificado PKCS#12 debe entregarse como bytes no vacíos en memoria."
        )
    if cert_pin is None:
        raise XmlSigningError("El PIN del certificado no puede ser nulo.")

    pin_bytes = cert_pin.encode("utf-8") if isinstance(cert_pin, str) else bytes(cert_pin)
    try:
        private_key, cert, _cas = pkcs12.load_key_and_certificates(
            bytes(p12_bytes),
            pin_bytes,
        )
    except Exception:
        raise XmlSigningError(
            "No se pudo abrir el certificado PKCS#12 (PIN incorrecto o archivo inválido)."
        ) from None

    if private_key is None or cert is None:
        raise XmlSigningError(
            "El archivo PKCS#12 no contiene clave privada y certificado X.509."
        )

    if not isinstance(private_key, rsa.RSAPrivateKey):
        raise XmlSigningError(
            "El certificado digital debe usar una clave privada RSA."
        )

    if private_key.key_size < MIN_RSA_BITS:
        raise XmlSigningError(
            f"La clave RSA debe ser de al menos {MIN_RSA_BITS} bits "
            f"(actual: {private_key.key_size} bits)."
        )

    ahora = _validar_hora(now)
    if ahora < cert.not_valid_before_utc:
        raise XmlSigningError(
            "El certificado digital aún no está vigente."
        )
    if ahora > cert.not_valid_after_utc:
        raise XmlSigningError(
            "El certificado digital está vencido (fuera de vigencia)."
        )

    return private_key, cert


def extraer_codigo_seguridad(xml_o_signature_value: bytes | str) -> str:
    """
    Extrae los primeros 6 caracteres del base64 estándar de <ds:SignatureValue>,
    sin espacios ni saltos de línea.
    """
    if isinstance(xml_o_signature_value, (bytes, bytearray)):
        parser = etree.XMLParser(**_PARSER_SEGURO_ESTRICTO)
        try:
            root = etree.fromstring(bytes(xml_o_signature_value), parser)
        except etree.XMLSyntaxError as exc:
            raise XmlSigningError("No se pudo parsear el XML para extraer CodigoSeguridad.") from exc
        sv = root.find(f".//{{{DS_NS}}}SignatureValue")
        if sv is None or not sv.text or not sv.text.strip():
            raise XmlSigningError("El XML firmado no contiene <ds:SignatureValue>.")
        texto = sv.text
    else:
        texto = str(xml_o_signature_value)

    limpio = "".join(texto.split())
    if len(limpio) < 6:
        raise XmlSigningError("SignatureValue demasiado corto para generar CodigoSeguridad.")
    return limpio[:6]


def extraer_certificado_der(xml_bytes: bytes) -> bytes | None:
    """Devuelve los bytes DER de <ds:X509Certificate>, o None si no está presente."""
    parser = etree.XMLParser(**_PARSER_SEGURO_ESTRICTO)
    try:
        root = etree.fromstring(bytes(xml_bytes), parser)
    except etree.XMLSyntaxError as exc:
        raise XmlSigningError("XML inválido al inspeccionar el certificado embebido.") from exc

    cert_node = root.find(f".//{{{DS_NS}}}X509Certificate")
    if cert_node is None or not cert_node.text or not cert_node.text.strip():
        return None
    try:
        return base64.b64decode("".join(cert_node.text.split()), validate=True)
    except Exception:
        raise XmlSigningError("El nodo <ds:X509Certificate> no contiene base64 válido.") from None


def sign_xml(
    xml_bytes: bytes,
    p12_bytes: bytes,
    cert_pin: str,
    *,
    fecha_hora_firma: datetime | None = None,
    now: datetime | None = None,
) -> bytes:
    """
    Firma un XML e-CF en el perfil DGII y devuelve los bytes exactos serializados una sola vez.

    - `p12_bytes`: contenido PKCS#12 en memoria (no acepta rutas).
    - `fecha_hora_firma`: keyword-only; si es None se usa el reloj actual (microsecond=0).
    - `now`: keyword-only; reloj inyectable para validar vigencia X.509.
    """
    return _firmar_documento(
        xml_bytes,
        p12_bytes,
        cert_pin,
        fecha_hora_firma=fecha_hora_firma,
        now=now,
        incluir_fecha_hora_firma=True,
    )


def firmar_semilla(
    xml_bytes: bytes,
    p12_bytes: bytes,
    cert_pin: str,
    *,
    now: datetime | None = None,
) -> bytes:
    """
    Firma la semilla XMLDSig **sin `<FechaHoraFirma>`**, como exige `Semilla v.1.0.xsd`.

    Recibe los bytes exactos devueltos por `GET .../semilla`, reutiliza el firmador
    común (C14N inclusivo, RSA-SHA256, URI="", enveloped, ns="ds") y agrega
    `<ds:Signature>` como tercer hijo (`xs:any` del XSD). No reconstruye nodos a
    partir de `valor`/`fecha` ni asume más estructura que la raíz.
    """
    xml_firmado = _firmar_documento(
        xml_bytes,
        p12_bytes,
        cert_pin,
        now=now,
        incluir_fecha_hora_firma=False,
        preservar_espacios=True,
    )

    # Gate local: la firma debe dejar la semilla estructuralmente válida.
    from dgii.utils.xsd_validator import validar_semilla

    validar_semilla(xml_firmado)
    return xml_firmado


def _firmar_documento(
    xml_bytes: bytes,
    p12_bytes: bytes,
    cert_pin: str,
    *,
    fecha_hora_firma: datetime | None = None,
    now: datetime | None = None,
    incluir_fecha_hora_firma: bool,
    preservar_espacios: bool = False,
) -> bytes:
    """Núcleo compartido de firma. Serializa una única vez al final."""
    if not isinstance(xml_bytes, (bytes, bytearray)) or not xml_bytes:
        raise XmlSigningError("El documento XML debe proporcionarse como bytes no vacíos.")

    parser_opciones = (
        _PARSER_SEGURO_ESTRICTO if preservar_espacios else _PARSER_SEGURO_COMPACTO
    )
    parser = etree.XMLParser(**parser_opciones)
    try:
        root = etree.fromstring(bytes(xml_bytes), parser)
    except etree.XMLSyntaxError as exc:
        raise XmlSigningError(f"XML mal formado: {exc}") from exc

    if root.find("FechaHoraFirma") is not None or root.find(f".//{{{DS_NS}}}Signature") is not None:
        raise XmlSigningError(
            "El documento ya contiene FechaHoraFirma o Signature; no se permite re-firmar."
        )
    if root.find(".//Signature") is not None:
        raise XmlSigningError(
            "El documento ya contiene un nodo Signature; no se permite re-firmar."
        )

    private_key, cert = cargar_pkcs12_memoria(p12_bytes, cert_pin, now=now)

    pem_key = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    pem_cert = cert.public_bytes(encoding=serialization.Encoding.PEM)

    if incluir_fecha_hora_firma:
        fecha_dt = normalizar_fecha_hora_firma(fecha_hora_firma)
        fecha_node = etree.SubElement(root, "FechaHoraFirma")
        fecha_node.text = formatear_fecha_hora_rd(fecha_dt)

    signature_node = xmlsec.template.create(
        root,
        xmlsec.Transform.C14N,
        xmlsec.Transform.RSA_SHA256,
        ns="ds",
    )
    root.append(signature_node)

    ref = xmlsec.template.add_reference(
        signature_node,
        xmlsec.Transform.SHA256,
        uri="",
    )
    xmlsec.template.add_transform(ref, xmlsec.Transform.ENVELOPED)

    key_info = xmlsec.template.ensure_key_info(signature_node)
    x509_data = xmlsec.template.add_x509_data(key_info)
    # Pre-poblar <ds:X509Certificate> antes de ctx.sign() evita que libxmlsec1
    # inyecte saltos de línea dentro de <ds:X509Data> al firmar.
    x509_cert_node = etree.SubElement(x509_data, f"{{{DS_NS}}}X509Certificate")
    x509_cert_node.text = base64.b64encode(
        cert.public_bytes(serialization.Encoding.DER)
    ).decode("ascii")

    # xmlsec.template.* inserta '\n' entre nodos del template; limpiarlos ANTES de
    # ctx.sign() produce XML compacto sin alterar el documento después de firmar.
    for elem in signature_node.iter():
        if len(elem):
            if elem.text is not None and not elem.text.strip():
                elem.text = None
            for hijo in elem:
                if hijo.tail is not None and not hijo.tail.strip():
                    hijo.tail = None

    try:
        ctx = xmlsec.SignatureContext()
        key = xmlsec.Key.from_memory(pem_key, xmlsec.KeyFormat.PEM)
        key.load_cert_from_memory(pem_cert, xmlsec.KeyFormat.CERT_PEM)
        ctx.key = key
        ctx.sign(signature_node)
    except Exception:
        raise XmlSigningError("Error criptográfico al firmar el documento XML.") from None

    return etree.tostring(root, xml_declaration=True, encoding="UTF-8")


def verify_xml(xml_bytes: bytes) -> None:
    """
    Verifica integridad criptográfica de la firma XMLDSig y el perfil DGII
    usando `lxml` (C14N inclusivo, SIN `remove_blank_text`) + `cryptography`.

    Nota: verifica integridad contra el certificado embebido en <ds:X509Certificate>,
    no la identidad del emisor (esa correspondencia se valida contra `certificado_usado`).
    Nota técnica: `lxml` C14N y `xmlsec` comparten `libxml2`; `cryptography` ejecuta
    las primitivas SHA-256 y RSA-SHA256 sobre OpenSSL.
    """
    if not isinstance(xml_bytes, (bytes, bytearray)) or not xml_bytes:
        raise XmlSignatureVerificationError("El XML firmado no puede estar vacío.")

    parser = etree.XMLParser(**_PARSER_SEGURO_ESTRICTO)
    try:
        root = etree.fromstring(bytes(xml_bytes), parser)
    except etree.XMLSyntaxError as exc:
        raise XmlSignatureVerificationError(f"XML mal formado: {exc}") from exc

    hijos = list(root)
    if not hijos or hijos[-1].tag != f"{{{DS_NS}}}Signature":
        raise XmlSignatureVerificationError(
            "El último hijo de la raíz debe ser <ds:Signature>."
        )
    sig = hijos[-1]

    signed_info = sig.find(f"{{{DS_NS}}}SignedInfo")
    if signed_info is None:
        raise XmlSignatureVerificationError("Falta <ds:SignedInfo>.")

    c14n = signed_info.find(f"{{{DS_NS}}}CanonicalizationMethod")
    if c14n is None or c14n.get("Algorithm") != C14N_INCLUSIVO_URI:
        raise XmlSignatureVerificationError("CanonicalizationMethod no coincide con C14N inclusivo.")

    sig_method = signed_info.find(f"{{{DS_NS}}}SignatureMethod")
    if sig_method is None or sig_method.get("Algorithm") != RSA_SHA256_URI:
        raise XmlSignatureVerificationError("SignatureMethod no coincide con RSA-SHA256.")

    refs = signed_info.findall(f"{{{DS_NS}}}Reference")
    if len(refs) != 1 or refs[0].get("URI") != "":
        raise XmlSignatureVerificationError("Reference debe ser única y tener URI=''.")
    ref = refs[0]

    transforms = [t.get("Algorithm") for t in ref.findall(f"{{{DS_NS}}}Transforms/{{{DS_NS}}}Transform")]
    if transforms != [ENVELOPED_URI]:
        raise XmlSignatureVerificationError("Transforms debe contener únicamente enveloped-signature.")

    digest_method = ref.find(f"{{{DS_NS}}}DigestMethod")
    if digest_method is None or digest_method.get("Algorithm") != SHA256_URI:
        raise XmlSignatureVerificationError("DigestMethod no coincide con SHA-256.")

    digest_value_node = ref.find(f"{{{DS_NS}}}DigestValue")
    sig_value_node = sig.find(f"{{{DS_NS}}}SignatureValue")
    cert_node = sig.find(f".//{{{DS_NS}}}X509Certificate")
    if (
        digest_value_node is None or not digest_value_node.text
        or sig_value_node is None or not sig_value_node.text
        or cert_node is None or not cert_node.text
    ):
        raise XmlSignatureVerificationError(
            "Faltan DigestValue, SignatureValue o X509Certificate."
        )

    try:
        digest_esperado = base64.b64decode("".join(digest_value_node.text.split()), validate=True)
        firma_bytes = base64.b64decode("".join(sig_value_node.text.split()), validate=True)
        cert_der = base64.b64decode("".join(cert_node.text.split()), validate=True)
        cert = x509.load_der_x509_certificate(cert_der)
    except Exception:
        raise XmlSignatureVerificationError(
            "Base64 o certificado X.509 inválido en la firma."
        ) from None

    root_sin_sig = deepcopy(root)
    sig_copia = root_sin_sig[-1]
    root_sin_sig.remove(sig_copia)
    doc_c14n = etree.tostring(root_sin_sig, method="c14n", exclusive=False, with_comments=False)
    digest_calculado = hashlib.sha256(doc_c14n).digest()

    if not hmac.compare_digest(digest_calculado, digest_esperado):
        raise XmlSignatureVerificationError(
            "El DigestValue no coincide con el contenido del documento."
        )

    signed_info_c14n = etree.tostring(
        signed_info, method="c14n", exclusive=False, with_comments=False
    )
    pub_key = cert.public_key()
    if not isinstance(pub_key, rsa.RSAPublicKey):
        raise XmlSignatureVerificationError("La clave pública del certificado embebido no es RSA.")

    try:
        pub_key.verify(
            firma_bytes,
            signed_info_c14n,
            padding.PKCS1v15(),
            hashes.SHA256(),
        )
    except InvalidSignature:
        raise XmlSignatureVerificationError("La firma RSA-SHA256 no es válida.") from None
