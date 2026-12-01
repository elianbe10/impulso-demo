FROM ghcr.io/astral-sh/uv:python3.13-bookworm-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_INSTALL_DIR=/opt/python \
    PATH="/app/.venv/bin:$PATH" \
    DJANGO_SETTINGS_MODULE=config.settings.prod

WORKDIR /app

# Instalar dependencias exactas desde uv.lock
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev

# Copiar código fuente
COPY . .

# Compilar estáticos con variables efímeras solo de build
RUN DJANGO_SECRET_KEY="build-only-static-key-not-used-in-runtime" \
    DATABASE_URL="postgres://build:build@127.0.0.1:5432/build" \
    /app/.venv/bin/python manage.py collectstatic --noinput

# Ejecutar como usuario sin privilegios de root
RUN useradd --create-home --shell /bin/bash appuser \
    && chown -R appuser:appuser /app \
    && if [ -d /opt/python ]; then chmod -R a+rX /opt/python; fi
USER appuser

EXPOSE 8000

CMD ["sh", "-c", "python manage.py migrate --noinput && exec gunicorn config.wsgi:application --bind 0.0.0.0:${PORT:-8000} --workers 2 --threads 4 --timeout 60 --access-logfile -"]
