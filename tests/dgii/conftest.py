from datetime import date, datetime, timedelta, timezone as dt_timezone
from decimal import Decimal

import pytest
from cryptography import x509
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.oid import NameOID
from django.conf import settings
from django.core.files.base import ContentFile

from empresas.models import CertificadoDigital, Empresa


def generar_p12_memoria(
    *,
    pin: bytes = b"test1234",
    cn: str = "Test DGII Cert",
    key_size: int = 2048,
    algorithm: str = "rsa",
    not_valid_before: datetime | None = None,
    not_valid_after: datetime | None = None,
) -> tuple[bytes, object, x509.Certificate]:
    """Genera un PKCS#12 autofirmado en memoria para pruebas (sin depender de fixtures binarios)."""
    if algorithm == "rsa":
        private_key = rsa.generate_private_key(public_exponent=65537, key_size=key_size)
    elif algorithm == "ec":
        private_key = ec.generate_private_key(ec.SECP256R1())
    else:
        raise ValueError(f"Algoritmo no soportado en helper de test: {algorithm}")

    now = datetime.now(dt_timezone.utc)
    inicio = not_valid_before or (now - timedelta(days=1))
    fin = not_valid_after or (now + timedelta(days=3650))

    subject = issuer = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(private_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(inicio)
        .not_valid_after(fin)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .sign(private_key, hashes.SHA256())
    )
    p12_bytes = pkcs12.serialize_key_and_certificates(
        name=cn.encode("utf-8"),
        key=private_key,
        cert=cert,
        cas=None,
        encryption_algorithm=serialization.BestAvailableEncryption(pin),
    )
    return p12_bytes, private_key, cert


@pytest.fixture(autouse=True)
def _limpiar_cache_candado_dgii():
    from dgii.utils.ambientes import limpiar_cache_candado

    limpiar_cache_candado()
    yield
    limpiar_cache_candado()


@pytest.fixture(scope="session")
def p12_pin() -> bytes:
    return b"test1234"


@pytest.fixture
def p12_pin_encrypted(p12_pin: bytes, fernet_key: bytes) -> str:
    """Genera el PIN cifrado al vuelo: no se versiona ningún secreto."""
    return Fernet(fernet_key).encrypt(p12_pin).decode()


@pytest.fixture
def fernet_key() -> bytes:
    key = getattr(settings, "FERNET_KEY", None)
    if key is None:
        key = "9Thw-W58npEtdZ_SPCsEt-ySN8hS9-r7KhbRmICC144="
    return key.encode() if isinstance(key, str) else key


@pytest.fixture(scope="session")
def p12_bundle(p12_pin: bytes):
    return generar_p12_memoria(pin=p12_pin)


@pytest.fixture(scope="session")
def p12_bytes(p12_bundle) -> bytes:
    return p12_bundle[0]


@pytest.fixture(scope="session")
def private_key(p12_bundle):
    return p12_bundle[1]


@pytest.fixture(scope="session")
def certificate(p12_bundle):
    return p12_bundle[2]


@pytest.fixture(scope="session")
def xml_e31_firmado(p12_bytes: bytes, p12_pin: bytes) -> bytes:
    """Fixture E31 firmado una vez por sesión con el mismo .p12 de `certificado_digital`."""
    from pathlib import Path
    from lxml import etree
    from dgii.utils.xml_signer import sign_xml

    fixture_path = Path(__file__).resolve().parents[1] / "fixtures" / "ecf" / "e31-valido.xml"
    root = etree.fromstring(fixture_path.read_bytes())
    for tag in ("FechaHoraFirma", "Signature", "{http://www.w3.org/2000/09/xmldsig#}Signature"):
        nodo = root.find(tag)
        if nodo is not None:
            root.remove(nodo)
    xml_sin_firma = etree.tostring(root, xml_declaration=True, encoding="UTF-8")
    return sign_xml(xml_sin_firma, p12_bytes, p12_pin.decode("utf-8"))


@pytest.fixture
def empresa(db):
    return Empresa.objects.create(
        rnc="99999999999",
        razon_social="Test Empresa DGII",
        ambiente=Empresa.AMBIENTE_TEST,
        estado=Empresa.ESTADO_ACTIVA,
    )


