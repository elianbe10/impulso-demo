from django.contrib import admin
from django.http import HttpRequest

from .models import RegistroAuditoria


@admin.register(RegistroAuditoria)
class RegistroAuditoriaAdmin(admin.ModelAdmin):
    list_display = ("fecha_hora", "accion", "entidad", "entidad_id", "usuario", "motivo")
    list_filter = ("accion", "entidad")
    search_fields = ("entidad", "entidad_id", "motivo", "usuario__username")
    readonly_fields = (
        "usuario",
        "fecha_hora",
        "accion",
        "entidad",
        "entidad_id",
        "motivo",
        "antes",
        "despues",
    )

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj: object = None) -> bool:
        return False

    def has_delete_permission(self, request: HttpRequest, obj: object = None) -> bool:
        return False
