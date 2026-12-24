from django.urls import path, include
from rest_framework.routers import DefaultRouter
from api.views import (
    TokenObtainPairViewCustom, UsuarioViewSet, CanchaViewSet,
    PartidoViewSet, ResultadoViewSet, NotificacionViewSet, InvitacionPorCodigoView, AceptarInvitacionView, LocalidadViewSet
)
from api.views_cuentas import (
    RegistroView, VerificarEmailView, ReenviarVerificacionView, RecuperarPasswordView,
    RestablecerPasswordView, CambiarPasswordView, EliminarCuentaView, VersionesLegalesView, AceptarLegalView
)

router = DefaultRouter()
router.register(r'usuarios', UsuarioViewSet, basename='usuario')
router.register(r'canchas', CanchaViewSet, basename='cancha')
router.register(r'partidos', PartidoViewSet, basename='partido')
router.register(r'resultados', ResultadoViewSet, basename='resultado')
router.register(r'notificaciones', NotificacionViewSet, basename='notificacion')
router.register(r'localidades', LocalidadViewSet, basename='localidad')

urlpatterns = [
    path('', include(router.urls)),
    path('token/', TokenObtainPairViewCustom.as_view(), name='token_obtain_pair'),
    path('register/', RegistroView.as_view(), name='registro'),
    path('email/verificar/', VerificarEmailView.as_view(), name='verificar-email'),
    path('email/reenviar/', ReenviarVerificacionView.as_view(), name='reenviar-verificacion'),
    path('password/recuperar/', RecuperarPasswordView.as_view(), name='recuperar-password'),
    path('password/restablecer/', RestablecerPasswordView.as_view(), name='restablecer-password'),
    path('usuarios/me/cambiar_password/', CambiarPasswordView.as_view(), name='cambiar-password'),
    path('usuarios/me/eliminar/', EliminarCuentaView.as_view(), name='eliminar-cuenta'),
    path('invitaciones/<str:codigo>/', InvitacionPorCodigoView.as_view(), name='invitacion-por-codigo'),
    path('partidos/<int:partido_id>/aceptar_invitacion/', AceptarInvitacionView.as_view(), name='aceptar-invitacion'),
    path('legal/versiones/', VersionesLegalesView.as_view(), name='legal-versiones'),
path('legal/aceptar/', AceptarLegalView.as_view(), name='legal-aceptar'),
]