from django.core.exceptions import ValidationError
from django.db import IntegrityError, DatabaseError
from django.test import TestCase
from audit.models import AuditLog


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
