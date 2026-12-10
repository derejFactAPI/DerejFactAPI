# ─── CERTIFICADOS.PY — apps/dgii/utils/certificados.py ───
"""
Acceso compartido al certificado digital activo de una empresa.

El .p12 y el PIN solo se cargan/descifran en memoria durante la firma. Estas
funciones viven aquí para ser reutilizadas por `dgii.services` y por el cliente
de autenticación DGII sin duplicar lógica.
"""
from empresas.models import Empresa


def get_certificado_activo(empresa: Empresa):
    """Obtiene el certificado activo de la empresa desde CertificadoDigital."""
    from empresas.models import CertificadoDigital

    cert = CertificadoDigital.objects.filter(empresa=empresa, activo=True).first()
    if not cert:
        raise ValueError(f"No hay certificado activo para empresa {empresa.rnc}")
    if not cert.archivo:
        raise ValueError(
            f"El certificado activo de {empresa.rnc} no tiene archivo .p12"
        )
    if not cert.pin_cifrado:
        raise ValueError(
            f"El certificado activo de {empresa.rnc} no tiene PIN configurado"
        )
    return cert


def cargar_p12_bytes(cert) -> bytes:
    """Lee el archivo .p12 en memoria sin escribir ni exponer rutas locales."""
    with cert.archivo.open("rb") as handle:
        return handle.read()


def get_cert_pin(empresa: Empresa, *, cert=None) -> str:
    """
    Obtiene el PIN del certificado descifrándolo desde CertificadoDigital.
    El PIN se descifra en memoria con Fernet y se descarta tras usarlo.
    """
    from empresas.crypto import descifrar

    cert = cert or get_certificado_activo(empresa)
    return descifrar(cert.pin_cifrado)


# Alias con los nombres históricos de `dgii.services` para facilitar la migración
# de imports y mocks existentes sin duplicar la implementación.
_get_certificado_activo = get_certificado_activo
_cargar_p12_bytes = cargar_p12_bytes
_get_cert_pin = get_cert_pin

