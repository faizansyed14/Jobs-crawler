"""One definition of the job filters, shared by the job list, exports and analytics."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from sqlalchemy import func

from core.gulf import GULF_COUNTRY_KEYS
from core.sector import SECTORS
from database.models import Job

GULF = "gulf"  # country filter value: all six GCC countries


@dataclass(frozen=True)
class JobFilters:
    portal: str | None = None
    location: str | None = None   # search_location key (city, or country key)
    industry: str | None = None
    country: str | None = None    # a GULF_COUNTRY_KEYS key, or "gulf"
    sector: str | None = None     # "ict" | "non_ict"

    def __post_init__(self) -> None:
        if self.country and self.country != GULF and self.country not in GULF_COUNTRY_KEYS:
            raise ValueError(f"Unknown country {self.country!r}")
        if self.sector and self.sector not in SECTORS:
            raise ValueError(f"Unknown category {self.sector!r} (use ict or non_ict)")

    def clauses(self) -> list[Any]:
        out: list[Any] = [Job.is_active.is_(True)]
        if self.portal:
            out.append(Job.source_portal == self.portal)
        if self.location:
            out.append(Job.search_location == self.location)
        if self.industry:
            out.append(func.lower(Job.industry) == self.industry.lower())
        if self.country == GULF:
            out.append(Job.country.in_(GULF_COUNTRY_KEYS))
        elif self.country:
            out.append(Job.country == self.country)
        if self.sector:
            out.append(Job.sector == self.sector)
        return out

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)
