"""Full-sweep scheduler (default: 3 days a week - Mon, Wed, Fri).

When enabled, on each selected weekday at the configured time the crawler worker crawls
every portal × every city × every industry, uncapped (each unit stops on its
own via empty-page / duplicate streaks; blocked portals are paused/skipped).

- Config (on/off, time) is stored in the DB (runtime_kv 'schedule'), so the
  API (any number of processes) writes it and the worker reads it.
- Run history is a separate key ('schedule_runs'), written only by the worker,
  so the two never overwrite each other.
- Start time gets a stable random offset of 0..jitter_minutes per day, so it
  never starts at exactly the same second every morning.
- If the worker was down or busy at the planned time, the sweep still starts
  later the same day, within SCHEDULE_CATCHUP_HOURS.
"""
from __future__ import annotations

import json
import logging
import random
from datetime import date, datetime, time as dtime, timedelta, tzinfo
from pathlib import Path
from typing import Any

from config.settings import get_settings

logger = logging.getLogger(__name__)

_DEFAULT_CONFIG: dict[str, Any] = {
    "enabled": False,
    "time": "08:00",
    "jitter_minutes": 15,
    # Weekdays to run on: 0=Mon … 6=Sun. Default Mon/Wed/Fri - 3 runs a week
    # instead of 7 is less traffic from our IP, and each run still catches
    # everything new (units stop on duplicate streaks, not on a page count).
    "days": [0, 2, 4],
    # Planned runs earlier than this are ignored, so enabling at 10:00 does
    # not immediately fire "today's 08:00" run.
    "armed_at": None,
}
_DEFAULT_RUNS: dict[str, Any] = {
    "last_run_date": None,
    "last_run_started_at": None,
    "last_run_finished_at": None,
    "last_run_status": None,  # running | success | partial | failed | cancelled | interrupted
    "last_run_summary": None,
}

_waiting_logged_for: str | None = None


# ── time helpers ────────────────────────────────────────────────────────────

def _tz() -> tzinfo:
    name = (get_settings().schedule_timezone or "").strip()
    if name:
        try:
            from zoneinfo import ZoneInfo

            return ZoneInfo(name)
        except Exception:  # noqa: BLE001
            logger.warning(
                "Unknown SCHEDULE_TIMEZONE %r: using server local time "
                "(on Windows run `pip install tzdata`)",
                name,
            )
    return datetime.now().astimezone().tzinfo  # type: ignore[return-value]


def _now() -> datetime:
    return datetime.now(_tz())


def _parse_hhmm(value: str) -> dtime:
    try:
        hh, mm = value.strip().split(":")
        return dtime(int(hh), int(mm))
    except (ValueError, AttributeError) as exc:
        raise ValueError(f"Invalid time {value!r}: expected HH:MM (24h)") from exc


def _planned_for(day: date, state: dict[str, Any]) -> datetime:
    """Scheduled time for `day`, plus a stable per-day random offset."""
    base = datetime.combine(day, _parse_hhmm(state["time"]), tzinfo=_tz())
    jitter = max(0, int(state.get("jitter_minutes") or 0))
    if jitter:
        rng = random.Random(f"daily-crawl-{day.isoformat()}")
        base += timedelta(seconds=rng.randint(0, jitter * 60))
    return base


_DAY_NAMES = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def _clean_days(value: Any) -> list[int]:
    """Validate a weekday list (0=Mon … 6=Sun); raises ValueError if bad."""
    if not isinstance(value, (list, tuple)):
        raise ValueError("days must be a list of weekday numbers 0 (Mon) … 6 (Sun)")
    days: set[int] = set()
    for d in value:
        if isinstance(d, bool) or not isinstance(d, int) or not 0 <= d <= 6:
            raise ValueError(f"Invalid weekday {d!r}: use 0 (Mon) … 6 (Sun)")
        days.add(d)
    if not days:
        raise ValueError("Pick at least one day (or switch the schedule off)")
    return sorted(days)


def _runs_on(day: date, cfg: dict[str, Any]) -> bool:
    return day.weekday() in cfg["days"]


