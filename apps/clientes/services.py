"""Servicios de alta, edición, semáforo de conducta y círculo de confianza (RF-01, RF-02, RF-03)."""

import re
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import QuerySet
from django.utils import timezone

from apps.auditoria.models import AccionAuditoria
from apps.auditoria.services import registrar_auditoria
from apps.clientes.models import Cliente
from apps.prestamos.models import CERO, EstadoCuota, EstadoPrestamo, Prestamo

DIAS_MORA_GRAVE = 15
DECIMA = Decimal("0.1")


@dataclass(frozen=True)
class MiembroCirculo:
    cliente: Cliente
    vinculo: str  # "Recomendador", "Recomendado", "Par del círculo"
    estado_riesgo: str  # "INCOBRABLE", "MORA_GRAVE", "ATRASO", "AL_DIA"
    etiqueta_estado: str
    dias_atraso: int


@dataclass(frozen=True)
class EvaluacionConductaCirculo:
    nivel_semaforo: str  # "VERDE", "AMBAR", "ROJO", "SIN_HISTORIAL"
    etiqueta_semaforo: str
    detalle_semaforo: str
    pagadas_en_termino: int
    pagadas_atrasadas: int
    total_pagadas: int
    porcentaje_puntualidad: Decimal | None
    cuotas_vencidas: int
    max_dias_atraso: int
    tiene_incobrable: bool
    recomendador: Cliente | None
    referencia_externa: str
    miembros_circulo: list[MiembroCirculo]
    circulo_bloqueado: bool
    circulo_con_atraso: bool
    motivo_alerta_circulo: str


def _normalizar_dni(dni: str) -> str:
    return re.sub(r"\D", "", dni or "")


def _generar_siguiente_codigo() -> str:
    codigos = Cliente.objects.filter(codigo_legacy__startswith="Cli_").values_list(
        "codigo_legacy", flat=True
    )
    max_num = 0
    for cod in codigos:
        if cod and cod[4:].isdigit():
            max_num = max(max_num, int(cod[4:]))
    return f"Cli_{max_num + 1:03d}"


def _validar_sin_ciclo_recomendacion(cliente: Cliente | None, recomendado_por: Cliente | None) -> None:
    if cliente is None or recomendado_por is None:
        return
    if recomendado_por.id == cliente.id:
        raise ValidationError("Un cliente no puede figurar como recomendador de sí mismo.")

    visitados = {cliente.id}
    actual_id = recomendado_por.id
    while actual_id is not None:
        if actual_id in visitados:
            raise ValidationError(
                "La relación de recomendación genera un ciclo circular inválido entre clientes."
            )
        visitados.add(actual_id)
        actual_id = (
            Cliente.objects.filter(pk=actual_id)
            .values_list("recomendado_por_id", flat=True)
            .first()
        )


@transaction.atomic
def guardar_cliente(
    *,
    apellido: str,
    nombre: str = "",
    dni: str = "",
    telefono: str = "",
    domicilio: str = "",
    observaciones: str = "",
    recomendado_por: Cliente | None = None,
    referencia_externa: str = "",
    clientes_visibles_qs: QuerySet[Cliente] | None = None,
    cliente: Cliente | None = None,
    usuario: Any = None,
    prestador_id: int | None = None,
) -> Cliente:
    apellido_limpio = apellido.strip()
    if not apellido_limpio:
        raise ValidationError("El apellido o nombre principal del cliente es obligatorio.")

    _validar_sin_ciclo_recomendacion(cliente, recomendado_por)

    dni_limpio = dni.strip()
    dni_digitos = _normalizar_dni(dni_limpio)
    if dni_digitos and len(dni_digitos) >= 6 and clientes_visibles_qs is not None:
        posibles = clientes_visibles_qs.exclude(pk=cliente.pk if cliente else None)
        for existente in posibles.exclude(dni=""):
            if _normalizar_dni(existente.dni) == dni_digitos:
                cod = f" ({existente.codigo_legacy})" if existente.codigo_legacy else ""
                raise ValidationError(
                    f"Ya existe un cliente en tu cartera con el DNI {dni_limpio}: {existente.nombre_completo}{cod}."
                )

    datos = {
        "apellido": apellido_limpio,
        "nombre": nombre.strip(),
        "dni": dni_limpio,
        "telefono": telefono.strip(),
        "domicilio": domicilio.strip(),
        "observaciones": observaciones.strip(),
        "recomendado_por": recomendado_por,
        "referencia_externa": "" if recomendado_por else referencia_externa.strip(),
    }

    datos_audit = {
        "apellido": datos["apellido"],
        "nombre": datos["nombre"],
        "dni": datos["dni"],
        "telefono": datos["telefono"],
        "domicilio": datos["domicilio"],
        "recomendado_por_id": recomendado_por.id if recomendado_por else None,
        "referencia_externa": datos["referencia_externa"],
    }

    if cliente is None:
        duenio_id = prestador_id or getattr(usuario, "prestador_id", None)
        nuevo = Cliente.objects.create(
            codigo_legacy=_generar_siguiente_codigo(),
            prestador_id=duenio_id,
            **datos,
        )
        registrar_auditoria(
            accion=AccionAuditoria.CREAR,
            entidad="Cliente",
            entidad_id=nuevo.id,
            usuario=usuario,
            despues={"codigo": nuevo.codigo_legacy, **datos_audit},
        )
        return nuevo

    antes = {
        "apellido": cliente.apellido,
        "nombre": cliente.nombre,
        "dni": cliente.dni,
        "telefono": cliente.telefono,
        "domicilio": cliente.domicilio,
        "recomendado_por_id": cliente.recomendado_por_id,
        "referencia_externa": cliente.referencia_externa,
    }
    for campo, valor in datos.items():
        setattr(cliente, campo, valor)
    cliente.save()

    registrar_auditoria(
        accion=AccionAuditoria.MODIFICAR,
        entidad="Cliente",
        entidad_id=cliente.id,
        usuario=usuario,
        antes=antes,
        despues=datos_audit,
    )
    return cliente


