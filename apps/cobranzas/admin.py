from django.contrib import admin

from .models import Imputacion, Pago


class ImputacionInline(admin.TabularInline):
    model = Imputacion
    extra = 0


@admin.register(Pago)
class PagoAdmin(admin.ModelAdmin):
    list_display = ("id_legacy", "prestamo", "fecha", "moneda", "monto", "medio_pago", "anulado", "registrado_por")
    list_filter = ("anulado", "medio_pago", "moneda", "fecha")
    search_fields = (
        "id_legacy",
        "prestamo__id_legacy",
        "prestamo__cliente__apellido",
        "prestamo__cliente__nombre",
    )
    inlines = [ImputacionInline]
