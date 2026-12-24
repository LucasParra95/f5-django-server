from datetime import timedelta

from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from api.models import Cancha, Notificacion, ParticipacionPartido, Partido
from api.services.rotacion import rotar_si_corresponde

from .helpers import aceptacion_legal, anotar, crear_partido, crear_usuario


def premium(usuario, dias=30):
    usuario.premium_hasta = timezone.now() + timedelta(days=dias)
    usuario.save()
    return usuario


class Base(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()
        self.organizador = crear_usuario(nombre='Organizador')


# ---------------------------------------------------------------- premium
class PremiumModeloTests(TestCase):
    def test_es_premium_solo_con_fecha_futura(self):
        usuario = crear_usuario()
        self.assertFalse(usuario.es_premium)

        premium(usuario, dias=1)
        self.assertTrue(usuario.es_premium)

        premium(usuario, dias=-1)
        self.assertFalse(usuario.es_premium)

    def test_el_login_y_el_perfil_exponen_es_premium_pero_no_la_fecha(self):
        from django.contrib.auth.hashers import make_password
        from api.models import Usuario
        premium(Usuario.objects.create(
            nombre='Ana', email='ana@test.com', is_registered=True, password_hash=make_password('secreto123')
        ))
        client = APIClient()

        r = client.post('/api/token/', {'email': 'ana@test.com', 'password': 'secreto123'}, format='json')

        self.assertTrue(r.data['user']['es_premium'])
        self.assertNotIn('premium_hasta', r.data['user'])
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {r.data['access']}")
        perfil = client.get(reverse('usuario-me'))
        self.assertTrue(perfil.data['es_premium'])
        self.assertNotIn('premium_hasta', perfil.data)


# ---------------------------------------------------------------- crear partido
class CrearPartidoEquiposTests(Base):
    def setUp(self):
        super().setUp()
        self.cancha = Cancha.objects.create(
            nombre='Cancha Test', direccion='Calle 123', pais='AR', localidad='Bariloche'
        )

    def crear(self, usuario, **cambios):
        self.client.force_authenticate(user=usuario)
        datos = {
            'cancha': self.cancha.id,
            'fecha_hora': (timezone.now() + timedelta(days=2)).isoformat(),
            'cupo_total': 10,
            'periodicidad': 'unico',
        }
        datos.update(cambios)
        return self.client.post(reverse('partido-list'), datos, format='json')

    def test_por_defecto_son_dos_equipos_y_no_hace_falta_premium(self):
        r = self.crear(self.organizador)

        self.assertEqual(r.status_code, 201)
        self.assertEqual(r.data['cantidad_equipos'], 2)
        self.assertEqual(r.data['cupo_por_equipo'], 5)
        self.assertEqual((r.data['equipo_a_nombre'], r.data['equipo_b_nombre']), ('Equipo A', 'Equipo B'))
        self.assertFalse(Partido.objects.get(pk=r.data['id']).equipos_definidos)

    def test_un_equipo_exige_premium(self):
        r = self.crear(self.organizador, cantidad_equipos=1)

        self.assertEqual(r.status_code, 403)
        self.assertFalse(Partido.objects.exists())

    def test_un_equipo_con_premium(self):
        premium(self.organizador)

        r = self.crear(self.organizador, cantidad_equipos=1)

        self.assertEqual(r.status_code, 201)
        self.assertEqual(r.data['cantidad_equipos'], 1)
        self.assertEqual(r.data['cupo_por_equipo'], 10)
        self.assertEqual((r.data['equipo_a_nombre'], r.data['equipo_b_nombre']), ('Mi equipo', 'Rival'))
        self.assertTrue(Partido.objects.get(pk=r.data['id']).equipos_definidos)

    def test_premium_vencido_no_puede_crear_un_equipo(self):
        premium(self.organizador, dias=-1)

        self.assertEqual(self.crear(self.organizador, cantidad_equipos=1).status_code, 403)

    def test_cantidad_invalida(self):
        premium(self.organizador)
        for valor in (0, 3, 'x'):
            with self.subTest(valor=valor):
                self.assertEqual(self.crear(self.organizador, cantidad_equipos=valor).status_code, 400)


# ---------------------------------------------------------------- partido de un solo equipo
class UnEquipoTests(Base):
    def setUp(self):
        super().setUp()
        self.partido = crear_partido(self.organizador, cupo_total=4, cantidad_equipos=1)

    def aceptar(self, n, equipo='B'):
        return self.client.post(
            reverse('aceptar-invitacion', kwargs={'partido_id': self.partido.id}),
            {
                'codigo_unico': self.partido.invitacion.codigo_unico,
                'nombre': f'Jugador {n}', 'email': f'j{n}@test.com', 'equipo': equipo,
                **aceptacion_legal(),
            },
            format='json',
        )

    def participaciones(self):
        return ParticipacionPartido.objects.filter(partido=self.partido)

    def test_todos_quedan_en_el_equipo_a_y_el_cupo_es_el_total(self):
        for n in range(4):
            self.assertEqual(self.aceptar(n).status_code, 201)  # piden B: se ignora

        self.assertEqual(
            set(self.participaciones().values_list('estado', 'equipo_asignado')), {('activo', 'A')}
        )
        self.assertEqual(self.aceptar(5).status_code, 201)
        self.assertEqual(self.participaciones().get(usuario__email='j5@test.com').estado, 'en_espera')

    def test_no_se_definen_ni_se_cambian_equipos(self):
        jugador = crear_usuario()
        anotar(self.partido, jugador, 'A')
        self.client.force_authenticate(user=self.organizador)

        definir = self.client.post(
            reverse('partido-definir-equipos', kwargs={'pk': self.partido.pk}),
            {'equipos': {'A': [jugador.id], 'B': [crear_usuario().id]}}, format='json',
        )
        cambiar = self.client.post(
            reverse('partido-cambiar-equipo', kwargs={'pk': self.partido.pk}),
            {'usuario_id': jugador.id, 'nuevo_equipo': 'B'}, format='json',
        )

        self.assertEqual(definir.status_code, 400)
        self.assertEqual(cambiar.status_code, 400)

    def test_la_lista_de_espera_se_promueve_al_liberarse_un_lugar(self):
        activos = [crear_usuario() for _ in range(4)]
        for jugador in activos:
            anotar(self.partido, jugador, 'A')
        espera = crear_usuario()
        anotar(self.partido, espera, 'A', estado='en_espera')
        self.client.force_authenticate(user=self.organizador)

        r = self.client.post(
            reverse('partido-banear', kwargs={'pk': self.partido.pk}),
            {'usuario_id': activos[0].id}, format='json',
        )

        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.participaciones().get(usuario=espera).estado, 'activo')

    def test_el_cupo_se_edita_sobre_el_total(self):
        for _ in range(4):
            anotar(self.partido, crear_usuario(), 'A')
        self.client.force_authenticate(user=self.organizador)
        url = reverse('partido-detail', kwargs={'pk': self.partido.pk})

        self.assertEqual(self.client.patch(url, {'cupo_total': 4}, format='json').status_code, 200)
        self.assertEqual(self.client.patch(url, {'cupo_total': 6}, format='json').status_code, 200)

    def test_resultado_contra_un_rival_externo(self):
        partido = crear_partido(self.organizador, cupo_total=4, dias=-1, cantidad_equipos=1)
        jugador = crear_usuario()
        anotar(partido, jugador, 'A')
        self.client.force_authenticate(user=self.organizador)
        url = reverse('resultado-crear-resultado')

        # La suma de goles individuales no puede superar los del equipo propio
        excedido = self.client.post(url, {
            'partido_id': partido.id, 'equipo_a_goles': 3, 'equipo_b_goles': 2,
            'estadisticas': [{'usuario_id': jugador.id, 'goles': 4}],
        }, format='json')
        self.assertEqual(excedido.status_code, 400)

        r = self.client.post(url, {
            'partido_id': partido.id, 'equipo_a_goles': 3, 'equipo_b_goles': 2,
            'estadisticas': [{'usuario_id': jugador.id, 'goles': 2}],
        }, format='json')

        self.assertEqual(r.status_code, 201)
        self.assertEqual(r.data['equipo_ganador'], 'A')
        self.assertEqual(len(r.data['estadisticas']), 1)  # nada del rival

    def test_el_aviso_de_nuevo_participante_no_menciona_equipo(self):
        anotar(self.partido, self.organizador, 'A')

        self.aceptar(1)

        mensaje = Notificacion.objects.get(tipo=Notificacion.Tipo.PARTICIPANTE_NUEVO).mensaje
        self.assertIn('Jugador 1', mensaje)
        self.assertNotIn('Equipo', mensaje)


