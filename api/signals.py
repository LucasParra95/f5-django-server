from django.db.models.signals import post_save
from django.dispatch import receiver
from api.models import Partido, Invitacion


@receiver(post_save, sender=Partido)
def crear_invitacion_partido(sender, instance, created, **kwargs):
    """
    Crea la invitación al crear un Partido.
    - Único: vence cuando empieza el partido.
    - Semanal: no vence; la rotación se la pasa a cada nueva instancia (mismo link).
    Las instancias generadas por la rotación marcan `_sin_invitacion` porque heredan la existente.
    """
    if not created or getattr(instance, '_sin_invitacion', False):
        return
    Invitacion.objects.create(
        partido=instance,
        fecha_expiracion=instance.fecha_hora if instance.periodicidad == 'unico' else None,
    )