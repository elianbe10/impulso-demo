"""Arranque de producción local endurecido (Backup diario + WhiteNoise + Waitress multihilo)."""

import logging
import os
import sys
from pathlib import Path


def iniciar() -> None:
    base_dir = Path(__file__).resolve().parent
    os.chdir(base_dir)
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.local_prod")

    carpeta_logs = base_dir / "logs"
    carpeta_logs.mkdir(exist_ok=True)
    ruta_log = carpeta_logs / "servidor.log"
    if sys.stdout is None:
        sys.stdout = open(ruta_log, "a", encoding="utf-8")  # noqa: SIM115
    if sys.stderr is None:
        sys.stderr = open(ruta_log, "a", encoding="utf-8")  # noqa: SIM115

    handlers: list[logging.Handler] = [logging.FileHandler(ruta_log, encoding="utf-8")]
    if sys.stderr:
        handlers.append(logging.StreamHandler(sys.stderr))
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        handlers=handlers,
    )
    logger = logging.getLogger("impulso")

    import django
    from django.core.management import call_command
    from django.core.wsgi import get_wsgi_application
    from waitress import serve

    django.setup()

    logger.info("Verificando respaldo diario automático en backups/...")
    call_command("backup_local", diario=True)

    logger.info("Sincronizando archivos estáticos (WhiteNoise)...")
    call_command("collectstatic", interactive=False, verbosity=0)

    host = os.environ.get("IMPULSO_HOST", "0.0.0.0").strip()
    port = int(os.environ.get("IMPULSO_PORT", "8085"))

    application = get_wsgi_application()
    logger.info("Servidor Impulso activo en http://%s:%s (Waitress 8 hilos, DEBUG=False)", host, port)
    serve(application, host=host, port=port, threads=8)


if __name__ == "__main__":
    iniciar()
