"""Suite de tests automáticos para las reglas de negocio (T-01 a T-10 de 04 - Reglas de Negocio)."""

from datetime import date
from decimal import Decimal

import pytest
from django.core.exceptions import PermissionDenied

from apps.auditoria.models import AccionAuditoria, RegistroAuditoria
from apps.clientes.models import Cliente
from apps.cobranzas.services.registrar_pago import anular_pago, registrar_pago
from apps.prestamos.models import (
    EstadoCuota,
    EstadoPrestamo,
    ModalidadPrestamo,
    Moneda,
    TipoPrestamo,
)
from apps.prestamos.services.calculadora import crear_prestamo, verificar_permiso_cartera
from apps.usuarios.models import Prestador, RolUsuario, Usuario


@pytest.fixture
def base_entidades(db):
    cartera_b = Prestador.objects.create(nombre="cartera_b Demo")
    cartera_a = Prestador.objects.create(nombre="Cartera A Demo")
    cliente = Cliente.objects.create(
        codigo_legacy="Cli_Test",
        apellido="Racedo",
        nombre="Mayra",
        telefono="3511234567",
    )
    op_cartera_b = Usuario.objects.create_user(
        username="cartera_b",
        password="PasswordSegura123!",
        rol=RolUsuario.OPERADOR,
        prestador=cartera_b,
    )
    admin_cartera_a = Usuario.objects.create_user(
        username="cartera_a",
        password="PasswordSegura123!",
        rol=RolUsuario.ADMIN,
        prestador=cartera_a,
    )
    return {
        "cartera_b": cartera_b,
        "cartera_a": cartera_a,
        "cliente": cliente,
        "op_cartera_b": op_cartera_b,
        "admin_cartera_a": admin_cartera_a,
    }


def test_t01_cuota_fija_calculadora_ejemplo_base(base_entidades):
    """T-01: Cuota fija $200.000, 12,5 %, 2 cuotas -> 2 cuotas de $125.000; total $250.000."""
    p = crear_prestamo(
        cliente=base_entidades["cliente"],
        prestador=base_entidades["cartera_b"],
        capital=Decimal("200000"),
        tasa_periodo=Decimal("0.125"),
        cantidad_cuotas=2,
        modalidad=ModalidadPrestamo.QUINCENAL,
        fecha_otorgamiento=date(2026, 11, 21),
    )
    cuotas = list(p.cuotas.all())
    assert len(cuotas) == 2
    assert [c.importe for c in cuotas] == [Decimal("125000.00"), Decimal("125000.00")]
    assert p.total_a_cobrar == Decimal("250000.00")
    assert p.deuda_total == Decimal("250000.00")


def test_t02_redondeo_ultima_cuota_absorbe_centavo(base_entidades):
    """T-02: Cuota fija $760.000, tasa 0, 3 cuotas -> 253.333,33 / 253.333,33 / 253.333,34."""
    p = crear_prestamo(
        cliente=base_entidades["cliente"],
        prestador=base_entidades["cartera_b"],
        capital=Decimal("760000"),
        tasa_periodo=Decimal("0"),
        cantidad_cuotas=3,
        modalidad=ModalidadPrestamo.MENSUAL,
        fecha_otorgamiento=date(2026, 11, 18),
    )
    importes = [c.importe for c in p.cuotas.all()]
    assert importes == [
        Decimal("253333.33"),
        Decimal("253333.33"),
        Decimal("253333.34"),
    ]
    assert sum(importes) == Decimal("760000.00")


def test_t03_corrige_bug_deuda_multiple_cuotas(base_entidades):
    """T-03: Cuota fija $1.000.000, 10 %, 10 cuotas -> 10 cuotas de $200.000; deuda $2.000.000."""
    p = crear_prestamo(
        cliente=base_entidades["cliente"],
        prestador=base_entidades["cartera_b"],
        capital=Decimal("1000000"),
        tasa_periodo=Decimal("0.10"),
        cantidad_cuotas=10,
        modalidad=ModalidadPrestamo.MENSUAL,
        fecha_otorgamiento=date(2026, 11, 10),
    )
    cuotas = list(p.cuotas.all())
    assert len(cuotas) == 10
    assert all(c.importe == Decimal("200000.00") for c in cuotas)
    assert p.deuda_total == Decimal("2000000.00")


