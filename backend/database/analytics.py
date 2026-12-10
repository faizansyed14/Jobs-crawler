"""Posting analytics over stored jobs (counts by posted date, never crawl date).

Days are Gulf days: a job is counted on its posted date in Gulf Standard Time
(UTC+4, Dubai/Muscat; no daylight saving), not in UTC. Saudi Arabia, Qatar,
Kuwait and Bahrain are UTC+3, one hour off; for daily counts that only moves
jobs posted between 00:00 and 01:00 local time.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from typing import Any, Literal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from database.filters import JobFilters
from database.models import Job

Granularity = Literal["day", "week", "month"]

_DEFAULT_LOOKBACK: dict[str, int] = {"day": 30, "week": 12, "month": 12}

GULF_TZ = timezone(timedelta(hours=4), "GST")
_GULF_OFFSET_SQLITE = "+4 hours"
_GULF_TZ_PG = "Asia/Dubai"

# Placeholder employer names: not real companies, left out of "top companies".
_HIDDEN_COMPANIES = frozenset({
    "", "confidential", "confidential company", "confidential employer",
    "company confidential", "global corporation", "undisclosed",
    "a leading company", "leading company",
})


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _day_expr(dialect: str, column: Any) -> Any:
    """The Gulf calendar day of a timestamp, as 'YYYY-MM-DD'."""
    if dialect == "sqlite":
        return func.strftime("%Y-%m-%d", column, _GULF_OFFSET_SQLITE)
    return func.to_char(func.timezone(_GULF_TZ_PG, column), "YYYY-MM-DD")


def _period_key(value: date, granularity: Granularity) -> str:
    if granularity == "day":
        return value.isoformat()
    if granularity == "week":
        iso = value.isocalendar()
        return f"{iso.year}-W{iso.week:02d}"
    return f"{value.year}-{value.month:02d}"


def _window_start(today: date, granularity: Granularity, periods: int) -> date:
    """First day of the window: whole weeks (Monday) and whole months."""
    periods = max(1, periods)
    if granularity == "day":
        return today - timedelta(days=periods - 1)
    if granularity == "week":
        monday = today - timedelta(days=today.weekday())
        return monday - timedelta(weeks=periods - 1)
    months = today.year * 12 + (today.month - 1) - (periods - 1)
    return date(months // 12, months % 12 + 1, 1)


def _generate_periods(since: date, until: date, granularity: Granularity) -> list[str]:
    out: list[str] = []
    cursor = since
    while cursor <= until:
        key = _period_key(cursor, granularity)
        if not out or out[-1] != key:
            out.append(key)
        if granularity == "day":
            cursor += timedelta(days=1)
        elif granularity == "week":
            cursor += timedelta(weeks=1)
        else:
            cursor = date(cursor.year + cursor.month // 12, cursor.month % 12 + 1, 1)
    return out


def _bucket(daily: list[tuple[str, int]], granularity: Granularity) -> dict[str, int]:
    totals: dict[str, int] = defaultdict(int)
    for day_str, count in daily:
        try:
            d = date.fromisoformat(day_str)
        except ValueError:
            continue
        totals[_period_key(d, granularity)] += count
    return totals


def _timeline(counts: dict[str, int], periods: list[str]) -> list[dict[str, Any]]:
    return [{"period": p, "count": int(counts.get(p, 0))} for p in periods]


class JobAnalytics:
    """Aggregate job posting counts from stored crawl data."""

    def __init__(self, session: Session) -> None:
        self.session = session
        bind = session.get_bind()
        self.dialect = bind.dialect.name if bind is not None else "sqlite"

    def _daily(self, clauses: list[Any], *extra_cols: Any) -> list[Any]:
        day = _day_expr(self.dialect, Job.posted_at)
        stmt = (
            select(day.label("day"), *extra_cols, func.count().label("count"))
            .where(*clauses)
            .group_by(day, *extra_cols)
        )
        return [r for r in self.session.execute(stmt).all() if r.day]

    def _count(self, clauses: list[Any]) -> int:
        return int(
            self.session.execute(select(func.count()).select_from(Job).where(*clauses)).scalar()
            or 0
        )

    def _breakdown(self, clauses: list[Any], column: Any) -> list[dict[str, Any]]:
        rows = self.session.execute(
            select(column, func.count().label("count"))
            .where(*clauses, column.is_not(None))
            .group_by(column)
            .order_by(func.count().desc())
        ).all()
        return [{"key": str(r[0]), "count": int(r.count or 0)} for r in rows]

    def _top_companies(self, clauses: list[Any], limit: int) -> list[dict[str, Any]]:
        rows = self.session.execute(
            select(Job.company_name, func.count().label("count"))
            .where(*clauses)
            .group_by(Job.company_name)
            .order_by(func.count().desc())
            .limit(limit + len(_HIDDEN_COMPANIES))
        ).all()
        out = [
            {"key": str(r.company_name).strip(), "count": int(r.count or 0)}
            for r in rows
            if str(r.company_name or "").strip().lower() not in _HIDDEN_COMPANIES
        ]
        return out[:limit]

    def fetch(
        self,
        *,
        granularity: Granularity = "day",
        filters: JobFilters = JobFilters(),
        lookback: int | None = None,
        top_cities: int = 8,
        top_companies: int = 10,
    ) -> dict[str, Any]:
        periods_n = lookback or _DEFAULT_LOOKBACK[granularity]
        now = _utc_now()
        today = now.astimezone(GULF_TZ).date()
        since_date = _window_start(today, granularity, periods_n)
        # Midnight Gulf time, passed as UTC: SQLite stores naive UTC strings and
        # would ignore the offset.
        since_dt = datetime.combine(
            since_date, datetime.min.time(), tzinfo=GULF_TZ
        ).astimezone(timezone.utc)
        periods = _generate_periods(since_date, today, granularity)

        all_clauses = filters.clauses()
        base = [*all_clauses, Job.posted_at >= since_dt]

        total_in_range = self._count(base)
        total_all_time = self._count(all_clauses)

        # One query for the total line, the ICT/non-ICT lines and the sector split.
        by_day_sector = self._daily(base, Job.sector)
        total_daily: dict[str, int] = defaultdict(int)
        sector_daily: dict[str, list[tuple[str, int]]] = defaultdict(list)
        for r in by_day_sector:
            total_daily[str(r.day)] += int(r.count or 0)
            if r.sector:
                sector_daily[str(r.sector)].append((str(r.day), int(r.count or 0)))

        total_counts = _bucket(list(total_daily.items()), granularity)
        timeline = _timeline(total_counts, periods)
        by_sector_timeline = [
            {"key": key, "timeline": _timeline(_bucket(rows, granularity), periods)}
            for key, rows in sorted(sector_daily.items())
        ]

        city_totals = [
            {"city": row["key"], "count": row["count"]}
            for row in self._breakdown(base, Job.search_location)
        ]
        by_city: list[dict[str, Any]] = []
        if not filters.location and city_totals:
            keep = [c["city"] for c in city_totals[:top_cities]]
            city_daily: dict[str, list[tuple[str, int]]] = defaultdict(list)
            for r in self._daily([*base, Job.search_location.in_(keep)], Job.search_location):
                city_daily[str(r.search_location)].append((str(r.day), int(r.count or 0)))
            for row in city_totals[:top_cities]:
                by_city.append({
                    "city": row["city"],
                    "total": row["count"],
                    "timeline": _timeline(_bucket(city_daily[row["city"]], granularity), periods),
                })

        peak = max(timeline, key=lambda p: p["count"], default=None)
        avg = round(total_in_range / max(len(timeline), 1), 1)

        return {
            "granularity": granularity,
            "lookback": periods_n,
            "timezone": "GST (UTC+4)",
            "since": since_dt.isoformat(),
            "until": now.isoformat(),
            "total_in_range": total_in_range,
            "total_all_time": total_all_time,
            "average_per_period": avg,
            "peak_period_count": peak["count"] if peak else 0,
            "peak_period": peak["period"] if peak and peak["count"] else None,
            "timeline": timeline,
            "by_sector_timeline": by_sector_timeline,
            "city_totals": city_totals,
            "by_city": by_city,
            "by_portal": [
                {"portal": row["key"], "count": row["count"]}
                for row in self._breakdown(base, Job.source_portal)
            ],
            "by_sector": self._breakdown(base, Job.sector),
            "by_country": self._breakdown(base, Job.country),
            "top_companies": self._top_companies(base, top_companies),
        }
