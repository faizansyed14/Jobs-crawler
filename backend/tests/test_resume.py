"""Paused / cut-off segments never get stuck on their own jobs."""
from __future__ import annotations

from core import live_status
from core.shared_state import kv_get
from tests.test_resilience import _job, sqlite_db  # noqa: F401  (fixture)


class _Listing:
    """Yields jobs 0..n-1 of one segment, newest first; honours the dup stop."""

    def __init__(self, ids, fail_after=None, exc=TimeoutError("slow page")):
        self.ids, self.fail_after, self.exc = list(ids), fail_after, exc
        self.pages_crawled = 1
        self.last_extraction_method = "fake"
        self.yielded = 0
        self._skip = False

    def request_skip_segment(self):
        self._skip = True

    def fetch_listings(self):
        for i in self.ids:
            if self.fail_after is not None and self.yielded == self.fail_after:
                raise self.exc
            if self._skip:
                return
            self.yielded += 1
            yield _job("gulftalent", i, "dubai")

    def close(self):
        pass


def _next_day():
    """Make every stored job look like it came from an earlier crawl."""
    from datetime import timedelta

    import database.db as db
    from database.models import Job

    with db.session_scope() as s:
        for job in s.query(Job).all():
            job.first_seen_at = job.first_seen_at - timedelta(days=2)
        s.commit()


def _crawl(orch, monkeypatch, ext):
    monkeypatch.setattr(
        orch, "build_extractor", lambda *a, **k: ext
    )
    monkeypatch.setattr(orch._settings, "duplicate_stop_streak", 30)
    monkeypatch.setattr(orch._settings, "portal_block_confirm_minutes", 0.0)
    result = orch.CrawlResult(portal="gulftalent", locations=["dubai"], industry="it")
    live_status.reset_for_crawl([], "x", None)
    orch._run_units(
        units=[orch.CrawlUnit("gulftalent", "dubai", "it")],
        max_pages=None, result=result, run_label="x",
    )
    return result


def test_redo_in_same_run_reads_past_its_own_jobs(sqlite_db, monkeypatch):  # noqa: F811
    """Blocked after 60 jobs → paused → redone from page 1 → does NOT stop on those 60."""
    import orchestrator as orch
    from extractors.base import PortalBlocked

    calls = {"n": 0}
    first = _Listing(range(100), fail_after=60, exc=PortalBlocked("GulfTalent: HTTP 403"))
    second = _Listing(range(100))

    def build(*a, **k):
        calls["n"] += 1
        return first if calls["n"] == 1 else second

    monkeypatch.setattr(orch, "build_extractor", build)
    monkeypatch.setattr(orch._settings, "duplicate_stop_streak", 30)
    monkeypatch.setattr(orch._settings, "portal_block_confirm_minutes", 0.0)
    result = orch.CrawlResult(portal="gulftalent", locations=["dubai"], industry="it")
    live_status.reset_for_crawl([], "x", None)
    orch._run_units(
        units=[orch.CrawlUnit("gulftalent", "dubai", "it")],
        max_pages=None, result=result, run_label="x",
    )
    assert second.yielded == 100           # went through all 60 and on to the rest
    assert result.jobs_new == 100
    assert not kv_get("incomplete_segments")  # finished → record cleared


def test_next_crawl_resumes_a_cut_off_segment(sqlite_db, monkeypatch):  # noqa: F811
    import orchestrator as orch

    # Crawl 1: times out after 60 of 100 jobs.
    _crawl(orch, monkeypatch, _Listing(range(100), fail_after=60))
    rec = kv_get("incomplete_segments")
    assert rec == {"gulftalent|dubai|it": 60}

    _next_day()
    # Crawl 2 (another day): 10 fresh jobs on top, then the 60 known, then 40 older.
    ext = _Listing([*range(1000, 1010), *range(100)])
    result = _crawl(orch, monkeypatch, ext)
    assert ext.yielded == 110              # did not stop after 30 known
    assert result.jobs_new == 10 + 40
    assert not kv_get("incomplete_segments")

    _next_day()
    # Crawl 3: segment is complete now → normal auto-stop after 30 known.
    ext = _Listing(range(100))
    _crawl(orch, monkeypatch, ext)
    assert ext.yielded == 30


def test_finished_segment_is_not_resumed(sqlite_db, monkeypatch):  # noqa: F811
    import orchestrator as orch

    _crawl(orch, monkeypatch, _Listing(range(50)))
    assert not kv_get("incomplete_segments")
    _next_day()
    ext = _Listing(range(50))
    _crawl(orch, monkeypatch, ext)
    assert ext.yielded == 30


def test_crash_leaves_a_checkpoint(sqlite_db, monkeypatch):  # noqa: F811
    import pytest
    import orchestrator as orch

    with pytest.raises(KeyboardInterrupt):   # worker killed mid-segment
        _crawl(orch, monkeypatch, _Listing(range(100), fail_after=55, exc=KeyboardInterrupt()))
    assert kv_get("incomplete_segments") == {"gulftalent|dubai|it": 50}
