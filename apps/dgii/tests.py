"""Inmutabilidad de DGIILog: crear sí, modificar/borrar no.

`DGIILog.id` es un UUID con `default=uuid.uuid4`. El guard original usaba
`if self.pk`, que es verdadero aun antes de insertar, y por eso **toda creación**
fallaba. El guard correcto es `if not self._state.adding`.
"""
from django.core.exceptions import ValidationError
from django.db import DatabaseError, transaction
from django.test import TestCase

from empresas.models import Empresa

from .models import DGIILog


class TestDGIILogAppendOnly(TestCase):
    def setUp(self):
        self.empresa = Empresa.objects.create(
            rnc="131793916",
            razon_social="Empresa DGIILog SRL",
            ambiente="testecf",
            correo="dgii-log@test.com",
        )

    def _crear(self):
        return DGIILog.objects.create(
            empresa=self.empresa,
            ambiente="testecf",
            tipo_operacion=DGIILog.TIPO_ENVIO,
            estado_respuesta="ACEPTADO",
        )

    def test_crear_funciona(self):
        log = self._crear()

        self.assertIsNotNone(log.pk)
        self.assertEqual(DGIILog.objects.count(), 1)

    def test_modificar_falla(self):
        log = self._crear()
        log.mensaje = "intento de cambio"

        with self.assertRaises(ValidationError):
            log.save()

    def test_borrar_falla(self):
        log = self._crear()

        with self.assertRaises(ValidationError):
            log.delete()

    def test_update_que_bypasea_save_falla_en_la_base(self):
        log = self._crear()

        with self.assertRaises(DatabaseError):
            with transaction.atomic():
                DGIILog.objects.filter(pk=log.pk).update(mensaje="cambio directo")

    def test_queryset_delete_falla_en_la_base(self):
        log = self._crear()

        with self.assertRaises(DatabaseError):
            with transaction.atomic():
                DGIILog.objects.filter(pk=log.pk).delete()

        self.assertEqual(DGIILog.objects.count(), 1)
