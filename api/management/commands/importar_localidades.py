import json
from decimal import Decimal
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from api.models import Localidad
from api.texto import normalizar

CAMPOS_ACTUALIZABLES = [
    'nombre', 'nombre_busqueda', 'division_administrativa_1', 'division_administrativa_2',
    'latitud', 'longitud',
]


def _coordenada(valor):
    if valor is None:
        return None
    return Decimal(str(valor)).quantize(Decimal('0.000001'))


def convertir_georef(item):
    """
    Pasa un registro de Georef (/localidades) a los campos de Localidad.
    Devuelve None si no tiene id o nombre. Forma esperada del registro:
    {id, nombre, centroide: {lat, lon}, provincia: {nombre}, departamento: {nombre}}
    """
    codigo = str(item.get('id') or '').strip()
    nombre = (item.get('nombre') or '').strip()
    if not codigo or not nombre:
        return None

    centro = item.get('centroide') or {}
    latitud, longitud = _coordenada(centro.get('lat')), _coordenada(centro.get('lon'))
    if latitud is None or longitud is None:  # las coordenadas van siempre en par
        latitud = longitud = None

    return {
        'codigo_externo': codigo,
        'nombre': nombre,
        'division_administrativa_1': ((item.get('provincia') or {}).get('nombre') or '').strip(),
        'division_administrativa_2': ((item.get('departamento') or {}).get('nombre') or '').strip(),
        'latitud': latitud,
        'longitud': longitud,
    }


def _archivos(rutas):
    """Expande carpetas a sus .json (PowerShell no expande comodines como georef/*.json)."""
    for ruta in rutas:
        path = Path(ruta)
        if path.is_dir():
            encontrados = sorted(path.glob('*.json'))
            if not encontrados:
                raise CommandError(f'{ruta}: la carpeta no tiene archivos .json')
            yield from encontrados
        else:
            yield path


class Command(BaseCommand):
    help = (
        'Importa localidades desde JSON con el formato de Georef ({"localidades": [...]} o una lista). '
        'Acepta archivos o carpetas. Es idempotente y usa escrituras en lote.'
    )

    def add_arguments(self, parser):
        parser.add_argument('rutas', nargs='+', help='Archivo(s) .json o carpeta(s) con .json')
        parser.add_argument('--pais', default='AR', help='Código ISO alpha-2 (default AR)')
        parser.add_argument('--fuente', default='georef')

    def handle(self, *args, **opciones):
        pais = opciones['pais'].upper()
        fuente = opciones['fuente']
        omitidas = 0
        registros = {}  # código externo -> campos (si se repite, gana el último)

        for path in _archivos(opciones['rutas']):
            try:
                datos = json.loads(path.read_text(encoding='utf-8'))
            except (OSError, ValueError) as e:
                raise CommandError(f'No se pudo leer {path}: {e}')

            items = datos.get('localidades') if isinstance(datos, dict) else datos
            if not isinstance(items, list):
                raise CommandError(f'{path}: se esperaba una lista o la clave "localidades"')

            for item in items:
                if item.get('categoria') == 'Entidad':
                    omitidas += 1
                    continue

                campos = convertir_georef(item)
                if campos is None:
                    omitidas += 1
                    continue
                registros[campos.pop('codigo_externo')] = campos

        # Una sola lectura de lo existente; las escrituras van en lote (no pasan por Localidad.save)
        existentes = {
            loc.codigo_externo: loc
            for loc in Localidad.objects.filter(pais=pais, fuente=fuente).exclude(codigo_externo='')
        }
        nuevas, a_actualizar = [], []

        for codigo, campos in registros.items():
            campos = {**campos, 'nombre_busqueda': normalizar(campos['nombre'])}
            loc = existentes.get(codigo)
            if loc is None:
                nuevas.append(Localidad(pais=pais, fuente=fuente, codigo_externo=codigo, **campos))
                continue
            cambios = {k: v for k, v in campos.items() if getattr(loc, k) != v}
            if cambios:
                for k, v in cambios.items():
                    setattr(loc, k, v)
                a_actualizar.append(loc)

        with transaction.atomic():
            Localidad.objects.bulk_create(nuevas, batch_size=500)
            Localidad.objects.bulk_update(a_actualizar, CAMPOS_ACTUALIZABLES, batch_size=500)

        sin_cambios = len(registros) - len(nuevas) - len(a_actualizar)
        self.stdout.write(self.style.SUCCESS(
            f'Localidades: {len(nuevas)} creadas, {len(a_actualizar)} actualizadas, '
            f'{sin_cambios} sin cambios, {omitidas} omitidas'
        ))