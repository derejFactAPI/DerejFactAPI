"""Tests en rojo para F4 Bloque 2 (sin dependencia de semilla-v1.0.xsd ni simulador)."""
import json
import logging
import threading
from datetime import datetime, timedelta, timezone as dt_timezone
from unittest.mock import MagicMock, patch

import pytest
from django.core.management import call_command
from django.db import IntegrityError, connection, connections, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import override_settings

from empresas.crypto import cifrar, descifrar
from empresas.models import Empresa, TokenDGII


def _resp(status_code=200, *, text="", json_data=None, content_type="application/json"):
    r = MagicMock()
    r.status_code = status_code
    r.headers = {"Content-Type": content_type}
    if json_data is not None:
        r.text = json.dumps(json_data)
        r.content = r.text.encode("utf-8")
        r.json.return_value = json_data
    else:
        r.text = text
        r.content = text.encode("utf-8")
        r.json.side_effect = ValueError("No JSON")
    return r


@pytest.mark.django_db
class TestTokenDGIIMigracionYHistorial:
    def test_permite_multiples_inactivos_e_impide_dos_activos_por_empresa_ambiente(self, empresa):
        now = datetime.now(dt_timezone.utc)
        for i in range(3):
            TokenDGII.objects.create(
                empresa=empresa,
                ambiente="testecf",
                token_cifrado=f"hist-{i}",
                expedido_at=now - timedelta(hours=i + 2),
                expira_at=now - timedelta(hours=i + 1),
                activo=False,
            )
        assert TokenDGII.objects.filter(empresa=empresa, ambiente="testecf", activo=False).count() == 3

        TokenDGII.objects.create(
            empresa=empresa,
            ambiente="testecf",
            token_cifrado="activo-1",
            expedido_at=now,
            expira_at=now + timedelta(hours=1),
            activo=True,
        )
        with pytest.raises(IntegrityError):
            with transaction.atomic():
                TokenDGII.objects.create(
                    empresa=empresa,
                    ambiente="testecf",
                    token_cifrado="activo-2",
                    expedido_at=now,
                    expira_at=now + timedelta(hours=1),
                    activo=True,
                )

    def test_token_acepta_ambiente_simulado(self, empresa):
        now = datetime.now(dt_timezone.utc)
        token = TokenDGII.objects.create(
            empresa=empresa,
            ambiente="simulado",
            token_cifrado=cifrar("tok-sim"),
            expedido_at=now,
            expira_at=now + timedelta(hours=1),
            activo=True,
        )
        token.full_clean()
        assert token.ambiente == "simulado"

    def test_cambiar_ambiente_instancia_conserva_historial_tokens_inactivos(self, empresa):
        from dgii.models import EstadoAmbienteDGII

        EstadoAmbienteDGII.objects.create(ambiente_actual="testecf")
        now = datetime.now(dt_timezone.utc)
        viejo = TokenDGII.objects.create(
            empresa=empresa,
            ambiente="testecf",
            token_cifrado="hist-1",
            expedido_at=now - timedelta(hours=3),
            expira_at=now - timedelta(hours=2),
            activo=False,
        )
        activo = TokenDGII.objects.create(
            empresa=empresa,
            ambiente="testecf",
            token_cifrado="act-1",
            expedido_at=now,
            expira_at=now + timedelta(hours=1),
            activo=True,
        )

        call_command(
            "cambiar_ambiente_dgii",
            "certecf",
            motivo="Conservar historial",
            confirmar=True,
        )

        # El token histórico antiguo NO se borra; el activo pasa a False
        assert TokenDGII.objects.filter(pk=viejo.pk).exists()
        activo.refresh_from_db()
        assert activo.activo is False
        assert TokenDGII.objects.filter(empresa=empresa, ambiente="testecf", activo=False).count() == 2


