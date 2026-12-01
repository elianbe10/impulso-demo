"""Vistas completas equivalentes a todas las hojas de prestamos3.xlsm."""

from datetime import date
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db.models import Q, QuerySet
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.html import format_html
from django.views.decorators.http import require_POST

from apps.clientes.models import Cliente
from apps.clientes.services import evaluar_conducta_y_circulo, guardar_cliente
from apps.cobranzas.models import MedioPago, Pago
from apps.cobranzas.services.recibo import construir_datos_recibo
from apps.cobranzas.services.registrar_pago import anular_pago, registrar_pago
from apps.prestamos.models import (
    CERO,
    Cuota,
    EstadoPrestamo,
    ModalidadPrestamo,
    Moneda,
    Prestamo,
    TipoAjuste,
    TipoPrestamo,
)
from apps.prestamos.services.agenda import (
    alternar_listo_para_cobrar,
    guardar_promesa_pago,
    reprogramar_vencimiento_cuota,
)
from apps.prestamos.services.calculadora import (
    anular_prestamo,
    crear_prestamo,
    generar_siguiente_cuota_interes,
    simular_prestamo,
    verificar_permiso_cartera,
)
from apps.prestamos.services.ciclo_mora import (
    aplicar_quita,
    aplicar_recargo,
    marcar_incobrable,
    reactivar_prestamo,
    renovar_prestamo,
)
from apps.tablero.services import (
    calcular_arqueo_dia,
    calcular_indicadores,
    construir_calendario_mensual,
    construir_resumen_periodos,
    contar_cuotas_por_estado,
    exportar_cartera_completa_excel,
    exportar_cuotas_excel,
    filtrar_cuotas_operativas,
    formatear_mes,
    sumar_saldos_por_moneda,
)
from apps.usuarios.models import Prestador

# Tamaño de página para grillas con infinite scroll HTMX (Estados / Préstamos / Pagos).
# 50 es el default de Django Admin y equivale a ~1-2 "swipes" en celular.
PAGE_SIZE = 50


def _obtener_contexto_cartera(request: HttpRequest) -> dict[str, object]:
    """Devuelve prestadores visibles y el filtro activo (réplica de 'Usuario Activo' del Excel)."""
    if request.user.es_admin:
        prestadores = list(Prestador.objects.filter(activo=True).order_by("nombre"))
        filtro_raw = request.session.get("prestador_filtro_id", "TODOS")
        prestador_activo_id = int(filtro_raw) if str(filtro_raw).isdigit() else None
    else:
        prestadores = (
            [request.user.prestador] if request.user.prestador_id else []
        )
        prestador_activo_id = request.user.prestador_id

    return {
        "prestadores_selector": prestadores,
        "prestador_filtro_id": prestador_activo_id,
    }


def _prestamos_visibles(request: HttpRequest) -> QuerySet[Prestamo]:
    qs = Prestamo.objects.exclude(estado=EstadoPrestamo.ANULADO).select_related(
        "cliente", "prestador"
    )
    if request.user.es_admin:
        filtro_raw = request.session.get("prestador_filtro_id", "TODOS")
        if str(filtro_raw).isdigit():
            qs = qs.filter(prestador_id=int(filtro_raw))
        return qs
    if request.user.prestador_id:
        return qs.filter(prestador_id=request.user.prestador_id)
    return qs.none()


def _clientes_visibles(request: HttpRequest) -> QuerySet[Cliente]:
    """Scoped RBAC estricto: cada cartera ve solo clientes con préstamos suyos o dados de alta por ella."""
    qs = Cliente.objects.filter(activo=True)
    if request.user.es_admin:
        filtro_raw = request.session.get("prestador_filtro_id", "TODOS")
        if str(filtro_raw).isdigit():
            pid = int(filtro_raw)
            return qs.filter(Q(prestamos__prestador_id=pid) | Q(prestador_id=pid)).distinct()
        return qs
    if request.user.prestador_id:
        pid = request.user.prestador_id
        return qs.filter(Q(prestamos__prestador_id=pid) | Q(prestador_id=pid)).distinct()
    return qs.none()


def _parse_decimal(valor: str, default: str = "0") -> Decimal:
    limpio = (valor or "").strip().replace(",", ".")
    if not limpio:
        return Decimal(default)
    return Decimal(limpio)


@login_required
@require_POST
def cambiar_cartera(request: HttpRequest) -> HttpResponse:
    if request.user.es_admin:
        seleccion = request.POST.get("prestador_id", "TODOS")
        request.session["prestador_filtro_id"] = seleccion
    next_url = request.POST.get("next") or request.META.get("HTTP_REFERER") or "/"
    return redirect(next_url)


# ============================================================================
# 1. COBRANZA DE HOY (`/`), RESUMEN EJECUTIVO (`/resumen/`) Y CALENDARIO (`/calendario/`)
# ============================================================================
@login_required
def inicio(request: HttpRequest) -> HttpResponse:
    """Vista operativa diaria (Modo Calle y Ruta de Hoy): vencimientos accionables + arqueo de cobros del día."""
    hoy = timezone.localdate()
    mes_default = f"{hoy.year:04d}-{hoy.month:02d}"
    clave_mes = (request.GET.get("mes") or mes_default).strip()

    prestamos_qs = _prestamos_visibles(request)
    prestamos = list(
        prestamos_qs.prefetch_related("cuotas__imputaciones__pago", "pagos", "ajustes")
    )
    cuotas = [c for p in prestamos for c in p.cuotas.all()]
    cuotas.sort(key=lambda x: (x.fecha_vencimiento, x.numero))

    listos_cobrar = [
        c
        for c in cuotas
        if c.listo_para_cobrar and c.saldo > CERO and c.prestamo.estado == EstadoPrestamo.ACTIVO
    ]

    resumen_periodos = construir_resumen_periodos(prestamos, cuotas, hoy)
    operativas = filtrar_cuotas_operativas(cuotas, hoy, clave_mes)

    cobros_hoy = list(
        Pago.objects.filter(prestamo__in=prestamos_qs, fecha=hoy, anulado=False)
        .select_related("prestamo__cliente", "prestamo__prestador")
        .prefetch_related("imputaciones__cuota")
        .order_by("-id")
    )
    arqueo_hoy = calcular_arqueo_dia(cobros_hoy)

    try:
        anio_sel, mes_sel = [int(x) for x in clave_mes.split("-")]
        etiqueta_mes_sel = formatear_mes(anio_sel, mes_sel)
    except ValueError:
        etiqueta_mes_sel = formatear_mes(hoy.year, hoy.month)

    if listos_cobrar:
        tab_inicial = "listos"
    elif operativas["vencen_hoy"]:
        tab_inicial = "vence_hoy"
    elif operativas["vencidas"]:
        tab_inicial = "vencidas"
    else:
        tab_inicial = "semana"

    context = {
        **_obtener_contexto_cartera(request),
        "seccion_activa": "inicio",
        "hoy": hoy,
        "tab_inicial": tab_inicial,
        "listos_cobrar": listos_cobrar,
        "cobros_hoy": cobros_hoy,
        "arqueo_hoy": arqueo_hoy,
        "meses_disponibles": resumen_periodos["meses_disponibles"],
        "clave_mes_sel": clave_mes,
        "etiqueta_mes_sel": etiqueta_mes_sel,
        "vencen_hoy": operativas["vencen_hoy"],
        "vencidas": operativas["vencidas"],
        "esta_semana": operativas["esta_semana"],
        "del_mes": operativas["del_mes"],
        "totales_vencen_hoy": sumar_saldos_por_moneda(operativas["vencen_hoy"]),
        "totales_vencidas": sumar_saldos_por_moneda(operativas["vencidas"]),
        "totales_semana": sumar_saldos_por_moneda(operativas["esta_semana"]),
        "totales_mes": sumar_saldos_por_moneda(operativas["del_mes"]),
    }
    return render(request, "tablero/inicio.html", context)


