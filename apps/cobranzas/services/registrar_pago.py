"""Servicios de registro, imputación FIFO, auto-renovación Solo Interés y anulación de pagos (RN-05, RF-06, RF-07)."""

from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import models, transaction

from apps.auditoria.models import AccionAuditoria
from apps.auditoria.services import registrar_auditoria
from apps.cobranzas.models import DestinoImputacion, Imputacion, MedioPago, Pago
from apps.prestamos.models import CERO, Cuota, EstadoPrestamo, Prestamo, TipoPrestamo
from apps.prestamos.services.calculadora import (
    CENTAVO,
    generar_siguiente_cuota_interes,
    verificar_permiso_cartera,
)


@transaction.atomic
def registrar_pago(
    *,
    prestamo: Prestamo,
    monto: Decimal,
    fecha: date,
    usuario: Any = None,
    cuota_especifica: Cuota | None = None,
    es_capital: bool = False,
    medio_pago: str = MedioPago.EFECTIVO,
    nota: str = "",
) -> Pago:
    verificar_permiso_cartera(usuario, prestamo.prestador_id)

    if prestamo.estado in (EstadoPrestamo.ANULADO, EstadoPrestamo.REFINANCIADO):
        raise ValidationError("No se pueden registrar pagos en un préstamo anulado o ya refinanciado.")
    if medio_pago not in MedioPago.values:
        raise ValidationError(f"Medio de pago inválido: {medio_pago}.")

    monto_q = Decimal(monto).quantize(CENTAVO, rounding=ROUND_HALF_UP)
    if monto_q <= CERO:
        raise ValidationError("El monto del pago debe ser mayor a cero.")

    deuda_actual = prestamo.deuda_total
    if monto_q > deuda_actual:
        raise ValidationError(
            f"El pago ({prestamo.moneda} {monto_q}) supera la deuda actual ({prestamo.moneda} {deuda_actual})."
        )

    user_obj = usuario if (usuario and getattr(usuario, "is_authenticated", False)) else None
    pago = Pago.objects.create(
        prestamo=prestamo,
        fecha=fecha,
        monto=monto_q,
        moneda=prestamo.moneda,
        medio_pago=medio_pago,
        nota=nota.strip(),
        registrado_por=user_obj,
    )

    hubo_imputacion_cuota = False

    if es_capital:
        if prestamo.tipo != TipoPrestamo.SOLO_INTERES:
            raise ValidationError("Solo los préstamos de 'Solo interés' admiten pago directo de capital.")
        if monto_q > prestamo.capital_pendiente:
            raise ValidationError("El monto supera el capital pendiente del préstamo.")
        Imputacion.objects.create(
            pago=pago,
            tipo_destino=DestinoImputacion.CAPITAL,
            cuota=None,
            monto=monto_q,
        )
    elif cuota_especifica is not None:
        if cuota_especifica.prestamo_id != prestamo.id:
            raise ValidationError("La cuota indicada no pertenece a este préstamo.")
        saldo_previo = cuota_especifica.saldo
        if monto_q > saldo_previo:
            raise ValidationError("El monto supera el saldo pendiente de la cuota seleccionada.")
        Imputacion.objects.create(
            pago=pago,
            tipo_destino=DestinoImputacion.CUOTA,
            cuota=cuota_especifica,
            monto=monto_q,
        )
        hubo_imputacion_cuota = True
        if monto_q >= saldo_previo and (cuota_especifica.listo_para_cobrar or cuota_especifica.fecha_promesa):
            Cuota.objects.filter(pk=cuota_especifica.pk).update(
                listo_para_cobrar=False, fecha_promesa=None, nota_promesa=""
            )
    else:
        # RN-05: Imputación automática FIFO desde la cuota pendiente más antigua
        restante = monto_q
        cuotas_ordenadas = list(
            prestamo.cuotas.prefetch_related("imputaciones__pago").order_by(
                "fecha_vencimiento", "numero"
            )
        )
        for cuota in cuotas_ordenadas:
            if restante <= CERO:
                break
            saldo_cuota = cuota.saldo
            if saldo_cuota <= CERO:
                continue
            aplicar = min(restante, saldo_cuota)
            Imputacion.objects.create(
                pago=pago,
                tipo_destino=DestinoImputacion.CUOTA,
                cuota=cuota,
                monto=aplicar,
            )
            hubo_imputacion_cuota = True
            if aplicar >= saldo_cuota and (cuota.listo_para_cobrar or cuota.fecha_promesa):
                Cuota.objects.filter(pk=cuota.pk).update(
                    listo_para_cobrar=False, fecha_promesa=None, nota_promesa=""
                )
            restante -= aplicar

        if restante > CERO:
            if prestamo.tipo == TipoPrestamo.SOLO_INTERES and restante <= prestamo.capital_pendiente:
                Imputacion.objects.create(
                    pago=pago,
                    tipo_destino=DestinoImputacion.CAPITAL,
                    cuota=None,
                    monto=restante,
                )
                restante = CERO
            else:
                raise ValidationError("Quedó saldo sin poder imputar a cuotas pendientes.")

    # Refrescar para evaluar RF-06 (auto-generación Solo Interés) y T-10 (cancelación automática)
    prestamo_refrescado = Prestamo.objects.get(pk=prestamo.pk)
    cuota_autogenerada: Cuota | None = None

    if (
        hubo_imputacion_cuota
        and prestamo_refrescado.tipo == TipoPrestamo.SOLO_INTERES
        and prestamo_refrescado.estado == EstadoPrestamo.ACTIVO
        and prestamo_refrescado.capital_pendiente > CERO
        and prestamo_refrescado.tasa_periodo > CERO
        and prestamo_refrescado.saldo_cuotas == CERO
    ):
        cuota_autogenerada = generar_siguiente_cuota_interes(
            prestamo_refrescado,
            usuario=usuario,
            generada_por_pago=pago,
        )
        prestamo_refrescado = Prestamo.objects.get(pk=prestamo.pk)

    if prestamo_refrescado.deuda_total == CERO and prestamo_refrescado.estado in (
        EstadoPrestamo.ACTIVO,
        EstadoPrestamo.INCOBRABLE,
    ):
        prestamo_refrescado.estado = EstadoPrestamo.CANCELADO
        prestamo_refrescado.save(update_fields=["estado"])
    elif (
        prestamo_refrescado.deuda_total > CERO
        and prestamo_refrescado.estado == EstadoPrestamo.INCOBRABLE
    ):
        # Máquina de estados 6.1: Incobrable --> Activo ante pago parcial de recupero
        prestamo_refrescado.estado = EstadoPrestamo.ACTIVO
        prestamo_refrescado.save(update_fields=["estado"])
    prestamo.estado = prestamo_refrescado.estado
    prestamo.cantidad_cuotas = prestamo_refrescado.cantidad_cuotas

    despues_audit: dict[str, Any] = {
        "prestamo_id": prestamo.id,
        "fecha": fecha,
        "monto": monto_q,
        "moneda": prestamo.moneda,
        "medio_pago": medio_pago,
        "estado_prestamo": prestamo.estado,
    }
    if cuota_autogenerada is not None:
        despues_audit["cuota_interes_autogenerada"] = cuota_autogenerada.numero

    registrar_auditoria(
        accion=AccionAuditoria.CREAR,
        entidad="Pago",
        entidad_id=pago.id,
        usuario=usuario,
        despues=despues_audit,
    )
    return pago


