from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any

from sqlalchemy import Select, delete, desc, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from core import gulf
from core.job_fingerprint import job_content_fingerprint
from core.sector import classify
from database.filters import JobFilters
from database.models import CrawlRun, CrawlState, Job
from extractors.base import JobListing


class UpsertOutcome(str, Enum):
    NEW = "new"                      # never stored before
    KNOWN = "known"                  # stored by an earlier run
    SEEN_THIS_RUN = "seen_this_run"  # stored earlier in *this* run (other unit)


def _as_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


class JobRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def newest_posted_before(
        self, portal: str, country: str, before: datetime
    ) -> datetime | None:
        """Newest posted_at among a portal's jobs in `country` that were
        first stored before `before` (i.e. by earlier runs)."""
        value = self.session.execute(
            select(func.max(Job.posted_at)).where(
                Job.source_portal == portal,
                Job.country == country,
                Job.first_seen_at < before,
            )
        ).scalar()
        return _as_utc(value)

    def upsert_job(
        self, job: JobListing, *, run_started_at: datetime | None = None
    ) -> UpsertOutcome:
        """Insert a new job, or refresh an existing one (matched by job_id,
        else by content fingerprint). Tells the caller which case it was."""
        payload = self._to_row(job)
        fp = payload["content_fingerprint"]
        existing = self.session.execute(
            select(Job).where(
                Job.source_portal == job.source_portal,
                Job.job_id == job.job_id,
            )
        ).scalar_one_or_none()

        if existing is None:
            # Same title / company / place / day under a NEW job id: a re-listing
            # of a posting we have - unless that posting was also seen in this
            # run. Two ids live at the same time are two vacancies (live-checked:
            # GulfTalent lists e.g. 5 "Post-Doctoral Associate" posts at once).
            candidates = self.session.execute(
                select(Job)
                .where(
                    Job.source_portal == job.source_portal,
                    Job.content_fingerprint == fp,
                )
                .limit(5)
            ).scalars().all()
            for cand in candidates:
                seen = _as_utc(cand.last_seen_at)
                if run_started_at is None or seen is None or seen < run_started_at:
                    existing = cand
                    break

        if existing:
            first_seen = _as_utc(existing.first_seen_at)
            outcome = (
                UpsertOutcome.SEEN_THIS_RUN
                if run_started_at is not None
                and first_seen is not None
                and first_seen >= run_started_at
                else UpsertOutcome.KNOWN
            )
            existing.last_seen_at = datetime.now(timezone.utc)
            existing.is_active = True
            existing.title = payload["title"]
            existing.company_name = payload["company_name"]
            existing.location = payload["location"]
            existing.url = payload["url"]
            existing.salary = payload["salary"]
            existing.posted_at = payload["posted_at"]
            # Keep the city / industry the job was first found under, so a job
            # listed in several filters doesn't jump between them on every run.
            existing.search_location = existing.search_location or payload["search_location"]
            existing.industry = existing.industry or payload["industry"]
            existing.country = payload["country"] or existing.country
            existing.sector = payload["sector"]
            existing.content_fingerprint = fp
            if existing.job_id != job.job_id:
                existing.job_id = job.job_id
            self.session.flush()
            return outcome

        dialect = self.session.bind.dialect.name if self.session.bind else ""
        if dialect == "postgresql":
            stmt = pg_insert(Job).values(**payload)
            stmt = stmt.on_conflict_do_update(
                constraint="uq_portal_job",
                set_={
                    "last_seen_at": func.now(),
                    "is_active": True,
                    "title": stmt.excluded.title,
                    "company_name": stmt.excluded.company_name,
                    "location": stmt.excluded.location,
                    "url": stmt.excluded.url,
                    "salary": stmt.excluded.salary,
                    "posted_at": stmt.excluded.posted_at,
                    "country": stmt.excluded.country,
                    "sector": stmt.excluded.sector,
                },
            )
            self.session.execute(stmt)
            self.session.flush()
            return UpsertOutcome.NEW

        self.session.add(Job(**payload))
        self.session.flush()
        return UpsertOutcome.NEW

    def list_jobs(
        self, filters: JobFilters, *, limit: int = 50, offset: int = 0
    ) -> list[Job]:
        stmt: Select[Any] = (
            select(Job)
            .where(*filters.clauses())
            .order_by(desc(Job.posted_at))
            .offset(offset)
            .limit(limit)
        )
        return list(self.session.execute(stmt).scalars().all())

    def count_jobs(self, filters: JobFilters) -> int:
        stmt = select(func.count()).select_from(Job).where(*filters.clauses())
        return int(self.session.execute(stmt).scalar() or 0)

    def delete_jobs(self, *, portal: str | None = None) -> int:
        """Hard-delete jobs from DB. portal=None clears all portals."""
        stmt = delete(Job)
        if portal:
            stmt = stmt.where(Job.source_portal == portal)
        result = self.session.execute(stmt)
        self.session.flush()
        return int(result.rowcount or 0)

    def update_crawl_state(
        self,
        portal: str,
        *,
        success: bool,
        error: str | None = None,
        locations: list[str] | None = None,
        industry: str | None = None,
        new_count: int = 0,
    ) -> None:
        now = datetime.now(timezone.utc)
        state = self.session.get(CrawlState, portal)
        if state is None:
            state = CrawlState(source_portal=portal)
            self.session.add(state)
        state.last_run_at = now
        if success:
            state.last_success_at = now
            state.last_error = None
            state.last_new_count = new_count
        else:
            state.last_error = error
        if locations is not None:
            state.last_locations = ",".join(locations)
        if industry is not None:
            state.last_industry = industry
        self.session.flush()

    def start_run(
        self,
        portal: str,
        locations: list[str],
        industry: str | None,
    ) -> CrawlRun:
        run = CrawlRun(
            source_portal=portal,
            started_at=datetime.now(timezone.utc),
            locations=",".join(locations),
            industry=industry,
            status="running",
        )
        self.session.add(run)
        self.session.flush()
        return run

    def finish_run(
        self,
        run: CrawlRun,
        *,
        jobs_found: int,
        jobs_new: int,
        pages_crawled: int,
        stop_reason: str,
        extraction_method: str,
        error_message: str | None = None,
        status: str = "success",
    ) -> None:
        run.ended_at = datetime.now(timezone.utc)
        run.jobs_found = jobs_found
        run.jobs_new = jobs_new
        run.pages_crawled = pages_crawled
        run.stop_reason = stop_reason
        run.extraction_method = extraction_method
        run.error_message = error_message
        run.status = status
        self.session.flush()

    def latest_runs(self, limit: int = 20) -> list[CrawlRun]:
        stmt = select(CrawlRun).order_by(desc(CrawlRun.started_at)).limit(limit)
        return list(self.session.execute(stmt).scalars().all())

    @staticmethod
    def _to_row(job: JobListing) -> dict[str, Any]:
        fp = job_content_fingerprint(
            source_portal=job.source_portal,
            title=job.title,
            company_name=job.company_name,
            posted_at=job.posted_at,
            location=job.location,
        )
        return {
            "source_portal": job.source_portal,
            "job_id": job.job_id,
            "title": job.title,
            "company_name": job.company_name,
            "location": job.location or None,
            "url": job.url,
            "salary": job.salary or None,
            "posted_at": job.posted_at,
            "search_location": job.search_location,
            "industry": job.industry,
            "country": job.country
            or gulf.search_location_country(job.search_location)
            or gulf.country_of(job.location),
            "sector": classify(
                job.title,
                function_hint=job.function_hint,
                skills=job.skills,
            ),
            "content_fingerprint": fp,
            "is_active": True,
        }