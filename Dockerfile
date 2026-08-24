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
# DAPHNE
# ==========================================================
EXPOSE 8000

CMD ["daphne", "-b", "0.0.0.0", "-p", "8000", "vfmSuite.asgi:application"]