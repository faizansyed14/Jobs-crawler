from __future__ import annotations

"""Live crawl progress.

The crawler worker owns the state (in memory) and publishes it to the DB
(runtime_kv 'live_status', at most ~1/s plus a heartbeat). API processes read
it from the DB, so any number of API workers / containers see the same status.
In APP_ROLE=all the API and worker share one process and read memory directly.
"""
import logging
import time
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from threading import Lock
from typing import Any

logger = logging.getLogger(__name__)

_lock = Lock()
_owner = False  # True in the process that runs the crawler worker
_last_publish = 0.0
_PUBLISH_INTERVAL = 1.0
_CANCEL_POLL_INTERVAL = 2.0
_last_cancel_poll = 0.0
# A worker that has not published for this long is considered dead.
_STALE_AFTER = timedelta(seconds=120)
_MAX_EVENTS = 80

_state: dict[str, Any] = {
    "running": False,
    "progress": None,
    "last_result": None,
    "error": None,
    "cancel_requested": False,
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _append_event(progress: dict[str, Any], message: str, *, phase: str | None = None) -> None:
    events = list(progress.get("events") or [])
    events.append(
        {
            "at": _now(),
            "phase": phase or progress.get("phase") or "info",
            "message": message,
        }
    )
    progress["events"] = events[-_MAX_EVENTS:]


def set_owner(owner: bool) -> None:
    """Called by the worker: this process now owns + publishes crawl state."""
    global _owner
    _owner = owner


def is_owner() -> bool:
    return _owner


def publish(force: bool = False) -> None:
    """Write the in-memory state to the DB (worker only, throttled)."""
    global _last_publish
    if not _owner:
        return
    now = time.monotonic()
    if not force and now - _last_publish < _PUBLISH_INTERVAL:
        return
    _last_publish = now
    with _lock:
        data = deepcopy(_state)
    data["heartbeat_at"] = _now()
    try:
        from core.shared_state import kv_put

        kv_put("live_status", data)
    except Exception:  # noqa: BLE001 - status must never break a crawl
        logger.warning("live status publish failed", exc_info=True)


def set_run_token(token: str | None) -> None:
    with _lock:
        _state["run_token"] = token


def reset_for_crawl(
    locations: list[str], industry: str | None, max_pages: int | None
) -> None:
    with _lock:
        _state["running"] = True
        _state["error"] = None
        _state["cancel_requested"] = False
        progress = {
            "phase": "queued",
            "message": "Crawl queued: starting shortly",
            "why": "Job accepted into sequential queue (one request at a time).",
            "location": None,
            "location_index": 0,
            "locations_total": len(locations),
            "locations": locations,
            "industry": industry,
            "page": 0,
            "max_pages": max_pages,
            "pages_crawled": 0,
            "jobs_found": 0,
            "jobs_new": 0,
            "delay_seconds": None,
            "delay_remaining": None,
            "delay_reason": None,
            "updated_at": _now(),
            "events": [],
        }
        _append_event(progress, "Crawl accepted into polite queue", phase="queued")
        _state["progress"] = progress
    publish(force=True)


def update_progress(**fields: Any) -> None:
    with _lock:
        progress = _state.get("progress") or {}
        log_message = fields.pop("log", None)
        progress.update(fields)
        progress["updated_at"] = _now()
        if log_message:
            _append_event(
                progress,
                str(log_message),
                phase=str(fields.get("phase") or progress.get("phase") or "info"),
            )
        _state["progress"] = progress
    publish(force=bool(log_message))


def bump_jobs(*, found: int = 0, new: int = 0) -> None:
    with _lock:
        progress = _state.get("progress") or {}
        progress["jobs_found"] = int(progress.get("jobs_found") or 0) + found
        progress["jobs_new"] = int(progress.get("jobs_new") or 0) + new
        progress["updated_at"] = _now()
        _state["progress"] = progress
    publish()


def _mark_cancelling() -> None:
    with _lock:
        if not _state["running"]:
            return
        _state["cancel_requested"] = True
        progress = _state.get("progress") or {}
        progress["message"] = "Cancelling: stopping after the current request…"
        progress["why"] = (
            "User requested cancel. Finishing the in-flight request, then "
            "stopping cleanly (no partial pages left dangling)."
        )
        progress["updated_at"] = _now()
        _append_event(
            progress, "Cancel requested by user", phase=progress.get("phase") or "info"
        )
        _state["progress"] = progress


def request_cancel() -> None:
    """Ask the running crawl to stop - works from any API process."""
    token = snapshot().get("run_token")
    if _owner:
        _mark_cancelling()
        publish(force=True)
    try:
        from core.shared_state import kv_put

        kv_put("cancel_request", {"run_token": token, "at": _now()})
    except Exception:  # noqa: BLE001
        logger.warning("could not store cancel request", exc_info=True)


def is_cancel_requested() -> bool:
    """Worker side: memory flag, plus a throttled check of the DB flag."""
    global _last_cancel_poll
    with _lock:
        if _state.get("cancel_requested"):
            return True
        token = _state.get("run_token")
    if not _owner or token is None:
        return False
    now = time.monotonic()
    if now - _last_cancel_poll < _CANCEL_POLL_INTERVAL:
        return False
    _last_cancel_poll = now
    try:
        from core.shared_state import kv_get

        req = kv_get("cancel_request") or {}
    except Exception:  # noqa: BLE001
        return False
    if req.get("run_token") == token:
        _mark_cancelling()
        publish(force=True)
        return True
    return False


def finish(
    *,
    result: dict[str, Any] | None = None,
    error: str | None = None,
) -> None:
    with _lock:
        _state["running"] = False
        _state["last_result"] = result
        _state["error"] = error
        _state["cancel_requested"] = False
        progress = _state.get("progress") or {}
        progress["phase"] = "done" if not error else "error"
        progress["message"] = error or "Crawl finished"
        progress["why"] = (
            "Stopped with an error."
            if error
            else "All queued pages processed. Duplicates skipped by job_id."
        )
        progress["delay_seconds"] = None
        progress["delay_remaining"] = None
        progress["delay_reason"] = None
        progress["updated_at"] = _now()
        _append_event(
            progress,
            error or "Crawl finished successfully",
            phase=progress["phase"],
        )
        _state["progress"] = progress
    publish(force=True)


def _remote_snapshot() -> dict[str, Any]:
    try:
        from core.shared_state import kv_get

        data = kv_get("live_status")
    except Exception:  # noqa: BLE001
        logger.warning("could not read live status", exc_info=True)
        data = None
    if not data:
        return {
            "running": False,
            "progress": None,
            "last_result": None,
            "error": None,
            "cancel_requested": False,
            "worker_online": False,
        }
    online = False
    try:
        hb = datetime.fromisoformat(str(data.get("heartbeat_at")))
        online = datetime.now(timezone.utc) - hb < _STALE_AFTER
    except (TypeError, ValueError):
        pass
    data["worker_online"] = online
    if data.get("running") and not online:
        data["running"] = False
        data["error"] = "Crawler worker went offline during the crawl"
    return data


def snapshot() -> dict[str, Any]:
    if not _owner:
        return _remote_snapshot()
    with _lock:
        out = deepcopy(_state)
    out["worker_online"] = True
    return out


def is_running() -> bool:
    if not _owner:
        return bool(_remote_snapshot().get("running"))
    with _lock:
        return bool(_state["running"])
