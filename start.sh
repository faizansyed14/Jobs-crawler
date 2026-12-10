#!/bin/sh
# Start (or update) the Job Scraper stack. Safe to run any time, as often as you like.
#
#   ./start.sh              build if needed and start everything
#   ./start.sh --no-build   start without rebuilding the images
#
# It never deletes anything. Your database, exports and cookies live in Docker
# volumes that this script does not touch.
# On the Ubuntu server it uses sudo automatically if your user can't run docker.
set -eu
cd "$(dirname "$0")"

BUILD="--build"
for arg in "$@"; do
  case "$arg" in
    --no-build) BUILD="" ;;
    *) echo "Unknown option: $arg  (only --no-build is supported)" >&2; exit 1 ;;
  esac
done

# ── docker / sudo ───────────────────────────────────────────────────────────
command -v docker >/dev/null 2>&1 || { echo "Docker is not installed (see DEPLOY.md, step 2)." >&2; exit 1; }
if docker info >/dev/null 2>&1; then
  DC="docker compose"
elif sudo -n true 2>/dev/null || [ -t 0 ]; then
  DC="sudo docker compose"
else
  echo "Cannot talk to Docker. Is it running? Try:  sudo ./start.sh" >&2; exit 1
fi
$DC version >/dev/null 2>&1 || { echo "Docker Compose plugin missing (see DEPLOY.md, step 2)." >&2; exit 1; }

# ── configuration checks (values from the environment win over .env) ────────
[ -f .env ] || { echo ".env not found. Create it first:  cp .env.docker.example .env && chmod 600 .env" >&2; exit 1; }
get() {
  eval "v=\${$1:-}"
  [ -n "$v" ] || v=$(grep -E "^$1=" .env | tail -n1 | cut -d= -f2- | tr -d '\r"')
  printf '%s' "$v"
}
missing=""
for key in UI_USERNAME UI_PASSWORD POSTGRES_PASSWORD WEB_BIND_IP; do
  [ -n "$(get $key)" ] || missing="$missing $key"
done
[ -z "$missing" ] || { echo "Set these in .env first:$missing" >&2; exit 1; }

if [ ! -s deploy/certs/server.crt ] || [ ! -s deploy/certs/server.key ]; then
  echo "HTTPS certificate missing. Create it first:  sudo sh ./deploy/make-cert.sh" >&2
  exit 1
fi

# ── start ───────────────────────────────────────────────────────────────────
echo "Starting Job Scraper…"
$DC up -d $BUILD --remove-orphans

echo "Waiting for the services to become healthy…"
i=0
while [ "$i" -lt 60 ]; do
  state=$($DC ps --format '{{.Service}}:{{.State}}:{{.Health}}' 2>/dev/null || true)
  if echo "$state" | grep -q '^db:running:healthy' \
     && echo "$state" | grep -q '^api:running:healthy' \
     && echo "$state" | grep -q '^worker:running' \
     && echo "$state" | grep -q '^web:running'; then
    port=$(get WEB_PORT); port=${port:-443}
    url="https://$(get WEB_BIND_IP)"
    [ "$port" = "443" ] || url="$url:$port"
    echo
    $DC ps
    echo
    echo "Ready.  Open:  $url"
    echo "Login:  $(get UI_USERNAME)  (password is UI_PASSWORD in .env)"
    exit 0
  fi
  i=$((i + 1)); sleep 3
done

echo >&2
echo "Not everything became healthy within 3 minutes. Current state:" >&2
$DC ps >&2
echo "Look at the logs:  $DC logs --tail 50 api worker web" >&2
exit 1
