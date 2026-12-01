from django.urls import path

from .views import CambiarClaveView, CerrarSesionSeguraView, LoginSeguroView

app_name = "usuarios"

urlpatterns = [
    path("ingresar/", LoginSeguroView.as_view(), name="login"),
    path("cambiar-clave/", CambiarClaveView.as_view(), name="cambiar_clave"),
    path("salir/", CerrarSesionSeguraView.as_view(), name="logout"),
]
