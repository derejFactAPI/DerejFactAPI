from django.core.exceptions import ValidationError
from django.db import IntegrityError, DatabaseError
from django.test import TestCase
from rest_framework import status
from rest_framework.test import APITestCase

from api_keys.models import ApiKey
from audit.models import AuditLog
from empresas.models import Empresa
from users.models import Usuario


class AuditLogTests(TestCase):
    def test_audit_log_creation_and_integrity_verification(self):
        log = AuditLog(
            accion=AuditLog.ACCION_CREAR,
            recurso="Comprobante",
            recurso_id="12345",
            endpoint="/api/v1/comprobantes/",
            metodo_http="POST",
            ip="127.0.0.1",
        )
        log.save()
        self.assertIsNotNone(log.signature)
        self.assertTrue(log.verificar_integridad())

    def test_audit_log_save_modification_raises_validation_error(self):
        log = AuditLog.objects.create(
            accion=AuditLog.ACCION_LOGIN,
            endpoint="/api/v1/auth/login/",
            metodo_http="POST",
            ip="127.0.0.1",
        )
        log.accion = AuditLog.ACCION_LOGOUT
        with self.assertRaises(ValidationError):
            log.save()

    def test_audit_log_delete_raises_validation_error(self):
        log = AuditLog.objects.create(
            accion=AuditLog.ACCION_LOGIN,
            endpoint="/api/v1/auth/login/",
            metodo_http="POST",
            ip="127.0.0.1",
        )
        with self.assertRaises(ValidationError):
            log.delete()


class AuditMiddlewareTests(APITestCase):
    """La auditoría debe insertarse de verdad, no solo compilar el modelo."""

    def setUp(self):
        self.empresa = Empresa.objects.create(
            rnc="131793916",
            razon_social="Empresa Auditoría SRL",
            ambiente=Empresa.AMBIENTE_TEST,
            estado=Empresa.ESTADO_ACTIVA,
        )
        self.usuario = Usuario.objects.create_user(
            email="auditoria@ejemplo.com",
            password="ClaveSegura-2026",
            nombre="Auditor",
            apellido="Prueba",
            empresa=self.empresa,
        )
        _, self.token = ApiKey.crear(
            empresa=self.empresa,
            nombre="POS Auditoría",
            creado_por=self.usuario,
            scopes=["comprobantes:consultar"],
        )

    def test_api_key_request_se_audita_con_empresa_y_prefijo(self):
        self.client.credentials(HTTP_AUTHORIZATION=f"Api-Key {self.token}")
        resp = self.client.get("/api/v1/comprobantes/")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)

        log = AuditLog.objects.get(endpoint="/api/v1/comprobantes/")
        self.assertEqual(log.empresa_id, self.empresa.id)
        self.assertIsNone(log.usuario_id)
        self.assertEqual(log.api_key_prefix, self.empresa.rnc)
        self.assertTrue(log.verificar_integridad())

    def test_usuario_autenticado_se_audita_con_empresa(self):
        self.client.force_authenticate(user=self.usuario)
        resp = self.client.get("/api/v1/comprobantes/")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)

        log = AuditLog.objects.get(endpoint="/api/v1/comprobantes/")
        self.assertEqual(log.usuario_id, self.usuario.id)
        self.assertEqual(log.empresa_id, self.empresa.id)
        self.assertTrue(log.verificar_integridad())
