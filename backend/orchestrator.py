from __future__ import annotations

import logging
import time
from collections import deque
from datetime import datetime, timezone
from dataclasses import dataclass, field

from sqlalchemy.exc import IntegrityError

from config.portals import API_FEED, feed_locations, get_portal_config
from config.settings import get_settings
from core import live_status, portal_blocks
from core.segment_resume import SegmentResume, segment_key
from database.db import init_db, session_scope
from database.models import CrawlRun
from database.repository import JobRepository, UpsertOutcome
from extractors.base import BaseExtractor, CrawlCancelled, JobListing, PortalBlocked
from extractors.bayt import BaytExtractor
from extractors.gulftalent import GulfTalentExtractor
from extractors.naukrigulf import NaukrigulfExtractor

logger = logging.getLogger(__name__)
_settings = get_settings()


class DuplicateStopTracker:
    """Auto-stop paging a segment (a Naukrigulf country feed, a Bayt city ×
    category) once it is only returning jobs we already had before this run.

    Every job is stored; only the *stop decision* is affected. Per job:
      new                              → streak = 0
      known from an earlier run        → streak + 1
      neutral (streak unchanged):
        - promoted / featured / sponsored (portal flag)
        - repeated inside this segment (pinned cards on every page)
        - first stored earlier in THIS run by another city/category
    After `threshold` known jobs in a row the segment is skipped and the
    extractor moves on to its next category / city (never the whole unit).
    Extractors with `duplicate_stop = False` (unsorted feeds) are only stored
    and counted - never stopped early, and no resume bookkeeping.

    A segment cut off in an earlier crawl (timeout / block / cancel / crash)
    gets `threshold + jobs it had already yielded` instead, so this crawl
    reads through what it stored last time and continues past that point.
    """

    _CHECKPOINT_EVERY = 25  # jobs; progress saved for crash recovery

    def __init__(
        self,
        repo: JobRepository,
        threshold: int,
        *,
        run_started_at: datetime | None = None,
    ) -> None:
        self.repo = repo
        self.threshold = max(1, int(threshold))
        self.run_started_at = run_started_at
        self.streak = 0
        self.segment: str | None = None
        self.enabled = True
        self.date_sorted = False
        self.seg_cutoff: datetime | None = None
        self.segment_ids: set[str] = set()
        self.stats = {"new": 0, "known": 0, "promoted": 0, "repeat": 0, "this_run": 0}
        self.resume = SegmentResume()
        self.seg_key: str | None = None
        self.seg_threshold = self.threshold

    def reset(self, *, enabled: bool = True, date_sorted: bool = False) -> None:
        self.enabled = enabled
        self.date_sorted = date_sorted
        self.seg_cutoff = None
        self.streak = 0
        self.segment = None
        self.segment_ids = set()
        self.seg_key = None
        self.seg_threshold = self.threshold

    def unit_finished(self, *, complete: bool) -> None:
        """Call when a unit ends. complete=False: it was cut off mid-segment."""
        if self.seg_key is None:
            return
        if complete:
            self.resume.done(self.seg_key)
        else:
            self.resume.mark(self.seg_key, len(self.segment_ids))

    def _enter_segment(self, job: JobListing) -> None:
        seg = job.segment or f"{job.search_location or ''}|{job.industry or ''}"
        if seg != self.segment:
            if self.seg_key is not None:
                # Moving on means the previous segment ended normally
                # (last page / empty page / duplicate stop).
                self.resume.done(self.seg_key)
            self.segment = seg
            self.streak = 0
            self.segment_ids = set()
            if not self.enabled:
                return
            self.seg_key = segment_key(job.source_portal, seg)
            self.seg_cutoff = (
                self.repo.newest_posted_before(job.source_portal, seg, self.run_started_at)
                if self.date_sorted and self.run_started_at is not None
                else None
            )
            extra = self.resume.extra(self.seg_key)
            self.seg_threshold = self.threshold + extra
            if extra:
                live_status.update_progress(
                    log=(
                        f"Resuming unfinished {_seg_label(seg)}: "
                        f"reading past {extra} jobs stored last time"
                    )
                )
            # Recorded as unfinished until it ends normally - survives a crash.
            self.resume.mark(self.seg_key, 0)

    def ingest(self, job: JobListing, result: CrawlResult) -> bool:
        """Store one job. Returns True when the current segment should stop."""
        self._enter_segment(job)
        result.jobs_found += 1
        repeated = job.job_id in self.segment_ids
        self.segment_ids.add(job.job_id)
        if self.seg_key and len(self.segment_ids) % self._CHECKPOINT_EVERY == 0:
            self.resume.mark(self.seg_key, len(self.segment_ids))
        try:
            outcome = self.repo.upsert_job(job, run_started_at=self.run_started_at)
            # Commit per job: a crash keeps everything stored so far, the UI
            # sees jobs live, and no write lock is held between pages.
            self.repo.session.commit()
        except IntegrityError:
            # Same job stored concurrently (duplicate key) - it exists already.
            self.repo.session.rollback()
            outcome = UpsertOutcome.SEEN_THIS_RUN
        inserted = outcome == UpsertOutcome.NEW
        if inserted:
            result.jobs_new += 1
        live_status.bump_jobs(found=1, new=1 if inserted else 0)

        if inserted:
            self.stats["new"] += 1
            self.streak = 0
        elif job.is_promoted:
            self.stats["promoted"] += 1  # pinned ads are old by nature
        elif repeated:
            self.stats["repeat"] += 1  # same card on several pages
        elif outcome == UpsertOutcome.SEEN_THIS_RUN:
            self.stats["this_run"] += 1  # overlap with another unit, not "old"
        else:
            self.stats["known"] += 1
            self.streak += 1

        if (
            self.enabled
            and self.streak >= self.seg_threshold
            # date-sorted feed: only once we are past what earlier runs had
            and (self.seg_cutoff is None or job.posted_at <= self.seg_cutoff)
        ):
            result.stop_reason = "duplicate_streak"
            where = _seg_label(self.segment or "")
            live_status.update_progress(
                phase="waiting",
                message=(
                    f"Auto-stop {where}: {self.streak} already-stored jobs in a row "
                    "(promoted/pinned ignored)"
                ),
                why=(
                    "Everything after this point was collected on an earlier run; "
                    "moving on to the next category / city."
                ),
                log=f"Duplicate streak {self.streak}/{self.seg_threshold}: next segment ({where})",
            )
            self.streak = 0
            return True
        return False


