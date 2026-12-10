"""Portals that refused us recently - kept in the DB so every crawl sees them.

When a portal clearly blocks us (HTTP 429/403, CAPTCHA, Cloudflare wall) it is
recorded here with an expiry (PORTAL_BLOCK_HOURS, default 20 h). Until then
every crawl - scheduled sweep or manual - skips that portal instead of going
back to a site that is refusing our (shared) IP. 20 h means it is over before
the next scheduled day. It can be cleared early from the UI / API.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from config.settings import get_settings

logger = logging.getLogger(__name__)
_KEY = "portal_blocks"


def _key(portal: str) -> str:
    return portal.strip().lower().replace(" ", "").replace("_", "").replace("-", "")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _load() -> dict[str, dict[str, Any]]:
    from core.shared_state import kv_get

    data = kv_get(_KEY)
    return data if isinstance(data, dict) else {}


def active() -> dict[str, dict[str, Any]]:
    """{portal: {"until": iso, "reason": str, "since": iso}} - unexpired only."""
    now = _now()
    out: dict[str, dict[str, Any]] = {}
    for portal, info in _load().items():
        portal = _key(portal)
        try:
            until = datetime.fromisoformat(str(info.get("until")))
        except (TypeError, ValueError):
            continue
        if until.tzinfo is None:
            until = until.replace(tzinfo=timezone.utc)
        if until > now:
            out[portal] = info
    return out


def blocked_until(portal: str) -> datetime | None:
    info = active().get(_key(portal))
    return datetime.fromisoformat(info["until"]) if info else None


def block(portal: str, reason: str, hours: float | None = None) -> datetime:
    from core.shared_state import kv_put

    hours = float(get_settings().portal_block_hours if hours is None else hours)
    until = _now() + timedelta(hours=max(0.0, hours))
    portal = _key(portal)
    data = active()
    data[portal] = {
        "until": until.isoformat(),
        "since": _now().isoformat(),
        "reason": str(reason)[:500],
    }
    kv_put(_KEY, data)
    logger.warning("Portal %s blocked until %s: %s", portal, until.isoformat(), reason)
    return until


def reset_browser_profile(portal: str) -> None:
    """Move a portal's saved Chrome profile away (cookies may be flagged)."""
    import shutil
    import time

    base = get_settings().browser_profile_dir
    prof = base / _key(portal)
    if not prof.exists():
        return
    aside = base / f"{_key(portal)}.blocked-{int(time.time())}"
    try:
        prof.rename(aside)
        shutil.rmtree(aside, ignore_errors=True)
        logger.info("Reset saved browser profile for %s", portal)
    except OSError as exc:
        logger.warning("Could not reset browser profile %s: %s", prof, exc)


def clear(portal: str | None = None) -> None:
    """Clear one portal's block (or all, with None)."""
    from core.shared_state import kv_put

    data = active()
    if portal is None:
        data = {}
    else:
        data.pop(_key(portal), None)
    kv_put(_KEY, data)
    logger.info("Portal block cleared: %s", portal or "all")
