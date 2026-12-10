"""Naukrigulf - every job in the selected Gulf countries via the search API.

One segment per country (Location=uae, saudi-arabia, …), 50 jobs per request,
newest first. Because results are newest first, the duplicate auto-stop ends a
country once it reaches jobs stored by earlier crawls, so later crawls only
read what is new (a few requests), while the first crawl reads everything.
"""
from __future__ import annotations

import logging
from typing import Any, Iterator
from urllib.parse import urljoin

from config.portals import LocationDef, NaukrigulfConfig
from core import gulf, live_status
from core.date_parser import parse_unix_timestamp
from core.robots import RobotsGuard
from extractors.api_client import NaukrigulfAPIClient
from extractors.base import JobListing, PortalBlocked
from extractors.feed import FeedExtractor

logger = logging.getLogger(__name__)


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in {"1", "true", "yes", "y"}


def _salary_text(data: dict[str, Any]) -> str:
    comp = data.get("compensation") or {}
    if isinstance(comp, dict):
        # The API has used both spellings (MinCtc / minCtc).
        comp = {str(k).lower(): v for k, v in comp.items()}
    if isinstance(comp, dict) and not _as_bool(comp.get("isctchidden")):
        parts = [
            str(comp.get(k)).strip()
            for k in ("minctc", "maxctc")
            if comp.get(k) not in (None, "", True, "true")
        ]
        if parts:
            return " - ".join(parts)
    return str(data.get("salary") or "").strip()


class NaukrigulfExtractor(FeedExtractor):
    portal_name = "naukrigulf"
    # A full first crawl of the UAE is ~370 requests; allow it to finish.
    max_unit_minutes = 150.0
    date_sorted = True

    def __init__(
        self,
        locations: list[str],
        *,
        config: NaukrigulfConfig | None = None,
        max_pages: int | None = None,
    ) -> None:
        super().__init__(max_pages=max_pages)
        self.config = config or NaukrigulfConfig()
        self.countries: list[LocationDef] = self.config.resolve_locations(locations)
        self.api = NaukrigulfAPIClient(self.config)
        if not RobotsGuard(self.config.robots_url).allowed(self.config.search_url):
            raise RuntimeError(f"robots allowlist blocks {self.config.search_url}")

    def _last_page(self, total: int | None) -> int:
        """Pages to read for a country: the feed's end, the API's offset cap,
        or max_pages - whichever comes first."""
        size = self.config.page_size
        step = size - self.config.page_overlap
        cap = (self.config.max_offset - 1) // step + 1  # API: offset < max_offset
        if total:
            cap = min(cap, 1 if total <= size else -(-(total - size) // step) + 1)
            if total > self.config.max_offset:
                logger.warning(
                    "Naukrigulf has %s jobs here but the API stops at offset %s: "
                    "the oldest %s cannot be reached",
                    total, self.config.max_offset, total - self.config.max_offset,
                )
        return min(cap, self.max_pages) if self.max_pages else cap

    def fetch_listings(self) -> Iterator[JobListing]:
        live_status.update_progress(
            phase="warming_up",
            message="Warming Naukrigulf session",
            locations_total=len(self.countries),
            log="Warming Naukrigulf session",
        )
        self.api.warmup(location=self.countries[0].api_value)
        self._warmup_pause()

        for idx, country in enumerate(self.countries, start=1):
            self._check_cancel()
            if idx > 1:
                self._segment_gap(f"Gap before {country.label}")
            yield from self._country(country, idx)

    def _country(self, country: LocationDef, idx: int) -> Iterator[JobListing]:
        last_page: int | None = None
        failures = 0
        page = 1
        step = self.config.page_size - self.config.page_overlap
        yielded: set[str] = set()  # pages overlap on purpose
        while last_page is None or page <= last_page:
            self._check_cancel()
            live_status.update_progress(
                phase="fetching",
                message=f"Naukrigulf · {country.label} · {self._page_label(page)}",
                location=country.key,
                location_index=idx,
                locations_total=len(self.countries),
                page=page,
                log=f"GET search {country.api_value} {self._page_label(page)}",
            )
            try:
                payload = self.api.search_jobs(
                    location=country.api_value, page=page, offset=(page - 1) * step
                )
                failures = 0
                self.rate_limiter.on_success()
                self.last_extraction_method = self.api.last_method
            except PortalBlocked:
                raise  # the orchestrator decides (pause + confirm, or stop)
            except Exception as exc:  # noqa: BLE001
                failures += 1
                logger.warning("Naukrigulf %s page %s failed: %s", country.key, page, exc)
                if failures >= self.settings.max_consecutive_failures:
                    raise RuntimeError(
                        f"Naukrigulf {country.label}: {failures} failures in a row ({exc})"
                    ) from exc
                self._retry_backoff()
                continue

            if last_page is None:
                total = payload.get("totalJobsCount")
                last_page = self._last_page(int(total) if str(total or "").isdigit() else None)
                live_status.update_progress(
                    log=f"{country.label}: {total} jobs on Naukrigulf ({last_page} pages max)"
                )

            rows = [r for r in (payload.get("jobs") or []) if isinstance(r, dict)]
            self.pages_crawled += 1
            if not rows:
                break  # past the end of the feed

            for raw in rows:
                job = self._normalize(raw, country=country)
                if job is None or job.job_id in yielded:
                    continue
                yielded.add(job.job_id)
                yield job
                if self.skip_segment_requested:
                    break
            if self.consume_skip_segment():
                live_status.update_progress(
                    log=f"{country.label}: reached already-stored jobs: done"
                )
                break
            # Not len(rows) < page_size: the API sometimes returns 49 rows
            # mid-feed (live-checked), so only the total / an empty page end it.
            if page >= last_page:
                break
            self._page_gap(f"after {country.label} {self._page_label(page)}")
            page += 1

    def _normalize(self, data: dict[str, Any], *, country: LocationDef) -> JobListing | None:
        job_id = str(data.get("jobId") or "").strip()
        title = str(data.get("designation") or "").strip()
        posted_at = parse_unix_timestamp(data.get("latestPostedDate"))
        if not job_id or not title or posted_at is None:
            return None
        location = str(data.get("location") or "").strip()
        search_location, country_key = gulf.resolve(location, country_hint=country.key)
        if country_key is None:
            return None  # not a Gulf job
        company = data.get("company") or {}
        company_name = (
            str(company.get("name") or "").strip() if isinstance(company, dict) else str(company)
        ) or "Unknown"
        url = str(data.get("jdURL") or "")
        if url and not url.startswith("http"):
            url = urljoin(self.config.base_url + "/", url.lstrip("/"))
        return JobListing(
            source_portal=self.portal_name,
            job_id=job_id,
            title=title,
            company_name=company_name,
            location=location,
            url=url or f"{self.config.base_url}/job-{job_id}",
            salary=_salary_text(data),
            posted_at=posted_at,
            search_location=search_location,
            country=country_key,
            industry=None,
            skills=str(data.get("keywords") or "") or None,
            is_promoted=any(
                _as_bool(data.get(k))
                for k in ("isPremium", "isSponsoredJob", "isTopEmployer", "isFeaturedEmployer")
            ),
            segment=country.key,
        )

    def close(self) -> None:
        self.api.close()
