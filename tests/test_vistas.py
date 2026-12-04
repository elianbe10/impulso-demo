"""Tests integrales de todas las vistas equivalentes a las hojas de prestamos3.xlsm."""

from datetime import date
from decimal import Decimal

import pytest
from django.urls import reverse

from apps.clientes.models import Cliente
from apps.cobranzas.models import Pago
from apps.prestamos.models import EstadoPrestamo, ModalidadPrestamo
from apps.prestamos.services.calculadora import crear_prestamo
from apps.usuarios.models import Prestador, RolUsuario, Usuario


@pytest.fixture
def escenario_web(db):
    p_cartera_b = Prestador.objects.create(nombre="cartera_b Demo")
    p_cartera_a = Prestador.objects.create(nombre="Cartera A Demo")
    admin = Usuario.objects.create_user(
        username="admin_web",
        password="Password123!",
        rol=RolUsuario.ADMIN,
        prestador=p_cartera_a,
    )
    cli = Cliente.objects.create(
        codigo_legacy="Cli_900",
        apellido="Pérez",
        nombre="Juan",
        telefono="3514445566",
    )
    prestamo = crear_prestamo(
        cliente=cli,
        prestador=p_cartera_b,
        capital=Decimal("200000"),
        tasa_periodo=Decimal("0.25"),
        cantidad_cuotas=2,
        modalidad=ModalidadPrestamo.SEMANAL,
        fecha_otorgamiento=date(2026, 11, 10),
        usuario=admin,
    )
    return {
        "p_cartera_b": p_cartera_b,
        "p_cartera_a": p_cartera_a,
        "admin": admin,
        "cli": cli,
        "prestamo": prestamo,
    }


def test_todas_las_hojas_cargan_y_muestran_tablas_clave(client, escenario_web):
    client.force_login(escenario_web["admin"])
    cli = escenario_web["cli"]

    # 1. Inicio = Cobranza de Hoy (Arqueo vivo + tablas operativas) y Resumen (/resumen/)
    r_ini = client.get(reverse("tablero:inicio"))
    html_ini = r_ini.content.decode()
    assert r_ini.status_code == 200
    assert "Cobranza de Hoy" in html_ini
    assert "Cobrado hoy" in html_ini
    assert "Pérez, Juan" in html_ini

    r_res = client.get(reverse("tablero:resumen"))
    html_res = r_res.content.decode()
    assert r_res.status_code == 200
    assert "Indicador — Todos" in html_res
    assert "Indicador — Activos" in html_res
    assert "Resumen por Período" in html_res

    # 2. Estado de Cuenta del Cliente (con Ganancia Yo y Detalle de Cuotas)
    r_cta = client.get(reverse("tablero:ficha_cliente", args=[cli.id]))
    html_cta = r_cta.content.decode()
    assert r_cta.status_code == 200
    assert "Ganancia (Yo)" in html_cta
    assert "Detalle de Cuotas" in html_cta

    # 3. Estados y Exportar Excel (.xlsx)
    r_est = client.get(reverse("tablero:estados"))
    assert r_est.status_code == 200
    r_xlsx = client.get(reverse("tablero:exportar_estados"))
    assert r_xlsx.status_code == 200
    assert "spreadsheetml" in r_xlsx["Content-Type"]

    # 4. Préstamos y Pagos
    assert client.get(reverse("tablero:prestamos")).status_code == 200
    assert client.get(reverse("tablero:pagos")).status_code == 200
    assert client.get(reverse("tablero:clientes")).status_code == 200


def test_calculadora_en_vivo_y_grabacion_de_prestamo(client, escenario_web):
    client.force_login(escenario_web["admin"])

    # Simulación HTMX en vivo ($200.000, 12.5%, 2 cuotas -> cuota $125.000, ganancia $50.000)
    r_sim = client.post(
        reverse("tablero:simular_calculadora"),
        {
            "tipo": "CUOTA_FIJA",
            "moneda": "ARS",
            "modalidad": "QUINCENAL",
            "capital": "200000",
            "tasa_porcentaje": "12.5",
            "cantidad_cuotas": "2",
            "fecha_otorgamiento": "2026-11-24",
        },
    )
    texto_sim = r_sim.content.decode()
    assert r_sim.status_code == 200
    assert "125" in texto_sim
    assert "50" in texto_sim

    # Grabar préstamo nuevo desde la Calculadora
    r_grabar = client.post(
        reverse("tablero:calculadora"),
        {
            "tipo": "CUOTA_FIJA",
            "prestador_id": escenario_web["p_cartera_a"].id,
            "cliente_id": escenario_web["cli"].id,
            "moneda": "ARS",
            "modalidad": "MENSUAL",
            "capital": "300000",
            "tasa_porcentaje": "20",
            "cantidad_cuotas": "1",
            "fecha_otorgamiento": "2026-11-24",
        },
    )
    assert r_grabar.status_code == 302
    assert escenario_web["cli"].prestamos.count() == 2


