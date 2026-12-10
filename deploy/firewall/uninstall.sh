#!/bin/sh
# Removes ONLY the Job Scraper firewall rules. Everything else on the server
# (UFW, other iptables rules, Docker's own rules) is left exactly as it was.
# Usage:  sudo sh ./deploy/firewall/uninstall.sh
set -eu
[ "$(id -u)" -eq 0 ] || { echo "Run with sudo"; exit 1; }
systemctl disable --now job-scraper-firewall.service 2>/dev/null || true
for pair in "DOCKER-USER JOBSCRAPER" "INPUT JOBSCRAPER-IN"; do
  set -- $pair
  while iptables -C "$1" -j "$2" 2>/dev/null; do iptables -D "$1" -j "$2"; done
  iptables -F "$2" 2>/dev/null || true
  iptables -X "$2" 2>/dev/null || true
done
rm -f /etc/systemd/system/job-scraper-firewall.service /usr/local/sbin/job-scraper-firewall.sh
rm -rf /etc/job-scraper
systemctl daemon-reload
echo "Job Scraper firewall rules removed."
