from datetime import timedelta

from django.conf import settings
from django.db import models
from django.utils import timezone

from apps.prestamos.models import Moneda

VENTANA_ANULACION_OPERADOR_HORAS = 48


class DestinoImputacion(models.TextChoices):
    CUOTA = "CUOTA", "Cuota programada"
    CAPITAL = "CAPITAL", "Devolución de capital"


class MedioPago(models.TextChoices):
    EFECTIVO = "EFECTIVO", "Efectivo"
    TRANSFERENCIA = "TRANSFERENCIA", "Transferencia"


class Pago(models.Model):
    """Entrega de dinero de un cliente contra un préstamo. Nunca se borra; se anula."""

    id_legacy = models.PositiveIntegerField(
        unique=True,
        null=True,
        blank=True,
        db_index=True,
        help_text="ID original de la hoja Pagos del Excel.",
    )
    prestamo = models.ForeignKey(
        "prestamos.Prestamo",
        on_delete=models.PROTECT,
        related_name="pagos",
    )
    fecha = models.DateField(db_index=True)
    monto = models.DecimalField(max_digits=14, decimal_places=2)
    moneda = models.CharField(max_length=3, choices=Moneda.choices)
    medio_pago = models.CharField(
        max_length=15,
        choices=MedioPago.choices,
        default=MedioPago.EFECTIVO,
        db_index=True,
        help_text="Medio por el que ingresó el cobro (RF-07).",
    )
    nota = models.CharField(max_length=255, blank=True)
    anulado = models.BooleanField(default=False, db_index=True)
    motivo_anulacion = models.CharField(max_length=255, blank=True)
    registrado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="pagos_registrados",
    )
    creado_en = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Pago"
        verbose_name_plural = "Pagos"
        ordering = ["-fecha", "-id"]

    def __str__(self) -> str:
        estado = " [ANULADO]" if self.anulado else ""
        return f"Pago #{self.id_legacy or self.id} — {self.moneda} {self.monto} ({self.fecha}){estado}"

    @property
    def dentro_ventana_operador(self) -> bool:
        """ABAC: True si fue registrado hace <= 48 hs y su fecha operativa no supera 2 días atrás."""
        ahora = timezone.now()
        hoy = timezone.localdate()
        reciente_creacion = (ahora - self.creado_en) <= timedelta(
            hours=VENTANA_ANULACION_OPERADOR_HORAS
        )
        reciente_fecha = (hoy - self.fecha).days <= 2
        return bool(reciente_creacion and reciente_fecha)


class Imputacion(models.Model):
    """Aplicación exacta de un pago a una cuota o a devolución de capital."""

    pago = models.ForeignKey(
        Pago,
        on_delete=models.CASCADE,
        related_name="imputaciones",
    )
    tipo_destino = models.CharField(
        max_length=10,
        choices=DestinoImputacion.choices,
        default=DestinoImputacion.CUOTA,
    )
    cuota = models.ForeignKey(
        "prestamos.Cuota",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="imputaciones",
    )
    monto = models.DecimalField(max_digits=14, decimal_places=2)

    class Meta:
        verbose_name = "Imputación"
        verbose_name_plural = "Imputaciones"

    def __str__(self) -> str:
        destino = f"Cuota {self.cuota.numero}" if self.cuota else "Capital"
        return f"{destino}: {self.monto}"