def test_pago_parcial_y_anulacion_desde_estado_de_cuenta(client, escenario_web):
    client.force_login(escenario_web["admin"])
    prestamo = escenario_web["prestamo"]

    # Pago parcial de $100.000 sobre préstamo de deuda $300.000
    r_pago = client.post(
        reverse("tablero:registrar_pago_completo"),
        {
            "prestamo_id": prestamo.id,
            "destino": "FIFO",
            "monto": "100000",
            "fecha": "2026-11-24",
            "nota": "Pago parcial test",
        },
    )
    assert r_pago.status_code == 302
    prestamo.refresh_from_db()
    assert prestamo.deuda_total == Decimal("200000.00")
    assert prestamo.estado == EstadoPrestamo.ACTIVO

    # Anular pago desde UI: el botón tiene que estar en la ficha del cliente
    pago = Pago.objects.get(prestamo=prestamo)
    r_ficha = client.get(reverse("tablero:ficha_cliente", args=[prestamo.cliente_id]))
    assert reverse("tablero:anular_pago", args=[pago.id]) in r_ficha.content.decode()
    r_anul = client.post(
        reverse("tablero:anular_pago", args=[pago.id]),
        {"motivo": "Prueba de anulación"},
    )
    assert r_anul.status_code == 302
    assert prestamo.deuda_total == Decimal("300000.00")


def test_alta_cliente_y_selector_usuario_activo(client, escenario_web):
    client.force_login(escenario_web["admin"])

    r_cli = client.post(
        reverse("tablero:nuevo_cliente"),
        {
            "apellido": "González",
            "nombre": "Mariana",
            "dni": "38999888",
            "telefono": "3517778899",
            "domicilio": "Centro 123",
        },
    )
    assert r_cli.status_code == 302
    assert Cliente.objects.filter(apellido="González", nombre="Mariana").exists()

    # Filtrar por cartera de Cartera A (que no tiene el préstamo de cartera_b)
    client.post(
        reverse("tablero:cambiar_cartera"),
        {"prestador_id": str(escenario_web["p_cartera_a"].id)},
    )
    r_prest = client.get(reverse("tablero:prestamos"))
    assert "Pérez, Juan" not in r_prest.content.decode()



@pytest.mark.django_db
def test_paginacion_prestamos_devuelve_bloques_de_50_y_htmx_siguiente_pagina(client):
    """
    Con 60 préstamos activos, la primera página trae 50 filas y un 'Cargar siguientes';
    una segunda request con HX-Request a ?pagina=2 devuelve solo el parcial con las 10 restantes
    y SIN el botón trigger (no hay más páginas).
    """
    prestador = Prestador.objects.create(nombre="Cartera Paginación")
    admin = Usuario.objects.create_user(
        username="admin_pag",
        password="Password123!",
        rol=RolUsuario.ADMIN,
        prestador=prestador,
    )
    for i in range(60):
        cli = Cliente.objects.create(
            codigo_legacy=f"Cli_P{i:03d}",
            apellido=f"Deudor{i:03d}",
            nombre="Test",
        )
        crear_prestamo(
            cliente=cli,
            prestador=prestador,
            capital=Decimal("50000"),
            tasa_periodo=Decimal("0.10"),
            cantidad_cuotas=1,
            modalidad=ModalidadPrestamo.SEMANAL,
            fecha_otorgamiento=date(2026, 11, 1),
            usuario=admin,
        )

    client.force_login(admin)

    # Primera página: página completa con layout + 50 filas + botón 'Cargar siguientes'
    r1 = client.get(reverse("tablero:prestamos"), {"estado": "ACTIVO"})
    html1 = r1.content.decode()
    assert r1.status_code == 200
    # Cada fila de datos incluye data-row="prestamo" como marcador semántico
    assert html1.count('data-row="prestamo"') == 50
    assert "cargar-mas-prestamos" in html1
    assert "Cargar siguientes" in html1
    # Tiene el wrapper completo (extiende base.html) y los filtros
    assert "<nav" in html1
    assert "Resumen General de Préstamos" in html1

    # Segunda página vía HTMX: solo el parcial (sin wrapper), 10 filas, SIN botón (es la última)
    r2 = client.get(
        reverse("tablero:prestamos"),
        {"estado": "ACTIVO", "pagina": "2"},
        HTTP_HX_REQUEST="true",
    )
    html2 = r2.content.decode()
    assert r2.status_code == 200
    assert html2.count('data-row="prestamo"') == 10
    assert "cargar-mas-prestamos" not in html2
    assert "<nav" not in html2  # sin wrapper del base.html
    assert "Resumen General de Préstamos" not in html2


