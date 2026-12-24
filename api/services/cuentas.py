import hashlib
import secrets
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.core.cache import cache
from django.db import transaction
from django.template.loader import render_to_string
from django.utils import timezone
from rest_framework_simplejwt.tokens import RefreshToken

from api.models import (
    Cancha, Invitacion, Notificacion, ParticipacionPartido, Partido, TokenEmail, Usuario,
)
from api.services.emails import enviar_email
from api.services.lista_espera import promover_lista_espera
from api.services.notifications import fecha_local, notificar_participantes

Tipo = TokenEmail.Tipo

VIGENCIA = {Tipo.REGISTRO: timedelta(hours=24), Tipo.RECUPERACION: timedelta(hours=1)}
ESPERA_REENVIO = timedelta(seconds=60)
NOMBRE_ELIMINADO = 'Usuario eliminado'


# ============================================================================
# Sesión
# ============================================================================
def tokens_para(usuario):
    """
    Par de tokens JWT. El claim `sv` guarda la versión de sesión del usuario: al cambiar o
    restablecer la contraseña, o al eliminar la cuenta, sube y los tokens anteriores dejan de valer.
    """
    refresh = RefreshToken()
    refresh['email'] = usuario.email
    refresh['nombre'] = usuario.nombre
    refresh['user_id'] = usuario.id
    refresh['sv'] = usuario.sesion_version
    return {'refresh': str(refresh), 'access': str(refresh.access_token)}


# ============================================================================
# Tokens de email (se guarda solo el hash: un volcado de la base no permite usarlos)
# ============================================================================
def _hash(token):
    return hashlib.sha256(token.encode('utf-8')).hexdigest()


def _crear_token(tipo, email, usuario=None, nombre='', password_hash='', legal=None):
    """Crea un token nuevo y descarta los pendientes anteriores del mismo tipo y email."""
    legal = legal or {}
    TokenEmail.objects.filter(tipo=tipo, email=email, usado_en__isnull=True).delete()
    plano = secrets.token_urlsafe(32)
    TokenEmail.objects.create(
        tipo=tipo,
        email=email,
        usuario=usuario,
        nombre=nombre,
        password_hash=password_hash,
        tyc_version=legal.get('tyc_version', ''),
        privacidad_version=legal.get('privacidad_version', ''),
        aceptado_en=legal.get('aceptado_en'),
        token_hash=_hash(plano),
        expira_en=timezone.now() + VIGENCIA[tipo],
    )
    return plano


def _token_reciente(tipo, email):
    """Token pendiente creado hace menos de ESPERA_REENVIO (evita usar el sistema para spamear a alguien)."""
    return (
        TokenEmail.objects
        .filter(tipo=tipo, email=email, usado_en__isnull=True, created_at__gt=timezone.now() - ESPERA_REENVIO)
        .order_by('-created_at')
        .first()
    )


def _consumir(token, tipo):
    """Marca el token como usado y lo devuelve; None si no existe, venció o ya se usó. Dentro de atomic."""
    obj = TokenEmail.objects.select_for_update().filter(token_hash=_hash(token or ''), tipo=tipo).first()
    if obj is None or not obj.vigente():
        return None
    obj.usado_en = timezone.now()
    obj.save(update_fields=['usado_en'])
    return obj


def _mandar(destinatario, asunto, contexto, template, ruta, token):
    """Renderiza emails/<template>.txt y .html (el .txt debe incluir {{ enlace }}) y envía el mail."""
    enlace = f"{settings.FRONTEND_URL}/{ruta}/{token}"
    contexto = {**contexto, 'enlace': enlace, 'titulo': asunto}
    texto = render_to_string(f'emails/{template}.txt', contexto)
    html = render_to_string(f'emails/{template}.html', contexto)
    return enviar_email(destinatario=destinatario, asunto=asunto, texto=texto, html=html)


def _mandar_verificacion(email, nombre, token):
    return _mandar(
        email,
        'Confirmá tu email en F5Club',
        {'nombre': nombre},
        'verificar_email',
        'verificar-email',
        token,
    )


