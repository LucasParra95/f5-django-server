from django.conf import settings
from django.utils import timezone


def versiones_vigentes():
    return {'tyc': settings.TYC_VERSION, 'privacidad': settings.PRIVACIDAD_VERSION}


def registrar_aceptacion(usuario):
    """
    Deja registrada en `usuario` la aceptación de las versiones vigentes. Si ya tenía aceptada
    la versión vigente de un documento conserva su fecha original. Devuelve los campos que
    cambiaron (para `save(update_fields=...)`); no guarda.
    """
    ahora = timezone.now()
    campos = []
    if usuario.tyc_version_aceptada != settings.TYC_VERSION:
        usuario.tyc_version_aceptada = settings.TYC_VERSION
        usuario.tyc_aceptado_en = ahora
        campos += ['tyc_version_aceptada', 'tyc_aceptado_en']
    if usuario.privacidad_version_aceptada != settings.PRIVACIDAD_VERSION:
        usuario.privacidad_version_aceptada = settings.PRIVACIDAD_VERSION
        usuario.privacidad_aceptada_en = ahora
        campos += ['privacidad_version_aceptada', 'privacidad_aceptada_en']
    return campos