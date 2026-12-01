from django.urls import path

from . import views

app_name = "tablero"

urlpatterns = [
    # Selector global de Cartera / Usuario Activo
    path("cambiar-cartera/", views.cambiar_cartera, name="cambiar_cartera"),
    # 1. Hoja de Ruta / Cobranza de Hoy, Calendario Interno y Resumen Ejecutivo
    path("", views.inicio, name="inicio"),
    path("resumen/", views.resumen_view, name="resumen"),
    path("cartera/", views.cartera_redirect_view, name="cartera"),
    path("calendario/", views.calendario_view, name="calendario"),
    path("cuotas/<int:cuota_id>/listo/", views.alternar_listo_cuota_view, name="alternar_listo_cuota"),
    path("cuotas/<int:cuota_id>/promesa/", views.guardar_promesa_cuota_view, name="guardar_promesa_cuota"),
    path(
        "cuotas/<int:cuota_id>/vencimiento/",
        views.reprogramar_vencimiento_cuota_view,
        name="reprogramar_vencimiento_cuota",
    ),
    # 2. Hoja Estado de Cuenta por Cliente
    path("estado-cuenta/", views.estado_cuenta_selector, name="estado_cuenta"),
    path("clientes/<int:cliente_id>/", views.ficha_cliente, name="ficha_cliente"),
    # 3. Hoja Calculadora (Nuevo Préstamo con simulación en vivo)
    path("calculadora/", views.calculadora_view, name="calculadora"),
    path("calculadora/simular/", views.simular_calculadora_htmx, name="simular_calculadora"),
    # 4. Hoja Estados (Grilla general de cuotas + exportación Excel)
    path("estados/", views.grilla_estados, name="estados"),
    path("estados/exportar/", views.exportar_estados_xlsx, name="exportar_estados"),
    path("respaldo/excel-maestro/", views.exportar_respaldo_completo_xlsx, name="exportar_respaldo_completo"),
    # 5. Hojas Préstamos, Ciclo de Mora / Renovaciones (Etapa C) y Pagos
    path("prestamos/", views.grilla_prestamos, name="prestamos"),
    path("prestamos/<int:prestamo_id>/anular/", views.anular_prestamo_view, name="anular_prestamo"),
    path("prestamos/<int:prestamo_id>/incobrable/", views.marcar_incobrable_view, name="marcar_incobrable"),
    path("prestamos/<int:prestamo_id>/reactivar/", views.reactivar_prestamo_view, name="reactivar_prestamo"),
    path("prestamos/<int:prestamo_id>/ajuste/", views.ajustar_prestamo_view, name="ajustar_prestamo"),
    path("prestamos/<int:prestamo_id>/renovar/", views.renovar_prestamo_view, name="renovar_prestamo"),
    path("prestamos/<int:prestamo_id>/renovar/simular/", views.simular_renovacion_htmx, name="simular_renovacion"),
    path(
        "prestamos/<int:prestamo_id>/nueva-cuota-interes/",
        views.nueva_cuota_interes_view,
        name="nueva_cuota_interes",
    ),
    path("pagos/", views.grilla_pagos, name="pagos"),
    path("pagos/registrar/", views.registrar_pago_completo_view, name="registrar_pago_completo"),
    path("pagos/<int:pago_id>/recibo/", views.recibo_pago_view, name="recibo_pago"),
    path("pagos/<int:pago_id>/anular/", views.anular_pago_view, name="anular_pago"),
    path("cobrar/<int:cuota_id>/", views.cobrar_cuota_rapido, name="cobrar_cuota"),
    # 6. Hoja Clientes (Padrón + Alta + Edición)
    path("clientes/", views.lista_clientes, name="clientes"),
    path("clientes/nuevo/", views.cliente_form_view, name="nuevo_cliente"),
    path("clientes/<int:cliente_id>/editar/", views.cliente_form_view, name="editar_cliente"),
]
