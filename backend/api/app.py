from __future__ import annotations

import logging
import os
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import text
from starlette.background import BackgroundTask

from api import auth
from config.portals import API_FEED, feed_locations, get_portal_config, list_portals
from config.settings import get_settings
from core import excel_export, export_jobs, gulf, live_status, portal_blocks, scheduler, shared_state
from core import worker as crawl_worker
from database.analytics import JobAnalytics
from database.db import get_engine, init_db, session_scope
from database.filters import JobFilters
from database.repository import JobRepository

logger = logging.getLogger(__name__)
settings = get_settings()

app = FastAPI(
    title="Job Scraper API",
    version="1.0.0",
    description="Multi-portal Gulf job extraction: location + industry selectable",
)

# Sign-in required for everything except /health and /auth/*. Added first, so
# it runs innermost: CORS and gzip still wrap its 401 answers.
app.middleware("http")(auth.require_session)
app.include_router(auth.router)

# Compress JSON (job pages, analytics) - big win on slow links.
app.add_middleware(GZipMiddleware, minimum_size=1024)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class CrawlRequest(BaseModel):
    portal: str = "naukrigulf"
    # Multi-portal Auto Crawl - when 2+ portals, units are round-robin interleaved.
    portals: Optional[list[str]] = None
    locations: list[str] = Field(..., min_length=1)
    industry: Optional[str] = "it"
    # Multi-select (Auto Crawl). When set and non-empty, overrides `industry`.
    industries: Optional[list[str]] = None
    # True → every industry each selected portal exposes (ignores industries list).
    all_industries: bool = False
    # None = uncapped: each city crawls until its own empty-page streak stops it.
    max_pages: Optional[int] = Field(default=None, ge=1, le=5000)


class JobOut(BaseModel):
    job_id: str
    title: str
    company_name: str
    location: Optional[str] = None
    url: str
    salary: Optional[str] = None
    posted_at: datetime
    search_location: Optional[str] = None
    industry: Optional[str] = None
    source_portal: Optional[str] = None
    country: Optional[str] = None
    sector: Optional[str] = None


def _resolve_crawl_industries(payload: CrawlRequest) -> list[str]:
    cfg = get_portal_config(payload.portal)
    if cfg.mode == API_FEED:
        return ["all"]  # a feed returns every category; classified afterwards
    return cfg.resolve_industry_keys(
        industry=payload.industry,
        industries=payload.industries,
    )


def _crawl_portal_list(payload: CrawlRequest) -> list[str]:
    if payload.portals:
        out: list[str] = []
        for raw in payload.portals:
            key = raw.strip().lower()
            if key and key not in out:
                out.append(key)
        if out:
            return out
    return [payload.portal]


