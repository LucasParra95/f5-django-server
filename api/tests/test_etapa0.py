from datetime import timedelta

from django.contrib.auth.hashers import make_password
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken

from api.models import Cancha, Notificacion, Resultado, Usuario

from .helpers import anotar, crear_partido, crear_usuario, aceptacion_legal


def token_de(usuario, vencido=False):
    token = AccessToken()
    token['user_id'] = usuario.id
    if vencido:
        token.set_exp(lifetime=-timedelta(hours=1))
    return str(token)


# ---------------------------------------------------------------- autenticación
class AutenticacionTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()

    def bearer(self, token):
        self.client.credentials(HTTP_AUTHORIZATION=f'Bearer {token}')

    def test_usuario_inactivo_con_token_valido_recibe_401(self):
        usuario = crear_usuario()
        usuario.is_active = False
        usuario.save()
        self.bearer(token_de(usuario))

        self.assertEqual(self.client.get(reverse('usuario-me')).status_code, 401)

    def test_usuario_inactivo_no_puede_iniciar_sesion(self):
        Usuario.objects.create(
            nombre='Ana', email='ana@test.com', is_registered=True,
            is_active=False, password_hash=make_password('secreto123'),
        )

        r = self.client.post(
            '/api/token/', {'email': 'ana@test.com', 'password': 'secreto123'}, format='json'
        )

        self.assertEqual(r.status_code, 400)

    def test_token_vencido_en_endpoint_protegido_sigue_dando_401(self):
        # El frontend depende de este 401 para refrescar el token
        self.bearer(token_de(crear_usuario(), vencido=True))

        self.assertEqual(self.client.get(reverse('usuario-me')).status_code, 401)

    def test_token_vencido_no_rompe_la_pagina_de_invitacion(self):
        partido = crear_partido(crear_usuario())
        self.bearer(token_de(crear_usuario(), vencido=True))

        r = self.client.get(
            reverse('invitacion-por-codigo', kwargs={'codigo': partido.invitacion.codigo_unico})
        )

        self.assertEqual(r.status_code, 200)

    def test_token_vencido_permite_aceptar_invitacion_como_invitado(self):
        partido = crear_partido(crear_usuario())
        self.bearer(token_de(crear_usuario(), vencido=True))

        r = self.client.post(
            reverse('aceptar-invitacion', kwargs={'partido_id': partido.id}),
            {'codigo_unico': partido.invitacion.codigo_unico, 'nombre': 'Juan', 'email': 'juan@test.com', **aceptacion_legal()},
            format='json',
        )

        self.assertEqual(r.status_code, 201)


# ---------------------------------------------------------------- crear partido
class CrearPartidoTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()
        self.organizador = crear_usuario(nombre='Organizador')
        self.cancha = Cancha.objects.create(
            nombre='Cancha Test', direccion='Calle 123', localidad='Bariloche', provincia='Río Negro'
        )
        self.client.force_authenticate(user=self.organizador)

    def crear(self, **cambios):
        datos = {
            'cancha': self.cancha.id,
            'fecha_hora': (timezone.now() + timedelta(days=2)).isoformat(),
            'cupo_total': 10,
            'periodicidad': 'unico',
        }
        datos.update(cambios)
        return self.client.post(reverse('partido-list'), datos, format='json')

    def test_la_respuesta_trae_id_organizador_e_invitacion(self):
        r = self.crear()

        self.assertEqual(r.status_code, 201)
        self.assertIn('id', r.data)
        self.assertEqual(r.data['organizador'], self.organizador.id)
        self.assertEqual(r.data['cancha_nombre'], 'Cancha Test')
        self.assertTrue(r.data['invitacion']['codigo_unico'])

    def test_fecha_pasada_devuelve_400(self):
        r = self.crear(fecha_hora=(timezone.now() - timedelta(hours=1)).isoformat())

        self.assertEqual(r.status_code, 400)
        self.assertIn('fecha_hora', r.data)

    def test_cupo_fuera_de_rango_devuelve_400(self):
        for cupo in (3, 41, 0, -5):
            with self.subTest(cupo=cupo):
                r = self.crear(cupo_total=cupo)
                self.assertEqual(r.status_code, 400)
                self.assertIn('cupo_total', r.data)

    def test_cupos_limite_son_validos(self):
        for cupo in (4, 22):
            with self.subTest(cupo=cupo):
                self.assertEqual(self.crear(cupo_total=cupo).status_code, 201)

    def test_cancha_inactiva_devuelve_400(self):
        self.cancha.activa = False
        self.cancha.save()

        self.assertEqual(self.crear().status_code, 400)

    def test_fantasma_y_anonimo_no_pueden_crear(self):
        self.client.force_authenticate(user=crear_usuario(registrado=False))
        self.assertIn(self.crear().status_code, (401, 403))

        self.client.force_authenticate(user=None)
        self.assertIn(self.crear().status_code, (401, 403))


