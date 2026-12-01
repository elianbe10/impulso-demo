"""Servicios de cálculo de cuotas, vencimientos y ciclo de vida de préstamos."""

import calendar
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction

from apps.auditoria.models import AccionAuditoria
from apps.auditoria.services import registrar_auditoria
from apps.clientes.models import Cliente
from apps.prestamos.models import (
    CERO,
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


@dataclass(frozen=True)
class CuotaSimulada:
    numero: int
    concepto: str
    fecha_vencimiento: date
    importe: Decimal


@dataclass(frozen=True)
class SimulacionPrestamo:
    capital: Decimal
    interes_total: Decimal
    total_a_pagar: Decimal
    cuotas: list[CuotaSimulada]


def verificar_permiso_cartera(usuario: Any, prestador_id: int) -> None:
    """RN-07: verifica que el usuario tenga acceso a la cartera del prestador."""
    if usuario is None:
        return
    if not usuario.puede_acceder_prestador(prestador_id):
        raise PermissionDenied("No tenés permisos para operar sobre la cartera de otro prestador.")


def sumar_meses(fecha_base: date, meses: int) -> date:
    """Suma meses calendario ajustando al último día válido si no existe (RN-03 / T-05)."""
    mes_cero = (fecha_base.month - 1) + meses
    anio = fecha_base.year + mes_cero // 12
    mes = (mes_cero % 12) + 1
    ultimo_dia = calendar.monthrange(anio, mes)[1]
    return date(anio, mes, min(fecha_base.day, ultimo_dia))


def calcular_vencimiento_periodo(
    fecha_base: date,
    modalidad: str,
    numero_periodo: int,
    dias_periodo: int | None = None,
) -> date:
    if modalidad == ModalidadPrestamo.DIARIO:
        return fecha_base + timedelta(days=numero_periodo)
    if modalidad == ModalidadPrestamo.SEMANAL:
        return fecha_base + timedelta(days=7 * numero_periodo)
    if modalidad == ModalidadPrestamo.QUINCENAL:
        return fecha_base + timedelta(days=15 * numero_periodo)
    if modalidad == ModalidadPrestamo.MENSUAL:
        return sumar_meses(fecha_base, numero_periodo)
    if modalidad == ModalidadPrestamo.X_DIAS:
        if not dias_periodo or dias_periodo < 1:
            raise ValidationError("La modalidad 'Cada X días' requiere indicar días >= 1.")
        return fecha_base + timedelta(days=dias_periodo * numero_periodo)
    raise ValidationError(f"Modalidad desconocida: {modalidad}")


def simular_prestamo(
    *,
    capital: Decimal,
    tasa_periodo: Decimal,
    cantidad_cuotas: int,
    tipo: str = TipoPrestamo.CUOTA_FIJA,
    modalidad: str = ModalidadPrestamo.MENSUAL,
    fecha_otorgamiento: date,
    fecha_primera_cuota: date | None = None,
    dias_periodo: int | None = None,
) -> SimulacionPrestamo:
    """Calcula el cronograma exacto según RN-01, RN-02, RN-03 y RF-05 (1° cuota elegible)."""
    capital_q = Decimal(capital).quantize(CENTAVO, rounding=ROUND_HALF_UP)
    tasa_q = Decimal(tasa_periodo)

    if capital_q <= CERO:
        raise ValidationError("El capital del préstamo debe ser mayor a cero.")
    if tasa_q < CERO:
        raise ValidationError("La tasa de interés no puede ser negativa.")
    if cantidad_cuotas < 1:
        raise ValidationError("La cantidad de cuotas debe ser al menos 1.")
    if fecha_primera_cuota is not None and fecha_primera_cuota < fecha_otorgamiento:
        raise ValidationError(
            "La fecha de la 1° cuota no puede ser anterior a la fecha de otorgamiento."
        )

    if tipo == TipoPrestamo.SOLO_INTERES:
        importe_interes = (capital_q * tasa_q).quantize(CENTAVO, rounding=ROUND_HALF_UP)
        vencimiento = (
            fecha_primera_cuota
            if fecha_primera_cuota is not None
            else calcular_vencimiento_periodo(fecha_otorgamiento, modalidad, 1, dias_periodo)
        )
        cuota = CuotaSimulada(
            numero=1,
            concepto=ConceptoCuota.INTERES,
            fecha_vencimiento=vencimiento,
            importe=importe_interes,
        )
        return SimulacionPrestamo(
            capital=capital_q,
            interes_total=importe_interes,
            total_a_pagar=capital_q + importe_interes,
            cuotas=[cuota],
        )

    interes_total = (capital_q * tasa_q * Decimal(cantidad_cuotas)).quantize(
        CENTAVO, rounding=ROUND_HALF_UP
    )
    total_a_pagar = capital_q + interes_total
    cuota_base = (total_a_pagar / Decimal(cantidad_cuotas)).quantize(
        CENTAVO, rounding=ROUND_HALF_UP
    )

    cuotas: list[CuotaSimulada] = []
    acumulado = CERO
    for i in range(1, cantidad_cuotas + 1):
        if fecha_primera_cuota is not None:
            vencimiento = (
                fecha_primera_cuota
                if i == 1
                else calcular_vencimiento_periodo(
                    fecha_primera_cuota, modalidad, i - 1, dias_periodo
                )
            )
        else:
            vencimiento = calcular_vencimiento_periodo(
                fecha_otorgamiento, modalidad, i, dias_periodo
            )
        if i < cantidad_cuotas:
            importe = cuota_base
            acumulado += importe
        else:
            # RN-01: la última cuota absorbe cualquier diferencia de centavos
            importe = total_a_pagar - acumulado
        cuotas.append(
            CuotaSimulada(
                numero=i,
                concepto=ConceptoCuota.CUOTA,
                fecha_vencimiento=vencimiento,
                importe=importe,
            )
        )

    return SimulacionPrestamo(
        capital=capital_q,
        interes_total=interes_total,
        total_a_pagar=total_a_pagar,
        cuotas=cuotas,
    )


@transaction.atomic
def crear_prestamo(
    *,
    cliente: Cliente,
    prestador: Prestador,
    capital: Decimal,
    moneda: str = Moneda.ARS,
    tasa_periodo: Decimal = Decimal("0"),
    cantidad_cuotas: int = 1,
    tipo: str = TipoPrestamo.CUOTA_FIJA,
    modalidad: str = ModalidadPrestamo.MENSUAL,
    fecha_otorgamiento: date,
    fecha_primera_cuota: date | None = None,
    dias_periodo: int | None = None,
    observaciones: str = "",
    usuario: Any = None,
) -> Prestamo:
    verificar_permiso_cartera(usuario, prestador.id)

    simulacion = simular_prestamo(
        capital=capital,
        tasa_periodo=tasa_periodo,
        cantidad_cuotas=cantidad_cuotas,
        tipo=tipo,
        modalidad=modalidad,
        fecha_otorgamiento=fecha_otorgamiento,
        fecha_primera_cuota=fecha_primera_cuota,
        dias_periodo=dias_periodo,
    )

    prestamo = Prestamo.objects.create(
        cliente=cliente,
        prestador=prestador,
        fecha_otorgamiento=fecha_otorgamiento,
        fecha_primera_cuota=fecha_primera_cuota,
        capital=simulacion.capital,
        moneda=moneda,
        tipo=tipo,
        modalidad=modalidad,
        dias_periodo=dias_periodo,
        tasa_periodo=tasa_periodo,
        cantidad_cuotas=1 if tipo == TipoPrestamo.SOLO_INTERES else cantidad_cuotas,
        estado=EstadoPrestamo.ACTIVO,
        observaciones=observaciones,
    )

    Cuota.objects.bulk_create(
        [
            Cuota(
                prestamo=prestamo,
                numero=c.numero,
                concepto=c.concepto,
                fecha_vencimiento=c.fecha_vencimiento,
                importe=c.importe,
            )
            for c in simulacion.cuotas
        ]
    )

    registrar_auditoria(
        accion=AccionAuditoria.CREAR,
        entidad="Prestamo",
        entidad_id=prestamo.id,
        usuario=usuario,
        despues={
            "cliente_id": cliente.id,
            "prestador_id": prestador.id,
            "capital": simulacion.capital,
            "moneda": moneda,
            "tipo": tipo,
            "modalidad": modalidad,
            "tasa_periodo": tasa_periodo,
            "fecha_primera_cuota": fecha_primera_cuota,
            "total_a_pagar": simulacion.total_a_pagar,
        },
    )
    return prestamo


@transaction.atomic
def generar_siguiente_cuota_interes(
    prestamo: Prestamo,
    *,
    usuario: Any = None,
    generada_por_pago: Any = None,
) -> Cuota:
    """RN-02 / RF-06: genera el siguiente período de interés sobre el capital pendiente."""
    verificar_permiso_cartera(usuario, prestamo.prestador_id)
    if prestamo.tipo != TipoPrestamo.SOLO_INTERES:
        raise ValidationError("Solo aplica a préstamos de tipo 'Solo interés'.")
    if prestamo.capital_pendiente <= CERO:
        raise ValidationError("El préstamo ya no tiene capital pendiente.")

    ultima = prestamo.cuotas.order_by("-numero").first()
    nuevo_numero = (ultima.numero + 1) if ultima else 1
    fecha_base = ultima.fecha_vencimiento if ultima else prestamo.fecha_otorgamiento
    vencimiento = calcular_vencimiento_periodo(
        fecha_base, prestamo.modalidad, 1, prestamo.dias_periodo
    )
    importe = (prestamo.capital_pendiente * prestamo.tasa_periodo).quantize(
        CENTAVO, rounding=ROUND_HALF_UP
    )
    cuota = Cuota.objects.create(
        prestamo=prestamo,
        numero=nuevo_numero,
        concepto=ConceptoCuota.INTERES,
        fecha_vencimiento=vencimiento,
        importe=importe,
        generada_por_pago=generada_por_pago,
    )
    prestamo.cantidad_cuotas = nuevo_numero
    prestamo.save(update_fields=["cantidad_cuotas"])
    return cuota


@transaction.atomic
def anular_prestamo(
    *,
    prestamo: Prestamo,
    motivo: str,
    usuario: Any = None,
) -> Prestamo:
    """ADR-006: anulación lógica de un préstamo con registro en auditoría."""
    verificar_permiso_cartera(usuario, prestamo.prestador_id)
    motivo_limpio = motivo.strip()
    if not motivo_limpio:
        raise ValidationError("Es obligatorio indicar el motivo de anulación.")
    if prestamo.pagos.filter(anulado=False).exists():
        raise ValidationError(
            "No se puede anular un préstamo con pagos activos; anulá primero sus pagos."
        )

    estado_anterior = prestamo.estado
    prestamo.estado = EstadoPrestamo.ANULADO
    prestamo.motivo_anulacion = motivo_limpio
    prestamo.save(update_fields=["estado", "motivo_anulacion"])

    registrar_auditoria(
        accion=AccionAuditoria.ANULAR,
        entidad="Prestamo",
        entidad_id=prestamo.id,
        usuario=usuario,
        motivo=motivo_limpio,
        antes={"estado": estado_anterior},
        despues={"estado": prestamo.estado},
    )
    return prestamo
