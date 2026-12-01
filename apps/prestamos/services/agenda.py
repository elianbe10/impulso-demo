"""Servicios de agenda operativa en calle: 'Listo para cobrar' y 'Promesa de pago' (RF-13)."""

from datetime import date
from typing import Any

from django.core.exceptions import ValidationError
from django.db import transaction

from apps.auditoria.models import AccionAuditoria
from apps.auditoria.services import registrar_auditoria
from apps.prestamos.models import CERO, Cuota, EstadoPrestamo
from apps.prestamos.services.calculadora import verificar_permiso_cartera


@transaction.atomic
def alternar_listo_para_cobrar(*, cuota: Cuota, usuario: Any = None) -> Cuota:
    """Marca o desmarca que el cliente confirmó tener el dinero listo para cobrar."""
    verificar_permiso_cartera(usuario, cuota.prestamo.prestador_id)
    if cuota.prestamo.estado != EstadoPrestamo.ACTIVO or cuota.saldo <= CERO:
        raise ValidationError("Solo se pueden marcar como listas cuotas pendientes de préstamos activos.")

    anterior = cuota.listo_para_cobrar
    cuota.listo_para_cobrar = not anterior
    cuota.save(update_fields=["listo_para_cobrar"])

    registrar_auditoria(
        accion=AccionAuditoria.MODIFICAR,
        entidad="Cuota",
        entidad_id=cuota.id,
        usuario=usuario,
        antes={"listo_para_cobrar": anterior},
        despues={"listo_para_cobrar": cuota.listo_para_cobrar},
    )
    return cuota


@transaction.atomic
def guardar_promesa_pago(
    *,
    cuota: Cuota,
    fecha_promesa: date | None,
    nota_promesa: str = "",
    usuario: Any = None,
) -> Cuota:
    """Registra o limpia una promesa de pago conservando intacta la fecha_vencimiento original."""
    verificar_permiso_cartera(usuario, cuota.prestamo.prestador_id)
    if cuota.prestamo.estado != EstadoPrestamo.ACTIVO or cuota.saldo <= CERO:
        raise ValidationError("Solo se pueden agendar promesas en cuotas con saldo pendiente.")

    antes = {
        "fecha_promesa": cuota.fecha_promesa.isoformat() if cuota.fecha_promesa else None,
        "nota_promesa": cuota.nota_promesa,
    }
    cuota.fecha_promesa = fecha_promesa
    cuota.nota_promesa = nota_promesa.strip()[:160] if fecha_promesa else ""
    cuota.save(update_fields=["fecha_promesa", "nota_promesa"])

    registrar_auditoria(
        accion=AccionAuditoria.MODIFICAR,
        entidad="Cuota",
        entidad_id=cuota.id,
        usuario=usuario,
        motivo="Promesa de pago agendada" if fecha_promesa else "Promesa de pago limpiada",
        antes=antes,
        despues={
            "fecha_promesa": cuota.fecha_promesa.isoformat() if cuota.fecha_promesa else None,
            "nota_promesa": cuota.nota_promesa,
        },
    )
    return cuota


@transaction.atomic
def reprogramar_vencimiento_cuota(
    *,
    cuota: Cuota,
    nueva_fecha: date,
    motivo: str = "",
    usuario: Any = None,
) -> Cuota:
    """Actualiza la fecha_vencimiento de una cuota con saldo pendiente dejando rastro en auditoría."""
    verificar_permiso_cartera(usuario, cuota.prestamo.prestador_id)
    if cuota.prestamo.estado not in (EstadoPrestamo.ACTIVO, EstadoPrestamo.INCOBRABLE) or cuota.saldo <= CERO:
        raise ValidationError("Solo se puede cambiar el vencimiento de cuotas con saldo pendiente.")
    if nueva_fecha < cuota.prestamo.fecha_otorgamiento:
        raise ValidationError(
            f"La fecha de vencimiento no puede ser anterior al otorgamiento del préstamo ({cuota.prestamo.fecha_otorgamiento:%d/%m/%Y})."
        )

    fecha_anterior = cuota.fecha_vencimiento
    if nueva_fecha == fecha_anterior:
        return cuota

    campos_actualizar = ["fecha_vencimiento"]
    cuota.fecha_vencimiento = nueva_fecha
    if cuota.fecha_promesa == nueva_fecha:
        cuota.fecha_promesa = None
        cuota.nota_promesa = ""
        campos_actualizar.extend(["fecha_promesa", "nota_promesa"])
    cuota.save(update_fields=campos_actualizar)

    registrar_auditoria(
        accion=AccionAuditoria.MODIFICAR,
        entidad="Cuota",
        entidad_id=cuota.id,
        usuario=usuario,
        motivo=motivo.strip()[:255] or "Reprogramación de fecha de vencimiento",
        antes={"fecha_vencimiento": fecha_anterior.isoformat()},
        despues={"fecha_vencimiento": nueva_fecha.isoformat()},
    )
    return cuota
