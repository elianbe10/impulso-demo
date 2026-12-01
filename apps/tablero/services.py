"""Servicios analíticos que replican todas las tablas de las hojas Inicio, Estado de Cuenta y Estados."""

import calendar
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from io import BytesIO

import openpyxl
from openpyxl.styles import Font, PatternFill

from apps.clientes.models import Cliente
from apps.cobranzas.models import MedioPago, Pago
from apps.prestamos.models import (
    CERO,
    Cuota,
    EstadoCuota,
    EstadoPrestamo,
    Moneda,
    Prestamo,
)

MONEDAS_ORDEN = (Moneda.ARS, Moneda.USD, Moneda.EUR)


@dataclass
class BloqueIndicador:
    prestado: dict[str, Decimal]
    a_cobrar: dict[str, Decimal]
    pagado: dict[str, Decimal]
    saldo: dict[str, Decimal]


@dataclass
class ArqueoDia:
    cantidad_pagos: int
    total_ars: Decimal
    efectivo_ars: Decimal
    transferencia_ars: Decimal
    total_usd: Decimal
    efectivo_usd: Decimal
    transferencia_usd: Decimal


@dataclass
class FilaPeriodo:
    clave_mes: str  # YYYY-MM
    etiqueta: str
    es_mes_actual: bool
    cobranza_ars: Decimal
    cobranza_usd: Decimal
    cobranza_eur: Decimal
    proyeccion_ars: Decimal
    proyeccion_usd: Decimal
    proyeccion_eur: Decimal
    otorgado_ars: Decimal
    otorgado_usd: Decimal
    otorgado_eur: Decimal


MESES_CORTOS = {
    1: "ene",
    2: "feb",
    3: "mar",
    4: "abr",
    5: "may",
    6: "jun",
    7: "jul",
    8: "ago",
    9: "sep",
    10: "oct",
    11: "nov",
    12: "dic",
}

MESES_LARGOS = {
    1: "Enero",
    2: "Febrero",
    3: "Marzo",
    4: "Abril",
    5: "Mayo",
    6: "Junio",
    7: "Julio",
    8: "Agosto",
    9: "Septiembre",
    10: "Octubre",
    11: "Noviembre",
    12: "Diciembre",
}


def formatear_mes(anio: int, mes: int) -> str:
    return f"{MESES_CORTOS[mes]} {anio}"


def calcular_indicadores(prestamos: Iterable[Prestamo], solo_activos: bool = False) -> BloqueIndicador:
    prestado = {m: CERO for m in MONEDAS_ORDEN}
    a_cobrar = {m: CERO for m in MONEDAS_ORDEN}
    pagado = {m: CERO for m in MONEDAS_ORDEN}
    saldo = {m: CERO for m in MONEDAS_ORDEN}

    for p in prestamos:
        if p.estado == EstadoPrestamo.ANULADO:
            continue
        if solo_activos and p.estado != EstadoPrestamo.ACTIVO:
            continue
        m = p.moneda
        prestado[m] += p.desembolso_real
        if p.estado == EstadoPrestamo.REFINANCIADO:
            # En el préstamo absorbido solo computa lo efectivamente cobrado antes de refinanciar;
            # el saldo pendiente ya figura en `a_cobrar` y `saldo` del nuevo préstamo renovado.
            a_cobrar[m] += p.total_pagado
        else:
            a_cobrar[m] += p.total_a_cobrar
        pagado[m] += p.total_pagado
        saldo[m] += p.deuda_total

    return BloqueIndicador(
        prestado=prestado,
        a_cobrar=a_cobrar,
        pagado=pagado,
        saldo=saldo,
    )


def contar_cuotas_por_estado(cuotas: Iterable[Cuota], hoy: date) -> dict[str, int]:
    conteo = {
        "PAGADO": 0,
        "PAGADO_ATRASADO": 0,
        "PARCIAL": 0,
        "VENCIDO": 0,
        "PENDIENTE": 0,
        "TOTAL": 0,
    }
    for c in cuotas:
        est = c.calcular_estado(hoy)
        if est == EstadoCuota.PAGADO:
            conteo["PAGADO"] += 1
        elif est == EstadoCuota.PAGADO_ATRASADO:
            conteo["PAGADO_ATRASADO"] += 1
        elif est in (EstadoCuota.PARCIAL, EstadoCuota.PARCIAL_VENCIDO):
            conteo["PARCIAL"] += 1
        elif est == EstadoCuota.VENCIDO:
            conteo["VENCIDO"] += 1
        else:
            conteo["PENDIENTE"] += 1
        conteo["TOTAL"] += 1
    return conteo