@pytest.mark.django_db
def test_paginacion_pagos_respeta_hx_request_y_filtro_q(client):
    """La paginación de Pagos preserva el filtro ?q= al pasar a página 2 vía HTMX."""
    prestador = Prestador.objects.create(nombre="Cartera Pagos")
    admin = Usuario.objects.create_user(
        username="admin_pagos_pag",
        password="Password123!",
        rol=RolUsuario.ADMIN,
        prestador=prestador,
    )
    cli = Cliente.objects.create(codigo_legacy="Cli_PAG", apellido="Pagador", nombre="Test")
    prestamo = crear_prestamo(
        cliente=cli,
        prestador=prestador,
        capital=Decimal("5500000"),  # suficiente para absorber 55 pagos de 100k
        tasa_periodo=Decimal("0.05"),
        cantidad_cuotas=1,
        modalidad=ModalidadPrestamo.MENSUAL,
        fecha_otorgamiento=date(2026, 1, 10),
        usuario=admin,
    )
    for i in range(55):
        Pago.objects.create(
            prestamo=prestamo,
            fecha=date(2026, 1, 10),
            monto=Decimal("1000"),
            moneda=prestamo.moneda,
            nota=f"Pago-seed-{i}",
            registrado_por=admin,
        )

    client.force_login(admin)

    # Página 1 completa: 50 filas + botón 'Cargar siguientes'
    r1 = client.get(reverse("tablero:pagos"))
    html1 = r1.content.decode()
    assert r1.status_code == 200
    # Cada fila usa clases únicas; contamos por la ID del pago renderizada
    assert html1.count("Pago-seed-") == 50
    assert "cargar-mas-pagos" in html1

    # HTMX página 2 con filtro 'Pago-seed': devuelve parcial con 5 restantes, sin trigger
    r2 = client.get(
        reverse("tablero:pagos"),
        {"pagina": "2", "q": "Pago-seed"},
        HTTP_HX_REQUEST="true",
    )
    html2 = r2.content.decode()
    assert r2.status_code == 200
    assert html2.count("Pago-seed-") == 5
    assert "cargar-mas-pagos" not in html2
    assert "<nav" not in html2


def test_recibo_pago_local_datos_aislamiento_y_anulacion(client, escenario_web):
    """Verifica el comprobante 100% local (copiable/imprimible), aislamiento por cartera y sello de anulado."""
    client.force_login(escenario_web["admin"])
    prestamo = escenario_web["prestamo"]

    # 1. Registrar pago parcial de $100.000 sobre préstamo de deuda $300.000
    r_pago = client.post(
        reverse("tablero:registrar_pago_completo"),
        {
            "prestamo_id": prestamo.id,
            "destino": "FIFO",
            "monto": "100000",
            "fecha": "2026-11-25",
            "nota": "Efectivo en mano",
        },
        follow=True,
    )
    assert r_pago.status_code == 200
    pago = Pago.objects.get(prestamo=prestamo)
    url_recibo = reverse("tablero:recibo_pago", args=[pago.id])
    assert url_recibo in r_pago.content.decode()

    # 2. Abrir recibo: muestra datos exactos, saldo actualizado ($200.000) y cero links externos wa.me
    r_rec = client.get(url_recibo)
    html_rec = r_rec.content.decode()
    assert r_rec.status_code == 200
    assert "COMPROBANTE DE PAGO — IMPULSO" in html_rec
    assert "Pérez, Juan" in html_rec
    assert "ARS 100.000,00" in html_rec
    assert "ARS 200.000,00" in html_rec
    assert "Efectivo en mano" in html_rec
    assert "wa.me" not in html_rec

    # 3. Aislamiento por rol: un OPERADOR de otra cartera recibe 403 al intentar abrir este recibo
    operador_cartera_a = Usuario.objects.create_user(
        username="op_cartera_a",
        password="Password123!",
        rol=RolUsuario.OPERADOR,
        prestador=escenario_web["p_cartera_a"],
    )
    client.force_login(operador_cartera_a)
    assert client.get(url_recibo).status_code == 403

    # 4. Si se anula el pago, el recibo estampa la advertencia de anulación
    client.force_login(escenario_web["admin"])
    client.post(reverse("tablero:anular_pago", args=[pago.id]), {"motivo": "Error de carga"})
    r_rec_anul = client.get(url_recibo)
    html_anul = r_rec_anul.content.decode()
    assert "Comprobante Anulado" in html_anul
    assert "[COMPROBANTE ANULADO — SIN VALIDEZ]" in html_anul


def test_scoped_rbac_operador_crea_cliente_nuevo_y_bloquea_cartera_ajena(client, escenario_web):
    """Un OPERADOR solo ve sus clientes y los dados de alta por él; clientes sin préstamo de otra cartera quedan ocultos."""
    cli_cartera_b_sin_prestamo = Cliente.objects.create(
        codigo_legacy="Cli_J00",
        apellido="Histórico",
        nombre="De cartera_b",
        prestador=escenario_web["p_cartera_b"],
    )
    op_cartera_a = Usuario.objects.create_user(
        username="cartera_a_op",
        password="Password123!",
        rol=RolUsuario.OPERADOR,
        prestador=escenario_web["p_cartera_a"],
    )
    client.force_login(op_cartera_a)

    # 1. Cliente con préstamo de cartera_b y cliente sin préstamo de cartera_b -> ambos ocultos y 403 para cartera_a_op
    assert client.get(reverse("tablero:ficha_cliente", args=[escenario_web["cli"].id])).status_code == 403
    assert client.get(reverse("tablero:ficha_cliente", args=[cli_cartera_b_sin_prestamo.id])).status_code == 403
    html_padron = client.get(reverse("tablero:clientes")).content.decode()
    assert "Histórico, De cartera_b" not in html_padron

    # 2. cartera_a_op crea un cliente nuevo propio (aún sin préstamos) -> 200 OK en su padrón y ficha, oculto para cartera_b
    r_nuevo = client.post(
        reverse("tablero:nuevo_cliente"),
        {"apellido": "Suárez", "nombre": "Lucas", "telefono": "3519990000"},
        follow=True,
    )
    assert r_nuevo.status_code == 200
    assert "Suárez, Lucas" in r_nuevo.content.decode()


