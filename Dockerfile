FROM python:3.12-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    DEBIAN_FRONTEND=noninteractive \
    PYTHONPATH=/app

WORKDIR /app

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

FROM base AS deps
COPY requirements.txt .
RUN python -m pip install --upgrade pip setuptools wheel && \
    pip install --no-cache-dir -r requirements.txt

FROM base AS runtime
COPY --from=deps /usr/local /usr/local

COPY manage.py .
COPY requirements.txt .
COPY userManagement ./userManagement
COPY vfmBatchProcessing ./vfmBatchProcessing
COPY vfmDigitalSystem ./vfmDigitalSystem
COPY vfmSuite ./vfmSuite
COPY templates ./templates
COPY theme ./theme
COPY static ./static
COPY collected_static ./collected_static

RUN mkdir -p \
    /app/staticfiles \
    /app/collected_static \
    /app/media \
    /app/runtime/celerybeat && \
    addgroup --system appgroup && \
    adduser --system --ingroup appgroup appuser && \
    chown -R appuser:appgroup /app

USER appuser

EXPOSE 8000

CMD ["daphne", "-b", "0.0.0.0", "-p", "8000", "vfmSuite.asgi:application"]

