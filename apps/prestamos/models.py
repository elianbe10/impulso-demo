from datetime import date
from decimal import Decimal

from django.conf import settings
from django.db import models
from django.utils import timezone

CERO = Decimal("0.00")


class Moneda(models.TextChoices):
    ARS = "ARS", "Pesos (ARS)"
    USD = "USD", "Dólares (USD)"
    EUR = "EUR", "Euros (EUR)"


class TipoPrestamo(models.TextChoices):
    CUOTA_FIJA = "CUOTA_FIJA", "Cuota fija"
    SOLO_INTERES = "SOLO_INTERES", "Solo interés"


class ModalidadPrestamo(models.TextChoices):
    DIARIO = "DIARIO", "Diario"
    SEMANAL = "SEMANAL", "Semanal"
    QUINCENAL = "QUINCENAL", "Quincenal"
    MENSUAL = "MENSUAL", "Mensual"
    X_DIAS = "X_DIAS", "Cada X días"


class EstadoPrestamo(models.TextChoices):
    ACTIVO = "ACTIVO", "Activo"
    CANCELADO = "CANCELADO", "Cancelado"
    REFINANCIADO = "REFINANCIADO", "Refinanciado"
    INCOBRABLE = "INCOBRABLE", "Incobrable"
    ANULADO = "ANULADO", "Anulado"


class ConceptoCuota(models.TextChoices):
    CUOTA = "CUOTA", "Cuota fija"
    INTERES = "INTERES", "Interés periódico"
    RECARGO = "RECARGO", "Recargo por mora"


class TipoAjuste(models.TextChoices):
    QUITA = "QUITA", "Quita / Descuento"
    RECARGO = "RECARGO", "Recargo por mora"


class EstadoCuota(models.TextChoices):
    PENDIENTE = "PENDIENTE", "Pendiente"
    VENCIDO = "VENCIDO", "Vencido"
    PARCIAL = "PARCIAL", "Parcial"
    PARCIAL_VENCIDO = "PARCIAL_VENCIDO", "Parcial vencido"
    PAGADO = "PAGADO", "Pagado"
    PAGADO_ATRASADO = "PAGADO_ATRASADO", "Pagado atrasado"