def test_t04_solo_interes_usd_7000_al_5_porciento(base_entidades):
    """T-04: Solo interés USD 7.000 al 5 % -> Cuota de interés USD 350; deuda inicial USD 7.350."""
    p = crear_prestamo(
        cliente=base_entidades["cliente"],
        prestador=base_entidades["cartera_a"],
        capital=Decimal("7000"),
        moneda=Moneda.USD,
        tipo=TipoPrestamo.SOLO_INTERES,
        tasa_periodo=Decimal("0.05"),
        cantidad_cuotas=1,
        modalidad=ModalidadPrestamo.MENSUAL,
        fecha_otorgamiento=date(2026, 11, 17),
    )
    cuota = p.cuotas.get()
    assert cuota.importe == Decimal("350.00")
    assert p.deuda_total == Decimal("7350.00")


def test_t05_mensual_fin_de_mes_febrero_normal_y_bisiesto(base_entidades):
    """T-05: Mensual otorgado el 31/01 -> Primera cuota 28/02 (y 29/02 en bisiesto)."""
    p_normal = crear_prestamo(
        cliente=base_entidades["cliente"],
        prestador=base_entidades["cartera_b"],
        capital=Decimal("100000"),
        tasa_periodo=Decimal("0.20"),
        cantidad_cuotas=1,
        modalidad=ModalidadPrestamo.MENSUAL,
        fecha_otorgamiento=date(2026, 1, 31),
    )
    assert p_normal.cuotas.get().fecha_vencimiento == date(2026, 2, 28)

    p_bisiesto = crear_prestamo(
        cliente=base_entidades["cliente"],
        prestador=base_entidades["cartera_b"],
        capital=Decimal("100000"),
        tasa_periodo=Decimal("0.20"),
        cantidad_cuotas=1,
        modalidad=ModalidadPrestamo.MENSUAL,
        fecha_otorgamiento=date(2028, 1, 31),
    )
    assert p_bisiesto.cuotas.get().fecha_vencimiento == date(2028, 2, 29)


def test_t06_imputacion_fifo_pago_cubre_una_y_parcial_siguiente(base_entidades):
    """T-06: Pago de $300.000 con dos cuotas de $200.000 pendientes -> C1 pagada, C2 parcial $100k."""
    p = crear_prestamo(
        cliente=base_entidades["cliente"],
        prestador=base_entidades["cartera_b"],
        capital=Decimal("400000"),
        tasa_periodo=Decimal("0"),
        cantidad_cuotas=2,
        modalidad=ModalidadPrestamo.MENSUAL,
        fecha_otorgamiento=date(2026, 11, 1),
    )
    registrar_pago(prestamo=p, monto=Decimal("300000"), fecha=date(2026, 11, 20))
    c1, c2 = list(p.cuotas.order_by("numero"))
    assert c1.calcular_estado(hoy=date(2026, 11, 24)) == EstadoCuota.PAGADO
    assert c1.saldo == Decimal("0.00")
    assert c2.calcular_estado(hoy=date(2026, 11, 24)) == EstadoCuota.PARCIAL
    assert c2.pagado == Decimal("100000.00")
    assert c2.saldo == Decimal("100000.00")


def test_t07_pago_posterior_al_vencimiento_queda_pagado_atrasado(base_entidades):
    """T-07: Pago con fecha posterior al vencimiento -> Estado PAGADO_ATRASADO."""
    p = crear_prestamo(
        cliente=base_entidades["cliente"],
        prestador=base_entidades["cartera_b"],
        capital=Decimal("100000"),
        tasa_periodo=Decimal("0.30"),
        cantidad_cuotas=1,
        modalidad=ModalidadPrestamo.MENSUAL,
        fecha_otorgamiento=date(2026, 10, 1),
    )
    # Vence 01/11/2026; paga el 10/11/2026
    registrar_pago(prestamo=p, monto=Decimal("130000"), fecha=date(2026, 11, 10))
    cuota = p.cuotas.get()
    assert cuota.calcular_estado(hoy=date(2026, 11, 24)) == EstadoCuota.PAGADO_ATRASADO