@login_required
def resumen_view(request: HttpRequest) -> HttpResponse:
    """Vista de Dirección y Rentabilidad: Indicadores Todos/Activos, Cuotas por Estado y Matriz por Período."""
    hoy = timezone.localdate()
    prestamos = list(
        _prestamos_visibles(request).prefetch_related("cuotas__imputaciones__pago", "pagos", "ajustes")
    )
    cuotas = [c for p in prestamos for c in p.cuotas.all()]

    ind_todos = calcular_indicadores(prestamos, solo_activos=False)
    ind_activos = calcular_indicadores(prestamos, solo_activos=True)
    cuotas_por_estado = contar_cuotas_por_estado(cuotas, hoy)
    resumen_periodos = construir_resumen_periodos(prestamos, cuotas, hoy)
    operativas = filtrar_cuotas_operativas(cuotas, hoy, f"{hoy.year:04d}-{hoy.month:02d}")

    return render(
        request,
        "tablero/resumen.html",
        {
            **_obtener_contexto_cartera(request),
            "seccion_activa": "resumen",
            "subtab_cartera": "resumen",
            "hoy": hoy,
            "ind_todos": ind_todos,
            "ind_activos": ind_activos,
            "cuotas_por_estado": cuotas_por_estado,
            "resumen_periodos": resumen_periodos,
            "cant_vencidas": len(operativas["vencidas"]),
            "cant_semana": len(operativas["vencen_hoy"]) + len(operativas["esta_semana"]),
        },
    )


@login_required
def cartera_redirect_view(request: HttpRequest) -> HttpResponse:
    return redirect("tablero:prestamos")


@login_required
def calendario_view(request: HttpRequest) -> HttpResponse:
    hoy = timezone.localdate()
    mes_raw = (request.GET.get("mes") or f"{hoy.year:04d}-{hoy.month:02d}").strip()
    try:
        anio, mes = [int(x) for x in mes_raw.split("-")]
        if not (1 <= mes <= 12):
            raise ValueError
    except ValueError:
        anio, mes = hoy.year, hoy.month

    dia_sel = None
    dia_raw = (request.GET.get("dia") or "").strip()
    if dia_raw:
        try:
            dia_sel = date.fromisoformat(dia_raw)
        except ValueError:
            dia_sel = None

    cuotas = list(
        Cuota.objects.filter(prestamo__in=_prestamos_visibles(request))
        .select_related("prestamo__cliente", "prestamo__prestador")
        .prefetch_related("imputaciones__pago")
        .order_by("fecha_vencimiento", "numero")
    )
    listos_cobrar = [
        c
        for c in cuotas
        if c.listo_para_cobrar and c.saldo > CERO and c.prestamo.estado == EstadoPrestamo.ACTIVO
    ]
    cal = construir_calendario_mensual(
        cuotas=cuotas,
        anio=anio,
        mes=mes,
        hoy=hoy,
        dia_seleccionado=dia_sel,
    )

    return render(
        request,
        "tablero/calendario.html",
        {
            **_obtener_contexto_cartera(request),
            "seccion_activa": "calendario",
            "hoy": hoy,
            "cal": cal,
            "listos_cobrar": listos_cobrar,
        },
    )


@login_required
@require_POST
def alternar_listo_cuota_view(request: HttpRequest, cuota_id: int) -> HttpResponse:
    cuota = get_object_or_404(
        Cuota.objects.select_related("prestamo__cliente").prefetch_related("imputaciones__pago"),
        pk=cuota_id,
    )
    try:
        actualizada = alternar_listo_para_cobrar(cuota=cuota, usuario=request.user)
        estado_txt = "marcado listo para cobrar" if actualizada.listo_para_cobrar else "quitado de confirmados"
        messages.success(request, f"{cuota.prestamo.cliente.nombre_completo} (Cuota {cuota.numero}): {estado_txt}.")
    except (ValidationError, PermissionDenied) as exc:
        msg = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
        messages.error(request, msg)
    return redirect(request.POST.get("next") or request.META.get("HTTP_REFERER") or "tablero:calendario")


@login_required
@require_POST
def guardar_promesa_cuota_view(request: HttpRequest, cuota_id: int) -> HttpResponse:
    cuota = get_object_or_404(
        Cuota.objects.select_related("prestamo__cliente").prefetch_related("imputaciones__pago"),
        pk=cuota_id,
    )
    fecha_raw = (request.POST.get("fecha_promesa") or "").strip()
    nota = (request.POST.get("nota_promesa") or "").strip()
    try:
        fecha_prom = date.fromisoformat(fecha_raw) if fecha_raw else None
        guardar_promesa_pago(
            cuota=cuota,
            fecha_promesa=fecha_prom,
            nota_promesa=nota,
            usuario=request.user,
        )
        if fecha_prom:
            messages.success(
                request,
                f"Promesa agendada para el {fecha_prom:%d/%m/%Y} ({cuota.prestamo.cliente.nombre_completo}).",
            )
        else:
            messages.success(request, "Promesa de pago eliminada.")
    except ValueError:
        messages.error(request, "Usá el formato AAAA-MM-DD para la fecha de promesa (ej. 2026-11-28).")
    except (ValidationError, PermissionDenied) as exc:
        msg = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
        messages.error(request, msg)
    return redirect(request.POST.get("next") or request.META.get("HTTP_REFERER") or "tablero:calendario")


@login_required
@require_POST
def reprogramar_vencimiento_cuota_view(request: HttpRequest, cuota_id: int) -> HttpResponse:
    cuota = get_object_or_404(
        Cuota.objects.select_related("prestamo__cliente").prefetch_related("imputaciones__pago"),
        pk=cuota_id,
    )
    fecha_raw = (request.POST.get("fecha_vencimiento") or "").strip()
    motivo = (request.POST.get("motivo") or "").strip()
    destino_retorno = (
        request.POST.get("next")
        or request.META.get("HTTP_REFERER")
        or reverse("tablero:ficha_cliente", args=[cuota.prestamo.cliente_id])
    )
    try:
        nueva_fecha = date.fromisoformat(fecha_raw)
        reprogramar_vencimiento_cuota(
            cuota=cuota,
            nueva_fecha=nueva_fecha,
            motivo=motivo,
            usuario=request.user,
        )
        ref = cuota.prestamo.id_legacy or cuota.prestamo_id
        messages.success(
            request,
            f"Vencimiento de #{ref} · Cuota {cuota.numero} actualizado al {nueva_fecha:%d/%m/%Y}.",
        )
    except ValueError:
        messages.error(request, "Seleccioná una fecha de vencimiento válida.")
    except (ValidationError, PermissionDenied) as exc:
        msg = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
        messages.error(request, msg)
    return redirect(destino_retorno)