class Prestamo(models.Model):
    """Operación de préstamo otorgada a un cliente. Nunca se borra físicamente."""

    id_legacy = models.PositiveIntegerField(
        unique=True,
        null=True,
        blank=True,
        db_index=True,
        help_text="ID original de la hoja Préstamos del Excel.",
    )
    cliente = models.ForeignKey(
        "clientes.Cliente",
        on_delete=models.PROTECT,
        related_name="prestamos",
    )
    prestador = models.ForeignKey(
        "usuarios.Prestador",
        on_delete=models.PROTECT,
        related_name="prestamos",
    )
    fecha_otorgamiento = models.DateField(db_index=True)
    fecha_primera_cuota = models.DateField(
        null=True,
        blank=True,
        help_text="Fecha manual opcional para el 1° vencimiento (ej. día de cobro de sueldo, RF-05).",
    )
    capital = models.DecimalField(max_digits=14, decimal_places=2)
    moneda = models.CharField(max_length=3, choices=Moneda.choices, default=Moneda.ARS)
    tipo = models.CharField(
        max_length=15,
        choices=TipoPrestamo.choices,
        default=TipoPrestamo.CUOTA_FIJA,
    )
    modalidad = models.CharField(
        max_length=15,
        choices=ModalidadPrestamo.choices,
        default=ModalidadPrestamo.MENSUAL,
    )
    dias_periodo = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text="Obligatorio cuando la modalidad es 'Cada X días'.",
    )
    tasa_periodo = models.DecimalField(
        max_digits=7,
        decimal_places=4,
        default=Decimal("0.0000"),
        help_text="Fracción decimal por período (ej. 0.1250 = 12,5%).",
    )
    cantidad_cuotas = models.PositiveIntegerField(default=1)
    estado = models.CharField(
        max_length=15,
        choices=EstadoPrestamo.choices,
        default=EstadoPrestamo.ACTIVO,
        db_index=True,
    )
    observaciones = models.TextField(blank=True)
    motivo_anulacion = models.CharField(max_length=255, blank=True)
    prestamo_origen = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="renovaciones",
        help_text="Préstamo anterior absorbido por esta renovación o renegociación (RF-11).",
    )
    saldo_refinanciado = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        default=CERO,
        help_text="Saldo impago trasladado al nuevo préstamo al cerrar como REFINANCIADO.",
    )
    efectivo_en_mano = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Dinero nuevo real entregado en mano al originar/renovar.",
    )
    costo_capital_real = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Base real de capital propio pendiente de recupero (en renovaciones evita inflar o perder ganancia).",
    )
    creado_en = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Préstamo"
        verbose_name_plural = "Préstamos"
        ordering = ["-fecha_otorgamiento", "-id"]

    def __str__(self) -> str:
        ref = self.id_legacy or self.id
        return f"Préstamo #{ref} — {self.cliente} ({self.moneda} {self.capital})"

    @property
    def desembolso_real(self) -> Decimal:
        """Efectivo real salido de caja (en préstamos normales = capital; en renovaciones = efectivo_en_mano)."""
        if self.efectivo_en_mano is not None:
            return self.efectivo_en_mano
        return self.capital

    @property
    def base_costo_capital(self) -> Decimal:
        if self.costo_capital_real is not None:
            return self.costo_capital_real
        return self.capital

    @property
    def quitas_capital(self) -> Decimal:
        return sum(
            (a.monto_capital for a in self.ajustes.all() if a.tipo == TipoAjuste.QUITA),
            CERO,
        )

    @property
    def capital_pagado(self) -> Decimal:
        from apps.cobranzas.models import DestinoImputacion, Imputacion

        agg = Imputacion.objects.filter(
            pago__prestamo=self,
            pago__anulado=False,
            tipo_destino=DestinoImputacion.CAPITAL,
        ).aggregate(s=models.Sum("monto"))
        return agg["s"] or CERO

    @property
    def capital_pendiente(self) -> Decimal:
        if self.tipo != TipoPrestamo.SOLO_INTERES:
            return CERO
        if self.estado in (EstadoPrestamo.ANULADO, EstadoPrestamo.REFINANCIADO):
            return CERO
        return max(CERO, self.capital - self.capital_pagado - self.quitas_capital)

    @property
    def total_cuotas(self) -> Decimal:
        agg = self.cuotas.aggregate(s=models.Sum("importe"))
        return agg["s"] or CERO

    @property
    def total_a_cobrar(self) -> Decimal:
        if self.tipo == TipoPrestamo.SOLO_INTERES:
            return (self.capital - self.quitas_capital) + self.total_cuotas
        return self.total_cuotas

    @property
    def total_pagado(self) -> Decimal:
        agg = self.pagos.filter(anulado=False).aggregate(s=models.Sum("monto"))
        return agg["s"] or CERO

    @property
    def saldo_cuotas(self) -> Decimal:
        if self.estado in (EstadoPrestamo.ANULADO, EstadoPrestamo.REFINANCIADO):
            return CERO
        return sum((c.saldo for c in self.cuotas.all()), CERO)

    @property
    def deuda_total(self) -> Decimal:
        if self.estado in (EstadoPrestamo.ANULADO, EstadoPrestamo.REFINANCIADO):
            return CERO
        if self.tipo == TipoPrestamo.SOLO_INTERES:
            return self.capital_pendiente + self.saldo_cuotas
        return self.saldo_cuotas

    @property
    def ganancia_realizada(self) -> Decimal:
        """Réplica exacta de 'Ganancia (Yo)' preservando continuidad real en renovaciones (RF-11)."""
        if self.estado == EstadoPrestamo.ANULADO:
            return CERO
        pagado = self.total_pagado
        base = self.base_costo_capital
        if self.estado == EstadoPrestamo.REFINANCIADO:
            # Si lo cobrado no llegó a cubrir el capital propio, ese faltante pasó como base_costo_capital al nuevo préstamo
            return max(CERO, pagado - base)
        if self.tipo == TipoPrestamo.SOLO_INTERES:
            return pagado - self.capital_pagado
        return pagado - base

    @property
    def cuotas_restantes(self) -> int:
        if self.estado in (EstadoPrestamo.ANULADO, EstadoPrestamo.REFINANCIADO):
            return 0
        return sum(1 for c in self.cuotas.all() if c.saldo > CERO)


