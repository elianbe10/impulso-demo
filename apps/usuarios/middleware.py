"""Middleware de seguridad bancaria: inactividad en servidor, anti-caché y noindex."""

import secrets
import time

from django.conf import settings
from django.contrib.auth import logout
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect
from django.urls import reverse


class SeguridadSesionMiddleware:
    """Cierra sesiones inactivas en servidor y blinda cabeceras HTTP de pantallas privadas."""

    RUTAS_EXENTAS_TIMEOUT = ("/cuenta/ingresar/", "/cuenta/salir/", "/salud/", "/sw.js", "/robots.txt")

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        era_autenticado = request.user.is_authenticated

        if era_autenticado and not request.path.startswith(self.RUTAS_EXENTAS_TIMEOUT):
            ahora = time.time()
            max_idle = int(getattr(settings, "SESSION_IDLE_SECONDS", 300))
            ultima = request.session.get("ultima_actividad_ts")

            if ultima is not None and (ahora - float(ultima)) > max_idle:
                logout(request)
                destino = f"{reverse('usuarios:login')}?motivo=inactividad"
                if request.headers.get("HX-Request") == "true":
                    resp = HttpResponse("", status=204)
                    resp["HX-Redirect"] = destino
                    resp["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
                    resp["X-Robots-Tag"] = "noindex, nofollow, noarchive"
                    return resp
                return redirect(destino)

            request.session["ultima_actividad_ts"] = ahora
            if "seguridad_nonce" not in request.session:
                request.session["seguridad_nonce"] = secrets.token_urlsafe(12)

        response = self.get_response(request)
        response["X-Robots-Tag"] = "noindex, nofollow, noarchive"

        if (
            era_autenticado
            or request.user.is_authenticated
            or request.path.startswith("/cuenta/")
        ):
            response["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
            response["Pragma"] = "no-cache"
            response["Expires"] = "0"

        return response
