from django.contrib.auth.models import AbstractUser
from django.db import models


class Prestador(models.Model):
    """Dueño del capital prestado (ej. Cartera A, Cartera B)."""

    nombre = models.CharField(max_length=100, unique=True)
    activo = models.BooleanField(default=True)

    class Meta:
        verbose_name = "Prestador"
        verbose_name_plural = "Prestadores"
        ordering = ["nombre"]

    def __str__(self) -> str:
        return self.nombre


class RolUsuario(models.TextChoices):
    ADMIN = "ADMIN", "Administrador (acceso total)"
    OPERADOR = "OPERADOR", "Operador (solo su cartera)"


class Usuario(AbstractUser):
    """Usuario del sistema con control de visibilidad por cartera (RN-07)."""

    rol = models.CharField(
        max_length=15,
        choices=RolUsuario.choices,
        default=RolUsuario.OPERADOR,
    )
    prestador = models.ForeignKey(
        Prestador,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="usuarios",
    )

    class Meta:
        verbose_name = "Usuario"
        verbose_name_plural = "Usuarios"

    @property
    def es_admin(self) -> bool:
        return bool(self.is_superuser or self.rol == RolUsuario.ADMIN)

    def puede_acceder_prestador(self, prestador_id: int) -> bool:
        if self.es_admin:
            return True
        return self.prestador_id == prestador_id


class IntentoFallidoLogin(models.Model):
    """Registro de intentos fallidos de acceso para bloqueo anti-fuerza bruta multi-worker."""

    ip = models.CharField(max_length=64, db_index=True)
    username = models.CharField(max_length=150, blank=True, db_index=True)
    creado_en = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        verbose_name = "Intento Fallido de Login"
        verbose_name_plural = "Intentos Fallidos de Login"
        ordering = ["-creado_en"]

    def __str__(self) -> str:
        return f"{self.ip} · {self.username or '-'} ({self.creado_en:%Y-%m-%d %H:%M:%S})"
