"""F1 — Builder de e-CF alineado al XSD oficial. Commit E31 (y compartido)."""
from datetime import datetime, timedelta, timezone as dt_timezone
from decimal import Decimal
from unittest.mock import patch

import pytest
from lxml import etree

from comprobantes.models import Comprobante
from dgii import services
from dgii.services import EnvioE32NoPermitidoError
from dgii.utils.xml_builder import EcfBuilderError, build_ecf_xml
from dgii.utils.xsd_validator import XsdValidationError, validar_ecf_estructura
from sequences.models import Secuencial

FECHA_EMISION = datetime(2026, 12, 8, 14, 35, tzinfo=dt_timezone.utc)


def _xml(comprobante) -> bytes:
    return build_ecf_xml(comprobante, comprobante.detalles.all())


def _raiz(xml: bytes):
    return etree.fromstring(xml)


def _texto(xml: bytes, ruta: str) -> str:
    return _raiz(xml).findtext(ruta)


@pytest.mark.django_db
class TestBuilderE31:
    def test_valida_estructura_contra_el_xsd(self, comprobante_e31):
        validar_ecf_estructura(_xml(comprobante_e31), 31)

    def test_root_sin_namespace_ni_atributos(self, comprobante_e31):
        raiz = _raiz(_xml(comprobante_e31))

        assert raiz.tag == "ECF"
        assert raiz.attrib == {}

    def test_orden_de_hijos_del_root_y_encabezado(self, comprobante_e31):
        raiz = _raiz(_xml(comprobante_e31))
        encabezado = raiz[0]

        assert [h.tag for h in raiz] == ["Encabezado", "DetallesItems"]
        assert [h.tag for h in encabezado] == [
            "Version",
            "IdDoc",
            "Emisor",
            "Comprador",
            "Totales",
        ]

    def test_fecha_emision_en_formato_dgii(self, comprobante_e31):
        assert _texto(_xml(comprobante_e31), "Encabezado/Emisor/FechaEmision") == "08-12-2026"

    def test_fecha_vencimiento_secuencia(self, comprobante_e31):
        assert (
            _texto(_xml(comprobante_e31), "Encabezado/IdDoc/FechaVencimientoSecuencia")
            == "31-12-2027"
        )

    def test_tipo_pago_contado(self, comprobante_e31):
        assert _texto(_xml(comprobante_e31), "Encabezado/IdDoc/TipoPago") == "1"

    def test_tipo_pago_credito(self, comprobante_e31):
        comprobante_e31.condicion_pago = Comprobante.CONDICION_CREDITO
        comprobante_e31.save(update_fields=["condicion_pago"])

        assert _texto(_xml(comprobante_e31), "Encabezado/IdDoc/TipoPago") == "2"

    def test_totales_y_desglose_por_tasa(self, comprobante_e31):
        xml = _xml(comprobante_e31)

        assert _texto(xml, "Encabezado/Totales/MontoGravadoTotal") == "1000.00"
        assert _texto(xml, "Encabezado/Totales/MontoGravadoI1") == "1000.00"
        assert _texto(xml, "Encabezado/Totales/MontoExento") == "0.00"
        assert _texto(xml, "Encabezado/Totales/ITBIS1") == "18"
        assert _texto(xml, "Encabezado/Totales/TotalITBIS") == "180.00"
        assert _texto(xml, "Encabezado/Totales/TotalITBIS1") == "180.00"
        assert _texto(xml, "Encabezado/Totales/MontoTotal") == "1180.00"

    def test_detalle_mapea_campos_del_modelo(self, comprobante_e31):
        item = _raiz(_xml(comprobante_e31)).find("DetallesItems/Item")

        assert item.findtext("NumeroLinea") == "1"
        assert item.findtext("IndicadorFacturacion") == "1"
        assert item.findtext("NombreItem") == "PRODUCTO DEMO"
        assert item.findtext("IndicadorBienoServicio") == "1"
        assert item.findtext("CantidadItem") == "1.00"
        assert item.findtext("UnidadMedida") == "1"
        assert item.findtext("PrecioUnitarioItem") == "1000.00"
        assert item.findtext("MontoItem") == "1000.00"

    def test_indicador_bien_servicio_servicio(self, comprobante_e31):
        detalle = comprobante_e31.detalles.first()
        detalle.indicador_bien_servicio = 2
        detalle.save(update_fields=["indicador_bien_servicio"])

        assert (
            _texto(_xml(comprobante_e31), "DetallesItems/Item/IndicadorBienoServicio") == "2"
        )

    def test_no_emite_fecha_hora_firma_ni_signature(self, comprobante_e31):
        raiz = _raiz(_xml(comprobante_e31))
        nombres = [h.tag for h in raiz]

        assert "FechaHoraFirma" not in nombres
        assert "Signature" not in nombres

    def test_falla_sin_comprador(self, comprobante_e31):
        comprobante_e31.rnc_comprador = ""
        comprobante_e31.save(update_fields=["rnc_comprador"])

        with pytest.raises(EcfBuilderError, match="Comprador"):
            _xml(comprobante_e31)

    def test_falla_sin_direccion_del_emisor(self, empresa, comprobante_e31):
        empresa.direccion = ""
        empresa.save(update_fields=["direccion"])

        with pytest.raises(EcfBuilderError, match="DireccionEmisor"):
            _xml(comprobante_e31)

    def test_falla_sin_fecha_vencimiento_de_secuencia(self, comprobante_e31):
        Secuencial.objects.filter(empresa=comprobante_e31.empresa, tipo_ecf=31).update(
            fecha_vencimiento_secuencia=None
        )

        with pytest.raises(EcfBuilderError, match="fecha_vencimiento_secuencia"):
            _xml(comprobante_e31)

    def test_falla_con_cantidad_de_mas_de_dos_decimales(self, comprobante_e31):
        detalle = comprobante_e31.detalles.first()
        detalle.cantidad = Decimal("1.2345")
        detalle.save(update_fields=["cantidad"])

        with pytest.raises(EcfBuilderError, match="CantidadItem"):
            _xml(comprobante_e31)

    def test_falla_sin_detalles(self, comprobante_e31):
        # Se pasa una lista vacía en vez de borrar filas: el trigger
        # trg_detalle_immutable (0002) cancela silenciosamente los DELETE.
        with pytest.raises(EcfBuilderError, match="[Dd]etalle"):
            build_ecf_xml(comprobante_e31, [])

    def test_tipo_no_soportado(self, empresa):
        comprobante = Comprobante.objects.create(
            empresa=empresa,
            tipo_ecf=33,
            encf="E330000000001",
            fecha_emision=FECHA_EMISION,
            monto_total=Decimal("100.00"),
        )

        with pytest.raises(EcfBuilderError, match="33"):
            _xml(comprobante)


