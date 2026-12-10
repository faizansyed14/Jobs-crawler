"""Duplicate auto-stop + promoted-job handling (no network)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import database.db as db
from core import live_status
from database.models import Job
from extractors.base import BaseExtractor, JobListing

NOW = datetime(2026, 12, 1, 9, tzinfo=timezone.utc)


@pytest.fixture()
def sqlite_db(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "_engine", None)
    monkeypatch.setattr(db, "_SessionLocal", None)
    monkeypatch.setattr(db, "_initialized", False)
    db.init_db(f"sqlite:///{tmp_path / 't.db'}")
    live_status.reset_for_crawl([], "t", None)
    yield
    db.get_engine().dispose()


def J(i, *, city="dubai", cat="it", promoted=False, title=None, loc=None, jid=None):
    return JobListing(
        source_portal="naukrigulf",
        job_id=jid or f"j{i}",
        title=title or f"Role {i}",
        company_name="Acme",
        location=loc or city.title(),
        url=f"https://x/{i}",
        posted_at=NOW - timedelta(days=i % 20),
        search_location=city,
        industry=cat,
        is_promoted=promoted,
    )


class PagedFake(BaseExtractor):
    """Same loop shape as the real extractors: segments → pages → cards."""

    portal_name = "naukrigulf"

    def __init__(self, segments):
        self.segments = segments  # list[list[list[JobListing]]] (segment→pages→jobs)
        self.pages_crawled = 0
        self.last_extraction_method = "fake"
        self.pages_per_segment: list[int] = []

    def fetch_listings(self):
        for pages in self.segments:
            fetched = 0
            for page in pages:
                fetched += 1
                self.pages_crawled += 1
                for job in page:
                    yield job
                    if self.skip_segment_requested:
                        break
                if self.consume_skip_segment():
                    break
            self.pages_per_segment.append(fetched)


def _seed(jobs):
    from database.repository import JobRepository

    with db.session_scope() as s:
        repo = JobRepository(s)
        for j in jobs:
            repo.upsert_job(j)
    # make them look like they came from an earlier run
    with db.session_scope() as s:
        s.query(Job).update({Job.first_seen_at: NOW - timedelta(days=2)})


def _run(monkeypatch, extractor, threshold=30):
    import orchestrator as orch

    monkeypatch.setattr(orch._settings, "duplicate_stop_streak", threshold)
    monkeypatch.setattr(
        orch, "build_extractor",
        lambda portal, locations, industry, max_pages=None, *, industries=None: extractor,
    )
    result = orch.CrawlResult(portal="naukrigulf", locations=["dubai"], industry="it")
    orch._run_units(
        units=[orch.CrawlUnit("naukrigulf", "dubai", "it")],
        max_pages=None, result=result, run_label="it",
    )
    return result


def pages(jobs, size=20):
    return [jobs[i : i + size] for i in range(0, len(jobs), size)]


def test_stops_after_streak_of_old_jobs(sqlite_db, monkeypatch):
    old = [J(i) for i in range(200)]
    _seed(old)
    ex = PagedFake([pages([J(i) for i in range(5000, 5010)] + old)])  # 10 new then old
    r = _run(monkeypatch, ex)
    assert r.jobs_new == 10
    assert r.stop_reason == "duplicate_streak"
    assert ex.pages_per_segment == [2]  # stopped on page 2, not all 11 pages


def test_promoted_and_pinned_cards_do_not_trigger_stop(sqlite_db, monkeypatch):
    promo = [J(900 + k, promoted=True) for k in range(5)]
    pinned = [J(950 + k) for k in range(3)]  # not flagged, but on every page
    _seed(promo + pinned)
    feed = []
    n = 0
    for _p in range(10):  # 10 pages: 5 promoted (old) + 3 pinned + 12 new each
        page = list(promo) + list(pinned) + [J(10_000 + n + k) for k in range(12)]
        n += 12
        feed.append(page)
    ex = PagedFake([feed])
    r = _run(monkeypatch, ex, threshold=10)
    assert r.stop_reason != "duplicate_streak"
    assert r.jobs_new == 120  # every regular job collected
    assert ex.pages_per_segment == [10]


def test_overlap_with_other_unit_in_same_run_is_not_old(sqlite_db, monkeypatch):
    # Unit A (category "it") stores 60 jobs; unit B ("software") lists the same
    # 60 first, then 20 genuinely new ones. B must reach the new ones.
    shared = [J(i, cat="it") for i in range(60)]
    b_feed = [J(i, cat="software") for i in range(60)] + [J(7000 + k, cat="software") for k in range(20)]
    ex = PagedFake([pages(shared), pages(b_feed)])
    r = _run(monkeypatch, ex, threshold=30)
    assert r.jobs_new == 80
    assert r.stop_reason != "duplicate_streak"
    with db.session_scope() as s:  # first category kept, not overwritten
        assert {x for (x,) in s.query(Job.industry).distinct()} == {"it", "software"}
        assert s.query(Job).filter(Job.job_id == "j5").one().industry == "it"


def test_auto_stop_skips_only_the_segment_not_the_unit(sqlite_db, monkeypatch):
    # Bayt-style unit with 3 categories; category 1 is entirely old.
    old = [J(i, cat="software") for i in range(100)]
    _seed(old)
    seg2 = [J(3000 + k, cat="devops") for k in range(25)]
    seg3 = [J(4000 + k, cat="cloud") for k in range(25)]
    ex = PagedFake([pages(old), pages(seg2), pages(seg3)])
    r = _run(monkeypatch, ex, threshold=30)
    assert r.jobs_new == 50  # categories 2 and 3 still crawled
    assert ex.pages_per_segment == [2, 2, 2]


def test_fingerprint_keeps_cities_apart_but_catches_reposts(sqlite_db):
    from database.repository import JobRepository, UpsertOutcome

    with db.session_scope() as s:
        repo = JobRepository(s)
        a = repo.upsert_job(J(1, jid="a1", title="Sales Exec", loc="Dubai"))
        b = repo.upsert_job(J(1, jid="b1", title="Sales Exec", loc="Abu Dhabi", city="abu-dhabi"))
        c = repo.upsert_job(J(1, jid="a2", title="Sales  exec", loc="Dubai"))  # repost, new id
    assert (a, b, c) == (UpsertOutcome.NEW, UpsertOutcome.NEW, UpsertOutcome.KNOWN)
    with db.session_scope() as s:
        assert s.query(Job).count() == 2


def test_refingerprint_upgrade(sqlite_db):
    from core.job_fingerprint import job_content_fingerprint

    _seed([J(i) for i in range(12)])
    with db.session_scope() as s:
        s.query(Job).update({Job.content_fingerprint: "old"})
    assert db.refingerprint_all_jobs(batch=5) == 12
    with db.session_scope() as s:
        j = s.query(Job).filter(Job.job_id == "j3").one()
        assert j.content_fingerprint == job_content_fingerprint(
            source_portal=j.source_portal, title=j.title, company_name=j.company_name,
            posted_at=j.posted_at, location=j.location,
        )


def test_promo_markup_detection():
    from config.portals import BaytConfig
    from extractors.bayt_client import BaytClient

    html = (
        '<li class="has-pointer-d is-featured" data-job-id="11"><h2><a data-js-aid="jobID" '
        'href="/en/uae/jobs/a-11/">A</a></h2></li>'
        '<li data-job-id="12"><h2><a data-js-aid="jobID" href="/en/uae/jobs/b-12/">B</a></h2></li>'
    )
    client = BaytClient.__new__(BaytClient)  # no network / cookies
    client.config = BaytConfig()
    rows = client.parse_listing_rows(html)
    assert [r["promoted"] for r in rows] == [True, False]
