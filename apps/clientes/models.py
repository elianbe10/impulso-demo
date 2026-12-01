import re

from django.db import models


class Cliente(models.Model):
    """Persona que recibe préstamos. Baja lógica mediante `activo`."""

    codigo_legacy = models.CharField(
        max_length=20,
        unique=True,
        null=True,
        blank=True,
        db_index=True,
        help_text="Código original del Excel (ej. Cli_002).",
    )
    apellido = models.CharField(max_length=120, db_index=True)
    nombre = models.CharField(max_length=120, blank=True)
    dni = models.CharField(max_length=25, blank=True, db_index=True)
    telefono = models.CharField(max_length=40, blank=True)
    domicilio = models.CharField(max_length=255, blank=True)
    observaciones = models.TextField(blank=True)
    prestador = models.ForeignKey(
        "usuarios.Prestador",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="clientes_propios",
        help_text="Cartera propietaria del alta del cliente.",
    )
    recomendado_por = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="recomendados",
        help_text="Cliente existente del padrón que recomendó a esta persona (RF-02).",
    )
    referencia_externa = models.CharField(
        max_length=120,
        blank=True,
        help_text="Nombre o vínculo del recomendador cuando no es cliente del padrón.",
    )
    activo = models.BooleanField(default=True)
    creado_en = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Cliente"
        verbose_name_plural = "Clientes"
        ordering = ["apellido", "nombre"]

    @property
    def nombre_completo(self) -> str:
        if self.nombre:
            return f"{self.apellido}, {self.nombre}"
        return self.apellido

    @property
    def etiqueta_recomendador(self) -> str:
        if self.recomendado_por_id and self.recomendado_por:
            return self.recomendado_por.nombre_completo
        return self.referencia_externa or ""

    @property
    def telefono_whatsapp(self) -> str:
        digitos = re.sub(r"\D", "", self.telefono or "")
        if not digitos:
            return ""
        if digitos.startswith("54"):
            return digitos
        if digitos.startswith("0"):
            digitos = digitos.lstrip("0")
        return f"549{digitos}"

    def __str__(self) -> str:
        return self.nombre_completo