# ============================================================================
# Registro con verificación de email
# ============================================================================
def _avisar_cuenta_existente(usuario):
    """
    Si alguien intenta registrar un email que ya tiene cuenta, la respuesta de la API es la misma
    que para un email nuevo (no revela qué cuentas existen) y el aviso le llega solo al dueño.
    """
    if not usuario.is_active:
        return
    espera = int(ESPERA_REENVIO.total_seconds())
    if not cache.add(f'aviso-cuenta:{_hash(usuario.email)}', 1, timeout=espera):
        return  # ya se avisó hace instantes: no se usa el sistema para spamear al dueño
    contexto = {
        'nombre': usuario.nombre,
        'login': f"{settings.FRONTEND_URL}/login",
        'recuperar': f"{settings.FRONTEND_URL}/recuperar-password",
        'titulo': 'Ya tenés una cuenta en F5Club',
    }
    texto = render_to_string('emails/cuenta_existente.txt', contexto)
    html = render_to_string('emails/cuenta_existente.html', contexto)
    enviar_email(destinatario=usuario.email, asunto=contexto['titulo'], texto=texto, html=html)


def solicitar_registro(nombre, email, password, tyc_version, privacidad_version):
    """
    No crea el usuario: guarda la solicitud (con la clave ya hasheada) y manda el enlace.
    La cuenta recién se crea, o el fantasma recién se reclama, al confirmar el email.
    Si el email ya tiene cuenta no se crea nada y se avisa al dueño; para quien llama es indistinguible.
    """
    # Se hashea siempre: así el tiempo de respuesta no delata si la cuenta existe
    password_hash = make_password(password)
    # Lo que la persona aceptó, y cuándo: se traslada al usuario al confirmar el email
    legal = {'tyc_version': tyc_version, 'privacidad_version': privacidad_version, 'aceptado_en': timezone.now()}

    existente = Usuario.objects.filter(email=email, is_registered=True).first()
    if existente is not None:
        _avisar_cuenta_existente(existente)
        return

    reciente = _token_reciente(Tipo.REGISTRO, email)
    if reciente:
        # Dentro de la espera no se manda otro email, pero se respetan los datos más nuevos
        reciente.nombre, reciente.password_hash = nombre, password_hash
        reciente.tyc_version, reciente.privacidad_version = tyc_version, privacidad_version
        reciente.aceptado_en = legal['aceptado_en']
        reciente.save(update_fields=['nombre', 'password_hash', 'tyc_version', 'privacidad_version', 'aceptado_en'])
        return
    token = _crear_token(Tipo.REGISTRO, email, nombre=nombre, password_hash=password_hash, legal=legal)
    _mandar_verificacion(email, nombre, token)


def reenviar_verificacion(email):
    """Reenvía el enlace si hay un registro pendiente. No informa si existe o no (no revela cuentas)."""
    pendiente = (
        TokenEmail.objects
        .filter(tipo=Tipo.REGISTRO, email=email, usado_en__isnull=True, expira_en__gt=timezone.now())
        .order_by('-created_at')
        .first()
    )
    if pendiente is None or timezone.now() - pendiente.created_at < ESPERA_REENVIO:
        return
    nombre, password_hash = pendiente.nombre, pendiente.password_hash
    legal = {
        'tyc_version': pendiente.tyc_version,
        'privacidad_version': pendiente.privacidad_version,
        'aceptado_en': pendiente.aceptado_en,
    }
    token = _crear_token(Tipo.REGISTRO, email, nombre=nombre, password_hash=password_hash, legal=legal)
    _mandar_verificacion(email, nombre, token)


def confirmar_registro(token):
    """Crea la cuenta (o reclama al fantasma con ese email). Devuelve el Usuario o None si no es válido."""
    with transaction.atomic():
        obj = _consumir(token, Tipo.REGISTRO)
        if obj is None:
            return None

        usuario = Usuario.objects.filter(email=obj.email).first()
        if usuario is not None and (usuario.is_registered or not usuario.is_active):
            return None  # alguien se registró mientras tanto, o la cuenta está deshabilitada

        if usuario is None:
            usuario = Usuario(email=obj.email)
        usuario.nombre = obj.nombre
        usuario.password_hash = obj.password_hash
        usuario.is_registered = True
        # Versión y fecha de lo que aceptó al pedir el registro (puede no ser la vigente si cambió desde entonces)
        usuario.tyc_version_aceptada = obj.tyc_version or None
        usuario.tyc_aceptado_en = obj.aceptado_en
        usuario.privacidad_version_aceptada = obj.privacidad_version or None
        usuario.privacidad_aceptada_en = obj.aceptado_en
        usuario.save()

        TokenEmail.objects.filter(tipo=Tipo.REGISTRO, email=obj.email).delete()
        return usuario