def _seg_label(seg: str) -> str:
    return " · ".join(x for x in seg.split("|") if x)


def _ingest_listings(
    extractor: BaseExtractor,
    repo: JobRepository,
    result: CrawlResult,
    tracker: DuplicateStopTracker,
    *,
    deadline: float | None = None,
) -> bool:
    """Store every job the extractor yields. Returns True if the time budget ran out.

    A duplicate auto-stop only skips the current segment: the extractor
    continues with its next category / city (Bayt units carry several).
    """
    for job in extractor.fetch_listings():
        if tracker.ingest(job, result):
            extractor.request_skip_segment()
        if deadline is not None and time.monotonic() > deadline:
            return True
    return False


@dataclass
class CrawlResult:
    portal: str
    locations: list[str]
    industry: str | None
    industries: list[str] = field(default_factory=list)
    jobs_found: int = 0
    jobs_new: int = 0
    pages_crawled: int = 0
    stop_reason: str = "completed"
    extraction_method: str = "api"
    error: str | None = None
    success: bool = True


@dataclass(frozen=True)
class CrawlUnit:
    """The atomic crawl step: one Bayt city × category, one Naukrigulf
    country feed, or the whole GulfTalent feed (location "gulf")."""

    portal: str
    location: str
    industry: str
    # Optional: several categories handled by one extractor (Bayt single-portal).
    industries: tuple[str, ...] | None = None

    @property
    def label(self) -> str:
        if self.industries and len(self.industries) > 1:
            return f"{len(self.industries)} industries"
        return self.industry


