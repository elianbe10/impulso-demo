"""Genera datos ficticios seguros para desarrollo local (07 - Seguridad y Backups)."""

from datetime import timedelta
from decimal import Decimal
from typing import Any

from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from apps.clientes.models import Cliente
from apps.cobranzas.services.registrar_pago import registrar_pago
from apps.prestamos.models import ModalidadPrestamo, Moneda, TipoPrestamo
from apps.prestamos.services.calculadora import crear_prestamo
from apps.usuarios.models import Prestador, RolUsuario, Usuario


class Command(BaseCommand):
    help = "Carga usuarios y préstamos ficticios de demostración para probar la interfaz."

    @transaction.atomic
    def handle(self, *args: Any, **options: Any) -> None:
        hoy = timezone.localdate()

        op_principal, _ = Prestador.objects.get_or_create(nombre="Cartera Principal (Demo)")
        op_secundaria, _ = Prestador.objects.get_or_create(nombre="Cartera Secundaria (Demo)")

        admin_user, creado_a = Usuario.objects.get_or_create(
            username="admin",
            defaults={
                "first_name": "Administrador",
                "rol": RolUsuario.ADMIN,
                "prestador": op_principal,
                "is_staff": True,
                "is_superuser": True,
            },
        )
        if creado_a:
            admin_user.set_password("demo1234")
            admin_user.save()

        operador_user, creado_o = Usuario.objects.get_or_create(
            username="operador",
            defaults={
                "first_name": "Operador Calle",
                "rol": RolUsuario.OPERADOR,
                "prestador": op_principal,
            },
        )
        if creado_o:
            operador_user.set_password("demo1234")
            operador_user.save()

        if Cliente.objects.filter(codigo_legacy__startswith="DEMO_").exists():
            self.stdout.write(self.style.NOTICE("Los datos demo ya estaban cargados."))
            return

        c1 = Cliente.objects.create(
            codigo_legacy="DEMO_001",
            apellido="Gómez",
            nombre="Martín (Demo)",
            dni="30111222",
            telefono="3515550101",
            domicilio="Av. Colón 1200",
        )
        c2 = Cliente.objects.create(
            codigo_legacy="DEMO_002",
            apellido="Peralta",
            nombre="Lucía (Demo)",
            dni="34222333",
            telefono="3515550102",
            domicilio="Bv. San Juan 450",
        )
        c3 = Cliente.objects.create(
            codigo_legacy="DEMO_003",
            apellido="Sosa",
            nombre="Roberto (Demo)",
            dni="28333444",
            telefono="3515550103",
            domicilio="Duarte Quirós 2100",
        )
        c4 = Cliente.objects.create(
            codigo_legacy="DEMO_004",
            apellido="Navarro",
            nombre="Valeria (Demo)",
            dni="37444555",
            telefono="3515550104",
            domicilio="Recta Martinolli 5400",
        )

        # 1. Cuota que VENCE HOY
        crear_prestamo(
            cliente=c1,
            prestador=op_principal,
            capital=Decimal("200000"),
            tasa_periodo=Decimal("0.30"),
            cantidad_cuotas=1,
            modalidad=ModalidadPrestamo.SEMANAL,
            fecha_otorgamiento=hoy - timedelta(days=7),
            usuario=admin_user,
        )

        # 2. Cuota VENCIDA (hace 4 días)
        crear_prestamo(
            cliente=c2,
            prestador=op_principal,
            capital=Decimal("300000"),
            tasa_periodo=Decimal("0.15"),
            cantidad_cuotas=2,
            modalidad=ModalidadPrestamo.QUINCENAL,
            fecha_otorgamiento=hoy - timedelta(days=19),
            usuario=admin_user,
        )

        # 3. Cuota que vence en 3 días (esta semana) con pago parcial previo
        p3 = crear_prestamo(
            cliente=c3,
            prestador=op_principal,
            capital=Decimal("400000"),
            tasa_periodo=Decimal("0.25"),
            cantidad_cuotas=2,
            modalidad=ModalidadPrestamo.SEMANAL,
            fecha_otorgamiento=hoy - timedelta(days=4),
            usuario=admin_user,
        )
        registrar_pago(
            prestamo=p3,
            monto=Decimal("100000"),
            fecha=hoy - timedelta(days=1),
            usuario=admin_user,
            nota="Entrega a cuenta",
        )

        # 4. Préstamo en USD Solo Interés
        crear_prestamo(
            cliente=c4,
            prestador=op_secundaria,
            capital=Decimal("5000"),
            moneda=Moneda.USD,
            tipo=TipoPrestamo.SOLO_INTERES,
            tasa_periodo=Decimal("0.05"),
            cantidad_cuotas=1,
            modalidad=ModalidadPrestamo.MENSUAL,
            fecha_otorgamiento=hoy - timedelta(days=25),
            usuario=admin_user,
        )

        self.stdout.write(
            self.style.SUCCESS(
                "Datos demo creados. Usuarios de prueba: 'admin' / 'demo1234' y 'operador' / 'demo1234'."
            )
        )
