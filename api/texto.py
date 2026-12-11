import unicodedata


def normalizar(texto):
    """Minúsculas, sin tildes y con espacios simples: ' Río  NEGRO ' -> 'rio negro'."""
    sin_tildes = ''.join(
        c for c in unicodedata.normalize('NFKD', texto or '') if not unicodedata.combining(c)
    )
    return ' '.join(sin_tildes.lower().split())