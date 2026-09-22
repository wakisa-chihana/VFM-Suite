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
# FIX: previously this block silently did nothing if the `docker`
# CLI wasn't available in this container (command not found inside
# the `if` condition just evaluates false, so `set -e` doesn't
# catch it) — the script would fall through to the final success
# echo below even though nginx was never reloaded. It now fails
# loudly instead, so a missing docker CLI shows up as a failed
# renewal hook rather than a false "success" in the logs.
# ----------------------------------------------------------------

if ! command -v docker >/dev/null 2>&1; then
    echo "ERROR: docker CLI not available in this container — cannot reload nginx" >&2
    exit 1
fi

if docker compose -f /opt/systems/vfm-suite/docker-compose.yml ps --status running nginx >/dev/null 2>&1; then
    cd /opt/systems/vfm-suite
    docker compose exec -T nginx nginx -t
    docker compose exec -T nginx nginx -s reload
else
    echo "WARNING: nginx container is not running — certificate copied but not reloaded" >&2
fi

echo "$(date): Certificate renewed/copied and Nginx reloaded for ${DOMAIN}"