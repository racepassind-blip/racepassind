FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8000

WORKDIR /app

COPY requirements.lock ./requirements.lock
RUN python -m pip install --no-cache-dir --upgrade pip \
    && python -m pip install --no-cache-dir -r requirements.lock

COPY app ./app
COPY scripts ./scripts
COPY migrations ./migrations
COPY alembic.ini db.py models.py schemas.py main.py ./

# The API does not need root privileges. Production uploads use private object
# storage, so the container filesystem only needs read access plus /tmp.
RUN addgroup --system sportpass \
    && adduser --system --ingroup sportpass sportpass
USER sportpass

EXPOSE 8000

# Keep the socket peer intact for app.api.deps.get_client_ip trust checks.
CMD ["sh", "-c", "exec uvicorn app.main:app --no-proxy-headers --host 0.0.0.0 --port \"${PORT:-8000}\""]