def build_extractor(
    portal: str,
    locations: list[str],
    industry: str | None,
    max_pages: int | None = None,
    *,
    industries: list[str] | None = None,
) -> BaseExtractor:
    key = portal.strip().lower().replace(" ", "").replace("_", "").replace("-", "")
    if key in {"naukrigulf", "naukri"}:
        return NaukrigulfExtractor(locations=locations, max_pages=max_pages)
    if key in {"gulftalent", "gulftalentcom"}:
        return GulfTalentExtractor(locations=locations, max_pages=max_pages)
    if key in {"bayt", "baytcom"}:
        return BaytExtractor(
            locations=locations,
            industry=industry,
            industries=industries,
            max_pages=max_pages,
        )
    raise ValueError(f"Portal {portal!r} not implemented yet")


def _portal_key(portal: str) -> str:
    return portal.strip().lower().replace(" ", "").replace("_", "").replace("-", "")


def build_portal_units(
    portal: str,
    locations: list[str],
    industries: list[str] | None,
    *,
    all_industries: bool = False,
) -> list[CrawlUnit]:
    """City-major then industry units for one portal (skip unknown keys).

    Feed portals ignore industries: each feed returns every job (ICT and
    non-ICT), classified afterwards."""
    cfg = get_portal_config(portal)
    if cfg.mode == API_FEED:
        return [
            CrawlUnit(portal=portal, location=loc, industry="all")
            for loc in feed_locations(portal, locations)
        ]
    valid_locs = [k for k in locations if _normalize_loc(k) in cfg.locations]
    if not valid_locs:
        return []

    if all_industries or not industries:
        ind_keys = list(cfg.industries.keys())
    else:
        ind_keys = []
        for raw in industries:
            try:
                resolved = cfg.resolve_industry_keys(industry=raw, industries=None)
            except ValueError:
                continue
            for key in resolved:
                if key not in ind_keys:
                    ind_keys.append(key)
        if not ind_keys:
            return []

    # Bayt "it" already expands to the tech category set inside the extractor  - 
    # don't schedule those sub-keys as separate units when "it" is present.
    if _portal_key(portal) in {"bayt", "baytcom"} and "it" in ind_keys:
        _IT_EXPAND = {
            "software",
            "cyber_security",
            "devops",
            "cloud_computing",
            "data_science",
            "artificial_intelligence",
            "network_engineering",
            "telecommunications",
            "it_support",
        }
        ind_keys = [k for k in ind_keys if k == "it" or k not in _IT_EXPAND]

    units: list[CrawlUnit] = []
    for loc in valid_locs:
        for ind in ind_keys:
            units.append(CrawlUnit(portal=portal, location=loc, industry=ind))
    return units


def _normalize_loc(raw: str) -> str:
    return raw.strip().lower().replace(" ", "-").replace("_", "-")


def interleave_portal_units(portal_queues: list[list[CrawlUnit]]) -> list[CrawlUnit]:
    """Round-robin across portals so load is spread: N→G→B→N→G→B…"""
    queues = [deque(q) for q in portal_queues if q]
    out: list[CrawlUnit] = []
    while any(queues):
        for q in queues:
            if q:
                out.append(q.popleft())
    return out


def build_distributed_schedule(
    portals: list[str],
    locations: list[str],
    industries: list[str] | None,
    *,
    all_industries: bool = False,
) -> list[CrawlUnit]:
    queues = [
        build_portal_units(
            portal,
            locations,
            industries,
            all_industries=all_industries,
        )
        for portal in portals
    ]
    return interleave_portal_units(queues)


