FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    DEBIAN_FRONTEND=noninteractive

WORKDIR /app

# Install system dependencies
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

# Upgrade pip
COPY requirements.txt .

RUN python -m pip install --upgrade pip setuptools wheel && \
    pip install --no-cache-dir -r requirements.txt

# Copy application
COPY . .

# Create required directories
RUN mkdir -p \
    /app/staticfiles \
    /app/collected_static \
    /app/media \
    /app/runtime/celerybeat

# Create non-root user and hand over ownership of everything the app
# writes to at runtime (static/media/celerybeat) — do NOT override this
# back to root in docker-compose.yml. If a permission error shows up on
# a bind-mounted host directory (./media, ./runtime), fix ownership on
# the host with `sudo chown -R 1000:1000 <dir>` instead.
RUN addgroup --system appgroup && \
    adduser --system --ingroup appgroup appuser && \
    chown -R appuser:appgroup /app

USER appuser

EXPOSE 8000

CMD ["daphne", "-b", "0.0.0.0", "-p", "8000", "vfmSuite.asgi:application"]