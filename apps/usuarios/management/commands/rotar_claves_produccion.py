"""Genera contraseñas únicas de alta entropía para todos los usuarios activos e invalida sesiones previas."""

import secrets
import string
from typing import Any

from django.contrib.sessions.models import Session
from django.core.management.base import BaseCommand
from django.db import transaction

from apps.usuarios.models import Usuario


def _generar_clave_fuerte() -> str:
    """Genera una clave de 16 caracteres fácil de leer sin caracteres ambiguos (0/O, 1/l/I)."""
    alfabeto = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789"
    bloque1 = "".join(secrets.choice(alfabeto) for _ in range(5))
    bloque2 = "".join(secrets.choice(alfabeto) for _ in range(5))
    digitos = "".join(secrets.choice(string.digits) for _ in range(2))
    return f"Imp!{bloque1}-{bloque2}{digitos}"


class Command(BaseCommand):
    help = "Rota las contraseñas de todos los usuarios activos a claves únicas fuertes (Argon2) y cierra sesiones abiertas."

    @transaction.atomic
    def handle(self, *args: Any, **options: Any) -> None:
        usuarios = Usuario.objects.filter(is_active=True).order_by("username")
        self.stdout.write("\n=== NUEVAS CREDENCIALES FUERTES DE PRODUCCIÓN ===")
        for u in usuarios:
            nueva = _generar_clave_fuerte()
            u.set_password(nueva)
            u.save(update_fields=["password"])
            self.stdout.write(
                self.style.SUCCESS(f"  Usuario: {u.username:<10} | Contraseña: {nueva}")
            )

        Session.objects.all().delete()
        self.stdout.write("-------------------------------------------------")
        self.stdout.write("  Todas las sesiones previas fueron invalidadas.")
        self.stdout.write("=================================================\n")