# ---------------------------------------------------------------- nombres de equipos
class NombresEquiposTests(Base):
    def setUp(self):
        super().setUp()
        premium(self.organizador)
        self.partido = crear_partido(self.organizador)

    def nombres(self, usuario, partido=None, **datos):
        partido = partido or self.partido
        self.client.force_authenticate(user=usuario)
        return self.client.post(
            reverse('partido-nombres-equipos', kwargs={'pk': partido.pk}), datos, format='json'
        )

    def test_el_organizador_premium_cambia_los_nombres(self):
        r = self.nombres(self.organizador, nombre_equipo_a='Los Pibes', nombre_equipo_b='Los Viejos')

        self.assertEqual(r.status_code, 200)
        self.assertEqual((r.data['equipo_a_nombre'], r.data['equipo_b_nombre']), ('Los Pibes', 'Los Viejos'))

    def test_se_puede_cambiar_uno_solo_y_se_normalizan_los_espacios(self):
        self.nombres(self.organizador, nombre_equipo_a='Los Pibes', nombre_equipo_b='Los Viejos')

        r = self.nombres(self.organizador, nombre_equipo_a='  Los   Pibes  FC ')

        self.assertEqual((r.data['equipo_a_nombre'], r.data['equipo_b_nombre']), ('Los Pibes FC', 'Los Viejos'))

    def test_sin_premium_no_puede_poner_nombres_pero_si_restablecerlos(self):
        self.nombres(self.organizador, nombre_equipo_a='Los Pibes')
        premium(self.organizador, dias=-1)

        self.assertEqual(self.nombres(self.organizador, nombre_equipo_a='Otro').status_code, 403)
        self.partido.refresh_from_db()
        self.assertEqual(self.partido.nombre_equipo_a, 'Los Pibes')  # se conserva, solo no se edita

        r = self.nombres(self.organizador, nombre_equipo_a='')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.data['equipo_a_nombre'], 'Equipo A')

    def test_solo_el_organizador(self):
        jugador = premium(crear_usuario())
        anotar(self.partido, jugador, 'A')

        self.assertEqual(self.nombres(jugador, nombre_equipo_a='X').status_code, 403)
        self.assertEqual(self.nombres(premium(crear_usuario()), nombre_equipo_a='X').status_code, 404)

    def test_validaciones(self):
        self.assertEqual(self.nombres(self.organizador).status_code, 400)
        self.assertEqual(self.nombres(self.organizador, nombre_equipo_a='x' * 41).status_code, 400)
        self.assertEqual(self.nombres(self.organizador, nombre_equipo_a=123).status_code, 400)

    def test_en_un_partido_de_un_equipo_los_nombres_son_el_propio_y_el_rival(self):
        partido = crear_partido(self.organizador, cantidad_equipos=1)

        r = self.nombres(self.organizador, partido, nombre_equipo_a='Los de siempre', nombre_equipo_b='Rival FC')

        self.assertEqual((r.data['equipo_a_nombre'], r.data['equipo_b_nombre']), ('Los de siempre', 'Rival FC'))


