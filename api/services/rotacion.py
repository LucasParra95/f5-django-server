import uuid
from datetime import timedelta

from django.db import transaction
from django.db.models import Exists, OuterRef
from django.utils import timezone

from api.models import Invitacion, ParticipacionPartido, Partido


def asegurar_serie(partido):
    """Los semanales creados antes de la Etapa 2 no tienen serie: se les asigna una."""
    if partido.serie is None:
        partido.serie = uuid.uuid4()
        partido.save(update_fields=['serie'])
    return partido.serie


def es_vigente(partido):
    """True si es la última instancia de su serie (la que tiene la invitación). Solo semanales."""
    asegurar_serie(partido)
    return not Partido.objects.filter(serie=partido.serie, fecha_hora__gt=partido.fecha_hora).exists()


def _proxima_fecha(fecha, ahora):
    """La misma fecha en una semana futura: salta las semanas en las que nadie abrió el link."""
    semanas = max(1, (ahora - fecha).days // 7 + 1)
    return fecha + timedelta(weeks=semanas)


def crear_siguiente_instancia(partido):
    """
    Crea la próxima instancia de un partido semanal y le pasa la invitación (mismo link).
    Copia cancha, cupo, equipos definidos y TODAS las participaciones (con su estado y equipo,
    incluidos en espera y baneados). Hay que llamarla con el partido bloqueado, dentro de una
    transacción y con el partido semanal.
    """
    nuevo = Partido(
        organizador_id=partido.organizador_id,
        cancha_id=partido.cancha_id,
        fecha_hora=_proxima_fecha(partido.fecha_hora, timezone.now()),
        cupo_total=partido.cupo_total,
        periodicidad=partido.periodicidad,
        equipos_definidos=partido.equipos_definidos,
        serie=partido.serie,
        cantidad_equipos=partido.cantidad_equipos,
        nombre_equipo_a=partido.nombre_equipo_a,
        nombre_equipo_b=partido.nombre_equipo_b,
    )
    nuevo._sin_invitacion = True  # hereda la invitación de la instancia anterior
    nuevo.save()

    # Uno por uno (no bulk) para conservar el orden de llegada de la lista de espera
    for p in partido.participaciones.order_by('created_at'):
        ParticipacionPartido.objects.create(
            partido=nuevo, usuario_id=p.usuario_id, estado=p.estado, equipo_asignado=p.equipo_asignado,
        )

    Invitacion.objects.filter(partido=partido).update(partido=nuevo)
    return nuevo


def rotar_si_corresponde(partido_id):
    """
    Si el partido es un semanal programado, ya jugado y sin instancia posterior, crea la
    siguiente y la devuelve; si no, devuelve None. Es idempotente (el partido se bloquea y
    se reverifica), así que puede llamarse desde varios lugares a la vez.
    """
    with transaction.atomic():
        partido = Partido.objects.select_for_update().get(pk=partido_id)
        if (
            partido.periodicidad != 'semanal'
            or partido.estado != Partido.Estado.PROGRAMADO
            or partido.fecha_hora > timezone.now()
        ):
            return None
        if not Invitacion.objects.filter(partido=partido, estado='activa').exists():
            return None  # serie dada de baja (p. ej. su organizador eliminó la cuenta)
        if not es_vigente(partido):
            return None
        return crear_siguiente_instancia(partido)


def rotar_vencidas(queryset):
    """Rota los semanales ya jugados del queryset que aún no tienen instancia posterior."""
    posteriores = Partido.objects.filter(serie=OuterRef('serie'), fecha_hora__gt=OuterRef('fecha_hora'))
    ids = list(
        queryset.filter(
            periodicidad='semanal',
            estado=Partido.Estado.PROGRAMADO,
            fecha_hora__lte=timezone.now(),
        )
        .annotate(tiene_siguiente=Exists(posteriores))
        .filter(tiene_siguiente=False)
        .values_list('id', flat=True)
    )
    nuevos = [rotar_si_corresponde(partido_id) for partido_id in ids]
    return [n for n in nuevos if n]