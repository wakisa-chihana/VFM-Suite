#!/bin/sh
set -eu

DOMAIN="vfmsuite.mw.vft24.org"
SRC="/etc/letsencrypt/live/${DOMAIN}"
DEST="/etc/ssl/vfm-suite"
NGINX_CONTAINER="vfm-suite-nginx"

mkdir -p "${DEST}"

# IMPORTANT: use cp (overwrite in place), never mv or ln.
# nginx mounts these as single-file bind mounts, which follow the
# inode. replacing the file would leave nginx on the old cert.
cp "${SRC}/fullchain.pem" "${DEST}/fullchain.pem"
cp "${SRC}/privkey.pem" "${DEST}/privkey.pem"

chmod 644 "${DEST}/fullchain.pem"
chmod 600 "${DEST}/privkey.pem"

# verify the copy before touching nginx
cmp -s "${SRC}/fullchain.pem" "${DEST}/fullchain.pem" || { echo "ERROR: fullchain copy mismatch" >&2; exit 1; }
cmp -s "${SRC}/privkey.pem" "${DEST}/privkey.pem" || { echo "ERROR: privkey copy mismatch" >&2; exit 1; }

if ! command -v docker >/dev/null 2>&1; then
    echo "ERROR: docker cli not available, cannot reload nginx" >&2
    exit 1
fi

if docker inspect --format '{{.State.Running}}' "${NGINX_CONTAINER}" 2>/dev/null | grep -qx "true"; then
    docker exec "${NGINX_CONTAINER}" nginx -t
    docker exec "${NGINX_CONTAINER}" nginx -s reload
    echo "$(date): cert copied and nginx reloaded for ${DOMAIN}"
    echo "new cert: $(openssl x509 -in "${DEST}/fullchain.pem" -noout -serial -enddate | tr '\n' ' ')"
else
    echo "ERROR: ${NGINX_CONTAINER} is not running, cert copied but NOT reloaded" >&2
    exit 1
fi