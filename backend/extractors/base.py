from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime, timezone
from typing import Iterator, Optional

from pydantic import BaseModel, field_validator


class JobListing(BaseModel):
    """Minimal job record from any portal extractor."""

    source_portal: str
    job_id: str
    title: str
    company_name: str
    location: str = ""
    url: str
    salary: str = ""
    posted_at: datetime
    # City key (core.gulf) - or the country key when the city is unknown.
    search_location: Optional[str] = None
    industry: Optional[str] = None
    country: Optional[str] = None  # core.gulf country key
    is_promoted: bool = False
    # Not stored - inputs for the ICT / non-ICT classifier (core.sector).
    function_hint: Optional[str] = None  # portal's job-function category
    skills: Optional[str] = None         # comma-separated skills, if listed
    # Not stored - the listing this row came from (e.g. "uae" feed, a Bayt
    # city+category). The duplicate auto-stop counts per segment.
    segment: Optional[str] = None

    @field_validator("posted_at")
    @classmethod
    def ensure_aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)


class CrawlCancelled(Exception):
    """Raised inside fetch_listings() when the user cancels a running crawl."""


class PortalBlocked(Exception):
    """The portal clearly refused us (HTTP 429/403, CAPTCHA, Cloudflare wall).

    Never retried: retrying a site that is refusing our IP only makes the block
    longer and wider (the IP is shared). The orchestrator stops the portal  - 
    for the rest of the run and for PORTAL_BLOCK_HOURS - or, for a 429 with a
    short Retry-After, pauses it exactly that long once.
    """

    def __init__(self, reason: str, *, retry_after: float | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.retry_after = retry_after


class BaseExtractor(ABC):
    """Extractors yield jobs per *segment* (one location × one category).

    The orchestrator can call `request_skip_segment()` (e.g. too many known
    jobs in a row); the extractor then stops paging the current segment and
    continues with the next category / city instead of ending the whole unit.
    """

    portal_name: str
    skip_segment_requested: bool = False
    # False for feeds that are not sorted newest-first (GulfTalent): a run of
    # known jobs there says nothing about what is left, so never stop early.
    duplicate_stop: bool = True
    # True when each segment is newest-first by posted date and the segment key
    # is a country (Naukrigulf). The duplicate stop then waits until the feed
    # is older than the newest job stored before this run: employers "refresh"
    # old jobs to the top, so already-stored jobs there say nothing yet.
    date_sorted: bool = False
    # Per-unit time budget in minutes; None = the global default.
    max_unit_minutes: float | None = None

    def request_skip_segment(self) -> None:
        self.skip_segment_requested = True

    def consume_skip_segment(self) -> bool:
        if self.skip_segment_requested:
            self.skip_segment_requested = False
            return True
        return False

    @abstractmethod
    def fetch_listings(self) -> Iterator[JobListing]:
        """Yield listings newest-first for configured locations/industry."""

    def close(self) -> None:
        return None