# ---------------------------------------------------------------- aceptar invitación
class AceptarInvitacionEtapa0Tests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()
        self.organizador = crear_usuario(nombre='Organizador')

    def aceptar(self, partido, **datos):
        datos.setdefault('codigo_unico', partido.invitacion.codigo_unico)
        for campo, valor in aceptacion_legal().items():
            datos.setdefault(campo, valor)
        return self.client.post(
            reverse('aceptar-invitacion', kwargs={'partido_id': partido.id}), datos, format='json'
        )

    def test_sin_cupo_no_deja_un_fantasma_huerfano(self):
        partido = crear_partido(self.organizador, cupo_total=4)
        for equipo in ('A', 'A', 'B', 'B'):
            anotar(partido, crear_usuario(), equipo)

        for _ in range(4):  # la lista de espera admite tantos jugadores como el cupo
            anotar(partido, crear_usuario(), 'A', estado='en_espera')
            
        r = self.aceptar(partido, nombre='Juan', email='juan@test.com', equipo='A')

        self.assertEqual(r.status_code, 400)
        self.assertFalse(Usuario.objects.filter(email='juan@test.com').exists())

    def test_equipo_invalido_no_crea_al_fantasma(self):
        partido = crear_partido(self.organizador)

        r = self.aceptar(partido, nombre='Juan', email='juan@test.com', equipo='C')

        self.assertEqual(r.status_code, 400)
        self.assertFalse(Usuario.objects.filter(email='juan@test.com').exists())

    def test_partido_unico_ya_jugado_devuelve_400(self):
        partido = crear_partido(self.organizador, dias=-1)

        r = self.aceptar(partido, nombre='Juan', email='juan@test.com')

        self.assertEqual(r.status_code, 400)
        self.assertFalse(Usuario.objects.filter(email='juan@test.com').exists())

    def test_partido_con_resultado_devuelve_400(self):
        partido = crear_partido(self.organizador)
        Resultado.objects.create(
            partido=partido, equipo_a_goles=0, equipo_b_goles=0, cargado_por=self.organizador
        )

        r = self.aceptar(partido, nombre='Juan', email='juan@test.com')

        self.assertEqual(r.status_code, 400)


# ---------------------------------------------------------------- crear resultado
class CrearResultadoPartidoIdTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()
        self.client.force_authenticate(user=crear_usuario())

    def test_partido_id_invalido_devuelve_400_y_no_500(self):
        for valor in ('abc', None, [], {}, ''):
            with self.subTest(valor=valor):
                r = self.client.post(
                    reverse('resultado-crear-resultado'),
                    {'partido_id': valor, 'equipo_a_goles': 1, 'equipo_b_goles': 0},
                    format='json',
                )
                self.assertEqual(r.status_code, 400)

    def test_partido_inexistente_sigue_dando_404(self):
        r = self.client.post(
            reverse('resultado-crear-resultado'),
            {'partido_id': 999999, 'equipo_a_goles': 1, 'equipo_b_goles': 0},
            format='json',
        )
        self.assertEqual(r.status_code, 404)


# ---------------------------------------------------------------- notificaciones
class NoLeidasTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()
        self.usuario = crear_usuario()
        self.partido = crear_partido(crear_usuario())

    def notificar(self, usuario, leida):
        return Notificacion.objects.create(
            usuario=usuario, partido=self.partido,
            tipo=Notificacion.Tipo.OTRO, mensaje='x', leida=leida,
        )

    def test_cuenta_solo_las_no_leidas_del_usuario(self):
        self.notificar(self.usuario, False)
        self.notificar(self.usuario, False)
        self.notificar(self.usuario, True)
        self.notificar(crear_usuario(), False)
        self.client.force_authenticate(user=self.usuario)

        r = self.client.get(reverse('notificacion-no-leidas'))

        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.data, {'count': 2})

    def test_cuenta_mas_de_una_pagina(self):
        for _ in range(25):  # PAGE_SIZE = 20
            self.notificar(self.usuario, False)
        self.client.force_authenticate(user=self.usuario)

        self.assertEqual(self.client.get(reverse('notificacion-no-leidas')).data['count'], 25)

    def test_anonimo_no_accede(self):
        self.assertIn(self.client.get(reverse('notificacion-no-leidas')).status_code, (401, 403))