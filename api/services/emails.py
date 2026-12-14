import json
import logging
import urllib.error
import urllib.request

from django.conf import settings

logger = logging.getLogger(__name__)

RESEND_URL = 'https://api.resend.com/emails'


def enviar_email(destinatario, asunto, texto, html=None):
    """
    Envía un email con Resend. Devuelve True si salió, False si falló (no lanza excepciones:
    un problema de envío no debe romper el registro ni la recuperación de contraseña).
    Sin RESEND_API_KEY (desarrollo) no envía nada: imprime el mensaje en el log.
    """
    if not settings.RESEND_API_KEY:
        logger.warning('RESEND_API_KEY no configurada. Email para %s (%s):\n%s', destinatario, asunto, texto)
        return True

    carga = {
        'from': settings.EMAIL_REMITENTE,
        'to': [destinatario],
        'subject': asunto,
        'text': texto,
    }
    if html:
        carga['html'] = html

    pedido = urllib.request.Request(
        RESEND_URL,
        data=json.dumps(carga).encode('utf-8'),
        headers={
            'Authorization': f'Bearer {settings.RESEND_API_KEY}',
            'Content-Type': 'application/json',
            'User-Agent': 'f5club/1.0',
        },
        method='POST',
    )
    try:
        with urllib.request.urlopen(pedido, timeout=10) as respuesta:
            return 200 <= respuesta.status < 300
    except urllib.error.HTTPError as e:
        logger.error('Resend rechazó el email (%s): %s', e.code, e.read().decode('utf-8', 'replace'))
    except (urllib.error.URLError, TimeoutError) as e:
        logger.error('No se pudo contactar a Resend: %s', e)
    return False