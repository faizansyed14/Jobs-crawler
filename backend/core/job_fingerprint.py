from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone

# Bump when the recipe changes; the worker re-fingerprints stored jobs once.
FINGERPRINT_VERSION = 2

_NON_WORD = re.compile(r"[^\w]+", flags=re.UNICODE)


def _norm(text: str | None) -> str:
    return " ".join(_NON_WORD.sub(" ", (text or "").lower()).split())


def job_content_fingerprint(
    *,
    source_portal: str,
    title: str,
    company_name: str,
    posted_at: datetime,
    location: str | None = "",
) -> str:
    """Stable hash: portal + title + company + job location + posted day (UTC).

    Catches the same posting re-listed under a new job id, while keeping
    genuinely different postings apart - e.g. the same title from the same
    company posted the same day in Dubai *and* Abu Dhabi are two jobs.
    """
    aware = posted_at
    if aware.tzinfo is None:
        aware = aware.replace(tzinfo=timezone.utc)
    else:
        aware = aware.astimezone(timezone.utc)
    raw = "|".join(
        (
            source_portal.strip().lower(),
            " ".join(title.strip().lower().split()),
            " ".join(company_name.strip().lower().split()),
            _norm(location),
            aware.date().isoformat(),
        )
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()
