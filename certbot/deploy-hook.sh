#!/bin/sh
# ============================================================
# CERTBOT DEPLOY HOOK
#
# Runs automatically after every successful issuance/renewal.
# Copies the fresh cert + key into /opt/systems/vfm-suite/ssl/,
# which is the location the CI/CD deploy workflow validates on
# every deployment and excludes from rsync cleanup.
# ============================================================

set -e

DOMAIN="vfmsuite.mw.vft24.org"
SRC="/etc/letsencrypt/live/${DOMAIN}"
DEST="/opt/systems/vfm-suite/ssl"

cp "${SRC}/fullchain.pem" "${DEST}/fullchain.pem"
cp "${SRC}/privkey.pem" "${DEST}/privkey.pem"

chmod 644 "${DEST}/fullchain.pem"
chmod 600 "${DEST}/privkey.pem"

echo "$(date): Copied renewed certificate for ${DOMAIN} to ${DEST}"