def sumar_saldos_por_moneda(cuotas: Iterable[Cuota]) -> dict[str, Decimal]:
    totales = {m: CERO for m in MONEDAS_ORDEN}
    for c in cuotas:
        totales[c.prestamo.moneda] += c.saldo
    return totales


def calcular_arqueo_dia(pagos_hoy: Iterable[Pago]) -> ArqueoDia:
    """Calcula el arqueo en vivo de los cobros válidos registrados en el día (ARS y USD por medio)."""
    cant = 0
    tot_ars = ef_ars = tr_ars = CERO
    tot_usd = ef_usd = tr_usd = CERO

    for pg in pagos_hoy:
        if pg.anulado:
            continue
        cant += 1
        if pg.moneda == Moneda.ARS:
            tot_ars += pg.monto
            if pg.medio_pago == MedioPago.TRANSFERENCIA:
                tr_ars += pg.monto
            else:
                ef_ars += pg.monto
        elif pg.moneda == Moneda.USD:
            tot_usd += pg.monto
            if pg.medio_pago == MedioPago.TRANSFERENCIA:
                tr_usd += pg.monto
            else:
                ef_usd += pg.monto

    return ArqueoDia(
        cantidad_pagos=cant,
        total_ars=tot_ars,
        efectivo_ars=ef_ars,
        transferencia_ars=tr_ars,
        total_usd=tot_usd,
        efectivo_usd=ef_usd,
        transferencia_usd=tr_usd,
    )


def construir_resumen_periodos(
    prestamos: list[Prestamo],
    cuotas: list[Cuota],
    hoy: date,
) -> dict[str, object]:
    """Construye la tabla maestra 'RESUMEN POR PERÍODO — COBRANZAS, PROYECCIÓN Y PRÉSTAMOS'."""
    cobranzas: dict[tuple[int, int], dict[str, Decimal]] = defaultdict(
        lambda: {m: CERO for m in MONEDAS_ORDEN}
    )
    proyeccion: dict[tuple[int, int], dict[str, Decimal]] = defaultdict(
        lambda: {m: CERO for m in MONEDAS_ORDEN}
    )
    otorgados: dict[tuple[int, int], dict[str, Decimal]] = defaultdict(
        lambda: {m: CERO for m in MONEDAS_ORDEN}
    )

    meses_presentes: set[tuple[int, int]] = {(hoy.year, hoy.month)}

    for p in prestamos:
        if p.estado == EstadoPrestamo.ANULADO:
            continue
        ym_ot = (p.fecha_otorgamiento.year, p.fecha_otorgamiento.month)
        otorgados[ym_ot][p.moneda] += p.desembolso_real
        meses_presentes.add(ym_ot)

        for pg in p.pagos.all():
            if pg.anulado:
                continue
            ym_pg = (pg.fecha.year, pg.fecha.month)
            cobranzas[ym_pg][pg.moneda] += pg.monto
            meses_presentes.add(ym_pg)

    for c in cuotas:
        if c.saldo > CERO and c.prestamo.estado == EstadoPrestamo.ACTIVO:
            ym_v = (c.fecha_vencimiento.year, c.fecha_vencimiento.month)
            proyeccion[ym_v][c.prestamo.moneda] += c.saldo
            meses_presentes.add(ym_v)

    # Filtrar años razonables (evitar que un typo como año 2776 genere 9.000 filas)
    meses_validos = sorted(ym for ym in meses_presentes if 2024 <= ym[0] <= hoy.year + 3)
    if not meses_validos:
        meses_validos = [(hoy.year, hoy.month)]

    filas: list[FilaPeriodo] = []
    totales = {
        "cobranza": {m: CERO for m in MONEDAS_ORDEN},
        "proyeccion": {m: CERO for m in MONEDAS_ORDEN},
        "otorgado": {m: CERO for m in MONEDAS_ORDEN},
    }

    for anio, mes in meses_validos:
        ym = (anio, mes)
        for m in MONEDAS_ORDEN:
            totales["cobranza"][m] += cobranzas[ym][m]
            totales["proyeccion"][m] += proyeccion[ym][m]
            totales["otorgado"][m] += otorgados[ym][m]

        filas.append(
            FilaPeriodo(
                clave_mes=f"{anio:04d}-{mes:02d}",
                etiqueta=formatear_mes(anio, mes),
                es_mes_actual=(anio == hoy.year and mes == hoy.month),
                cobranza_ars=cobranzas[ym][Moneda.ARS],
                cobranza_usd=cobranzas[ym][Moneda.USD],
                cobranza_eur=cobranzas[ym][Moneda.EUR],
                proyeccion_ars=proyeccion[ym][Moneda.ARS],
                proyeccion_usd=proyeccion[ym][Moneda.USD],
                proyeccion_eur=proyeccion[ym][Moneda.EUR],
                otorgado_ars=otorgados[ym][Moneda.ARS],
                otorgado_usd=otorgados[ym][Moneda.USD],
                otorgado_eur=otorgados[ym][Moneda.EUR],
            )
        )

    return {"filas": filas, "totales": totales, "meses_disponibles": [(f.clave_mes, f.etiqueta) for f in filas]}


