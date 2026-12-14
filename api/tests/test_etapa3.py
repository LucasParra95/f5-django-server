import json
import os
import tempfile
from decimal import Decimal
from io import StringIO

from django.core.cache import cache
from django.core.management import call_command
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from api.management.commands.importar_localidades import convertir_georef
from api.models import Cancha, Localidad
from api.texto import normalizar

from .helpers import crear_usuario


def crear_localidad(nombre='San Carlos de Bariloche', pais='AR', provincia='Río Negro', **extra):
    return Localidad.objects.create(
        nombre=nombre, pais=pais, division_administrativa_1=provincia, **extra
    )


def crear_cancha(nombre='Cancha', pais='AR', localidad='Bariloche', provincia='', **extra):
    return Cancha.objects.create(
        nombre=nombre, direccion='Calle 1', pais=pais, localidad=localidad, provincia=provincia, **extra
    )


class NormalizarTests(TestCase):
    def test_normaliza(self):
        self.assertEqual(normalizar('  Río  NEGRO '), 'rio negro')
        self.assertEqual(normalizar('San Carlos de BARILOCHE'), 'san carlos de bariloche')
        self.assertEqual(normalizar(None), '')


class LocalidadModelTests(TestCase):
    def test_calcula_nombre_busqueda_y_pais_en_mayusculas(self):
        loc = crear_localidad(nombre='Río Cuarto', pais='ar')

        self.assertEqual(loc.nombre_busqueda, 'rio cuarto')
        self.assertEqual(loc.pais, 'AR')

    def test_fuente_y_codigo_externo_son_unicos_por_pais(self):
        crear_localidad(fuente='georef', codigo_externo='1')

        with self.assertRaises(IntegrityError), transaction.atomic():
            crear_localidad(nombre='Otra', fuente='georef', codigo_externo='1')

        crear_localidad(nombre='Otra', pais='UY', fuente='georef', codigo_externo='1')  # otro país

    def test_las_manuales_sin_codigo_pueden_repetirse(self):
        crear_localidad(nombre='A')
        crear_localidad(nombre='B')

    def test_coordenadas_en_par_y_en_rango(self):
        casos = [
            {'latitud': Decimal('1')},
            {'longitud': Decimal('1')},
            {'latitud': Decimal('91'), 'longitud': Decimal('0')},
            {'latitud': Decimal('0'), 'longitud': Decimal('181')},
        ]
        for datos in casos:
            with self.subTest(datos=datos):
                with self.assertRaises(IntegrityError), transaction.atomic():
                    crear_localidad(nombre='X', **datos)

        crear_localidad(nombre='Ok', latitud=Decimal('-41.1'), longitud=Decimal('-71.3'))