@app.on_event("startup")
def on_startup() -> None:
    logging.basicConfig(
        level=getattr(logging, settings.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )
    init_db()
    if settings.role == "all":
        # Single-process mode: the crawler worker runs inside this process.
        crawl_worker.start_embedded()
    export_jobs.cleanup_expired()
    logger.info("API ready (role=%s)", settings.role)


@app.on_event("shutdown")
def on_shutdown() -> None:
    if settings.role == "all":
        crawl_worker.stop_embedded()


def _crawler_busy() -> bool:
    """A crawl is running or already queued.

    A command left 'running' by a worker that has since died must not block new
    crawls: they queue up and the restarted worker cleans the old one up."""
    snap = live_status.snapshot()
    if snap.get("running"):
        return True
    return shared_state.has_active_command(
        include_running=bool(snap.get("worker_online"))
    )


class ScheduleUpdate(BaseModel):
    enabled: Optional[bool] = None
    time: Optional[str] = Field(default=None, pattern=r"^\d{1,2}:\d{2}$")
    jitter_minutes: Optional[int] = Field(default=None, ge=0, le=120)
    # Weekdays 0=Mon … 6=Sun, e.g. [0, 2, 4] = Mon/Wed/Fri.
    days: Optional[list[int]] = Field(default=None, min_length=1, max_length=7)


@app.get("/schedule")
def get_schedule() -> dict[str, Any]:
    """Full-sweep schedule (all portals × all cities × all industries)."""
    return scheduler.get_schedule()


@app.put("/schedule")
def put_schedule(payload: ScheduleUpdate) -> dict[str, Any]:
    try:
        return scheduler.update_schedule(
            enabled=payload.enabled,
            time_str=payload.time,
            jitter_minutes=payload.jitter_minutes,
            days=payload.days,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/portal-blocks")
def get_portal_blocks() -> dict[str, Any]:
    """Portals that refused us recently and are skipped until 'until'."""
    return portal_blocks.active()


@app.delete("/portal-blocks/{portal}")
def clear_portal_block(portal: str) -> dict[str, Any]:
    """Allow a blocked portal again before its block expires."""
    portal_blocks.clear(portal)
    return portal_blocks.active()


@app.post("/schedule/run-now")
def schedule_run_now() -> dict[str, Any]:
    """Queue the full sweep now (same thing the daily schedule runs)."""
    if _crawler_busy():
        raise HTTPException(status_code=409, detail="Crawl already running")
    cmd_id = shared_state.enqueue("full_sweep", {"trigger": "manual"})
    return {"accepted": True, "command_id": cmd_id, "message": "Full sweep queued"}


@app.get("/health")
def health() -> dict[str, Any]:
    """Liveness + DB reachability + whether a crawler worker is online."""
    try:
        with get_engine().connect() as conn:
            conn.execute(text("SELECT 1"))
        db_ok = True
    except Exception:  # noqa: BLE001
        db_ok = False
    snap = live_status.snapshot()
    body = {
        "status": "ok" if db_ok else "degraded",
        "database": db_ok,
        "role": settings.role,
        "worker_online": bool(snap.get("worker_online")),
        "crawl_running": bool(snap.get("running")),
    }
    if not db_ok:
        raise HTTPException(status_code=503, detail=body)
    return body


@app.get("/meta/portals")
def meta_portals() -> list[dict[str, str]]:
    return list_portals()


@app.get("/meta/locations")
def list_locations(portal: str = "naukrigulf") -> list[dict[str, Any]]:
    cfg = get_portal_config(portal)
    return [
        {
            "key": loc.key,
            "label": loc.label,
            "country": loc.country,
            "api_value": loc.api_value,
            "lat": loc.lat,
            "lng": loc.lng,
        }
        for loc in cfg.locations.values()
    ]


@app.get("/meta/industries")
def list_industries(portal: str = "naukrigulf") -> list[dict[str, str]]:
    cfg = get_portal_config(portal)
    return [
        {"key": key, "label": ind.label, "cluster_ind": ind.cluster_ind}
        for key, ind in cfg.industries.items()
    ]


@app.get("/meta/pacing")
def pacing_meta() -> dict[str, Any]:
    """Polite crawl timing - always available for UI estimates."""
    return {
        "min_delay_seconds": float(getattr(settings, "min_delay_seconds", 4)),
        "max_delay_seconds": float(getattr(settings, "max_delay_seconds", 30)),
        "page_delay_min_seconds": float(
            getattr(settings, "page_delay_min_seconds", 6)
        ),
        "page_delay_max_seconds": float(
            getattr(settings, "page_delay_max_seconds", 12)
        ),
        "location_gap_seconds": float(getattr(settings, "location_gap_seconds", 5)),
        "warmup_delay_seconds": float(getattr(settings, "warmup_delay_seconds", 4)),
        "duplicate_stop_streak": int(getattr(settings, "duplicate_stop_streak", 30)),
        "max_pages_per_run": int(getattr(settings, "max_pages_per_run", 20)),
        "note": (
            "Requests are sequential with delays to reduce CAPTCHA / rate-limit risk. "
            "100 pages does not burst the server."
        ),
    }


@app.get("/crawl/status")
def crawl_status() -> dict[str, Any]:
    snap = live_status.snapshot()
    if not snap.get("running"):
        pending = shared_state.pending_command()
        if pending:
            # Queued but the worker has not picked it up yet.
            snap["running"] = True
            snap["progress"] = {
                "phase": "queued",
                "message": (
                    "Crawl queued: waiting for the crawler worker"
                    if snap.get("worker_online")
                    else "Crawl queued: crawler worker is offline"
                ),
                "why": "Crawls run one at a time in the crawler worker.",
                "locations": (pending["payload"] or {}).get("locations") or [],
                "locations_total": len((pending["payload"] or {}).get("locations") or []),
                "jobs_found": 0,
                "jobs_new": 0,
                "pages_crawled": 0,
                "page": 0,
                "events": [],
            }
    return snap


@app.post("/crawl/cancel")
def cancel_crawl() -> dict[str, Any]:
    cancelled_pending = shared_state.cancel_pending_commands()
    running = live_status.is_running()
    if not running and not cancelled_pending:
        raise HTTPException(status_code=409, detail="No crawl is running")
    if running:
        live_status.request_cancel()
    return {
        "accepted": True,
        "message": "Cancel requested: stopping after the current request",
        "cancelled_queued": cancelled_pending,
    }


@app.post("/crawl")
def start_crawl(payload: CrawlRequest) -> dict[str, Any]:
    if _crawler_busy():
        raise HTTPException(status_code=409, detail="Crawl already running")

    portals = _crawl_portal_list(payload)
    try:
        usable = 0
        for p in portals:
            cfg = get_portal_config(p)
            if feed_locations(p, payload.locations):
                usable += 1
            elif len(portals) == 1:
                cfg.resolve_locations(payload.locations)  # raises: unknown city
            if not payload.all_industries and len(portals) == 1:
                _resolve_crawl_industries(payload)
        if not usable:
            raise ValueError("None of the selected locations exist on the selected portals")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    uncapped = payload.max_pages is None
    if len(portals) > 1 or payload.all_industries:
        industry_label = (
            f"distributed · {len(portals)} portals"
            + (" · all industries" if payload.all_industries else "")
        )
        industry_keys = payload.industries or []
    else:
        industry_keys = _resolve_crawl_industries(payload)
        industry_label = (
            industry_keys[0]
            if len(industry_keys) == 1
            else f"{len(industry_keys)} industries"
        )

    cmd_id = shared_state.enqueue("crawl", payload.model_dump())
    response: dict[str, Any] = {
        "accepted": True,
        "command_id": cmd_id,
        "message": (
            "Distributed crawl queued (portals interleaved)"
            if len(portals) > 1
            else "Crawl queued (sequential + polite delays)"
        ),
        "portal": portals[0] if len(portals) == 1 else "+".join(portals),
        "portals": portals,
        "locations": payload.locations,
        "industry": industry_label,
        "industries": industry_keys,
        "all_industries": payload.all_industries,
        "max_pages": payload.max_pages,
        "mode": "auto" if uncapped else "fixed",
    }
    if uncapped:
        response["estimated_minutes"] = None
        response["note"] = (
            "Uncapped: each city/industry unit stops once it hits "
            f"{settings.empty_page_stop_streak} empty pages in a row. "
            "Blocked portals are paused and retried; the crawl never stalls."
        )
    else:
        response["estimated_minutes"] = round(
            (
                payload.max_pages
                * len(payload.locations)
                * max(1, len(industry_keys) or 1)
                * max(1, len(portals))
                * (settings.page_delay_min_seconds + 2)
            )
            / 60,
            1,
        )
    return response


def _normalize_portal_filter(portal: Optional[str]) -> str | None:
    if not portal:
        return None
    key = portal.strip().lower()
    if key in {"", "all", "*"}:
        return None
    return key


def _clean(value: Optional[str]) -> str | None:
    v = (value or "").strip().lower()
    return None if v in {"", "all", "*"} else v


def _job_filters(
    portal: Optional[str] = None,
    location: Optional[str] = None,
    industry: Optional[str] = None,
    country: Optional[str] = None,
    sector: Optional[str] = None,
) -> JobFilters:
    """The shared filter set for /jobs, exports and analytics (400 on bad values).

    country: "gulf" (all six GCC countries) or one key such as "uae";
    sector: "ict" or "non_ict"."""
    try:
        return JobFilters(
            portal=_normalize_portal_filter(portal),
            location=_clean(location),
            industry=_clean(industry),
            country=_clean(country),
            sector=_clean(sector),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _export_name(filters: JobFilters) -> str:
    parts = [filters.portal or "all"] + [
        v for v in (filters.country, filters.location, filters.sector, filters.industry) if v
    ]
    return "_".join(parts)


@app.get("/meta/gulf")
def meta_gulf() -> list[dict[str, Any]]:
    """Gulf countries with their cities (for the Country / City filters)."""
    return gulf.meta()


@app.get("/analytics/jobs")
def job_analytics(
    granularity: str = Query(default="day", pattern="^(day|week|month)$"),
    portal: Optional[str] = Query(default=None),
    location: Optional[str] = None,
    industry: Optional[str] = None,
    country: Optional[str] = None,
    sector: Optional[str] = None,
    lookback: Optional[int] = Query(default=None, ge=1, le=366),
) -> dict[str, Any]:
    """Posting counts over time - sourced from jobs.posted_at in the DB."""
    filters = _job_filters(portal, location, industry, country, sector)
    with session_scope() as session:
        payload = JobAnalytics(session).fetch(
            granularity=granularity,  # type: ignore[arg-type]
            filters=filters,
            lookback=lookback,
        )
    return payload


@app.get("/jobs")
def get_jobs(
    portal: Optional[str] = Query(default=None),
    location: Optional[str] = None,
    industry: Optional[str] = None,
    country: Optional[str] = None,
    sector: Optional[str] = None,
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    filters = _job_filters(portal, location, industry, country, sector)
    with session_scope() as session:
        repo = JobRepository(session)
        total = repo.count_jobs(filters)
        rows = repo.list_jobs(filters, limit=limit, offset=offset)
        items = [
            JobOut(
                job_id=j.job_id,
                title=j.title,
                company_name=j.company_name,
                location=j.location,
                url=j.url,
                salary=j.salary,
                posted_at=j.posted_at,
                search_location=j.search_location,
                industry=j.industry,
                source_portal=j.source_portal,
                country=j.country,
                sector=j.sector,
            ).model_dump()
            for j in rows
        ]
    return {
        "total": total,
        "items": items,
        "limit": limit,
        "offset": offset,
        "has_more": offset + len(items) < total,
    }


@app.delete("/jobs")
def clear_jobs(
    portal: Optional[str] = Query(default=None),
) -> dict[str, Any]:
    """Delete stored jobs. Omit portal (or portal=all) to clear every portal."""
    portal_key = _normalize_portal_filter(portal)
    with session_scope() as session:
        repo = JobRepository(session)
        deleted = repo.delete_jobs(portal=portal_key)
    return {
        "deleted": deleted,
        "portal": portal_key or "all",
    }


class ExportRequest(BaseModel):
    format: str = Field(default="xlsx", pattern="^(xlsx|csv)$")
    portal: Optional[str] = None
    location: Optional[str] = None
    industry: Optional[str] = None
    country: Optional[str] = None
    sector: Optional[str] = None


@app.post("/exports")
def create_export(payload: ExportRequest) -> dict[str, Any]:
    """Start a background export of ALL matching jobs (no row cap).

    Poll GET /exports/{id} for progress, then GET /exports/{id}/download.
    """
    filters = _job_filters(
        payload.portal, payload.location, payload.industry,
        payload.country, payload.sector,
    )
    try:
        return export_jobs.create_export(fmt=payload.format, filters=filters)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/exports")
def list_exports(limit: int = Query(default=20, ge=1, le=100)) -> list[dict[str, Any]]:
    return export_jobs.list_exports(limit=limit)


@app.get("/exports/{export_id}")
def get_export(export_id: str) -> dict[str, Any]:
    job = export_jobs.get_export(export_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Export not found")
    return job


@app.get("/exports/{export_id}/download")
def download_export(export_id: str) -> FileResponse:
    found = export_jobs.file_for_download(export_id)
    if found is None:
        raise HTTPException(status_code=404, detail="Export not ready or expired")
    path, name = found
    media = (
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        if path.suffix == ".xlsx"
        else "text/csv; charset=utf-8"
    )
    # FileResponse streams from disk (supports resume via Range requests).
    return FileResponse(path, media_type=media, filename=name)


@app.get("/jobs/export.csv")
def export_jobs_csv(
    portal: Optional[str] = Query(default=None),
    location: Optional[str] = None,
    industry: Optional[str] = None,
    country: Optional[str] = None,
    sector: Optional[str] = None,
) -> StreamingResponse:
    """Direct streaming CSV of all matching jobs - starts downloading instantly."""
    filters = _job_filters(portal, location, industry, country, sector)
    rows = excel_export.iter_rows(filters)
    stamp = datetime.utcnow().strftime("%Y%m%d_%H%M%S")
    filename = f"jobs_{_export_name(filters)}_{stamp}.csv"
    return StreamingResponse(
        excel_export.stream_csv(rows),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"},
    )


@app.get("/jobs/export")
def export_jobs_excel(
    portal: Optional[str] = Query(default=None),
    location: Optional[str] = None,
    industry: Optional[str] = None,
    country: Optional[str] = None,
    sector: Optional[str] = None,
) -> FileResponse:
    """Synchronous xlsx of all matching jobs (streamed build, no row cap).

    For very large exports prefer POST /exports (progress + no proxy timeouts).
    """
    filters = _job_filters(portal, location, industry, country, sector)
    fd, tmp_name = tempfile.mkstemp(suffix=".xlsx", dir=str(settings.export_dir))
    os.close(fd)
    tmp = Path(tmp_name)
    excel_export.write_xlsx(excel_export.iter_rows(filters), tmp)

    stamp = datetime.utcnow().strftime("%Y%m%d_%H%M%S")
    return FileResponse(
        tmp,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        filename=f"jobs_{_export_name(filters)}_{stamp}.xlsx",
        background=BackgroundTask(lambda: tmp.unlink(missing_ok=True)),
    )


@app.get("/runs")
def get_runs(limit: int = Query(default=20, ge=1, le=100)) -> list[dict[str, Any]]:
    with session_scope() as session:
        repo = JobRepository(session)
        runs = repo.latest_runs(limit=limit)
        return [
            {
                "id": r.id,
                "portal": r.source_portal,
                "started_at": r.started_at,
                "ended_at": r.ended_at,
                "locations": r.locations,
                "industry": r.industry,
                "jobs_found": r.jobs_found,
                "jobs_new": r.jobs_new,
                "pages_crawled": r.pages_crawled,
                "stop_reason": r.stop_reason,
                "status": r.status,
                "error_message": r.error_message,
            }
            for r in runs
        ]
