from django.contrib import admin

from .models import Cliente


@admin.register(Cliente)
class ClienteAdmin(admin.ModelAdmin):
    list_display = ("codigo_legacy", "apellido", "nombre", "dni", "telefono", "recomendado_por", "activo")
    list_filter = ("activo", "prestador")
    search_fields = ("codigo_legacy", "apellido", "nombre", "dni", "telefono", "referencia_externa")
    autocomplete_fields = ("recomendado_por",)
