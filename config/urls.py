import os

from django.contrib import admin
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.urls import include, path
from django.views.generic import RedirectView

admin.site.site_header = "Sistema de Préstamos — Administración"
admin.site.site_title = "Préstamos Admin"
admin.site.index_title = "Panel de Control e Inspección"

ADMIN_PATH = os.environ.get("DJANGO_ADMIN_PATH", "gestion-interna/")

_SW_JS = (
    "self.addEventListener('install', () => self.skipWaiting());\n"
    "self.addEventListener('activate', e => e.waitUntil(self.clients.claim()));\n"
    "self.addEventListener('fetch', () => {});\n"
)

_ROBOTS_TXT = "User-agent: *\nDisallow: /\n"


def service_worker(_request: HttpRequest) -> HttpResponse:
    """Service Worker pasivo (network-only: jamás cachea PII ni saldos financieros)."""
    resp = HttpResponse(_SW_JS, content_type="application/javascript; charset=utf-8")
    resp["Service-Worker-Allowed"] = "/"
    resp["Cache-Control"] = "no-cache"
    return resp


def robots_txt(_request: HttpRequest) -> HttpResponse:
    """Bloquea indexación por buscadores y crawlers."""
    return HttpResponse(_ROBOTS_TXT, content_type="text/plain; charset=utf-8")


def healthcheck(_request: HttpRequest) -> JsonResponse:
    """Endpoint liviano de salud para monitoreo interno de Railway."""
    return JsonResponse({"status": "ok"})


urlpatterns = [
    path("favicon.ico", RedirectView.as_view(url="/static/img/favicon.ico", permanent=False)),
    path("sw.js", service_worker, name="service_worker"),
    path("robots.txt", robots_txt, name="robots_txt"),
    path("salud/", healthcheck, name="healthcheck"),
    path(ADMIN_PATH, admin.site.urls),
    path("cuenta/", include("apps.usuarios.urls")),
    path("", include("apps.tablero.urls")),
]
