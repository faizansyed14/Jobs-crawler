"""GulfTalent - the whole job feed via its JSON API, Gulf jobs only.

`/api/jobs/search` returns every live job (about 20,000) with structured city,
country, industry and job category, `page_size` per request. Filters are not
supported and the feed is not sorted newest-first, so each crawl reads the
feed to the end (about 40 requests) and keeps the six GCC countries. There is
no duplicate auto-stop here: stopping early would miss new jobs placed later
in the feed.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from html import unescape
from typing import Any, Iterator
from urllib.parse import urljoin

from config.portals import GulfTalentConfig
from core import gulf, live_status
from core.robots import RobotsGuard
from extractors.base import JobListing, PortalBlocked
from extractors.feed import FeedExtractor
from extractors.gulftalent_client import GulfTalentAPIClient

logger = logging.getLogger(__name__)

_ISO_TO_COUNTRY = {
    "AE": "uae", "SA": "saudi-arabia", "QA": "qatar",
    "KW": "kuwait", "BH": "bahrain", "OM": "oman",
}
SEGMENT = "feed"


def _text(value: Any) -> str:
    return unescape(str(value or "")).strip()


def _posted(value: Any) -> datetime | None:
    try:
        dt = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def _company(data: dict[str, Any]) -> str:
    """GulfTalent shows the placeholder "Global Corporation" for about half its
    jobs (live-checked); the real employer is then in jb_company_name."""
    shown = _text(data.get("company_name"))
    real = _text(data.get("jb_company_name"))
    if real and (not shown or shown.lower() == "global corporation"):
        return real
    return shown or real or "Confidential"


class GulfTalentExtractor(FeedExtractor):
    portal_name = "gulftalent"
    duplicate_stop = False  # feed is not newest-first - always read to the end
    max_unit_minutes = 90.0

    def __init__(
        self,
        locations: list[str] | None = None,
        *,
        config: GulfTalentConfig | None = None,
        max_pages: int | None = None,
    ) -> None:
        super().__init__(max_pages=max_pages)
        self.config = config or GulfTalentConfig()
        if locations:
            self.config.resolve_locations(locations)  # only "gulf" is valid
        self.api = GulfTalentAPIClient(self.config)
        if not RobotsGuard(self.config.robots_url).allowed(self.config.search_url):
            raise RuntimeError(f"robots allowlist blocks {self.config.search_url}")
        self.skipped_non_gulf = 0

    def fetch_listings(self) -> Iterator[JobListing]:
        live_status.update_progress(
            phase="warming_up", message="Warming GulfTalent session",
            locations_total=1, log="Warming GulfTalent session",
        )
        self.api.warmup()
        self._warmup_pause()

        size = self.config.page_size
        step = size - self.config.page_overlap
        yielded: set[str] = set()  # pages overlap on purpose
        total: int | None = None
        failures = 0
        page = 1
        while True:
            self._check_cancel()
            offset = (page - 1) * step
            live_status.update_progress(
                phase="fetching",
                message=f"GulfTalent feed · {self._page_label(page)}"
                + (f" · {offset:,}/{total:,} jobs" if total else ""),
                location="gulf", location_index=1, locations_total=1, page=page,
                log=f"GET feed offset={offset} limit={size}",
            )
            try:
                payload = self.api.fetch_page(offset)
                failures = 0
                self.rate_limiter.on_success()
            except PortalBlocked:
                raise  # the orchestrator decides (pause + confirm, or stop)
            except Exception as exc:  # noqa: BLE001
                failures += 1
                logger.warning("GulfTalent feed offset %s failed: %s", offset, exc)
                if failures >= self.settings.max_consecutive_failures:
                    raise RuntimeError(f"GulfTalent feed: {failures} failures in a row ({exc})") from exc
                self._retry_backoff()
                continue

            total = int(payload.get("total_results") or 0) or total
            rows = [r for r in payload["positions"] if isinstance(r, dict)]
            self.pages_crawled += 1
            for raw in rows:
                job = self._normalize(raw)
                if job is not None and job.job_id not in yielded:
                    yielded.add(job.job_id)
                    yield job

            # A short page alone is not the end (feeds can return a few rows
            # less mid-way); the reported total or an empty page is.
            reached_end = not rows or (total and offset + len(rows) >= total) or (
                not total and len(rows) < size
            )
            if reached_end or (self.max_pages and page >= self.max_pages):
                live_status.update_progress(
                    log=f"GulfTalent feed done: {offset + len(rows):,} read, "
                    f"{self.skipped_non_gulf:,} outside the Gulf skipped"
                )
                return
            self._page_gap(f"after GulfTalent {self._page_label(page)}")
            page += 1

    def _normalize(self, data: dict[str, Any]) -> JobListing | None:
        job_id = str(data.get("id") or "").strip()
        title = _text(data.get("title"))
        posted_at = _posted(data.get("posted_date"))
        if not job_id or not title or posted_at is None:
            return None
        parts = data.get("location_parts") or {}
        country = _ISO_TO_COUNTRY.get(str(parts.get("iso_code") or "").upper()) or gulf.country_of(
            parts.get("country_name")
        )
        if country is None:
            self.skipped_non_gulf += 1
            return None
        city_slug = str(parts.get("city_slug") or "")
        if city_slug in gulf.GULF_CITIES and gulf.GULF_CITIES[city_slug].country == country:
            search_location = city_slug
        else:
            search_location, _ = gulf.resolve(parts.get("city_name"), country_hint=country)
        category = data.get("job_category") or {}
        link = str(data.get("link") or "")
        if link and not link.startswith("http"):
            link = urljoin(self.config.base_url + "/", link.lstrip("/"))
        return JobListing(
            source_portal=self.portal_name,
            job_id=job_id,
            title=title,
            company_name=_company(data),
            location=_text(data.get("location")),
            url=link or f"{self.config.base_url}/jobs/{job_id}",
            salary=self._salary(data),
            posted_at=posted_at,
            search_location=search_location or country,
            country=country,
            industry=_text(data.get("industry_name_standard") or data.get("industry_name_short")) or None,
            function_hint=_text(category.get("cat_name")) if isinstance(category, dict) else None,
            segment=SEGMENT,
        )

    @staticmethod
    def _salary(data: dict[str, Any]) -> str:
        if not data.get("isSalaryPublic"):
            return ""
        lo, hi = data.get("minSalary"), data.get("maxSalary")
        cur = str(data.get("salaryCurrency") or "").strip()
        nums = [str(v) for v in (lo, hi) if v not in (None, "", 0, "0")]
        return f"{' - '.join(nums)} {cur}".strip() if nums else ""

    def close(self) -> None:
        self.api.close()
