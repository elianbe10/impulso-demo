"""Construcción 100% local de datos y resumen textual de comprobante de pago."""

from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from apps.cobranzas.models import DestinoImputacion, Pago
from apps.prestamos.models import EstadoPrestamo
from apps.prestamos.services.calculadora import CENTAVO, verificar_permiso_cartera


def formatear_importe_ar(valor: Decimal) -> str:
    """Formatea un Decimal(14,2) con separador de miles '.' y decimales ',' (ej: 125.000,00)."""
    q = Decimal(valor).quantize(CENTAVO, rounding=ROUND_HALF_UP)
    texto_us = f"{q:,.2f}"
    return texto_us.replace(",", "_").replace(".", ",").replace("_", ".")


def construir_datos_recibo(pago: Pago, *, usuario: Any = None) -> dict[str, Any]:
    """Valida permisos de cartera y devuelve el desglose exacto del comprobante."""
    prestamo = pago.prestamo
    verificar_permiso_cartera(usuario, prestamo.prestador_id)

    cliente = prestamo.cliente
    numero_recibo = pago.id_legacy or pago.id
    numero_prestamo = prestamo.id_legacy or prestamo.id

    items: list[dict[str, Any]] = []
    etiquetas_concepto: list[str] = []
    for imp in pago.imputaciones.select_related("cuota").all():
        if imp.tipo_destino == DestinoImputacion.CAPITAL or imp.cuota is None:
            etiqueta = "Devolución de capital"
        else:
            etiqueta = f"Cuota {imp.cuota.numero}"
        etiquetas_concepto.append(etiqueta)
        items.append(
            {
                "concepto": etiqueta,
                "monto": imp.monto,
                "monto_fmt": formatear_importe_ar(imp.monto),
            }
        )

    concepto_resumen = ", ".join(etiquetas_concepto) if etiquetas_concepto else "Pago a cuenta"
    medio_pago_display = pago.get_medio_pago_display()
    saldo_restante = prestamo.deuda_total
    monto_fmt = formatear_importe_ar(pago.monto)
    saldo_fmt = formatear_importe_ar(saldo_restante)

    lineas_texto: list[str] = []
    if pago.anulado:
        lineas_texto.append("[COMPROBANTE ANULADO — SIN VALIDEZ]")
    lineas_texto.extend(
        [
            "COMPROBANTE DE PAGO — IMPULSO",
            f"Recibo N°: #{numero_recibo}",
            f"Fecha: {pago.fecha:%d/%m/%Y}",
            f"Cliente: {cliente.nombre_completo}",
            f"Préstamo: #{numero_prestamo}",
            f"Concepto: {concepto_resumen}",
            f"Medio de pago: {medio_pago_display}",
            f"Monto abonado: {pago.moneda} {monto_fmt}",
            f"Saldo pendiente: {prestamo.moneda} {saldo_fmt}",
        ]
    )
    if pago.nota:
        lineas_texto.append(f"Nota: {pago.nota}")

    return {
        "pago": pago,
        "prestamo": prestamo,
        "cliente": cliente,
        "numero_recibo": numero_recibo,
        "numero_prestamo": numero_prestamo,
        "items": items,
        "concepto_resumen": concepto_resumen,
        "medio_pago_display": medio_pago_display,
        "monto_fmt": monto_fmt,
        "saldo_restante": saldo_restante,
        "saldo_fmt": saldo_fmt,
        "prestamo_cancelado": prestamo.estado == EstadoPrestamo.CANCELADO or saldo_restante == Decimal("0.00"),
        "texto_copiable": "\n".join(lineas_texto),
    }
