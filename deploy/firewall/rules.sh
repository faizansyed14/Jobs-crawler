#!/bin/sh
# Job Scraper — Docker-aware firewall rules (idempotent; safe to re-run).
#
# Why: Docker publishes ports with its own iptables rules that UFW never sees,
# so `ufw deny` does NOT protect a published container port. Docker leaves one
# chain for admins, DOCKER-USER, evaluated before its own rules. We hook a
# dedicated chain into it (and into INPUT for container→host traffic).
#
# Values come from /etc/job-scraper/firewall.env (written by install.sh).
set -eu
. /etc/job-scraper/firewall.env

IPT=iptables

# Wait for Docker to create DOCKER-USER (boot ordering)
for _ in $(seq 1 30); do
  $IPT -n -L DOCKER-USER >/dev/null 2>&1 && break
  sleep 2
done

# ── forwarded traffic (to/from containers) ────────────────────────────────
$IPT -N JOBSCRAPER 2>/dev/null || $IPT -F JOBSCRAPER
$IPT -C DOCKER-USER -j JOBSCRAPER 2>/dev/null || $IPT -I DOCKER-USER 1 -j JOBSCRAPER

# Replies to connections that were already allowed
$IPT -A JOBSCRAPER -m conntrack --ctstate ESTABLISHED,RELATED -j RETURN

# 1) Web UI: only the allowed subnets (your VPN users) may connect
for net in $ALLOWED_SUBNETS; do
  $IPT -A JOBSCRAPER -p tcp -s "$net" \
    -m conntrack --ctorigdst "$WEB_BIND_IP" --ctorigdstport "$WEB_PORT" -j RETURN
done
$IPT -A JOBSCRAPER -p tcp \
  -m conntrack --ctorigdst "$WEB_BIND_IP" --ctorigdstport "$WEB_PORT" -j DROP

# 2) web + api never start outbound connections (except to each other)
$IPT -A JOBSCRAPER -s "$FRONTEND_SUBNET" ! -d "$FRONTEND_SUBNET" \
  -m conntrack --ctstate NEW -j DROP

# 3) Crawler (Chrome on untrusted sites) may reach the INTERNET only —
#    never your LAN / production servers / cloud metadata.
for net in 10.0.0.0/8 172.16.0.0/12 192.168.0.0/16 100.64.0.0/10 169.254.0.0/16; do
  $IPT -A JOBSCRAPER -s "$EGRESS_SUBNET" -d "$net" -j DROP
done

$IPT -A JOBSCRAPER -j RETURN

# ── container → this host (SSH, other services on the server) ─────────────
$IPT -N JOBSCRAPER-IN 2>/dev/null || $IPT -F JOBSCRAPER-IN
$IPT -C INPUT -j JOBSCRAPER-IN 2>/dev/null || $IPT -I INPUT 1 -j JOBSCRAPER-IN
$IPT -A JOBSCRAPER-IN -m conntrack --ctstate ESTABLISHED,RELATED -j RETURN
$IPT -A JOBSCRAPER-IN -s "$EGRESS_SUBNET" -j DROP
$IPT -A JOBSCRAPER-IN -s "$FRONTEND_SUBNET" -j DROP
$IPT -A JOBSCRAPER-IN -j RETURN

echo "job-scraper firewall rules applied (UI: $WEB_BIND_IP:$WEB_PORT from $ALLOWED_SUBNETS)"
