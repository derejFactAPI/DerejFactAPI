import re

from rest_framework import serializers
from core.serializers import CleanModelSerializer
from .exceptions import SecuencialAgotadoError, TipoECFBloqueadoError
from .models import Secuencial, TIPOS_ECF


class SecuencialSerializer(CleanModelSerializer):
    proximo_encf = serializers.SerializerMethodField()
    porcentaje_uso = serializers.FloatField(read_only=True)
    casi_agotado = serializers.BooleanField(read_only=True)

    CAMPOS_IDENTIDAD_RANGO_INMUTABLES = (
        "empresa",
        "tipo_ecf",
        "minimo_asignado",
        "maximo_asignado",
    )

    class Meta:
        model = Secuencial
        fields = [
            "id",
            "empresa",
            "tipo_ecf",
            "ultimo_numero",
            "minimo_asignado",
            "maximo_asignado",
            "bloqueado",
            "motivo_bloqueo",
            "fecha_bloqueo",
            "usuario_bloqueo",
            "proximo_encf",
            "porcentaje_uso",
            "casi_agotado",
            "creado_at",
            "actualizado_at",
        ]
        read_only_fields = [
            "id", "ultimo_numero", "creado_at", "actualizado_at",
            "proximo_encf", "fecha_bloqueo", "usuario_bloqueo",
        ]

    def validate(self, attrs):
        initial_data = getattr(self, "initial_data", None) or {}
        if "ultimo_numero" in initial_data:
            raise serializers.ValidationError({
                "ultimo_numero": (
                    "El contador no puede fijarse ni modificarse por la API; "
                    "solo lo actualiza el servicio de asignación."
                )
            })

        if self.instance is not None:
            errores = {}
            for campo in self.CAMPOS_IDENTIDAD_RANGO_INMUTABLES:
                if campo not in attrs:
                    continue
                valor = attrs[campo]
                if campo == "empresa":
                    if valor.pk != self.instance.empresa_id:
                        errores[campo] = (
                            "No se puede cambiar la empresa de una secuencia existente."
                        )
                elif valor != getattr(self.instance, campo):
                    errores[campo] = (
                        f"No se puede cambiar '{campo}' en una secuencia existente."
                    )
            if errores:
                raise serializers.ValidationError(errores)
        elif "minimo_asignado" in attrs:
            attrs["ultimo_numero"] = max(attrs["minimo_asignado"] - 1, 0)

        return super().validate(attrs)

    def get_proximo_encf(self, obj):
        try:
            return obj.proximo_encf()
        except (SecuencialAgotadoError, TipoECFBloqueadoError):
            return None


class SecuenciaItemSerializer(serializers.Serializer):
    desde = serializers.CharField(max_length=13)
    hasta = serializers.CharField(max_length=13)

    def validate(self, attrs):
        desde = attrs["desde"].strip().upper()
        hasta = attrs["hasta"].strip().upper()

        pattern = re.compile(r"^E(\d{2})(\d{10})$")
        m_desde = pattern.match(desde)
        m_hasta = pattern.match(hasta)

        if not m_desde:
            raise serializers.ValidationError({"desde": "Formato inválido. Debe ser E + 12 dígitos."})
        if not m_hasta:
            raise serializers.ValidationError({"hasta": "Formato inválido. Debe ser E + 12 dígitos."})

        tipo_desde = int(m_desde.group(1))
        tipo_hasta = int(m_hasta.group(1))
        num_desde = int(m_desde.group(2))
        num_hasta = int(m_hasta.group(2))

        if tipo_desde != tipo_hasta:
            raise serializers.ValidationError("El tipo e-CF de 'desde' y 'hasta' debe coincidir.")
        if tipo_desde not in TIPOS_ECF:
            raise serializers.ValidationError({"desde": f"Tipo e-CF inválido: {tipo_desde}."})
        if num_desde < 1 or num_hasta < 1:
            raise serializers.ValidationError("El rango debe iniciar en 1 o superior.")
        if num_desde > num_hasta:
            raise serializers.ValidationError("'desde' no puede ser mayor que 'hasta'.")

        attrs["desde"] = desde
        attrs["hasta"] = hasta
        attrs["tipo_ecf"] = tipo_desde
        attrs["num_desde"] = num_desde
        attrs["num_hasta"] = num_hasta
        attrs["volumen"] = num_hasta - num_desde + 1
        return attrs


class OnboardingSerializer(serializers.Serializer):
    actualizar_certificado = serializers.BooleanField(default=False)
    archivo_p12 = serializers.FileField(required=False, allow_null=True)
    pin_texto_plano = serializers.CharField(
        required=False, allow_null=True, write_only=True
    )
    secuencias = SecuenciaItemSerializer(many=True, min_length=1)

    def validate(self, attrs):
        actualizar_certificado = attrs.get("actualizar_certificado", False)
        archivo_p12 = attrs.get("archivo_p12")
        pin_texto_plano = attrs.get("pin_texto_plano")

        tipos = [item["tipo_ecf"] for item in attrs.get("secuencias", [])]
        if len(tipos) != len(set(tipos)):
            raise serializers.ValidationError(
                {"secuencias": "No se permite repetir el mismo tipo e-CF en una misma solicitud."}
            )

        if archivo_p12 or pin_texto_plano:
            # No se aceptan silenciosamente datos de certificado en esta fase.
            raise serializers.ValidationError(
                "La actualización de certificado no está soportada por este endpoint en esta fase."
            )

        if actualizar_certificado:
            raise serializers.ValidationError(
                "La actualización de certificado no está soportada por este endpoint en esta fase."
            )

        return attrs
