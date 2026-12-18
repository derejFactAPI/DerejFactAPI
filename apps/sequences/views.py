from django.db import IntegrityError, transaction
from django.utils import timezone
from rest_framework import viewsets, permissions, status
from rest_framework.decorators import action, api_view, permission_classes
from rest_framework.response import Response
from rest_framework.exceptions import PermissionDenied, AuthenticationFailed
from users.models import Usuario
from empresas.models import Empresa
from .models import Secuencial
from .serializers import SecuencialSerializer, OnboardingSerializer
from .exceptions import SecuencialAgotadoError, TipoECFBloqueadoError
from .permissions import IsAdminEmpresaOrSuperAdmin, IsEmpresaOrAdminEmpresaOrSuperAdmin


class SecuencialViewSet(viewsets.ModelViewSet):
    queryset = Secuencial.objects.select_related("empresa").all()
    serializer_class = SecuencialSerializer

    def get_permissions(self):
        if self.action in ("create", "update", "partial_update", "destroy", "bloquear", "desbloquear"):
            return [permissions.IsAuthenticated(), IsAdminEmpresaOrSuperAdmin()]
        return [IsEmpresaOrAdminEmpresaOrSuperAdmin()]

    def get_queryset(self):
        qs = super().get_queryset()
        user = self.request.user

        if getattr(user, "rol", None) == Usuario.ROL_SUPERADMIN:
            return qs

        user_empresa_id = getattr(user, "empresa_id", None)
        if user_empresa_id:
            return qs.filter(empresa_id=user_empresa_id)

        if hasattr(user, "rnc"):
            return qs.filter(empresa=user)

        return qs.none()

    def perform_create(self, serializer):
        user = self.request.user
        empresa = serializer.validated_data.get("empresa")

        user_empresa_id = getattr(user, "empresa_id", None)
        if user_empresa_id:
            if empresa and empresa.pk != user_empresa_id:
                raise PermissionDenied(
                    "No puedes crear secuenciales para otra empresa.")
            serializer.save(empresa_id=user_empresa_id)
            return

        serializer.save()

    def perform_update(self, serializer):
        user = self.request.user
        user_empresa_id = getattr(user, "empresa_id", None)
        if user_empresa_id:
            instancia = self.get_object()
            if instancia.empresa_id != user_empresa_id:
                raise PermissionDenied(
                    "No puedes modificar secuenciales de otra empresa.")
        serializer.save()

    @action(detail=True, methods=["get"], url_path="preview")
    def preview(self, request, pk=None):
        instancia = self.get_object()
        try:
            proximo = instancia.proximo_encf()
        except (SecuencialAgotadoError, TipoECFBloqueadoError) as exc:
            return Response(
                {"detail": str(exc)},
                status=status.HTTP_409_CONFLICT,
            )
        return Response({"proximo_encf": proximo}, status=status.HTTP_200_OK)

    @action(detail=True, methods=["post"], url_path="bloquear")
    def bloquear(self, request, pk=None):
        instancia = self.get_object()
        motivo = request.data.get("motivo", "Bloqueado desde API")
        instancia.bloqueado = True
        instancia.motivo_bloqueo = motivo
        instancia.fecha_bloqueo = timezone.now()
        user = request.user if hasattr(request, "user") and request.user.is_authenticated else None
        if user and hasattr(user, "rol"):
            instancia.usuario_bloqueo = user
        instancia.save(
            update_fields=["bloqueado", "motivo_bloqueo", "fecha_bloqueo", "usuario_bloqueo", "actualizado_at"])
        data = self.get_serializer(instancia).data
        return Response(data, status=status.HTTP_200_OK)

    @action(detail=True, methods=["post"], url_path="desbloquear")
    def desbloquear(self, request, pk=None):
        instancia = self.get_object()
        instancia.bloqueado = False
        instancia.motivo_bloqueo = ""
        instancia.fecha_bloqueo = None
        instancia.usuario_bloqueo = None
        instancia.save(
            update_fields=["bloqueado", "motivo_bloqueo", "fecha_bloqueo", "usuario_bloqueo", "actualizado_at"])
        data = self.get_serializer(instancia).data
        return Response(data, status=status.HTTP_200_OK)


