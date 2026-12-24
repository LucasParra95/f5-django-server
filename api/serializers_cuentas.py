from django.conf import settings
from rest_framework import serializers
from rest_framework_simplejwt.serializers import TokenRefreshSerializer
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.tokens import RefreshToken

from api.models import Usuario

LARGO_MINIMO = 6  # misma regla que el registro actual


class _ConClaves(serializers.Serializer):
    """Base: password + password2 que deben coincidir (el error va en `password`, como en el registro)."""
    password = serializers.CharField(write_only=True, min_length=LARGO_MINIMO)
    password2 = serializers.CharField(write_only=True, min_length=LARGO_MINIMO)

    def validate(self, data):
        if data['password'] != data['password2']:
            raise serializers.ValidationError({'password': 'Las contraseñas no coinciden.'})
        return data


def _validar_aceptacion(data):
    errores = {}
    if not data['acepta_tyc']:
        errores['acepta_tyc'] = 'Tenés que aceptar los Términos y Condiciones.'
    if not data['acepta_privacidad']:
        errores['acepta_privacidad'] = 'Tenés que aceptar la Política de Privacidad.'
    if (
        data['tyc_version'] != settings.TYC_VERSION
        or data['privacidad_version'] != settings.PRIVACIDAD_VERSION
    ):
        errores['legal'] = 'Los documentos legales se actualizaron. Recargá la página y volvé a leerlos.'
    if errores:
        raise serializers.ValidationError(errores)


class _CamposAceptacion(serializers.Serializer):
    """Aceptación de los documentos legales: la versión es la que la persona vio al aceptar."""
    acepta_tyc = serializers.BooleanField()
    acepta_privacidad = serializers.BooleanField()
    tyc_version = serializers.CharField(max_length=20)
    privacidad_version = serializers.CharField(max_length=20)


class AceptacionLegalSerializer(_CamposAceptacion):
    def validate(self, data):
        _validar_aceptacion(data)
        return data


class RegistroSerializer(_ConClaves, _CamposAceptacion):
    nombre = serializers.CharField(max_length=150)
    email = serializers.EmailField()

    def validate(self, data):
        data = super().validate(data)  # las contraseñas coinciden
        _validar_aceptacion(data)
        return data

    def validate_email(self, value):
        # No se verifica si ya existe una cuenta: eso revelaría qué emails están registrados
        return value.strip().lower()


class EmailSerializer(serializers.Serializer):
    email = serializers.EmailField()

    def validate_email(self, value):
        return value.strip().lower()


class TokenSerializer(serializers.Serializer):
    token = serializers.CharField(max_length=200)


class RestablecerPasswordSerializer(_ConClaves):
    token = serializers.CharField(max_length=200)


class CambiarPasswordSerializer(_ConClaves):
    password_actual = serializers.CharField(write_only=True)


class EliminarCuentaSerializer(serializers.Serializer):
    password = serializers.CharField(write_only=True)


class TokenRefreshSerializerCustom(TokenRefreshSerializer):
    """Rechaza el refresh de una sesión cerrada (cambio de clave o baja de cuenta) para que el frontend pida login."""

    def validate(self, attrs):
        refresh = RefreshToken(attrs['refresh'])
        version = (
            Usuario.objects.filter(pk=refresh.get('user_id'))
            .values_list('sesion_version', flat=True)
            .first()
        )
        if version is None or refresh.get('sv', 0) != version:
            raise TokenError('Sesión vencida')
        return super().validate(attrs)