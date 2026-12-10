"""API-feed portals (Naukrigulf per country, GulfTalent whole feed), the
ICT / non-ICT classifier, Gulf location mapping and the shared job filters.
No network: the API clients and robots check are replaced by fakes."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import database.db as db
from core import gulf, live_status
from core.rate_limiter import AdaptiveRateLimiter
from core.sector import ICT, NON_ICT, classify
from database.filters import JobFilters
from database.models import Job
from extractors.base import JobListing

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


@pytest.fixture()
def no_waits(monkeypatch):
    for name in ("wait", "wait_between_pages", "wait_after_warmup", "wait_between_locations"):
        monkeypatch.setattr(AdaptiveRateLimiter, name, lambda self, *a, **k: 0.0)


class _AllowAll:
    def __init__(self, *a, **k):
        pass

    def allowed(self, url):
        return True


# ── classifier ──────────────────────────────────────────────────────────────

@pytest.mark.parametrize(
    "title,expected",
    [
        ("Senior Software Engineer", ICT),
        ("Cyber Security Analyst", ICT),
        ("Cloud Architect (AWS)", ICT),
        ("DevOps Engineer", ICT),
        ("Data Scientist", ICT),
        ("Network Engineer", ICT),
        ("IT Support Technician", ICT),
        ("Salesforce Developer", ICT),
        ("SOC Analyst", ICT),
        ("Chef de Partie", NON_ICT),
        ("Housekeeping Attendant", NON_ICT),
        ("Cleaner", NON_ICT),
        ("Security Guard", NON_ICT),
        ("Accountant", NON_ICT),
        ("IT SALES EXECUTIVE", NON_ICT),
        ("Sales Manager - Software", NON_ICT),
        ("Cloud Kitchen Manager", NON_ICT),
        ("Data Entry Operator", NON_ICT),
        ("Driver", NON_ICT),
        # live-data cases found in the audit
        ("Data Governance Specialist", ICT),
        ("Technical Support Engineer", ICT),
        ("Senior QA Engineer", ICT),
        ("Senior QA/QC Engineer", NON_ICT),
        ("SAP MM Functional Consultant", ICT),
        ("AI Solutions Architect", ICT),
        ("UX/UI Designer", ICT),
        ("GIS Specialist", ICT),
        ("Application Security Lead - (SAST, AI)", ICT),
        ("Cloud Sales Associate", NON_ICT),
        ("IT Procurement Specialist", NON_ICT),
        ("Computer Science Teacher", NON_ICT),
        ("Digital Marketing Manager", NON_ICT),
        ("CNC Programmer", NON_ICT),
        ("Electrician", NON_ICT),
        ("Telecommunications Agent (Telephone Operator)", NON_ICT),
        ("CIVIL ENGINEER-Client Representative for Developer Company", NON_ICT),
        ("BIM Modeller", NON_ICT),
        ("Freelance Mechanical CFD Engineer AI Trainer", NON_ICT),
    ],
)
def test_classifier(title, expected):
    assert classify(title) == expected


def test_classifier_uses_portal_hints():
    # vague title, but the portal's own category / skills say tech
    assert classify("Consultant", function_hint="IT / Software Development") == ICT
    assert classify("Associate", skills="Python, Django, AWS") == ICT
    assert classify("Associate", skills="Excel, Communication") == NON_ICT
    # the portal's IT category never turns a non-tech role into ICT
    assert classify("HR Manager", function_hint="IT - Software & Web Development") == NON_ICT
    assert classify("Electrician", function_hint="Engineering - Electronics & Telecom") == NON_ICT
    assert classify("Product Manager", function_hint="IT - Software & Web Development") == ICT


# ── Gulf location mapping ───────────────────────────────────────────────────

@pytest.mark.parametrize(
    "text,hint,expected",
    [
        ("Dubai , Sharjah - United Arab Emirates (UAE)", None, ("dubai", "uae")),
        ("Riyadh - Saudi Arabia", None, ("riyadh", "saudi-arabia")),
        ("Bahrain - Bahrain", None, ("bahrain", "bahrain")),
        ("Jeddah", "uae", ("jeddah", "saudi-arabia")),   # the city decides
        ("", "qatar", ("qatar", "qatar")),               # feed country fills in
        ("Cairo - Egypt", "uae", (None, None)),          # foreign: dropped
        ("Romania", None, (None, None)),
    ],
)
def test_gulf_resolve(text, hint, expected):
    assert gulf.resolve(text, country_hint=hint) == expected


# ── Naukrigulf feed ─────────────────────────────────────────────────────────

def _ng_row(i, *, loc="Dubai - United Arab Emirates (UAE)", sponsored=False):
    return {
        "jobId": f"ng{i}",
        "designation": "Software Engineer" if i % 2 else "Chef",
        "latestPostedDate": str(int((NOW - timedelta(hours=i)).timestamp())),
        "location": loc,
        "company": {"name": "Acme"},
        "jdURL": f"job-{i}",
        "isSponsoredJob": sponsored,
    }


class _FakeNG:
    """Pages of rows per Location, like /spapi/jobapi/search."""

    def __init__(self, feeds, totals=None):
        self.feeds = feeds  # {location: [row, ...]}
        self.totals = totals or {}
        self.calls: list[tuple[str, int]] = []
        self.last_method = "api"

    def warmup(self, **k):
        pass

    def search_jobs(self, *, location, page=1, offset=None):
        self.calls.append((location, page))
        rows = self.feeds.get(location, [])
        offset = (page - 1) * 50 if offset is None else offset
        return {
            "totalJobsCount": self.totals.get(location, len(rows)),
            "jobs": rows[offset : offset + 50],
        }

    def close(self):
        pass


def _ng(monkeypatch, fake, locations, max_pages=None):
    import extractors.naukrigulf as ng

    monkeypatch.setattr(ng, "RobotsGuard", _AllowAll)
    monkeypatch.setattr(ng, "NaukrigulfAPIClient", lambda cfg: fake)
    return ng.NaukrigulfExtractor(locations, max_pages=max_pages)


def test_ng_reads_each_country_to_the_end(monkeypatch, no_waits):
    fake = _FakeNG({
        "uae": [_ng_row(i) for i in range(120)],
        "bahrain": [_ng_row(1000 + i, loc="Manama - Bahrain") for i in range(7)],
    })
    ext = _ng(monkeypatch, fake, ["uae", "bahrain"])
    jobs = list(ext.fetch_listings())
    assert len(jobs) == 127
    # 120 jobs = 3 overlapping pages (offsets 0, 45, 90); Bahrain is one page
    assert fake.calls == [("uae", 1), ("uae", 2), ("uae", 3), ("bahrain", 1)]
    assert {j.segment for j in jobs} == {"uae", "bahrain"}
    assert jobs[0].country == "uae" and jobs[-1].search_location == "manama"


def test_ng_drops_jobs_outside_the_gulf(monkeypatch, no_waits):
    fake = _FakeNG({"uae": [_ng_row(1), _ng_row(2, loc="Cairo - Egypt")]})
    jobs = list(_ng(monkeypatch, fake, ["uae"]).fetch_listings())
    assert [j.job_id for j in jobs] == ["ng1"]


def test_ng_stops_at_the_api_offset_cap(monkeypatch, no_waits):
    fake = _FakeNG({"uae": [_ng_row(i) for i in range(500)]}, totals={"uae": 99_999})
    ext = _ng(monkeypatch, fake, ["uae"])
    assert ext._last_page(99_999) == 1000  # last offset 44,955 < 45,000
    assert ext._last_page(120) == 3
    ext.max_pages = 2
    assert ext._last_page(99_999) == 2


# ── GulfTalent feed ─────────────────────────────────────────────────────────

def _gt_row(i, *, iso="AE", city="dubai", title="Network Engineer"):
    return {
        "id": i,
        "title": title,
        "posted_date": (NOW - timedelta(days=i % 30)).isoformat(),
        "location": city.title(),
        "location_parts": {"iso_code": iso, "city_slug": city, "city_name": city.title()},
        "job_category": {"cat_name": "IT"},
        "company_name": "Acme",
        "link": f"/jobs/{i}",
    }


class _FakeGT:
    def __init__(self, rows, page_size):
        self.rows = rows
        self.page_size = page_size
        self.offsets: list[int] = []

    def warmup(self):
        pass

    def fetch_page(self, offset):
        self.offsets.append(offset)
        return {
            "positions": self.rows[offset : offset + self.page_size],
            "total_results": len(self.rows),
        }

    def close(self):
        pass


def _gt(monkeypatch, rows, page_size=500):
    import extractors.gulftalent as gt

    monkeypatch.setattr(gt, "RobotsGuard", _AllowAll)
    fake = _FakeGT(rows, page_size)
    monkeypatch.setattr(gt, "GulfTalentAPIClient", lambda cfg: fake)
    ext = gt.GulfTalentExtractor(["gulf"])
    ext.config.page_size = page_size
    return ext, fake


def test_gt_reads_the_whole_feed_and_keeps_only_gulf(monkeypatch, no_waits):
    rows = [_gt_row(i) for i in range(1, 1001)]
    rows += [_gt_row(2000, iso="IQ", city="baghdad"), _gt_row(2001, iso="QA", city="doha")]
    ext, fake = _gt(monkeypatch, rows)
    jobs = list(ext.fetch_listings())
    assert fake.offsets == [0, 475, 950]  # 25-job overlap between pages
    assert len(jobs) == 1001 and ext.skipped_non_gulf == 1
    doha = jobs[-1]
    assert (doha.country, doha.search_location, doha.function_hint) == ("qatar", "doha", "IT")
    assert ext.duplicate_stop is False


# ── orchestrator with feeds ─────────────────────────────────────────────────

def _job(i, *, portal="gulftalent", segment="feed"):
    return JobListing(
        source_portal=portal, job_id=f"{portal}{i}", title=f"Chef {i}", company_name="Acme",
        url=f"https://x/{i}", posted_at=NOW, search_location="dubai", country="uae",
        segment=segment,
    )


class _Feed:
    portal_name = "gulftalent"

    def __init__(self, segments, *, duplicate_stop=True):
        self.segments = segments  # {segment: [JobListing]}
        self.duplicate_stop = duplicate_stop
        self.skip_segment_requested = False
        self.skips = 0
        self.read: dict[str, int] = {}
        self.pages_crawled = 0
        self.last_extraction_method = "api"

    def request_skip_segment(self):
        self.skip_segment_requested = True
        self.skips += 1

    def fetch_listings(self):
        for seg, jobs in self.segments.items():
            self.read[seg] = 0
            for job in jobs:
                self.read[seg] += 1
                yield job
                if self.skip_segment_requested:
                    self.skip_segment_requested = False
                    break

    def close(self):
        pass


def _seed_old(jobs):
    from database.repository import JobRepository

    with db.session_scope() as s:
        repo = JobRepository(s)
        for j in jobs:
            repo.upsert_job(j)
    with db.session_scope() as s:
        s.query(Job).update({Job.first_seen_at: NOW - timedelta(days=2)})


def _run(monkeypatch, ext, unit_location="gulf"):
    import orchestrator as orch

    monkeypatch.setattr(orch._settings, "duplicate_stop_streak", 5)
    monkeypatch.setattr(orch, "build_extractor", lambda *a, **k: ext)
    result = orch.CrawlResult(portal=ext.portal_name, locations=[unit_location], industry="all")
    orch._run_units(
        units=[orch.CrawlUnit(ext.portal_name, unit_location, "all")],
        max_pages=None, result=result, run_label="all",
    )
    return result


def test_unsorted_feed_is_never_cut_short(sqlite_db, monkeypatch):
    """GulfTalent's feed is not newest-first: 100 known jobs, then new ones."""
    old = [_job(i) for i in range(100)]
    _seed_old(old)
    ext = _Feed({"feed": old + [_job(500 + i) for i in range(10)]}, duplicate_stop=False)
    result = _run(monkeypatch, ext)
    assert ext.skips == 0 and ext.read["feed"] == 110
    assert result.jobs_new == 10
    from core.segment_resume import SegmentResume

    assert SegmentResume()._data == {}  # no resume bookkeeping for unsorted feeds


