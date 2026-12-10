"""F4 Bloque 3 — flujo real contra el simulador HTTP local de DGII."""
from datetime import datetime, timedelta, timezone as dt_timezone

import pytest
import requests
from django.test import override_settings
from lxml import etree

from empresas.crypto import cifrar, descifrar
from empresas.models import TokenDGII
from tests.dgii.simulador import SimuladorDGII


@pytest.fixture
def simulador():
    with SimuladorDGII() as sim:
        yield sim


@pytest.fixture
def ambiente_simulado(db):
    from dgii.models import EstadoAmbienteDGII
    from dgii.utils.ambientes import limpiar_cache_candado

    EstadoAmbienteDGII.objects.create(ambiente_actual="simulado")
    limpiar_cache_candado()
    yield
    limpiar_cache_candado()


@pytest.mark.django_db
def test_flujo_semilla_firma_validarsemilla_y_token(
    empresa, certificado_digital, simulador, ambiente_simulado
):
    from dgii.utils.dgii_client import DgiiClient

    with override_settings(DGII_AMBIENTE="simulado", DGII_SIMULADO_URL=simulador.url):
        token = DgiiClient(empresa)._get_token()

    assert token in simulador.tokens_validos
    assert simulador.firmas_validas == 1
    assert simulador.semillas_emitidas

    token_bd = TokenDGII.objects.get(empresa=empresa, ambiente="simulado", activo=True)
    assert descifrar(token_bd.token_cifrado) == token


@pytest.mark.django_db
def test_simulador_rechaza_semilla_sin_firma(
    empresa, certificado_digital, simulador, ambiente_simulado
):
    sin_firma = (
        b'<?xml version="1.0" encoding="utf-8"?>'
        b"<SemillaModel><valor>x</valor>"
        b"<fecha>2019-03-13T14:33:32-04:00</fecha></SemillaModel>"
    )
    respuesta = requests.post(
        f"{simulador.url}/autenticacion/api/autenticacion/validarsemilla",
        files={"xml": ("semilla.xml", sin_firma, "text/xml")},
        headers={"Accept": "application/json"},
        timeout=5,
    )
    assert respuesta.status_code == 400
    assert "firma" in respuesta.json()["error"].lower()


@pytest.mark.django_db
def test_simulador_rechaza_semilla_alterada_despues_de_firmar(
    empresa, certificado_digital, simulador, ambiente_simulado
):
    from dgii.utils.dgii_client import DgiiClient

    with override_settings(DGII_AMBIENTE="simulado", DGII_SIMULADO_URL=simulador.url):
        client = DgiiClient(empresa)
        semilla = requests.get(
            f"{simulador.url}/autenticacion/api/autenticacion/semilla", timeout=5
        ).content
        firmada = client._firmar_semilla(semilla)

    alterada = firmada.replace(b"<valor>", b"<valor>ALTERADA", 1)
    respuesta = requests.post(
        f"{simulador.url}/autenticacion/api/autenticacion/validarsemilla",
        files={"xml": ("semilla.xml", alterada, "text/xml")},
        headers={"Accept": "application/json"},
        timeout=5,
    )
    assert respuesta.status_code == 400


@pytest.mark.django_db
def test_simulador_exige_bearer_en_recepcion(
    empresa, certificado_digital, simulador, ambiente_simulado
):
    respuesta = requests.post(
        f"{simulador.url}/recepcion/api/facturaselectronicas",
        data=b"<ECF/>",
        headers={"Content-Type": "application/xml"},
        timeout=5,
    )
    assert respuesta.status_code == 401


@pytest.mark.django_db
def test_401_real_dispara_refresh_y_reintento_contra_simulador(
    empresa, certificado_digital, simulador, ambiente_simulado
):
    from dgii.utils.dgii_client import DgiiClient

    now = datetime.now(dt_timezone.utc)
    token_viejo = TokenDGII.objects.create(
        empresa=empresa,
        ambiente="simulado",
        token_cifrado=cifrar("token-invalido"),
        expedido_at=now,
        expira_at=now + timedelta(minutes=30),
        activo=True,
    )

    with override_settings(DGII_AMBIENTE="simulado", DGII_SIMULADO_URL=simulador.url):
        resultado = DgiiClient(empresa).enviar_ecf(b"<ECF/>")

    assert resultado["track_id"].startswith("SIM-")
    assert simulador.firmas_validas == 1

    token_viejo.refresh_from_db()
    assert token_viejo.activo is False
    activo = TokenDGII.objects.get(empresa=empresa, ambiente="simulado", activo=True)
    assert descifrar(activo.token_cifrado) in simulador.tokens_validos


@pytest.mark.django_db
def test_simulador_valida_la_estructura_de_la_semilla_recibida(
    empresa, certificado_digital, simulador, ambiente_simulado
):
    # Firmar una semilla que no fue emitida por el simulador sigue siendo
    # criptográficamente válida; el simulador solo exige XMLDSig + XSD.
    from dgii.utils.dgii_client import DgiiClient

    with override_settings(DGII_AMBIENTE="simulado", DGII_SIMULADO_URL=simulador.url):
        firmada = DgiiClient(empresa)._firmar_semilla(
            b'<?xml version="1.0" encoding="utf-8"?>'
            b"<SemillaModel><valor>otra</valor>"
            b"<fecha>2019-03-13T14:33:32-04:00</fecha></SemillaModel>"
        )

    respuesta = requests.post(
        f"{simulador.url}/autenticacion/api/autenticacion/validarsemilla",
        files={"xml": ("semilla.xml", firmada, "text/xml")},
        headers={"Accept": "application/json"},
        timeout=5,
    )
    assert respuesta.status_code == 200
    assert etree.fromstring(firmada).tag == "SemillaModel"
