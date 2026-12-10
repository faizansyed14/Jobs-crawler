"""Resilience + scale tests - no network: extractors are faked."""
from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone

import pytest
from openpyxl import load_workbook

import database.db as db
from core import live_status
from database.models import CrawlRun, Job
from extractors.base import JobListing


@pytest.fixture()
def sqlite_db(tmp_path, monkeypatch):
    """Fresh SQLite DB per test (engine is a process-wide singleton)."""
    url = f"sqlite:///{tmp_path / 'test.db'}"
    monkeypatch.setattr(db, "_engine", None)
    monkeypatch.setattr(db, "_SessionLocal", None)
    monkeypatch.setattr(db, "_initialized", False)
    db.init_db(url)
    yield url
    db.get_engine().dispose()


def _job(portal: str, n: int, loc: str = "dubai") -> JobListing:
    return JobListing(
        job_id=f"{portal}-{loc}-{n}",
        title=f"Engineer {loc} {n}",
        company_name="Acme",
        location=loc,
        url=f"https://example.com/{portal}/{n}",
        posted_at=datetime.now(timezone.utc) - timedelta(days=n % 30),
        source_portal=portal,
        search_location=loc,
        industry="it",
    )


class _FakeExtractor:
    def __init__(self, portal: str, location: str, fail: bool, jobs: int = 3, crash_after: int | None = None):
        self.portal, self.location, self.fail = portal, location, fail
        self.jobs, self.crash_after = jobs, crash_after
        self.pages_crawled = 0
        self.last_extraction_method = "fake"

    def fetch_listings(self):
        if self.fail:
            raise RuntimeError("Bayt still blocked after browser fallbacks (CAPTCHA)")
        self.pages_crawled = 1
        for i in range(self.jobs):
            if self.crash_after is not None and i == self.crash_after:
                raise KeyboardInterrupt("simulated process crash")
            yield _job(self.portal, i, self.location)

    def close(self):
        pass


def test_blocked_portal_is_paused_then_skipped_others_finish(sqlite_db, monkeypatch):
    import orchestrator as orch

    calls: list[str] = []

    def fake_build(portal, locations, industry, max_pages=None, *, industries=None):
        calls.append(portal)
        return _FakeExtractor(portal, locations[0], fail=(portal == "bayt"))

    monkeypatch.setattr(orch, "build_extractor", fake_build)
    monkeypatch.setattr(orch._settings, "portal_failure_threshold", 2)
    monkeypatch.setattr(orch._settings, "portal_cooldown_minutes", 0.01)  # ~0.6s
    monkeypatch.setattr(orch._settings, "portal_max_trips", 2)

    units = orch.interleave_portal_units(
        [
            [orch.CrawlUnit("naukrigulf", f"c{i}", "it") for i in range(5)],
            [orch.CrawlUnit("bayt", f"c{i}", "it") for i in range(20)],
        ]
    )
    result = orch.CrawlResult(portal="naukrigulf+bayt", locations=[], industry="x")
    live_status.reset_for_crawl([], "x", None)
    started = time.monotonic()
    orch._run_units(units=units, max_pages=None, result=result, run_label="x")

    # Naukrigulf fully crawled despite Bayt being blocked.
    assert calls.count("naukrigulf") == 5
    # Bayt: 2 failures → pause → 2 more failures → disabled; 16 units never tried.
    assert calls.count("bayt") == 4
    assert result.stop_reason == "portal_blocked"
    assert "bayt 16 units" in (result.error or "")
    assert result.jobs_new == 15
    assert time.monotonic() - started < 30
    with db.session_scope() as s:
        run = s.query(CrawlRun).one()
        assert run.status == "partial"
        assert run.ended_at is not None


def test_jobs_survive_a_crash_mid_unit(sqlite_db, monkeypatch):
    import orchestrator as orch

    monkeypatch.setattr(
        orch,
        "build_extractor",
        lambda portal, locations, industry, max_pages=None, *, industries=None: _FakeExtractor(
            portal, locations[0], fail=False, jobs=10, crash_after=7
        ),
    )
    result = orch.CrawlResult(portal="gulftalent", locations=["dubai"], industry="it")
    with pytest.raises(KeyboardInterrupt):
        orch._run_units(
            units=[orch.CrawlUnit("gulftalent", "dubai", "it")],
            max_pages=None,
            result=result,
            run_label="it",
        )
    with db.session_scope() as s:
        assert s.query(Job).count() == 7  # committed per job, not lost


