from django.contrib import admin
from django.contrib.auth.admin import UserAdmin

from .models import IntentoFallidoLogin, Prestador, Usuario


@admin.register(Prestador)
class PrestadorAdmin(admin.ModelAdmin):
    list_display = ("id", "nombre", "activo")
    list_filter = ("activo",)
    search_fields = ("nombre",)


@admin.register(Usuario)
class UsuarioAdmin(UserAdmin):
    list_display = ("username", "email", "rol", "prestador", "is_staff", "is_active")
    list_filter = ("rol", "prestador", "is_staff", "is_active")
    fieldsets = UserAdmin.fieldsets + (
        ("Permisos de Cartera", {"fields": ("rol", "prestador")}),
    )
    add_fieldsets = UserAdmin.add_fieldsets + (
        ("Permisos de Cartera", {"fields": ("rol", "prestador")}),
    )


@admin.register(IntentoFallidoLogin)
class IntentoFallidoLoginAdmin(admin.ModelAdmin):
    list_display = ("creado_en", "ip", "username")
    list_filter = ("creado_en",)
    search_fields = ("ip", "username")
    readonly_fields = ("ip", "username", "creado_en")
