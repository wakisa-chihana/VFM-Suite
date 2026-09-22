#!/bin/sh

set -e

DOMAIN="vfmsuite.mw.vft24.org"
SRC="/etc/letsencrypt/live/${DOMAIN}"
DEST="/etc/ssl/vfm-suite"

mkdir -p "${DEST}"

cp "${SRC}/fullchain.pem" "${DEST}/fullchain.pem"
cp "${SRC}/privkey.pem" "${DEST}/privkey.pem"

chmod 644 "${DEST}/fullchain.pem"
chmod 600 "${DEST}/privkey.pem"

# ----------------------------------------------------------------
# Reload the running Nginx container so it immediately uses the
# newly renewed certificate.
#
# FIX 1: previously this block silently did nothing if the `docker`
# CLI wasn't available in this container — it now fails loudly
# instead (see the command -v check below).
#
# FIX 2: previously this used `docker compose -f
# /opt/systems/vfm-suite/docker-compose.yml ps ...`, but that file
# is NOT mounted into this container, so the command always failed
# to find it, the running-check always evaluated false, and the
# script fell through to a misleading "not running" warning even
# though nginx was actually up. This now talks to the nginx
# container directly by its fixed container_name via the Docker
# socket, which needs no compose file at all.
# ----------------------------------------------------------------

NGINX_CONTAINER="vfm-suite-nginx"

if ! command -v docker >/dev/null 2>&1; then
    echo "ERROR: docker CLI not available in this container — cannot reload nginx" >&2
    exit 1
fi

if docker inspect --format '{{.State.Running}}' "${NGINX_CONTAINER}" 2>/dev/null | grep -qx "true"; then
    docker exec "${NGINX_CONTAINER}" nginx -t
    docker exec "${NGINX_CONTAINER}" nginx -s reload
    echo "$(date): Certificate renewed/copied and Nginx reloaded for ${DOMAIN}"
else
    echo "ERROR: ${NGINX_CONTAINER} is not running — certificate copied but NOT reloaded" >&2
    exit 1
fi