def test_sorted_feed_stops_per_country(sqlite_db, monkeypatch):
    """Naukrigulf: UAE has only known jobs → stop early; Qatar is still read."""
    uae = [_job(i, portal="naukrigulf", segment="uae") for i in range(50)]
    _seed_old(uae)
    qatar = [_job(100 + i, portal="naukrigulf", segment="qatar") for i in range(20)]
    ext = _Feed({"uae": uae, "qatar": qatar})
    ext.portal_name = "naukrigulf"
    result = _run(monkeypatch, ext, unit_location="uae")
    assert ext.read == {"uae": 5, "qatar": 20}
    assert result.jobs_new == 20


def test_feed_units_ignore_industries():
    import orchestrator as orch

    ng = orch.build_portal_units("naukrigulf", ["dubai", "abu-dhabi", "doha"], ["software"])
    assert [(u.location, u.industry) for u in ng] == [("uae", "all"), ("qatar", "all")]
    gt = orch.build_portal_units("gulftalent", ["dubai", "riyadh"], None, all_industries=True)
    assert [(u.location, u.industry) for u in gt] == [("gulf", "all")]
    bayt = orch.build_portal_units("bayt", ["dubai", "uae"], ["software"])
    assert [(u.location, u.industry) for u in bayt] == [("dubai", "software")]