def test_t08_anular_pago_restaura_saldos_y_audita(base_entidades):
    """T-08: Anular un pago -> Saldos vuelven al estado anterior y queda en auditoría."""
    p = crear_prestamo(
        cliente=base_entidades["cliente"],
        prestador=base_entidades["cartera_b"],
        capital=Decimal("100000"),
        tasa_periodo=Decimal("0.20"),
        cantidad_cuotas=1,
        modalidad=ModalidadPrestamo.MENSUAL,
        fecha_otorgamiento=date(2026, 11, 1),
        usuario=base_entidades["admin_cartera_a"],
    )
    pago = registrar_pago(
        prestamo=p,
        monto=Decimal("120000"),
        fecha=date(2026, 11, 20),
        usuario=base_entidades["admin_cartera_a"],
    )
    assert p.estado == EstadoPrestamo.CANCELADO
    assert p.deuda_total == Decimal("0.00")

    anular_pago(
        pago=pago,
        motivo="Error de carga de importe",
        usuario=base_entidades["admin_cartera_a"],
    )
    p.refresh_from_db()
    assert p.estado == EstadoPrestamo.ACTIVO
    assert p.deuda_total == Decimal("120000.00")
    assert RegistroAuditoria.objects.filter(
        entidad="Pago",
        entidad_id=pago.id,
        accion=AccionAuditoria.ANULAR,
    ).exists()


def test_t09_operador_no_puede_acceder_cartera_ajena(base_entidades):
    """T-09: Operador consulta u opera préstamo de otro prestador -> Acceso denegado."""
    p_cartera_a = crear_prestamo(
        cliente=base_entidades["cliente"],
        prestador=base_entidades["cartera_a"],
        capital=Decimal("500000"),
        tasa_periodo=Decimal("0.20"),
        cantidad_cuotas=1,
        modalidad=ModalidadPrestamo.MENSUAL,
        fecha_otorgamiento=date(2026, 11, 18),
        usuario=base_entidades["admin_cartera_a"],
    )
    with pytest.raises(PermissionDenied):
        verificar_permiso_cartera(base_entidades["op_cartera_b"], p_cartera_a.prestador_id)

    with pytest.raises(PermissionDenied):
        registrar_pago(
            prestamo=p_cartera_a,
            monto=Decimal("100000"),
            fecha=date(2026, 11, 24),
            usuario=base_entidades["op_cartera_b"],
        )


def test_t10_ultimo_pago_pasa_prestamo_a_cancelado(base_entidades):
    """T-10: Último pago que deja saldo 0 -> Préstamo pasa a CANCELADO automáticamente."""
    p = crear_prestamo(
        cliente=base_entidades["cliente"],
        prestador=base_entidades["cartera_b"],
        capital=Decimal("200000"),
        tasa_periodo=Decimal("0.25"),
        cantidad_cuotas=2,
        modalidad=ModalidadPrestamo.MENSUAL,
        fecha_otorgamiento=date(2026, 11, 1),
    )
    registrar_pago(prestamo=p, monto=Decimal("150000"), fecha=date(2026, 11, 15))
    assert p.estado == EstadoPrestamo.ACTIVO
    registrar_pago(prestamo=p, monto=Decimal("150000"), fecha=date(2026, 11, 24))
    assert p.estado == EstadoPrestamo.CANCELADO
    assert p.deuda_total == Decimal("0.00")


