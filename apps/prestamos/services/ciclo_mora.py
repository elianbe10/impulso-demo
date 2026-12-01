"""Servicios de Etapa C: Incobrables (RF-12), Renovaciones/Refinanciaciones (RF-11) y Quitas/Recargos (RF-09)."""

from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from django.core.exceptions import ValidationError
from django.db import transaction

from apps.auditoria.models import AccionAuditoria
from apps.auditoria.services import registrar_auditoria
from apps.prestamos.models import (
    CERO,
    AjustePrestamo,
    ConceptoCuota,
    Cuota,
    EstadoPrestamo,
    ModalidadPrestamo,
    Prestamo,
    TipoAjuste,
    TipoPrestamo,
)
from apps.prestamos.services.calculadora import (
    CENTAVO,
    simular_prestamo,
    verificar_permiso_cartera,
)


@transaction.atomic
def marcar_incobrable(
    *,
    prestamo: Prestamo,
    motivo: str,
    usuario: Any = None,
) -> Prestamo:
    """RF-12: pasa un préstamo activo con saldo pendiente a INCOBRABLE y bloquea su círculo."""
    verificar_permiso_cartera(usuario, prestamo.prestador_id)
    motivo_limpio = motivo.strip()
    if not motivo_limpio:
        raise ValidationError("Es obligatorio indicar el motivo para pasar a Incobrable.")
    if prestamo.estado != EstadoPrestamo.ACTIVO:
        raise ValidationError("Solo se pueden marcar como Incobrables los préstamos Activos.")
    if prestamo.deuda_total <= CERO:
        raise ValidationError("El préstamo no tiene deuda pendiente.")

    estado_previo = prestamo.estado
    deuda_previa = prestamo.deuda_total
    prestamo.estado = EstadoPrestamo.INCOBRABLE
    obs_extra = f"[INCOBRABLE: {motivo_limpio}]"
    prestamo.observaciones = (
        f"{prestamo.observaciones}\n{obs_extra}".strip() if prestamo.observaciones else obs_extra
    )
    prestamo.save(update_fields=["estado", "observaciones"])

    # Limpiar marcas de hoja de ruta diaria en cuotas pendientes
    prestamo.cuotas.filter(listo_para_cobrar=True).update(listo_para_cobrar=False)

    registrar_auditoria(
        accion=AccionAuditoria.MODIFICAR,
        entidad="Prestamo",
        entidad_id=prestamo.id,
        usuario=usuario,
        motivo=motivo_limpio,
        antes={"estado": estado_previo, "deuda_total": deuda_previa},
        despues={"estado": EstadoPrestamo.INCOBRABLE, "deuda_total": prestamo.deuda_total},
    )
    return prestamo


@transaction.atomic
def reactivar_prestamo(
    *,
    prestamo: Prestamo,
    motivo: str = "Acuerdo de reactivación",
    usuario: Any = None,
) -> Prestamo:
    """RF-12: devuelve un préstamo INCOBRABLE a ACTIVO cuando el cliente retoma pagos."""
    verificar_permiso_cartera(usuario, prestamo.prestador_id)
    if prestamo.estado != EstadoPrestamo.INCOBRABLE:
        raise ValidationError("Solo se pueden reactivar préstamos en estado Incobrable.")
    if prestamo.deuda_total <= CERO:
        prestamo.estado = EstadoPrestamo.CANCELADO
    else:
        prestamo.estado = EstadoPrestamo.ACTIVO
    prestamo.save(update_fields=["estado"])

    registrar_auditoria(
        accion=AccionAuditoria.MODIFICAR,
        entidad="Prestamo",
        entidad_id=prestamo.id,
        usuario=usuario,
        motivo=motivo.strip() or "Reactivación",
        antes={"estado": EstadoPrestamo.INCOBRABLE},
        despues={"estado": prestamo.estado},
    )
    return prestamo