@dataclass
class _PortalBreaker:
    """Per-portal circuit breaker for a sweep.

    A CAPTCHA / Cloudflare wall usually hits every request to that portal for a
    while. Instead of burning minutes per unit (curl → Chrome → SeleniumBase →
    retries) on hundreds of units, after N failed units in a row the portal is
    paused for a cool-down while the other portals keep crawling. After
    `max_trips` pauses its remaining units are skipped for this run.

    That is for unclear failures (timeouts, crashes, odd HTML). A CLEAR block
    (PortalBlocked: 429/403/CAPTCHA) disables the portal at once and records
    it in portal_blocks, so later crawls skip it too until it expires. A 429
    with a short Retry-After is obeyed once instead.
    """

    consecutive_failures: int = 0
    trips: int = 0
    cooldown_until: float = 0.0
    disabled: bool = False
    skipped_units: int = 0
    block_reason: str = ""
    # Clear-block pauses so far this run (Retry-After waits or confirm pauses).
    # The next clear block after a pause, with no successful unit in between,
    # is a confirmed block. More than 2 pauses in one run → confirmed too.
    block_pauses: int = 0
    probing: bool = False
    checked_saved_block: bool = False


def _wait_cancellable(seconds: float, message: str) -> None:
    deadline = time.monotonic() + seconds
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        if live_status.is_cancel_requested():
            raise CrawlCancelled("Cancelled by user")
        live_status.update_progress(
            phase="waiting",
            message=message,
            delay_seconds=round(seconds, 1),
            delay_remaining=round(remaining, 1),
            delay_reason="portal cool-down",
        )
        time.sleep(min(2.0, remaining))


def _safe_commit(repo: JobRepository) -> None:
    """Persist this unit's jobs now - a crash later must not lose them."""
    try:
        repo.session.commit()
    except Exception:  # noqa: BLE001
        logger.exception("Commit failed: rolling back this unit's pending rows")
        repo.session.rollback()