# ── filters ─────────────────────────────────────────────────────────────────

def test_country_and_sector_filters(sqlite_db):
    from database.repository import JobRepository

    def J(i, title, loc, search_location, country):
        return JobListing(
            source_portal="naukrigulf", job_id=f"f{i}", title=title, company_name="A",
            location=loc, url=f"https://x/{i}", posted_at=NOW,
            search_location=search_location, country=country,
        )

    with db.session_scope() as s:
        repo = JobRepository(s)
        for j in [
            J(1, "Software Engineer", "Dubai", "dubai", "uae"),
            J(2, "Chef", "Dubai", "dubai", "uae"),
            J(3, "Cloud Engineer", "Doha", "doha", "qatar"),
            J(4, "Cleaner", "Cairo", None, None),  # old non-Gulf row
        ]:
            repo.upsert_job(j)

    with db.session_scope() as s:
        repo = JobRepository(s)
        count = lambda **k: repo.count_jobs(JobFilters(**k))  # noqa: E731
        assert count() == 4
        assert count(country="gulf") == 3
        assert count(country="gulf", sector="ict") == 2
        assert count(country="uae", sector="non_ict") == 1
        assert count(country="qatar", sector="non_ict") == 0
        rows = repo.list_jobs(JobFilters(country="gulf", sector="ict"), limit=10, offset=0)
        assert {r.job_id for r in rows} == {"f1", "f3"}
        assert {r.sector for r in rows} == {"ict"}

    with pytest.raises(ValueError):
        JobFilters(country="egypt")
    with pytest.raises(ValueError):
        JobFilters(sector="it")


