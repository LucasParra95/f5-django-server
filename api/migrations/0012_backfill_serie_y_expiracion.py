import uuid

from django.db import migrations


def backfill(apps, schema_editor):
    Partido = apps.get_model('api', 'Partido')
    Invitacion = apps.get_model('api', 'Invitacion')

    # Cada semanal existente pasa a ser su propia serie
    for partido in Partido.objects.filter(periodicidad='semanal', serie__isnull=True):
        partido.serie = uuid.uuid4()
        partido.save(update_fields=['serie'])

    # La invitación de un partido único vence cuando empieza el partido
    pendientes = Invitacion.objects.filter(
        partido__periodicidad='unico', fecha_expiracion__isnull=True
    ).select_related('partido')
    for invitacion in pendientes:
        invitacion.fecha_expiracion = invitacion.partido.fecha_hora
        invitacion.save(update_fields=['fecha_expiracion'])


class Migration(migrations.Migration):

    dependencies = [
        ('api', '0011_partido_serie'),
    ]

    operations = [
        migrations.RunPython(backfill, migrations.RunPython.noop),
    ]