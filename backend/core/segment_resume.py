"""Remember city × category segments that did not finish.

The duplicate auto-stop ends a segment after N already-stored jobs in a row.
If a segment was cut off mid-way (timeout, block, cancel, worker restart),
the next crawl would meet the jobs it already stored, stop after N of them,
and never reach the older jobs past the point where it was cut off.

So an unfinished segment is recorded with how many jobs it had already
yielded. The next crawl of that segment allows that many extra known jobs
before auto-stopping - it reads through what it already has and continues
where it left off. Once the segment finishes normally, the record is removed.
"""
from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)
_KEY = "incomplete_segments"
MAX_EXTRA = 1000  # never more than this many extra known jobs


def segment_key(portal: str | None, segment: str | None) -> str:
    """e.g. "naukrigulf|uae", "bayt|dubai|software"."""
    return f"{(portal or '').lower()}|{(segment or '').lower()}"


class SegmentResume:
    """In-memory copy of the record, written through to the DB on change."""

    def __init__(self) -> None:
        self._data: dict[str, int] = {}
        try:
            from core.shared_state import kv_get

            raw: Any = kv_get(_KEY) or {}
            self._data = {str(k): int(v) for k, v in raw.items()}
        except Exception as exc:  # noqa: BLE001
            logger.warning("Could not load unfinished segments: %s", exc)

    def extra(self, key: str) -> int:
        return min(MAX_EXTRA, max(0, self._data.get(key, 0)))

    def mark(self, key: str, seen: int) -> None:
        new = max(self._data.get(key, 0), int(seen))
        if self._data.get(key) == new:
            return
        self._data[key] = new
        self._save()

    def done(self, key: str) -> None:
        if self._data.pop(key, None) is not None:
            self._save()

    def _save(self) -> None:
        try:
            from core.shared_state import kv_put

            kv_put(_KEY, self._data)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Could not save unfinished segments: %s", exc)