def test_t11_abac_operador_solo_anula_pagos_recientes_y_admin_anula_historicos(base_entidades):
    """T-11 (ABAC): Operador puede anular pago del día (<=48h), pero no pagos históricos (>48h); Admin sí."""
    from datetime import timedelta

    from django.utils import timezone

    hoy = timezone.localdate()
    p_cartera_b = crear_prestamo(
        cliente=base_entidades["cliente"],
        prestador=base_entidades["cartera_b"],
        capital=Decimal("300000"),
        tasa_periodo=Decimal("0.20"),
        cantidad_cuotas=2,
        modalidad=ModalidadPrestamo.MENSUAL,
        fecha_otorgamiento=hoy - timedelta(days=30),
        usuario=base_entidades["op_cartera_b"],
    )

    # 1. Pago recién registrado hoy -> OPERADOR puede anularlo para corregir error inmediato
    pago_hoy = registrar_pago(
        prestamo=p_cartera_b,
        monto=Decimal("50000"),
        fecha=hoy,
        usuario=base_entidades["op_cartera_b"],
    )
    anular_pago(pago=pago_hoy, motivo="Error de tipeo en el momento", usuario=base_entidades["op_cartera_b"])
    pago_hoy.refresh_from_db()
    assert pago_hoy.anulado is True

    # 2. Pago con fecha histórica (> 2 días / fuera de ventana ABAC) -> OPERADOR bloqueado, ADMIN autorizado
    pago_viejo = registrar_pago(
        prestamo=p_cartera_b,
        monto=Decimal("50000"),
        fecha=hoy - timedelta(days=10),
        usuario=base_entidades["op_cartera_b"],
    )
    with pytest.raises(PermissionDenied):
        anular_pago(pago=pago_viejo, motivo="Intento fuera de ventana", usuario=base_entidades["op_cartera_b"])

    anular_pago(pago=pago_viejo, motivo="Autorizado por Admin", usuario=base_entidades["admin_cartera_a"])
    pago_viejo.refresh_from_db()
    assert pago_viejo.anulado is True


def test_t12_fecha_primera_cuota_manual_y_validacion(base_entidades):
    """T-12 (RF-05): Fecha de 1° cuota elegible manualmente y rechazo si es previa al otorgamiento."""
    from django.core.exceptions import ValidationError

    with pytest.raises(ValidationError):
        crear_prestamo(
            cliente=base_entidades["cliente"],
            prestador=base_entidades["cartera_b"],
            capital=Decimal("200000"),
            tasa_periodo=Decimal("0.20"),
            cantidad_cuotas=2,
            modalidad=ModalidadPrestamo.MENSUAL,
            fecha_otorgamiento=date(2026, 11, 26),
            fecha_primera_cuota=date(2026, 11, 20),
        )

    p = crear_prestamo(
        cliente=base_entidades["cliente"],
        prestador=base_entidades["cartera_b"],
        capital=Decimal("300000"),
        tasa_periodo=Decimal("0.10"),
        cantidad_cuotas=3,
        modalidad=ModalidadPrestamo.MENSUAL,
        fecha_otorgamiento=date(2026, 11, 26),
        fecha_primera_cuota=date(2026, 12, 5),
    )
    fechas = [c.fecha_vencimiento for c in p.cuotas.order_by("numero")]
    assert fechas == [date(2026, 12, 5), date(2027, 1, 5), date(2027, 2, 5)]
    assert p.fecha_primera_cuota == date(2026, 12, 5)


