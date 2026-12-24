import re
from datetime import timedelta
from unittest import mock

from django.contrib.auth.hashers import check_password, make_password
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework.throttling import ScopedRateThrottle

from api.models import Cancha, Notificacion, ParticipacionPartido, Partido, TokenEmail, Usuario

from .helpers import aceptacion_legal, anotar, crear_partido, crear_usuario

ENVIAR = 'api.services.cuentas.enviar_email'
Tipo = Notificacion.Tipo


def token_del_mail(enviar, llamada=-1):
    texto = enviar.call_args_list[llamada].kwargs['texto']
    return re.search(r'/(?:verificar-email|restablecer-password)/(\S+)', texto).group(1)


def usuario_con_clave(email='ana@test.com', clave='secreto123', **extra):
    return Usuario.objects.create(
        nombre='Ana', email=email, is_registered=True, password_hash=make_password(clave), **extra
    )


class Base(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()

    def post(self, nombre_url, datos=None):
        return self.client.post(reverse(nombre_url), datos or {}, format='json')

    def login(self, email='ana@test.com', clave='secreto123'):
        return self.client.post('/api/token/', {'email': email, 'password': clave}, format='json')

    def con_token(self, access):
        self.client.credentials(HTTP_AUTHORIZATION=f'Bearer {access}')


# ---------------------------------------------------------------- registro con verificación
class RegistroTests(Base):
    def registrar(self, **cambios):
        datos = {
            'nombre': 'Ana', 'email': 'ana@test.com', 'password': 'secreto123', 'password2': 'secreto123',
            **aceptacion_legal(),
        }
        datos.update(cambios)
        return self.post('registro', datos)

    @mock.patch(ENVIAR)
    def test_no_crea_la_cuenta_hasta_confirmar_el_email(self, enviar):
        r = self.registrar()

        self.assertEqual(r.status_code, 202)
        self.assertFalse(Usuario.objects.exists())
        enviar.assert_called_once()
        self.assertEqual(enviar.call_args.kwargs['destinatario'], 'ana@test.com')
        # Solo se guarda el hash del token
        self.assertNotEqual(TokenEmail.objects.get().token_hash, token_del_mail(enviar))

    @mock.patch(ENVIAR)
    def test_al_confirmar_se_crea_la_cuenta_con_la_clave_hasheada(self, enviar):
        self.registrar(email='ANA@Test.com')

        r = self.post('verificar-email', {'token': token_del_mail(enviar)})

        self.assertEqual(r.status_code, 200)
        usuario = Usuario.objects.get(email='ana@test.com')
        self.assertTrue(usuario.is_registered)
        self.assertNotEqual(usuario.password_hash, 'secreto123')
        self.assertTrue(check_password('secreto123', usuario.password_hash))
        self.assertEqual(self.login().status_code, 200)

    @mock.patch(ENVIAR)
    def test_un_fantasma_no_se_toca_hasta_confirmar_y_despues_conserva_sus_partidos(self, enviar):
        fantasma = crear_usuario(registrado=False, nombre='Ana vieja', email='ana@test.com')
        partido = crear_partido(crear_usuario())
        anotar(partido, fantasma, 'A')

        self.registrar()
        fantasma.refresh_from_db()
        self.assertFalse(fantasma.is_registered)
        self.assertEqual(fantasma.nombre, 'Ana vieja')

        self.post('verificar-email', {'token': token_del_mail(enviar)})

        fantasma.refresh_from_db()
        self.assertTrue(fantasma.is_registered)
        self.assertEqual(fantasma.nombre, 'Ana')
        self.assertEqual(Usuario.objects.filter(email='ana@test.com').count(), 1)
        self.assertTrue(ParticipacionPartido.objects.filter(partido=partido, usuario=fantasma).exists())

    @mock.patch(ENVIAR)
    def test_email_de_cuenta_registrada_responde_igual_y_avisa_al_dueno(self, enviar):
        existente = usuario_con_clave()
        hash_anterior = existente.password_hash

        r_existente = self.registrar(email='ANA@test.com')
        r_nuevo = self.registrar(email='otra@test.com')

        self.assertEqual(r_existente.status_code, r_nuevo.status_code)
        self.assertEqual(r_existente.data, r_nuevo.data)
        self.assertFalse(TokenEmail.objects.filter(email='ana@test.com').exists())
        existente.refresh_from_db()
        self.assertEqual(existente.password_hash, hash_anterior)  # no se pisa nada

        self.assertEqual(enviar.call_count, 2)
        aviso = enviar.call_args_list[0].kwargs
        self.assertEqual(aviso['destinatario'], 'ana@test.com')
        self.assertIn('ya existe una cuenta', aviso['texto'])

    @mock.patch(ENVIAR)
    def test_el_aviso_a_una_cuenta_existente_respeta_la_espera(self, enviar):
        usuario_con_clave()

        self.registrar()
        self.registrar()

        self.assertEqual(enviar.call_count, 1)

    @mock.patch(ENVIAR)
    def test_no_avisa_a_cuentas_inactivas(self, enviar):
        usuario_con_clave(is_active=False)

        self.assertEqual(self.registrar().status_code, 202)

        enviar.assert_not_called()

    @mock.patch(ENVIAR)
    def test_datos_invalidos_devuelven_400_sin_enviar_nada(self, enviar):
        self.assertIn('password', self.registrar(password2='otra12345').data)
        self.assertEqual(self.registrar(password='abc', password2='abc').status_code, 400)
        self.assertEqual(self.registrar(nombre='').status_code, 400)
        self.assertEqual(self.registrar(email='no-es-un-email').status_code, 400)
        enviar.assert_not_called()
        self.assertFalse(TokenEmail.objects.exists())

    @mock.patch(ENVIAR)
    def test_el_token_se_usa_una_sola_vez(self, enviar):
        self.registrar()
        token = token_del_mail(enviar)

        self.assertEqual(self.post('verificar-email', {'token': token}).status_code, 200)
        self.assertEqual(self.post('verificar-email', {'token': token}).status_code, 400)

    @mock.patch(ENVIAR)
    def test_token_vencido_o_inexistente_devuelve_400(self, enviar):
        self.registrar()
        token = token_del_mail(enviar)
        TokenEmail.objects.update(expira_en=timezone.now() - timedelta(minutes=1))

        self.assertEqual(self.post('verificar-email', {'token': token}).status_code, 400)
        self.assertEqual(self.post('verificar-email', {'token': 'no-existe'}).status_code, 400)
        self.assertFalse(Usuario.objects.exists())

    @mock.patch(ENVIAR)
    def test_si_alguien_se_registro_mientras_tanto_no_se_pisa_su_cuenta(self, enviar):
        self.registrar()
        existente = usuario_con_clave(clave='otra-clave-1')

        r = self.post('verificar-email', {'token': token_del_mail(enviar)})

        self.assertEqual(r.status_code, 400)
        existente.refresh_from_db()
        self.assertTrue(check_password('otra-clave-1', existente.password_hash))

    @mock.patch(ENVIAR)
    def test_dentro_de_la_espera_no_reenvia_pero_usa_los_datos_nuevos(self, enviar):
        self.registrar(password='primera123', password2='primera123')
        self.registrar(password='segunda123', password2='segunda123')

        self.assertEqual(enviar.call_count, 1)
        self.post('verificar-email', {'token': token_del_mail(enviar)})
        self.assertEqual(self.login(clave='segunda123').status_code, 200)

    @mock.patch(ENVIAR)
    def test_reenviar_manda_un_enlace_nuevo_e_invalida_el_anterior(self, enviar):
        self.registrar()
        viejo = token_del_mail(enviar)
        TokenEmail.objects.update(created_at=timezone.now() - timedelta(minutes=2))

        r = self.post('reenviar-verificacion', {'email': 'ana@test.com'})

        self.assertEqual(r.status_code, 200)
        self.assertEqual(enviar.call_count, 2)
        self.assertEqual(self.post('verificar-email', {'token': viejo}).status_code, 400)
        self.assertEqual(self.post('verificar-email', {'token': token_del_mail(enviar)}).status_code, 200)

    @mock.patch(ENVIAR)
    def test_reenviar_no_revela_si_hay_registro_y_respeta_la_espera(self, enviar):
        r = self.post('reenviar-verificacion', {'email': 'nadie@test.com'})
        self.assertEqual(r.status_code, 200)
        enviar.assert_not_called()

        self.registrar()
        self.post('reenviar-verificacion', {'email': 'ana@test.com'})  # recién creado: no reenvía
        self.assertEqual(enviar.call_count, 1)


# ---------------------------------------------------------------- recuperar contraseña
class RecuperarPasswordTests(Base):
    def setUp(self):
        super().setUp()
        self.usuario = usuario_con_clave()

    @mock.patch(ENVIAR)
    def test_responde_igual_exista_o_no_la_cuenta(self, enviar):
        existe = self.post('recuperar-password', {'email': 'ana@test.com'})
        no_existe = self.post('recuperar-password', {'email': 'nadie@test.com'})

        self.assertEqual(existe.status_code, no_existe.status_code)
        self.assertEqual(existe.data, no_existe.data)
        enviar.assert_called_once()

    @mock.patch(ENVIAR)
    def test_no_manda_a_fantasmas_ni_a_cuentas_inactivas(self, enviar):
        crear_usuario(registrado=False, email='fantasma@test.com')
        usuario_con_clave(email='baja@test.com', is_active=False)

        self.post('recuperar-password', {'email': 'fantasma@test.com'})
        self.post('recuperar-password', {'email': 'baja@test.com'})

        enviar.assert_not_called()

    @mock.patch(ENVIAR)
    def test_restablecer_cambia_la_clave_y_cierra_las_sesiones(self, enviar):
        sesion = self.login().data
        self.post('recuperar-password', {'email': 'ana@test.com'})

        r = self.post('restablecer-password', {
            'token': token_del_mail(enviar), 'password': 'nueva-clave-1', 'password2': 'nueva-clave-1',
        })

        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.login(clave='secreto123').status_code, 400)
        self.assertEqual(self.login(clave='nueva-clave-1').status_code, 200)
        self.con_token(sesion['access'])
        self.assertEqual(self.client.get(reverse('usuario-me')).status_code, 401)
        self.client.credentials()
        r = self.client.post('/api/token/refresh/', {'refresh': sesion['refresh']}, format='json')
        self.assertEqual(r.status_code, 401)

    @mock.patch(ENVIAR)
    def test_el_enlace_sirve_una_sola_vez_y_vence(self, enviar):
        self.post('recuperar-password', {'email': 'ana@test.com'})
        token = token_del_mail(enviar)
        datos = {'token': token, 'password': 'nueva-clave-1', 'password2': 'nueva-clave-1'}

        self.assertEqual(self.post('restablecer-password', datos).status_code, 200)
        self.assertEqual(self.post('restablecer-password', datos).status_code, 400)

        self.usuario.refresh_from_db()
        TokenEmail.objects.all().delete()
        self.post('recuperar-password', {'email': 'ana@test.com'})
        TokenEmail.objects.update(expira_en=timezone.now() - timedelta(minutes=1))
        vencido = dict(datos, token=token_del_mail(enviar))
        self.assertEqual(self.post('restablecer-password', vencido).status_code, 400)

    @mock.patch(ENVIAR)
    def test_claves_distintas_devuelven_400_y_no_gastan_el_enlace(self, enviar):
        self.post('recuperar-password', {'email': 'ana@test.com'})
        token = token_del_mail(enviar)

        r = self.post('restablecer-password', {'token': token, 'password': 'nueva-clave-1', 'password2': 'otra-clave-1'})
        self.assertEqual(r.status_code, 400)

        r = self.post('restablecer-password', {'token': token, 'password': 'nueva-clave-1', 'password2': 'nueva-clave-1'})
        self.assertEqual(r.status_code, 200)

    @mock.patch(ENVIAR)
    def test_tiene_limite_de_pedidos(self, enviar):
        limite = int(ScopedRateThrottle.THROTTLE_RATES['email'].split('/')[0])

        for _ in range(limite):
            self.assertEqual(self.post('recuperar-password', {'email': 'ana@test.com'}).status_code, 200)

        self.assertEqual(self.post('recuperar-password', {'email': 'ana@test.com'}).status_code, 429)


