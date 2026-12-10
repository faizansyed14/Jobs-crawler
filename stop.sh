#!/bin/sh
# Stop the Job Scraper stack.
#
#   ./stop.sh
#
# Containers and networks are removed; ALL DATA IS KEPT. This script never
# deletes Docker volumes (database, exports, cookies, browser profiles) and has
# no option that could. Start again with ./start.sh and everything is as you left it.
#
# A running crawl is cancelled cleanly first (the worker gets up to 60 seconds),
# and every job collected so far is already saved.
set -eu
cd "$(dirname "$0")"

if [ "$#" -gt 0 ]; then
  echo "stop.sh takes no options: it never deletes volumes (refused: $*)." >&2
  exit 1
fi

command -v docker >/dev/null 2>&1 || { echo "Docker is not installed." >&2; exit 1; }
if docker info >/dev/null 2>&1; then
  DC="docker compose"; DOCKER="docker"
elif sudo -n true 2>/dev/null || [ -t 0 ]; then
  DC="sudo docker compose"; DOCKER="sudo docker"
else
  echo "Cannot talk to Docker. Is it running? Try:  sudo ./stop.sh" >&2; exit 1
fi

# docker-compose.yml refuses to load without these; stopping must not need real values.
: "${WEB_BIND_IP:=127.0.0.1}"; : "${POSTGRES_PASSWORD:=unused}"
: "${UI_USERNAME:=unused}";    : "${UI_PASSWORD:=unused-unused}"
export WEB_BIND_IP POSTGRES_PASSWORD UI_USERNAME UI_PASSWORD

echo "Stopping Job Scraper (data is kept)…"
$DC down            # <- deliberately NO -v / --volumes

echo
echo "Stopped. Your data is still stored in these volumes:"
vols=$($DOCKER volume ls --filter label=com.docker.compose.project=job-scraper --format '{{.Name}}')
if [ -n "$vols" ]; then echo "$vols" | sed 's/^/  /'; else echo "  (none found — nothing has been stored yet)"; fi
echo "Start again with:  ./start.sh"