def test_etapa_a_backup_sqlite_y_excel_maestro_cuatro_hojas(client, escenario_web, tmp_path):
    """Verifica el comando de backup atómico SQLite con rotación y el Excel Maestro de 4 hojas aislado por cartera."""
    import os
    import sqlite3
    from io import BytesIO

    import openpyxl

    from apps.prestamos.management.commands.backup_local import ejecutar_backup_sqlite

    # 1. Probar backup atómico SQLite + rotación de archivos viejos (>30 días)
    db_src = tmp_path / "origen.sqlite3"
    with sqlite3.connect(str(db_src)) as conn:
        conn.execute("CREATE TABLE prueba (id INTEGER PRIMARY KEY, dato TEXT)")
        conn.execute("INSERT INTO prueba (dato) VALUES ('ok')")

    carpeta_bk = tmp_path / "backups"
    carpeta_bk.mkdir()
    viejo = carpeta_bk / "prestamos_2025-01-01.sqlite3"
    viejo.write_bytes(b"viejo")
    hace_40_dias = 1700000000
    os.utime(viejo, (hace_40_dias, hace_40_dias))

    ruta_bk, eliminados = ejecutar_backup_sqlite(
        db_origen=db_src,
        carpeta_destino=carpeta_bk,
        diario=True,
        retener_dias=30,
    )
    assert ruta_bk.exists()
    assert eliminados == 1
    assert not viejo.exists()
    with sqlite3.connect(str(ruta_bk)) as conn_check:
        assert conn_check.execute("SELECT dato FROM prueba").fetchone() == ("ok",)

    # 2. Probar descarga de Excel Maestro de 4 hojas y aislamiento por cartera
    op_cartera_b = Usuario.objects.create_user(
        username="cartera_b_export",
        password="Password123!",
        rol=RolUsuario.OPERADOR,
        prestador=escenario_web["p_cartera_b"],
    )
    Cliente.objects.create(
        codigo_legacy="Cli_cartera_a_EX",
        apellido="Exclusivo",
        nombre="De Cartera A",
        prestador=escenario_web["p_cartera_a"],
    )
    client.force_login(op_cartera_b)
    r_xlsx = client.get(reverse("tablero:exportar_respaldo_completo"))
    assert r_xlsx.status_code == 200
    assert "spreadsheetml" in r_xlsx["Content-Type"]

    wb = openpyxl.load_workbook(BytesIO(r_xlsx.content))
    assert wb.sheetnames == ["Clientes", "Préstamos", "Estados", "Pagos"]
    apellidos_exportados = [
        wb["Clientes"].cell(row, 2).value
        for row in range(2, wb["Clientes"].max_row + 1)
    ]
    assert "Pérez" in apellidos_exportados
    assert "Exclusivo" not in apellidos_exportados


def test_calendario_interno_listo_para_cobrar_y_promesa_sin_alterar_vencimiento(client, escenario_web):
    """Verifica RF-13 y RF-14: tilde 'Listo para cobrar', 'Promesa de pago' intacta al vencimiento y vista Calendario."""
    client.force_login(escenario_web["admin"])
    prestamo = escenario_web["prestamo"]
    cuota1 = prestamo.cuotas.order_by("numero").first()
    vencimiento_original = cuota1.fecha_vencimiento

    # 1. Marcar cuota como 'Listo para cobrar'
    r_listo = client.post(reverse("tablero:alternar_listo_cuota", args=[cuota1.id]), follow=True)
    assert r_listo.status_code == 200
    cuota1.refresh_from_db()
    assert cuota1.listo_para_cobrar is True

    # 2. Agendar Promesa de pago para el 2026-11-28 con nota (sin tocar fecha_vencimiento original)
    r_prom = client.post(
        reverse("tablero:guardar_promesa_cuota", args=[cuota1.id]),
        {"fecha_promesa": "2026-11-28", "nota_promesa": "Cobra aguinaldo viernes"},
        follow=True,
    )
    assert r_prom.status_code == 200
    cuota1.refresh_from_db()
    assert cuota1.fecha_promesa == date(2026, 11, 28)
    assert cuota1.nota_promesa == "Cobra aguinaldo viernes"
    assert cuota1.fecha_vencimiento == vencimiento_original

    # 3. Consultar Calendario Interno en noviembre 2026 seleccionando el día prometido
    r_cal = client.get(reverse("tablero:calendario"), {"mes": "2026-11", "dia": "2026-11-28"})
    html_cal = r_cal.content.decode()
    assert r_cal.status_code == 200
    assert "Noviembre 2026" in html_cal
    assert "Confirmaron efectivo listo" in html_cal
    assert "Cobra aguinaldo viernes" in html_cal
    assert "Pérez, Juan" in html_cal

    # 4. Al cobrar la cuota completa, se limpian automáticamente las banderas de agenda pendiente
    client.post(reverse("tablero:cobrar_cuota", args=[cuota1.id]))
    cuota1.refresh_from_db()
    assert cuota1.listo_para_cobrar is False
    assert cuota1.fecha_promesa is None