# ---------------------------------------------------------------- cambiar contraseña
class CambiarPasswordTests(Base):
    def setUp(self):
        super().setUp()
        self.usuario = usuario_con_clave()
        self.sesion = self.login().data
        self.con_token(self.sesion['access'])

    def cambiar(self, **cambios):
        datos = {'password_actual': 'secreto123', 'password': 'nueva-clave-1', 'password2': 'nueva-clave-1'}
        datos.update(cambios)
        return self.post('cambiar-password', datos)

    def test_cambia_la_clave_y_entrega_tokens_nuevos_que_funcionan(self):
        r = self.cambiar()

        self.assertEqual(r.status_code, 200)
        self.assertTrue(check_password('nueva-clave-1', Usuario.objects.get().password_hash))

        self.con_token(r.data['access'])
        self.assertEqual(self.client.get(reverse('usuario-me')).status_code, 200)

    def test_las_sesiones_anteriores_dejan_de_valer(self):
        self.cambiar()

        self.assertEqual(self.client.get(reverse('usuario-me')).status_code, 401)  # token viejo
        self.client.credentials()
        r = self.client.post('/api/token/refresh/', {'refresh': self.sesion['refresh']}, format='json')
        self.assertEqual(r.status_code, 401)

    def test_clave_actual_incorrecta(self):
        r = self.cambiar(password_actual='mala')

        self.assertEqual(r.status_code, 400)
        self.assertIn('password_actual', r.data)
        self.assertTrue(check_password('secreto123', Usuario.objects.get().password_hash))

    def test_claves_nuevas_invalidas(self):
        self.assertEqual(self.cambiar(password2='distinta1').status_code, 400)
        self.assertEqual(self.cambiar(password='abc', password2='abc').status_code, 400)

    def test_requiere_sesion(self):
        self.client.credentials()

        self.assertIn(self.cambiar().status_code, (401, 403))