def test_t13_solo_interes_autogenera_siguiente_cuota_y_revierte_al_anular(base_entidades):
    """T-13 (RF-06 / RF-07): Solo Interés auto-genera cuota siguiente al saldar interés y revierte limpio si se anula."""
    from apps.cobranzas.models import MedioPago

    p = crear_prestamo(
        cliente=base_entidades["cliente"],
        prestador=base_entidades["cartera_a"],
        capital=Decimal("7000"),
        moneda=Moneda.USD,
        tipo=TipoPrestamo.SOLO_INTERES,
        tasa_periodo=Decimal("0.05"),
        cantidad_cuotas=1,
        modalidad=ModalidadPrestamo.MENSUAL,
        fecha_otorgamiento=date(2026, 11, 17),
        fecha_primera_cuota=date(2026, 12, 5),
        usuario=base_entidades["admin_cartera_a"],
    )
    assert p.cuotas.count() == 1
    assert p.deuda_total == Decimal("7350.00")

    # 1. Paga interés de Cuota 1 por transferencia -> se auto-genera Cuota 2 (05/01/2027 por USD 350)
    pago1 = registrar_pago(
        prestamo=p,
        monto=Decimal("350"),
        fecha=date(2026, 12, 5),
        medio_pago=MedioPago.TRANSFERENCIA,
        usuario=base_entidades["admin_cartera_a"],
    )
    assert pago1.medio_pago == MedioPago.TRANSFERENCIA
    assert p.estado == EstadoPrestamo.ACTIVO
    assert p.cuotas.count() == 2
    c2 = p.cuotas.get(numero=2)
    assert c2.fecha_vencimiento == date(2027, 1, 5)
    assert c2.importe == Decimal("350.00")
    assert p.deuda_total == Decimal("7350.00")

    # 2. Si se anula ese pago por error, se revierte Cuota 2 no cobrada y el saldo vuelve exacto a USD 7.350
    anular_pago(pago=pago1, motivo="Error de imputación", usuario=base_entidades["admin_cartera_a"])
    p.refresh_from_db()
    assert p.cuotas.count() == 1
    assert p.deuda_total == Decimal("7350.00")

    # 3. Paga de nuevo Cuota 1 (auto-genera C2 = 350), devuelve USD 2.000 de capital, y al pagar C2 auto-genera C3 sobre USD 5.000 (= USD 250)
    registrar_pago(prestamo=p, monto=Decimal("350"), fecha=date(2026, 12, 5), usuario=base_entidades["admin_cartera_a"])
    registrar_pago(
        prestamo=p,
        monto=Decimal("2000"),
        fecha=date(2026, 12, 20),
        es_capital=True,
        usuario=base_entidades["admin_cartera_a"],
    )
    registrar_pago(prestamo=p, monto=Decimal("350"), fecha=date(2027, 1, 5), usuario=base_entidades["admin_cartera_a"])
    c3 = p.cuotas.get(numero=3)
    assert c3.importe == Decimal("250.00")
    assert c3.fecha_vencimiento == date(2027, 2, 5)

    # 4. Cancela interés C3 + todo el capital restante (USD 5.250) -> pasa a CANCELADO y NO genera C4
    registrar_pago(prestamo=p, monto=Decimal("5250"), fecha=date(2027, 2, 5), usuario=base_entidades["admin_cartera_a"])
    p.refresh_from_db()
    assert p.estado == EstadoPrestamo.CANCELADO
    assert p.deuda_total == Decimal("0.00")
    assert p.cuotas.count() == 3