@transaction.atomic
def aplicar_quita(
    *,
    prestamo: Prestamo,
    monto: Decimal,
    fecha: date,
    motivo: str,
    usuario: Any = None,
) -> AjustePrestamo:
    """RF-09: aplica un descuento/quita acordado reduciendo deuda sin registrar falso ingreso de caja."""
    verificar_permiso_cartera(usuario, prestamo.prestador_id)
    motivo_limpio = motivo.strip()
    if not motivo_limpio:
        raise ValidationError("Es obligatorio indicar el motivo de la quita o descuento.")
    if prestamo.estado not in (EstadoPrestamo.ACTIVO, EstadoPrestamo.INCOBRABLE):
        raise ValidationError("Solo se pueden aplicar quitas sobre préstamos Activos o Incobrables.")

    monto_q = Decimal(monto).quantize(CENTAVO, rounding=ROUND_HALF_UP)
    if monto_q <= CERO:
        raise ValidationError("El monto de la quita debe ser mayor a cero.")

    deuda_antes = prestamo.deuda_total
    if monto_q > deuda_antes:
        raise ValidationError(
            f"La quita ({prestamo.moneda} {monto_q}) no puede superar la deuda actual ({prestamo.moneda} {deuda_antes})."
        )

    restante = monto_q
    cuotas_desc = list(
        prestamo.cuotas.prefetch_related("imputaciones__pago").order_by("-numero")
    )
    for cuota in cuotas_desc:
        if restante <= CERO:
            break
        saldo_c = cuota.saldo
        if saldo_c <= CERO:
            continue
        descuento_c = min(restante, saldo_c)
        cuota.importe = (cuota.importe - descuento_c).quantize(CENTAVO, rounding=ROUND_HALF_UP)
        if cuota.importe <= cuota.pagado:
            cuota.listo_para_cobrar = False
            cuota.fecha_promesa = None
            cuota.nota_promesa = ""
        cuota.save(
            update_fields=[
                "importe",
                "listo_para_cobrar",
                "fecha_promesa",
                "nota_promesa",
            ]
        )
        restante -= descuento_c

    monto_capital_aplicado = CERO
    if restante > CERO:
        if prestamo.tipo == TipoPrestamo.SOLO_INTERES and restante <= prestamo.capital_pendiente:
            monto_capital_aplicado = restante
            restante = CERO
        else:
            raise ValidationError("No fue posible aplicar la totalidad de la quita sobre el saldo pendiente.")

    user_obj = usuario if (usuario and getattr(usuario, "is_authenticated", False)) else None
    ajuste = AjustePrestamo.objects.create(
        prestamo=prestamo,
        tipo=TipoAjuste.QUITA,
        fecha=fecha,
        monto=monto_q,
        monto_capital=monto_capital_aplicado,
        motivo=motivo_limpio,
        registrado_por=user_obj,
    )

    prestamo_ref = Prestamo.objects.get(pk=prestamo.pk)
    estado_antes = prestamo_ref.estado
    if prestamo_ref.deuda_total == CERO:
        prestamo_ref.estado = EstadoPrestamo.CANCELADO
        prestamo_ref.save(update_fields=["estado"])
    prestamo.estado = prestamo_ref.estado

    registrar_auditoria(
        accion=AccionAuditoria.MODIFICAR,
        entidad="Prestamo",
        entidad_id=prestamo.id,
        usuario=usuario,
        motivo=motivo_limpio,
        antes={"deuda_total": deuda_antes, "estado": estado_antes},
        despues={
            "ajuste": "QUITA",
            "monto_quita": monto_q,
            "deuda_total": prestamo_ref.deuda_total,
            "estado": prestamo_ref.estado,
        },
    )
    return ajuste


@transaction.atomic
def aplicar_recargo(
    *,
    prestamo: Prestamo,
    monto: Decimal,
    fecha: date,
    motivo: str,
    usuario: Any = None,
) -> AjustePrestamo:
    """RF-09: agrega un recargo punitorio/manual exigible con cuota asociada y auditoría."""
    verificar_permiso_cartera(usuario, prestamo.prestador_id)
    motivo_limpio = motivo.strip()
    if not motivo_limpio:
        raise ValidationError("Es obligatorio indicar el motivo del recargo por mora.")
    if prestamo.estado not in (EstadoPrestamo.ACTIVO, EstadoPrestamo.INCOBRABLE):
        raise ValidationError("Solo se pueden aplicar recargos a préstamos Activos o Incobrables.")

    monto_q = Decimal(monto).quantize(CENTAVO, rounding=ROUND_HALF_UP)
    if monto_q <= CERO:
        raise ValidationError("El monto del recargo debe ser mayor a cero.")

    deuda_antes = prestamo.deuda_total
    ultima = prestamo.cuotas.order_by("-numero").first()
    nuevo_num = (ultima.numero + 1) if ultima else 1

    cuota_rec = Cuota.objects.create(
        prestamo=prestamo,
        numero=nuevo_num,
        concepto=ConceptoCuota.RECARGO,
        fecha_vencimiento=fecha,
        importe=monto_q,
        observaciones=f"Recargo: {motivo_limpio}"[:255],
    )
    prestamo.cantidad_cuotas = nuevo_num
    prestamo.save(update_fields=["cantidad_cuotas"])

    user_obj = usuario if (usuario and getattr(usuario, "is_authenticated", False)) else None
    ajuste = AjustePrestamo.objects.create(
        prestamo=prestamo,
        tipo=TipoAjuste.RECARGO,
        fecha=fecha,
        monto=monto_q,
        motivo=motivo_limpio,
        cuota_generada=cuota_rec,
        registrado_por=user_obj,
    )

    prestamo_ref = Prestamo.objects.get(pk=prestamo.pk)
    registrar_auditoria(
        accion=AccionAuditoria.MODIFICAR,
        entidad="Prestamo",
        entidad_id=prestamo.id,
        usuario=usuario,
        motivo=motivo_limpio,
        antes={"deuda_total": deuda_antes},
        despues={
            "ajuste": "RECARGO",
            "monto_recargo": monto_q,
            "cuota_numero": nuevo_num,
            "deuda_total": prestamo_ref.deuda_total,
        },
    )
    return ajuste


