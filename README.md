# Gulf Jobs: multi-portal Gulf job crawler

Collects jobs from Naukrigulf, GulfTalent and Bayt for the six GCC countries,
tags each one ICT or Non-ICT, and shows them in a web UI with search, exports
and analytics. Runs in Docker with Postgres, on a laptop and on the server.

```
crawler-portals/
├── backend/            Python crawler + FastAPI (api and worker images)
│   ├── api/            REST API and sign-in
│   ├── browsers/       Chrome fallbacks for Bayt (nodriver, seleniumbase, camoufox)
│   ├── config/         settings, portals, locations
│   ├── core/           dates, ICT tagging, rate limits, scheduler, worker
│   ├── database/       SQLAlchemy models, repository, analytics
│   ├── extractors/     one per portal
│   ├── tests/          pytest suite
│   ├── orchestrator.py
│   └── main.py         CLI (serve, crawl, crawl-all)
├── frontend/           React + Vite UI, served by nginx over HTTPS
├── deploy/             certificate script and firewall rules for the server
├── docker-compose.yml
├── start.sh / stop.sh  start or stop everything (data is always kept)
├── .env.docker.example template for .env (the only settings and secrets file)
└── DEPLOY.md           full server guide
```

## Run it

Server: follow [DEPLOY.md](DEPLOY.md), then `./start.sh`.

On a Windows laptop with Docker Desktop (Git Bash), using a throw-away
certificate for 127.0.0.1:

```bash
cp .env.docker.example .env        # fill in UI_USERNAME, UI_PASSWORD, POSTGRES_PASSWORD
MSYS_NO_PATHCONV=1 openssl req -x509 -newkey rsa:2048 -sha256 -days 30 -nodes \
  -keyout deploy/certs/server.key -out deploy/certs/server.crt \
  -subj "/CN=localhost" -addext "subjectAltName=IP:127.0.0.1,DNS:localhost"
WEB_BIND_IP=127.0.0.1 WEB_PORT=8443 CORS_ORIGINS=https://127.0.0.1:8443 ./start.sh
```

Open https://127.0.0.1:8443 and sign in. `./stop.sh` stops everything; the
database stays in its Docker volume.

## Commands

```bash
docker compose ps                         # status (add sudo on the server)
docker compose logs -f worker             # watch the crawler
docker compose exec worker python main.py crawl-all     # queue one full sweep now

# A single crawl, inside the worker:
docker compose exec worker python main.py crawl --portal naukrigulf --locations uae,qatar
docker compose exec worker python main.py crawl --portal gulftalent --locations gulf
docker compose exec worker python main.py crawl --portal bayt --locations dubai --industry software

# Database backup / restore
docker compose exec db sh -c 'pg_dump -U "$POSTGRES_USER" "$POSTGRES_DB"' > backup.sql
docker compose exec -T db sh -c 'psql -U "$POSTGRES_USER" "$POSTGRES_DB"' < backup.sql
```

Never run `docker compose down -v`: `-v` deletes the database volume.

## Tests

The tests run on the laptop and use small temporary SQLite databases, so they
need neither Docker nor Postgres:

```bash
cd backend
python -m venv .venv && .venv/Scripts/activate      # once
pip install -r requirements.txt                    # once
python -m pytest -q
```

## How each portal is read

| Portal | Source | Unit | Per request | Stops when |
|---|---|---|---|---|
| Naukrigulf | JSON `/spapi/jobapi/search`, newest first | one Gulf country (uae, saudi-arabia, qatar, kuwait, bahrain, oman) | 50 jobs (API max) | end of feed, or a run of already-stored jobs |
| GulfTalent | JSON `/api/jobs/search` | one feed for the whole Gulf | 500 jobs | end of feed (not sorted by date, so it is always read to the end) |
| Bayt | HTML pages in Chrome | one city x one category | 30 jobs | last page, or a run of already-stored jobs |

The feeds return **every** category, so nothing is missed by industry filters.
Each job gets:

- `country`: one of the six Gulf countries. Jobs outside the Gulf are dropped.
- `sector`: `ict` (software, cyber security, cloud, data/AI, networks, IT
  support, telecom...) or `non_ict` (hospitality, cleaning, sales, construction...).
  The tag comes from the job title (`core/sector.py`). GulfTalent's job category
  and Naukrigulf's skills are used when the title is vague. Rows stored before
  this change are tagged automatically when the worker starts.