@pytest.mark.django_db(transaction=True)
class TestMigracion0005TokenDGII:
    def test_migracion_0005_unique_parcial_y_reversa_simetrica(self):
        empresa = Empresa.objects.create(
            rnc="131793930",
            razon_social="Empresa Migracion Token SRL",
            estado=Empresa.ESTADO_ACTIVA,
        )
        now = datetime.now(dt_timezone.utc)
        hist_a = TokenDGII.objects.create(
            empresa=empresa,
            ambiente="testecf",
            token_cifrado="hist-a",
            expedido_at=now - timedelta(hours=4),
            expira_at=now - timedelta(hours=3),
            activo=False,
        )
        hist_b = TokenDGII.objects.create(
            empresa=empresa,
            ambiente="testecf",
            token_cifrado="hist-b",
            expedido_at=now - timedelta(hours=2),
            expira_at=now - timedelta(hours=1),
            activo=False,
        )

        executor = MigrationExecutor(connection)
        # Reversa: consolida inactivos para poder restaurar el unique_together legado.
        executor.migrate([("empresas", "0004_fase1_onboarding_bloqueado")])
        assert not TokenDGII.objects.filter(pk=hist_a.pk).exists()
        assert TokenDGII.objects.filter(pk=hist_b.pk).exists()

        executor.loader.build_graph()
        executor.migrate([("empresas", "0005_tokendgii_unique_activo_y_simulado")])

        new_apps = executor.loader.project_state(
            [("empresas", "0005_tokendgii_unique_activo_y_simulado")]
        ).apps
        TokenNew = new_apps.get_model("empresas", "TokenDGII")
        t1 = TokenNew.objects.create(
            empresa_id=empresa.pk,
            ambiente="testecf",
            token_cifrado="h1",
            expedido_at=now - timedelta(hours=2),
            expira_at=now - timedelta(hours=1),
            activo=False,
        )
        t2 = TokenNew.objects.create(
            empresa_id=empresa.pk,
            ambiente="testecf",
            token_cifrado="h2",
            expedido_at=now - timedelta(hours=1),
            expira_at=now,
            activo=False,
        )
        assert TokenNew.objects.filter(pk__in=[t1.pk, t2.pk]).count() == 2


@pytest.mark.django_db
class TestHelperCertificados:
    def test_helper_certificados_compartido_y_reexportado_en_services(self, empresa, certificado_digital):
        from dgii import services
        from dgii.utils.certificados import (
            cargar_p12_bytes,
            get_cert_pin,
            get_certificado_activo,
        )

        cert = get_certificado_activo(empresa)
        assert cert.pk == certificado_digital.pk
        assert len(cargar_p12_bytes(cert)) > 0
        assert get_cert_pin(empresa, cert=cert) == "test1234"
        assert services._get_certificado_activo(empresa).pk == certificado_digital.pk
        assert services._get_cert_pin(empresa, cert=cert) == "test1234"


