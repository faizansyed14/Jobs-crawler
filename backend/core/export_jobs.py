"""Background export jobs: POST creates one, the UI polls progress, then downloads.

A big export (lakhs of rows) never ties up a request: the file is built in a
thread inside the API process into EXPORT_DIR (a shared volume in Docker),
progress is stored in the DB so any API process can report it and serve the
download.
"""
from __future__ import annotations

import json
import logging
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import select

from config.settings import get_settings
from core import excel_export
from database.db import session_scope
from database.filters import JobFilters
from database.models import ExportJob

logger = logging.getLogger(__name__)

_settings = get_settings()
_slots = threading.BoundedSemaphore(max(1, int(_settings.export_max_concurrent)))
_STALE_RUNNING = timedelta(minutes=10)
_STALE_QUEUED = timedelta(hours=2)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _aware(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _to_dict(job: ExportJob) -> dict[str, Any]:
    pct = None
    if job.total_rows:
        pct = round(min(100.0, 100.0 * (job.rows_written or 0) / job.total_rows), 1)
    elif job.status == "done":
        pct = 100.0
    return {
        "id": job.id,
        "format": job.fmt,
        "status": job.status,
        "filters": json.loads(job.filters or "{}"),
        "total_rows": job.total_rows,
        "rows_written": job.rows_written,
        "percent": pct,
        "file_name": job.file_name,
        "file_size": job.file_size,
        "error": job.error,
        "created_at": job.created_at,
        "finished_at": job.finished_at,
        "download_url": f"/exports/{job.id}/download" if job.status == "done" else None,
    }


def _file_name(fmt: str, filters: dict[str, Any]) -> str:
    parts = ["jobs", filters.get("portal") or "all"]
    for key in ("country", "location", "sector", "industry"):
        if filters.get(key):
            parts.append(str(filters[key]))
    parts.append(_utcnow().strftime("%Y%m%d_%H%M%S"))
    safe = "_".join(p.replace("/", "-").replace("\\", "-") for p in parts)
    return f"{safe}.{fmt}"


def create_export(*, fmt: str, filters: JobFilters) -> dict[str, Any]:
    if fmt not in {"xlsx", "csv"}:
        raise ValueError("format must be xlsx or csv")
    cleanup_expired()
    total = excel_export.count_rows(filters)
    filters_json = filters.as_dict()
    with session_scope() as session:
        job = ExportJob(
            fmt=fmt,
            filters=json.dumps(filters_json),
            status="queued",
            total_rows=total,
            file_name=_file_name(fmt, filters_json),
            updated_at=_utcnow(),
        )
        session.add(job)
        session.flush()
        job_id = job.id
        out = _to_dict(job)
    threading.Thread(
        target=_run, args=(job_id,), name=f"export-{job_id[:8]}", daemon=True
    ).start()
    return out


def _set(job_id: str, **fields: Any) -> None:
    fields["updated_at"] = _utcnow()
    with session_scope() as session:
        job = session.get(ExportJob, job_id)
        if job is not None:
            for k, v in fields.items():
                setattr(job, k, v)


def _run(job_id: str) -> None:
    with _slots:  # at most EXPORT_MAX_CONCURRENT heavy exports per process
        with session_scope() as session:
            job = session.get(ExportJob, job_id)
            if job is None:
                return
            fmt, filters, name = job.fmt, json.loads(job.filters), job.file_name
        export_dir = Path(_settings.export_dir)
        export_dir.mkdir(parents=True, exist_ok=True)
        final = export_dir / f"{job_id}.{fmt}"
        tmp = export_dir / f"{job_id}.{fmt}.part"
        _set(job_id, status="running")
        try:
            rows = excel_export.iter_rows(JobFilters(**filters))
            writer = excel_export.write_xlsx if fmt == "xlsx" else excel_export.write_csv
            written = writer(rows, tmp, on_progress=lambda n: _set(job_id, rows_written=n))
            tmp.replace(final)
            _set(
                job_id,
                status="done",
                rows_written=written,
                total_rows=max(written, 0),
                file_path=str(final),
                file_size=final.stat().st_size,
                finished_at=_utcnow(),
            )
            logger.info("Export %s done: %s rows to %s", job_id, written, name)
        except Exception as exc:  # noqa: BLE001
            logger.exception("Export %s failed", job_id)
            tmp.unlink(missing_ok=True)
            _set(job_id, status="failed", error=str(exc)[:2000], finished_at=_utcnow())


def get_export(job_id: str) -> dict[str, Any] | None:
    with session_scope() as session:
        job = session.get(ExportJob, job_id)
        if job is None:
            return None
        # The process building it died (restart / crash) → report failure.
        now = _utcnow()
        last = _aware(job.updated_at) or _aware(job.created_at) or now
        if (job.status == "running" and now - last > _STALE_RUNNING) or (
            job.status == "queued" and now - last > _STALE_QUEUED
        ):
            job.status = "failed"
            job.error = "Export was interrupted (server restarted): please retry"
            job.finished_at = now
        return _to_dict(job)


def file_for_download(job_id: str) -> tuple[Path, str] | None:
    with session_scope() as session:
        job = session.get(ExportJob, job_id)
        if job is None or job.status != "done" or not job.file_path:
            return None
        path = Path(job.file_path)
        if not path.exists():
            return None
        return path, job.file_name or path.name


def list_exports(limit: int = 20) -> list[dict[str, Any]]:
    with session_scope() as session:
        rows = session.execute(
            select(ExportJob).order_by(ExportJob.created_at.desc()).limit(limit)
        ).scalars()
        return [_to_dict(j) for j in rows]


def cleanup_expired() -> None:
    """Delete export files (and rows) older than EXPORT_RETENTION_HOURS."""
    cutoff = _utcnow() - timedelta(hours=float(_settings.export_retention_hours))
    try:
        with session_scope() as session:
            old = session.execute(
                select(ExportJob).where(ExportJob.created_at < cutoff)
            ).scalars().all()
            for job in old:
                if job.file_path:
                    Path(job.file_path).unlink(missing_ok=True)
                session.delete(job)
        for part in Path(_settings.export_dir).glob("*.part"):
            if datetime.fromtimestamp(part.stat().st_mtime, timezone.utc) < cutoff:
                part.unlink(missing_ok=True)
    except Exception:  # noqa: BLE001
        logger.warning("Export cleanup failed", exc_info=True)