# ============================================================================
# 2. HOJA ESTADO DE CUENTA POR CLIENTE
# ============================================================================
@login_required
def estado_cuenta_selector(request: HttpRequest) -> HttpResponse:
    cliente_id = request.GET.get("cliente_id")
    if cliente_id and str(cliente_id).isdigit():
        return redirect("tablero:ficha_cliente", cliente_id=int(cliente_id))

    primer_prestamo = _prestamos_visibles(request).first()
    if primer_prestamo:
        return redirect("tablero:ficha_cliente", cliente_id=primer_prestamo.cliente_id)
    primer_cliente = Cliente.objects.filter(activo=True).first()
    if primer_cliente and request.user.es_admin:
        return redirect("tablero:ficha_cliente", cliente_id=primer_cliente.id)
    return redirect("tablero:clientes")


@login_required
def ficha_cliente(request: HttpRequest, cliente_id: int) -> HttpResponse:
    hoy = timezone.localdate()
    cliente = get_object_or_404(
        Cliente.objects.select_related("recomendado_por"), pk=cliente_id
    )

    # Lista de clientes visibles para el selector rápido superior (Scoped RBAC)
    clientes_selector_qs = _clientes_visibles(request)
    prestamos_visibles_qs = _prestamos_visibles(request)

    prestamos = list(
        prestamos_visibles_qs.filter(cliente=cliente)
        .select_related("prestamo_origen")
        .prefetch_related("cuotas__imputaciones__pago", "pagos__imputaciones__cuota", "ajustes")
        .order_by("-fecha_otorgamiento", "-id")
    )
    es_cliente_propio = bool(
        request.user.prestador_id and cliente.prestador_id == request.user.prestador_id
    )
    if not request.user.es_admin and not prestamos and not es_cliente_propio:
        raise PermissionDenied("No tenés acceso a este cliente.")

    conducta = evaluar_conducta_y_circulo(
        cliente=cliente,
        prestamos_visibles_qs=prestamos_visibles_qs,
        clientes_visibles_qs=clientes_selector_qs,
        hoy=hoy,
    )

    cuotas_cliente = [c for p in prestamos for c in p.cuotas.all()]
    cuotas_cliente.sort(key=lambda c: (-c.prestamo_id, -c.numero))

    cuotas_pendientes_calle = sorted(
        [
            c
            for c in cuotas_cliente
            if c.saldo > CERO and c.prestamo.estado == EstadoPrestamo.ACTIVO
        ],
        key=lambda c: (c.fecha_vencimiento, c.numero),
    )

    pagos_cliente = sorted(
        [pg for p in prestamos for pg in p.pagos.all() if not pg.anulado],
        key=lambda pg: (pg.fecha, pg.id),
        reverse=True,
    )[:15]

    ajustes_cliente = sorted(
        [aj for p in prestamos for aj in p.ajustes.all()],
        key=lambda aj: (aj.fecha, aj.id),
        reverse=True,
    )[:15]

    ind_todos = calcular_indicadores(prestamos, solo_activos=False)
    ind_activos = calcular_indicadores(prestamos, solo_activos=True)

    cant_pendientes = len(cuotas_pendientes_calle)
    cant_vencidas = sum(1 for c in cuotas_pendientes_calle if c.fecha_vencimiento < hoy)

    prestamos_activos = [
        p
        for p in prestamos
        if p.estado in (EstadoPrestamo.ACTIVO, EstadoPrestamo.INCOBRABLE) and p.deuda_total > CERO
    ]

    return render(
        request,
        "tablero/ficha_cliente.html",
        {
            **_obtener_contexto_cartera(request),
            "seccion_activa": "clientes",
            "hoy": hoy,
            "cliente": cliente,
            "conducta": conducta,
            "medios_pago": MedioPago.choices,
            "tipos_ajuste": TipoAjuste.choices,
            "clientes_selector": list(clientes_selector_qs.order_by("apellido", "nombre")),
            "prestamos": prestamos,
            "prestamos_activos": prestamos_activos,
            "cuotas_cliente": cuotas_cliente,
            "cuotas_pendientes_calle": cuotas_pendientes_calle,
            "pagos_cliente": pagos_cliente,
            "ajustes_cliente": ajustes_cliente,
            "ind_todos": ind_todos,
            "ind_activos": ind_activos,
            "cant_pendientes": cant_pendientes,
            "cant_vencidas": cant_vencidas,
        },
    )


# ============================================================================
# 3. HOJA CALCULADORA — SIMULACIÓN EN VIVO Y ALTA DE PRÉSTAMO
# ============================================================================
def _extraer_simulacion_desde_post(data) -> tuple[dict[str, object], object | None, str | None]:
    hoy = timezone.localdate()
    tipo = data.get("tipo") or TipoPrestamo.CUOTA_FIJA
    moneda = data.get("moneda") or Moneda.ARS
    modalidad = data.get("modalidad") or ModalidadPrestamo.MENSUAL
    fecha_str = data.get("fecha_otorgamiento") or hoy.isoformat()
    try:
        fecha_ot = date.fromisoformat(fecha_str)
    except ValueError:
        fecha_ot = hoy

    fecha_1ra_raw = (data.get("fecha_primera_cuota") or "").strip()
    fecha_1ra: date | None = None
    if fecha_1ra_raw:
        try:
            fecha_1ra = date.fromisoformat(fecha_1ra_raw)
        except ValueError:
            return {}, None, "Revisá el formato de la fecha de 1° cuota."

    try:
        capital = _parse_decimal(data.get("capital", ""), "0")
        tasa_pct = _parse_decimal(data.get("tasa_porcentaje", ""), "0")
        tasa_decimal = (tasa_pct / Decimal("100")).quantize(Decimal("0.0001"))
        cantidad_cuotas = int(data.get("cantidad_cuotas") or 1)
        dias_raw = (data.get("dias_periodo") or "").strip()
        dias_periodo = int(dias_raw) if dias_raw.isdigit() else None
    except (InvalidOperation, ValueError):
        return {}, None, "Revisá los valores numéricos ingresados."

    form_vals = {
        "tipo": tipo,
        "moneda": moneda,
        "modalidad": modalidad,
        "capital": capital,
        "tasa_porcentaje": tasa_pct,
        "tasa_decimal": tasa_decimal,
        "cantidad_cuotas": cantidad_cuotas,
        "dias_periodo": dias_periodo,
        "fecha_otorgamiento": fecha_ot,
        "fecha_primera_cuota": fecha_1ra,
    }
    if capital <= CERO:
        return form_vals, None, None

    try:
        sim = simular_prestamo(
            capital=capital,
            tasa_periodo=tasa_decimal,
            cantidad_cuotas=cantidad_cuotas,
            tipo=tipo,
            modalidad=modalidad,
            fecha_otorgamiento=fecha_ot,
            fecha_primera_cuota=fecha_1ra,
            dias_periodo=dias_periodo,
        )
        return form_vals, sim, None
    except ValidationError as exc:
        return form_vals, None, "; ".join(exc.messages)


