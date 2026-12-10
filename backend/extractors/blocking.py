"""Detect a clear "you are blocked" answer from a portal."""
from __future__ import annotations

import re
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any

from extractors.base import PortalBlocked

# Only markers that appear on a block/challenge page itself - never on a
# normal page. NOT included on purpose (false positives):
#   "challenge-platform/scripts/jsd" - Cloudflare injects it into NORMAL pages
#   "g-recaptcha", "hcaptcha" - normal pages carry them for login/apply forms
#   "access denied" in body text - can appear in a job description
_BLOCK_TITLES = (
    "just a moment",
    "attention required! | cloudflare",
    "access denied",
    "please wait while we verify",
    "verifying you are human",
    "are you a robot",
    "security check",
    "pardon our interruption",
    "request rejected",
)
_BLOCK_MARKERS = (
    "cf-browser-verification",
    "cf_chl_opt",                         # Cloudflare challenge / Turnstile page
    "/cdn-cgi/challenge-platform/h/",     # challenge page (normal pages: /scripts/jsd/)
    "cf-error-details",                   # "Sorry, you have been blocked" (1020)
    "sorry, you have been blocked",
    "_incapsula_resource",
    "px-captcha",
    "errors.edgesuite.net",               # Akamai "Access Denied" reference
)
_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)


def parse_retry_after(value: str | None) -> float | None:
    """Retry-After is either seconds or an HTTP date. None if absent/garbage."""
    if not value:
        return None
    value = value.strip()
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(value)
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        return max(0.0, (when - datetime.now(timezone.utc)).total_seconds())
    except (TypeError, ValueError, IndexError, OverflowError):
        return None


def looks_like_challenge(html: str | None) -> bool:
    """True only for an actual block / challenge page (see markers above)."""
    if not html:
        return False
    head = html[:30000]
    m = _TITLE_RE.search(head)
    title = re.sub(r"\s+", " ", m.group(1)).strip().lower() if m else ""
    if title and any(title.startswith(t) or t == title for t in _BLOCK_TITLES):
        return True
    low = head.lower()
    return any(marker in low for marker in _BLOCK_MARKERS)


def raise_if_blocked(portal: str, response: Any) -> None:
    """Raise PortalBlocked for 429 always, and for 403/503 challenge pages.

    A plain 5xx (server trouble) or 404 is NOT a block - normal retry rules.
    """
    status = int(getattr(response, "status_code", 0) or 0)
    headers = getattr(response, "headers", None) or {}
    if status == 429:
        raise PortalBlocked(
            f"{portal}: HTTP 429 Too Many Requests",
            retry_after=parse_retry_after(headers.get("Retry-After")),
        )
    if status == 403:
        raise PortalBlocked(f"{portal}: HTTP 403 Forbidden")
    if status == 503:
        text = getattr(response, "text", "") or ""
        if looks_like_challenge(text):
            raise PortalBlocked(
                f"{portal}: HTTP 503 challenge page",
                retry_after=parse_retry_after(headers.get("Retry-After")),
            )