@pytest.mark.django_db
class TestBuilderE32:
    def test_valida_estructura_contra_el_xsd(self, comprobante_e32):
        validar_ecf_estructura(_xml(comprobante_e32), 32)

    def test_no_emite_fecha_vencimiento_secuencia(self, comprobante_e32):
        xml = _xml(comprobante_e32)

        assert b"FechaVencimientoSecuencia" not in xml
        assert _raiz(xml).find("Encabezado/IdDoc/FechaVencimientoSecuencia") is None

    def test_comprador_vacio_valida(self, comprobante_e32):
        comprobante_e32.rnc_comprador = ""
        comprobante_e32.cedula_comprador = ""
        comprobante_e32.razon_social_comprador = ""
        comprobante_e32.save(
            update_fields=[
                "rnc_comprador",
                "cedula_comprador",
                "razon_social_comprador",
            ]
        )

        xml = _xml(comprobante_e32)
        comprador = _raiz(xml).find("Encabezado/Comprador")

        assert comprador is not None
        assert len(comprador) == 0, "Comprador vacío debe emitirse como <Comprador/>"
        validar_ecf_estructura(xml, 32)

    def test_comprador_con_datos(self, comprobante_e32):
        xml = _xml(comprobante_e32)

        assert _texto(xml, "Encabezado/Comprador/RNCComprador") == "101000002"
        assert (
            _texto(xml, "Encabezado/Comprador/RazonSocialComprador")
            == "CLIENTE DEMO SRL"
        )

    def test_totales_con_items_gravados(self, comprobante_e32):
        xml = _xml(comprobante_e32)

        assert _texto(xml, "Encabezado/Totales/MontoGravadoTotal") == "1000.00"
        assert _texto(xml, "Encabezado/Totales/MontoGravadoI1") == "1000.00"
        assert _texto(xml, "Encabezado/Totales/ITBIS1") == "18"
        assert _texto(xml, "Encabezado/Totales/TotalITBIS") == "180.00"
        assert _texto(xml, "Encabezado/Totales/MontoExento") == "0.00"
        assert _texto(xml, "Encabezado/Totales/MontoTotal") == "1180.00"

    def test_totales_con_items_exentos(self, comprobante_e32):
        detalle = comprobante_e32.detalles.first()
        detalle.indicador_facturacion = 4
        detalle.save(update_fields=["indicador_facturacion"])

        xml = _xml(comprobante_e32)

        assert _texto(xml, "Encabezado/Totales/MontoGravadoTotal") == "0.00"
        assert _texto(xml, "Encabezado/Totales/MontoExento") == "1000.00"
        assert _texto(xml, "Encabezado/Totales/TotalITBIS") == "0.00"
        assert _texto(xml, "Encabezado/Totales/MontoTotal") == "1000.00"
        assert _raiz(xml).find("Encabezado/Totales/ITBIS1") is None
        validar_ecf_estructura(xml, 32)


