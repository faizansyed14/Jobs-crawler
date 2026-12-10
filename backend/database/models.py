from __future__ import annotations

from datetime import datetime
from typing import Any, Optional
from uuid import uuid4

from sqlalchemy import (
    Boolean,
    DateTime,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class Job(Base):
    __tablename__ = "jobs"
    __table_args__ = (
        UniqueConstraint("source_portal", "job_id", name="uq_portal_job"),
        Index("idx_jobs_portal_posted", "source_portal", "posted_at"),
        Index("idx_jobs_active", "source_portal", "is_active"),
        Index("idx_jobs_search_location", "search_location"),
        Index("idx_jobs_industry", "industry"),
        Index("idx_jobs_fingerprint", "source_portal", "content_fingerprint"),
        # Listing / export / analytics: WHERE is_active [AND filter] ORDER BY posted_at
        Index("idx_jobs_active_posted", "is_active", "posted_at"),
        Index("idx_jobs_active_loc_posted", "is_active", "search_location", "posted_at"),
        Index("idx_jobs_active_country_posted", "is_active", "country", "posted_at"),
        Index("idx_jobs_active_sector_posted", "is_active", "sector", "posted_at"),
    )

    id: Mapped[Any] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    source_portal: Mapped[str] = mapped_column(String(50), nullable=False)
    job_id: Mapped[str] = mapped_column(String(100), nullable=False)

    title: Mapped[str] = mapped_column(String(500), nullable=False)
    company_name: Mapped[str] = mapped_column(String(500), nullable=False)
    location: Mapped[Optional[str]] = mapped_column(String(255))
    url: Mapped[str] = mapped_column(Text, nullable=False)
    salary: Mapped[Optional[str]] = mapped_column(String(255))
    posted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    search_location: Mapped[Optional[str]] = mapped_column(String(100))
    industry: Mapped[Optional[str]] = mapped_column(String(100))
    # Gulf country key (core.gulf): uae, saudi-arabia, qatar, kuwait, bahrain, oman.
    country: Mapped[Optional[str]] = mapped_column(String(32))
    # core.sector: "ict" (software, cyber, cloud, data, telecom, IT…) | "non_ict".
    sector: Mapped[Optional[str]] = mapped_column(String(10))

    content_fingerprint: Mapped[Optional[str]] = mapped_column(String(64))

    first_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


class CrawlState(Base):
    __tablename__ = "crawl_state"

    source_portal: Mapped[str] = mapped_column(String(50), primary_key=True)
    last_run_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    last_success_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[Optional[str]] = mapped_column(Text)
    last_locations: Mapped[Optional[str]] = mapped_column(Text)
    last_industry: Mapped[Optional[str]] = mapped_column(String(100))
    last_new_count: Mapped[int] = mapped_column(Integer, default=0)


class CrawlRun(Base):
    __tablename__ = "crawl_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    source_portal: Mapped[str] = mapped_column(String(50), nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ended_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    locations: Mapped[Optional[str]] = mapped_column(Text)
    industry: Mapped[Optional[str]] = mapped_column(String(100))
    jobs_found: Mapped[int] = mapped_column(Integer, default=0)
    jobs_new: Mapped[int] = mapped_column(Integer, default=0)
    pages_crawled: Mapped[int] = mapped_column(Integer, default=0)
    stop_reason: Mapped[Optional[str]] = mapped_column(String(100))
    error_message: Mapped[Optional[str]] = mapped_column(Text)
    extraction_method: Mapped[Optional[str]] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(String(20), default="running")

class RuntimeKV(Base):
    """Small shared state between API and worker processes (JSON values).

    Keys: live_status, cancel_request, schedule.
    """

    __tablename__ = "runtime_kv"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class CrawlCommand(Base):
    """Crawl queue: the API enqueues, the single active worker executes."""

    __tablename__ = "crawl_commands"
    __table_args__ = (Index("idx_crawl_commands_status", "status", "id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)  # crawl | full_sweep
    payload: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    # pending | running | done | failed | cancelled | interrupted
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="pending")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    started_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    error: Mapped[Optional[str]] = mapped_column(Text)


class ExportJob(Base):
    """Background Excel/CSV export (big exports never block a request)."""

    __tablename__ = "export_jobs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    fmt: Mapped[str] = mapped_column(String(8), nullable=False)  # xlsx | csv
    filters: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    # queued | running | done | failed
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="queued")
    total_rows: Mapped[int] = mapped_column(Integer, default=0)
    rows_written: Mapped[int] = mapped_column(Integer, default=0)
    file_name: Mapped[Optional[str]] = mapped_column(String(255))
    file_path: Mapped[Optional[str]] = mapped_column(Text)
    file_size: Mapped[Optional[int]] = mapped_column(Integer)
    error: Mapped[Optional[str]] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