class NombresPorSerieTests(Base):
    def setUp(self):
        super().setUp()
        premium(self.organizador)
        self.viejo = crear_partido(self.organizador, dias=-1, periodicidad='semanal')
        self.nuevo = rotar_si_corresponde(self.viejo.id)

    def nombres(self, partido, **datos):
        self.client.force_authenticate(user=self.organizador)
        return self.client.post(
            reverse('partido-nombres-equipos', kwargs={'pk': partido.pk}), datos, format='json'
        )

    def test_editar_desde_la_vigente_no_toca_las_fechas_pasadas(self):
        self.nombres(self.nuevo, nombre_equipo_a='Los Pibes')

        self.viejo.refresh_from_db()
        self.nuevo.refresh_from_db()
        self.assertEqual(self.nuevo.nombre_equipo_a, 'Los Pibes')
        self.assertEqual(self.viejo.nombre_equipo_a, '')

    def test_editar_desde_una_fecha_aplica_a_ella_y_a_las_siguientes(self):
        self.nombres(self.viejo, nombre_equipo_a='Los Pibes')

        self.viejo.refresh_from_db()
        self.nuevo.refresh_from_db()
        self.assertEqual((self.viejo.nombre_equipo_a, self.nuevo.nombre_equipo_a), ('Los Pibes', 'Los Pibes'))

    def test_la_proxima_rotacion_hereda_nombres_y_cantidad_de_equipos(self):
        origen = crear_partido(
            self.organizador, dias=-1, periodicidad='semanal',
            cantidad_equipos=1, nombre_equipo_a='Los Pibes', nombre_equipo_b='Rival FC',
        )

        siguiente = rotar_si_corresponde(origen.id)

        self.assertEqual(
            (siguiente.cantidad_equipos, siguiente.nombre_equipo_a, siguiente.nombre_equipo_b, siguiente.equipos_definidos),
            (1, 'Los Pibes', 'Rival FC', True),
        )