from decimal import Decimal, ROUND_HALF_UP

from rest_framework import serializers
from django.core.exceptions import ValidationError

from .models import Comprobante, ComprobanteDetalle
from .totals import calcular_totales


class ComprobanteDetalleSerializer(serializers.ModelSerializer):
    class Meta:
        model = ComprobanteDetalle
        fields = [
            "numero_linea", "indicador_facturacion", "nombre_item",
            "indicador_bien_servicio",
            "cantidad", "unidad_medida", "precio_unitario_item",
            "descuento_monto", "monto_item",
        ]

    def validate(self, attrs):
        if attrs.get("indicador_facturacion") == 0:
            raise serializers.ValidationError(
                "El Indicador de Facturación '0' (No Facturable) "
                "no está soportado en esta versión corporativa."
            )

        calculado = (
            (attrs["cantidad"] * attrs["precio_unitario_item"])
            - attrs.get("descuento_monto", 0)
        ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        if calculado != attrs["monto_item"]:
            raise serializers.ValidationError(
                {"monto_item": f"Valor incorrecto. Esperado: {calculado}"}
            )
        return attrs


class ComprobanteReadSerializer(serializers.ModelSerializer):
    detalles = ComprobanteDetalleSerializer(many=True, read_only=True)

    class Meta:
        model = Comprobante
        fields = [
            "id", "empresa", "tipo_ecf", "encf", "rnc_emisor",
            "rnc_comprador", "cedula_comprador", "razon_social_comprador",
            "direccion_comprador", "fecha_emision", "fecha_vencimiento_pago",
            "condicion_pago", "monto_gravado", "monto_exento", "monto_itbis",
            "monto_impuesto_adicional", "monto_total", "monto_avance_pago",
            "saldo_anterior", "valor_pagar", "indicador_monto_gravado",
            "estado", "estado_dgii", "ambiente", "track_id_dgii", "codigo_seguridad_dgii",
            "fecha_hora_firma",
            "impresion_url", "qr_data", "ncf_modificado", "codigo_modificacion",
            "razon_modificacion", "subtotal", "descuento", "observaciones",
            "intentos_envio", "creado_at", "actualizado_at", "detalles",
        ]
        read_only_fields = fields


class ComprobanteUpdateSerializer(serializers.ModelSerializer):
    class Meta:
        model = Comprobante
        fields = [
            "rnc_comprador", "cedula_comprador", "razon_social_comprador",
            "direccion_comprador", "fecha_vencimiento_pago", "condicion_pago",
            "observaciones", "ncf_modificado", "codigo_modificacion",
            "razon_modificacion", "cliente", "comprobante_referencia",
        ]

    def validate(self, attrs):
        request = self.context.get("request")
        empresa = None
        if request is not None:
            user = getattr(request, "user", None)
            if hasattr(user, "rnc"):
                empresa = user
            else:
                empresa = getattr(user, "empresa", None)
        if empresa is not None:
            cliente = attrs.get("cliente")
            if cliente is not None and cliente.empresa_id != empresa.pk:
                raise serializers.ValidationError(
                    {"cliente": "El cliente no pertenece a esta empresa."}
                )
            referencia = attrs.get("comprobante_referencia")
            if referencia is not None and referencia.empresa_id != empresa.pk:
                raise serializers.ValidationError(
                    {"comprobante_referencia": "El comprobante de referencia no pertenece a esta empresa."}
                )
        return attrs


class ComprobanteCreateSerializer(serializers.ModelSerializer):
    detalles = ComprobanteDetalleSerializer(many=True, write_only=True)
    emitir_inmediatamente = serializers.BooleanField(default=True, write_only=True)

    class Meta:
        model = Comprobante
        fields = "__all__"
        read_only_fields = [
            "id", "empresa", "paquete", "rnc_emisor", "encf",
            "estado", "estado_dgii", "ambiente", "celery_task_id",
            "creado_at", "actualizado_at",
            "codigo_seguridad_dgii", "fecha_hora_firma", "xml_path", "xml_hash", "xml_version",
            "valor_pagar", "track_id_dgii", "idempotency_key",
            "certificado_usado", "intentos_envio", "ultimo_error",
            "impresion_url", "qr_data",
        ]

    def validate(self, attrs):
        request = self.context.get("request")
        if request is not None:
            user = getattr(request, "user", None)
            empresa = user if hasattr(user, "rnc") else getattr(user, "empresa", None)
            if empresa is not None:
                cliente = attrs.get("cliente")
                if cliente is not None and cliente.empresa_id != empresa.pk:
                    raise serializers.ValidationError(
                        {"cliente": "El cliente no pertenece a esta empresa."}
                    )
                referencia = attrs.get("comprobante_referencia")
                if referencia is not None and referencia.empresa_id != empresa.pk:
                    raise serializers.ValidationError(
                        {"comprobante_referencia": "El comprobante de referencia no pertenece a esta empresa."}
                    )

        detalles = attrs.get("detalles", [])
        tipo = attrs.get("tipo_ecf")
        monto = attrs.get("monto_total", Decimal("0"))
        max_lineas = self._limite_lineas_por_tipo(tipo, monto)
        if len(detalles) > max_lineas:
            raise serializers.ValidationError({
                "detalles": (
                    f"Tipo e-CF {tipo} permite máximo {max_lineas} líneas. "
                    f"Recibidas: {len(detalles)}."
                )
            })

        self._validar_tipo(attrs)
        self._validar_comprador(attrs)
        self._validar_nota_modificacion(attrs)
        self._validar_totales(attrs)
        return attrs

    def _limite_lineas_por_tipo(self, tipo, monto):
        if tipo == 32:
            if monto >= Decimal("250000.00"):
                return 1000
            return 10000
        return 100

    def _validar_totales(self, attrs):
        totales = calcular_totales(
            attrs.get("detalles", []),
            indicador_monto_gravado=attrs.get("indicador_monto_gravado", 0),
            monto_impuesto_adicional=attrs.get("monto_impuesto_adicional", Decimal("0")),
        )

        if totales.monto_total != attrs["monto_total"]:
            raise serializers.ValidationError({
                "monto_total": (
                    f"Sumatoria calculada ({totales.monto_total}) no coincide "
                    f"con monto_total declarado ({attrs['monto_total']})."
                )
            })

    def _validar_comprador(self, attrs):
        tipo = attrs.get("tipo_ecf")
        if tipo == 31:
            if not attrs.get("rnc_comprador") or not attrs.get("razon_social_comprador"):
                raise serializers.ValidationError(
                    "Tipo 31 requiere rnc_comprador y razon_social_comprador."
                )
        if tipo == 32:
            monto = attrs.get("monto_total", Decimal("0"))
            if monto >= Decimal("250000.00"):
                if not attrs.get("rnc_comprador") and not attrs.get("cedula_comprador"):
                    raise serializers.ValidationError(
                        "Tipo 32 con monto >= RD$250,000 requiere "
                        "rnc_comprador o cedula_comprador."
                    )
            else:
                if not attrs.get("rnc_comprador"):
                    attrs["razon_social_comprador"] = "CONSUMIDOR FINAL"

    def _validar_nota_modificacion(self, attrs):
        tipo = attrs.get("tipo_ecf")

        if tipo == 33:
            if not attrs.get("ncf_modificado"):
                raise serializers.ValidationError(
                    "Tipo 33 requiere ncf_modificado."
                )

        if tipo == 34:
            referencia = attrs.get("comprobante_referencia")
            if not referencia:
                raise serializers.ValidationError(
                    "Tipo 34 requiere comprobante_referencia."
                )

            codigo = attrs.get("codigo_modificacion")
            if codigo not in (1, 2, 3, 4, 5):
                raise serializers.ValidationError(
                    "Tipo 34 requiere codigo_modificacion en {1,2,3,4,5}."
                )

            empresa = attrs.get("empresa") or self.context.get("empresa")
            if empresa is not None and referencia.empresa_id != empresa.pk:
                raise serializers.ValidationError(
                    "La referencia del tipo 34 debe ser de la misma empresa que la nota."
                )

    def _validar_tipo(self, attrs):
        TIPOS_PERMITIDOS = [31, 32, 33, 34, 41]
        if attrs.get("tipo_ecf") not in TIPOS_PERMITIDOS:
            raise serializers.ValidationError(
                f"Tipo de e-CF no permitido en esta fase. "
                f"Permitidos: {TIPOS_PERMITIDOS}"
            )