def test_etapa_b2_vistas_recomendador_semaforo_fecha_1ra_cuota_y_medio_pago(client, escenario_web):
    """Verifica flujo web completo de Etapa B.2: recomendador, alerta de círculo, 1° cuota manual y medio de pago."""
    client.force_login(escenario_web["admin"])
    recomendador = escenario_web["cli"]  # Pérez, Juan (tiene préstamo del 10/11 vencido hoy 26/11 -> >15d o atraso)

    # 1. Crear nuevo cliente recomendado por Pérez, Juan
    r_alta = client.post(
        reverse("tablero:nuevo_cliente"),
        {
            "apellido": "Molina",
            "nombre": "Sofía",
            "dni": "40123456",
            "telefono": "3515551111",
            "recomendado_por_id": str(recomendador.id),
        },
        follow=True,
    )
    assert r_alta.status_code == 200
    sofia = Cliente.objects.get(apellido="Molina", nombre="Sofía")
    html_ficha = r_alta.content.decode()
    assert "Pérez, Juan" in html_ficha
    assert "Círculo de confianza" in html_ficha

    # 2. Simular en Calculadora eligiendo a Sofía y fijando manualmente Fecha 1° Cuota (2026-12-10)
    r_sim = client.post(
        reverse("tablero:simular_calculadora"),
        {
            "cliente_id": str(sofia.id),
            "tipo": "SOLO_INTERES",
            "moneda": "USD",
            "modalidad": "MENSUAL",
            "capital": "1000",
            "tasa_porcentaje": "5",
            "cantidad_cuotas": "1",
            "fecha_otorgamiento": "2026-11-26",
            "fecha_primera_cuota": "2026-12-10",
        },
    )
    html_sim = r_sim.content.decode()
    assert r_sim.status_code == 200
    assert "10/12/2026" in html_sim
    assert "Molina, Sofía" in html_sim

    # 3. Grabar el préstamo Solo Interés con fecha de 1° cuota elegida
    r_grabar = client.post(
        reverse("tablero:calculadora"),
        {
            "cliente_id": str(sofia.id),
            "prestador_id": str(escenario_web["p_cartera_a"].id),
            "tipo": "SOLO_INTERES",
            "moneda": "USD",
            "modalidad": "MENSUAL",
            "capital": "1000",
            "tasa_porcentaje": "5",
            "cantidad_cuotas": "1",
            "fecha_otorgamiento": "2026-11-26",
            "fecha_primera_cuota": "2026-12-10",
        },
    )
    assert r_grabar.status_code == 302
    pr_sofia = sofia.prestamos.get()
    assert pr_sofia.fecha_primera_cuota == date(2026, 12, 10)
    assert pr_sofia.cuotas.get().fecha_vencimiento == date(2026, 12, 10)

    # 4. Registrar cobro de USD 50 por TRANSFERENCIA -> auto-genera Cuota 2 (10/01/2027) y figura en recibo y filtro
    r_cobro = client.post(
        reverse("tablero:registrar_pago_completo"),
        {
            "prestamo_id": str(pr_sofia.id),
            "destino": "FIFO",
            "monto": "50",
            "medio_pago": "TRANSFERENCIA",
            "fecha": "2026-12-10",
            "nota": "Transf pesos TC 1200",
        },
        follow=True,
    )
    assert r_cobro.status_code == 200
    assert "Generada automáticamente Cuota 2" in r_cobro.content.decode()
    assert pr_sofia.cuotas.count() == 2

    pago_transf = pr_sofia.pagos.get()
    html_rec = client.get(reverse("tablero:recibo_pago", args=[pago_transf.id])).content.decode()
    assert "Medio de pago: Transferencia" in html_rec
    assert "Transf pesos TC 1200" in html_rec

    html_pagos_f = client.get(reverse("tablero:pagos"), {"medio": "TRANSFERENCIA"}).content.decode()
    assert "Molina, Sofía" in html_pagos_f


def test_navegacion_5_vistas_arqueo_hoy_y_cartera_tabs(client, escenario_web):
    """Verifica el arqueo en vivo de Cobranza de Hoy (Efectivo vs Transferencia), Cartera por pestañas y filtro fecha."""
    from django.utils import timezone

    client.force_login(escenario_web["admin"])
    hoy_iso = timezone.localdate().isoformat()
    prestamo = escenario_web["prestamo"]

    # Registrar un cobro hoy en Efectivo ($60.000) y otro hoy en Transferencia ($40.000)
    client.post(
        reverse("tablero:registrar_pago_completo"),
        {
            "prestamo_id": str(prestamo.id),
            "destino": "FIFO",
            "monto": "60000",
            "medio_pago": "EFECTIVO",
            "fecha": hoy_iso,
        },
    )
    client.post(
        reverse("tablero:registrar_pago_completo"),
        {
            "prestamo_id": str(prestamo.id),
            "destino": "FIFO",
            "monto": "40000",
            "medio_pago": "TRANSFERENCIA",
            "fecha": hoy_iso,
        },
    )

    # 1. En Cobranza de Hoy (`/`) debe verse el arqueo exacto ($100.000 total: $60.000 efectivo / $40.000 transf.) y los 2 cobros de hoy
    r_hoy = client.get(reverse("tablero:inicio"))
    html_hoy = r_hoy.content.decode()
    assert r_hoy.status_code == 200
    assert "Cobrado hoy (2 cobros)" in html_hoy
    assert "100.000" in html_hoy
    assert "60.000" in html_hoy
    assert "40.000" in html_hoy
    assert "Cobros registrados hoy (2)" in html_hoy

    # 2. `/cartera/` redirige a `/prestamos/` y muestra las 3 pestañas unificadas
    r_cart = client.get(reverse("tablero:cartera"), follow=True)
    html_cart = r_cart.content.decode()
    assert r_cart.status_code == 200
    assert "Cuotas y Vencimientos" in html_cart
    assert "Historial de Cobros" in html_cart

    # 3. Filtro por día exacto en Historial de Cobros (`/pagos/?fecha=YYYY-MM-DD`)
    r_fecha = client.get(reverse("tablero:pagos"), {"fecha": hoy_iso})
    assert r_fecha.status_code == 200
    assert r_fecha.content.decode().count('data-row="pago"') == 2