def test_t14_circulo_confianza_semaforo_y_prevencion_ciclo_dni(base_entidades):
    """T-14 (RF-01, RF-02, RF-03): DNI único por cartera, anti-ciclo en recomendador y bloqueo de círculo por mora grave."""
    from django.core.exceptions import ValidationError

    from apps.clientes.services import evaluar_conducta_y_circulo, guardar_cliente
    from apps.prestamos.models import Prestamo

    cartera_b = base_entidades["cartera_b"]
    qs_cli = Cliente.objects.filter(prestador=cartera_b)
    qs_pr = Prestamo.objects.filter(prestador=cartera_b)

    ana = guardar_cliente(
        apellido="Gómez",
        nombre="Ana",
        dni="30.111.222",
        clientes_visibles_qs=qs_cli,
        prestador_id=cartera_b.id,
    )
    # Bloquea DNI duplicado aun con distinto formato de puntos
    with pytest.raises(ValidationError):
        guardar_cliente(
            apellido="Otro",
            nombre="Duplicado",
            dni="30111222",
            clientes_visibles_qs=Cliente.objects.filter(prestador=cartera_b),
            prestador_id=cartera_b.id,
        )

    bruno = guardar_cliente(
        apellido="Díaz",
        nombre="Bruno",
        recomendado_por=ana,
        clientes_visibles_qs=Cliente.objects.filter(prestador=cartera_b),
        prestador_id=cartera_b.id,
    )
    carla = guardar_cliente(
        apellido="Ruiz",
        nombre="Carla",
        recomendado_por=ana,
        clientes_visibles_qs=Cliente.objects.filter(prestador=cartera_b),
        prestador_id=cartera_b.id,
    )

    # Anti-ciclo: Ana no puede pasar a ser recomendada por Bruno
    with pytest.raises(ValidationError):
        guardar_cliente(
            apellido=ana.apellido,
            nombre=ana.nombre,
            cliente=ana,
            recomendado_por=bruno,
        )

    # Bruno tiene préstamo vencido hace 20 días -> mora grave bloquea el círculo de Ana y Carla
    crear_prestamo(
        cliente=bruno,
        prestador=cartera_b,
        capital=Decimal("100000"),
        tasa_periodo=Decimal("0.20"),
        cantidad_cuotas=1,
        modalidad=ModalidadPrestamo.MENSUAL,
        fecha_otorgamiento=date(2026, 10, 1),
    )

    eval_carla = evaluar_conducta_y_circulo(
        cliente=carla,
        prestamos_visibles_qs=Prestamo.objects.filter(prestador=cartera_b),
        clientes_visibles_qs=Cliente.objects.filter(prestador=cartera_b),
        hoy=date(2026, 11, 26),
    )
    assert eval_carla.circulo_bloqueado is True
    assert "Díaz, Bruno" in eval_carla.motivo_alerta_circulo

    eval_bruno = evaluar_conducta_y_circulo(
        cliente=bruno,
        prestamos_visibles_qs=qs_pr,
        clientes_visibles_qs=Cliente.objects.filter(prestador=cartera_b),
        hoy=date(2026, 11, 26),
    )
    assert eval_bruno.nivel_semaforo == "ROJO"


def test_t15_quitas_y_recargos_auditados_sin_falsos_pagos(base_entidades):
    """T-15 (RF-09): Recargo suma cuota exigible; Quita reduce deuda y cancela sin crear Pago falso en caja."""
    from apps.prestamos.services.ciclo_mora import aplicar_quita, aplicar_recargo

    p = crear_prestamo(
        cliente=base_entidades["cliente"],
        prestador=base_entidades["cartera_b"],
        capital=Decimal("100000"),
        tasa_periodo=Decimal("0.20"),
        cantidad_cuotas=1,
        modalidad=ModalidadPrestamo.MENSUAL,
        fecha_otorgamiento=date(2026, 11, 1),
        usuario=base_entidades["admin_cartera_a"],
    )
    assert p.deuda_total == Decimal("120000.00")

    # 1. Recargo por mora de $15.000 -> deuda sube a $135.000
    aplicar_recargo(
        prestamo=p,
        monto=Decimal("15000"),
        fecha=date(2026, 11, 26),
        motivo="Mora 25 días",
        usuario=base_entidades["admin_cartera_a"],
    )
    assert p.deuda_total == Decimal("135000.00")

    # 2. Cliente abona $115.000 reales y se le otorga Quita de $20.000 para cerrar el préstamo
    registrar_pago(prestamo=p, monto=Decimal("115000"), fecha=date(2026, 11, 26), usuario=base_entidades["admin_cartera_a"])
    assert p.deuda_total == Decimal("20000.00")

    aplicar_quita(
        prestamo=p,
        monto=Decimal("20000"),
        fecha=date(2026, 11, 26),
        motivo="Acuerdo cancelación total",
        usuario=base_entidades["admin_cartera_a"],
    )
    p.refresh_from_db()
    assert p.deuda_total == Decimal("0.00")
    assert p.estado == EstadoPrestamo.CANCELADO
    # Cobranza real sigue siendo únicamente los $115.000 (ganancia real = $15.000 sobre $100.000 prestados)
    assert p.total_pagado == Decimal("115000.00")
    assert p.ganancia_realizada == Decimal("15000.00")


