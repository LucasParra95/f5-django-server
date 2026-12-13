from datetime import timedelta

from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from api.models import Cancha, Localidad

from .helpers import crear_usuario


def crear_cancha(nombre, destacada_hasta=None, localidad='Bariloche', pais='AR'):
    return Cancha.objects.create(
        nombre=nombre, direccion='Calle 1', pais=pais, localidad=localidad,
        destacada_hasta=destacada_hasta,
    )


def en(dias):
    return timezone.now() + timedelta(days=dias)


class DestacadaModeloTests(TestCase):
    def test_destacada_solo_con_fecha_futura(self):
        self.assertTrue(crear_cancha('A', en(1)).destacada)
        self.assertFalse(crear_cancha('B', en(-1)).destacada)
        self.assertFalse(crear_cancha('C').destacada)


class ListadoDestacadasTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()
        self.url = reverse('cancha-list')
        crear_cancha('A Normal')
        crear_cancha('B Normal')
        crear_cancha('Y Vencida', en(-3))
        crear_cancha('Z Destacada', en(10))

    def nombres(self, **params):
        r = self.client.get(self.url, params)
        self.assertEqual(r.status_code, 200)
        return [c['nombre'] for c in r.data['results']]

    def test_las_destacadas_vigentes_van_primero(self):
        self.assertEqual(
            self.nombres(), ['Z Destacada', 'A Normal', 'B Normal', 'Y Vencida']
        )

    def test_tambien_dentro_del_filtro_por_localidad(self):
        loc = Localidad.objects.create(nombre='Bariloche', pais='AR')

        self.assertEqual(self.nombres(localidad=loc.id)[0], 'Z Destacada')

    def test_tambien_en_las_busquedas(self):
        self.assertEqual(self.nombres(search='bariloche')[0], 'Z Destacada')

    def test_si_la_vigencia_vence_deja_de_ir_primero(self):
        Cancha.objects.filter(nombre='Z Destacada').update(destacada_hasta=en(-1))

        self.assertEqual(self.nombres(), ['A Normal', 'B Normal', 'Y Vencida', 'Z Destacada'])


class SerializadorDestacadaTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()

    def test_expone_el_booleano_pero_no_la_fecha(self):
        crear_cancha('A', en(5))
        crear_cancha('B')

        r = self.client.get(reverse('cancha-list'))

        por_nombre = {c['nombre']: c for c in r.data['results']}
        self.assertTrue(por_nombre['A']['destacada'])
        self.assertFalse(por_nombre['B']['destacada'])
        for cancha in por_nombre.values():
            self.assertNotIn('destacada_hasta', cancha)

    def test_un_usuario_no_puede_destacar_su_propia_cancha(self):
        self.client.force_authenticate(user=crear_usuario())

        r = self.client.post(
            reverse('cancha-list'),
            {
                'nombre': 'Mia', 'direccion': 'Calle 1', 'localidad': 'X', 'pais': 'AR',
                'destacada_hasta': en(365).isoformat(), 'destacada': True,
            },
            format='json',
        )

        self.assertEqual(r.status_code, 201)
        self.assertFalse(r.data['destacada'])
        self.assertIsNone(Cancha.objects.get(pk=r.data['id']).destacada_hasta)