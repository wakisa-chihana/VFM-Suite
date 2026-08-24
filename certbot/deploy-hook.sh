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

# Reload the running Nginx container so it immediately uses
# the newly renewed certificate.
if docker compose -f /opt/systems/vfm-suite/docker-compose.yml ps --status running nginx >/dev/null 2>&1; then
    cd /opt/systems/vfm-suite
    docker compose exec -T nginx nginx -t
    docker compose exec -T nginx nginx -s reload
fi

echo "$(date): Certificate renewed/copied and Nginx reloaded for ${DOMAIN}"