def test_t16_renovacion_cierra_refinanciado_sin_inflar_caja_y_conserva_ganancia_real(base_entidades):
    """T-16 (RF-11): Renovar absorbe saldo sin crear Pagos falsos y conserva exactitud de ganancia neta real."""
    from apps.prestamos.services.ciclo_mora import renovar_prestamo

    # Préstamo #1: desembolsó $200.000, a cobrar $250.000. Cliente pagó $150.000 (debe $100.000; faltan recuperar $50k de capital)
    p1 = crear_prestamo(
        cliente=base_entidades["cliente"],
        prestador=base_entidades["cartera_b"],
        capital=Decimal("200000"),
        tasa_periodo=Decimal("0.25"),
        cantidad_cuotas=1,
        modalidad=ModalidadPrestamo.MENSUAL,
        fecha_otorgamiento=date(2026, 10, 20),
        usuario=base_entidades["op_cartera_b"],
    )
    registrar_pago(prestamo=p1, monto=Decimal("150000"), fecha=date(2026, 11, 20), usuario=base_entidades["op_cartera_b"])
    assert p1.deuda_total == Decimal("100000.00")

    # Renueva llevando $200.000 nuevos en mano -> Nuevo capital nominal = $300.000 en 2 cuotas al 10% por cuota (a cobrar $360.000)
    p2 = renovar_prestamo(
        prestamo_anterior=p1,
        efectivo_nuevo_en_mano=Decimal("200000"),
        tasa_periodo=Decimal("0.10"),
        cantidad_cuotas=2,
        modalidad=ModalidadPrestamo.MENSUAL,
        fecha_otorgamiento=date(2026, 11, 26),
        usuario=base_entidades["op_cartera_b"],
    )
    p1.refresh_from_db()
    assert p1.estado == EstadoPrestamo.REFINANCIADO
    assert p1.deuda_total == Decimal("0.00")
    # Cero cobros falsos agregados al préstamo viejo
    assert p1.total_pagado == Decimal("150000.00")
    assert p1.ganancia_realizada == Decimal("0.00")

    assert p2.capital == Decimal("300000.00")
    assert p2.desembolso_real == Decimal("200000.00")
    assert p2.costo_capital_real == Decimal("250000.00")  # $50k sin recuperar de p1 + $200k nuevos

    # Cuando cancela los $360.000 de p2: total entrado ($150k + $360k = $510k) - total salido ($200k + $200k = $400k) = +$110.000 exactos
    registrar_pago(prestamo=p2, monto=Decimal("360000"), fecha=date(2026, 12, 26), usuario=base_entidades["op_cartera_b"])
    p2.refresh_from_db()
    assert p2.estado == EstadoPrestamo.CANCELADO
    assert p1.ganancia_realizada + p2.ganancia_realizada == Decimal("110000.00")