def test_unit_time_limit_moves_on(sqlite_db, monkeypatch):
    import orchestrator as orch

    class Slow(_FakeExtractor):
        def fetch_listings(self):
            self.pages_crawled = 1
            i = 0
            while True:  # endless pagination
                yield _job(self.portal, i, self.location)
                i += 1
                time.sleep(0.001)

    monkeypatch.setattr(
        orch, "build_extractor",
        lambda portal, locations, industry, max_pages=None, *, industries=None: Slow(portal, locations[0], False),
    )
    monkeypatch.setattr(orch._settings, "unit_max_minutes", 0.0)  # floor = 60s
    monkeypatch.setattr(orch._settings, "duplicate_stop_streak", 10**9)
    # shrink the 60s floor for the test
    real_monotonic = time.monotonic
    offset = {"v": 0.0}

    def fast_clock():
        offset["v"] += 0.5
        return real_monotonic() + offset["v"]

    monkeypatch.setattr(orch.time, "monotonic", fast_clock)
    result = orch.CrawlResult(portal="naukrigulf", locations=["a", "b"], industry="it")
    orch._run_units(
        units=[orch.CrawlUnit("naukrigulf", "a", "it"), orch.CrawlUnit("naukrigulf", "b", "it")],
        max_pages=None, result=result, run_label="it",
    )
    with db.session_scope() as s:
        locs = {r[0] for r in s.query(Job.search_location).distinct()}
    assert locs == {"a", "b"}  # first unit was cut off, second still ran


def _seed(n: int) -> None:
    from sqlalchemy import insert

    now = datetime.now(timezone.utc)
    rows = []
    for i in range(n):
        rows.append(
            dict(
                id=f"id-{i}",
                source_portal="bayt" if i % 2 else "naukrigulf",
                job_id=str(i),
                title=("=HYPERLINK(\"x\")" if i == 5 else f"Dev\x0b {i}"),
                company_name="+Acme" if i == 6 else "Acme",
                location="Dubai",
                url=f"https://e.com/{i}",
                posted_at=now - timedelta(minutes=i),
                search_location=["dubai", "riyadh", None][i % 3],
                industry="IT",
                is_active=True,
            )
        )
    with db.session_scope() as s:
        for k in range(0, n, 5000):
            s.execute(insert(Job), rows[k : k + 5000])


def test_export_job_xlsx_and_csv(sqlite_db, tmp_path, monkeypatch):
    from core import export_jobs
    from database.filters import JobFilters

    monkeypatch.setattr(export_jobs._settings, "export_dir", tmp_path / "exports")
    _seed(25_000)

    out = {}
    for fmt in ("xlsx", "csv"):
        job = export_jobs.create_export(fmt=fmt, filters=JobFilters(industry="it"))
        assert job["total_rows"] == 25_000
        deadline = time.time() + 120
        while time.time() < deadline:
            state = export_jobs.get_export(job["id"])
            if state["status"] in {"done", "failed"}:
                break
            time.sleep(0.2)
        assert state["status"] == "done", state
        assert state["rows_written"] == 25_000
        path, name = export_jobs.file_for_download(job["id"])
        assert name.endswith(f".{fmt}")
        out[fmt] = path

    wb = load_workbook(out["xlsx"], read_only=True)
    assert len(wb.sheetnames) == 3  # dubai, riyadh, and "Dubai" (no search_location)
    total = sum(sum(1 for _ in ws.iter_rows(min_row=2)) for ws in wb.worksheets)
    assert total == 25_000
    # formula text stays text
    found = False
    for ws in wb.worksheets:
        for row in ws.iter_rows(min_row=2, values_only=True):
            if row[0] and str(row[0]).startswith("=HYPERLINK"):
                found = True
                break
    assert found
    wb.close()

    text = out["csv"].read_text(encoding="utf-8-sig")
    assert text.count("\n") == 25_001
    assert "'=HYPERLINK" in text and "'+Acme" in text and "\x0b" not in text