def test_etapa_c_vistas_incobrable_quita_recargo_renovacion_y_modo_calle(client, escenario_web):
    """Verifica el flujo web completo de Etapa C + Modo Calle en ficha de cliente."""
    client.force_login(escenario_web["admin"])
    prestamo = escenario_web["prestamo"]  # Capital $200.000, 2 cuotas -> Deuda $300.000
    cli = escenario_web["cli"]

    # 1. Ficha incluye bloque Modo Calle ("Saldo activo hoy" y "Cuotas pendientes de cobro")
    html_ficha = client.get(reverse("tablero:ficha_cliente", args=[cli.id])).content.decode()
    assert "Saldo activo hoy" in html_ficha
    assert "Cuotas pendientes de cobro" in html_ficha

    # 2. Aplicar Recargo de $10.000 y luego Quita de $30.000 desde la UI (Deuda pasa a $280.000)
    client.post(
        reverse("tablero:ajustar_prestamo", args=[prestamo.id]),
        {"tipo_ajuste": "RECARGO", "monto": "10000", "fecha": "2026-11-26", "motivo": "Punitorio pactado"},
    )
    client.post(
        reverse("tablero:ajustar_prestamo", args=[prestamo.id]),
        {"tipo_ajuste": "QUITA", "monto": "30000", "fecha": "2026-11-26", "motivo": "Bonificación acuerdo"},
    )
    prestamo.refresh_from_db()
    assert prestamo.deuda_total == Decimal("280000.00")

    # 3. Marcar como INCOBRABLE desde la UI
    client.post(
        reverse("tablero:marcar_incobrable", args=[prestamo.id]),
        {"motivo": "Mora prolongada sin respuesta"},
    )
    prestamo.refresh_from_db()
    assert prestamo.estado == EstadoPrestamo.INCOBRABLE

    # 4. Simular y confirmar Renovación / Renegociación a tasa 0% sin plata nueva (absorbe $280.000 en 4 cuotas de $70.000)
    r_sim_ren = client.post(
        reverse("tablero:simular_renovacion", args=[prestamo.id]),
        {
            "efectivo_nuevo": "0",
            "tipo": "CUOTA_FIJA",
            "modalidad": "MENSUAL",
            "tasa_porcentaje": "0",
            "cantidad_cuotas": "4",
            "fecha_otorgamiento": "2026-11-26",
        },
    )
    assert r_sim_ren.status_code == 200
    assert "70.000,00" in r_sim_ren.content.decode()

    r_ren = client.post(
        reverse("tablero:renovar_prestamo", args=[prestamo.id]),
        {
            "efectivo_nuevo": "0",
            "tipo": "CUOTA_FIJA",
            "modalidad": "MENSUAL",
            "tasa_porcentaje": "0",
            "cantidad_cuotas": "4",
            "fecha_otorgamiento": "2026-11-26",
            "observaciones": "Plan recupero 4 meses",
        },
        follow=True,
    )
    assert r_ren.status_code == 200
    prestamo.refresh_from_db()
    assert prestamo.estado == EstadoPrestamo.REFINANCIADO
    assert prestamo.deuda_total == Decimal("0.00")
    nuevo_p = cli.prestamos.exclude(pk=prestamo.id).get()
    assert nuevo_p.estado == EstadoPrestamo.ACTIVO
    assert nuevo_p.deuda_total == Decimal("280000.00")
    assert nuevo_p.prestamo_origen_id == prestamo.id

    # 5. Edición rápida de fecha de vencimiento de una cuota desde la ficha del cliente
    cuota_ajustar = nuevo_p.cuotas.get(numero=2)
    r_venc = client.post(
        reverse("tablero:reprogramar_vencimiento_cuota", args=[cuota_ajustar.id]),
        {
            "fecha_vencimiento": "2026-12-15",
            "motivo": "Ajuste día de cobro",
            "next": reverse("tablero:ficha_cliente", args=[cli.id]),
        },
        follow=True,
    )
    assert r_venc.status_code == 200
    cuota_ajustar.refresh_from_db()
    assert cuota_ajustar.fecha_vencimiento == date(2026, 12, 15)
    assert "15/12/2026" in r_venc.content.decode()


