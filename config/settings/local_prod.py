"""Configuración endurecida de producción local / red privada cifrada (Tailscale + Waitress)."""

import os

from django.core.exceptions import ImproperlyConfigured

from .base import *  # noqa: F403

DEBUG = False

_secret = os.environ.get("DJANGO_SECRET_KEY", "").strip()
if not _secret or _secret.startswith("dev-insecure") or _secret.startswith("cambiar-"):
    raise ImproperlyConfigured(
        "Configurá un DJANGO_SECRET_KEY real en prestamos-app/.env antes de iniciar en modo producción."
    )
SECRET_KEY = _secret

ALLOWED_HOSTS = [
    h.strip()
    for h in os.environ.get(
        "DJANGO_ALLOWED_HOSTS",
        "127.0.0.1,localhost,192.168.100.139,*.ts.net,*",
    ).split(",")
    if h.strip()
]

CSRF_TRUSTED_ORIGINS = [
    o.strip()
    for o in os.environ.get(
        "DJANGO_CSRF_TRUSTED_ORIGINS",
        "http://127.0.0.1:8085,http://localhost:8085,http://192.168.100.139:8085,http://*.ts.net:8085,https://*.ts.net,http://*.local:8085",
    ).split(",")
    if o.strip()
]

SESSION_COOKIE_HTTPONLY = True
SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = "DENY"