@pytest.fixture
def certificado_digital(empresa, p12_bytes, p12_pin, fernet_key):
    f = Fernet(fernet_key)
    pin_cifrado = f.encrypt(p12_pin).decode()

    hoy = datetime.now(dt_timezone.utc).date()
    cert = CertificadoDigital.objects.create(
        empresa=empresa,
        alias="Test Cert",
        pin_cifrado=pin_cifrado,
        vigencia_desde=hoy - timedelta(days=1),
        vigencia_hasta=hoy + timedelta(days=3650),
        activo=True,
    )
    cert.archivo.save("test_cert.p12", ContentFile(p12_bytes))
    return cert


@pytest.fixture
def comprobante_e31(empresa):
    """Comprobante E31 con datos ficticios válidos para el XSD."""
    from comprobantes.models import Comprobante, ComprobanteDetalle
    from sequences.models import Secuencial

    empresa.direccion = "AV. DEMO 1"
    empresa.save(update_fields=["direccion"])

    Secuencial.objects.create(
        empresa=empresa,
        tipo_ecf=31,
        minimo_asignado=1,
        maximo_asignado=1000,
        fecha_vencimiento_secuencia=date(2027, 12, 31),
    )
    comprobante = Comprobante.objects.create(
        empresa=empresa,
        tipo_ecf=31,
        encf="E310000000001",
        rnc_comprador="101000002",
        razon_social_comprador="CLIENTE DEMO SRL",
        fecha_emision=datetime(2026, 12, 8, 14, 35, tzinfo=dt_timezone.utc),
        monto_gravado=Decimal("1000.00"),
        monto_itbis=Decimal("180.00"),
        monto_total=Decimal("1180.00"),
    )
    ComprobanteDetalle.objects.create(
        comprobante=comprobante,
        numero_linea=1,
        indicador_facturacion=1,
        nombre_item="PRODUCTO DEMO",
        indicador_bien_servicio=1,
        cantidad=Decimal("1.00"),
        unidad_medida=1,
        precio_unitario_item=Decimal("1000.00"),
        monto_item=Decimal("1000.00"),
    )
    return comprobante


@pytest.fixture
def comprobante_e32(empresa):
    """Comprobante E32 con datos ficticios; monto total por debajo del umbral RFCE."""
    from comprobantes.models import Comprobante, ComprobanteDetalle

    empresa.direccion = "AV. DEMO 1"
    empresa.save(update_fields=["direccion"])

    comprobante = Comprobante.objects.create(
        empresa=empresa,
        tipo_ecf=32,
        encf="E320000000001",
        rnc_comprador="101000002",
        razon_social_comprador="CLIENTE DEMO SRL",
        fecha_emision=datetime(2026, 12, 8, 14, 35, tzinfo=dt_timezone.utc),
        monto_gravado=Decimal("1000.00"),
        monto_itbis=Decimal("180.00"),
        monto_total=Decimal("1180.00"),
    )
    ComprobanteDetalle.objects.create(
        comprobante=comprobante,
        numero_linea=1,
        indicador_facturacion=1,
        nombre_item="PRODUCTO DEMO",
        indicador_bien_servicio=1,
        cantidad=Decimal("1.00"),
        unidad_medida=1,
        precio_unitario_item=Decimal("1000.00"),
        monto_item=Decimal("1000.00"),
    )
    return comprobante


@pytest.fixture
def comprobante_e34(comprobante_e31):
    """Comprobante E34 válido para el XSD referenciando `comprobante_e31`."""
    from comprobantes.models import Comprobante, ComprobanteDetalle

    nota = Comprobante.objects.create(
        empresa=comprobante_e31.empresa,
        tipo_ecf=34,
        encf="E340000000001",
        fecha_emision=datetime(2026, 12, 10, 14, 35, tzinfo=dt_timezone.utc),
        comprobante_referencia=comprobante_e31,
        codigo_modificacion=3,
        razon_modificacion="AJUSTE DE PRECIO",
        monto_gravado=Decimal("1000.00"),
        monto_itbis=Decimal("180.00"),
        monto_total=Decimal("1180.00"),
    )
    ComprobanteDetalle.objects.create(
        comprobante=nota,
        numero_linea=1,
        indicador_facturacion=1,
        nombre_item="PRODUCTO DEMO",
        indicador_bien_servicio=1,
        cantidad=Decimal("1.00"),
        unidad_medida=1,
        precio_unitario_item=Decimal("1000.00"),
        monto_item=Decimal("1000.00"),
    )
    return nota
