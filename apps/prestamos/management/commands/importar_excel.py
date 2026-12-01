"""Importador repetible desde el Excel prestamos3.xlsm con reporte de conciliación (Fase 1)."""

import re
import warnings
from collections import Counter
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

import openpyxl
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.auditoria.models import RegistroAuditoria
from apps.clientes.models import Cliente
from apps.cobranzas.models import DestinoImputacion, Imputacion, Pago
from apps.prestamos.models import (
    CERO,
    AjustePrestamo,
    ConceptoCuota,
    Cuota,
    EstadoPrestamo,
    ModalidadPrestamo,
    Moneda,
    Prestamo,
    TipoPrestamo,
)
from apps.usuarios.models import Prestador

CENTAVO = Decimal("0.01")
TASA_Q = Decimal("0.0001")

MAPA_MONEDA = {
    "Pesos (ARS)": Moneda.ARS,
    "Dólares (USD)": Moneda.USD,
    "Euros (EUR)": Moneda.EUR,
}

MAPA_MODALIDAD = {
    "diario": ModalidadPrestamo.DIARIO,
    "semanal": ModalidadPrestamo.SEMANAL,
    "quincenal": ModalidadPrestamo.QUINCENAL,
    "mensual": ModalidadPrestamo.MENSUAL,
    "x días": ModalidadPrestamo.X_DIAS,
}

MAPA_ESTADO_PRESTAMO = {
    "Activo": EstadoPrestamo.ACTIVO,
    "Pagado": EstadoPrestamo.CANCELADO,
    "Cancelado": EstadoPrestamo.CANCELADO,
}


def _a_decimal(valor: Any, quant: Decimal = CENTAVO) -> Decimal:
    if valor is None or valor == "":
        return Decimal("0").quantize(quant)
    return Decimal(str(valor)).quantize(quant, rounding=ROUND_HALF_UP)


def _a_fecha(valor: Any) -> date | None:
    if isinstance(valor, datetime):
        return valor.date()
    if isinstance(valor, date):
        return valor
    return None


def _separar_nombre(texto: str) -> tuple[str, str]:
    limpio = (texto or "").strip()
    if "," in limpio:
        partes = [p.strip() for p in limpio.split(",", 1)]
        return partes[0] or "Sin apellido", partes[1]
    return limpio or "Sin nombre", ""


def _extraer_numero_cuota(etiqueta: str) -> int | None:
    m = re.search(r"(\d+)", etiqueta or "")
    return int(m.group(1)) if m else None


