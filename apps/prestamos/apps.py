from django.apps import AppConfig
from django.db.backends.signals import connection_created


def _activar_sqlite_wal(sender, connection, **kwargs) -> None:
    """Habilita modo WAL y busy_timeout en SQLite para permitir lecturas y escrituras simultáneas."""
    if connection.vendor == "sqlite":
        nombre_db = str(connection.settings_dict.get("NAME", ""))
        if nombre_db and nombre_db != ":memory:" and "memorydb" not in nombre_db:
            with connection.cursor() as cursor:
                cursor.execute("PRAGMA journal_mode=WAL;")
                cursor.execute("PRAGMA synchronous=NORMAL;")
                cursor.execute("PRAGMA busy_timeout=20000;")
                cursor.execute("PRAGMA foreign_keys=ON;")


class PrestamosConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.prestamos"
    verbose_name = "Préstamos y Cuotas"

    def ready(self) -> None:
        connection_created.connect(_activar_sqlite_wal, dispatch_uid="sqlite_wal_impulso")
