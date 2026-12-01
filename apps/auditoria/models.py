from django.conf import settings
from django.db import models


class AccionAuditoria(models.TextChoices):
    CREAR = "CREAR", "Crear"
    MODIFICAR = "MODIFICAR", "Modificar"
    ANULAR = "ANULAR", "Anular"
    IMPORTAR = "IMPORTAR", "Importar desde Excel"


class RegistroAuditoria(models.Model):
    """Registro inmutable de altas, modificaciones y anulaciones."""

    usuario = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="auditorias",
    )
    fecha_hora = models.DateTimeField(auto_now_add=True, db_index=True)
    accion = models.CharField(max_length=20, choices=AccionAuditoria.choices)
    entidad = models.CharField(max_length=60, db_index=True)
    entidad_id = models.PositiveIntegerField(db_index=True)
    motivo = models.CharField(max_length=255, blank=True)
    antes = models.JSONField(null=True, blank=True)
    despues = models.JSONField(null=True, blank=True)

    class Meta:
        verbose_name = "Registro de Auditoría"
        verbose_name_plural = "Registros de Auditoría"
        ordering = ["-fecha_hora", "-id"]

    def __str__(self) -> str:
        return f"[{self.fecha_hora:%Y-%m-%d %H:%M}] {self.accion} {self.entidad}#{self.entidad_id}"