@api_view(["POST"])
@permission_classes([permissions.IsAuthenticated])
def onboarding(request):
    """
    POST /api/v1/secuencias/
    Configura secuenciales autorizados por DGII en el onboarding.
    Idempotente: repetición exacta no muta contador/rangos.
    Scope API key: empresa:onboarding (validado en ApiKeyAuthentication).
    """
    from subscriptions.models import Suscripcion

    serializer = OnboardingSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data

    user = request.user

    # Empresa solo desde contexto autenticado (nunca payload).
    if isinstance(user, Empresa) or hasattr(user, "rnc"):
        empresa_auth = user
    elif hasattr(user, "empresa") and user.empresa:
        empresa_auth = user.empresa
        if getattr(user, "rol", None) not in (Usuario.ROL_SUPERADMIN, Usuario.ROL_ADMIN_EMPRESA):
            return Response(
                {"detail": "No tiene permisos para configurar secuenciales."},
                status=status.HTTP_403_FORBIDDEN,
            )
    else:
        return Response(
            {"detail": "No se pudo determinar la empresa."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    try:
        with transaction.atomic():
            # Serializa onboarding por empresa.
            empresa = Empresa.objects.select_for_update().get(pk=empresa_auth.pk)

            if empresa.onboarding_bloqueado:
                return Response(
                    {"detail": "Onboarding bloqueado. Contacte a soporte."},
                    status=status.HTTP_403_FORBIDDEN,
                )

            # Validar suscripción activa
            try:
                suscripcion = Suscripcion.objects.select_related("plan").get(
                    empresa=empresa,
                    estado=Suscripcion.ESTADO_ACTIVA,
                )
            except Suscripcion.DoesNotExist:
                return Response(
                    {"detail": "No tiene una suscripción activa."},
                    status=status.HTTP_403_FORBIDDEN,
                )

            limite = suscripcion.plan.limite_comprobantes
            total_solicitado = sum(item["volumen"] for item in data["secuencias"])
            if total_solicitado > limite:
                return Response(
                    {"detail": f"El volumen solicitado ({total_solicitado}) excede "
                               f"el límite de su plan ({limite})."},
                    status=status.HTTP_403_FORBIDDEN,
                )

            tipos = [item["tipo_ecf"] for item in data["secuencias"]]
            existentes = {
                s.tipo_ecf: s
                for s in Secuencial.objects.select_for_update().filter(
                    empresa=empresa, tipo_ecf__in=tipos
                )
            }

            resultados = []
            crear = []
            for item in data["secuencias"]:
                actual = existentes.get(item["tipo_ecf"])
                if actual:
                    mismo_rango = (
                        actual.minimo_asignado == item["num_desde"]
                        and actual.maximo_asignado == item["num_hasta"]
                    )
                    if not mismo_rango:
                        return Response(
                            {
                                "detail": (
                                    "Conflicto: ya existe una secuencia para este tipo e-CF con un rango distinto."
                                ),
                                "tipo_ecf": item["tipo_ecf"],
                                "rango_actual": {
                                    "desde": actual._formatear_encf(actual.minimo_asignado),
                                    "hasta": actual._formatear_encf(actual.maximo_asignado),
                                },
                            },
                            status=status.HTTP_409_CONFLICT,
                        )
                    resultados.append({
                        "tipo_ecf": item["tipo_ecf"],
                        "desde": item["desde"],
                        "hasta": item["hasta"],
                        "volumen": item["volumen"],
                        "creado": False,
                        "idempotente": True,
                    })
                else:
                    crear.append(item)

            creados_nuevos = []
            for item in crear:
                obj = Secuencial(
                    empresa=empresa,
                    tipo_ecf=item["tipo_ecf"],
                    minimo_asignado=item["num_desde"],
                    maximo_asignado=item["num_hasta"],
                )
                try:
                    obj.save()
                except IntegrityError:
                    # Carrera: otra transacción creó la misma secuencia.
                    actual = Secuencial.objects.select_for_update().get(
                        empresa=empresa, tipo_ecf=item["tipo_ecf"]
                    )
                    mismo_rango = (
                        actual.minimo_asignado == item["num_desde"]
                        and actual.maximo_asignado == item["num_hasta"]
                    )
                    if not mismo_rango:
                        return Response(
                            {
                                "detail": (
                                    "Conflicto: ya existe una secuencia para este tipo e-CF con un rango distinto."
                                ),
                                "tipo_ecf": item["tipo_ecf"],
                            },
                            status=status.HTTP_409_CONFLICT,
                        )
                    resultados.append({
                        "tipo_ecf": item["tipo_ecf"],
                        "desde": item["desde"],
                        "hasta": item["hasta"],
                        "volumen": item["volumen"],
                        "creado": False,
                        "idempotente": True,
                    })
                    continue
                creados_nuevos.append({
                    "tipo_ecf": item["tipo_ecf"],
                    "desde": item["desde"],
                    "hasta": item["hasta"],
                    "volumen": item["volumen"],
                    "creado": True,
                    "idempotente": False,
                })

            resultados.extend(creados_nuevos)
            hubo_creacion = any(r["creado"] for r in resultados)
            status_code = status.HTTP_201_CREATED if hubo_creacion else status.HTTP_200_OK

            return Response({
                "empresa": empresa.razon_social,
                "rnc": empresa.rnc,
                "total_asignado": total_solicitado,
                "idempotente": not hubo_creacion,
                "secuencias": resultados,
            }, status=status_code)
    except IntegrityError:
        return Response(
            {"detail": "Conflicto concurrente al configurar secuencias. Reintente."},
            status=status.HTTP_409_CONFLICT,
        )