def _diagnosticar_prestamos_cliente(
    prestamos_cliente: list[Prestamo], hoy: date
) -> tuple[bool, int, int, int, int]:
    """Devuelve (tiene_incobrable, cuotas_vencidas, max_dias_atraso, pagadas_en_termino, pagadas_atrasadas)."""
    tiene_incobrable = False
    cuotas_vencidas = 0
    max_dias_atraso = 0
    en_termino = 0
    atrasadas = 0

    for p in prestamos_cliente:
        if p.estado == EstadoPrestamo.ANULADO:
            continue
        if p.estado == EstadoPrestamo.INCOBRABLE:
            tiene_incobrable = True
        for c in p.cuotas.all():
            est = c.calcular_estado(hoy)
            if est == EstadoCuota.PAGADO:
                en_termino += 1
            elif est == EstadoCuota.PAGADO_ATRASADO:
                atrasadas += 1
            elif p.estado == EstadoPrestamo.ACTIVO and c.saldo > CERO and c.fecha_vencimiento < hoy:
                cuotas_vencidas += 1
                dias = (hoy - c.fecha_vencimiento).days
                if dias > max_dias_atraso:
                    max_dias_atraso = dias

    return tiene_incobrable, cuotas_vencidas, max_dias_atraso, en_termino, atrasadas


