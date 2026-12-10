# Secure deployment: Ubuntu 22.04 staging server behind FortiGate VPN

The goal is for this app to add **no** new way into the server or the network
it shares with production. When you finish:

| Exposure | State |
|---|---|
| Web UI | HTTPS with a login, on **one** server IP and port, reachable **only from the VPN pool** |
| API (8000), Postgres (5432) | Not published. They exist only inside Docker networks. |
| Database | On an internal Docker network: no internet and no LAN access |
| Crawler (Chrome on outside sites) | Internet only. **Blocked from your LAN and production servers** and from the host itself. |
| Containers | Non-root, all Linux capabilities dropped, no privilege escalation, memory and CPU limited, logs rotated |

> **Docker and firewalls:** when Docker publishes a port, it inserts its own
> iptables rules ahead of UFW. A published port is reachable **even if
> `ufw deny` says otherwise**. This setup handles that in three ways: the UI
> port is bound to a single IP (never `0.0.0.0`), only one port is published,
> and `deploy/firewall/` adds rules to `DOCKER-USER`, the chain Docker
> reserves for your own rules.

---

## The server

- **Publish one port only: 443 (HTTPS).** SSH (22) and RDP (3389, if used)
  are host services, not part of this app. Limit them to the VPN on the
  firewall and keep the server patched.
- Open the app at `https://<WEB_BIND_IP>`, from a VPN laptop's browser, or from
  the server's own browser over RDP.
- **Browsing from the server itself over RDP:** add `<WEB_BIND_IP>/32` to
  `ALLOWED_SUBNETS`. Add your VPN pool too, so laptops can connect. If a VPN
  laptop gets a timeout, the firewall may be translating VPN traffic (NAT):
  check `echo $SSH_CLIENT` over SSH and add the address it shows as a `/32`.
- **Vulnerability scanner accounts:** don't change or remove them. A scan will
  see the sign-in page (the API answers 401 without a session) and the
  self-signed certificate. That is expected. For a clean report, use a
  certificate from your company CA (see step 5). The scanner can only reach
  the UI if its IP is in `ALLOWED_SUBNETS`.
- Install with your admin account and `sudo`. Don't add it to the `docker`
  group.
- Check that the Docker ranges in this guide (172.30.x.x) don't overlap the
  server's network (see step 0).

## Optional: test the whole stack on a Windows laptop first

With Docker Desktop running (PowerShell, in the project folder). This uses a
throw-away certificate and 127.0.0.1 and does not touch the real `.env` values:

```powershell
$env:WEB_BIND_IP="127.0.0.1"; $env:WEB_PORT="8443"
openssl req -x509 -newkey rsa:2048 -sha256 -days 30 -nodes -keyout deploy/certs/server.key -out deploy/certs/server.crt -subj "/CN=localhost" -addext "subjectAltName=IP:127.0.0.1"
$env:CORS_ORIGINS="https://127.0.0.1:8443"
docker compose up -d --build
# open https://127.0.0.1:8443 (accept the certificate warning, sign in with UI_USERNAME / UI_PASSWORD)
docker compose down -v        # remove the test containers AND test data
Remove-Item deploy/certs/server.*   # never copy this test certificate to the server
```

## 0. Before you start: get these four facts

Run on the server, while connected over VPN and SSH:

```bash
ip -4 addr show            # → the server's LAN IP (WEB_BIND_IP), e.g. 10.20.5.40
echo $SSH_CLIENT           # → first field = the IP your VPN session arrives from
ip route                   # → every network the server can reach
```

1. **WEB_BIND_IP**: the server's LAN IP that you open in the browser.
2. **ALLOWED_SUBNETS**: the FortiGate VPN client pool, for example `10.212.134.0/24`.
   The FortiGate default SSL-VPN pool is `10.212.134.200–210`. Confirm the
   real pool with your network admin. If `$SSH_CLIENT` shows a FortiGate
   interface IP instead of a pool IP, the FortiGate is NATing VPN traffic. In
   that case use that IP as a `/32`, and leave filtering by user group to the
   FortiGate.
3. **A free private range for Docker**: Docker's default networks
   (172.17–172.31.x.x, 192.168.x.x) **must not overlap** your LAN, the VPN pool,
   or any route in `ip route`. An overlap silently breaks routing to those
   hosts, and if the overlap is with the VPN pool, it can drop your own
   session. This guide uses `172.30.0.0/16`. If that range appears anywhere in
   your network, choose another unused /16 and change it in the four places
   marked ⚠.
