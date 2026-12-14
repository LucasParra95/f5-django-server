"""
Descarga las localidades de Georef por páginas, con reintentos, y se puede reanudar:
cada página queda en georef/localidades_<inicio>.json y las ya descargadas se saltean.

Uso (desde server-django/):  python scripts/descargar_georef.py
Después:                      python manage.py importar_localidades georef
"""
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

URL = 'https://apis.datos.gob.ar/georef/api/v2.0/localidades'
TAMANIO = 5000
DESTINO = Path('georef')
INTENTOS = 5


def pedir(inicio):
    url = f'{URL}?max={TAMANIO}&inicio={inicio}'
    for intento in range(1, INTENTOS + 1):
        try:
            with urllib.request.urlopen(url, timeout=120) as respuesta:
                return json.load(respuesta)
        except (urllib.error.URLError, TimeoutError, ValueError) as error:
            espera = 2 ** intento
            print(f'  intento {intento}/{INTENTOS} falló ({error}); reintento en {espera}s')
            time.sleep(espera)
    sys.exit(f'No se pudo descargar la página que empieza en {inicio}. Volvé a correr el script: retoma desde ahí.')


def main():
    DESTINO.mkdir(exist_ok=True)
    inicio = 0
    while True:
        archivo = DESTINO / f'localidades_{inicio:06d}.json'
        if archivo.exists():
            datos = json.loads(archivo.read_text(encoding='utf-8'))
            origen = 'ya descargada'
        else:
            datos = pedir(inicio)
            archivo.write_text(json.dumps(datos, ensure_ascii=False), encoding='utf-8')
            origen = 'descargada'

        items = datos.get('localidades', [])
        total = datos.get('total')
        print(f'inicio={inicio}: {len(items)} registros ({origen}); total informado: {total}')

        inicio += len(items)
        if not items or len(items) < TAMANIO or (total is not None and inicio >= total):
            break

    print(f'Listo: {inicio} registros en {DESTINO}/')


if __name__ == '__main__':
    main()
