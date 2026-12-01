"""Configura el esquema Scoped RBAC de 3 usuarios demo: admin, operador_a y operador_b."""

import secrets
from typing import Any

from django.core.management.base import BaseCommand
from django.db import transaction

from apps.usuarios.models import Prestador, RolUsuario, Usuario


class Command(BaseCommand):
    help = "Configura los 3 usuarios (admin, operador_a, operador_b) con aislamiento por cartera."

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "--clave-provisoria",
            type=str,
            default="",
            help="Clave provisoria opcional para usuarios recién creados (si se omite, genera una aleatoria).",
        )

    @transaction.atomic
    def handle(self, *args: Any, **options: Any) -> None:
        p_a, _ = Prestador.objects.get_or_create(nombre="Cartera A (Demo)")
        p_b, _ = Prestador.objects.get_or_create(nombre="Cartera B (Demo)")
        clave_base = options["clave_provisoria"].strip()

        definiciones = [
            {
                "username": "admin",
                "first_name": "Administrador",
                "last_name": "Sistema",
                "rol": RolUsuario.ADMIN,
                "prestador": p_a,
                "is_staff": True,
                "is_superuser": True,
            },
            {
                "username": "operador_a",
                "first_name": "Operador",
                "last_name": "Cartera A",
                "rol": RolUsuario.OPERADOR,
                "prestador": p_a,
                "is_staff": False,
                "is_superuser": False,
            },
            {
                "username": "operador_b",
                "first_name": "Operador",
                "last_name": "Cartera B",
                "rol": RolUsuario.OPERADOR,
                "prestador": p_b,
                "is_staff": False,
                "is_superuser": False,
            },
        ]

        self.stdout.write("\n=== CONFIGURACIÓN SCOPED RBAC (3 USUARIOS) ===")
        for d in definiciones:
            uname = d["username"]
            user, creado = Usuario.objects.update_or_create(
                username=uname,
                defaults={
                    "first_name": d["first_name"],
                    "last_name": d["last_name"],
                    "rol": d["rol"],
                    "prestador": d["prestador"],
                    "is_staff": d["is_staff"],
                    "is_superuser": d["is_superuser"],
                    "is_active": True,
                },
            )
            if creado or clave_base:
                nueva_clave = clave_base or f"Impulso-{secrets.token_hex(4)}"
                user.set_password(nueva_clave)
                user.save(update_fields=["password"])
                self.stdout.write(
                    self.style.SUCCESS(
                        f"  [OK] {uname:<8} | rol={user.rol:<8} | cartera={user.prestador} | clave provisoria: {nueva_clave}"
                    )
                )
            else:
                self.stdout.write(
                    f"  [OK] {uname:<8} | rol={user.rol:<8} | cartera={user.prestador} | (conserva clave actual)"
                )

        desactivados = Usuario.objects.filter(username="operador", is_active=True).update(
            is_active=False
        )
        if desactivados:
            self.stdout.write(
                self.style.WARNING("  [SEGURIDAD] Usuario genérico 'operador' desactivado.")
            )
        self.stdout.write("===============================================\n")