4. **IT approval for outbound crawling.** The crawler leaves through your
   company's internet IP, the same one production uses. If a job site blocks
   that IP, only that site is affected, but your network team should know. If
   they prefer, they can give the staging server its own egress IP or VLAN on
   the FortiGate.

---

## 1. Prepare the host

```bash
sudo apt update && sudo apt full-upgrade -y
sudo apt install -y unattended-upgrades git openssl
sudo dpkg-reconfigure -plow unattended-upgrades     # automatic security patches
```

## 2. Install Docker Engine (official repo, not snap)

```bash
# remove distro / snap versions if present
sudo snap remove docker 2>/dev/null; sudo apt remove -y docker.io docker-compose podman-docker 2>/dev/null

sudo apt install -y ca-certificates curl
sudo install -m 0755 -d /etc/apt/keyrings
sudo curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
sudo chmod a+r /etc/apt/keyrings/docker.asc
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] \
https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo "$VERSION_CODENAME") stable" \
 | sudo tee /etc/apt/sources.list.d/docker.list >/dev/null
sudo apt update
sudo apt install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
```

Daemon hardening. ⚠ This uses 172.30.0.0/16, so change it if that range is in use:

```bash
sudo tee /etc/docker/daemon.json >/dev/null <<'JSON'
{
  "bip": "172.30.0.1/24",
  "default-address-pools": [{ "base": "172.30.128.0/17", "size": 24 }],
  "live-restore": true,
  "userland-proxy": false,
  "no-new-privileges": true,
  "log-driver": "json-file",
  "log-opts": { "max-size": "20m", "max-file": "5" }
}
JSON
sudo systemctl restart docker
```

- **Don't add your user to the `docker` group.** Members of that group are
  effectively root on the host. Run Docker commands with `sudo`.
- **Never expose the Docker API on TCP** (port 2375/2376). The default Unix
  socket is correct.

## 3. Host firewall (UFW): check first, usually skip

Your network team may already have configured this server. **Look before changing anything:**

```bash
sudo ufw status verbose
```

- **UFW inactive or already set up by your team: do nothing here.** Skip to step 4.
  This app doesn't need UFW. Its own rules are in step 6.
- Only add UFW rules if you decide the host needs them, and then allow **every**
  service people already use. Enabling UFW with "deny incoming" blocks anything not listed:

```bash
sudo ufw allow from <VPN_POOL_CIDR> to any port 22 proto tcp comment 'SSH from VPN'
sudo ufw allow from <VPN_POOL_CIDR> to any port 3389 proto tcp comment 'RDP from VPN'
sudo ufw allow from <SCANNER_IP> to any port 22 proto tcp comment 'Vulnerability scanner'
# allow SSH BEFORE enabling, or you lock yourself out
sudo ufw default deny incoming
sudo ufw default allow outgoing
sudo ufw enable
```

Don't skip the RDP and scanner lines: RDP (3389) would stop working, and
credentialed vulnerability scans would fail. UFW doesn't control
the Docker-published port 443 anyway (see the note at the top).

## 4. Get the code onto the server

```bash
sudo mkdir -p /opt/job-scraper && sudo chown "$USER": /opt/job-scraper
git clone <your-repo-url> /opt/job-scraper      # or copy it with scp / WinSCP
cd /opt/job-scraper
cp .env.docker.example .env
chmod 600 .env
openssl rand -hex 32          # paste as POSTGRES_PASSWORD
nano .env                     # fill UI_USERNAME, UI_PASSWORD (the only UI login),
                              # POSTGRES_PASSWORD, WEB_BIND_IP, ALLOWED_SUBNETS,
                              # CORS_ORIGINS=https://<WEB_BIND_IP>
                              # ⚠ FRONTEND_SUBNET / EGRESS_SUBNET inside your free range
```

Only the root `.env` holds settings and secrets. Never commit it; `.gitignore`
and the `.dockerignore` files keep it out of git and out of the images.

## 5. TLS certificate and UI login

```bash
sudo sh ./deploy/make-cert.sh          # self-signed, for WEB_BIND_IP
```

The UI login comes **only** from `UI_USERNAME` / `UI_PASSWORD` in `.env`.
There is exactly one account, and the app's sign-in page is the only way in.
The API checks it on every request; if either value is missing, or the
password is shorter than 10 characters, nobody can sign in.

If your company has an internal certificate authority, put its
`server.crt`/`server.key` in `deploy/certs/` instead. Browsers then won't
show a certificate warning.

