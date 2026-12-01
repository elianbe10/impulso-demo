"""Migración íntegra y conciliada de la base local SQLite hacia PostgreSQL (Railway)."""

import json
import os
import secrets
import shutil
import subprocess
import sys
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db.models import Sum

from apps.auditoria.models import RegistroAuditoria
from apps.clientes.models import Cliente
from apps.cobranzas.models import Pago
from apps.prestamos.models import AjustePrestamo, Cuota, Prestamo
from apps.usuarios.models import Prestador, Usuario

APPS_DOMINIO = ["usuarios", "clientes", "prestamos", "cobranzas", "auditoria"]


def _obtener_metricas() -> dict[str, Any]:
    pagos_ars = Pago.objects.filter(anulado=False, moneda="ARS").aggregate(s=Sum("monto"))["s"] or Decimal("0.00")
    pagos_usd = Pago.objects.filter(anulado=False, moneda="USD").aggregate(s=Sum("monto"))["s"] or Decimal("0.00")
    cap_ars = Prestamo.objects.exclude(estado="ANULADO").filter(moneda="ARS").aggregate(s=Sum("capital"))["s"] or Decimal("0.00")
    return {
        "usuarios": Usuario.objects.count(),
        "prestadores": Prestador.objects.count(),
        "clientes": Cliente.objects.count(),
        "prestamos": Prestamo.objects.count(),
        "cuotas": Cuota.objects.count(),
        "ajustes": AjustePrestamo.objects.count(),
        "pagos": Pago.objects.count(),
        "auditorias": RegistroAuditoria.objects.count(),
        "pagos_ars": str(pagos_ars.quantize(Decimal("0.01"))),
        "pagos_usd": str(pagos_usd.quantize(Decimal("0.01"))),
        "cap_ars": str(cap_ars.quantize(Decimal("0.01"))),
    }


class Command(BaseCommand):
    help = "Respalda SQLite local, migra todos los datos a PostgreSQL (Railway), resetea secuencias y concilia al centavo."

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "--postgres-url",
            type=str,
            default="",
            help="URL pública de conexión a PostgreSQL (ej. postgresql://postgres:...@...railway.app:PORT/railway).",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        pg_url = (options["postgres_url"] or os.environ.get("POSTGRES_PUBLIC_URL", "")).strip()
        if not pg_url or not pg_url.startswith(("postgres://", "postgresql://")):
            raise CommandError(
                "Debés pasar --postgres-url con una cadena válida postgresql://... (DATABASE_PUBLIC_URL de Railway)."
            )

        base_dir = Path(settings.BASE_DIR)
        db_local = base_dir / "db.sqlite3"
        if not db_local.exists():
            raise CommandError(f"No se encontró la base local en {db_local}")

        backups_dir = base_dir / "backups"
        backups_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y-%m-%d_%H%M%S")

        # 1. Respaldo binario de SQLite antes de tocar nada
        copia_sqlite = backups_dir / f"prestamos_pre_railway_{stamp}.sqlite3"
        shutil.copy2(db_local, copia_sqlite)
        self.stdout.write(self.style.SUCCESS(f"[1/5] Backup local creado: {copia_sqlite.name}"))

        # 2. Métricas origen y volcado UTF-8 puro (sin contenttypes ni sesiones efímeras)
        metricas_origen = _obtener_metricas()
        json_dump = backups_dir / f"volcado_railway_{stamp}.json"
        with open(json_dump, "w", encoding="utf-8") as fh:
            call_command(
                "dumpdata",
                *APPS_DOMINIO,
                "--exclude=usuarios.intentofallidologin",
                indent=2,
                stdout=fh,
            )
        self.stdout.write(self.style.SUCCESS(f"[2/5] Volcado UTF-8 exportado: {json_dump.name}"))

        # Entorno aislado apuntando al PostgreSQL remoto
        env_pg = os.environ.copy()
        env_pg["DATABASE_URL"] = pg_url
        env_pg["DJANGO_SETTINGS_MODULE"] = "config.settings.prod"
        if not env_pg.get("DJANGO_SECRET_KEY") or env_pg["DJANGO_SECRET_KEY"].startswith(("dev-", "cambiar-")):
            env_pg["DJANGO_SECRET_KEY"] = secrets.token_urlsafe(48)

        def _run_manage(*manage_args: str, input_text: str | None = None) -> str:
            proc = subprocess.run(
                [sys.executable, str(base_dir / "manage.py"), *manage_args],
                cwd=str(base_dir),
                env=env_pg,
                input=input_text,
                text=True,
                capture_output=True,
                encoding="utf-8",
            )
            if proc.returncode != 0:
                raise CommandError(
                    f"Error ejecutando {' '.join(manage_args)}:\n{proc.stderr}\n{proc.stdout}"
                )
            return proc.stdout

        # Verificar que el PostgreSQL destino esté vacío para no pisar datos por accidente
        self.stdout.write("[3/5] Aplicando migraciones en PostgreSQL remoto...")
        _run_manage("migrate", "--noinput")

        chequeo_vacio = _run_manage(
            "shell",
            "-c",
            "from apps.prestamos.models import Prestamo; print(Prestamo.objects.count())",
        ).strip().splitlines()[-1]
        if int(chequeo_vacio) > 0:
            raise CommandError(
                f"El PostgreSQL destino ya contiene {chequeo_vacio} préstamos. Abortando por seguridad para no duplicar datos."
            )

        # 4. Cargar datos y sincronizar secuencias autoincrementales de PostgreSQL (sin requerir psql.exe)
        self.stdout.write("[4/5] Cargando cartera completa en PostgreSQL remoto...")
        _run_manage("loaddata", str(json_dump))

        sql_seq = _run_manage("sqlsequencereset", *APPS_DOMINIO)
        if sql_seq.strip():
            script_seq = (
                "import sys\n"
                "from django.db import connection\n"
                "sql = sys.stdin.read()\n"
                "with connection.cursor() as cur:\n"
                "    cur.execute(sql)\n"
            )
            _run_manage("shell", "-c", script_seq, input_text=sql_seq)

        # 5. Conciliación matemática exacta origen vs. destino
        self.stdout.write("[5/5] Verificando integridad y saldos exactos en la nube...")
        script_remoto = (
            "import json\n"
            "from apps.prestamos.management.commands.migrar_a_postgres import _obtener_metricas\n"
            "print(json.dumps(_obtener_metricas()))\n"
        )
        salida_remota = _run_manage("shell", "-c", script_remoto).strip().splitlines()[-1]
        metricas_destino = json.loads(salida_remota)

        diferencias = []
        self.stdout.write("\n=== CONCILIACIÓN SQLITE LOCAL vs POSTGRESQL RAILWAY ===")
        for clave, val_orig in metricas_origen.items():
            val_dest = metricas_destino.get(clave)
            ok = val_orig == val_dest
            marca = "OK" if ok else "DIF!"
            self.stdout.write(f"  [{marca}] {clave:<14}: Local={val_orig} | Nube={val_dest}")
            if not ok:
                diferencias.append((clave, val_orig, val_dest))
        self.stdout.write("=======================================================\n")

        if diferencias:
            raise CommandError(f"Se detectaron diferencias en la conciliación: {diferencias}")

        self.stdout.write(
            self.style.SUCCESS("Migración completada con 100% de exactitud matemática.")
        )
