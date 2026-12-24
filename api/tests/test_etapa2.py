from datetime import timedelta
from io import StringIO

from django.core.cache import cache
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from api.models import Invitacion, Notificacion, ParticipacionPartido, Partido
from api.services.rotacion import rotar_si_corresponde, rotar_vencidas

from .helpers import anotar, crear_partido, crear_usuario, aceptacion_legal

Tipo = Notificacion.Tipo


class Base(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()
        self.organizador = crear_usuario(nombre='Organizador')

    def semanal(self, dias=1, cupo_total=4):
        return crear_partido(self.organizador, cupo_total=cupo_total, dias=dias, periodicidad='semanal')

    def serie(self, partido):
        return Partido.objects.filter(serie=partido.serie).order_by('fecha_hora')

    def ver_link(self, codigo):
        return self.client.get(reverse('invitacion-por-codigo', kwargs={'codigo': codigo}))

    def aceptar(self, partido_id, codigo, **datos):
        datos.update(codigo_unico=codigo)

        for campo, valor in aceptacion_legal().items():
            datos.setdefault(campo, valor)
            
        return self.client.post(
            reverse('aceptar-invitacion', kwargs={'partido_id': partido_id}), datos, format='json'
        )

    def cancelar(self, partido, usuario=None, **datos):
        self.client.force_authenticate(user=usuario or self.organizador)
        return self.client.post(reverse('partido-cancelar', kwargs={'pk': partido.pk}), datos, format='json')

    def notificados(self, tipo):
        return set(Notificacion.objects.filter(tipo=tipo).values_list('usuario_id', flat=True))


# ------------------------------------------------------------------ partido único
class UnicoTests(Base):
    def test_la_invitacion_vence_cuando_empieza_el_partido(self):
        partido = crear_partido(self.organizador)

        inv = Invitacion.objects.get(partido=partido)

        self.assertEqual(inv.fecha_expiracion, partido.fecha_hora)

    def test_pasada_la_fecha_el_link_deja_de_funcionar(self):
        partido = crear_partido(self.organizador, dias=-1)

        self.assertEqual(self.ver_link(partido.invitacion.codigo_unico).status_code, 400)

    def test_editar_la_fecha_mueve_el_vencimiento(self):
        partido = crear_partido(self.organizador)
        nueva = timezone.now() + timedelta(days=9)
        self.client.force_authenticate(user=self.organizador)

        r = self.client.patch(reverse('partido-detail', kwargs={'pk': partido.pk}),
                              {'fecha_hora': nueva.isoformat()}, format='json')

        self.assertEqual(r.status_code, 200)
        self.assertEqual(
            Invitacion.objects.get(partido=partido).fecha_expiracion,
            Partido.objects.get(pk=partido.pk).fecha_hora,
        )


# ------------------------------------------------------------------ partido semanal: rotación
class RotacionTests(Base):
    def setUp(self):
        super().setUp()
        self.viejo = self.semanal(dias=-1)
        self.codigo = self.viejo.invitacion.codigo_unico

    def test_el_semanal_no_vence(self):
        self.assertIsNone(self.viejo.invitacion.fecha_expiracion)
        self.assertIsNotNone(self.viejo.serie)

    def test_abrir_el_link_genera_la_proxima_instancia_con_el_mismo_link(self):
        r = self.ver_link(self.codigo)

        self.assertEqual(r.status_code, 200)
        nuevo = Partido.objects.get(pk=r.data['partido']['id'])
        self.assertNotEqual(nuevo.id, self.viejo.id)
        self.assertEqual(nuevo.fecha_hora, self.viejo.fecha_hora + timedelta(days=7))
        self.assertEqual(nuevo.serie, self.viejo.serie)
        self.assertEqual(
            (nuevo.organizador_id, nuevo.cancha_id, nuevo.cupo_total, nuevo.periodicidad, nuevo.estado),
            (self.viejo.organizador_id, self.viejo.cancha_id, 4, 'semanal', 'programado'),
        )
        self.assertEqual(Invitacion.objects.get(partido=nuevo).codigo_unico, self.codigo)
        self.assertFalse(Invitacion.objects.filter(partido=self.viejo).exists())
        self.assertEqual(Invitacion.objects.filter(codigo_unico=self.codigo).count(), 1)

    def test_copia_participaciones_con_estado_y_equipo_y_los_equipos_definidos(self):
        casos = [('activo', 'A'), ('activo', 'B'), ('en_espera', 'A'), ('baneado', 'B')]
        usuarios = []
        for estado, equipo in casos:
            usuario = crear_usuario()
            anotar(self.viejo, usuario, equipo, estado=estado)
            usuarios.append(usuario)
        self.viejo.equipos_definidos = True
        self.viejo.save()

        nuevo = Partido.objects.get(pk=self.ver_link(self.codigo).data['partido']['id'])

        self.assertTrue(nuevo.equipos_definidos)
        for usuario, (estado, equipo) in zip(usuarios, casos):
            p = ParticipacionPartido.objects.get(partido=nuevo, usuario=usuario)
            self.assertEqual((p.estado, p.equipo_asignado), (estado, equipo))

    def test_es_idempotente(self):
        for _ in range(3):
            self.ver_link(self.codigo)
        self.client.force_authenticate(user=self.organizador)
        self.client.get(reverse('partido-list'))

        self.assertEqual(self.serie(self.viejo).count(), 2)

    def test_salta_las_semanas_en_las_que_nadie_abrio_el_link(self):
        viejo = self.semanal(dias=-20)

        nuevo = rotar_si_corresponde(viejo.id)

        self.assertEqual(nuevo.fecha_hora, viejo.fecha_hora + timedelta(days=21))
        self.assertGreater(nuevo.fecha_hora, timezone.now())
        self.assertEqual(self.serie(viejo).count(), 2)

    def test_no_rota_si_no_corresponde(self):
        futuro = self.semanal(dias=2)
        unico = crear_partido(self.organizador, dias=-1)
        cancelado = self.semanal(dias=-1)
        cancelado.estado = 'cancelado'
        cancelado.save()

        for partido in (futuro, unico, cancelado):
            with self.subTest(partido=partido.id):
                self.assertIsNone(rotar_si_corresponde(partido.id))
        self.assertEqual(rotar_vencidas(Partido.objects.filter(pk=cancelado.pk)), [])

    def test_la_lista_de_partidos_tambien_rota(self):
        self.client.force_authenticate(user=self.organizador)

        r = self.client.get(reverse('partido-list'))

        ids = {p['id'] for p in r.data['results']}
        self.assertEqual(len(ids), 2)
        self.assertIn(self.viejo.id, ids)

    def test_se_puede_anotar_en_la_proxima_instancia(self):
        nuevo_id = self.ver_link(self.codigo).data['partido']['id']

        r = self.aceptar(nuevo_id, self.codigo, nombre='Juan', email='juan@test.com')

        self.assertEqual(r.status_code, 201)
        self.assertTrue(ParticipacionPartido.objects.filter(partido_id=nuevo_id, usuario__email='juan@test.com').exists())

    def test_anotarse_en_la_instancia_vieja_devuelve_400_y_deja_lista_la_nueva(self):
        r = self.aceptar(self.viejo.id, self.codigo, nombre='Juan', email='juan@test.com')

        self.assertEqual(r.status_code, 400)
        self.assertFalse(ParticipacionPartido.objects.filter(partido=self.viejo).exists())
        self.assertEqual(self.serie(self.viejo).count(), 2)

    def test_el_comando_rota_sin_que_nadie_abra_el_link(self):
        call_command('rotar_partidos', stdout=StringIO())
        call_command('rotar_partidos', stdout=StringIO())  # idempotente

        self.assertEqual(self.serie(self.viejo).count(), 2)

    def test_un_semanal_anterior_a_la_etapa_2_sin_serie_tambien_rota(self):
        Partido.objects.filter(pk=self.viejo.pk).update(serie=None)

        nuevo = rotar_si_corresponde(self.viejo.id)

        self.viejo.refresh_from_db()
        self.assertIsNotNone(self.viejo.serie)
        self.assertEqual(nuevo.serie, self.viejo.serie)


# ------------------------------------------------------------------ cancelar un semanal
class CancelarSemanalTests(Base):
    def setUp(self):
        super().setUp()
        self.partido = self.semanal(dias=2)
        self.codigo = self.partido.invitacion.codigo_unico
        self.jugador = crear_usuario(nombre='Jugador')
        self.otro = crear_usuario(nombre='Otro')
        anotar(self.partido, self.jugador, 'A')
        anotar(self.partido, self.otro, 'B')

    def test_por_defecto_cancela_solo_esa_fecha_y_la_serie_sigue_con_el_mismo_link(self):
        r = self.cancelar(self.partido)

        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.data['estado'], 'cancelado')
        siguiente = Partido.objects.get(pk=r.data['siguiente_id'])
        self.assertEqual(siguiente.fecha_hora, self.partido.fecha_hora + timedelta(days=7))
        self.assertEqual(siguiente.estado, 'programado')
        self.assertEqual(Invitacion.objects.get(partido=siguiente).estado, 'activa')
        self.assertEqual(self.ver_link(self.codigo).data['partido']['id'], siguiente.id)
        self.assertEqual(
            set(siguiente.participaciones.values_list('usuario_id', flat=True)),
            {self.jugador.id, self.otro.id},
        )

    def test_alcance_instancia_explicito_y_aviso_a_los_participantes(self):
        r = self.cancelar(self.partido, alcance='instancia')

        self.assertIsNotNone(r.data['siguiente_id'])
        self.assertEqual(self.notificados(Tipo.PARTIDO_CANCELADO), {self.jugador.id, self.otro.id})
        self.assertIn('La serie continúa', Notificacion.objects.first().mensaje)

    def test_alcance_serie_da_de_baja_toda_la_serie(self):
        r = self.cancelar(self.partido, alcance='serie')

        self.assertEqual(r.status_code, 200)
        self.assertIsNone(r.data['siguiente_id'])
        self.assertEqual(Invitacion.objects.get(partido=self.partido).estado, 'cancelada')
        self.assertEqual(self.serie(self.partido).count(), 1)
        self.assertEqual(self.ver_link(self.codigo).status_code, 400)
        self.assertIn('serie', Notificacion.objects.first().mensaje)

    def test_alcance_invalido_devuelve_400(self):
        self.assertEqual(self.cancelar(self.partido, alcance='todo').status_code, 400)
        self.partido.refresh_from_db()
        self.assertEqual(self.partido.estado, 'programado')

    def test_no_se_puede_cancelar_dos_veces(self):
        self.cancelar(self.partido)

        self.assertEqual(self.cancelar(self.partido).status_code, 400)
        self.assertEqual(self.serie(self.partido).count(), 2)

    def test_solo_el_organizador_puede_cancelar(self):
        self.assertEqual(self.cancelar(self.partido, usuario=self.jugador).status_code, 403)
        self.assertEqual(self.serie(self.partido).count(), 1)

    def test_la_serie_solo_se_cancela_desde_el_partido_vigente(self):
        viejo = self.semanal(dias=-1)
        nuevo = rotar_si_corresponde(viejo.id)

        self.assertEqual(self.cancelar(viejo, alcance='serie').status_code, 400)

        # Cancelar solo la fecha vieja no toca a la vigente ni a su invitación
        r = self.cancelar(viejo, alcance='instancia')
        self.assertEqual(r.status_code, 200)
        self.assertIsNone(r.data['siguiente_id'])
        nuevo.refresh_from_db()
        self.assertEqual(nuevo.estado, 'programado')
        self.assertEqual(Invitacion.objects.get(partido=nuevo).estado, 'activa')

    def test_una_instancia_cancelada_no_se_vuelve_a_rotar(self):
        pasado = self.semanal(dias=-1)

        self.cancelar(pasado)  # crea la siguiente (futura)

        self.assertEqual(rotar_vencidas(Partido.objects.all()), [])
        self.assertEqual(self.serie(pasado).count(), 2)

    def test_en_un_partido_unico_el_alcance_no_cambia_nada(self):
        unico = crear_partido(self.organizador)

        r = self.cancelar(unico, alcance='serie')

        self.assertEqual(r.status_code, 200)
        self.assertIsNone(r.data['siguiente_id'])
        self.assertEqual(Invitacion.objects.get(partido=unico).estado, 'cancelada')