from datetime import datetime, timedelta
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth.tokens import default_token_generator
from django.core import mail
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode
from rest_framework import status
from rest_framework.test import APITestCase
from users.models import Usuario
from empresas.models import Empresa
from api_keys.models import ApiKey


class UsersAdminApiKeyAuthTests(APITestCase):
    def setUp(self):
        self.superadmin = Usuario.objects.create_superuser(
            email="admin@example.com",
            password="Admin123456",
            nombre="Super",
            apellido="Admin",
        )
        self.empresa = Empresa.objects.create(
            rnc="131793916",
            razon_social="Empresa de Prueba SRL",
            nombre_comercial="amigostodos",
        )
        key, self.api_token = ApiKey.crear(
            empresa=self.empresa,
            nombre="POS Test",
            creado_por=self.superadmin,
            scopes=["comprobantes:crear"],
            allowed_ips=[],
            rate_limit_cantidad=100,
            rate_limit_ventana=ApiKey.VENTANA_HORA,
        )
        self.base_url = "/api/v1/usuarios/"

    def test_api_key_gets_403_on_usuarios_list(self):
        resp = self.client.get(
            self.base_url,
            HTTP_AUTHORIZATION=f"Api-Key {self.api_token}",
        )
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)

    def test_api_key_gets_403_on_usuarios_create(self):
        resp = self.client.post(
            self.base_url,
            {"email": "test@test.com", "password": "Test123456"},
            format="json",
            HTTP_AUTHORIZATION=f"Api-Key {self.api_token}",
        )
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)

    def test_api_key_gets_403_on_usuarios_me(self):
        resp = self.client.get(
            f"{self.base_url}me/",
            HTTP_AUTHORIZATION=f"Api-Key {self.api_token}",
        )
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)


class RecoverPasswordTests(APITestCase):
    def setUp(self):
        self.password_original = "MiPasswordSecreto123"
        self.user = Usuario.objects.create_user(
            email="usuario_existente@ejemplo.com",
            password=self.password_original,
            nombre="Juan",
            apellido="Perez",
        )
        self.url = "/api/v1/auth/recover-password/"

    def test_recover_password_returns_uniform_response_and_does_not_change_password(self):
        # 1. Probar con usuario existente
        resp_existente = self.client.post(self.url, {"email": self.user.email}, format="json")
        self.assertEqual(resp_existente.status_code, status.HTTP_200_OK)

        # 2. Probar con usuario inexistente
        resp_inexistente = self.client.post(self.url, {"email": "no_existe@ejemplo.com"}, format="json")
        self.assertEqual(resp_inexistente.status_code, status.HTTP_200_OK)

        # 3. La respuesta debe ser idéntica (para evitar enumeración de emails)
        self.assertEqual(resp_existente.data, resp_inexistente.data)
        self.assertIn("mensaje", resp_existente.data)

        # 4. Verificar que la contraseña del usuario NO haya cambiado
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(self.password_original))

    def test_recover_password_envia_correo_solo_si_el_usuario_existe(self):
        self.client.post(self.url, {"email": self.user.email}, format="json")
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn(self.user.email, mail.outbox[0].to)
        self.assertIn("reset-password", mail.outbox[0].body)

        mail.outbox.clear()
        self.client.post(self.url, {"email": "no_existe@ejemplo.com"}, format="json")
        self.assertEqual(len(mail.outbox), 0)

    def test_recover_password_missing_email_returns_400(self):
        resp = self.client.post(self.url, {}, format="json")
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)


class ResetPasswordTests(APITestCase):
    def setUp(self):
        self.password_original = "MiPasswordSecreto123"
        self.password_nueva = "NuevaClaveSegura-2026"
        self.user = Usuario.objects.create_user(
            email="reset@ejemplo.com",
            password=self.password_original,
            nombre="Ana",
            apellido="Diaz",
        )
        self.url = "/api/v1/auth/reset-password/"
        self.uid = urlsafe_base64_encode(force_bytes(self.user.pk))
        self.token = default_token_generator.make_token(self.user)

    def _payload(self, **overrides):
        data = {
            "uid": self.uid,
            "token": self.token,
            "new_password": self.password_nueva,
        }
        data.update(overrides)
        return data

    def test_reset_con_token_valido_cambia_password(self):
        resp = self.client.post(self.url, self._payload(), format="json")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)

        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(self.password_nueva))
        self.assertFalse(self.user.check_password(self.password_original))

    def test_token_no_es_reutilizable(self):
        primero = self.client.post(self.url, self._payload(), format="json")
        self.assertEqual(primero.status_code, status.HTTP_200_OK)

        segundo = self.client.post(
            self.url,
            self._payload(new_password="OtraClaveDistinta-2026"),
            format="json",
        )
        self.assertEqual(segundo.status_code, status.HTTP_400_BAD_REQUEST)

        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(self.password_nueva))

    def test_token_invalido_returns_400(self):
        resp = self.client.post(
            self.url, self._payload(token="token-invalido"), format="json"
        )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(self.password_original))

    def test_uid_invalido_returns_400(self):
        resp = self.client.post(
            self.url, self._payload(uid="no-es-base64-valido!!"), format="json"
        )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

    def test_password_debil_returns_400(self):
        resp = self.client.post(
            self.url, self._payload(new_password="12345678"), format="json"
        )
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(self.password_original))

    def test_payload_incompleto_returns_400(self):
        resp = self.client.post(self.url, {"uid": self.uid}, format="json")
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

    def test_token_expira_pasada_la_hora_prometida(self):
        # El correo promete 1 hora: el setting debe respaldarlo.
        self.assertEqual(settings.PASSWORD_RESET_TIMEOUT, 3600)

        with patch.object(
            default_token_generator,
            "_now",
            return_value=datetime.now() + timedelta(seconds=3601),
        ):
            resp = self.client.post(self.url, self._payload(), format="json")

        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(self.password_original))