def _run_units(
    *,
    units: list[CrawlUnit],
    max_pages: int | None,
    result: CrawlResult,
    run_label: str,
) -> None:
    threshold = max(1, int(_settings.portal_failure_threshold))
    cooldown = max(0.0, float(_settings.portal_cooldown_minutes) * 60)
    max_trips = max(1, int(_settings.portal_max_trips))
    retry_after_max = max(0.0, float(_settings.portal_retry_after_max_minutes) * 60)
    confirm_pause = max(1.0, float(_settings.portal_block_confirm_minutes) * 60)
    unit_budget = max(60.0, float(_settings.unit_max_minutes) * 60)

    with session_scope() as session:
        repo = JobRepository(session)
        run = repo.start_run(result.portal, result.locations, run_label)
        session.commit()  # the run row is visible (and survives) immediately
        run_id = run.id
        dup_tracker = DuplicateStopTracker(
            repo,
            _settings.duplicate_stop_streak,
            # whole seconds: SQLite stores first_seen_at without microseconds
            run_started_at=datetime.now(timezone.utc).replace(microsecond=0),
        )
        breakers: dict[str, _PortalBreaker] = {}
        queue: deque[CrawlUnit] = deque(units)
        total_units = len(units)
        done = 0
        failed_units = 0
        final_status = "success"

        try:
            while queue:
                if live_status.is_cancel_requested():
                    raise CrawlCancelled("Cancelled by user")
                unit = queue.popleft()
                br = breakers.setdefault(unit.portal, _PortalBreaker())

                if not br.checked_saved_block:
                    br.checked_saved_block = True
                    until = portal_blocks.blocked_until(unit.portal)
                    if until is not None:
                        br.disabled = True
                        br.block_reason = (
                            f"blocked earlier, skipped until {until:%Y-%m-%d %H:%M} UTC"
                        )
                        msg = (
                            f"{unit.portal} refused us recently: skipping it "
                            f"until {until:%Y-%m-%d %H:%M} UTC (clear it in the "
                            "UI to retry sooner); other portals continue"
                        )
                        logger.warning(msg)
                        live_status.update_progress(log=msg)

                if br.disabled:
                    br.skipped_units += 1
                    done += 1
                    continue

                now = time.monotonic()
                if now < br.cooldown_until:
                    others_ready = any(
                        not breakers.get(u.portal, _PortalBreaker()).disabled
                        and breakers.get(u.portal, _PortalBreaker()).cooldown_until <= now
                        for u in queue
                    )
                    if others_ready:
                        queue.append(unit)  # come back to it after the others
                        continue
                    _wait_cancellable(
                        br.cooldown_until - now,
                        f"{unit.portal} paused after repeated blocks: "
                        "waiting for cool-down before retrying",
                    )

                done += 1
                live_status.update_progress(
                    phase="location",
                    message=(
                        f"Unit {done}/{total_units}: {unit.portal} · "
                        f"{unit.location} · {unit.label}"
                    ),
                    industry=unit.label,
                    location=unit.location,
                    log=(
                        f"Unit {done}/{total_units} to "
                        f"{unit.portal}/{unit.location}/{unit.label}"
                    ),
                )
                extractor = build_extractor(
                    unit.portal,
                    [unit.location],
                    unit.industry,
                    max_pages=max_pages,
                    industries=list(unit.industries or (unit.industry,)),
                )
                dup_tracker.reset(
                    enabled=getattr(extractor, "duplicate_stop", True),
                    date_sorted=getattr(extractor, "date_sorted", False),
                )
                unit_minutes = getattr(extractor, "max_unit_minutes", None)
                budget = unit_minutes * 60 if unit_minutes else unit_budget
                try:
                    timed_out = _ingest_listings(
                        extractor, repo, result, dup_tracker,
                        deadline=time.monotonic() + budget,
                    )
                    dup_tracker.unit_finished(complete=not timed_out)
                    if timed_out:
                        live_status.update_progress(
                            log=(
                                f"Unit time limit ({budget / 60:g} min) "
                                f"reached: moving on: {unit.portal}/{unit.location}"
                            ),
                        )
                    br.consecutive_failures = 0
                    br.probing = False  # the portal answered normally again
                except CrawlCancelled:
                    dup_tracker.unit_finished(complete=False)
                    raise
                except PortalBlocked as blocked:
                    dup_tracker.unit_finished(complete=False)
                    ra = blocked.retry_after
                    long_wait = ra is not None and ra > retry_after_max
                    if not br.probing and not long_wait and br.block_pauses < 2:
                        # First clear block: pause, then redo this unit as a
                        # probe. One odd 403 / challenge must not stop the
                        # portal for a day. A Retry-After is obeyed exactly.
                        pause = max(5.0, ra) if ra is not None else confirm_pause
                        br.block_pauses += 1
                        br.probing = True
                        br.cooldown_until = time.monotonic() + pause
                        queue.append(unit)
                        done -= 1
                        msg = (
                            f"{unit.portal} refused a request ({blocked.reason}): "
                            f"pausing it {pause / 60:.1f} min, then one retry to "
                            "confirm; other portals continue"
                        )
                    else:
                        failed_units += 1
                        br.disabled = True
                        br.skipped_units += 1
                        until = portal_blocks.block(unit.portal, blocked.reason)
                        # Saved browser cookies may be what is flagged - start
                        # the next attempt (after the block) with a clean profile.
                        portal_blocks.reset_browser_profile(unit.portal)
                        br.block_reason = (
                            f"{blocked.reason}; skipped until {until:%Y-%m-%d %H:%M} UTC"
                        )
                        msg = (
                            f"{unit.portal} is refusing us ({blocked.reason}): "
                            f"confirmed, stopped; skipped until "
                            f"{until:%Y-%m-%d %H:%M} UTC. Other portals continue."
                        )
                    logger.warning(msg)
                    live_status.update_progress(message=msg, log=msg)
                except Exception as unit_exc:  # noqa: BLE001
                    dup_tracker.unit_finished(complete=False)
                    # One unit's failure (CAPTCHA, Cloudflare, timeout, parse
                    # error) never aborts the run - log it and move on.
                    failed_units += 1
                    br.consecutive_failures += 1
                    logger.warning(
                        "Unit %s/%s (%s/%s/%s) failed: skipping: %s",
                        done, total_units, unit.portal, unit.location,
                        unit.label, unit_exc,
                    )
                    live_status.update_progress(
                        message=(
                            f"Unit failed ({unit.portal}/{unit.location}/"
                            f"{unit.label}): skipping: {unit_exc}"
                        ),
                        log=f"Unit failed, skipping: {str(unit_exc)[:300]}",
                    )
                    if br.consecutive_failures >= threshold:
                        br.consecutive_failures = 0
                        br.trips += 1
                        if br.trips >= max_trips:
                            br.disabled = True
                            msg = (
                                f"{unit.portal} blocked repeatedly: skipping its "
                                "remaining units this run, other portals continue"
                            )
                        else:
                            br.cooldown_until = time.monotonic() + cooldown
                            msg = (
                                f"{unit.portal} looks blocked ({threshold} failed "
                                f"units in a row): pausing it "
                                f"{_settings.portal_cooldown_minutes:g} min, "
                                "other portals continue"
                            )
                        logger.warning(msg)
                        live_status.update_progress(log=msg)
                finally:
                    result.pages_crawled += getattr(extractor, "pages_crawled", 0)
                    result.extraction_method = getattr(
                        extractor, "last_extraction_method", result.extraction_method
                    )
                    try:
                        extractor.close()
                    except Exception:  # noqa: BLE001
                        logger.exception("Extractor close failed")
                    _safe_commit(repo)

            st = dup_tracker.stats
            summary = (
                f"Dedup summary: {st['new']} new · {st['known']} already stored · "
                f"{st['promoted']} promoted · {st['repeat']} repeated cards · "
                f"{st['this_run']} overlapping filters"
            )
            logger.info(summary)
            live_status.update_progress(log=summary)
            skipped = {p: b.skipped_units for p, b in breakers.items() if b.disabled}
            if skipped:
                result.stop_reason = "portal_blocked"
                result.error = "Skipped (blocked): " + ", ".join(
                    f"{p} {n} units"
                    + (f" ({breakers[p].block_reason})" if breakers[p].block_reason else "")
                    for p, n in skipped.items()
                )
                final_status = "partial"
            elif result.jobs_found == 0 and failed_units == 0:
                result.stop_reason = "no_jobs"
            if failed_units and total_units and failed_units == total_units:
                result.success = False
                result.error = result.error or "Every unit failed"
                final_status = "error"
            for portal in {u.portal for u in units}:
                repo.update_crawl_state(
                    portal,
                    success=not breakers.get(portal, _PortalBreaker()).disabled,
                    error=result.error,
                    locations=result.locations,
                    industry=run_label,
                    new_count=result.jobs_new,
                )
        except CrawlCancelled:
            result.success = True
            result.stop_reason = "cancelled"
            final_status = "cancelled"
            logger.info(
                "Crawl cancelled: found=%s pages=%s",
                result.jobs_found, result.pages_crawled,
            )
        except Exception as exc:  # noqa: BLE001
            result.success = False
            result.error = str(exc)
            result.stop_reason = "error"
            final_status = "error"
            logger.exception("Crawl failed: %s", exc)
            session.rollback()
        finally:
            run_row = session.get(CrawlRun, run_id)
            if run_row is not None:
                repo.finish_run(
                    run_row,
                    jobs_found=result.jobs_found,
                    jobs_new=result.jobs_new,
                    pages_crawled=result.pages_crawled,
                    stop_reason=result.stop_reason,
                    extraction_method=result.extraction_method,
                    error_message=result.error,
                    status=final_status,
                )
            _safe_commit(repo)