## 6. Docker-aware firewall

```bash
sudo sh ./deploy/firewall/install.sh
sudo iptables -L JOBSCRAPER -n -v       # review the rules
```

It installs a systemd unit that re-applies the rules after every reboot or
Docker restart. The rules:

1. Only `ALLOWED_SUBNETS` may reach `WEB_BIND_IP:WEB_PORT`.
2. The web and API containers can't start any outbound connection.
3. The crawler can reach the internet, but **not** 10/8, 172.16/12,
   192.168/16, 100.64/10 or 169.254/16. That covers your LAN, production
   servers and cloud metadata.
4. Containers can't connect to the host itself (SSH and other services).

## 7. Start

```bash
chmod +x start.sh stop.sh
./start.sh                      # builds, starts, waits until everything is healthy
```

Open `https://<WEB_BIND_IP>` from a VPN-connected laptop. Accept the
certificate warning once (self-signed), then sign in. Go to **Operations**,
click **New full crawl** for the first run, and turn **Scheduled crawl** on
once it has finished.

## 8. Verify nothing extra is exposed

```bash
# Only one DNAT rule, for WEB_BIND_IP:443. Nothing for 5432 or 8000.
sudo iptables -t nat -L DOCKER -n | grep DNAT

# Host listeners (expect sshd, and nothing from this app)
sudo ss -tlnp

# The crawler can't reach your LAN (should time out). Use a real LAN IP, e.g. a prod server:
sudo docker compose exec worker python -c "import socket;s=socket.socket();s.settimeout(4);s.connect(('<LAN_IP>',22))"

# …but it can reach the internet (a status code, even 403, is fine):
sudo docker compose exec worker python -c "import urllib.request as u;print(u.urlopen('https://www.naukrigulf.com',timeout=15).status)"
```

From a VPN laptop, `curl -k https://<WEB_BIND_IP>/api/jobs` → `401` with
`Sign in required`. That shows the login is enforced.

From a machine **not** in `ALLOWED_SUBNETS`, the same command should time out.

## 9. FortiGate (ask your network admin)

Defense in depth: the server already filters, and the FortiGate should too.

- VPN → staging policy: allow only **TCP 443** (UI) and **TCP 22** (SSH) to
  this server, only for the VPN user group that needs it.
- No VIP / port-forward from the internet to this server.
- The staging server should not be able to start connections to production
  servers. Each app already enforces this inside Docker, and a FortiGate rule
  between the staging and prod segments covers anything else on the host.

## 10. Day-to-day operations

```bash
cd /opt/job-scraper
sudo docker compose logs -f worker              # watch crawling
sudo docker compose restart worker
./start.sh                                      # after copying in new code
./stop.sh                                       # stop; data is always kept
sudo docker image prune -f                      # clean old images
```

**Nightly database backup** (keeps 14 days):

```bash
sudo mkdir -p /var/backups/job-scraper && sudo chmod 700 /var/backups/job-scraper
sudo tee /etc/cron.d/job-scraper-backup >/dev/null <<'CRON'
30 2 * * * root cd /opt/job-scraper && docker compose exec -T db sh -c 'pg_dump -U "$POSTGRES_USER" "$POSTGRES_DB"' | gzip > /var/backups/job-scraper/db-$(date +\%F).sql.gz && find /var/backups/job-scraper -name 'db-*.sql.gz' -mtime +14 -delete
CRON
```

**Database GUI (pgAdmin / DBeaver):** don't publish 5432. Use
`sudo docker compose exec db psql -U jobscraper gulf_crawler`. If you need a
GUI, temporarily add `ports: ["127.0.0.1:5432:5432"]` to `db` and connect
through an SSH tunnel (`ssh -L 5432:127.0.0.1:5432 you@server`).

**Change the UI username or password:** edit `UI_USERNAME` / `UI_PASSWORD` in `.env`,
then `./start.sh`. Everyone is signed out and the old login stops working immediately.
Five wrong passwords from one address lock that address out for 15 minutes
(`LOGIN_MAX_FAILURES`, `LOGIN_WINDOW_MINUTES`); sessions last 12 hours (`SESSION_HOURS`).

## Resource limits

The server has 384 GB of RAM, but each container is still capped, so a
runaway Chrome or query can't affect anything else on the host: db 8 GB,
worker 8 GB, api 4 GB, web 512 MB, at most 4 CPUs each. Raise them in
`docker-compose.yml` if you need to.
