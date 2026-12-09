from rest_framework import serializers
from core.serializers import CleanModelSerializer
from django.core.exceptions import ValidationError as DjangoValidationError  # type: ignore[import-untyped]
from empresas.models import Empresa
from .models import ApiKey


class EmpresaMiniSerializer(CleanModelSerializer):
    class Meta:
        model = Empresa
        fields = ["id", "razon_social", "rnc"]


class ApiKeyReadSerializer(CleanModelSerializer):
    empresa_detalle = EmpresaMiniSerializer(source="empresa", read_only=True)

    class Meta:
        model = ApiKey
        fields = [
            "id",
            "empresa",
            "empresa_detalle",
            "nombre",
            "prefix",
            "scopes",
            "allowed_ips",
            "rate_limit_cantidad",
            "rate_limit_ventana",
            "activa",
            "expira_at",
            "revocado_at",
            "revocado_por",
            "revocado_motivo",
            "ultimo_uso_at",
            "ultimo_uso_ip",
            "creado_at",
            "actualizado_at",
        ]
        read_only_fields = [
            "id",
            "prefix",
            "revocado_at",
            "revocado_por",
            "revocado_motivo",
            "ultimo_uso_at",
            "ultimo_uso_ip",
            "creado_at",
            "actualizado_at",
        ]


class ApiKeyWriteSerializer(CleanModelSerializer):
    class Meta:
        model = ApiKey
        fields = [
            "empresa",
            "nombre",
            "scopes",
            "allowed_ips",
            "rate_limit_cantidad",
            "rate_limit_ventana",
            "expira_at",
            "activa",
        ]

    def validate_empresa(self, value):
        if self.instance is not None and value != self.instance.empresa:
            raise serializers.ValidationError(
                "No se puede cambiar la empresa de una API Key existente."
            )
        if self.instance is None and (not value.activa or value.deleted_at is not None):
            raise serializers.ValidationError(
                "No se puede crear una API Key para una empresa inactiva."
            )
        return value

    def validate_scopes(self, value):
        if value is None:
            return []
        if not isinstance(value, list):
            raise serializers.ValidationError(
                "Los scopes deben ser una lista.")
        invalidos = [
            str(s) for s in value
            if not isinstance(s, str) or s not in ApiKey.SCOPES_VALIDOS
        ]
        if invalidos:
            raise serializers.ValidationError(
                f"Scopes inválidos: {', '.join(invalidos)}."
            )
        return list(dict.fromkeys(value))

    def validate_allowed_ips(self, value):
        if value is None:
            return []
        if not isinstance(value, list):
            raise serializers.ValidationError(
                "Las IPs permitidas deben ser una lista."
            )
        return value

    def validate(self, attrs):
        if (
            self.instance is not None
            and self.instance.revocado_at is not None
            and attrs.get("activa") is True
        ):
            raise serializers.ValidationError(
                {"activa": "No se puede reactivar una API Key revocada."}
            )
        return super().validate(attrs)

    def create(self, validated_data):
        request = self.context.get("request")
        creado_por = getattr(request, "user", None)

        try:
            instancia, token = ApiKey.crear(
                empresa=validated_data["empresa"],
                nombre=validated_data["nombre"],
                creado_por=creado_por,
                scopes=validated_data.get("scopes") or [],
                allowed_ips=validated_data.get("allowed_ips") or [],
                rate_limit_cantidad=validated_data.get(
                    "rate_limit_cantidad", 100),
                rate_limit_ventana=validated_data.get(
                    "rate_limit_ventana", ApiKey.VENTANA_HORA),
                expira_at=validated_data.get("expira_at"),
            )
        except DjangoValidationError as exc:
            raise serializers.ValidationError(exc.message_dict)
        except ValueError as exc:
            raise serializers.ValidationError({"non_field_errors": [str(exc)]})
        # Guardar el token en memoria para retornarlo solo en la respuesta de creacion
        instancia._token_completo = token
        return instancia