Other notes:

- Dedup: unique `(source_portal, job_id)` plus a content fingerprint.
- Polite delays (one request at a time) and a robots.txt allowlist.
- Naukrigulf's API cannot page past offset 45,000 per country. The UAE has about
  19k jobs, so this does not matter today.

## How it runs (Docker + Postgres)

| Service  | What it does                                                        |
|----------|---------------------------------------------------------------------|
| `db`     | Postgres 16, data in the `pgdata` volume                            |
| `api`    | FastAPI, `API_WORKERS` processes, stateless (can be scaled)         |
| `worker` | Crawler + daily scheduler, Chromium on a virtual display            |
| `web`    | nginx (non-root): HTTPS, React UI, `/api` proxy, sign-in rate limit |

The API never crawls. It puts crawl requests in a Postgres queue (`crawl_commands`),
and the worker runs them one at a time. Live progress, cancel requests and the
schedule are shared through Postgres (`runtime_kv`), so any number of API
processes show the same status. Only one worker crawls: it holds a Postgres
advisory lock. A second worker waits on standby and takes over if the first dies.

Sign-in: the only login is `UI_USERNAME` / `UI_PASSWORD` in `.env`. Sessions last
12 hours; 5 wrong passwords from one address lock it out for 15 minutes.

## When a portal blocks the crawler (CAPTCHA / Cloudflare)

The crawl never hangs and always moves on:

1. **Each browser load has a time limit** (`BROWSER_FETCH_TIMEOUT_SECONDS`, 90s).
   A CAPTCHA page that never clears counts as a failed page.
2. **A page that keeps failing ends the unit**: after `MAX_CONSECUTIVE_FAILURES`
   failures the city/industry unit is skipped and the next one starts.
3. **Each unit has a time limit** (`UNIT_MAX_MINUTES`, 45; a Naukrigulf country
   feed gets 150 min and the GulfTalent feed 90 min, so a full first read can finish).
4. **Per-portal circuit breaker**: after `PORTAL_FAILURE_THRESHOLD` (3) failed units in
   a row, that portal is paused for `PORTAL_COOLDOWN_MINUTES` (30) while the other
   portals keep crawling, then it is retried. After `PORTAL_MAX_TRIPS` (2) pauses,
   its remaining units are skipped for this run, which finishes as `partial`.
5. **Jobs are committed one by one**, so a crash or restart never loses what was
   already collected.

## Exports (lakhs of rows)

Inventory → **Export Excel** / **Export CSV** starts a background export of *all*
matching jobs (no row cap) with a progress bar, then the download starts
automatically. Rows are streamed from the database, so memory stays flat
(about 9 MB for 3 lakh rows; xlsx about 30s, CSV about 12s). Excel files have one
sheet per city and continue on a new sheet past Excel's 1,048,576-row limit.
Files are deleted after `EXPORT_RETENTION_HOURS`.

API: `POST /exports` → `GET /exports/{id}` → `GET /exports/{id}/download`;
`GET /jobs/export.csv` streams CSV directly (for scripts).

## Scheduled crawl

UI: **Operations → Scheduled crawl**. Turn it on and set the time (default 08:00).
On the chosen weekdays (default Mon/Wed/Fri) it crawls every portal, uncapped:
the six Naukrigulf country feeds, the GulfTalent feed and every Bayt city x
category. Naukrigulf and Bayt units stop once they reach a run of already-stored
jobs, so a scheduled run mostly fetches only what is new.

- Runs in the crawler worker (the `worker` service).
- The on/off setting and the time are stored in the database, so they survive restarts.
- The start time gets a random 0 to 15 min offset each day, so it doesn't start at the
  same second every morning.
- If the server was down or another crawl was running at the planned time, the
  sweep still starts later that day, up to `SCHEDULE_CATCHUP_HOURS` (default 6) after.
- `SCHEDULE_TIMEZONE=Asia/Dubai` pins the time zone; empty = server local time.
- API: `GET/PUT /schedule`, `POST /schedule/run-now`.
- `docker compose exec worker python main.py crawl-all` queues one full sweep.
