from django.contrib import admin

from .models import AjustePrestamo, Cuota, Prestamo


class CuotaInline(admin.TabularInline):
    model = Cuota
    extra = 0
    readonly_fields = ("pagado_display", "saldo_display", "estado_display")
    fields = (
        "numero",
        "concepto",
        "fecha_vencimiento",
        "importe",
        "pagado_display",
        "saldo_display",
        "estado_display",
    )

    @admin.display(description="Pagado")
    def pagado_display(self, obj: Cuota) -> str:
        return f"{obj.pagado:,.2f}" if obj.pk else "-"

    @admin.display(description="Saldo")
    def saldo_display(self, obj: Cuota) -> str:
        return f"{obj.saldo:,.2f}" if obj.pk else "-"

    @admin.display(description="Estado")
    def estado_display(self, obj: Cuota) -> str:
        return obj.estado if obj.pk else "-"


@admin.register(Prestamo)
class PrestamoAdmin(admin.ModelAdmin):
    list_display = (
        "id_legacy",
        "cliente",
        "prestador",
        "moneda",
        "capital",
        "tipo",
        "modalidad",
        "estado",
        "deuda_display",
    )
    list_filter = ("estado", "moneda", "tipo", "modalidad", "prestador")
    search_fields = (
        "id_legacy",
        "cliente__apellido",
        "cliente__nombre",
        "cliente__codigo_legacy",
    )
    inlines = [CuotaInline]

    @admin.display(description="Deuda actual")
    def deuda_display(self, obj: Prestamo) -> str:
        return f"{obj.moneda} {obj.deuda_total:,.2f}"


@admin.register(AjustePrestamo)
class AjustePrestamoAdmin(admin.ModelAdmin):
    list_display = ("id", "prestamo", "tipo", "fecha", "monto", "motivo", "registrado_por")
    list_filter = ("tipo", "fecha")
    search_fields = ("prestamo__cliente__apellido", "prestamo__cliente__nombre", "motivo")
