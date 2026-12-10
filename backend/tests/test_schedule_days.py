"""Weekday selection for the scheduled full sweep."""
from datetime import datetime, timedelta, timezone

import pytest

from core import scheduler

TZ = timezone(timedelta(hours=4))
CFG = {"enabled": True, "time": "08:00", "jitter_minutes": 0, "armed_at": None, "days": [0, 2, 4]}
NO_RUNS = {"last_run_date": None}


@pytest.fixture(autouse=True)
def _fixed_tz(monkeypatch):
    monkeypatch.setattr(scheduler, "_tz", lambda: TZ)


def at(y, m, d, hh, mm=0):
    return datetime(y, m, d, hh, mm, tzinfo=TZ)


def test_default_is_mon_wed_fri():
    assert scheduler._DEFAULT_CONFIG["days"] == [0, 2, 4]


def test_due_only_on_selected_days():
    mon, tue = at(2026, 12, 7, 8, 30), at(2026, 12, 8, 8, 30)
    assert scheduler._is_due_today(CFG, NO_RUNS, mon, scheduler._planned_for(mon.date(), CFG))
    assert not scheduler._is_due_today(CFG, NO_RUNS, tue, scheduler._planned_for(tue.date(), CFG))


def test_next_run_skips_to_next_selected_day():
    # Friday after the run -> next Monday 08:00
    fri_eve = at(2026, 12, 11, 20)
    nxt = scheduler._next_run(CFG, {"last_run_date": "2026-12-11"}, fri_eve)
    assert nxt == at(2026, 12, 14, 8)
    # Tuesday morning -> Wednesday 08:00
    assert scheduler._next_run(CFG, NO_RUNS, at(2026, 12, 8, 7)) == at(2026, 12, 9, 8)
    # Monday before 08:00 -> today
    assert scheduler._next_run(CFG, NO_RUNS, at(2026, 12, 7, 7)) == at(2026, 12, 7, 8)


def test_clean_days_validation():
    assert scheduler._clean_days([4, 0, 2, 2]) == [0, 2, 4]
    for bad in ([], [7], [-1], ["mon"], [True], "0,2,4"):
        with pytest.raises(ValueError):
            scheduler._clean_days(bad)
