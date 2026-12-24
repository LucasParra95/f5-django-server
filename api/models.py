from django.db import models
from django.core.validators import MinValueValidator, MaxValueValidator
from django.conf import settings
from django.db.models import Q
from api.texto import normalizar
from django.utils import timezone
import uuid
import secrets

# ============================================================================
# USUARIO
# ============================================================================
class Usuario(models.Model):
    """
    Modelo de Usuario. Puede ser:
    - Registrado: is_registered=True, tiene password_hash
    - Fantasma: is_registered=False, sin password (creado al aceptar invitación)
    """
    id = models.AutoField(primary_key=True)
    nombre = models.CharField(max_length=150)
    email = models.EmailField(unique=True)
    password_hash = models.CharField(max_length=255, null=True, blank=True)
    is_registered = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)
    # Sube al cambiar/restablecer la clave o dar de baja: invalida los tokens anteriores
    sesion_version = models.IntegerField(default=0)
    # Premium vigente mientras la fecha sea futura (se activa a mano hasta integrar los pagos)
    premium_hasta = models.DateTimeField(null=True, blank=True)
    eliminado_en = models.DateTimeField(null=True, blank=True)
    tyc_version_aceptada = models.CharField(max_length=20, null=True, blank=True)
    tyc_aceptado_en = models.DateTimeField(null=True, blank=True)
    privacidad_version_aceptada = models.CharField(max_length=20, null=True, blank=True)
    privacidad_aceptada_en = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    USERNAME_FIELD = 'email'  # Campo que usa para login
    REQUIRED_FIELDS = ['nombre']

    @property
    def is_authenticated(self):
        """Propiedad requerida por Django/DRF"""
        return self.is_registered

    @property
    def es_premium(self):
        return self.premium_hasta is not None and self.premium_hasta > timezone.now()

    @property
    def is_anonymous(self):
        """Propiedad requerida por Django/simplejwt"""
        return False

    @property
    def requiere_aceptacion_legal(self):
        return (
            self.tyc_version_aceptada != settings.TYC_VERSION
            or self.privacidad_version_aceptada != settings.PRIVACIDAD_VERSION
        )

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['email']),
        ]

    def save(self, *args, **kwargs):
        self.email = self.email.lower()
        super().save(*args, **kwargs)

    def __str__(self):
        estado = "Registrado" if self.is_registered else "Fantasma"
        return f"{self.nombre} ({self.email}) - {estado}"


# ============================================================================
# TOKEN DE EMAIL (verificación de registro y recuperación de contraseña)
# ============================================================================
class TokenEmail(models.Model):
    """
    Enlace de un solo uso enviado por email. Se guarda solo el hash del token.
    - registro: guarda nombre y clave hasheada; la cuenta se crea al confirmar.
    - recuperacion: apunta a la cuenta cuya clave se va a cambiar.
    """
    class Tipo(models.TextChoices):
        REGISTRO = 'registro', 'Verificación de registro'
        RECUPERACION = 'recuperacion', 'Recuperación de contraseña'

    id = models.AutoField(primary_key=True)
    tipo = models.CharField(max_length=20, choices=Tipo.choices)
    email = models.EmailField()
    usuario = models.ForeignKey(
        Usuario, on_delete=models.CASCADE, null=True, blank=True, related_name='tokens_email'
    )
    nombre = models.CharField(max_length=150, blank=True)
    tyc_version = models.CharField(max_length=20, blank=True)
    privacidad_version = models.CharField(max_length=20, blank=True)
    aceptado_en = models.DateTimeField(null=True, blank=True)
    password_hash = models.CharField(max_length=255, blank=True)
    token_hash = models.CharField(max_length=64, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)
    expira_en = models.DateTimeField()
    usado_en = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=['tipo', 'email'])]

    def vigente(self):
        return self.usado_en is None and self.expira_en > timezone.now()

    def __str__(self):
        return f"{self.get_tipo_display()} - {self.email}"