def _evaluar_cliente_seleccionado_calculadora(
    request: HttpRequest, cliente_id_raw: str | None
) -> tuple[Cliente | None, object | None]:
    if not cliente_id_raw or not str(cliente_id_raw).isdigit():
        return None, None
    clientes_qs = _clientes_visibles(request)
    cli = clientes_qs.select_related("recomendado_por").filter(pk=int(cliente_id_raw)).first()
    if cli is None:
        return None, None
    conducta = evaluar_conducta_y_circulo(
        cliente=cli,
        prestamos_visibles_qs=_prestamos_visibles(request),
        clientes_visibles_qs=clientes_qs,
        hoy=timezone.localdate(),
    )
    return cli, conducta


@login_required
def calculadora_view(request: HttpRequest) -> HttpResponse:
    hoy = timezone.localdate()
    clientes = list(_clientes_visibles(request).order_by("apellido", "nombre"))
    prestadores = (
        list(Prestador.objects.filter(activo=True).order_by("nombre"))
        if request.user.es_admin
        else ([request.user.prestador] if request.user.prestador_id else [])
    )

    if request.method == "POST":
        cliente_id = request.POST.get("cliente_id")
        prestador_id = request.POST.get("prestador_id")
        observaciones = (request.POST.get("observaciones") or "").strip()
        vals, sim, error = _extraer_simulacion_desde_post(request.POST)

        if error or sim is None:
            messages.error(request, error or "Ingresá un importe mayor a cero.")
        elif not cliente_id or not prestador_id:
            messages.error(request, "Seleccioná cliente y prestador.")
        else:
            cliente = get_object_or_404(_clientes_visibles(request), pk=int(cliente_id))
            prestador = get_object_or_404(Prestador, pk=int(prestador_id))
            try:
                nuevo = crear_prestamo(
                    cliente=cliente,
                    prestador=prestador,
                    capital=vals["capital"],
                    moneda=vals["moneda"],
                    tasa_periodo=vals["tasa_decimal"],
                    cantidad_cuotas=vals["cantidad_cuotas"],
                    tipo=vals["tipo"],
                    modalidad=vals["modalidad"],
                    fecha_otorgamiento=vals["fecha_otorgamiento"],
                    fecha_primera_cuota=vals["fecha_primera_cuota"],
                    dias_periodo=vals["dias_periodo"],
                    observaciones=observaciones,
                    usuario=request.user,
                )
                messages.success(
                    request,
                    f"Préstamo #{nuevo.id} grabado para {cliente.nombre_completo} ({nuevo.moneda} {nuevo.capital:,.2f}).",
                )
                return redirect("tablero:ficha_cliente", cliente_id=cliente.id)
            except (ValidationError, PermissionDenied) as exc:
                msg = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
                messages.error(request, msg)

    cliente_preseleccionado = request.GET.get("cliente_id", "")
    cli_sel, conducta_cliente = _evaluar_cliente_seleccionado_calculadora(
        request, cliente_preseleccionado
    )
    return render(
        request,
        "tablero/calculadora.html",
        {
            **_obtener_contexto_cartera(request),
            "seccion_activa": "calculadora",
            "hoy": hoy,
            "clientes": clientes,
            "prestadores": prestadores,
            "cliente_preseleccionado": str(cliente_preseleccionado),
            "cliente_sel": cli_sel,
            "conducta_cliente": conducta_cliente,
            "tipos": TipoPrestamo.choices,
            "monedas": Moneda.choices,
            "modalidades": ModalidadPrestamo.choices,
        },
    )


@login_required
def simular_calculadora_htmx(request: HttpRequest) -> HttpResponse:
    payload = request.POST or request.GET
    vals, sim, error = _extraer_simulacion_desde_post(payload)
    cli_sel, conducta_cliente = _evaluar_cliente_seleccionado_calculadora(
        request, payload.get("cliente_id")
    )
    return render(
        request,
        "tablero/_simulacion_calculadora.html",
        {
            "vals": vals,
            "sim": sim,
            "error": error,
            "cliente_sel": cli_sel,
            "conducta_cliente": conducta_cliente,
        },
    )


# ============================================================================
# 4. HOJA ESTADOS — GRILLA GENERAL DE CUOTAS + EXPORTAR EXCEL
# ============================================================================
def _obtener_cuotas_filtradas_estados(request: HttpRequest, hoy: date) -> tuple[list[Cuota], dict[str, str]]:
    q = (request.GET.get("q") or "").strip()
    estado_f = (request.GET.get("estado") or "PENDIENTES_Y_VENCIDOS").strip()
    moneda_f = (request.GET.get("moneda") or "").strip()

    qs = (
        Cuota.objects.filter(prestamo__in=_prestamos_visibles(request))
        .select_related("prestamo__cliente", "prestamo__prestador")
        .prefetch_related("imputaciones__pago")
        .order_by("fecha_vencimiento", "-prestamo_id", "numero")
    )
    if moneda_f:
        qs = qs.filter(prestamo__moneda=moneda_f)
    if q:
        filtros_q = (
            Q(prestamo__cliente__apellido__icontains=q)
            | Q(prestamo__cliente__nombre__icontains=q)
            | Q(prestamo__cliente__codigo_legacy__icontains=q)
        )
        if q.isdigit():
            filtros_q |= Q(prestamo__id_legacy=int(q)) | Q(prestamo__id=int(q))
        qs = qs.filter(filtros_q)

    resultado: list[Cuota] = []
    for c in qs:
        est = c.calcular_estado(hoy)
        if estado_f == "PENDIENTES_Y_VENCIDOS":
            if c.saldo <= CERO:
                continue
        elif estado_f and estado_f != "TODOS":
            if estado_f == "PARCIAL" and est not in ("PARCIAL", "PARCIAL_VENCIDO"):
                continue
            elif estado_f != "PARCIAL" and est != estado_f:
                continue
        resultado.append(c)

    return resultado, {"q": q, "estado": estado_f, "moneda": moneda_f}


@login_required
def grilla_estados(request: HttpRequest) -> HttpResponse:
    hoy = timezone.localdate()
    # El filtrado por estado calculado dinámicamente (ADR-004) materializa la lista en Python,
    # así que paginamos sobre la lista — Paginator admite list-like perfectamente.
    cuotas, filtros = _obtener_cuotas_filtradas_estados(request, hoy)
    paginator = Paginator(cuotas, PAGE_SIZE)
    pagina = paginator.get_page(request.GET.get("pagina"))

    # Request HTMX de "cargar más": devolvemos solo el parcial con las filas nuevas.
    if request.headers.get("HX-Request"):
        return render(
            request,
            "tablero/_filas_estados.html",
            {
                "cuotas": pagina.object_list,
                "pagina": pagina,
                "filtros": filtros,
                "hoy": hoy,
            },
        )

    # Primera carga: totales se calculan sobre TODO el conjunto filtrado, no sobre la página,
    # para que el header refleje el universo real (y la exportación .xlsx lo haga completo).
    totales_saldo = sumar_saldos_por_moneda(cuotas)
    return render(
        request,
        "tablero/estados.html",
        {
            **_obtener_contexto_cartera(request),
            "seccion_activa": "cartera",
            "subtab_cartera": "cuotas",
            "hoy": hoy,
            "cuotas": pagina.object_list,
            "pagina": pagina,
            "total_registros": paginator.count,
            "totales_saldo": totales_saldo,
            "filtros": filtros,
            "monedas": Moneda.choices,
        },
    )


