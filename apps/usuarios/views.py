"""Vistas de autenticación endurecidas: anti-fuerza bruta y cierre por seguridad."""

import secrets
import time
from datetime import timedelta

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import logout
from django.contrib.auth import views as auth_views
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect
from django.urls import reverse, reverse_lazy
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.utils.http import url_has_allowed_host_and_scheme
from django.views import View
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import ensure_csrf_cookie

from .models import IntentoFallidoLogin

MAX_INTENTOS_USUARIO = 5
MAX_INTENTOS_IP = 8
VENTANA_BLOQUEO_MINUTOS = 15


def obtener_ip_cliente(request: HttpRequest) -> str:
    """IP usada para el bloqueo de login.

    X-Forwarded-For lo puede escribir el cliente: solo vale lo que agregan los proxies
    propios, contando desde la derecha. Sin proxies confiables se usa REMOTE_ADDR.
    """
    proxies = int(getattr(settings, "PROXIES_CONFIABLES", 0))
    if proxies > 0:
        xff = request.META.get("HTTP_X_FORWARDED_FOR", "")
        partes = [p.strip() for p in xff.split(",") if p.strip()]
        if len(partes) >= proxies:
            return partes[-proxies][:64]
    return (request.META.get("REMOTE_ADDR") or "0.0.0.0")[:64]


def _esta_bloqueado(ip: str, username: str) -> bool:
    desde = timezone.now() - timedelta(minutes=VENTANA_BLOQUEO_MINUTOS)
    qs_ip = IntentoFallidoLogin.objects.filter(ip=ip, creado_en__gte=desde)
    if qs_ip.count() >= MAX_INTENTOS_IP:
        return True
    if username:
        qs_user = qs_ip.filter(username__iexact=username)
        if qs_user.count() >= MAX_INTENTOS_USUARIO:
            return True
    return False


@method_decorator([never_cache, ensure_csrf_cookie], name="dispatch")
class LoginSeguroView(auth_views.LoginView):
    """Login con protección anti-fuerza bruta y avisos de cierre automático."""

    template_name = "usuarios/login.html"
    redirect_authenticated_user = True

    def post(self, request: HttpRequest, *args, **kwargs) -> HttpResponse:
        ip = obtener_ip_cliente(request)
        username = (request.POST.get("username") or "").strip()[:150]
        if _esta_bloqueado(ip, username):
            form = self.get_form()
            context = self.get_context_data(
                form=form,
                bloqueado_por_intentos=True,
                minutos_bloqueo=VENTANA_BLOQUEO_MINUTOS,
            )
            return self.render_to_response(context, status=429)
        return super().post(request, *args, **kwargs)

    def form_invalid(self, form):
        ip = obtener_ip_cliente(self.request)
        username = (self.request.POST.get("username") or "").strip()[:150]
        IntentoFallidoLogin.objects.create(ip=ip, username=username)
        return super().form_invalid(form)

    def form_valid(self, form):
        ip = obtener_ip_cliente(self.request)
        username = form.get_user().username
        # Limpiar intentos fallidos previos del usuario/IP y purgar registros viejos (>24h)
        IntentoFallidoLogin.objects.filter(ip=ip, username__iexact=username).delete()
        IntentoFallidoLogin.objects.filter(
            creado_en__lt=timezone.now() - timedelta(hours=24)
        ).delete()

        response = super().form_valid(form)
        self.request.session["ultima_actividad_ts"] = time.time()
        self.request.session["seguridad_nonce"] = secrets.token_urlsafe(12)
        return response

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        motivo = self.request.GET.get("motivo", "")
        if motivo in ("bloqueo", "inactividad", "reintentar"):
            ctx["motivo_cierre"] = motivo
        return ctx


class CerrarSesionSeguraView(View):
    """Cierra la sesión en el servidor preservando el motivo de seguridad."""

    http_method_names = ["post"]

    def post(self, request: HttpRequest, *args, **kwargs) -> HttpResponse:
        motivo = request.GET.get("motivo") or request.POST.get("motivo") or ""
        logout(request)
        url_login = reverse("usuarios:login")
        if motivo in ("bloqueo", "inactividad"):
            return redirect(f"{url_login}?motivo={motivo}")
        return redirect(url_login)


class CambiarClaveView(auth_views.PasswordChangeView):
    template_name = "usuarios/cambiar_clave.html"
    success_url = reverse_lazy("tablero:inicio")

    def form_valid(self, form):
        messages.success(self.request, "Tu contraseña se actualizó correctamente.")
        return super().form_valid(form)


def csrf_fallo_seguro_view(request: HttpRequest, reason: str = "") -> HttpResponse:
    """Recuperación limpia ante token CSRF rotado (doble clic en login) o formulario vencido en PWA."""
    del reason
    url_login = reverse("usuarios:login")
    hosts_validos = {request.get_host()}

    if request.path.startswith("/cuenta/ingresar"):
        if request.user.is_authenticated:
            next_raw = request.GET.get("next") or request.POST.get("next") or ""
            if next_raw and url_has_allowed_host_and_scheme(
                next_raw, allowed_hosts=hosts_validos, require_https=request.is_secure()
            ):
                return redirect(next_raw)
            return redirect("tablero:inicio")
        resp = redirect(f"{url_login}?motivo=reintentar")
        resp["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        return resp

    if request.path.startswith("/cuenta/salir"):
        if request.user.is_authenticated:
            logout(request)
        motivo = request.GET.get("motivo") or "bloqueo"
        if motivo not in ("bloqueo", "inactividad"):
            motivo = "bloqueo"
        return redirect(f"{url_login}?motivo={motivo}")

    if not request.user.is_authenticated:
        return redirect(f"{url_login}?motivo=inactividad")

    messages.warning(
        request,
        "La página se actualizó por seguridad. Revisá los datos y volvé a confirmar la operación.",
    )
    referer = request.META.get("HTTP_REFERER") or ""
    if referer and url_has_allowed_host_and_scheme(
        referer, allowed_hosts=hosts_validos, require_https=request.is_secure()
    ):
        return redirect(referer)
    return redirect("tablero:inicio")
