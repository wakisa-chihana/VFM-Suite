#!/bin/sh

# ============================================================
# CERTBOT DEPLOY HOOK
#
# Runs automatically after every successful issuance/renewal.
# Copies the current Let's Encrypt certificate and private key
# into /etc/ssl/vfm-suite/.
# ============================================================

set -e

DOMAIN="vfmsuite.mw.vft24.org"

SRC="/etc/letsencrypt/live/${DOMAIN}"
DEST="/etc/ssl/vfm-suite"

mkdir -p "${DEST}"

cp "${SRC}/fullchain.pem" "${DEST}/fullchain.pem"
cp "${SRC}/privkey.pem" "${DEST}/privkey.pem"

chmod 644 "${DEST}/fullchain.pem"
chmod 600 "${DEST}/privkey.pem"

echo "$(date): Copied renewed certificate for ${DOMAIN} to ${DEST}"