def test_t17_ciclo_incobrable_bloquea_circulo_y_recupero_reactiva(base_entidades):
    """T-17 (RF-12): Pasar a INCOBRABLE retira de activos, bloquea círculo y pago parcial reactiva a ACTIVO."""
    from apps.clientes.services import evaluar_conducta_y_circulo, guardar_cliente
    from apps.prestamos.models import Prestamo
    from apps.prestamos.services.ciclo_mora import marcar_incobrable

    cartera_b = base_entidades["cartera_b"]
    padrino = guardar_cliente(apellido="Padrino", nombre="Carlos", prestador_id=cartera_b.id)
    ahijado = guardar_cliente(
        apellido="Ahijado",
        nombre="Martín",
        recomendado_por=padrino,
        prestador_id=cartera_b.id,
    )
    p = crear_prestamo(
        cliente=ahijado,
        prestador=cartera_b,
        capital=Decimal("100000"),
        tasa_periodo=Decimal("0.20"),
        cantidad_cuotas=1,
        modalidad=ModalidadPrestamo.MENSUAL,
        fecha_otorgamiento=date(2026, 11, 20),
        usuario=base_entidades["op_cartera_b"],
    )
    marcar_incobrable(prestamo=p, motivo="Dejó de responder", usuario=base_entidades["op_cartera_b"])
    assert p.estado == EstadoPrestamo.INCOBRABLE

    eval_padrino = evaluar_conducta_y_circulo(
        cliente=padrino,
        prestamos_visibles_qs=Prestamo.objects.filter(prestador=cartera_b),
        clientes_visibles_qs=Cliente.objects.filter(prestador=cartera_b),
        hoy=date(2026, 11, 26),
    )
    assert eval_padrino.circulo_bloqueado is True

    # Si meses después entrega un pago parcial de recupero ($50.000), vuelve a ACTIVO con saldo $70.000
    registrar_pago(prestamo=p, monto=Decimal("50000"), fecha=date(2026, 12, 15), usuario=base_entidades["op_cartera_b"])
    p.refresh_from_db()
    assert p.estado == EstadoPrestamo.ACTIVO
    assert p.deuda_total == Decimal("70000.00")


def test_t18_reprogramar_vencimiento_cuota_auditado_y_validaciones(base_entidades):
    """Permite ajustar la fecha de vencimiento de una cuota pendiente validando cartera, fecha mínima y auditoría."""
    from django.core.exceptions import ValidationError

    from apps.prestamos.services.agenda import reprogramar_vencimiento_cuota

    p = crear_prestamo(
        cliente=base_entidades["cliente"],
        prestador=base_entidades["cartera_a"],
        capital=Decimal("200000"),
        tasa_periodo=Decimal("0.1150"),
        cantidad_cuotas=2,
        modalidad=ModalidadPrestamo.QUINCENAL,
        fecha_otorgamiento=date(2026, 11, 23),
        fecha_primera_cuota=date(2026, 12, 4),
        usuario=base_entidades["admin_cartera_a"],
    )
    c2 = p.cuotas.get(numero=2)
    assert c2.fecha_vencimiento == date(2026, 12, 19)

    # Otro operador de distinta cartera no puede tocarla
    with pytest.raises(PermissionDenied):
        reprogramar_vencimiento_cuota(
            cuota=c2,
            nueva_fecha=date(2026, 12, 15),
            usuario=base_entidades["op_cartera_b"],
        )

    # No puede ser anterior a la fecha de otorgamiento
    with pytest.raises(ValidationError):
        reprogramar_vencimiento_cuota(
            cuota=c2,
            nueva_fecha=date(2026, 11, 20),
            usuario=base_entidades["admin_cartera_a"],
        )

    # Ajuste válido al día 15 (ej. cobro de quincena días 4 y 15)
    reprogramar_vencimiento_cuota(
        cuota=c2,
        nueva_fecha=date(2026, 12, 15),
        motivo="Cobra días 4 y 15",
        usuario=base_entidades["admin_cartera_a"],
    )
    c2.refresh_from_db()
    assert c2.fecha_vencimiento == date(2026, 12, 15)

    aud = RegistroAuditoria.objects.filter(entidad="Cuota", entidad_id=c2.id).latest("id")
    assert aud.antes == {"fecha_vencimiento": "2026-12-19"}
    assert aud.despues == {"fecha_vencimiento": "2026-12-15"}
    assert aud.motivo == "Cobra días 4 y 15"

    # Una cuota ya pagada al 100% no puede reprogramarse
    registrar_pago(
        prestamo=p,
        monto=c2.saldo,
        fecha=date(2026, 12, 15),
        cuota_especifica=c2,
        usuario=base_entidades["admin_cartera_a"],
    )
    c2.refresh_from_db()
    with pytest.raises(ValidationError):
        reprogramar_vencimiento_cuota(
            cuota=c2,
            nueva_fecha=date(2026, 12, 20),
            usuario=base_entidades["admin_cartera_a"],
        )
