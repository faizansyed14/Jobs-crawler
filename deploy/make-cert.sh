#!/bin/sh
# Self-signed TLS certificate for the web UI (valid 2 years).
# Usage (from the project folder):  sudo ./deploy/make-cert.sh
# If your company has an internal CA, put its server.crt/server.key in
# deploy/certs/ instead (same names) — browsers then won't show a warning.
set -eu
cd "$(dirname "$0")"
IP=$(grep -E '^WEB_BIND_IP=' ../.env | cut -d= -f2- | tr -d '"')
[ -n "$IP" ] || { echo "Set WEB_BIND_IP in .env first"; exit 1; }
HOST=$(hostname -f 2>/dev/null || hostname)
mkdir -p certs
openssl req -x509 -newkey rsa:3072 -sha256 -days 730 -nodes \
  -keyout certs/server.key -out certs/server.crt \
  -subj "/CN=$HOST" \
  -addext "subjectAltName=IP:$IP,DNS:$HOST"
# nginx in the container runs as uid 101 and must read the key; nobody else may.
chown 101:101 certs/server.key certs/server.crt
chmod 400 certs/server.key
chmod 444 certs/server.crt
echo "Certificate created for $HOST / $IP"