# ============================================================================
# LOCALIDAD
# ============================================================================
class Localidad(models.Model):
    """
    Entidad geográfica del catálogo, independiente del país y de la fuente de datos.
    La identidad es el id interno; (pais, fuente, codigo_externo) permite reimportar.
    """
    id = models.AutoField(primary_key=True)
    nombre = models.CharField(max_length=150)
    nombre_busqueda = models.CharField(max_length=150, editable=False)  # normalizado, para autocompletar
    pais = models.CharField(max_length=2)  # ISO 3166-1 alpha-2
    division_administrativa_1 = models.CharField(max_length=150, blank=True)  # provincia, estado, región
    division_administrativa_2 = models.CharField(max_length=150, blank=True)  # departamento, partido, municipio
    fuente = models.CharField(max_length=30, blank=True)  # georef, manual...
    codigo_externo = models.CharField(max_length=100, blank=True)
    latitud = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)  # centroide
    longitud = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['nombre']
        verbose_name_plural = 'localidades'
        indexes = [
            models.Index(fields=['pais', 'nombre_busqueda']),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=['pais', 'fuente', 'codigo_externo'],
                condition=~Q(codigo_externo=''),
                name='localidad_fuente_codigo_unico',
            ),
            models.CheckConstraint(
                condition=(Q(latitud__isnull=True, longitud__isnull=True)
                           | Q(latitud__isnull=False, longitud__isnull=False)),
                name='localidad_coordenadas_en_par',
            ),
            models.CheckConstraint(
                condition=Q(latitud__isnull=True) | Q(latitud__range=(-90, 90)),
                name='localidad_latitud_valida',
            ),
            models.CheckConstraint(
                condition=Q(longitud__isnull=True) | Q(longitud__range=(-180, 180)),
                name='localidad_longitud_valida',
            ),
        ]

    def save(self, *args, **kwargs):
        self.pais = (self.pais or '').upper()
        self.nombre_busqueda = normalizar(self.nombre)
        # update_or_create guarda solo los campos de `defaults`: los derivados deben ir siempre
        if kwargs.get('update_fields') is not None:
            kwargs['update_fields'] = {*kwargs['update_fields'], 'pais', 'nombre_busqueda'}
        super().save(*args, **kwargs)

        def __str__(self):
            return f"{self.nombre} ({self.pais})"

    