def run_crawl(
    *,
    portal: str = "naukrigulf",
    locations: list[str],
    industry: str | None = "it",
    industries: list[str] | None = None,
    max_pages: int | None = None,
) -> CrawlResult:
    """Crawl one portal - locations × industries sequentially (feed portals:
    one unit per country feed, industries ignored)."""
    init_db()
    cfg = get_portal_config(portal)
    if cfg.mode == API_FEED:
        industry_keys = ["all"]
    else:
        industry_keys = cfg.resolve_industry_keys(
            industry=industry, industries=industries
        )
    industry_label = (
        industry_keys[0]
        if len(industry_keys) == 1
        else f"{len(industry_keys)} industries"
    )
    result = CrawlResult(
        portal=portal,
        locations=locations,
        industry=industry_label,
        industries=industry_keys,
    )
    live_status.reset_for_crawl(locations, industry_label, max_pages)

    if _portal_key(portal) in {"bayt", "baytcom"}:
        # Bayt: one unit per city carrying every selected category, so a single
        # extractor (and one reused Chrome) handles all categories of a city.
        units = [
            CrawlUnit(
                portal=portal,
                location=loc,
                industry=industry_keys[0],
                industries=tuple(industry_keys),
            )
            for loc in locations
            if _normalize_loc(loc) in cfg.locations
        ]
    else:
        units = build_portal_units(
            portal, locations, industry_keys, all_industries=False
        )
    _run_units(
        units=units,
        max_pages=max_pages,
        result=result,
        run_label=industry_label,
    )
    _finish(result, industry_keys)
    return result