# ============================================================================
# Recuperar y cambiar contraseña
# ============================================================================
def solicitar_recuperacion(email):
    """Manda el enlace si el email es de una cuenta registrada y activa. No informa si existe o no."""
    usuario = Usuario.objects.filter(email=email, is_registered=True, is_active=True).first()
    if usuario is None or _token_reciente(Tipo.RECUPERACION, email):
        return
    token = _crear_token(Tipo.RECUPERACION, email, usuario=usuario)
    _mandar(
        email,
        'Restablecé tu contraseña de F5Club',
        {},
        'recuperar_password',
        'restablecer-password',
        token,
    )


def restablecer_password(token, password):
    """Cambia la clave con el enlace del email y cierra todas las sesiones abiertas. True si salió bien."""
    with transaction.atomic():
        obj = _consumir(token, Tipo.RECUPERACION)
        usuario = obj.usuario if obj else None
        if usuario is None or not (usuario.is_registered and usuario.is_active):
            return False

        usuario.password_hash = make_password(password)
        usuario.sesion_version += 1
        usuario.save(update_fields=['password_hash', 'sesion_version', 'updated_at'])
        TokenEmail.objects.filter(usuario=usuario).delete()
        return True


def cambiar_password(usuario, actual, nueva):
    """Cambia la clave desde la cuenta. Cierra las demás sesiones: el llamador debe emitir tokens nuevos."""
    if not check_password(actual, usuario.password_hash):
        return False
    usuario.password_hash = make_password(nueva)
    usuario.sesion_version += 1
    usuario.save(update_fields=['password_hash', 'sesion_version', 'updated_at'])
    return True


# ============================================================================
# Baja de cuenta con anonimización
# ============================================================================
def eliminar_cuenta(usuario):
    """
    Anonimiza la cuenta. La fila no se borra para no romper el historial de otros jugadores
    (resultados, estadísticas, participaciones pasadas), que pasa a mostrar "Usuario eliminado".

    - Partidos futuros que organiza: se cancelan y se avisa a los participantes.
    - Todas sus invitaciones se cierran (también las de series semanales).
    - Participaciones en partidos futuros ajenos: se liberan y se promueve la lista de espera.
    - Se borran sus notificaciones y las que mencionan su nombre; sus tokens de email.
    - Las canchas que creó quedan sin autor.
    - Nombre, email y clave se reemplazan, y la cuenta queda inactiva y sin sesiones válidas.
    """
    ahora = timezone.now()
    nombre_original = usuario.nombre

    with transaction.atomic():
        for partido in Partido.objects.filter(
            organizador=usuario, estado=Partido.Estado.PROGRAMADO, fecha_hora__gt=ahora
        ):
            partido.estado = Partido.Estado.CANCELADO
            partido.save(update_fields=['estado', 'updated_at'])
            notificar_participantes(
                partido,
                tipo=Notificacion.Tipo.PARTIDO_CANCELADO,
                mensaje=(
                    f"El partido del {fecha_local(partido.fecha_hora)} fue cancelado: "
                    "el organizador eliminó su cuenta"
                ),
                excluir_usuario=usuario,
            )
        Invitacion.objects.filter(partido__organizador=usuario).update(estado='cancelada')

        # Avisos a otros jugadores que nombraban a este usuario ("Se unió un nuevo participante...").
        # Va ANTES de liberar sus participaciones: se buscan por los partidos en los que participa.
        Notificacion.objects.filter(
            tipo=Notificacion.Tipo.PARTICIPANTE_NUEVO,
            partido__participaciones__usuario=usuario,
            mensaje__contains=nombre_original,
        ).delete()

        futuras = list(
            ParticipacionPartido.objects
            .filter(usuario=usuario, partido__estado=Partido.Estado.PROGRAMADO, partido__fecha_hora__gt=ahora)
            .exclude(partido__organizador=usuario)
            .select_related('partido')
        )
        for participacion in futuras:
            participacion.delete()
        for partido in {p.partido_id: p.partido for p in futuras}.values():
            promover_lista_espera(partido)

        Notificacion.objects.filter(usuario=usuario).delete()
        TokenEmail.objects.filter(usuario=usuario).delete()
        TokenEmail.objects.filter(email=usuario.email).delete()
        Cancha.objects.filter(creado_por=usuario).update(creado_por=None)

        usuario.nombre = NOMBRE_ELIMINADO
        usuario.email = f'eliminado-{usuario.id}@anonimo.invalid'
        usuario.password_hash = None
        usuario.is_registered = False
        usuario.is_active = False
        usuario.sesion_version += 1
        usuario.eliminado_en = ahora
        usuario.save()