def test_ng_short_page_mid_feed_is_not_the_end(monkeypatch, no_waits):
    """Live-seen: Bahrain page 9 had 49 rows, page 10 had 50 more."""
    rows = [_ng_row(i, loc="Manama - Bahrain") for i in range(150)]

    class _Gappy(_FakeNG):
        def search_jobs(self, *, location, page=1, offset=None):
            out = super().search_jobs(location=location, page=page, offset=offset)
            if page == 1:
                out["jobs"] = out["jobs"][:49]
            return out

    fake = _Gappy({"bahrain": rows}, totals={"bahrain": 150})
    jobs = list(_ng(monkeypatch, fake, ["bahrain"]).fetch_listings())
    # offsets 0, 45, 90, 135 - the overlap even recovers the row page 1 dropped
    assert [p for _, p in fake.calls] == [1, 2, 3, 4] and len(jobs) == 150
    assert len({j.job_id for j in jobs}) == 150


def test_same_looking_vacancies_live_together_are_all_kept(sqlite_db):
    """Two ids with the same title / company / place / day, both in the feed
    now, are two vacancies. A posting that vanished and came back under a new
    id in a later run is merged into the old row instead."""
    from database.repository import JobRepository, UpsertOutcome

    def J(jid):
        return JobListing(
            source_portal="gulftalent", job_id=jid, title="Post-Doctoral Associate",
            company_name="NYU Abu Dhabi", location="Abu Dhabi, UAE", url=f"https://x/{jid}",
            posted_at=NOW, search_location="abu-dhabi", country="uae",
        )

    run1 = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(days=1)
    with db.session_scope() as s:
        repo = JobRepository(s)
        assert repo.upsert_job(J("1"), run_started_at=run1) == UpsertOutcome.NEW
        assert repo.upsert_job(J("2"), run_started_at=run1) == UpsertOutcome.NEW
    with db.session_scope() as s:
        s.query(Job).update({Job.last_seen_at: run1, Job.first_seen_at: run1})
    run2 = datetime.now(timezone.utc).replace(microsecond=0)
    with db.session_scope() as s:
        repo = JobRepository(s)
        assert repo.upsert_job(J("1"), run_started_at=run2) == UpsertOutcome.KNOWN
        # "2" vanished; "3" is the same posting re-listed → merged, not new
        assert repo.upsert_job(J("3"), run_started_at=run2) == UpsertOutcome.KNOWN
    with db.session_scope() as s:
        assert sorted(j for (j,) in s.query(Job.job_id)) == ["1", "3"]