class CanchaModelTests(TestCase):
    def test_con_localidad_ref_copia_los_datos_del_catalogo(self):
        loc = crear_localidad()

        cancha = crear_cancha(pais='UY', localidad='lo que sea', localidad_ref=loc)

        self.assertEqual(
            (cancha.localidad, cancha.provincia, cancha.pais),
            ('San Carlos de Bariloche', 'Río Negro', 'AR'),
        )
        self.assertEqual(cancha.localidad_clave, 'san carlos de bariloche')

    def test_texto_libre_calcula_la_clave_y_el_pais(self):
        cancha = crear_cancha(pais='uy', localidad='  Montevideo ')

        self.assertEqual(cancha.pais, 'UY')
        self.assertEqual(cancha.localidad_clave, 'montevideo')

    def test_coordenadas_en_par(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            crear_cancha(latitud=Decimal('10'))

    def test_los_campos_derivados_se_guardan_con_update_fields(self):
        loc = crear_localidad()
        cancha = crear_cancha(localidad='Neuquén')

        cancha.localidad_ref = loc
        cancha.save(update_fields=['localidad_ref'])

        cancha.refresh_from_db()
        self.assertEqual(
            (cancha.localidad, cancha.provincia, cancha.localidad_clave),
            ('San Carlos de Bariloche', 'Río Negro', 'san carlos de bariloche'),
        )


class CanchaApiTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()
        self.client.force_authenticate(user=crear_usuario())
        self.url = reverse('cancha-list')

    def crear(self, **cambios):
        datos = {'nombre': 'Cancha Nueva', 'direccion': 'Calle 1'}
        datos.update(cambios)
        return self.client.post(self.url, datos, format='json')

    def test_con_localidad_del_catalogo(self):
        loc = crear_localidad()

        r = self.crear(localidad_ref=loc.id)

        self.assertEqual(r.status_code, 201)
        self.assertEqual(r.data['localidad_ref'], loc.id)
        self.assertEqual((r.data['localidad'], r.data['provincia'], r.data['pais']), ('San Carlos de Bariloche', 'Río Negro', 'AR'))

    def test_el_pais_enviado_debe_coincidir_con_el_de_la_localidad(self):
        loc = crear_localidad()

        self.assertEqual(self.crear(localidad_ref=loc.id, pais='UY').status_code, 400)
        self.assertEqual(self.crear(localidad_ref=loc.id, pais='ar').status_code, 201)

    def test_texto_libre_sin_crear_localidades(self):
        r = self.crear(localidad='Montevideo', pais='uy')

        self.assertEqual(r.status_code, 201)
        self.assertIsNone(r.data['localidad_ref'])
        self.assertEqual(r.data['pais'], 'UY')
        self.assertEqual(r.data['provincia'], '')
        self.assertFalse(Localidad.objects.exists())

    def test_sin_ref_exige_pais_y_localidad(self):
        self.assertEqual(self.crear(localidad='Montevideo').status_code, 400)
        self.assertEqual(self.crear(pais='UY').status_code, 400)
        self.assertEqual(self.crear(pais='UY', localidad='   ').status_code, 400)

    def test_pais_invalido(self):
        for pais in ('URU', 'U', '12', ''):
            with self.subTest(pais=pais):
                self.assertEqual(self.crear(localidad='X', pais=pais).status_code, 400)

    def test_localidad_inexistente_devuelve_400(self):
        self.assertEqual(self.crear(localidad_ref=999999).status_code, 400)

    def test_coordenadas_en_par(self):
        self.assertEqual(self.crear(localidad='X', pais='AR', latitud='-41.1').status_code, 400)
        r = self.crear(localidad='X', pais='AR', latitud='-41.1', longitud='-71.3')
        self.assertEqual(r.status_code, 201)

    def test_anonimo_no_puede_crear(self):
        self.client.force_authenticate(user=None)

        self.assertIn(self.crear(localidad='X', pais='AR').status_code, (401, 403))


class FiltroCanchasTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()
        self.url = reverse('cancha-list')
        self.bariloche = crear_localidad()
        self.con_ref = crear_cancha('Con ref', localidad_ref=self.bariloche)
        self.texto_libre = crear_cancha('Texto libre', localidad='san carlos de BARILOCHE')
        self.otra_ciudad = crear_cancha('Otra ciudad', localidad='Neuquén')
        self.otro_pais = crear_cancha('Otro país', pais='UY', localidad='San Carlos de Bariloche')

    def ids(self, **params):
        r = self.client.get(self.url, params)
        self.assertEqual(r.status_code, 200)
        return {c['id'] for c in r.data['results']}

    def test_sin_filtros_lista_todas(self):
        self.assertEqual(len(self.ids()), 4)

    def test_por_localidad_incluye_las_de_texto_libre_del_mismo_pais(self):
        self.assertEqual(
            self.ids(localidad=self.bariloche.id), {self.con_ref.id, self.texto_libre.id}
        )

    def test_localidad_inexistente_o_invalida_devuelve_vacio(self):
        self.assertEqual(self.ids(localidad=999999), set())
        self.assertEqual(self.ids(localidad='abc'), set())

    def test_por_pais(self):
        self.assertEqual(self.ids(pais='uy'), {self.otro_pais.id})

    def test_busqueda_sin_tildes_en_la_localidad(self):
        self.assertEqual(self.ids(search='neuquen'), {self.otra_ciudad.id})

    def test_busqueda_por_nombre(self):
        self.assertEqual(self.ids(search='otro pa'), {self.otro_pais.id})

    def test_las_inactivas_no_aparecen(self):
        Cancha.objects.filter(pk=self.con_ref.pk).update(activa=False)

        self.assertNotIn(self.con_ref.id, self.ids())


class LocalidadApiTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()
        self.url = reverse('localidad-list')
        crear_localidad('Río Cuarto', provincia='Córdoba')
        crear_localidad('Villa del Río', provincia='Córdoba')
        crear_localidad('Montevideo', pais='UY', provincia='Montevideo')

    def nombres(self, **params):
        r = self.client.get(self.url, params)
        self.assertEqual(r.status_code, 200)
        return [loc['nombre'] for loc in r.data['results']]

    def test_busqueda_sin_tildes_y_prefijo_primero(self):
        self.assertEqual(self.nombres(search='rio'), ['Río Cuarto', 'Villa del Río'])

    def test_filtra_por_pais(self):
        self.assertEqual(self.nombres(pais='uy'), ['Montevideo'])

    def test_es_publico_y_solo_lectura(self):
        self.assertEqual(self.client.post(self.url, {'nombre': 'X'}, format='json').status_code in (401, 403, 405), True)


class ImportadorTests(TestCase):
    ITEM = {
        'id': '04014010000',
        'nombre': 'Río Cuarto',
        'centroide': {'lat': -33.1301, 'lon': -64.349},
        'provincia': {'id': '14', 'nombre': 'Córdoba'},
        'departamento': {'id': '14091', 'nombre': 'Río Cuarto'},
    }

    def archivo(self, items):
        f = tempfile.NamedTemporaryFile('w', suffix='.json', delete=False, encoding='utf-8')
        json.dump({'localidades': items}, f)
        f.close()
        self.addCleanup(os.unlink, f.name)
        return f.name

    def test_convertir_georef(self):
        campos = convertir_georef(self.ITEM)

        self.assertEqual(campos['codigo_externo'], '04014010000')
        self.assertEqual(campos['division_administrativa_1'], 'Córdoba')
        self.assertEqual(campos['division_administrativa_2'], 'Río Cuarto')
        self.assertEqual(campos['latitud'], Decimal('-33.130100'))

    def test_registros_incompletos(self):
        self.assertIsNone(convertir_georef({'nombre': 'Sin id'}))
        sin_coord = convertir_georef({'id': '1', 'nombre': 'X', 'centroide': {'lat': 1}})
        self.assertIsNone(sin_coord['latitud'])
        self.assertIsNone(sin_coord['longitud'])

    def test_importa_y_es_idempotente(self):
        ruta = self.archivo([self.ITEM, {'nombre': 'Sin id'}])

        call_command('importar_localidades', ruta, stdout=StringIO())
        modificado = dict(self.ITEM, nombre='Río Cuarto (actualizado)')
        call_command('importar_localidades', self.archivo([modificado]), stdout=StringIO())

        self.assertEqual(Localidad.objects.count(), 1)
        loc = Localidad.objects.get()
        self.assertEqual((loc.pais, loc.fuente, loc.codigo_externo), ('AR', 'georef', '04014010000'))
        self.assertEqual(loc.nombre, 'Río Cuarto (actualizado)')
        self.assertEqual(loc.nombre_busqueda, 'rio cuarto (actualizado)')