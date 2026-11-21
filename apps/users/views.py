import logging

from rest_framework import viewsets, permissions, status
from rest_framework.decorators import action
from rest_framework.response import Response
from django.conf import settings
from django.utils.crypto import get_random_string

from .models import Usuario
from .serializers import UsuarioSerializer, CambiarPasswordSerializer
from .permissions import IsSuperAdmin

logger = logging.getLogger(__name__)


class UsuarioViewSet(viewsets.ModelViewSet):
    serializer_class = UsuarioSerializer

    def get_permissions(self):
        """
        Instancia y devuelve la lista de permisos que requiere esta vista.
        - Solo SUPERADMIN puede crear (POST) o eliminar (DELETE).
        - ADMIN_EMPRESA puede ver (GET) y actualizar (PUT/PATCH).
        - USUARIO_EMPRESA no puede acceder a este ViewSet (usan /me/).
        """
        if self.action in ["create", "destroy"]:
            permission_classes = [permissions.IsAuthenticated, IsSuperAdmin]
        else:
            permission_classes = [permissions.IsAuthenticated]
        return [permission() for permission in permission_classes]

    def get_queryset(self):
        """
        Filtra el queryset basado en el rol del usuario.
        """
        user = self.request.user

        if user.rol == Usuario.ROL_SUPERADMIN:
            return Usuario.objects.all()
        if user.rol == Usuario.ROL_ADMIN_EMPRESA:
            return Usuario.objects.filter(empresa=user.empresa)
        return Usuario.objects.none()

    def perform_destroy(self, instance):
        """Soft delete (desactivar) en lugar de borrar."""
        instance.is_active = False
        instance.save()

    @action(detail=False, methods=["get", "put", "patch"], permission_classes=[permissions.IsAuthenticated])
    def me(self, request):
        """
        Endpoint para el perfil del usuario autenticado.
        GET /api/v1/users/me/
        PUT /api/v1/users/me/
        """
        user = request.user
        if not isinstance(user, Usuario):
            return Response({"detail": "Este endpoint solo está disponible para usuarios registrados."}, status=status.HTTP_403_FORBIDDEN)
        if request.method == "GET":
            serializer = self.get_serializer(user)
            return Response(serializer.data)

        serializer = self.get_serializer(user, data=request.data, partial=True)
        if serializer.is_valid():
            validated_data = serializer.validated_data
            for field in ["rol", "empresa", "is_active", "email"]:
                validated_data.pop(field, None)
            serializer.save()
            return Response(serializer.data)
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

    @action(detail=False, methods=["post"], url_path="me/change-password", permission_classes=[permissions.IsAuthenticated])
    def change_password(self, request):
        """
        Endpoint para cambiar la propia contraseña.
        """
        user = request.user
        serializer = CambiarPasswordSerializer(data=request.data)

        if serializer.is_valid():
            if not user.check_password(serializer.validated_data["password_actual"]):
                return Response({"password_actual": ["Contraseña incorrecta."]}, status=status.HTTP_400_BAD_REQUEST)

            user.set_password(serializer.validated_data["password_nueva"])
            user.save()
            return Response({"status": "Contraseña actualizada exitosamente"})
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)


from rest_framework.views import APIView
from django.contrib.auth.tokens import default_token_generator
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from django.utils.http import urlsafe_base64_encode, urlsafe_base64_decode
from django.utils.encoding import force_bytes, force_str

from notificaciones.services import enviar_correo


MENSAJE_RECUPERACION = (
    "Si el correo está registrado en el sistema, recibirás instrucciones "
    "para restablecer tu contraseña."
)


class RecoverPasswordView(APIView):
    """
    Recuperación de contraseña con token de un solo uso y expiración.
    Respuesta uniforme para prevenir enumeración de cuentas.
    No muta la contraseña del usuario hasta que se confirme el reseteo con el token.
    """
    permission_classes = [permissions.AllowAny]

    def post(self, request):
        email = request.data.get("email")
        if not email:
            return Response({"error": "Debe proveer un email."}, status=status.HTTP_400_BAD_REQUEST)

        user = Usuario.objects.filter(email=email, is_active=True).first()
        if user:
            token = default_token_generator.make_token(user)
            uid = urlsafe_base64_encode(force_bytes(user.pk))
            enlace = (
                f"{settings.FRONTEND_URL.rstrip('/')}/reset-password"
                f"?uid={uid}&token={token}"
            )
            enviar_correo(
                destinatario=user.email,
                asunto="Restablece tu contraseña — DerejFact",
                cuerpo_html=(
                    "<p>Recibimos una solicitud para restablecer tu contraseña.</p>"
                    f'<p><a href="{enlace}">Restablecer contraseña</a></p>'
                    "<p>Si no fuiste tú, ignora este correo. El enlace expira "
                    "en 1 hora y solo puede usarse una vez.</p>"
                ),
                cuerpo_texto=(
                    "Recibimos una solicitud para restablecer tu contraseña.\n"
                    f"Abre este enlace: {enlace}\n"
                    "El enlace expira en 1 hora y solo puede usarse una vez."
                ),
            )
            if settings.DEBUG:
                logger.debug("[DEV ONLY] Token de reseteo para %s: uid=%s, token=%s", user.email, uid, token)

        return Response(
            {"mensaje": MENSAJE_RECUPERACION},
            status=status.HTTP_200_OK,
        )


class ResetPasswordView(APIView):
    """
    Consume el token de recuperación y fija la nueva contraseña.

    El token de Django incluye el hash de la contraseña, por lo que queda
    invalidado automáticamente tras el cambio (un solo uso) y expira por tiempo.
    """
    permission_classes = [permissions.AllowAny]

    def post(self, request):
        uid = request.data.get("uid", "")
        token = request.data.get("token", "")
        nueva = request.data.get("new_password") or request.data.get("password")

        if not uid or not token or not nueva:
            return Response(
                {"error": "Debe proveer uid, token y new_password."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            user_id = force_str(urlsafe_base64_decode(uid))
            user = Usuario.objects.get(pk=user_id, is_active=True)
        except (TypeError, ValueError, OverflowError, DjangoValidationError,
                Usuario.DoesNotExist):
            return Response(
                {"error": "Token inválido o expirado."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if not default_token_generator.check_token(user, token):
            return Response(
                {"error": "Token inválido o expirado."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            validate_password(nueva, user)
        except DjangoValidationError as exc:
            return Response({"error": exc.messages}, status=status.HTTP_400_BAD_REQUEST)

        user.set_password(nueva)
        user.save(update_fields=["password"])

        return Response(
            {"mensaje": "Contraseña actualizada correctamente."},
            status=status.HTTP_200_OK,
        )