class Command(BaseCommand):
    help = "Importa clientes, préstamos, cuotas y pagos desde el archivo .xlsm y concilia saldos."

    def add_arguments(self, parser) -> None:
        parser.add_argument("archivo", type=str, help="Ruta al archivo .xlsm")
        parser.add_argument(
            "--limpiar",
            action="store_true",
            help="Borra préstamos, cuotas, pagos y clientes previos antes de reimportar.",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Ejecuta toda la importación y conciliación en memoria y revierte al final.",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        ruta = Path(options["archivo"])
        if not ruta.exists():
            raise CommandError(f"No existe el archivo: {ruta}")

        warnings.filterwarnings("ignore", category=UserWarning, module="openpyxl")
        wb = openpyxl.load_workbook(ruta, data_only=True)

        alertas: list[str] = []
        excel_saldos_estados: Counter[str] = Counter()
        excel_pagos_moneda: Counter[str] = Counter()
        excel_prestado_moneda: Counter[str] = Counter()
        prestamos_deuda_bug = 0

        try:
            with transaction.atomic():
                if options["limpiar"]:
                    Imputacion.objects.all().delete()
                    Pago.objects.all().delete()
                    AjustePrestamo.objects.all().delete()
                    Cuota.objects.all().delete()
                    Prestamo.objects.all().delete()
                    Cliente.objects.all().delete()
                    RegistroAuditoria.objects.all().delete()

                # 1. Clientes
                ws_cli = wb["Clientes"]
                clientes_por_cod: dict[str, Cliente] = {}
                dnis_vistos: Counter[str] = Counter()
                clientes_omitidos_prueba = 0

                for r in range(5, ws_cli.max_row + 1):
                    cod_raw = ws_cli.cell(r, 2).value
                    if not cod_raw:
                        continue
                    cod = str(cod_raw).strip()
                    nom_raw = str(ws_cli.cell(r, 3).value or "").strip()
                    if cod == "Cli_001" and nom_raw.lower() == "pruebas":
                        clientes_omitidos_prueba += 1
                        continue

                    apellido, nombre = _separar_nombre(nom_raw)
                    dni = str(ws_cli.cell(r, 4).value or "").strip()
                    if dni.endswith(".0"):
                        dni = dni[:-2]
                    if dni:
                        dnis_vistos[dni] += 1

                    tel = str(ws_cli.cell(r, 6).value or "").strip()
                    if tel.endswith(".0"):
                        tel = tel[:-2]

                    cli, _ = Cliente.objects.update_or_create(
                        codigo_legacy=cod,
                        defaults={
                            "apellido": apellido,
                            "nombre": nombre,
                            "dni": dni,
                            "domicilio": str(ws_cli.cell(r, 5).value or "").strip(),
                            "telefono": tel,
                            "observaciones": str(ws_cli.cell(r, 7).value or "").strip(),
                        },
                    )
                    clientes_por_cod[cod] = cli

                for dni_dup, cant in dnis_vistos.items():
                    if cant > 1:
                        alertas.append(f"DNI duplicado en hoja Clientes: {dni_dup} ({cant} veces)")

                # Pre-lectura rápida de primera fecha de vencimiento por préstamo en Estados
                ws_es = wb["Estados"]
                primera_fecha_cuota: dict[int, date] = {}
                for r in range(5, ws_es.max_row + 1):
                    pid_es = ws_es.cell(r, 2).value
                    f_es = _a_fecha(ws_es.cell(r, 7).value)
                    if pid_es is not None and f_es is not None:
                        pid_int = int(pid_es)
                        if pid_int not in primera_fecha_cuota or f_es < primera_fecha_cuota[pid_int]:
                            primera_fecha_cuota[pid_int] = f_es

                # 2. Préstamos
                ws_pr = wb["Préstamos"]
                prestamos_por_id: dict[int, Prestamo] = {}
                prestadores_cache: dict[str, Prestador] = {}
                sin_tipo = 0

                for r in range(5, ws_pr.max_row + 1):
                    pid_raw = ws_pr.cell(r, 2).value
                    if pid_raw is None:
                        continue
                    pid = int(pid_raw)
                    cod_cli = str(ws_pr.cell(r, 3).value or "").strip()
                    cliente = clientes_por_cod.get(cod_cli)
                    if not cliente:
                        raise CommandError(f"Fila {r}: Préstamo {pid} referencia cliente inexistente {cod_cli}")

                    nombre_pres = str(ws_pr.cell(r, 15).value or "Sin asignar").strip()
                    if nombre_pres == "Cartera A":
                        nombre_pres = "Cartera A"
                    if nombre_pres not in prestadores_cache:
                        prestadores_cache[nombre_pres], _ = Prestador.objects.get_or_create(
                            nombre=nombre_pres
                        )

                    fecha_ot = _a_fecha(ws_pr.cell(r, 5).value)
                    if not fecha_ot:
                        fecha_ot = primera_fecha_cuota.get(pid, date(2025, 1, 1))
                        alertas.append(
                            f"Préstamo #{pid} sin Fecha de Crédito en Excel -> inferida {fecha_ot}"
                        )

                    capital = _a_decimal(ws_pr.cell(r, 6).value)
                    mod_raw = str(ws_pr.cell(r, 7).value or "mensual").strip().lower()
                    modalidad = MAPA_MODALIDAD.get(mod_raw, ModalidadPrestamo.MENSUAL)
                    tasa = _a_decimal(ws_pr.cell(r, 8).value, TASA_Q)
                    mon_raw = str(ws_pr.cell(r, 13).value or "Pesos (ARS)").strip()
                    moneda = MAPA_MONEDA.get(mon_raw, Moneda.ARS)
                    est_raw = str(ws_pr.cell(r, 14).value or "Activo").strip()
                    estado = MAPA_ESTADO_PRESTAMO.get(est_raw, EstadoPrestamo.ACTIVO)
                    tipo_raw = ws_pr.cell(r, 16).value
                    if not tipo_raw:
                        sin_tipo += 1
                        tipo = TipoPrestamo.CUOTA_FIJA
                    elif str(tipo_raw).strip() == "Solo interés":
                        tipo = TipoPrestamo.SOLO_INTERES
                    else:
                        tipo = TipoPrestamo.CUOTA_FIJA

                    deuda_excel = _a_decimal(ws_pr.cell(r, 11).value)
                    if deuda_excel < CERO:
                        prestamos_deuda_bug += 1

                    excel_prestado_moneda[moneda] += capital

                    pr = Prestamo.objects.create(
                        id_legacy=pid,
                        cliente=cliente,
                        prestador=prestadores_cache[nombre_pres],
                        fecha_otorgamiento=fecha_ot,
                        capital=capital,
                        moneda=moneda,
                        tipo=tipo,
                        modalidad=modalidad,
                        tasa_periodo=tasa,
                        cantidad_cuotas=1,
                        estado=estado,
                    )
                    prestamos_por_id[pid] = pr

                if sin_tipo:
                    alertas.append(f"{sin_tipo} préstamos sin Tipo en Excel -> asumidos como CUOTA_FIJA.")

                # Asignar cartera titular en fichas de Cliente (los sin préstamo en Excel quedan en la cartera principal)
                prestador_principal = (
                    Prestador.objects.filter(nombre__icontains="cartera_b").first()
                    or Prestador.objects.first()
                )
                for cli_obj in clientes_por_cod.values():
                    ultimo_pr = (
                        Prestamo.objects.filter(cliente=cli_obj)
                        .order_by("-fecha_otorgamiento", "-id")
                        .first()
                    )
                    duenio = ultimo_pr.prestador if ultimo_pr else prestador_principal
                    if duenio and cli_obj.prestador_id != duenio.id:
                        Cliente.objects.filter(pk=cli_obj.pk).update(prestador=duenio)

                # 3. Cuotas (hoja Estados)
                ws_es = wb["Estados"]
                cuotas_por_clave: dict[tuple[int, int], Cuota] = {}
                cuotas_huerfanas = 0
                cuotas_a_crear: list[Cuota] = []
                conteo_cuotas_pr: Counter[int] = Counter()

                for r in range(5, ws_es.max_row + 1):
                    pid_raw = ws_es.cell(r, 2).value
                    if pid_raw is None:
                        continue
                    pid = int(pid_raw)
                    pr = prestamos_por_id.get(pid)
                    if not pr:
                        cuotas_huerfanas += 1
                        alertas.append(f"Fila {r} en Estados: préstamo #{pid} inexistente en hoja Préstamos (omitida).")
                        continue

                    etiqueta = str(ws_es.cell(r, 6).value or "").strip()
                    num = _extraer_numero_cuota(etiqueta)
                    if num is None:
                        raise CommandError(f"Fila {r} en Estados: etiqueta de cuota inválida '{etiqueta}'")

                    f_vence = _a_fecha(ws_es.cell(r, 7).value) or pr.fecha_otorgamiento
                    importe = _a_decimal(ws_es.cell(r, 8).value)
                    saldo_excel_fila = _a_decimal(ws_es.cell(r, 10).value)
                    excel_saldos_estados[pr.moneda] += max(CERO, saldo_excel_fila)

                    concepto = (
                        ConceptoCuota.INTERES
                        if pr.tipo == TipoPrestamo.SOLO_INTERES
                        else ConceptoCuota.CUOTA
                    )
                    cuotas_a_crear.append(
                        Cuota(
                            prestamo=pr,
                            numero=num,
                            concepto=concepto,
                            fecha_vencimiento=f_vence,
                            importe=importe,
                            observaciones=str(ws_es.cell(r, 15).value or "").strip()[:255],
                        )
                    )
                    conteo_cuotas_pr[pid] += 1

                Cuota.objects.bulk_create(cuotas_a_crear)
                for c in Cuota.objects.select_related("prestamo").all():
                    if c.prestamo.id_legacy is not None:
                        cuotas_por_clave[(c.prestamo.id_legacy, c.numero)] = c

                for pid, cant in conteo_cuotas_pr.items():
                    if cant > 1:
                        Prestamo.objects.filter(id_legacy=pid).update(cantidad_cuotas=cant)

                # 4. Pagos e imputaciones
                ws_pg = wb["Pagos"]
                for r in range(5, ws_pg.max_row + 1):
                    pgid_raw = ws_pg.cell(r, 2).value
                    pid_raw = ws_pg.cell(r, 3).value
                    if pgid_raw is None and pid_raw is None:
                        continue
                    pgid = int(pgid_raw)
                    pid = int(pid_raw)
                    pr = prestamos_por_id[pid]

                    f_pago = _a_fecha(ws_pg.cell(r, 7).value) or pr.fecha_otorgamiento
                    if f_pago.year < 2020 or f_pago.year > 2030:
                        alertas.append(
                            f"Pago ID #{pgid} (Préstamo #{pid}) tiene fecha anómala en Excel: {f_pago}"
                        )

                    monto = _a_decimal(ws_pg.cell(r, 8).value)
                    mon_raw = str(ws_pg.cell(r, 9).value or "").strip()
                    moneda = MAPA_MONEDA.get(mon_raw, pr.moneda)
                    nota = str(ws_pg.cell(r, 10).value or "").strip()[:255]
                    etiqueta_cuota = str(ws_pg.cell(r, 6).value or "").strip()

                    excel_pagos_moneda[moneda] += monto

                    pago = Pago.objects.create(
                        id_legacy=pgid,
                        prestamo=pr,
                        fecha=f_pago,
                        monto=monto,
                        moneda=moneda,
                        nota=nota,
                    )

                    if etiqueta_cuota.lower() == "capital":
                        Imputacion.objects.create(
                            pago=pago,
                            tipo_destino=DestinoImputacion.CAPITAL,
                            cuota=None,
                            monto=monto,
                        )
                    else:
                        num_cuota = _extraer_numero_cuota(etiqueta_cuota)
                        cuota_obj = cuotas_por_clave.get((pid, num_cuota or 0))
                        if not cuota_obj:
                            raise CommandError(
                                f"Pago #{pgid} apunta a '{etiqueta_cuota}' inexistente en préstamo #{pid}"
                            )
                        Imputacion.objects.create(
                            pago=pago,
                            tipo_destino=DestinoImputacion.CUOTA,
                            cuota=cuota_obj,
                            monto=monto,
                        )

                # 5. Conciliación matemática
                app_saldos_cuotas: Counter[str] = Counter()
                for c in Cuota.objects.select_related("prestamo").prefetch_related(
                    "imputaciones__pago"
                ):
                    app_saldos_cuotas[c.prestamo.moneda] += c.saldo

                app_pagos_moneda: Counter[str] = Counter()
                for pg in Pago.objects.filter(anulado=False):
                    app_pagos_moneda[pg.moneda] += pg.monto

                self.stdout.write("\n" + "=" * 72)
                self.stdout.write(self.style.SUCCESS("REPORTE DE CONCILIACIÓN: EXCEL vs. APP"))
                self.stdout.write("=" * 72)
                self.stdout.write(
                    f"Clientes importados:  {Cliente.objects.count()} "
                    f"(omitido registro de prueba: {clientes_omitidos_prueba})"
                )
                self.stdout.write(f"Préstamos importados: {Prestamo.objects.count()}")
                self.stdout.write(
                    f"Cuotas importadas:    {Cuota.objects.count()} "
                    f"(huérfanas en Excel omitidas: {cuotas_huerfanas})"
                )
                self.stdout.write(f"Pagos importados:     {Pago.objects.count()}")
                self.stdout.write("-" * 72)

                for mon in (Moneda.ARS, Moneda.USD):
                    dif_pagos = app_pagos_moneda[mon] - excel_pagos_moneda[mon]
                    dif_saldos = app_saldos_cuotas[mon] - excel_saldos_estados[mon]
                    self.stdout.write(
                        f"[{mon}] Suma Pagos     -> Excel: {excel_pagos_moneda[mon]:>15,.2f} | "
                        f"App: {app_pagos_moneda[mon]:>15,.2f} | Dif: {dif_pagos:,.2f}"
                    )
                    self.stdout.write(
                        f"[{mon}] Saldo Estados  -> Excel: {excel_saldos_estados[mon]:>15,.2f} | "
                        f"App: {app_saldos_cuotas[mon]:>15,.2f} | Dif: {dif_saldos:,.2f}"
                    )

                self.stdout.write("-" * 72)
                self.stdout.write(
                    f"Bug detectado en hoja Préstamos del Excel: {prestamos_deuda_bug} préstamos "
                    f"figuraban con deuda negativa falsa y quedaron corregidos."
                )
                if alertas:
                    self.stdout.write(self.style.WARNING("\nObservaciones de calidad de datos:"))
                    for al in alertas:
                        self.stdout.write(f"  - {al}")
                self.stdout.write("=" * 72 + "\n")

                if options["dry_run"]:
                    raise RuntimeError("__DRY_RUN_ROLLBACK__")
        except RuntimeError as exc:
            if str(exc) == "__DRY_RUN_ROLLBACK__":
                self.stdout.write(
                    self.style.NOTICE("Modo --dry-run completado: transacción revertida sin guardar datos reales.")
                )
            else:
                raise