class Cuota(models.Model):
    """Cuota programada dentro de un préstamo. Saldos y estados se calculan (ADR-004)."""

    prestamo = models.ForeignKey(
        Prestamo,
        on_delete=models.CASCADE,
        related_name="cuotas",
    )
    numero = models.PositiveIntegerField()
    concepto = models.CharField(
        max_length=10,
        choices=ConceptoCuota.choices,
        default=ConceptoCuota.CUOTA,
    )
    fecha_vencimiento = models.DateField(db_index=True)
    importe = models.DecimalField(max_digits=14, decimal_places=2)
    observaciones = models.CharField(max_length=255, blank=True)
    listo_para_cobrar = models.BooleanField(
        default=False,
        db_index=True,
        help_text="Confirmado por el cliente: ya tiene el efectivo listo para cobrar.",
    )
    fecha_promesa = models.DateField(
        null=True,
        blank=True,
        db_index=True,
        help_text="Fecha prometida de pago sin alterar fecha_vencimiento original.",
    )
    nota_promesa = models.CharField(max_length=160, blank=True)
    generada_por_pago = models.ForeignKey(
        "cobranzas.Pago",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="cuotas_autogeneradas",
        help_text="Pago de interés que disparó la auto-generación de este período (RF-06).",
    )

    class Meta:
        verbose_name = "Cuota"
        verbose_name_plural = "Cuotas"
        ordering = ["prestamo_id", "numero"]
        constraints = [
            models.UniqueConstraint(
                fields=["prestamo", "numero"],
                name="uniq_cuota_por_prestamo",
            )
        ]

    def __str__(self) -> str:
        ref = self.prestamo.id_legacy or self.prestamo_id
        return f"Préstamo #{ref} — Cuota {self.numero}"

    @property
    def pagado(self) -> Decimal:
        # Soporta prefetch_related o consulta directa
        imputaciones_activas = [
            imp.monto for imp in self.imputaciones.all() if not imp.pago.anulado
        ]
        return sum(imputaciones_activas, CERO)

    @property
    def saldo(self) -> Decimal:
        return max(CERO, self.importe - self.pagado)

    @property
    def fecha_ultimo_pago(self) -> date | None:
        fechas = [imp.pago.fecha for imp in self.imputaciones.all() if not imp.pago.anulado]
        return max(fechas) if fechas else None

    def calcular_estado(self, hoy: date | None = None) -> str:
        fecha_ref = hoy or timezone.localdate()
        pagado = self.pagado
        if pagado >= self.importe:
            ultimo = self.fecha_ultimo_pago
            if ultimo and ultimo > self.fecha_vencimiento:
                return EstadoCuota.PAGADO_ATRASADO
            return EstadoCuota.PAGADO
        if pagado > CERO:
            if self.fecha_vencimiento < fecha_ref:
                return EstadoCuota.PARCIAL_VENCIDO
            return EstadoCuota.PARCIAL
        if self.fecha_vencimiento < fecha_ref:
            return EstadoCuota.VENCIDO
        return EstadoCuota.PENDIENTE

    @property
    def estado(self) -> str:
        return self.calcular_estado()

    def leyenda_dias(self, hoy: date | None = None) -> str:
        fecha_ref = hoy or timezone.localdate()
        if self.pagado >= self.importe:
            ultimo = self.fecha_ultimo_pago
            if ultimo and ultimo > self.fecha_vencimiento:
                return f"{(ultimo - self.fecha_vencimiento).days} días atraso"
            return "En término"
        delta = (self.fecha_vencimiento - fecha_ref).days
        if delta < 0:
            return f"{abs(delta)} días atraso"
        if delta == 0:
            return "Vence hoy"
        return f"Faltan {delta} días"


class AjustePrestamo(models.Model):
    """Quita (descuento acordado) o Recargo manual por mora con trazabilidad obligatoria (RF-09)."""

    prestamo = models.ForeignKey(
        Prestamo,
        on_delete=models.CASCADE,
        related_name="ajustes",
    )
    tipo = models.CharField(max_length=10, choices=TipoAjuste.choices, db_index=True)
    fecha = models.DateField(db_index=True)
    monto = models.DecimalField(max_digits=14, decimal_places=2)
    monto_capital = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        default=CERO,
        help_text="Porción de quita aplicada contra capital en préstamos Solo Interés.",
    )
    motivo = models.CharField(max_length=255)
    cuota_generada = models.OneToOneField(
        Cuota,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="ajuste_origen",
    )
    registrado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="ajustes_registrados",
    )
    creado_en = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Ajuste de préstamo"
        verbose_name_plural = "Ajustes de préstamos"
        ordering = ["-fecha", "-id"]

    def __str__(self) -> str:
        return f"{self.get_tipo_display()} — {self.prestamo.moneda} {self.monto} ({self.fecha})"