def _catchup() -> timedelta:
    return timedelta(hours=max(0.0, float(get_settings().schedule_catchup_hours)))


# ── persistence (DB) ────────────────────────────────────────────────────────

def _load_config() -> dict[str, Any]:
    from core.shared_state import kv_get, kv_put

    stored = kv_get("schedule")
    if stored is None:
        stored = _import_legacy_file()
        if stored is not None:
            kv_put("schedule", stored)
    cfg = dict(_DEFAULT_CONFIG)
    cfg.update({k: v for k, v in (stored or {}).items() if k in _DEFAULT_CONFIG})
    try:
        cfg["days"] = _clean_days(cfg.get("days"))
    except ValueError:
        cfg["days"] = list(_DEFAULT_CONFIG["days"])
    return cfg


def _import_legacy_file() -> dict[str, Any] | None:
    """One-time import from the old crawler_state/schedule.json."""
    path = Path(get_settings().schedule_file)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        logger.info("Imported schedule from %s into the database", path)
        return {k: data[k] for k in _DEFAULT_CONFIG if k in data}
    except (OSError, json.JSONDecodeError):
        return None


def _load_runs() -> dict[str, Any]:
    from core.shared_state import kv_get

    runs = dict(_DEFAULT_RUNS)
    runs.update(kv_get("schedule_runs") or {})
    return runs


def _update_runs(**fields: Any) -> None:
    from core.shared_state import kv_put

    runs = _load_runs()
    runs.update(fields)
    kv_put("schedule_runs", runs)


# ── public API ──────────────────────────────────────────────────────────────

def get_schedule() -> dict[str, Any]:
    from core import live_status

    cfg = _load_config()
    runs = _load_runs()
    now = _now()
    out: dict[str, Any] = {**cfg, **runs}
    out["server_time"] = now.isoformat()
    out["timezone"] = str(now.tzinfo)
    out["catchup_hours"] = float(get_settings().schedule_catchup_hours)
    out["day_names"] = [_DAY_NAMES[d] for d in cfg["days"]]
    out["next_run_at"] = (
        _next_run(cfg, runs, now).isoformat() if cfg["enabled"] else None
    )
    snap = live_status.snapshot()
    out["sweep_running"] = bool(
        runs.get("last_run_status") == "running" and snap.get("running")
    )
    out["worker_online"] = bool(snap.get("worker_online"))
    from core import portal_blocks

    out["portal_blocks"] = portal_blocks.active()
    return out


def update_schedule(
    *,
    enabled: bool | None = None,
    time_str: str | None = None,
    jitter_minutes: int | None = None,
    days: list[int] | None = None,
) -> dict[str, Any]:
    from core.shared_state import kv_put

    cfg = _load_config()
    cfg["armed_at"] = _now().isoformat()
    if enabled is not None:
        cfg["enabled"] = bool(enabled)
    if time_str is not None:
        t = _parse_hhmm(time_str)
        cfg["time"] = f"{t.hour:02d}:{t.minute:02d}"
    if jitter_minutes is not None:
        if not 0 <= jitter_minutes <= 120:
            raise ValueError("jitter_minutes must be between 0 and 120")
        cfg["jitter_minutes"] = int(jitter_minutes)
    if days is not None:
        cfg["days"] = _clean_days(days)
    kv_put("schedule", cfg)
    logger.info("Crawl schedule updated: %s", cfg)
    return get_schedule()


def _next_run(cfg: dict[str, Any], runs: dict[str, Any], now: datetime) -> datetime:
    today = now.date()
    planned = _planned_for(today, cfg)
    if _is_due_today(cfg, runs, now, planned) or (
        _runs_on(today, cfg) and now < planned and _armed_before(cfg, planned)
    ):
        return max(planned, now)
    for ahead in range(1, 8):
        day = today + timedelta(days=ahead)
        if _runs_on(day, cfg):
            return _planned_for(day, cfg)
    return _planned_for(today + timedelta(days=1), cfg)  # unreachable: days non-empty


