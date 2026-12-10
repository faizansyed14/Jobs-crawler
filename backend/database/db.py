from __future__ import annotations

from contextlib import contextmanager
from typing import Generator, Iterator

from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from config.settings import get_settings
from database.models import Base, Job

_engine: Engine | None = None
_SessionLocal: sessionmaker[Session] | None = None


def get_engine(database_url: str | None = None) -> Engine:
    global _engine, _SessionLocal
    if _engine is None:
        url = database_url or get_settings().database_url
        settings = get_settings()
        connect_args: dict = {}
        engine_kwargs: dict = {"future": True, "pool_pre_ping": True}
        if url.startswith("sqlite"):
            connect_args = {"check_same_thread": False, "timeout": 30}
        else:
            # Postgres: bounded pool per process (API workers × pool ≤ max_connections)
            engine_kwargs.update(
                pool_size=settings.db_pool_size,
                max_overflow=settings.db_max_overflow,
                pool_recycle=settings.db_pool_recycle_seconds,
                pool_timeout=30,
            )
        _engine = create_engine(url, connect_args=connect_args, **engine_kwargs)
        if url.startswith("sqlite"):
            from sqlalchemy import event

            @event.listens_for(_engine, "connect")
            def _set_sqlite_pragma(dbapi_connection, connection_record):  # noqa: ARG001
                cursor = dbapi_connection.cursor()
                cursor.execute("PRAGMA journal_mode=WAL")
                cursor.execute("PRAGMA busy_timeout=30000")
                cursor.close()

        _SessionLocal = sessionmaker(
            bind=_engine, autoflush=False, autocommit=False, future=True
        )
    return _engine


_initialized = False


def init_db(database_url: str | None = None) -> None:
    """Create tables + light migrations. Cheap after the first call per process."""
    global _initialized
    if _initialized and database_url is None:
        return
    engine = get_engine(database_url)
    if engine.dialect.name == "postgresql":
        # API workers + crawler start together: serialize DDL with a lock.
        with engine.begin() as conn:
            conn.execute(text("SELECT pg_advisory_xact_lock(72110001)"))
            Base.metadata.create_all(bind=conn)
    else:
        Base.metadata.create_all(bind=engine)
    _migrate_schema(engine)
    _initialized = True


def _migrate_schema(engine: Engine) -> None:
    """Lightweight column/index upgrades for existing SQLite/Postgres DBs."""
    insp = inspect(engine)
    if not insp.has_table("jobs"):
        return
    cols = {c["name"] for c in insp.get_columns("jobs")}
    with engine.begin() as conn:
        for name, ddl in (
            ("content_fingerprint", "VARCHAR(64)"),
            ("country", "VARCHAR(32)"),
            ("sector", "VARCHAR(10)"),
        ):
            if name not in cols:
                conn.execute(text(f"ALTER TABLE jobs ADD COLUMN {name} {ddl}"))
        dialect = engine.dialect.name
        if dialect == "sqlite":
            conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS idx_jobs_fingerprint "
                    "ON jobs (source_portal, content_fingerprint)"
                )
            )
        elif dialect == "postgresql":
            conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS idx_jobs_fingerprint "
                    "ON jobs (source_portal, content_fingerprint)"
                )
            )
            # Industry filter is case-insensitive (lower(industry) = ...)
            conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS idx_jobs_industry_lower "
                    "ON jobs (lower(industry))"
                )
            )
        for name, cols in (
            ("idx_jobs_active_posted", "is_active, posted_at"),
            ("idx_jobs_active_loc_posted", "is_active, search_location, posted_at"),
            ("idx_jobs_active_country_posted", "is_active, country, posted_at"),
            ("idx_jobs_active_sector_posted", "is_active, sector, posted_at"),
        ):
            conn.execute(text(f"CREATE INDEX IF NOT EXISTS {name} ON jobs ({cols})"))
    _backfill_fingerprints(engine)


def _backfill_fingerprints(engine: Engine) -> None:
    """Fill fingerprints that are still NULL (small, at startup)."""
    from core.job_fingerprint import job_content_fingerprint

    with Session(engine) as session:
        rows = list(
            session.execute(
                select(Job).where(Job.content_fingerprint.is_(None)).limit(5000)
            ).scalars()
        )
        for job in rows:
            job.content_fingerprint = job_content_fingerprint(
                source_portal=job.source_portal,
                title=job.title,
                company_name=job.company_name,
                posted_at=job.posted_at,
                location=job.location,
            )
        if rows:
            session.commit()


def refingerprint_all_jobs(batch: int = 5000) -> int:
    """Recompute every stored fingerprint with the current recipe (one-time,
    after FINGERPRINT_VERSION changes). Keyset-paged, so it is fine for lakhs
    of rows. Returns the number of rows processed."""
    from sqlalchemy import update

    from core.job_fingerprint import job_content_fingerprint

    engine = get_engine()
    done = 0
    last_id = ""
    while True:
        with Session(engine) as session:
            rows = session.execute(
                select(
                    Job.id, Job.source_portal, Job.title, Job.company_name,
                    Job.posted_at, Job.location,
                )
                .where(Job.id > last_id)
                .order_by(Job.id)
                .limit(batch)
            ).all()
            if not rows:
                return done
            session.execute(
                update(Job),
                [
                    {
                        "id": r.id,
                        "content_fingerprint": job_content_fingerprint(
                            source_portal=r.source_portal,
                            title=r.title,
                            company_name=r.company_name,
                            posted_at=r.posted_at,
                            location=r.location,
                        ),
                    }
                    for r in rows
                ],
            )
            session.commit()
            done += len(rows)
            last_id = rows[-1].id


def reclassify_all_jobs(batch: int = 5000) -> int:
    """Set country + ICT/non-ICT sector on every stored job (one-time, and
    again whenever core.sector.CLASSIFIER_VERSION changes). Keyset-paged."""
    from sqlalchemy import update

    from core import gulf
    from core.sector import classify

    engine = get_engine()
    done = 0
    last_id = ""
    while True:
        with Session(engine) as session:
            rows = session.execute(
                select(Job.id, Job.title, Job.location, Job.search_location)
                .where(Job.id > last_id)
                .order_by(Job.id)
                .limit(batch)
            ).all()
            if not rows:
                return done
            session.execute(
                update(Job),
                [
                    {
                        "id": r.id,
                        "country": gulf.search_location_country(r.search_location)
                        or gulf.country_of(r.location),
                        # Title only (portal category / skills are not stored);
                        # the next crawl re-tags every job it sees with them.
                        "sector": classify(r.title),
                    }
                    for r in rows
                ],
            )
            session.commit()
            done += len(rows)
            last_id = rows[-1].id


@contextmanager
def session_scope() -> Iterator[Session]:
    get_engine()
    assert _SessionLocal is not None
    session = _SessionLocal()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def get_session() -> Generator[Session, None, None]:
    get_engine()
    assert _SessionLocal is not None
    session = _SessionLocal()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()