# ---------------------------------------------------------------- baja de cuenta
class EliminarCuentaTests(Base):
    def setUp(self):
        super().setUp()
        self.usuario = usuario_con_clave()
        self.sesion = self.login().data
        self.con_token(self.sesion['access'])

    def eliminar(self, clave='secreto123'):
        return self.post('eliminar-cuenta', {'password': clave})

    def test_clave_incorrecta_no_cambia_nada(self):
        r = self.eliminar('mala')

        self.assertEqual(r.status_code, 400)
        self.usuario.refresh_from_db()
        self.assertTrue(self.usuario.is_registered)
        self.assertEqual(self.usuario.nombre, 'Ana')

    def test_anonimiza_la_cuenta_y_cierra_la_sesion(self):
        self.assertEqual(self.eliminar().status_code, 200)

        self.usuario.refresh_from_db()
        self.assertEqual(self.usuario.nombre, 'Usuario eliminado')
        self.assertEqual(self.usuario.email, f'eliminado-{self.usuario.id}@anonimo.invalid')
        self.assertIsNone(self.usuario.password_hash)
        self.assertFalse(self.usuario.is_registered)
        self.assertFalse(self.usuario.is_active)
        self.assertIsNotNone(self.usuario.eliminado_en)

        self.assertEqual(self.client.get(reverse('usuario-me')).status_code, 401)
        self.client.credentials()
        self.assertEqual(self.login().status_code, 400)

    @mock.patch(ENVIAR)
    def test_el_email_queda_libre_para_registrarse_de_nuevo(self, enviar):
        self.eliminar()
        self.client.credentials()

        self.post('registro', {
            'nombre': 'Ana', 'email': 'ana@test.com', 'password': 'secreto123', 'password2': 'secreto123',
            **aceptacion_legal(),
        })
        self.post('verificar-email', {'token': token_del_mail(enviar)})

        nueva = Usuario.objects.get(email='ana@test.com')
        self.assertNotEqual(nueva.id, self.usuario.id)
        self.assertEqual(self.login().status_code, 200)

    def test_cancela_los_partidos_futuros_que_organiza_y_avisa(self):
        jugador = crear_usuario()
        futuro = crear_partido(self.usuario, dias=2)
        pasado = crear_partido(self.usuario, dias=-2)
        anotar(futuro, jugador, 'A')

        self.eliminar()

        futuro.refresh_from_db()
        pasado.refresh_from_db()
        self.assertEqual(futuro.estado, 'cancelado')
        self.assertEqual(pasado.estado, 'programado')  # el historial no se toca
        self.assertEqual(futuro.invitacion.estado, 'cancelada')
        avisados = set(
            Notificacion.objects.filter(tipo=Tipo.PARTIDO_CANCELADO).values_list('usuario_id', flat=True)
        )
        self.assertEqual(avisados, {jugador.id})

    def test_una_serie_semanal_pendiente_de_rotar_no_se_regenera(self):
        pasado = crear_partido(self.usuario, dias=-1, periodicidad='semanal')
        codigo = pasado.invitacion.codigo_unico

        self.eliminar()
        self.client.credentials()
        r = self.client.get(reverse('invitacion-por-codigo', kwargs={'codigo': codigo}))

        self.assertEqual(r.status_code, 400)
        self.assertEqual(Partido.objects.filter(serie=pasado.serie).count(), 1)

    def test_libera_el_lugar_en_partidos_ajenos_futuros_y_promueve_la_espera(self):
        partido = crear_partido(crear_usuario(), cupo_total=4, dias=2)  # 2 por equipo
        anotar(partido, self.usuario, 'A')
        anotar(partido, crear_usuario(), 'A')
        espera = crear_usuario()
        anotar(partido, espera, 'A', estado='en_espera')

        self.eliminar()

        self.assertFalse(ParticipacionPartido.objects.filter(partido=partido, usuario=self.usuario).exists())
        self.assertEqual(ParticipacionPartido.objects.get(partido=partido, usuario=espera).estado, 'activo')

    def test_conserva_las_participaciones_pasadas_anonimizadas(self):
        partido = crear_partido(crear_usuario(), dias=-3)
        anotar(partido, self.usuario, 'A')

        self.eliminar()

        participacion = ParticipacionPartido.objects.get(partido=partido, usuario=self.usuario)
        self.assertEqual(participacion.usuario.nombre, 'Usuario eliminado')

    def test_borra_notificaciones_propias_y_las_que_lo_nombran(self):
        otro = crear_usuario()
        partido = crear_partido(otro, dias=2)
        anotar(partido, self.usuario, 'A')
        Notificacion.objects.create(usuario=self.usuario, partido=partido, tipo=Tipo.OTRO, mensaje='x')
        Notificacion.objects.create(
            usuario=otro, partido=partido, tipo=Tipo.PARTICIPANTE_NUEVO,
            mensaje='Se unió un nuevo participante al partido: Ana (Equipo A)',
        )

        self.eliminar()

        self.assertFalse(Notificacion.objects.filter(usuario=self.usuario).exists())
        self.assertFalse(Notificacion.objects.filter(tipo=Tipo.PARTICIPANTE_NUEVO).exists())

    def test_las_canchas_que_creo_quedan_sin_autor(self):
        cancha = Cancha.objects.create(
            nombre='C', direccion='Calle 1', pais='AR', localidad='X', creado_por=self.usuario
        )

        self.eliminar()

        cancha.refresh_from_db()
        self.assertIsNone(cancha.creado_por)

    def test_requiere_sesion(self):
        self.client.credentials()

        self.assertIn(self.eliminar().status_code, (401, 403))