def test_excel_sheet_rollover(tmp_path, monkeypatch):
    from core import excel_export

    monkeypatch.setattr(excel_export, "EXCEL_MAX_DATA_ROWS", 100)
    now = datetime(2026, 1, 1)
    rows = [("t", "c", "Dubai", "", now, "u", str(i), "dubai", "it", "bayt") for i in range(250)]
    path = tmp_path / "x.xlsx"
    assert excel_export.write_xlsx(rows, path) == 250
    wb = load_workbook(path, read_only=True)
    assert wb.sheetnames == ["dubai", "dubai (2)", "dubai (3)"]


def test_queue_worker_and_cancel(sqlite_db, monkeypatch):
    """API enqueues → worker runs → cancel from 'another process' stops it."""
    from core import shared_state, worker

    progress = {"loops": 0}

    class R:
        success, stop_reason, error = True, "completed", None

    def fake_execute(payload):
        live_status.reset_for_crawl(payload["locations"], "it", None)
        r = R()
        for _ in range(200):
            if live_status.is_cancel_requested():
                r.stop_reason = "cancelled"
                break
            progress["loops"] += 1
            live_status.update_progress(message="working")
            time.sleep(0.05)
        live_status.finish(result={"ok": True})
        return r

    monkeypatch.setattr(worker, "execute_crawl_payload", fake_execute)
    monkeypatch.setattr(live_status, "_CANCEL_POLL_INTERVAL", 0.1)
    monkeypatch.setattr(worker, "_POLL_SECONDS", 0.1)

    w = worker.CrawlWorker()
    import threading

    t = threading.Thread(target=w.run_forever, daemon=True)
    t.start()
    try:
        cmd = shared_state.enqueue("crawl", {"portal": "naukrigulf", "locations": ["dubai"]})
        deadline = time.time() + 10
        while time.time() < deadline and not live_status.is_running():
            time.sleep(0.05)
        assert live_status.is_running()
        # Simulate the API process: it only sees the DB.
        deadline = time.time() + 5
        stored = {}
        while time.time() < deadline and not stored.get("run_token"):
            stored = shared_state.kv_get("live_status") or {}
            time.sleep(0.05)
        assert stored["running"] is True and stored["run_token"] == f"cmd-{cmd}"
        shared_state.kv_put("cancel_request", {"run_token": f"cmd-{cmd}"})
        deadline = time.time() + 10
        while time.time() < deadline and shared_state.has_active_command():
            time.sleep(0.05)
        assert not shared_state.has_active_command()
        assert progress["loops"] < 200
        from database.models import CrawlCommand

        with db.session_scope() as s:
            assert s.get(CrawlCommand, cmd).status == "cancelled"
    finally:
        w.stop()
        t.join(5)
        live_status.set_owner(False)


def test_scheduled_sweep_is_cancellable_from_api(sqlite_db, monkeypatch):
    """Daily sweep (not a queued command) must still honour a remote cancel."""
    from core import scheduler, shared_state

    seen = {}

    def fake_sweep(trigger="schedule"):
        live_status.reset_for_crawl([], "daily full sweep", None)
        seen["token"] = live_status.snapshot().get("run_token")
        shared_state.kv_put("cancel_request", {"run_token": seen["token"]})
        deadline = time.time() + 5
        while time.time() < deadline and not live_status.is_cancel_requested():
            time.sleep(0.05)
        seen["cancelled"] = live_status.is_cancel_requested()
        live_status.finish(result=None)
        return {}

    monkeypatch.setattr(scheduler, "run_full_sweep", fake_sweep)
    monkeypatch.setattr(scheduler, "_is_due_today", lambda *a: True)
    monkeypatch.setattr(live_status, "_CANCEL_POLL_INTERVAL", 0.05)
    scheduler.update_schedule(enabled=True, time_str="08:00")
    live_status.set_owner(True)
    try:
        scheduler.tick()
    finally:
        live_status.set_owner(False)
    assert seen["token"] and seen["token"].startswith("schedule-")
    assert seen["cancelled"] is True