# ============================================================================
# CANCHA
# ============================================================================
class Cancha(models.Model):
    """
    Cancha de fútbol 5. La ubicación puede venir del catálogo (localidad_ref) o ser texto libre.
    Con localidad_ref, localidad/provincia/pais se copian del catálogo al guardar.
    """
    id = models.AutoField(primary_key=True)
    nombre = models.CharField(max_length=200)
    direccion = models.CharField(max_length=255)
    localidad = models.CharField(max_length=150)
    provincia = models.CharField(max_length=150, blank=True)  # provincia, estado o región (texto libre)
    pais = models.CharField(max_length=2)  # ISO alpha-2; sin default: el alta debe indicarlo
    localidad_ref = models.ForeignKey(
        Localidad, on_delete=models.PROTECT, null=True, blank=True, related_name='canchas'
    )
    # localidad normalizada (minúsculas, sin tildes): permite filtrar también las canchas sin localidad_ref
    localidad_clave = models.CharField(max_length=150, blank=True, default='', editable=False)
    latitud = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    longitud = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    telefono = models.CharField(max_length=20, null=True, blank=True)
    sitio_web = models.URLField(null=True, blank=True)
    activa = models.BooleanField(default=True)
    # La comisión vence sola: destacada = fecha futura. Se edita directo en la base de datos
    destacada_hasta = models.DateTimeField(null=True, blank=True)
    creado_por = models.ForeignKey(
        Usuario, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='canchas_creadas'
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['nombre', 'id']
        indexes = [
            models.Index(fields=['localidad', 'provincia']),
            models.Index(fields=['pais', 'localidad_clave']),
        ]
        constraints = [
            models.CheckConstraint(
                condition=(Q(latitud__isnull=True, longitud__isnull=True)
                           | Q(latitud__isnull=False, longitud__isnull=False)),
                name='cancha_coordenadas_en_par',
            ),
            models.CheckConstraint(
                condition=Q(latitud__isnull=True) | Q(latitud__range=(-90, 90)),
                name='cancha_latitud_valida',
            ),
            models.CheckConstraint(
                condition=Q(longitud__isnull=True) | Q(longitud__range=(-180, 180)),
                name='cancha_longitud_valida',
            ),
        ]

    def save(self, *args, **kwargs):
        if self.localidad_ref_id:
            ref = self.localidad_ref
            self.localidad = ref.nombre
            self.provincia = ref.division_administrativa_1
            self.pais = ref.pais
        self.pais = (self.pais or '').upper()
        self.localidad_clave = normalizar(self.localidad)
        # con update_fields, los campos derivados también deben guardarse
        if kwargs.get('update_fields') is not None:
            kwargs['update_fields'] = {
                *kwargs['update_fields'], 'localidad', 'provincia', 'pais', 'localidad_clave',
            }
        super().save(*args, **kwargs)

    @property
    def destacada(self):
        return self.destacada_hasta is not None and self.destacada_hasta > timezone.now()

    def __str__(self):
        return f"{self.nombre} - {self.localidad}"


# ============================================================================
# INVITACIÓN
# ============================================================================
class Invitacion(models.Model):
    """
    Modelo de Invitación. Puede ser 1:1 (único) o 1:N (periódica).
    El codigo_unico es lo que va en el link.
    """
    ESTADO_CHOICES = [
        ('activa', 'Activa'),
        ('cancelada', 'Cancelada'),
    ]

    id = models.AutoField(primary_key=True)
    partido = models.OneToOneField('Partido', on_delete=models.CASCADE, related_name='invitacion')
    codigo_unico = models.CharField(max_length=32, unique=True, db_index=True)
    estado = models.CharField(max_length=20, choices=ESTADO_CHOICES, default='activa')
    fecha_expiracion = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def save(self, *args, **kwargs):
        if not self.codigo_unico:
            # Generar código único si no existe
            self.codigo_unico = secrets.token_urlsafe(24)
        super().save(*args, **kwargs)

    def esta_activa(self):
        """Verifica si la invitación está activa y no expiró"""
        if self.estado != 'activa':
            return False
        if self.fecha_expiracion and timezone.now() > self.fecha_expiracion:
            return False
        return True

    def __str__(self):
        return f"Invitación {self.codigo_unico} - {self.partido.fecha_hora.strftime('%d/%m/%Y')}"


# ============================================================================
# PARTIDO
# ============================================================================
class Partido(models.Model):
    """
    Modelo de Partido. 
    - Puede ser único o semanal (periodicidad)
    - Tiene un organizador (Usuario)
    - Tiene cupo de jugadores
    - Los equipos se definen antes de cargar resultado (equipos_definidos)
    """
    class Estado(models.TextChoices):
        PROGRAMADO = 'programado', 'Programado'
        CANCELADO = 'cancelado', 'Cancelado'
    PERIODICIDAD_CHOICES = [
        ('unico', 'Único'),
        ('semanal', 'Semanal'),
    ]

    id = models.AutoField(primary_key=True)
    organizador = models.ForeignKey(Usuario, on_delete=models.CASCADE, related_name='partidos_creados')
    cancha = models.ForeignKey(Cancha, on_delete=models.PROTECT)
    fecha_hora = models.DateTimeField()
    cupo_total = models.IntegerField(validators=[MinValueValidator(4), MaxValueValidator(40)])  # Mínimo 4, máximo 40 jugadores
    periodicidad = models.CharField(max_length=20, choices=PERIODICIDAD_CHOICES, default='unico')
    equipos_definidos = models.BooleanField(default=False)
    cantidad_equipos = models.PositiveSmallIntegerField(
        choices=[(1, 'Un equipo (contra un rival externo)'), (2, 'Dos equipos')], default=2
    )
    # Vacío = nombre por defecto. Se editan por serie (acción `nombres_equipos`, solo premium)
    nombre_equipo_a = models.CharField(max_length=40, blank=True)
    nombre_equipo_b = models.CharField(max_length=40, blank=True)
    estado = models.CharField(max_length=20, choices=Estado.choices, default=Estado.PROGRAMADO)
    # Identifica a las instancias de un partido semanal (todas comparten la misma serie)
    serie = models.UUIDField(null=True, blank=True, db_index=True)
    # Resultado se accede via: partido_instance.resultado (reverse relation)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-fecha_hora']
        indexes = [
            models.Index(fields=['organizador', 'fecha_hora']),
            models.Index(fields=['fecha_hora']),
        ]

    def save(self, *args, **kwargs):
        if self.periodicidad == 'semanal' and self.serie is None:
            self.serie = uuid.uuid4()
        if self.cantidad_equipos == 1:
            self.equipos_definidos = True  # con un solo equipo no hay nada que definir
        super().save(*args, **kwargs)

    @property
    def cupo_por_equipo(self):
        """Con un solo equipo el cupo es de todo el grupo; con dos, la mitad por equipo."""
        return self.cupo_total if self.cantidad_equipos == 1 else self.cupo_total // 2

    @property
    def equipo_a_nombre(self):
        return self.nombre_equipo_a or ('Mi equipo' if self.cantidad_equipos == 1 else 'Equipo A')

    @property
    def equipo_b_nombre(self):
        return self.nombre_equipo_b or ('Rival' if self.cantidad_equipos == 1 else 'Equipo B')

    def cupo_disponible(self, equipo=None):
        """
        Retorna cantidad de lugares disponibles.
        Si equipo es 'A' o 'B', retorna disponibles en ese equipo.
        """
        cupo_equipo = self.cupo_por_equipo
        
        if equipo not in ['A', 'B']:
            # Retorna cupo total disponible
            participantes_activos = self.participaciones.filter(estado='activo').count()
            return max(0, self.cupo_total - participantes_activos)
        
        # Retorna cupo disponible en equipo específico
        participantes_equipo = self.participaciones.filter(
            estado='activo',
            equipo_asignado=equipo
        ).count()
        return max(0, cupo_equipo - participantes_equipo)

    def lista_espera_disponible(self):
        """True si la lista de espera admite más gente (hasta `cupo_total` jugadores en espera)."""
        return self.participaciones.filter(estado='en_espera').count() < self.cupo_total

    def __str__(self):
        return f"Partido {self.fecha_hora.strftime('%d/%m/%Y %H:%M')} - {self.cancha.nombre}"


# ============================================================================
# PARTICIPACIÓN EN PARTIDO
# ============================================================================
class ParticipacionPartido(models.Model):
    """
    Tabla de relación M2M entre Usuario y Partido.
    Controla: estado (activo/en_espera/baneado), equipo asignado, fecha de aceptación.
    """
    ESTADO_CHOICES = [
        ('activo', 'Activo'),
        ('en_espera', 'En Espera'),
        ('baneado', 'Baneado'),
    ]

    EQUIPO_CHOICES = [
        ('A', 'Equipo A'),
        ('B', 'Equipo B'),
    ]

    id = models.AutoField(primary_key=True)
    partido = models.ForeignKey(Partido, on_delete=models.CASCADE, related_name='participaciones')
    usuario = models.ForeignKey(Usuario, on_delete=models.CASCADE, related_name='participaciones')
    estado = models.CharField(max_length=20, choices=ESTADO_CHOICES, default='activo')
    equipo_asignado = models.CharField(max_length=1, choices=EQUIPO_CHOICES, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ('partido', 'usuario')
        ordering = ['created_at']
        indexes = [
            models.Index(fields=['partido', 'estado']),
            models.Index(fields=['usuario', 'estado']),
        ]

    def __str__(self):
        return f"{self.usuario.nombre} en {self.partido} - {self.get_estado_display()}"


# ============================================================================
# RESULTADO
# ============================================================================
class Resultado(models.Model):
    """
    Modelo de Resultado del Partido.
    - Un resultado por partido (unique)
    - Registra goles por equipo
    - Los goles por jugador van en EstadisticasPartido
    """
    id = models.AutoField(primary_key=True)
    partido = models.OneToOneField(Partido, on_delete=models.CASCADE, related_name='resultado')
    equipo_a_goles = models.IntegerField(validators=[MinValueValidator(0)])
    equipo_b_goles = models.IntegerField(validators=[MinValueValidator(0)])
    fecha_carga = models.DateTimeField(auto_now_add=True)
    cargado_por = models.ForeignKey(Usuario, on_delete=models.SET_NULL, null=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-fecha_carga']

    def diferencia_goles(self):
        """Retorna la diferencia de goles"""
        return abs(self.equipo_a_goles - self.equipo_b_goles)

    def equipo_ganador(self):
        """Retorna 'A', 'B', o 'Empate'"""
        if self.equipo_a_goles > self.equipo_b_goles:
            return 'A'
        elif self.equipo_b_goles > self.equipo_a_goles:
            return 'B'
        else:
            return 'Empate'

    def __str__(self):
        return f"Resultado {self.equipo_a_goles} - {self.equipo_b_goles} ({self.partido.fecha_hora.strftime('%d/%m/%Y')})"


# ============================================================================
# ESTADÍSTICAS POR JUGADOR EN PARTIDO
# ============================================================================
class EstadisticasPartido(models.Model):
    """
    Estadísticas individuales de un jugador en un partido específico.
    Todos los campos son opcionales.
    """
    id = models.AutoField(primary_key=True)
    resultado = models.ForeignKey(Resultado, on_delete=models.CASCADE, related_name='estadisticas')
    usuario = models.ForeignKey(Usuario, on_delete=models.CASCADE, related_name='estadisticas_partidos')
    goles = models.IntegerField(null=True, blank=True, validators=[MinValueValidator(0)])
    tarjetas_amarillas = models.IntegerField(null=True, blank=True, validators=[MinValueValidator(0), MaxValueValidator(2)])
    tarjetas_rojas = models.IntegerField(null=True, blank=True, validators=[MinValueValidator(0), MaxValueValidator(1)])
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = ('resultado', 'usuario')
        ordering = ['-resultado__fecha_carga']
        indexes = [
            models.Index(fields=['usuario', 'resultado']),
        ]

    def __str__(self):
        stats = []
        if self.goles is not None:
            stats.append(f"{self.goles} goles")
        if self.tarjetas_amarillas is not None:
            stats.append(f"{self.tarjetas_amarillas} amarillas")
        if self.tarjetas_rojas is not None:
            stats.append(f"{self.tarjetas_rojas} rojas")
        
        stats_str = ", ".join(stats) if stats else "Sin estadísticas"
        return f"{self.usuario.nombre} - {stats_str}"


# ============================================================================
# NOTIFICACIÓN
# ============================================================================
class Notificacion(models.Model):
    class Tipo(models.TextChoices):
        PARTIDO_MODIFICADO = 'partido_modificado', 'Partido modificado'
        PARTIDO_CANCELADO = 'partido_cancelado', 'Partido cancelado'
        RESULTADO_CARGADO = 'resultado_cargado', 'Resultado cargado'
        PARTICIPANTE_NUEVO = 'participante_nuevo', 'Nuevo participante'
        CAMBIO_EQUIPO = 'cambio_equipo', 'Cambio de equipo'
        BANEADO = 'baneado', 'Has sido baneado'
        PROMOVIDO = 'promovido', 'Pasaste de la lista de espera a jugar'
        OTRO = 'otro', 'Otro'

    id = models.AutoField(primary_key=True)
    usuario = models.ForeignKey(Usuario, on_delete=models.CASCADE, related_name='notificaciones')
    partido = models.ForeignKey(Partido, on_delete=models.CASCADE, related_name='notificaciones')
    tipo = models.CharField(max_length=50, choices=Tipo.choices)
    mensaje = models.TextField()
    leida = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['usuario', 'leida']),
        ]

    def __str__(self):
        return f"Notificación para {self.usuario.nombre} - {self.get_tipo_display()}"