def filtrar_cuotas_operativas(
    cuotas: list[Cuota],
    hoy: date,
    clave_mes: str,
) -> dict[str, list[Cuota]]:
    fin_semana = hoy + timedelta(days=7)
    vencidas: list[Cuota] = []
    vencen_hoy: list[Cuota] = []
    esta_semana: list[Cuota] = []
    del_mes: list[Cuota] = []

    try:
        anio_sel, mes_sel = [int(x) for x in clave_mes.split("-")]
    except ValueError:
        anio_sel, mes_sel = hoy.year, hoy.month

    for c in cuotas:
        if c.prestamo.estado != EstadoPrestamo.ACTIVO or c.saldo <= CERO:
            continue
        if c.fecha_vencimiento < hoy:
            vencidas.append(c)
        elif c.fecha_vencimiento == hoy:
            vencen_hoy.append(c)
        elif hoy < c.fecha_vencimiento <= fin_semana:
            esta_semana.append(c)
        if c.fecha_vencimiento.year == anio_sel and c.fecha_vencimiento.month == mes_sel:
            del_mes.append(c)

    return {
        "vencidas": vencidas,
        "vencen_hoy": vencen_hoy,
        "esta_semana": esta_semana,
        "del_mes": del_mes,
    }


def exportar_cuotas_excel(cuotas: list[Cuota], hoy: date) -> bytes:
    """Exporta cualquier listado de cuotas a .xlsx para respaldo/plan B (01 - Visión y Alcance)."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Estados"

    encabezados = [
        "ID Préstamo",
        "Código Cliente",
        "Cliente",
        "Modalidad",
        "Cuota",
        "Fecha Vence",
        "Importe Cuota",
        "Pagado",
        "Saldo",
        "Moneda",
        "Fecha Últ. Pago",
        "Estado",
        "Días",
        "Prestador",
        "Observaciones",
    ]
    ws.append(encabezados)
    header_fill = PatternFill(start_color="1E3A8A", end_color="1E3A8A", fill_type="solid")
    header_font = Font(color="FFFFFF", bold=True)
    for col_idx in range(1, len(encabezados) + 1):
        celda = ws.cell(1, col_idx)
        celda.fill = header_fill
        celda.font = header_font

    for c in cuotas:
        ws.append(
            [
                c.prestamo.id_legacy or c.prestamo_id,
                c.prestamo.cliente.codigo_legacy or f"ID-{c.prestamo.cliente_id}",
                c.prestamo.cliente.nombre_completo,
                c.prestamo.get_modalidad_display(),
                f"Cuota - {c.numero}",
                c.fecha_vencimiento.isoformat(),
                float(c.importe),
                float(c.pagado),
                float(c.saldo),
                c.prestamo.moneda,
                c.fecha_ultimo_pago.isoformat() if c.fecha_ultimo_pago else "",
                c.calcular_estado(hoy),
                c.leyenda_dias(hoy),
                c.prestamo.prestador.nombre,
                c.observaciones,
            ]
        )

    buffer = BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


def _estilizar_encabezado(ws, encabezados: list[str]) -> None:
    ws.append(encabezados)
    ws.freeze_panes = "A2"
    header_fill = PatternFill(start_color="0A4D3C", end_color="0A4D3C", fill_type="solid")
    header_font = Font(color="FFFFFF", bold=True)
    for col_idx in range(1, len(encabezados) + 1):
        celda = ws.cell(1, col_idx)
        celda.fill = header_fill
        celda.font = header_font


def exportar_cartera_completa_excel(
    *,
    clientes: list[Cliente],
    prestamos: list[Prestamo],
    cuotas: list[Cuota],
    pagos: list[Pago],
    hoy: date,
) -> bytes:
    """Genera el Excel Maestro completo de 4 hojas (Clientes, Préstamos, Estados, Pagos)."""
    wb = openpyxl.Workbook()

    # 1. Hoja Clientes
    ws_cli = wb.active
    ws_cli.title = "Clientes"
    _estilizar_encabezado(
        ws_cli,
        [
            "Código",
            "Apellido",
            "Nombre",
            "DNI",
            "Teléfono",
            "Domicilio",
            "Cartera Titular",
            "Recomendado Por",
            "Observaciones",
        ],
    )
    for cli in clientes:
        ws_cli.append(
            [
                cli.codigo_legacy or f"ID-{cli.id}",
                cli.apellido,
                cli.nombre,
                cli.dni,
                cli.telefono,
                cli.domicilio,
                cli.prestador.nombre if cli.prestador else "",
                cli.etiqueta_recomendador,
                cli.observaciones,
            ]
        )

    # 2. Hoja Préstamos
    ws_pr = wb.create_sheet("Préstamos")
    _estilizar_encabezado(
        ws_pr,
        [
            "ID Préstamo",
            "Código Cliente",
            "Cliente",
            "Fecha Crédito",
            "1° Vencimiento",
            "Tipo",
            "Modalidad",
            "Moneda",
            "Capital",
            "Tasa (%)",
            "Total a Cobrar",
            "Total Pagado",
            "Ganancia (Yo)",
            "Deuda (El)",
            "Cuotas Restantes",
            "Estado",
            "Prestador",
            "Observaciones",
        ],
    )
    for p in prestamos:
        ws_pr.append(
            [
                p.id_legacy or p.id,
                p.cliente.codigo_legacy or f"ID-{p.cliente_id}",
                p.cliente.nombre_completo,
                p.fecha_otorgamiento.isoformat(),
                p.fecha_primera_cuota.isoformat() if p.fecha_primera_cuota else "",
                p.get_tipo_display(),
                p.get_modalidad_display(),
                p.moneda,
                float(p.capital),
                float(p.tasa_periodo * Decimal("100")),
                float(p.total_a_cobrar),
                float(p.total_pagado),
                float(p.ganancia_realizada),
                float(p.deuda_total),
                p.cuotas_restantes,
                p.get_estado_display(),
                p.prestador.nombre,
                p.observaciones,
            ]
        )

    # 3. Hoja Estados
    ws_es = wb.create_sheet("Estados")
    _estilizar_encabezado(
        ws_es,
        [
            "ID Préstamo",
            "Código Cliente",
            "Cliente",
            "Modalidad",
            "Cuota",
            "Fecha Vence",
            "Importe Cuota",
            "Pagado",
            "Saldo",
            "Moneda",
            "Fecha Últ. Pago",
            "Estado",
            "Días",
            "Prestador",
            "Observaciones",
        ],
    )
    for c in cuotas:
        ws_es.append(
            [
                c.prestamo.id_legacy or c.prestamo_id,
                c.prestamo.cliente.codigo_legacy or f"ID-{c.prestamo.cliente_id}",
                c.prestamo.cliente.nombre_completo,
                c.prestamo.get_modalidad_display(),
                f"Cuota - {c.numero}",
                c.fecha_vencimiento.isoformat(),
                float(c.importe),
                float(c.pagado),
                float(c.saldo),
                c.prestamo.moneda,
                c.fecha_ultimo_pago.isoformat() if c.fecha_ultimo_pago else "",
                c.calcular_estado(hoy),
                c.leyenda_dias(hoy),
                c.prestamo.prestador.nombre,
                c.observaciones,
            ]
        )

    # 4. Hoja Pagos
    ws_pg = wb.create_sheet("Pagos")
    _estilizar_encabezado(
        ws_pg,
        [
            "ID Pago",
            "ID Préstamo",
            "Cliente",
            "Imputación",
            "Fecha Pago",
            "Moneda",
            "Monto",
            "Medio de Pago",
            "Estado",
            "Motivo Anulación",
            "Nota",
            "Prestador",
        ],
    )
    for pg in pagos:
        imputaciones_txt = ", ".join(
            f"Cuota {imp.cuota.numero}" if imp.cuota else "Capital"
            for imp in pg.imputaciones.all()
        )
        ws_pg.append(
            [
                pg.id_legacy or pg.id,
                pg.prestamo.id_legacy or pg.prestamo_id,
                pg.prestamo.cliente.nombre_completo,
                imputaciones_txt,
                pg.fecha.isoformat(),
                pg.moneda,
                float(pg.monto),
                pg.get_medio_pago_display(),
                "Anulado" if pg.anulado else "Válido",
                pg.motivo_anulacion,
                pg.nota,
                pg.prestamo.prestador.nombre,
            ]
        )

    buffer = BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


def construir_calendario_mensual(
    *,
    cuotas: list[Cuota],
    anio: int,
    mes: int,
    hoy: date,
    dia_seleccionado: date | None = None,
) -> dict[str, object]:
    """Construye la matriz mensual (Lun-Dom) y la agenda móvil compacta con vencimientos y promesas (RF-14)."""
    eventos_por_dia: dict[date, list[dict[str, object]]] = defaultdict(list)
    pendiente_mes = {m: CERO for m in MONEDAS_ORDEN}
    cant_promesas_mes = 0

    for c in cuotas:
        est = c.calcular_estado(hoy)
        pend = c.saldo > CERO and c.prestamo.estado == EstadoPrestamo.ACTIVO
        vence_hoy = pend and (c.fecha_vencimiento == hoy)

        if c.fecha_vencimiento.year == anio and c.fecha_vencimiento.month == mes:
            eventos_por_dia[c.fecha_vencimiento].append(
                {
                    "cuota": c,
                    "es_promesa": False,
                    "estado": est,
                    "pendiente": pend,
                    "vence_hoy": vence_hoy,
                }
            )
            if pend:
                pendiente_mes[c.prestamo.moneda] += c.saldo

        if pend and c.fecha_promesa:
            if c.fecha_promesa.year == anio and c.fecha_promesa.month == mes:
                cant_promesas_mes += 1
                if c.fecha_promesa != c.fecha_vencimiento:
                    eventos_por_dia[c.fecha_promesa].append(
                        {
                            "cuota": c,
                            "es_promesa": True,
                            "estado": est,
                            "pendiente": True,
                            "vence_hoy": (c.fecha_promesa == hoy),
                        }
                    )

    def _prioridad_evento(ev: dict[str, object]) -> int:
        if not ev["pendiente"]:
            return 6
        cuota_obj = ev["cuota"]
        if getattr(cuota_obj, "listo_para_cobrar", False):
            return 0
        if ev.get("vence_hoy"):
            return 1
        if ev.get("es_promesa"):
            return 2
        if ev.get("estado") in ("VENCIDO", "PARCIAL_VENCIDO"):
            return 3
        if ev.get("estado") == "PARCIAL":
            return 4
        return 5

    # Ordenar dentro de cada día: 1) Listo ($) 2) Vence hoy 3) Promesa 4) Vencido 5) Pendiente 6) Pagado
    for lista_ev in eventos_por_dia.values():
        lista_ev.sort(
            key=lambda ev: (
                _prioridad_evento(ev),
                ev["cuota"].prestamo.cliente.apellido.lower(),
            )
        )

    dia_explicito = (
        dia_seleccionado is not None
        and dia_seleccionado.year == anio
        and dia_seleccionado.month == mes
    )
    if not dia_explicito:
        if hoy.year == anio and hoy.month == mes:
            dia_seleccionado = hoy
        else:
            dias_con_mov = sorted(d for d in eventos_por_dia if d.year == anio and d.month == mes)
            dia_seleccionado = dias_con_mov[0] if dias_con_mov else date(anio, mes, 1)

    cal = calendar.Calendar(firstweekday=0)
    semanas: list[list[dict[str, object]]] = []
    dias_con_actividad: list[dict[str, object]] = []

    for semana_fechas in cal.monthdatescalendar(anio, mes):
        fila_semana: list[dict[str, object]] = []
        for f in semana_fechas:
            evs = eventos_por_dia.get(f, [])
            celda = {
                "fecha": f,
                "en_mes": f.month == mes,
                "es_hoy": f == hoy,
                "es_seleccionado": f == dia_seleccionado,
                "eventos": evs,
            }
            fila_semana.append(celda)
            if f.month == mes and evs:
                dias_con_actividad.append(celda)
        semanas.append(fila_semana)

    mes_ant_anio, mes_ant = (anio - 1, 12) if mes == 1 else (anio, mes - 1)
    mes_sig_anio, mes_sig = (anio + 1, 1) if mes == 12 else (anio, mes + 1)

    return {
        "titulo_mes": f"{MESES_LARGOS[mes]} {anio}",
        "clave_mes": f"{anio:04d}-{mes:02d}",
        "mes_anterior": f"{mes_ant_anio:04d}-{mes_ant:02d}",
        "mes_siguiente": f"{mes_sig_anio:04d}-{mes_sig:02d}",
        "hoy_iso": hoy.isoformat(),
        "hoy_weekday": hoy.weekday() if (hoy.year == anio and hoy.month == mes) else -1,
        "dia_explicito": dia_explicito,
        "semanas": semanas,
        "dias_con_actividad": dias_con_actividad,
        "dia_seleccionado": dia_seleccionado,
        "eventos_dia_sel": eventos_por_dia.get(dia_seleccionado, []),
        "pendiente_mes": pendiente_mes,
        "cant_promesas_mes": cant_promesas_mes,
    }