def test_gt_uses_real_employer_behind_placeholder():
    import extractors.gulftalent as gt

    assert gt._company({"company_name": "Global Corporation", "jb_company_name": "NYU Abu Dhabi"}) == "NYU Abu Dhabi"
    assert gt._company({"company_name": "Marriott International", "jb_company_name": "Marriott"}) == "Marriott International"
    assert gt._company({}) == "Confidential"


def test_refreshed_old_jobs_on_top_do_not_stop_the_date_sorted_feed(sqlite_db, monkeypatch):
    """Naukrigulf sorts by latest posted date; employers refresh old jobs to
    the top. 40 refreshed (already stored) jobs, then 10 new ones, then the
    old tail: every new job must be read, and the stop comes in the old tail."""

    def J(i, posted):
        return JobListing(
            source_portal="naukrigulf", job_id=f"n{i}", title=f"Chef {i}", company_name="A",
            url=f"https://x/{i}", posted_at=posted, search_location="uae", country="uae",
            segment="uae",
        )

    old = [J(i, NOW - timedelta(days=10, minutes=i)) for i in range(100)]
    _seed_old(old)  # stored by an earlier run; newest stored = NOW - 10 days
    refreshed = [J(i, NOW + timedelta(minutes=-i)) for i in range(40)]           # re-dated
    new = [J(500 + i, NOW - timedelta(hours=1, minutes=i)) for i in range(10)]
    tail = [J(i, NOW - timedelta(days=10, minutes=i)) for i in range(40, 100)]  # old order
    ext = _Feed({"uae": refreshed + new + tail})
    ext.portal_name = "naukrigulf"
    ext.date_sorted = True
    result = _run(monkeypatch, ext, unit_location="uae")  # threshold 5
    assert result.jobs_new == 10
    # stops after a full streak (5 here) of old jobs past the cutoff
    assert ext.read["uae"] == 40 + 10 + 5

    # Without the date check the 40 refreshed jobs alone would have stopped it
    # after 5, and all 10 new jobs would have been missed.
    with db.session_scope() as s:
        s.query(Job).filter(Job.job_id.like("n5%")).delete(synchronize_session=False)
        s.query(Job).update({Job.first_seen_at: NOW - timedelta(days=2)})
    ext2 = _Feed({"uae": refreshed + new + tail})
    ext2.portal_name = "naukrigulf"
    assert _run(monkeypatch, ext2, unit_location="uae").jobs_new == 0
    assert ext2.read["uae"] == 5
