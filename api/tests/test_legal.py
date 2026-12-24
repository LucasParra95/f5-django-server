from datetime import timedelta
from unittest import mock

from django.conf import settings
from django.contrib.auth.hashers import make_password
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from api.models import ParticipacionPartido, TokenEmail, Usuario

from .helpers import aceptacion_legal, crear_partido, crear_usuario
from .test_etapa4 import ENVIAR, token_del_mail


class Base(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()


# ---------------------------------------------------------------- registro
class RegistroLegalTests(Base):
    def registrar(self, **cambios):
        datos = {
            'nombre': 'Ana', 'email': 'ana@test.com', 'password': 'secreto123', 'password2': 'secreto123',
            **aceptacion_legal(),
        }
        datos.update(cambios)
        return self.client.post(reverse('registro'), datos, format='json')

    def verificar(self, enviar):
        return self.client.post(reverse('verificar-email'), {'token': token_del_mail(enviar)}, format='json')

    @mock.patch(ENVIAR)
    def test_exige_aceptar_ambos_documentos(self, enviar):
        for campo in ('acepta_tyc', 'acepta_privacidad'):
            with self.subTest(campo=campo):
                r = self.registrar(**{campo: False})
                self.assertEqual(r.status_code, 400)
                self.assertIn(campo, r.data)

        self.assertFalse(TokenEmail.objects.exists())
        enviar.assert_not_called()

    @mock.patch(ENVIAR)
    def test_exige_enviar_los_campos_legales(self, enviar):
        r = self.client.post(
            reverse('registro'),
            {'nombre': 'Ana', 'email': 'ana@test.com', 'password': 'secreto123', 'password2': 'secreto123'},
            format='json',
        )

        self.assertEqual(r.status_code, 400)
        enviar.assert_not_called()

    @mock.patch(ENVIAR)
    def test_rechaza_una_version_desactualizada(self, enviar):
        for campo in ('tyc_version', 'privacidad_version'):
            with self.subTest(campo=campo):
                r = self.registrar(**{campo: '0.1'})
                self.assertEqual(r.status_code, 400)
                self.assertIn('legal', r.data)

        enviar.assert_not_called()

    @mock.patch(ENVIAR)
    def test_al_confirmar_el_usuario_queda_con_la_version_y_la_fecha_aceptadas(self, enviar):
        antes = timezone.now()
        self.registrar()

        self.verificar(enviar)

        usuario = Usuario.objects.get(email='ana@test.com')
        self.assertEqual(usuario.tyc_version_aceptada, settings.TYC_VERSION)
        self.assertEqual(usuario.privacidad_version_aceptada, settings.PRIVACIDAD_VERSION)
        self.assertGreaterEqual(usuario.tyc_aceptado_en, antes)
        self.assertGreaterEqual(usuario.privacidad_aceptada_en, antes)
        self.assertFalse(usuario.requiere_aceptacion_legal)

    @mock.patch(ENVIAR)
    def test_si_la_version_cambia_antes_de_confirmar_queda_pendiente_de_aceptar(self, enviar):
        version = settings.TYC_VERSION
        self.registrar()

        with override_settings(TYC_VERSION='2.0'):
            self.verificar(enviar)
            usuario = Usuario.objects.get(email='ana@test.com')

            self.assertEqual(usuario.tyc_version_aceptada, version)  # lo que realmente aceptó
            self.assertTrue(usuario.requiere_aceptacion_legal)

    @mock.patch(ENVIAR)
    def test_un_fantasma_que_se_registra_queda_con_la_aceptacion(self, enviar):
        fantasma = crear_usuario(registrado=False, email='ana@test.com')
        self.registrar()

        self.verificar(enviar)

        fantasma.refresh_from_db()
        self.assertTrue(fantasma.is_registered)
        self.assertEqual(fantasma.tyc_version_aceptada, settings.TYC_VERSION)
        self.assertIsNotNone(fantasma.privacidad_aceptada_en)

    @mock.patch(ENVIAR)
    def test_el_reenvio_conserva_la_aceptacion(self, enviar):
        self.registrar()
        original = TokenEmail.objects.get().aceptado_en
        TokenEmail.objects.update(created_at=timezone.now() - timedelta(minutes=2))

        self.client.post(reverse('reenviar-verificacion'), {'email': 'ana@test.com'}, format='json')

        nuevo = TokenEmail.objects.get()
        self.assertEqual(nuevo.aceptado_en, original)
        self.assertEqual((nuevo.tyc_version, nuevo.privacidad_version), (settings.TYC_VERSION, settings.PRIVACIDAD_VERSION))


# ---------------------------------------------------------------- invitados (fantasmas)
class InvitadoLegalTests(Base):
    def setUp(self):
        super().setUp()
        organizador = crear_usuario()
        self.partido = crear_partido(organizador, cupo_total=10)
        self.otro = crear_partido(organizador, cupo_total=10)

    def aceptar(self, partido=None, **datos):
        partido = partido or self.partido
        cuerpo = {'codigo_unico': partido.invitacion.codigo_unico, 'nombre': 'Juan', 'email': 'juan@test.com'}
        cuerpo.update(datos)
        return self.client.post(
            reverse('aceptar-invitacion', kwargs={'partido_id': partido.id}), cuerpo, format='json'
        )

    def test_sin_aceptar_no_se_crea_el_fantasma(self):
        r = self.aceptar()

        self.assertEqual(r.status_code, 400)
        self.assertIn('Términos', r.data['error'])
        self.assertFalse(Usuario.objects.filter(email='juan@test.com').exists())

    def test_hay_que_aceptar_los_dos_documentos_y_la_version_vigente(self):
        casos = [
            aceptacion_legal() | {'acepta_tyc': False},
            aceptacion_legal() | {'acepta_privacidad': False},
            aceptacion_legal() | {'tyc_version': '0.1'},
        ]
        for datos in casos:
            with self.subTest(datos=datos):
                self.assertEqual(self.aceptar(**datos).status_code, 400)

        self.assertFalse(Usuario.objects.filter(email='juan@test.com').exists())

    def test_al_aceptar_el_fantasma_queda_con_la_aceptacion(self):
        r = self.aceptar(**aceptacion_legal())

        self.assertEqual(r.status_code, 201)
        usuario = Usuario.objects.get(email='juan@test.com')
        self.assertFalse(usuario.is_registered)
        self.assertEqual(usuario.tyc_version_aceptada, settings.TYC_VERSION)
        self.assertEqual(usuario.privacidad_version_aceptada, settings.PRIVACIDAD_VERSION)
        self.assertIsNotNone(usuario.tyc_aceptado_en)

    def test_un_usuario_con_sesion_no_necesita_aceptar_en_cada_partido(self):
        self.client.force_authenticate(user=crear_usuario(registrado=True))

        r = self.aceptar(nombre='', email='')

        self.assertEqual(r.status_code, 201)

    def test_el_ultimo_nombre_usado_reemplaza_al_anterior(self):
        self.aceptar(nombre='Juan', **aceptacion_legal())

        r = self.aceptar(self.otro, nombre='Juan Pablo', **aceptacion_legal())

        self.assertEqual(r.status_code, 201)
        self.assertEqual(Usuario.objects.filter(email='juan@test.com').count(), 1)
        usuario = Usuario.objects.get(email='juan@test.com')
        self.assertEqual(usuario.nombre, 'Juan Pablo')
        self.assertEqual(ParticipacionPartido.objects.filter(usuario=usuario).count(), 2)

    def test_si_el_alta_se_rechaza_no_cambia_el_nombre(self):
        self.aceptar(nombre='Juan', **aceptacion_legal())

        r = self.aceptar(nombre='Otro nombre', **aceptacion_legal())  # ya estaba en este partido

        self.assertEqual(r.status_code, 400)
        self.assertEqual(Usuario.objects.get(email='juan@test.com').nombre, 'Juan')

    def test_conserva_la_fecha_si_ya_habia_aceptado_la_version_vigente(self):
        self.aceptar(**aceptacion_legal())
        primera = Usuario.objects.get(email='juan@test.com').tyc_aceptado_en

        self.aceptar(self.otro, **aceptacion_legal())

        self.assertEqual(Usuario.objects.get(email='juan@test.com').tyc_aceptado_en, primera)

    def test_si_cambio_la_version_se_registra_la_nueva_aceptacion(self):
        self.aceptar(**aceptacion_legal())

        with override_settings(TYC_VERSION='2.0'):
            self.aceptar(self.otro, **aceptacion_legal())

        usuario = Usuario.objects.get(email='juan@test.com')
        self.assertEqual(usuario.tyc_version_aceptada, '2.0')
        self.assertEqual(usuario.privacidad_version_aceptada, settings.PRIVACIDAD_VERSION)

    def test_nombre_y_email_invalidos_devuelven_400_y_no_500(self):
        legal = aceptacion_legal()
        casos = [
            {'nombre': 'x' * 151},
            {'nombre': 123},
            {'nombre': ['Juan']},
            {'email': 123},
            {'email': ['juan@test.com']},
        ]
        for datos in casos:
            with self.subTest(datos=datos):
                self.assertEqual(self.aceptar(**legal, **datos).status_code, 400)

        self.assertFalse(Usuario.objects.filter(email='juan@test.com').exists())

    def test_el_email_de_una_cuenta_registrada_sigue_devolviendo_403(self):
        crear_usuario(registrado=True, email='ana@test.com')

        r = self.aceptar(email='ana@test.com', **aceptacion_legal())

        self.assertEqual(r.status_code, 403)


# ---------------------------------------------------------------- cuentas existentes y cambios de versión
class AceptacionLegalTests(Base):
    def setUp(self):
        super().setUp()
        self.usuario = Usuario.objects.create(
            nombre='Ana', email='ana@test.com', is_registered=True, password_hash=make_password('secreto123')
        )

    def login(self):
        r = self.client.post('/api/token/', {'email': 'ana@test.com', 'password': 'secreto123'}, format='json')
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {r.data['access']}")
        return r

    def aceptar(self, **cambios):
        return self.client.post(reverse('legal-aceptar'), {**aceptacion_legal(), **cambios}, format='json')

    def test_las_versiones_vigentes_son_publicas(self):
        r = self.client.get(reverse('legal-versiones'))

        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.data, {'tyc': settings.TYC_VERSION, 'privacidad': settings.PRIVACIDAD_VERSION})

    def test_una_cuenta_que_nunca_acepto_queda_pendiente(self):
        r = self.login()

        self.assertTrue(r.data['user']['requiere_aceptacion_legal'])
        self.assertTrue(self.client.get(reverse('usuario-me')).data['requiere_aceptacion_legal'])

    def test_aceptar_levanta_el_pendiente(self):
        self.login()

        r = self.aceptar()

        self.assertEqual(r.status_code, 200)
        self.assertFalse(r.data['requiere_aceptacion_legal'])
        self.usuario.refresh_from_db()
        self.assertEqual(self.usuario.tyc_version_aceptada, settings.TYC_VERSION)
        self.assertIsNotNone(self.usuario.privacidad_aceptada_en)
        self.assertFalse(self.client.get(reverse('usuario-me')).data['requiere_aceptacion_legal'])

    def test_no_se_puede_aceptar_una_version_vieja_ni_a_medias(self):
        self.login()

        for cambios in ({'tyc_version': '0.1'}, {'acepta_tyc': False}, {'acepta_privacidad': False}):
            with self.subTest(cambios=cambios):
                self.assertEqual(self.aceptar(**cambios).status_code, 400)

        self.usuario.refresh_from_db()
        self.assertIsNone(self.usuario.tyc_version_aceptada)

    def test_un_cambio_de_version_vuelve_a_pedir_la_aceptacion(self):
        self.login()
        self.aceptar()
        self.usuario.refresh_from_db()
        fecha_tyc = self.usuario.tyc_aceptado_en

        with override_settings(PRIVACIDAD_VERSION='2.0'):
            self.assertTrue(self.client.get(reverse('usuario-me')).data['requiere_aceptacion_legal'])

            self.assertEqual(self.aceptar().status_code, 200)

            self.usuario.refresh_from_db()
            self.assertEqual(self.usuario.privacidad_version_aceptada, '2.0')
            self.assertEqual(self.usuario.tyc_aceptado_en, fecha_tyc)  # el otro documento no cambió

    def test_requiere_sesion(self):
        self.assertIn(self.aceptar().status_code, (401, 403))