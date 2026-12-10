"""Analytics: windows, Gulf-time days, filtered totals, sector lines, top companies."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

import database.analytics as an
import database.db as db
from database.filters import JobFilters
from database.models import Job

UTC = timezone.utc


@pytest.fixture()
def session(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "_engine", None)
    monkeypatch.setattr(db, "_SessionLocal", None)
    monkeypatch.setattr(db, "_initialized", False)
    db.init_db(f"sqlite:///{tmp_path / 'a.db'}")
    # Freeze "now" at 10 Dec 2026, 12:00 UTC (16:00 in Dubai).
    monkeypatch.setattr(an, "_utc_now", lambda: datetime(2026, 12, 10, 12, 0, tzinfo=UTC))
    with db.session_scope() as s:
        yield s
    db.get_engine().dispose()


_n = 0


def add(s, posted: datetime, *, sector="ict", country="uae", city="dubai",
        company="Acme", portal="naukrigulf", active=True):
    global _n
    _n += 1
    s.add(Job(
        job_id=f"j{_n}", title=f"Job {_n}", company_name=company, url=f"https://x/{_n}",
        posted_at=posted, source_portal=portal, search_location=city, country=country,
        sector=sector, is_active=active,
        first_seen_at=posted, last_seen_at=posted,
    ))
    s.flush()


def fetch(s, **kw):
    return an.JobAnalytics(s).fetch(**kw)


def test_month_window_is_twelve_whole_months_any_time_of_year():
    assert an._window_start(date(2026, 3, 15), "month", 12) == date(2025, 4, 1)
    assert an._window_start(date(2026, 12, 10), "month", 12) == date(2026, 1, 1)
    assert an._generate_periods(date(2025, 4, 1), date(2026, 3, 15), "month")[0] == "2025-04"
    assert len(an._generate_periods(date(2025, 4, 1), date(2026, 3, 15), "month")) == 12


def test_week_window_starts_on_monday():
    start = an._window_start(date(2026, 12, 10), "week", 12)   # a Thursday
    assert start.weekday() == 0
    assert len(an._generate_periods(start, date(2026, 12, 10), "week")) == 12


def test_days_are_gulf_days_not_utc(session):
    # 22:30 UTC on 1 Dec is 02:30 on 2 Dec in Dubai.
    add(session, datetime(2026, 12, 1, 22, 30, tzinfo=UTC))
    tl = {p["period"]: p["count"] for p in fetch(session)["timeline"]}
    assert tl["2026-12-02"] == 1 and tl["2026-12-01"] == 0


def test_all_time_respects_filters(session):
    add(session, datetime(2026, 12, 5, 8, tzinfo=UTC), sector="ict")
    add(session, datetime(2026, 12, 5, 8, tzinfo=UTC), sector="non_ict")
    add(session, datetime(2025, 1, 5, 8, tzinfo=UTC), sector="ict")          # outside range
    add(session, datetime(2026, 12, 5, 8, tzinfo=UTC), sector="ict", active=False)
    r = fetch(session, filters=JobFilters(sector="ict"))
    assert r["total_in_range"] == 1
    assert r["total_all_time"] == 2


def test_sector_lines_add_up_to_total(session):
    for d in (1, 1, 3, 9):
        add(session, datetime(2026, 12, d, 8, tzinfo=UTC), sector="ict")
    for d in (1, 3):
        add(session, datetime(2026, 12, d, 8, tzinfo=UTC), sector="non_ict")
    r = fetch(session)
    lines = {s["key"]: s["timeline"] for s in r["by_sector_timeline"]}
    for i, point in enumerate(r["timeline"]):
        assert point["count"] == lines["ict"][i]["count"] + lines["non_ict"][i]["count"]
    assert r["total_in_range"] == 6
    assert {x["key"]: x["count"] for x in r["by_sector"]} == {"ict": 4, "non_ict": 2}
    assert r["peak_period"] == "2026-12-01" and r["peak_period_count"] == 3


def test_weekly_and_monthly_totals_match_daily(session):
    for d in range(1, 11):
        add(session, datetime(2026, 12, d, 8, tzinfo=UTC))
    add(session, datetime(2026, 11, 20, 8, tzinfo=UTC))
    for g in ("week", "month"):
        r = fetch(session, granularity=g)
        assert sum(p["count"] for p in r["timeline"]) == r["total_in_range"] == 11


def test_city_lines_match_city_totals(session):
    for c, n in (("dubai", 3), ("riyadh", 2)):
        for _ in range(n):
            add(session, datetime(2026, 12, 4, 8, tzinfo=UTC), city=c)
    r = fetch(session)
    for row in r["by_city"]:
        assert sum(p["count"] for p in row["timeline"]) == row["total"]
    assert [c["city"] for c in r["city_totals"]] == ["dubai", "riyadh"]


def test_top_companies_skip_placeholders(session):
    t = datetime(2026, 12, 4, 8, tzinfo=UTC)
    for name, n in (("Confidential Company", 5), ("Global Corporation", 4), ("Emirates NBD", 3), ("Talabat", 2)):
        for _ in range(n):
            add(session, t, company=name)
    names = [c["key"] for c in fetch(session)["top_companies"]]
    assert names == ["Emirates NBD", "Talabat"]