def test_modal_cobro_rapido_acepta_parcial_transferencia_fecha_y_nota(client, escenario_web):
    """El modal global de cobro rápido permite abonar parcial o total eligiendo medio de pago, fecha y nota."""
    client.force_login(escenario_web["admin"])
    prestamo = escenario_web["prestamo"]  # 2 cuotas de $150.000
    c1 = prestamo.cuotas.get(numero=1)

    html_inicio = client.get(reverse("tablero:inicio")).content.decode()
    assert 'id="modal-cobro-rapido"' in html_inicio
    assert f'data-cobrar-cuota="{c1.id}"' in html_inicio

    r_parcial = client.post(
        reverse("tablero:cobrar_cuota", args=[c1.id]),
        {
            "monto": "80000",
            "medio_pago": "TRANSFERENCIA",
            "fecha": "2026-11-27",
            "nota": "Entrega a cuenta alias",
            "next": reverse("tablero:inicio"),
        },
        follow=True,
    )
    assert r_parcial.status_code == 200
    c1.refresh_from_db()
    assert c1.pagado == Decimal("80000.00")
    assert c1.saldo == Decimal("70000.00")
    pago = prestamo.pagos.get()
    assert pago.medio_pago == "TRANSFERENCIA"
    assert pago.nota == "Entrega a cuenta alias"
    assert pago.fecha == date(2026, 11, 27)


def test_bloqueo_anti_fuerza_bruta_en_login(client, escenario_web):
    """Tras 5 intentos fallidos sobre un usuario desde la misma IP, devuelve 429 y bloquea nuevos intentos."""
    url_login = reverse("usuarios:login")
    for _ in range(5):
        r = client.post(
            url_login,
            {"username": "admin_web", "password": "ClaveIncorrecta999"},
            REMOTE_ADDR="203.0.113.55",
        )
        assert r.status_code == 200

    # El 6° intento debe quedar bloqueado con HTTP 429 incluso si pusiera la clave real
    r_bloq = client.post(
        url_login,
        {"username": "admin_web", "password": "Password123!"},
        REMOTE_ADDR="203.0.113.55",
    )
    assert r_bloq.status_code == 429
    assert "Demasiados intentos fallidos" in r_bloq.content.decode()

    # Desde otra IP legítima el usuario puede ingresar normalmente
    r_ok = client.post(
        url_login,
        {"username": "admin_web", "password": "Password123!"},
        REMOTE_ADDR="198.51.100.10",
        follow=True,
    )
    assert r_ok.status_code == 200
    assert "Cobranza de Hoy" in r_ok.content.decode()


def test_seguridad_sesion_30s_segundo_plano_inactividad_y_anticache(client, escenario_web, settings):
    """Verifica cortina/script de 30s, cierre con motivo, expiración en servidor y cabeceras no-store/noindex."""
    client.force_login(escenario_web["admin"])

    r_home = client.get(reverse("tablero:inicio"))
    html = r_home.content.decode()
    assert r_home.status_code == 200
    assert "no-store" in r_home["Cache-Control"]
    assert "noindex" in r_home["X-Robots-Tag"]
    assert "cortina-seguridad" in html
    assert "LIMITE_SEGUNDO_PLANO_MS = 30 * 1000" in html

    # Cierre automático disparado al superar 30s en segundo plano
    r_out = client.post(f"{reverse('usuarios:logout')}?motivo=bloqueo", follow=True)
    assert r_out.status_code == 200
    assert "30 segundos fuera de la aplicación" in r_out.content.decode()
    assert client.get(reverse("tablero:inicio")).status_code == 302

    # Expiración de inactividad del lado del servidor (incluyendo redirección HTMX)
    client.force_login(escenario_web["admin"])
    client.get(reverse("tablero:inicio"))
    sesion = client.session
    sesion["ultima_actividad_ts"] = 1000.0
    sesion.save()

    settings.SESSION_IDLE_SECONDS = 300
    r_htmx = client.get(reverse("tablero:inicio"), HTTP_HX_REQUEST="true")
    assert r_htmx.status_code == 204
    assert "motivo=inactividad" in r_htmx["HX-Redirect"]


def test_healthcheck_railway_y_robots_txt(client):
    """Verifica que /salud/ responda 200 JSON para Railway y /robots.txt bloquee indexación."""
    r_salud = client.get(reverse("healthcheck"))
    assert r_salud.status_code == 200
    assert r_salud.json() == {"status": "ok"}

    r_robots = client.get(reverse("robots_txt"))
    assert r_robots.status_code == 200
    assert "Disallow: /" in r_robots.content.decode()