def run_distributed_crawl(
    *,
    portals: list[str],
    locations: list[str],
    industries: list[str] | None = None,
    all_industries: bool = False,
    max_pages: int | None = None,
) -> CrawlResult:
    """Round-robin portals: Naukri unit → GulfTalent unit → Bayt unit → …

    Spreads load so no single portal gets every city/industry in a row.
    Bayt units are one city + one category (its 'it' expands tech categories
    inside that unit); Naukrigulf units are country feeds and GulfTalent is a
    single Gulf feed - both return every job, so industries do not apply.
    """
    init_db()
    normalized: list[str] = []
    for raw in portals:
        key = _portal_key(raw)
        if key in {"naukri", "naukrigulf"}:
            name = "naukrigulf"
        elif key in {"gulftalent", "gulftalentcom"}:
            name = "gulftalent"
        elif key in {"bayt", "baytcom"}:
            name = "bayt"
        else:
            name = raw.strip().lower()
        if name not in normalized:
            get_portal_config(name)  # validate
            normalized.append(name)

    units = build_distributed_schedule(
        normalized,
        locations,
        industries,
        all_industries=all_industries,
    )
    if not units:
        raise ValueError(
            "No crawl units: check that selected cities/industries exist "
            "on at least one selected portal"
        )

    label = (
        f"distributed · {len(normalized)} portals · {len(units)} units"
    )
    result = CrawlResult(
        portal="+".join(normalized),
        locations=locations,
        industry=label,
        industries=industries or [],
    )
    live_status.reset_for_crawl(locations, label, max_pages)
    live_status.update_progress(
        log=(
            f"Distributed schedule: {len(units)} units interleaved across "
            f"{', '.join(normalized)}"
        ),
    )
    _run_units(units=units, max_pages=max_pages, result=result, run_label=label)
    _finish(result, industries or [])
    return result


def _finish(result: CrawlResult, industry_keys: list[str]) -> None:
    body = {
        "portal": result.portal,
        "locations": result.locations,
        "industry": result.industry,
        "industries": result.industries or industry_keys,
        "jobs_found": result.jobs_found,
        "jobs_new": result.jobs_new,
        "pages_crawled": result.pages_crawled,
        "stop_reason": result.stop_reason,
        "extraction_method": result.extraction_method,
        "success": result.success,
        "error": result.error,
    }
    live_status.finish(
        result=body,
        error=result.error if not result.success else None,
    )
    logger.info(
        "Crawl done portal=%s found=%s new=%s pages=%s reason=%s",
        result.portal,
        result.jobs_found,
        result.jobs_new,
        result.pages_crawled,
        result.stop_reason,
    )
