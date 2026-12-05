from django.core.management.base import BaseCommand

from api.models import Partido
from api.services.rotacion import rotar_vencidas


class Command(BaseCommand):
    help = 'Genera la próxima instancia de los partidos semanales ya jugados (idempotente).'

    def handle(self, *args, **options):
        nuevos = rotar_vencidas(Partido.objects.all())
        self.stdout.write(self.style.SUCCESS(f'Instancias creadas: {len(nuevos)}'))