@pytest.mark.django_db
class TestBloqueoE32MenorUmbral:
    def test_ejecutar_envio_bloquea_sin_firmar_ni_llamar_dgii(self, comprobante_e32):
        with patch("dgii.services.sign_xml") as firmar, patch(
            "dgii.services.DgiiClient"
        ) as cliente:
            with pytest.raises(EnvioE32NoPermitidoError, match="250,000"):
                services._ejecutar_envio(comprobante_e32)

        firmar.assert_not_called()
        cliente.assert_not_called()

    def test_emitir_ecf_no_toca_estado_ni_llama_dgii(self, comprobante_e32):
        with patch("dgii.services.DgiiClient") as cliente:
            with pytest.raises(EnvioE32NoPermitidoError):
                services.emitir_ecf(str(comprobante_e32.id))

        cliente.assert_not_called()
        comprobante_e32.refresh_from_db()
        assert comprobante_e32.estado == Comprobante.ESTADO_BORRADOR
        assert comprobante_e32.estado_dgii == Comprobante.ESTADO_DGII_SIN_ENVIAR


@pytest.mark.django_db
class TestBuilderE34:
    def _nota(self, referencia, *, dias=10, codigo_modificacion=3):
        from comprobantes.models import ComprobanteDetalle

        nota = Comprobante.objects.create(
            empresa=referencia.empresa,
            tipo_ecf=34,
            encf="E340000000001",
            comprobante_referencia=referencia,
            codigo_modificacion=codigo_modificacion,
            razon_modificacion="CORRIGE MONTOS",
            fecha_emision=referencia.fecha_emision + timedelta(days=dias),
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

    def test_valida_estructura_contra_el_xsd(self, comprobante_e31):
        validar_ecf_estructura(_xml(self._nota(comprobante_e31)), 34)

    def test_orden_de_hijos_del_root(self, comprobante_e31):
        raiz = _raiz(_xml(self._nota(comprobante_e31)))

        assert [h.tag for h in raiz] == [
            "Encabezado",
            "DetallesItems",
            "InformacionReferencia",
        ]

    def test_falta_referencia(self, empresa, comprobante_e31):
        nota = self._nota(comprobante_e31)
        nota.comprobante_referencia = None
        nota.save(update_fields=["comprobante_referencia"])

        with pytest.raises(EcfBuilderError, match="comprobante_referencia"):
            _xml(nota)

    def test_falta_codigo_modificacion(self, comprobante_e31):
        nota = self._nota(comprobante_e31)
        nota.codigo_modificacion = None
        nota.save(update_fields=["codigo_modificacion"])

        with pytest.raises(EcfBuilderError, match="[Cc]odigoModificacion|codigo_modificacion"):
            _xml(nota)

    def test_referencia_reciente_30_dias_indicador_cero(self, comprobante_e31):
        xml = _xml(self._nota(comprobante_e31, dias=30))

        assert _texto(xml, "Encabezado/IdDoc/IndicadorNotaCredito") == "0"

    def test_referencia_vieja_31_dias_indicador_uno(self, comprobante_e31):
        xml = _xml(self._nota(comprobante_e31, dias=31))

        assert _texto(xml, "Encabezado/IdDoc/IndicadorNotaCredito") == "1"

    def test_fecha_ncf_modificado_desde_referencia(self, comprobante_e31):
        xml = _xml(self._nota(comprobante_e31, dias=10))

        assert (
            _texto(xml, "InformacionReferencia/NCFModificado")
            == comprobante_e31.encf
        )
        assert (
            _texto(xml, "InformacionReferencia/FechaNCFModificado") == "08-12-2026"
        )
        assert _texto(xml, "InformacionReferencia/CodigoModificacion") == "3"

    def test_comprador_se_omite_si_no_hay_datos(self, comprobante_e31):
        xml = _xml(self._nota(comprobante_e31))

        assert _raiz(xml).find("Encabezado/Comprador") is None
        validar_ecf_estructura(xml, 34)


@pytest.mark.django_db
def test_gate_pre_firma_bloquea_y_no_firma(
    comprobante_e31, certificado_digital, settings, tmp_path
):
    settings.XML_BASE_PATH = str(tmp_path)
    invalido = b"<ECF><Encabezado/></ECF>"

    with patch("dgii.services.build_ecf_xml", return_value=invalido), patch(
        "dgii.services.sign_xml"
    ) as firmar:
        with pytest.raises(XsdValidationError):
            services._ejecutar_envio(comprobante_e31)

    firmar.assert_not_called()
