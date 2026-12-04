"""Configuración endurecida para producción en nube (Railway + PostgreSQL + HTTPS)."""

import os

from django.core.exceptions import ImproperlyConfigured

from .base import *  # noqa: F403

DEBUG = False

_secret = os.environ.get("DJANGO_SECRET_KEY", "").strip()
if not _secret or _secret.startswith("dev-insecure") or _secret.startswith("cambiar-"):
    raise ImproperlyConfigured("DJANGO_SECRET_KEY real y aleatorio es obligatorio en producción.")
SECRET_KEY = _secret

if not os.environ.get("DATABASE_URL", "").strip():
    raise ImproperlyConfigured("DATABASE_URL (PostgreSQL) es obligatorio en producción.")

# Reconexión automática si PostgreSQL cierra conexiones inactivas
DATABASES["default"]["CONN_HEALTH_CHECKS"] = True  # noqa: F405

# Dominios permitidos: lee DJANGO_ALLOWED_HOSTS + dominio automático de Railway
_hosts_base = [
    "127.0.0.1",
    "localhost",
    ".up.railway.app",
    ".railway.internal",
]
_railway_domain = os.environ.get("RAILWAY_PUBLIC_DOMAIN", "").strip()
if _railway_domain:
    _hosts_base.append(_railway_domain)

_extra_hosts = [
    h.strip() for h in os.environ.get("DJANGO_ALLOWED_HOSTS", "").split(",") if h.strip()
]
ALLOWED_HOSTS = list(dict.fromkeys(_hosts_base + _extra_hosts))

# Orígenes CSRF confiables para HTTPS en Railway y dominios propios
_csrf_base = ["https://*.up.railway.app"]
if _railway_domain:
    _csrf_base.append(f"https://{_railway_domain}")

_extra_csrf = [
    o.strip() for o in os.environ.get("DJANGO_CSRF_TRUSTED_ORIGINS", "").split(",") if o.strip()
]
CSRF_TRUSTED_ORIGINS = list(dict.fromkeys(_csrf_base + _extra_csrf))

# Archivos estáticos comprimidos vía WhiteNoise
STORAGES = {
    "default": {
        "BACKEND": "django.core.files.storage.FileSystemStorage",
    },
    "staticfiles": {
        "BACKEND": "whitenoise.storage.CompressedStaticFilesStorage",
    },
}

# Terminación TLS detrás del proxy inverso de Railway
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
USE_X_FORWARDED_HOST = True
# Railway antepone un proxy: la IP del cliente es el último valor de X-Forwarded-For
PROXIES_CONFIABLES = int(os.environ.get("DJANGO_PROXIES_CONFIABLES", "1"))
SECURE_SSL_REDIRECT = True
# Permitir que el healthcheck interno HTTP de Railway (/salud/) responda 200 sin redirección 301
SECURE_REDIRECT_EXEMPT = [r"^salud/$"]

SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
SESSION_COOKIE_HTTPONLY = True
SECURE_HSTS_SECONDS = 31536000
SECURE_HSTS_INCLUDE_SUBDOMAINS = True
SECURE_HSTS_PRELOAD = True
SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = "DENY"
