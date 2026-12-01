"""Respaldo local consistente de SQLite con rotación automática (Regla 3-2-1, RNF-04)."""

import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


def ejecutar_backup_sqlite(
    *,
    db_origen: Path,
    carpeta_destino: Path,
    diario: bool = False,
    retener_dias: int = 30,
) -> tuple[Path, int]:
    """Copia atómica vía sqlite3.backup() (segura aun con servidor abierto) y poda copias viejas."""
    if not db_origen.exists():
        raise CommandError(f"No se encontró la base SQLite en: {db_origen}")

    carpeta_destino.mkdir(parents=True, exist_ok=True)
    ahora = datetime.now()
    sufijo = ahora.strftime("%Y-%m-%d") if diario else ahora.strftime("%Y-%m-%d_%H%M%S")
    ruta_backup = carpeta_destino / f"prestamos_{sufijo}.sqlite3"

    # Si es modo diario y ya se hizo el backup de hoy, no lo pisa innecesariamente
    if not (diario and ruta_backup.exists() and ruta_backup.stat().st_size > 0):
        with sqlite3.connect(str(db_origen)) as conn_src:
            with sqlite3.connect(str(ruta_backup)) as conn_dst:
                conn_src.backup(conn_dst)

    # Rotación: eliminar copias locales con más de `retener_dias` días
    limite = ahora - timedelta(days=retener_dias)
    eliminados = 0
    for arch in carpeta_destino.glob("prestamos_*.sqlite3"):
        mtime = datetime.fromtimestamp(arch.stat().st_mtime)
        if mtime < limite and arch != ruta_backup:
            arch.unlink(missing_ok=True)
            eliminados += 1

    return ruta_backup, eliminados


class Command(BaseCommand):
    help = "Genera una copia de seguridad atómica local de db.sqlite3 en backups/ con rotación."

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "--diario",
            action="store_true",
            help="Guarda un único snapshot por día (ideal para ejecutar al iniciar el servidor).",
        )
        parser.add_argument(
            "--retener-dias",
            type=int,
            default=30,
            help="Cantidad de días de copias locales a conservar (default: 30).",
        )
        parser.add_argument(
            "--destino",
            type=str,
            default="",
            help="Carpeta destino opcional (por defecto: BASE_DIR / 'backups').",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        motor = settings.DATABASES["default"]["ENGINE"]
        if "sqlite3" not in motor:
            self.stdout.write(
                self.style.WARNING("La base activa no es SQLite; usar pg_dump en PostgreSQL.")
            )
            return

        db_origen = Path(settings.DATABASES["default"]["NAME"])
        carpeta = (
            Path(options["destino"])
            if options["destino"]
            else Path(settings.BASE_DIR) / "backups"
        )
        ruta_final, podados = ejecutar_backup_sqlite(
            db_origen=db_origen,
            carpeta_destino=carpeta,
            diario=bool(options["diario"]),
            retener_dias=int(options["retener_dias"]),
        )
        tam_kb = ruta_final.stat().st_size / 1024
        self.stdout.write(
            self.style.SUCCESS(
                f"[BACKUP OK] {ruta_final.name} ({tam_kb:,.1f} KB) | antiguos rotados: {podados}"
            )
        )