@pytest.mark.django_db
class TestAutenticacionRefreshYLogs:
    def test_autenticacion_multipart_guarda_token_cifrado_y_reutiliza_vigente(self, empresa):
        from dgii.utils.dgii_client import DgiiClient

        semilla_xml = "<SemillaModel><valor>abc</valor><fecha>2026-12-10T00:00:00</fecha></SemillaModel>"
        expira_utc = (datetime.now(dt_timezone.utc) + timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
        expedido_utc = datetime.now(dt_timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

        resp_semilla = _resp(200, text=semilla_xml, content_type="application/xml")
        resp_validar = _resp(
            200,
            json_data={"token": "jwt-super-secreto", "expedido": expedido_utc, "expira": expira_utc},
        )
        resp_envio = _resp(200, text="<Respuesta><TrackId>TRK-OK</TrackId></Respuesta>", content_type="application/xml")

        with override_settings(DGII_AMBIENTE="testecf"):
            with patch.object(DgiiClient, "_firmar_semilla", return_value=b"<SemillaFirmada/>"), patch(
                "dgii.utils.dgii_client.requests.request",
                side_effect=[resp_semilla, resp_validar, resp_envio, resp_envio],
            ) as mock_req:
                client = DgiiClient(empresa)
                r1 = client.enviar_ecf(b"<ECF/>")
                r2 = client.enviar_ecf(b"<ECF/>")

        assert r1["track_id"] == "TRK-OK"
        assert r2["track_id"] == "TRK-OK"
        # Semilla + ValidarSemilla + 2 envíos = 4 requests (no re-autenticó en el segundo envío)
        assert mock_req.call_count == 4

        validar_call = mock_req.call_args_list[1]
        assert validar_call.args[0] == "POST"
        assert "validarsemilla" in validar_call.args[1]
        assert "xml" in validar_call.kwargs["files"]
        assert validar_call.kwargs["files"]["xml"][2] == "text/xml"

        token_bd = TokenDGII.objects.get(empresa=empresa, ambiente="testecf", activo=True)
        assert token_bd.token_cifrado != "jwt-super-secreto"
        assert descifrar(token_bd.token_cifrado) == "jwt-super-secreto"

    def test_expira_sin_tz_se_interpreta_utc_y_renueva_dentro_del_margen(self, empresa):
        from dgii.utils.dgii_client import DgiiClient

        semilla_xml = "<SemillaModel><valor>v1</valor><fecha>2026-12-10T00:00:00</fecha></SemillaModel>"
        # Sin sufijo Z ni offset -> debe interpretarse como UTC
        ahora_utc = datetime.now(dt_timezone.utc)
        expira_cerca = (ahora_utc + timedelta(seconds=30)).strftime("%Y-%m-%dT%H:%M:%S")
        expedido_naive = ahora_utc.strftime("%Y-%m-%dT%H:%M:%S")
        expira_lejos = (ahora_utc + timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:%SZ")

        with override_settings(DGII_AMBIENTE="testecf", DGII_TOKEN_MARGEN_SEGUNDOS=60):
            with patch.object(DgiiClient, "_firmar_semilla", return_value=b"<SemillaFirmada/>"), patch(
                "dgii.utils.dgii_client.requests.request",
                side_effect=[
                    _resp(200, text=semilla_xml, content_type="application/xml"),
                    _resp(200, json_data={"token": "tok-corto", "expedido": expedido_naive, "expira": expira_cerca}),
                    _resp(200, text="<Respuesta><TrackId>T1</TrackId></Respuesta>", content_type="application/xml"),
                    # Segunda llamada: token está dentro del margen (< 60s), debe renovar
                    _resp(200, text=semilla_xml, content_type="application/xml"),
                    _resp(200, json_data={"token": "tok-nuevo", "expedido": expedido_naive, "expira": expira_lejos}),
                    _resp(200, text="<Respuesta><TrackId>T2</TrackId></Respuesta>", content_type="application/xml"),
                ],
            ):
                client = DgiiClient(empresa)
                client.enviar_ecf(b"<ECF/>")
                tok_1 = TokenDGII.objects.get(empresa=empresa, ambiente="testecf", activo=True)
                assert tok_1.expira_at.tzinfo is not None

                client.enviar_ecf(b"<ECF/>")

        activos = TokenDGII.objects.filter(empresa=empresa, ambiente="testecf", activo=True)
        assert activos.count() == 1
        assert descifrar(activos.get().token_cifrado) == "tok-nuevo"
        assert TokenDGII.objects.filter(empresa=empresa, ambiente="testecf", activo=False).count() == 1

    def test_401_refresca_una_sola_vez_y_falla_si_persiste(self, empresa):
        from dgii.utils.dgii_client import DgiiClient, DgiiClientError

        now = datetime.now(dt_timezone.utc)
        tok_viejo = TokenDGII.objects.create(
            empresa=empresa,
            ambiente="testecf",
            token_cifrado=cifrar("tok-expirado-remoto"),
            expedido_at=now - timedelta(minutes=10),
            expira_at=now + timedelta(minutes=50),
            activo=True,
        )
        semilla_xml = "<SemillaModel><valor>s</valor><fecha>2026-12-10T00:00:00</fecha></SemillaModel>"
        expira_utc = (now + timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:%SZ")

        # Caso 1: 401 -> refresh -> 200
        with override_settings(DGII_AMBIENTE="testecf"):
            with patch.object(DgiiClient, "_firmar_semilla", return_value=b"<SemillaFirmada/>"), patch(
                "dgii.utils.dgii_client.requests.request",
                side_effect=[
                    _resp(401, text="Unauthorized"),
                    _resp(200, text=semilla_xml, content_type="application/xml"),
                    _resp(200, json_data={"token": "tok-fresco", "expedido": now.isoformat(), "expira": expira_utc}),
                    _resp(200, text="<Respuesta><TrackId>TRK-RETRY</TrackId></Respuesta>", content_type="application/xml"),
                ],
            ) as mock_req:
                res = DgiiClient(empresa).enviar_ecf(b"<ECF/>")

        assert res["track_id"] == "TRK-RETRY"
        assert mock_req.call_count == 4
        tok_viejo.refresh_from_db()
        assert tok_viejo.activo is False

        # Caso 2: 401 -> refresh -> 401 -> falla sin bucle (solo 1 reintento)
        with override_settings(DGII_AMBIENTE="testecf"):
            with patch.object(DgiiClient, "_firmar_semilla", return_value=b"<SemillaFirmada/>"), patch(
                "dgii.utils.dgii_client.requests.request",
                side_effect=[
                    _resp(401, text="Unauthorized"),
                    _resp(200, text=semilla_xml, content_type="application/xml"),
                    _resp(200, json_data={"token": "tok-fresco-2", "expedido": now.isoformat(), "expira": expira_utc}),
                    _resp(401, text="Still unauthorized"),
                ],
            ) as mock_req:
                with pytest.raises(DgiiClientError, match="401"):
                    DgiiClient(empresa).enviar_ecf(b"<ECF/>")
                assert mock_req.call_count == 4

    def test_401_con_token_ya_reemplazado_no_desactiva_token_nuevo(self, empresa):
        from dgii.utils.dgii_client import DgiiClient

        now = datetime.now(dt_timezone.utc)
        tok_viejo = TokenDGII.objects.create(
            empresa=empresa,
            ambiente="testecf",
            token_cifrado=cifrar("tok-viejo"),
            expedido_at=now - timedelta(minutes=10),
            expira_at=now + timedelta(minutes=50),
            activo=True,
        )

        llamadas = {"n": 0}

        def fake_request(method, url, **kwargs):
            llamadas["n"] += 1
            if llamadas["n"] == 1:
                # Simular que otro worker ya rotó el token mientras la petición 1 iba en vuelo
                tok_viejo.activo = False
                tok_viejo.save(update_fields=["activo"])
                TokenDGII.objects.create(
                    empresa=empresa,
                    ambiente="testecf",
                    token_cifrado=cifrar("tok-nuevo-otro-worker"),
                    expedido_at=now,
                    expira_at=now + timedelta(minutes=55),
                    activo=True,
                )
                return _resp(401, text="Unauthorized")
            assert kwargs["headers"]["Authorization"] == "Bearer tok-nuevo-otro-worker"
            return _resp(200, text="<Respuesta><TrackId>TRK-NEW</TrackId></Respuesta>", content_type="application/xml")

        with override_settings(DGII_AMBIENTE="testecf"):
            with patch("dgii.utils.dgii_client.requests.request", side_effect=fake_request):
                res = DgiiClient(empresa).enviar_ecf(b"<ECF/>")

        assert res["track_id"] == "TRK-NEW"
        assert llamadas["n"] == 2
        activo = TokenDGII.objects.get(empresa=empresa, ambiente="testecf", activo=True)
        assert descifrar(activo.token_cifrado) == "tok-nuevo-otro-worker"

    def test_dgiilog_redacta_token_y_corrige_obtener_semilla(self, empresa, caplog):
        from dgii.models import DGIILog
        from dgii.utils.dgii_client import DgiiClient

        now = datetime.now(dt_timezone.utc)
        semilla_xml = "<SemillaModel><valor>sem-secreta</valor><fecha>2026-12-10T00:00:00</fecha></SemillaModel>"
        expira_utc = (now + timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
        secreto = "eyJhbGciOiJIUzI1NiJ9.SECRETO_SUPER_PRIVADO"

        with override_settings(DGII_AMBIENTE="testecf"):
            with caplog.at_level(logging.DEBUG), patch.object(
                DgiiClient, "_firmar_semilla", return_value=b"<SemillaFirmada/>"
            ), patch(
                "dgii.utils.dgii_client.requests.request",
                side_effect=[
                    _resp(200, text=semilla_xml, content_type="application/xml"),
                    _resp(200, json_data={"token": secreto, "expedido": now.isoformat(), "expira": expira_utc}),
                    _resp(200, text="<Respuesta><TrackId>T-LOG</TrackId></Respuesta>", content_type="application/xml"),
                ],
            ):
                DgiiClient(empresa).enviar_ecf(b"<ECF/>")

        log_semilla = DGIILog.objects.get(empresa=empresa, tipo_operacion=DGIILog.TIPO_SEMILLA)
        assert log_semilla.request_xml_cifrado == ""
        assert descifrar(log_semilla.response_xml_cifrado) == semilla_xml

        log_auth = DGIILog.objects.get(empresa=empresa, tipo_operacion=DGIILog.TIPO_AUTENTICACION)
        assert secreto not in log_auth.mensaje
        assert secreto not in log_auth.codigo_error
        assert secreto not in json.dumps(log_auth.respuesta_raw or {})
        assert log_auth.respuesta_raw.get("token") == "[REDACTED]"
        if log_auth.response_xml_cifrado:
            assert secreto not in descifrar(log_auth.response_xml_cifrado)
        assert secreto not in caplog.text


@pytest.mark.django_db(transaction=True)
class TestConcurrenciaAdvisoryLock:
    def test_dos_hilos_concurrentes_autentican_una_vez_sin_bloquear_empresa(self, empresa):
        from dgii.models import EstadoAmbienteDGII
        from dgii.utils.dgii_client import DgiiClient

        EstadoAmbienteDGII.objects.create(ambiente_actual="testecf")
        now = datetime.now(dt_timezone.utc)
        expira_utc = (now + timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
        semilla_xml = "<SemillaModel><valor>s1</valor><fecha>2026-12-10T00:00:00</fecha></SemillaModel>"

        barrera = threading.Barrier(2)
        auth_in_flight = threading.Event()
        empresa_bloqueada = {"bloqueada": False}
        auth_calls = {"semilla": 0, "validar": 0}
        auth_lock = threading.Lock()
        resultados = []
        errores = []

        def fake_request(method, url, **kwargs):
            if "validarsemilla" in url:
                with auth_lock:
                    auth_calls["validar"] += 1
                auth_in_flight.set()

                # Comprobar desde una sesión/hilo independiente que la fila de Empresa NO está bloqueada
                def _probe_empresa_sin_lock():
                    try:
                        with transaction.atomic():
                            with connection.cursor() as cur:
                                cur.execute(
                                    "SELECT id FROM empresas WHERE id = %s FOR UPDATE NOWAIT",
                                    [str(empresa.pk)],
                                )
                                cur.fetchone()
                    except Exception:
                        empresa_bloqueada["bloqueada"] = True
                    finally:
                        connections.close_all()

                probe = threading.Thread(target=_probe_empresa_sin_lock)
                probe.start()
                probe.join(timeout=5)
                return _resp(
                    200,
                    json_data={"token": "tok-concurrente", "expedido": now.isoformat(), "expira": expira_utc},
                )
            if "semilla" in url:
                with auth_lock:
                    auth_calls["semilla"] += 1
                return _resp(200, text=semilla_xml, content_type="application/xml")
            raise AssertionError(f"URL inesperada: {url}")

        def worker():
            try:
                barrera.wait(timeout=5)
                with override_settings(DGII_AMBIENTE="testecf"):
                    token = DgiiClient(empresa)._get_token()
                resultados.append(token)
            except Exception as exc:
                errores.append(exc)
            finally:
                connections.close_all()

        with override_settings(DGII_AMBIENTE="testecf"):
            with patch.object(DgiiClient, "_firmar_semilla", return_value=b"<SemillaFirmada/>"), patch(
                "dgii.utils.dgii_client.requests.request", side_effect=fake_request
            ):
                t1 = threading.Thread(target=worker)
                t2 = threading.Thread(target=worker)
                t1.start()
                t2.start()
                t1.join(timeout=15)
                t2.join(timeout=15)

        assert not errores, errores
        assert resultados == ["tok-concurrente", "tok-concurrente"]
        assert auth_calls == {"semilla": 1, "validar": 1}
        assert empresa_bloqueada["bloqueada"] is False
        assert TokenDGII.objects.filter(empresa=empresa, ambiente="testecf", activo=True).count() == 1