@transaction.atomic
def renovar_prestamo(
    *,
    prestamo_anterior: Prestamo,
    efectivo_nuevo_en_mano: Decimal = CERO,
    tasa_periodo: Decimal = CERO,
    cantidad_cuotas: int = 1,
    tipo: str = TipoPrestamo.CUOTA_FIJA,
    modalidad: str = ModalidadPrestamo.MENSUAL,
    fecha_otorgamiento: date,
    fecha_primera_cuota: date | None = None,
    dias_periodo: int | None = None,
    observaciones: str = "",
    usuario: Any = None,
) -> Prestamo:
    """
    RF-11: Operación atómica Renovar / Refinanciar.
    - Cierra `prestamo_anterior` en `REFINANCIADO` sin generar falsos cobros de caja.
    - Nuevo capital nominal = `saldo_anterior + efectivo_nuevo_en_mano`.
    - Conserva la base real de capital propio no recuperado (`costo_capital_real`) para que 'Ganancia (Yo)'
      solo marque ganancia positiva cuando lo cobrado supere los desembolsos reales acumulados.
    """
    verificar_permiso_cartera(usuario, prestamo_anterior.prestador_id)
    if prestamo_anterior.estado not in (EstadoPrestamo.ACTIVO, EstadoPrestamo.INCOBRABLE):
        raise ValidationError("Solo se pueden renovar o refinanciar préstamos Activos o Incobrables.")

    saldo_previo = prestamo_anterior.deuda_total
    if saldo_previo <= CERO:
        raise ValidationError("El préstamo anterior ya tiene saldo cero; creá un préstamo nuevo común.")

    efectivo_q = Decimal(efectivo_nuevo_en_mano).quantize(CENTAVO, rounding=ROUND_HALF_UP)
    if efectivo_q < CERO:
        raise ValidationError("El efectivo nuevo en mano no puede ser negativo.")

    nuevo_capital_nominal = (saldo_previo + efectivo_q).quantize(CENTAVO, rounding=ROUND_HALF_UP)

    # Capital real propio aún no recuperado del préstamo viejo + plata fresca entregada hoy
    capital_no_recuperado_previo = max(
        CERO, prestamo_anterior.base_costo_capital - prestamo_anterior.total_pagado
    )
    costo_real_nuevo = (capital_no_recuperado_previo + efectivo_q).quantize(
        CENTAVO, rounding=ROUND_HALF_UP
    )

    simulacion = simular_prestamo(
        capital=nuevo_capital_nominal,
        tasa_periodo=tasa_periodo,
        cantidad_cuotas=cantidad_cuotas,
        tipo=tipo,
        modalidad=modalidad,
        fecha_otorgamiento=fecha_otorgamiento,
        fecha_primera_cuota=fecha_primera_cuota,
        dias_periodo=dias_periodo,
    )

    ref_viejo = prestamo_anterior.id_legacy or prestamo_anterior.id
    estado_viejo_antes = prestamo_anterior.estado
    prestamo_anterior.estado = EstadoPrestamo.REFINANCIADO
    prestamo_anterior.saldo_refinanciado = saldo_previo
    prestamo_anterior.save(update_fields=["estado", "saldo_refinanciado"])
    prestamo_anterior.cuotas.filter(listo_para_cobrar=True).update(listo_para_cobrar=False)

    leyenda_origen = (
        f"Renueva Préstamo #{ref_viejo} (Saldo absorbido: {prestamo_anterior.moneda} {saldo_previo:,.2f} · "
        f"Efectivo entregado: {prestamo_anterior.moneda} {efectivo_q:,.2f})"
    )
    obs_final = f"{leyenda_origen}. {observaciones}".strip(" .") if observaciones else leyenda_origen

    nuevo = Prestamo.objects.create(
        cliente=prestamo_anterior.cliente,
        prestador=prestamo_anterior.prestador,
        fecha_otorgamiento=fecha_otorgamiento,
        fecha_primera_cuota=fecha_primera_cuota,
        capital=simulacion.capital,
        moneda=prestamo_anterior.moneda,
        tipo=tipo,
        modalidad=modalidad,
        dias_periodo=dias_periodo,
        tasa_periodo=tasa_periodo,
        cantidad_cuotas=1 if tipo == TipoPrestamo.SOLO_INTERES else cantidad_cuotas,
        estado=EstadoPrestamo.ACTIVO,
        observaciones=obs_final,
        prestamo_origen=prestamo_anterior,
        efectivo_en_mano=efectivo_q,
        costo_capital_real=costo_real_nuevo,
    )

    Cuota.objects.bulk_create(
        [
            Cuota(
                prestamo=nuevo,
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
        entidad_id=nuevo.id,
        usuario=usuario,
        motivo=f"Renovación / refinanciación de préstamo #{ref_viejo}",
        antes={"prestamo_origen_id": prestamo_anterior.id, "estado_origen": estado_viejo_antes, "saldo_origen": saldo_previo},
        despues={
            "nuevo_prestamo_id": nuevo.id,
            "capital_nominal": nuevo.capital,
            "efectivo_en_mano": efectivo_q,
            "costo_capital_real": costo_real_nuevo,
            "total_a_pagar": simulacion.total_a_pagar,
        },
    )
    return nuevo