@login_required
def exportar_estados_xlsx(request: HttpRequest) -> HttpResponse:
    hoy = timezone.localdate()
    cuotas, _ = _obtener_cuotas_filtradas_estados(request, hoy)
    contenido = exportar_cuotas_excel(cuotas, hoy)
    response = HttpResponse(
        contenido,
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    response["Content-Disposition"] = f'attachment; filename="estados_prestamos_{hoy.isoformat()}.xlsx"'
    return response


@login_required
def exportar_respaldo_completo_xlsx(request: HttpRequest) -> HttpResponse:
    """Exporta el Excel Maestro completo de 4 hojas respetando estrictamente Scoped RBAC."""
    hoy = timezone.localdate()
    clientes = list(
        _clientes_visibles(request)
        .select_related("prestador", "recomendado_por")
        .order_by("apellido", "nombre")
    )
    prestamos_qs = _prestamos_visibles(request)
    prestamos = list(
        prestamos_qs.prefetch_related("cuotas__imputaciones__pago", "pagos", "ajustes").order_by(
            "-fecha_otorgamiento", "-id"
        )
    )
    cuotas = list(
        Cuota.objects.filter(prestamo__in=prestamos_qs)
        .select_related("prestamo__cliente", "prestamo__prestador")
        .prefetch_related("imputaciones__pago")
        .order_by("fecha_vencimiento", "-prestamo_id", "numero")
    )
    pagos = list(
        Pago.objects.filter(prestamo__in=prestamos_qs)
        .select_related("prestamo__cliente", "prestamo__prestador")
        .prefetch_related("imputaciones__cuota")
        .order_by("-fecha", "-id")
    )

    contenido = exportar_cartera_completa_excel(
        clientes=clientes,
        prestamos=prestamos,
        cuotas=cuotas,
        pagos=pagos,
        hoy=hoy,
    )
    sufijo_usuario = request.user.username if not request.user.es_admin else "completo"
    nombre_archivo = f"respaldo_impulso_{sufijo_usuario}_{hoy.isoformat()}.xlsx"
    response = HttpResponse(
        contenido,
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    response["Content-Disposition"] = f'attachment; filename="{nombre_archivo}"'
    return response


# ============================================================================
# 5. HOJAS PRÉSTAMOS, PAGOS Y OPERACIONES DE COBRO / ANULACIÓN
# ============================================================================
@login_required
def grilla_prestamos(request: HttpRequest) -> HttpResponse:
    q = (request.GET.get("q") or "").strip()
    estado_f = (request.GET.get("estado") or "ACTIVO").strip()
    moneda_f = (request.GET.get("moneda") or "").strip()

    qs = _prestamos_visibles(request).prefetch_related("cuotas__imputaciones__pago", "pagos", "ajustes")
    if estado_f and estado_f != "TODOS":
        qs = qs.filter(estado=estado_f)
    if moneda_f:
        qs = qs.filter(moneda=moneda_f)
    if q:
        fq = Q(cliente__apellido__icontains=q) | Q(cliente__nombre__icontains=q)
        if q.isdigit():
            fq |= Q(id_legacy=int(q)) | Q(id=int(q))
        qs = qs.filter(fq)

    # Paginator sobre QuerySet: Django hace COUNT + LIMIT/OFFSET en SQL y solo materializa la página.
    paginator = Paginator(qs.order_by("-fecha_otorgamiento", "-id"), PAGE_SIZE)
    pagina = paginator.get_page(request.GET.get("pagina"))
    filtros = {"q": q, "estado": estado_f, "moneda": moneda_f}

    if request.headers.get("HX-Request"):
        return render(
            request,
            "tablero/_filas_prestamos.html",
            {
                "prestamos": pagina.object_list,
                "pagina": pagina,
                "filtros": filtros,
            },
        )

    return render(
        request,
        "tablero/prestamos.html",
        {
            **_obtener_contexto_cartera(request),
            "seccion_activa": "cartera",
            "subtab_cartera": "prestamos",
            "prestamos": pagina.object_list,
            "pagina": pagina,
            "filtros": filtros,
            "monedas": Moneda.choices,
            "estados": EstadoPrestamo.choices,
        },
    )


@login_required
def grilla_pagos(request: HttpRequest) -> HttpResponse:
    q = (request.GET.get("q") or "").strip()
    medio_f = (request.GET.get("medio") or "").strip()
    fecha_f = (request.GET.get("fecha") or "").strip()
    incluir_anulados = request.GET.get("anulados") == "1"

    qs = (
        Pago.objects.filter(prestamo__in=_prestamos_visibles(request))
        .select_related("prestamo__cliente", "prestamo__prestador", "registrado_por")
        .prefetch_related("imputaciones__cuota")
    )
    if not incluir_anulados:
        qs = qs.filter(anulado=False)
    if medio_f:
        qs = qs.filter(medio_pago=medio_f)
    if fecha_f:
        try:
            qs = qs.filter(fecha=date.fromisoformat(fecha_f))
        except ValueError:
            fecha_f = ""
    if q:
        fq = (
            Q(prestamo__cliente__apellido__icontains=q)
            | Q(prestamo__cliente__nombre__icontains=q)
            | Q(nota__icontains=q)
        )
        if q.isdigit():
            fq |= Q(id_legacy=int(q)) | Q(id=int(q)) | Q(prestamo__id_legacy=int(q))
        qs = qs.filter(fq)

    paginator = Paginator(qs.order_by("-fecha", "-id"), PAGE_SIZE)
    pagina = paginator.get_page(request.GET.get("pagina"))

    if request.headers.get("HX-Request"):
        return render(
            request,
            "tablero/_filas_pagos.html",
            {
                "pagos": pagina.object_list,
                "pagina": pagina,
                "q": q,
                "medio": medio_f,
                "fecha": fecha_f,
                "incluir_anulados": incluir_anulados,
            },
        )

    return render(
        request,
        "tablero/pagos.html",
        {
            **_obtener_contexto_cartera(request),
            "seccion_activa": "cartera",
            "subtab_cartera": "cobros",
            "pagos": pagina.object_list,
            "pagina": pagina,
            "q": q,
            "medio": medio_f,
            "fecha": fecha_f,
            "medios_pago": MedioPago.choices,
            "incluir_anulados": incluir_anulados,
        },
    )


@login_required
@require_POST
def registrar_pago_completo_view(request: HttpRequest) -> HttpResponse:
    """Registra un pago total, parcial o de capital con fecha, medio de pago y nota elegibles."""
    prestamo_raw = str(request.POST.get("prestamo_id", "")).replace(".", "").strip()
    if not prestamo_raw.isdigit():
        messages.error(request, "Seleccioná un préstamo válido.")
        return redirect(request.POST.get("next") or "tablero:inicio")
    prestamo_id = int(prestamo_raw)
    prestamo = get_object_or_404(Prestamo, pk=prestamo_id)
    destino = request.POST.get("destino", "FIFO")
    medio_pago = request.POST.get("medio_pago") or MedioPago.EFECTIVO
    fecha_str = request.POST.get("fecha") or timezone.localdate().isoformat()
    nota = (request.POST.get("nota") or "").strip()
    next_url = (
        request.POST.get("next")
        or redirect("tablero:ficha_cliente", cliente_id=prestamo.cliente_id).url
    )

    try:
        monto = _parse_decimal(request.POST.get("monto", ""), "0")
        fecha_pago = date.fromisoformat(fecha_str)
        es_capital = destino == "CAPITAL"
        cuota_esp = None
        if destino.startswith("CUOTA_"):
            cuota_id = int(destino.split("_", 1)[1].replace(".", "").strip())
            cuota_esp = get_object_or_404(Cuota, pk=cuota_id, prestamo=prestamo)

        pago = registrar_pago(
            prestamo=prestamo,
            monto=monto,
            fecha=fecha_pago,
            usuario=request.user,
            cuota_especifica=cuota_esp,
            es_capital=es_capital,
            medio_pago=medio_pago,
            nota=nota,
        )
        recibo_url = reverse("tablero:recibo_pago", args=[pago.id])
        auto_c = pago.cuotas_autogeneradas.first()
        extra_auto = (
            f" · Generada automáticamente Cuota {auto_c.numero} de interés ({auto_c.fecha_vencimiento:%d/%m/%Y})."
            if auto_c
            else ""
        )
        messages.success(
            request,
            format_html(
                'Pago registrado correctamente ({} {} · {}){}<a href="{}" class="underline font-semibold ml-1">Ver / Imprimir recibo →</a>',
                pago.moneda,
                f"{pago.monto:,.2f}",
                pago.get_medio_pago_display(),
                extra_auto,
                recibo_url,
            ),
        )
    except (InvalidOperation, ValueError):
        messages.error(request, "Revisá el monto y la fecha del pago.")
    except (ValidationError, PermissionDenied) as exc:
        msg = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
        messages.error(request, msg)

    return redirect(next_url)


@login_required
def recibo_pago_view(request: HttpRequest, pago_id: int) -> HttpResponse:
    """Vista 100% local de comprobante de cobro (copiar texto o imprimir / PDF)."""
    pago = get_object_or_404(
        Pago.objects.select_related(
            "prestamo__cliente", "prestamo__prestador", "registrado_por"
        ).prefetch_related("imputaciones__cuota"),
        pk=pago_id,
    )
    recibo = construir_datos_recibo(pago, usuario=request.user)
    return render(
        request,
        "tablero/recibo_pago.html",
        {
            **_obtener_contexto_cartera(request),
            "seccion_activa": "cartera",
            "hoy": timezone.localdate(),
            "recibo": recibo,
        },
    )


@login_required
@require_POST
def cobrar_cuota_rapido(request: HttpRequest, cuota_id: int) -> HttpResponse:
    cuota = get_object_or_404(
        Cuota.objects.select_related("prestamo__cliente", "prestamo__prestador").prefetch_related(
            "imputaciones__pago"
        ),
        pk=cuota_id,
    )
    destino_retorno = (
        request.POST.get("next")
        or request.META.get("HTTP_REFERER")
        or reverse("tablero:inicio")
    )
    monto_raw = (request.POST.get("monto") or "").strip()
    medio_pago = request.POST.get("medio_pago") or MedioPago.EFECTIVO
    fecha_raw = (request.POST.get("fecha") or "").strip()
    nota = (request.POST.get("nota") or "").strip() or "Cobro rápido"

    try:
        monto = _parse_decimal(monto_raw) if monto_raw else cuota.saldo
        fecha_pago = date.fromisoformat(fecha_raw) if fecha_raw else timezone.localdate()
        # Si abona hasta el saldo de esta cuota se imputa directo a ella; si entrega de más, aplica FIFO al préstamo
        cuota_destino = cuota if monto <= cuota.saldo else None
        pago = registrar_pago(
            prestamo=cuota.prestamo,
            monto=monto,
            fecha=fecha_pago,
            usuario=request.user,
            cuota_especifica=cuota_destino,
            medio_pago=medio_pago,
            nota=nota,
        )
    except (InvalidOperation, ValueError):
        messages.error(request, "Revisá el monto y la fecha ingresados para el cobro.")
        return redirect(destino_retorno)
    except (ValidationError, PermissionDenied) as exc:
        msg = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
        messages.error(request, msg)
        return redirect(destino_retorno)

    cuota_actualizada = Cuota.objects.select_related(
        "prestamo__cliente", "prestamo__prestador"
    ).prefetch_related("imputaciones__pago").get(pk=cuota.pk)

    if request.headers.get("HX-Request"):
        return render(
            request,
            "tablero/_tarjeta_cuota.html",
            {
                "c": cuota_actualizada,
                "cobrada_recien": True,
                "ultimo_pago_id": pago.id,
                "hoy": timezone.localdate(),
            },
        )
    recibo_url = reverse("tablero:recibo_pago", args=[pago.id])
    messages.success(
        request,
        format_html(
            'Cobro registrado: {} ({} {} · {}). <a href="{}" class="underline font-semibold ml-1">Ver / Imprimir recibo →</a>',
            cuota.prestamo.cliente.nombre_completo,
            pago.moneda,
            f"{pago.monto:,.2f}",
            pago.get_medio_pago_display(),
            recibo_url,
        ),
    )
    return redirect(destino_retorno)


@login_required
@require_POST
def anular_pago_view(request: HttpRequest, pago_id: int) -> HttpResponse:
    pago = get_object_or_404(Pago.objects.select_related("prestamo"), pk=pago_id)
    motivo = (request.POST.get("motivo") or "").strip()
    try:
        anular_pago(pago=pago, motivo=motivo, usuario=request.user)
        messages.warning(request, f"Pago #{pago.id_legacy or pago.id} anulado y registrado en auditoría.")
    except (ValidationError, PermissionDenied) as exc:
        msg = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
        messages.error(request, msg)
    return redirect(request.POST.get("next") or request.META.get("HTTP_REFERER") or "tablero:pagos")


@login_required
@require_POST
def anular_prestamo_view(request: HttpRequest, prestamo_id: int) -> HttpResponse:
    prestamo = get_object_or_404(Prestamo, pk=prestamo_id)
    motivo = (request.POST.get("motivo") or "").strip()
    try:
        anular_prestamo(prestamo=prestamo, motivo=motivo, usuario=request.user)
        messages.warning(request, f"Préstamo #{prestamo.id_legacy or prestamo.id} anulado.")
    except (ValidationError, PermissionDenied) as exc:
        msg = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
        messages.error(request, msg)
    return redirect("tablero:ficha_cliente", cliente_id=prestamo.cliente_id)


@login_required
@require_POST
def marcar_incobrable_view(request: HttpRequest, prestamo_id: int) -> HttpResponse:
    prestamo = get_object_or_404(
        Prestamo.objects.prefetch_related("cuotas__imputaciones__pago", "pagos", "ajustes"),
        pk=prestamo_id,
    )
    motivo = (request.POST.get("motivo") or "").strip()
    try:
        marcar_incobrable(prestamo=prestamo, motivo=motivo, usuario=request.user)
        messages.warning(
            request,
            f"Préstamo #{prestamo.id_legacy or prestamo.id} pasado a INCOBRABLE. Se bloqueó el semáforo y el círculo del cliente.",
        )
    except (ValidationError, PermissionDenied) as exc:
        msg = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
        messages.error(request, msg)
    return redirect("tablero:ficha_cliente", cliente_id=prestamo.cliente_id)


@login_required
@require_POST
def reactivar_prestamo_view(request: HttpRequest, prestamo_id: int) -> HttpResponse:
    prestamo = get_object_or_404(
        Prestamo.objects.prefetch_related("cuotas__imputaciones__pago", "pagos", "ajustes"),
        pk=prestamo_id,
    )
    motivo = (request.POST.get("motivo") or "Acuerdo de reactivación").strip()
    try:
        reactivar_prestamo(prestamo=prestamo, motivo=motivo, usuario=request.user)
        messages.success(
            request,
            f"Préstamo #{prestamo.id_legacy or prestamo.id} reactivado a estado {prestamo.get_estado_display()}.",
        )
    except (ValidationError, PermissionDenied) as exc:
        msg = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
        messages.error(request, msg)
    return redirect("tablero:ficha_cliente", cliente_id=prestamo.cliente_id)


@login_required
@require_POST
def ajustar_prestamo_view(request: HttpRequest, prestamo_id: int) -> HttpResponse:
    """Aplica una Quita / Descuento o un Recargo por mora con motivo obligatorio en auditoría (RF-09)."""
    prestamo = get_object_or_404(
        Prestamo.objects.prefetch_related("cuotas__imputaciones__pago", "pagos", "ajustes"),
        pk=prestamo_id,
    )
    tipo_ajuste = (request.POST.get("tipo_ajuste") or TipoAjuste.QUITA).strip()
    fecha_raw = (request.POST.get("fecha") or timezone.localdate().isoformat()).strip()
    motivo = (request.POST.get("motivo") or "").strip()

    try:
        monto = _parse_decimal(request.POST.get("monto", ""), "0")
        fecha_aj = date.fromisoformat(fecha_raw)
        if tipo_ajuste == TipoAjuste.RECARGO:
            aj = aplicar_recargo(
                prestamo=prestamo,
                monto=monto,
                fecha=fecha_aj,
                motivo=motivo,
                usuario=request.user,
            )
            messages.success(
                request,
                f"Recargo aplicado por {prestamo.moneda} {aj.monto:,.2f} (Cuota {aj.cuota_generada.numero}).",
            )
        else:
            aj = aplicar_quita(
                prestamo=prestamo,
                monto=monto,
                fecha=fecha_aj,
                motivo=motivo,
                usuario=request.user,
            )
            messages.success(
                request,
                f"Quita / descuento aplicado por {prestamo.moneda} {aj.monto:,.2f}. Estado actual: {prestamo.get_estado_display()}.",
            )
    except (InvalidOperation, ValueError):
        messages.error(request, "Revisá el monto y la fecha del ajuste.")
    except (ValidationError, PermissionDenied) as exc:
        msg = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
        messages.error(request, msg)
    return redirect("tablero:ficha_cliente", cliente_id=prestamo.cliente_id)


def _extraer_simulacion_renovacion(prestamo_anterior: Prestamo, data) -> tuple[dict[str, object], object | None, str | None]:
    hoy = timezone.localdate()
    tipo = data.get("tipo") or prestamo_anterior.tipo
    modalidad = data.get("modalidad") or prestamo_anterior.modalidad
    fecha_str = data.get("fecha_otorgamiento") or hoy.isoformat()
    try:
        fecha_ot = date.fromisoformat(fecha_str)
    except ValueError:
        fecha_ot = hoy

    fecha_1ra_raw = (data.get("fecha_primera_cuota") or "").strip()
    fecha_1ra: date | None = None
    if fecha_1ra_raw:
        try:
            fecha_1ra = date.fromisoformat(fecha_1ra_raw)
        except ValueError:
            return {}, None, "Revisá el formato de la fecha de 1° cuota."

    try:
        efectivo_nuevo = _parse_decimal(data.get("efectivo_nuevo", ""), "0")
        tasa_pct = _parse_decimal(data.get("tasa_porcentaje", ""), "0")
        tasa_decimal = (tasa_pct / Decimal("100")).quantize(Decimal("0.0001"))
        cantidad_cuotas = int(data.get("cantidad_cuotas") or 1)
        dias_raw = (data.get("dias_periodo") or "").strip()
        dias_periodo = int(dias_raw) if dias_raw.isdigit() else prestamo_anterior.dias_periodo
    except (InvalidOperation, ValueError):
        return {}, None, "Revisá los valores numéricos ingresados."

    if efectivo_nuevo < CERO:
        return {}, None, "El efectivo nuevo en mano no puede ser negativo."

    saldo_absorbido = prestamo_anterior.deuda_total
    capital_nominal = saldo_absorbido + efectivo_nuevo
    capital_no_recuperado = max(CERO, prestamo_anterior.base_costo_capital - prestamo_anterior.total_pagado)
    costo_real_nuevo = capital_no_recuperado + efectivo_nuevo

    vals = {
        "tipo": tipo,
        "modalidad": modalidad,
        "efectivo_nuevo": efectivo_nuevo,
        "saldo_absorbido": saldo_absorbido,
        "capital_nominal": capital_nominal,
        "costo_real_nuevo": costo_real_nuevo,
        "tasa_porcentaje": tasa_pct,
        "tasa_decimal": tasa_decimal,
        "cantidad_cuotas": cantidad_cuotas,
        "dias_periodo": dias_periodo,
        "fecha_otorgamiento": fecha_ot,
        "fecha_primera_cuota": fecha_1ra,
        "moneda": prestamo_anterior.moneda,
    }
    try:
        sim = simular_prestamo(
            capital=capital_nominal,
            tasa_periodo=tasa_decimal,
            cantidad_cuotas=cantidad_cuotas,
            tipo=tipo,
            modalidad=modalidad,
            fecha_otorgamiento=fecha_ot,
            fecha_primera_cuota=fecha_1ra,
            dias_periodo=dias_periodo,
        )
        return vals, sim, None
    except ValidationError as exc:
        return vals, None, "; ".join(exc.messages)


@login_required
def renovar_prestamo_view(request: HttpRequest, prestamo_id: int) -> HttpResponse:
    hoy = timezone.localdate()
    prestamo_ant = get_object_or_404(
        Prestamo.objects.select_related("cliente", "prestador").prefetch_related(
            "cuotas__imputaciones__pago", "pagos", "ajustes"
        ),
        pk=prestamo_id,
    )
    verificar_permiso_cartera(request.user, prestamo_ant.prestador_id)

    if prestamo_ant.estado not in (EstadoPrestamo.ACTIVO, EstadoPrestamo.INCOBRABLE) or prestamo_ant.deuda_total <= CERO:
        messages.error(request, "Solo se pueden renovar préstamos Activos o Incobrables con saldo pendiente.")
        return redirect("tablero:ficha_cliente", cliente_id=prestamo_ant.cliente_id)

    if request.method == "POST":
        observaciones = (request.POST.get("observaciones") or "").strip()
        vals, sim, error = _extraer_simulacion_renovacion(prestamo_ant, request.POST)
        if error or sim is None:
            messages.error(request, error or "Revisá los datos de la renovación.")
        else:
            try:
                nuevo = renovar_prestamo(
                    prestamo_anterior=prestamo_ant,
                    efectivo_nuevo_en_mano=vals["efectivo_nuevo"],
                    tasa_periodo=vals["tasa_decimal"],
                    cantidad_cuotas=vals["cantidad_cuotas"],
                    tipo=vals["tipo"],
                    modalidad=vals["modalidad"],
                    fecha_otorgamiento=vals["fecha_otorgamiento"],
                    fecha_primera_cuota=vals["fecha_primera_cuota"],
                    dias_periodo=vals["dias_periodo"],
                    observaciones=observaciones,
                    usuario=request.user,
                )
                messages.success(
                    request,
                    f"Renovación grabada: Préstamo #{prestamo_ant.id_legacy or prestamo_ant.id} cerró como REFINANCIADO y nació Préstamo #{nuevo.id} ({nuevo.moneda} {nuevo.capital:,.2f} · En mano: {nuevo.moneda} {vals['efectivo_nuevo']:,.2f}).",
                )
                return redirect("tablero:ficha_cliente", cliente_id=prestamo_ant.cliente_id)
            except (ValidationError, PermissionDenied) as exc:
                msg = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
                messages.error(request, msg)

    tasa_sugerida = (
        Decimal("0")
        if prestamo_ant.estado == EstadoPrestamo.INCOBRABLE
        else (prestamo_ant.tasa_periodo * Decimal("100")).quantize(Decimal("0.01"))
    )
    vals_ini, sim_ini, err_ini = _extraer_simulacion_renovacion(
        prestamo_ant,
        {
            "tipo": prestamo_ant.tipo,
            "modalidad": prestamo_ant.modalidad,
            "efectivo_nuevo": "0",
            "tasa_porcentaje": str(tasa_sugerida),
            "cantidad_cuotas": "1",
            "fecha_otorgamiento": hoy.isoformat(),
        },
    )
    return render(
        request,
        "tablero/renovar_prestamo.html",
        {
            **_obtener_contexto_cartera(request),
            "seccion_activa": "clientes",
            "hoy": hoy,
            "prestamo_ant": prestamo_ant,
            "tasa_sugerida": tasa_sugerida,
            "vals": vals_ini,
            "sim": sim_ini,
            "error": err_ini,
            "tipos": TipoPrestamo.choices,
            "modalidades": ModalidadPrestamo.choices,
        },
    )


@login_required
def simular_renovacion_htmx(request: HttpRequest, prestamo_id: int) -> HttpResponse:
    prestamo_ant = get_object_or_404(
        Prestamo.objects.select_related("cliente", "prestador").prefetch_related(
            "cuotas__imputaciones__pago", "pagos", "ajustes"
        ),
        pk=prestamo_id,
    )
    verificar_permiso_cartera(request.user, prestamo_ant.prestador_id)
    vals, sim, error = _extraer_simulacion_renovacion(prestamo_ant, request.POST or request.GET)
    return render(
        request,
        "tablero/_simulacion_renovacion.html",
        {
            "prestamo_ant": prestamo_ant,
            "vals": vals,
            "sim": sim,
            "error": error,
        },
    )


@login_required
@require_POST
def nueva_cuota_interes_view(request: HttpRequest, prestamo_id: int) -> HttpResponse:
    prestamo = get_object_or_404(Prestamo, pk=prestamo_id)
    try:
        cuota = generar_siguiente_cuota_interes(prestamo, usuario=request.user)
        messages.success(
            request,
            f"Generada Cuota {cuota.numero} de interés ({prestamo.moneda} {cuota.importe:,.2f}) con vencimiento {cuota.fecha_vencimiento:%d/%m/%Y}.",
        )
    except (ValidationError, PermissionDenied) as exc:
        msg = "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
        messages.error(request, msg)
    return redirect(request.META.get("HTTP_REFERER") or "tablero:prestamos")


# ============================================================================
# 6. HOJA CLIENTES — PADRÓN + ALTA + EDICIÓN
# ============================================================================
@login_required
def lista_clientes(request: HttpRequest) -> HttpResponse:
    q = (request.GET.get("q") or "").strip()
    clientes_qs = _clientes_visibles(request).select_related("recomendado_por")

    if q:
        clientes_qs = clientes_qs.filter(
            Q(apellido__icontains=q)
            | Q(nombre__icontains=q)
            | Q(dni__icontains=q)
            | Q(telefono__icontains=q)
            | Q(codigo_legacy__icontains=q)
            | Q(referencia_externa__icontains=q)
        )

    clientes = list(clientes_qs.order_by("apellido", "nombre")[:150])
    template = (
        "tablero/_lista_clientes.html"
        if request.headers.get("HX-Request")
        else "tablero/clientes.html"
    )
    return render(
        request,
        template,
        {
            **_obtener_contexto_cartera(request),
            "seccion_activa": "clientes",
            "clientes": clientes,
            "q": q,
        },
    )


@login_required
def cliente_form_view(request: HttpRequest, cliente_id: int | None = None) -> HttpResponse:
    cliente = (
        get_object_or_404(Cliente.objects.select_related("recomendado_por"), pk=cliente_id)
        if cliente_id
        else None
    )
    clientes_visibles_qs = _clientes_visibles(request)
    if cliente and not request.user.es_admin:
        if not clientes_visibles_qs.filter(pk=cliente.pk).exists():
            raise PermissionDenied("No tenés acceso para editar este cliente.")

    ctx_cartera = _obtener_contexto_cartera(request)
    recomendadores_qs = clientes_visibles_qs.exclude(
        pk=cliente.pk if cliente else None
    ).order_by("apellido", "nombre")

    if request.method == "POST":
        rec_id_raw = (request.POST.get("recomendado_por_id") or "").strip()
        recomendado_por = None
        if rec_id_raw.isdigit():
            recomendado_por = get_object_or_404(recomendadores_qs, pk=int(rec_id_raw))

        try:
            guardado = guardar_cliente(
                apellido=request.POST.get("apellido", ""),
                nombre=request.POST.get("nombre", ""),
                dni=request.POST.get("dni", ""),
                telefono=request.POST.get("telefono", ""),
                domicilio=request.POST.get("domicilio", ""),
                observaciones=request.POST.get("observaciones", ""),
                recomendado_por=recomendado_por,
                referencia_externa=request.POST.get("referencia_externa", ""),
                clientes_visibles_qs=clientes_visibles_qs,
                cliente=cliente,
                usuario=request.user,
                prestador_id=ctx_cartera["prestador_filtro_id"],
            )
            messages.success(request, f"Cliente {guardado.nombre_completo} guardado correctamente.")
            return redirect("tablero:ficha_cliente", cliente_id=guardado.id)
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))

    return render(
        request,
        "tablero/cliente_form.html",
        {
            **ctx_cartera,
            "seccion_activa": "clientes",
            "cliente": cliente,
            "recomendadores": list(recomendadores_qs),
        },
    )