def evaluar_conducta_y_circulo(
    *,
    cliente: Cliente,
    prestamos_visibles_qs: QuerySet[Prestamo],
    clientes_visibles_qs: QuerySet[Cliente],
    hoy: date | None = None,
) -> EvaluacionConductaCirculo:
    """Calcula el Semáforo de Conducta (RF-03) y el estado del Círculo de Confianza (RF-02) respetando Scoped RBAC."""
    fecha_ref = hoy or timezone.localdate()

    # 1. Conducta propia del cliente
    prestamos_propios = list(
        prestamos_visibles_qs.filter(cliente_id=cliente.id).prefetch_related(
            "cuotas__imputaciones__pago"
        )
    )
    (
        tiene_incobrable,
        cuotas_vencidas,
        max_dias_atraso,
        en_termino,
        atrasadas,
    ) = _diagnosticar_prestamos_cliente(prestamos_propios, fecha_ref)

    total_pagadas = en_termino + atrasadas
    puntualidad: Decimal | None = None
    if total_pagadas > 0:
        puntualidad = (
            Decimal(en_termino) * Decimal("100") / Decimal(total_pagadas)
        ).quantize(DECIMA, rounding=ROUND_HALF_UP)

    if tiene_incobrable:
        nivel = "ROJO"
        etiqueta = "Riesgo Alto · Incobrable"
        detalle = "Registra antecedentes de préstamo incobrable en la cartera."
    elif max_dias_atraso >= DIAS_MORA_GRAVE:
        nivel = "ROJO"
        etiqueta = f"Mora grave ({max_dias_atraso} días)"
        detalle = f"Tiene {cuotas_vencidas} cuota(s) vencida(s) con hasta {max_dias_atraso} días de atraso."
    elif total_pagadas >= 2 and puntualidad is not None and puntualidad < Decimal("50.0"):
        nivel = "ROJO"
        etiqueta = "Baja puntualidad histórica"
        detalle = f"Solo abonó en término {en_termino} de {total_pagadas} cuotas ({puntualidad}%)."
    elif cuotas_vencidas > 0:
        nivel = "AMBAR"
        etiqueta = f"Con atraso ({max_dias_atraso} días)"
        detalle = f"Presenta {cuotas_vencidas} cuota(s) vencida(s) pendiente(s) de regularizar."
    elif puntualidad is not None and puntualidad < Decimal("80.0"):
        nivel = "AMBAR"
        etiqueta = "Cumplimiento irregular"
        detalle = f"Al día hoy, pero con atrasos frecuentes ({en_termino}/{total_pagadas} en término)."
    elif total_pagadas > 0:
        nivel = "VERDE"
        etiqueta = "Cumplidor"
        detalle = f"Al día · {en_termino} de {total_pagadas} cuota(s) abonada(s) en término ({puntualidad}%)."
    else:
        nivel = "SIN_HISTORIAL"
        etiqueta = "Sin historial cerrado"
        detalle = "Aún no registra cuotas canceladas para medir puntualidad."

    # 2. Círculo de recomendación (dentro de clientes visibles por el operador activo)
    ids_visibles = set(clientes_visibles_qs.values_list("id", flat=True))
    recomendador_visible: Cliente | None = None
    if cliente.recomendado_por_id and cliente.recomendado_por_id in ids_visibles:
        recomendador_visible = Cliente.objects.filter(pk=cliente.recomendado_por_id).first()

    # Determinar otros miembros conectados al círculo
    vinculos_por_id: dict[int, tuple[Cliente, str]] = {}
    if recomendador_visible:
        vinculos_por_id[recomendador_visible.id] = (recomendador_visible, "Recomendador")
        pares = clientes_visibles_qs.filter(
            recomendado_por_id=recomendador_visible.id
        ).exclude(pk=cliente.id)
        for par in pares:
            vinculos_por_id[par.id] = (par, "Par del círculo")

    recomendados_directos = clientes_visibles_qs.filter(recomendado_por_id=cliente.id).exclude(
        pk=cliente.id
    )
    for rec in recomendados_directos:
        vinculos_por_id[rec.id] = (rec, "Recomendado")

    miembros_circulo: list[MiembroCirculo] = []
    afectados_bloqueo: list[str] = []
    afectados_atraso: list[str] = []

    if vinculos_por_id:
        prestamos_red = list(
            prestamos_visibles_qs.filter(cliente_id__in=vinculos_por_id.keys()).prefetch_related(
                "cuotas__imputaciones__pago"
            )
        )
        por_cliente: dict[int, list[Prestamo]] = {cid: [] for cid in vinculos_por_id}
        for pr in prestamos_red:
            por_cliente[pr.cliente_id].append(pr)

        for cid, (miembro_cli, vinculo) in sorted(
            vinculos_por_id.items(), key=lambda x: x[1][0].apellido.lower()
        ):
            inc, venc, max_d, _, _ = _diagnosticar_prestamos_cliente(
                por_cliente.get(cid, []), fecha_ref
            )
            if inc:
                est_riesgo = "INCOBRABLE"
                etiq_est = "Incobrable"
                afectados_bloqueo.append(f"{miembro_cli.nombre_completo} (Incobrable)")
            elif max_d >= DIAS_MORA_GRAVE:
                est_riesgo = "MORA_GRAVE"
                etiq_est = f"Mora grave ({max_d}d)"
                afectados_bloqueo.append(f"{miembro_cli.nombre_completo} ({max_d} días atraso)")
            elif venc > 0:
                est_riesgo = "ATRASO"
                etiq_est = f"Atraso ({max_d}d)"
                afectados_atraso.append(f"{miembro_cli.nombre_completo} ({max_d} días atraso)")
            else:
                est_riesgo = "AL_DIA"
                etiq_est = "Al día"

            miembros_circulo.append(
                MiembroCirculo(
                    cliente=miembro_cli,
                    vinculo=vinculo,
                    estado_riesgo=est_riesgo,
                    etiqueta_estado=etiq_est,
                    dias_atraso=max_d,
                )
            )

    circulo_bloqueado = bool(afectados_bloqueo)
    circulo_con_atraso = bool(afectados_atraso) and not circulo_bloqueado
    if circulo_bloqueado:
        motivo_alerta = "Círculo bloqueado por mora grave o incobrable en: " + ", ".join(
            afectados_bloqueo
        )
    elif circulo_con_atraso:
        motivo_alerta = "Atención en el círculo: vencimiento pendiente en " + ", ".join(
            afectados_atraso
        )
    else:
        motivo_alerta = ""

    return EvaluacionConductaCirculo(
        nivel_semaforo=nivel,
        etiqueta_semaforo=etiqueta,
        detalle_semaforo=detalle,
        pagadas_en_termino=en_termino,
        pagadas_atrasadas=atrasadas,
        total_pagadas=total_pagadas,
        porcentaje_puntualidad=puntualidad,
        cuotas_vencidas=cuotas_vencidas,
        max_dias_atraso=max_dias_atraso,
        tiene_incobrable=tiene_incobrable,
        recomendador=recomendador_visible,
        referencia_externa=cliente.referencia_externa,
        miembros_circulo=miembros_circulo,
        circulo_bloqueado=circulo_bloqueado,
        circulo_con_atraso=circulo_con_atraso,
        motivo_alerta_circulo=motivo_alerta,
    )