def _armed_before(cfg: dict[str, Any], planned: datetime) -> bool:
    armed = cfg.get("armed_at")
    if not armed:
        return True
    try:
        return datetime.fromisoformat(armed) <= planned
    except ValueError:
        return True


def _is_due_today(
    cfg: dict[str, Any], runs: dict[str, Any], now: datetime, planned: datetime
) -> bool:
    return (
        bool(cfg["enabled"])
        and _runs_on(now.date(), cfg)
        and runs.get("last_run_date") != now.date().isoformat()
        and planned <= now <= planned + _catchup()
        and _armed_before(cfg, planned)
    )


# ── the sweep (runs inside the worker) ──────────────────────────────────────

def full_sweep_targets() -> tuple[list[str], list[str]]:
    """Every portal key and the union of every city key across portals."""
    from config.portals import get_portal_config, list_portals

    portals = [p["key"] for p in list_portals()]
    locations: list[str] = []
    for key in portals:
        for loc in get_portal_config(key).locations:
            if loc not in locations:
                locations.append(loc)
    return portals, locations


def run_full_sweep(trigger: str = "schedule") -> dict[str, Any] | None:
    """Crawl all portals × cities × industries, uncapped. Blocking.

    Must run in the crawler worker. Returns a summary, or None if a crawl is
    already running.
    """
    from core import live_status
    from orchestrator import run_distributed_crawl

    if live_status.is_running():
        logger.info("Full sweep (%s) skipped: a crawl is already running", trigger)
        return None
    portals, locations = full_sweep_targets()
    started = _now()
    live_status.reset_for_crawl(locations, "daily full sweep", None)
    _update_runs(
        last_run_date=started.date().isoformat(),
        last_run_started_at=started.isoformat(),
        last_run_finished_at=None,
        last_run_status="running",
        last_run_summary={"trigger": trigger},
    )
    logger.info(
        "Full sweep started (%s): %d portals, %d cities, all industries",
        trigger, len(portals), len(locations),
    )
    summary: dict[str, Any] = {"trigger": trigger}
    status = "failed"
    try:
        result = run_distributed_crawl(
            portals=portals,
            locations=locations,
            all_industries=True,
            max_pages=None,
        )
        summary.update(
            jobs_found=result.jobs_found,
            jobs_new=result.jobs_new,
            pages_crawled=result.pages_crawled,
            stop_reason=result.stop_reason,
            error=result.error,
        )
        if result.stop_reason == "cancelled":
            status = "cancelled"
        elif result.stop_reason == "portal_blocked":
            status = "partial"
        else:
            status = "success" if result.success else "failed"
    except Exception as exc:  # noqa: BLE001
        logger.exception("Full sweep failed")
        summary["error"] = str(exc)
        live_status.finish(result=None, error=str(exc))
    _update_runs(
        last_run_finished_at=_now().isoformat(),
        last_run_status=status,
        last_run_summary=summary,
    )
    logger.info("Full sweep finished (%s): %s %s", trigger, status, summary)
    return summary


def recover_after_restart() -> None:
    """A sweep marked 'running' when the worker died never finished."""
    runs = _load_runs()
    if runs.get("last_run_status") == "running":
        _update_runs(last_run_status="interrupted", last_run_finished_at=_now().isoformat())


def tick() -> None:
    """Called by the worker loop every few seconds while idle."""
    global _waiting_logged_for
    from core import live_status

    cfg = _load_config()
    if not cfg["enabled"]:
        return
    runs = _load_runs()
    now = _now()
    planned = _planned_for(now.date(), cfg)
    if not _is_due_today(cfg, runs, now, planned):
        return
    if live_status.is_running():
        key = now.date().isoformat()
        if _waiting_logged_for != key:
            logger.info(
                "Scheduled crawl is due but another crawl is running: "
                "will start when it finishes (until %s)",
                (planned + _catchup()).strftime("%H:%M"),
            )
            _waiting_logged_for = key
        return
    # Token lets a cancel from any API process reach this sweep.
    live_status.set_run_token(f"schedule-{now.strftime('%Y%m%d%H%M%S')}")
    try:
        run_full_sweep(trigger="schedule")
    finally:
        live_status.set_run_token(None)
