from django.contrib.auth.hashers import check_password
from rest_framework import permissions, status
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView
from rest_framework_simplejwt.views import TokenRefreshView

from api.serializers_cuentas import (
    AceptacionLegalSerializer, CambiarPasswordSerializer, EliminarCuentaSerializer, EmailSerializer, RegistroSerializer,
    RestablecerPasswordSerializer, TokenRefreshSerializerCustom, TokenSerializer,
)
from api.services import cuentas
from api.services.legal import registrar_aceptacion, versiones_vigentes

ENLACE_INVALIDO = 'El enlace no es válido o ya venció'


class _Publica(APIView):
    permission_classes = [permissions.AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'auth'


class _PublicaConEmail(_Publica):
    """Endpoints que pueden mandar un email: límite más estricto."""
    throttle_scope = 'email'


class TokenRefreshViewCustom(TokenRefreshView):
    serializer_class = TokenRefreshSerializerCustom


class RegistroView(_Publica):
    """Pide el registro y manda el email de confirmación. La cuenta se crea al confirmarlo."""

    def post(self, request):
        serializer = RegistroSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        datos = serializer.validated_data
        cuentas.solicitar_registro(
            datos['nombre'].strip(), datos['email'], datos['password'],
            datos['tyc_version'], datos['privacidad_version'],
        )
        return Response(
            {'detail': 'Te enviamos un email con los pasos para continuar.'},
            status=status.HTTP_202_ACCEPTED,
        )


class VerificarEmailView(_Publica):
    """POST (no GET): los antivirus y los clientes de correo abren los enlaces GET y gastarían el token."""

    def post(self, request):
        serializer = TokenSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        if cuentas.confirmar_registro(serializer.validated_data['token']) is None:
            return Response({'error': ENLACE_INVALIDO}, status=status.HTTP_400_BAD_REQUEST)
        return Response({'detail': 'Email confirmado. Ya podés iniciar sesión.'})


class ReenviarVerificacionView(_PublicaConEmail):
    def post(self, request):
        serializer = EmailSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        cuentas.reenviar_verificacion(serializer.validated_data['email'])
        return Response({'detail': 'Si hay un registro pendiente con ese email, te reenviamos el mensaje.'})


class RecuperarPasswordView(_PublicaConEmail):
    def post(self, request):
        serializer = EmailSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        cuentas.solicitar_recuperacion(serializer.validated_data['email'])
        return Response({'detail': 'Si el email tiene una cuenta, te enviamos un enlace para restablecer la contraseña.'})


class RestablecerPasswordView(_Publica):
    def post(self, request):
        serializer = RestablecerPasswordSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        datos = serializer.validated_data
        if not cuentas.restablecer_password(datos['token'], datos['password']):
            return Response({'error': ENLACE_INVALIDO}, status=status.HTTP_400_BAD_REQUEST)
        return Response({'detail': 'Contraseña actualizada. Ya podés iniciar sesión.'})


class CambiarPasswordView(APIView):
    permission_classes = [permissions.IsAuthenticated]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'auth'

    def post(self, request):
        serializer = CambiarPasswordSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        datos = serializer.validated_data
        usuario = request.user
        if not cuentas.cambiar_password(usuario, datos['password_actual'], datos['password']):
            return Response(
                {'password_actual': ['La contraseña actual es incorrecta.']},
                status=status.HTTP_400_BAD_REQUEST,
            )
        # Las demás sesiones quedan cerradas; esta recibe tokens nuevos para seguir
        return Response(cuentas.tokens_para(usuario))


class EliminarCuentaView(APIView):
    permission_classes = [permissions.IsAuthenticated]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'auth'

    def post(self, request):
        serializer = EliminarCuentaSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        usuario = request.user
        if not check_password(serializer.validated_data['password'], usuario.password_hash):
            return Response(
                {'password': ['La contraseña es incorrecta.']},
                status=status.HTTP_400_BAD_REQUEST,
            )
        cuentas.eliminar_cuenta(usuario)
        return Response({'detail': 'Tu cuenta fue eliminada y tus datos personales anonimizados.'})


class VersionesLegalesView(APIView):
    """Versiones vigentes de los documentos legales (públicas: las usan el registro y el alta de invitados)."""
    permission_classes = [permissions.AllowAny]

    def get(self, request):
        return Response(versiones_vigentes())


class AceptarLegalView(APIView):
    """Un usuario registrado acepta las versiones vigentes (cuando cambiaron desde su última aceptación)."""
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        serializer = AceptacionLegalSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        usuario = request.user
        campos = registrar_aceptacion(usuario)
        if campos:
            usuario.save(update_fields=[*campos, 'updated_at'])
        return Response({'requiere_aceptacion_legal': usuario.requiere_aceptacion_legal})