@transaction.atomic
def anular_pago(
    *,
    pago: Pago,
    motivo: str,
    usuario: Any = None,
) -> Pago:
    """RN-05 / T-08 + ABAC: anula un pago sin borrarlo, revierte proyecciones sin tocar y audita."""
    prestamo = pago.prestamo
    verificar_permiso_cartera(usuario, prestamo.prestador_id)

    if (
        usuario is not None
        and getattr(usuario, "is_authenticated", False)
        and not getattr(usuario, "es_admin", False)
        and not pago.dentro_ventana_operador
    ):
        raise PermissionDenied(
            "Por seguridad contable, los pagos con más de 48 horas de antigüedad solo pueden ser anulados por un Administrador."
        )

    motivo_limpio = motivo.strip()
    if not motivo_limpio:
        raise ValidationError("Es obligatorio indicar el motivo de anulación del pago.")
    if pago.anulado:
        raise ValidationError("El pago ya se encuentra anulado.")

    pago.anulado = True
    pago.motivo_anulacion = motivo_limpio
    pago.save(update_fields=["anulado", "motivo_anulacion"])

    # Si este pago disparó una cuota futura de Solo Interés y esa cuota futura no tiene pagos activos,
    # se revierte la proyección automática para restaurar la simetría exacta del saldo (T-08).
    cuotas_revertidas: list[int] = []
    for cuota_auto in list(pago.cuotas_autogeneradas.all()):
        tiene_pagos_activos = cuota_auto.imputaciones.filter(pago__anulado=False).exists()
        if not tiene_pagos_activos:
            cuotas_revertidas.append(cuota_auto.numero)
            cuota_auto.delete()

    prestamo_refrescado = Prestamo.objects.get(pk=prestamo.pk)
    if cuotas_revertidas:
        max_num = prestamo_refrescado.cuotas.aggregate(m=models.Max("numero"))["m"] or 1
        prestamo_refrescado.cantidad_cuotas = max_num
        prestamo_refrescado.save(update_fields=["cantidad_cuotas"])

    if (
        prestamo_refrescado.estado == EstadoPrestamo.CANCELADO
        and prestamo_refrescado.deuda_total > CERO
    ):
        prestamo_refrescado.estado = EstadoPrestamo.ACTIVO
        prestamo_refrescado.save(update_fields=["estado"])
    prestamo.estado = prestamo_refrescado.estado
    prestamo.cantidad_cuotas = prestamo_refrescado.cantidad_cuotas

    despues_audit: dict[str, Any] = {
        "anulado": True,
        "deuda_prestamo": prestamo_refrescado.deuda_total,
    }
    if cuotas_revertidas:
        despues_audit["cuotas_autogeneradas_revertidas"] = cuotas_revertidas

    registrar_auditoria(
        accion=AccionAuditoria.ANULAR,
        entidad="Pago",
        entidad_id=pago.id,
        usuario=usuario,
        motivo=motivo_limpio,
        antes={"anulado": False, "monto": pago.monto},
        despues=despues_audit,
    )
    return pago