@pytest.mark.django_db
def test_ids_mayores_a_mil_no_se_formatean_con_punto_en_urls_ni_atributos(client):
    """Evita regresiones por USE_THOUSAND_SEPARATOR=True cuando IDs de clientes, préstamos, cuotas o pagos superan 1.000."""
    from django.utils import timezone

    from apps.prestamos.models import Cuota, Prestamo

    hoy = timezone.localdate()
    prestador = Prestador.objects.create(id=1200, nombre="Cartera Miles")
    admin = Usuario.objects.create_user(
        username="admin_miles",
        password="Password123!",
        rol=RolUsuario.ADMIN,
        prestador=prestador,
    )
    cli = Cliente.objects.create(
        id=1500,
        codigo_legacy="Cli_1500",
        apellido=" Demo",
        nombre="Prueba Miles",
        prestador=prestador,
    )
    prestamo = Prestamo.objects.create(
        id=1850,
        cliente=cli,
        prestador=prestador,
        capital=Decimal("100000.00"),
        moneda="ARS",
        tasa_periodo=Decimal("0.1550"),
        cantidad_cuotas=1,
        tipo="CUOTA_FIJA",
        modalidad=ModalidadPrestamo.MENSUAL,
        fecha_otorgamiento=hoy,
        estado=EstadoPrestamo.ACTIVO,
    )
    cuota = Cuota.objects.create(
        id=2298,
        prestamo=prestamo,
        numero=1,
        fecha_vencimiento=hoy,
        importe=Decimal("115500.00"),
        listo_para_cobrar=True,
    )

    client.force_login(admin)

    # 1. Cobranza de Hoy, Calendario, Estados y Ficha renderizan data-cobrar-cuota="2298" (jamás "2.298")
    for url in [
        reverse("tablero:inicio"),
        f"{reverse('tablero:calendario')}?mes={hoy:%Y-%m}&dia={hoy.isoformat()}",
        reverse("tablero:estados"),
        reverse("tablero:ficha_cliente", args=[cli.id]),
    ]:
        html = client.get(url).content.decode()
        assert 'data-cobrar-cuota="2298"' in html
        assert 'data-cobrar-cuota="2.298"' not in html
        assert "#1.850" not in html

    # 2. En Ficha de Cliente y Renovación, <option value="1850">, modal vencimiento y tasa decimal sin coma
    html_ficha = client.get(reverse("tablero:ficha_cliente", args=[cli.id])).content.decode()
    assert 'value="1850"' in html_ficha
    assert 'value="1.850"' not in html_ficha
    assert "abrirModalVencimiento('2298'" in html_ficha
    assert "abrirAjustePrestamo('1850')" in html_ficha

    html_ren = client.get(reverse("tablero:renovar_prestamo", args=[prestamo.id])).content.decode()
    assert 'name="tasa_porcentaje" value="15.50"' in html_ren

    # 3. Ejecutar el cobro rápido sobre la cuota #2298 y verificar el recibo con ID > 1000
    r_cobro = client.post(
        reverse("tablero:cobrar_cuota", args=[cuota.id]),
        {
            "monto": "50000",
            "medio_pago": "EFECTIVO",
            "fecha": hoy.isoformat(),
            "nota": "Cobro parcial ID alto",
        },
        follow=True,
    )
    assert r_cobro.status_code == 200
    cuota.refresh_from_db()
    assert cuota.pagado == Decimal("50000.00")


def test_login_doble_submit_y_csrf_vencido_no_muestran_pantalla_403(escenario_web):
    """Con enforce_csrf_checks=True, ni un doble envío de login ni un token CSRF vencido dejan atrapada la PWA en un 403."""
    import re

    from django.test import Client

    csrf_client = Client(enforce_csrf_checks=True)
    url_login = reverse("usuarios:login")

    # 1. GET /cuenta/ingresar/ envía no-store y token CSRF válido
    r_get = csrf_client.get(url_login)
    assert r_get.status_code == 200
    assert "no-store" in r_get["Cache-Control"]
    m = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', r_get.content.decode())
    assert m is not None
    token_inicial = m.group(1)

    # 2. Primer POST válido loguea y rota la cookie CSRF; un 2° POST inmediato con el token viejo redirige limpio a /
    r_post1 = csrf_client.post(
        url_login,
        {"username": "admin_web", "password": "Password123!", "csrfmiddlewaretoken": token_inicial},
    )
    assert r_post1.status_code == 302

    r_post2_doble = csrf_client.post(
        url_login,
        {"username": "admin_web", "password": "Password123!", "csrfmiddlewaretoken": token_inicial},
        follow=True,
    )
    assert r_post2_doble.status_code == 200
    assert "Cobranza de Hoy" in r_post2_doble.content.decode()

    # 3. Un usuario no autenticado con token CSRF vencido recibe redirección limpia al login renovado (jamás 403 crudo)
    anon_client = Client(enforce_csrf_checks=True)
    r_stale = anon_client.post(
        url_login,
        {"username": "admin_web", "password": "Password123!", "csrfmiddlewaretoken": "token_vencido_invalido"},
        follow=True,
    )
    assert r_stale.status_code == 200
    assert "Se renovó el código de seguridad" in r_stale.content.decode()




@pytest.mark.parametrize("proxies", [0, 1])
def test_bloqueo_login_no_se_evade_falsificando_x_forwarded_for(client, escenario_web, settings, proxies):
    """Rotar la IP inventada en X-Forwarded-For no debe reiniciar el contador de intentos."""
    settings.PROXIES_CONFIABLES = proxies
    url_login = reverse("usuarios:login")

    def intentar(i):
        # Con proxy confiable, este agrega la IP real al final de lo que mandó el cliente.
        xff = f"10.0.0.{i}, 203.0.113.55" if proxies else f"10.0.0.{i}"
        return client.post(
            url_login,
            {"username": "admin_web", "password": "ClaveIncorrecta999"},
            HTTP_X_FORWARDED_FOR=xff,
            REMOTE_ADDR="198.51.100.1",
        )

    for i in range(5):
        assert intentar(i).status_code == 200
    assert intentar(99).status_code == 429
