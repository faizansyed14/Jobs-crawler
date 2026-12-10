#!/bin/sh
# Installs the Docker-aware firewall for Job Scraper and re-applies it on every
# boot / Docker restart. Run from the project folder:  sudo ./deploy/firewall/install.sh
set -eu
cd "$(dirname "$0")/../.."
[ "$(id -u)" -eq 0 ] || { echo "Run with sudo"; exit 1; }
[ -f .env ] || { echo ".env not found (copy .env.docker.example to .env first)"; exit 1; }

get() { grep -E "^$1=" .env | tail -n1 | cut -d= -f2- | tr -d '"' ; }
WEB_BIND_IP=$(get WEB_BIND_IP)
WEB_PORT=$(get WEB_PORT); WEB_PORT=${WEB_PORT:-443}
ALLOWED_SUBNETS=$(get ALLOWED_SUBNETS)
FRONTEND_SUBNET=$(get FRONTEND_SUBNET); FRONTEND_SUBNET=${FRONTEND_SUBNET:-172.30.10.0/24}
EGRESS_SUBNET=$(get EGRESS_SUBNET); EGRESS_SUBNET=${EGRESS_SUBNET:-172.30.20.0/24}

[ -n "$WEB_BIND_IP" ] || { echo "Set WEB_BIND_IP in .env"; exit 1; }
[ -n "$ALLOWED_SUBNETS" ] || { echo "Set ALLOWED_SUBNETS in .env"; exit 1; }
case "$WEB_BIND_IP" in 0.0.0.0|"*") echo "WEB_BIND_IP must be a specific IP, not $WEB_BIND_IP"; exit 1;; esac

mkdir -p /etc/job-scraper
cat > /etc/job-scraper/firewall.env <<CONF
WEB_BIND_IP="$WEB_BIND_IP"
WEB_PORT="$WEB_PORT"
ALLOWED_SUBNETS="$(echo "$ALLOWED_SUBNETS" | tr ',' ' ')"
FRONTEND_SUBNET="$FRONTEND_SUBNET"
EGRESS_SUBNET="$EGRESS_SUBNET"
CONF
chmod 600 /etc/job-scraper/firewall.env

install -m 755 deploy/firewall/rules.sh /usr/local/sbin/job-scraper-firewall.sh
install -m 644 deploy/firewall/job-scraper-firewall.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now job-scraper-firewall.service
systemctl restart job-scraper-firewall.service
echo "Installed. Check with: sudo iptables -L JOBSCRAPER -n -v"
