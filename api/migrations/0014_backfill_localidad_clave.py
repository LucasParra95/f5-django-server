import unicodedata

from django.db import migrations


def _normalizar(texto):
    # Copia de api.texto.normalizar: una migración no debe depender del código que puede cambiar
    sin_tildes = ''.join(
        c for c in unicodedata.normalize('NFKD', texto or '') if not unicodedata.combining(c)
    )
    return ' '.join(sin_tildes.lower().split())


def backfill(apps, schema_editor):
    Cancha = apps.get_model('api', 'Cancha')
    for cancha in Cancha.objects.all():
        cancha.localidad_clave = _normalizar(cancha.localidad)
        cancha.save(update_fields=['localidad_clave'])


class Migration(migrations.Migration):

    dependencies = [
        ('api', '0013_cancha_latitud_cancha_localidad_clave_and_more'),
    ]

    operations = [
        migrations.RunPython(backfill, migrations.RunPython.noop),
    ]