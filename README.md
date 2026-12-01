# 💼 Impulso — Sistema de Gestión de Préstamos y Cobranzas (Demo)

Aplicación web responsive instalable (**PWA**) diseñada para la gestión multiusuario de carteras de préstamos, cronogramas de cuotas, cobranzas diarias, renovaciones y auditoría de operaciones.

> **Nota de Portfolio:** Esta es la versión de demostración pública con datos ficticios generados automáticamente (`generar_datos_demo`). No contiene datos reales ni información sensible.

## ✨ Funcionalidades Principales

- **Gestión de Carteras y Scoped RBAC:** Roles `ADMIN` (visibilidad global) y `OPERADOR` (aislamiento estricto por cartera de prestador).
- **Motor Financiero y Calculadora:** Simulación e instanciación de préstamos semanales, quincenales y mensuales, con redondeo configurable y soporte multi-moneda (ARS / USD).
- **Tablero Operativo de Cobranzas:** Vista diaria de vencimientos, modal de cobro rápido (pagos totales, parciales y reprogramación auditada), emisión de recibos y registro de medios de pago.
- **Renovaciones y Refinanciación:** Cálculo automático de saldo pendiente, cancelación de préstamo previo y apertura de nuevo cronograma en una transacción atómica.
- **Auditoría y Seguridad:** Registro de eventos de negocio, protección anti-fuerza bruta en login, hashing Argon2 y bloqueo por inactividad.
- **Despliegue Containerizado:** Listo para ejecutarse con `Dockerfile` y configuración de producción (`Waitress` + `WhiteNoise`).

## 🛠️ Stack Tecnológico

- **Backend:** Python 3.13, Django 5, Django ORM
- **Frontend:** HTML5, Tailwind CSS (CDN), HTMX, Alpine.js, PWA Manifest
- **Calidad & Testing:** `pytest`, `ruff`, GitHub Actions CI
- **Gestión de Dependencias:** `uv`

## 🚀 Inicio rápido en local (con datos demo)

```powershell
# 1. Sincronizar entorno virtual (Python 3.13 vía uv)
uv sync

# 2. Aplicar migraciones de base de datos
uv run python manage.py migrate

# 3. Cargar usuarios y préstamos ficticios de demostración
uv run python manage.py generar_datos_demo

# 4. Levantar el servidor local
uv run python manage.py runserver
```

- **App web (móvil y escritorio):** `http://127.0.0.1:8000/`
- **Usuarios de prueba creados por `generar_datos_demo`:**
  - Administrador: `admin` / `demo1234`
  - Operador de cartera: `operador` / `demo1234`

## 🧪 Calidad y Tests

```powershell
uv run ruff check .
uv run pytest
```
