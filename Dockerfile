FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    DEBIAN_FRONTEND=noninteractive

WORKDIR /app

# ==========================================================
# SYSTEM DEPENDENCIES
# ==========================================================
RUN apt-get update && \
    apt-get install -y --no-install-recommends \
        build-essential \
        gcc \
        g++ \
        pkg-config \
        cmake \
        libcairo2 \
        libcairo2-dev \
        libpango-1.0-0 \
        libpangocairo-1.0-0 \
        libpango1.0-dev \
        libgdk-pixbuf-2.0-0 \
        libgdk-pixbuf-2.0-dev \
        libffi-dev \
        libxml2-dev \
        libxslt1-dev \
        zlib1g-dev \
        libjpeg-dev \
        libpng-dev \
        libfreetype6-dev \
        shared-mime-info \
        fonts-dejavu-core \
        ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# ==========================================================
# PYTHON DEPENDENCIES
#
# requirements.txt must include: gunicorn, uvicorn[standard]
# (in addition to whatever's already there, e.g. channels,
# daphne can stay if you still want it available elsewhere)
# ==========================================================
COPY requirements.txt .

RUN python -m pip install --upgrade pip setuptools wheel && \
    pip install --no-cache-dir -r requirements.txt

# ==========================================================
# APPLICATION
# ==========================================================
COPY . .

# ==========================================================
# REQUIRED DIRECTORIES
# ==========================================================
RUN mkdir -p \
        /app/staticfiles \
        /app/collected_static \
        /app/media \
        /app/runtime/celerybeat

# ==========================================================
# NON-ROOT APPLICATION USER
# ==========================================================
# UID/GID 999 must match the ownership used by the deployment
# workflow for host-mounted directories such as:
#   ./media
#   ./runtime/celerybeat
#
# Do not override this user with root in docker-compose.yml.
RUN addgroup --system --gid 999 appgroup && \
    adduser --system --uid 999 --ingroup appgroup appuser && \
    chown -R appuser:appgroup /app

USER appuser

# ==========================================================
# GUNICORN + UVICORN WORKER (ASGI, supports websockets)
#
# Replaces the single daphne process. Multiple worker
# processes = real concurrency for sync django views,
# while uvicorn's worker class still handles ASGI/websocket
# connections correctly.
# ==========================================================
EXPOSE 8000

CMD ["gunicorn", "vfmSuite.asgi:application", \
     "-k", "uvicorn.workers.UvicornWorker", \
     "-b", "0.0.0.0:8000", \
     "--workers", "9", \
     "--timeout", "120", \
     "--graceful-timeout", "30", \
     "--keep-alive", "5", \
     "--max-requests", "1000", \
     "--max-requests-jitter", "100", \
     "--access-logfile", "-", \
     "--error-logfile", "-"]