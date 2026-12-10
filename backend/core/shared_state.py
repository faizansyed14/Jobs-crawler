"""State shared between the API process(es) and the crawler worker, via the DB.

- KV store: live crawl status, cancel requests, daily schedule.
- Command queue: the API enqueues crawls, the worker claims and runs them.
- Worker lease: a Postgres advisory lock so only one worker crawls at a time
  (extra worker containers wait on standby and take over if it dies).
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select, text, update
from sqlalchemy.exc import IntegrityError

from database.db import get_engine, init_db, session_scope
from database.models import CrawlCommand, RuntimeKV

logger = logging.getLogger(__name__)

_WORKER_LOCK_KEY = 72110002


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


# ── key/value ───────────────────────────────────────────────────────────────

def kv_get(key: str) -> Any | None:
    with session_scope() as session:
        row = session.get(RuntimeKV, key)
        if row is None:
            return None
        try:
            return json.loads(row.value)
        except json.JSONDecodeError:
            return None


def kv_put(key: str, value: Any) -> None:
    raw = json.dumps(value, default=str)
    for attempt in range(2):
        try:
            with session_scope() as session:
                row = session.get(RuntimeKV, key)
                if row is None:
                    session.add(RuntimeKV(key=key, value=raw, updated_at=_utcnow()))
                else:
                    row.value = raw
                    row.updated_at = _utcnow()
            return
        except IntegrityError:
            if attempt:  # two processes inserted the same new key at once
                raise


# ── command queue ───────────────────────────────────────────────────────────

def enqueue(kind: str, payload: dict[str, Any]) -> int:
    with session_scope() as session:
        cmd = CrawlCommand(kind=kind, payload=json.dumps(payload), status="pending")
        session.add(cmd)
        session.flush()
        return int(cmd.id)


def has_active_command(*, include_running: bool = True) -> bool:
    """Is a crawl queued (pending) or, optionally, being executed (running)?"""
    statuses = ("pending", "running") if include_running else ("pending",)
    with session_scope() as session:
        row = session.execute(
            select(CrawlCommand.id).where(CrawlCommand.status.in_(statuses)).limit(1)
        ).scalar_one_or_none()
        return row is not None


def pending_command() -> dict[str, Any] | None:
    with session_scope() as session:
        cmd = session.execute(
            select(CrawlCommand)
            .where(CrawlCommand.status == "pending")
            .order_by(CrawlCommand.id)
            .limit(1)
        ).scalar_one_or_none()
        if cmd is None:
            return None
        return {"id": cmd.id, "kind": cmd.kind, "payload": json.loads(cmd.payload)}


def claim_next() -> dict[str, Any] | None:
    """Atomically take the oldest pending command (worker only)."""
    with session_scope() as session:
        stmt = (
            select(CrawlCommand)
            .where(CrawlCommand.status == "pending")
            .order_by(CrawlCommand.id)
            .limit(1)
        )
        if session.bind is not None and session.bind.dialect.name == "postgresql":
            stmt = stmt.with_for_update(skip_locked=True)
        cmd = session.execute(stmt).scalar_one_or_none()
        if cmd is None:
            return None
        cmd.status = "running"
        cmd.started_at = _utcnow()
        return {"id": cmd.id, "kind": cmd.kind, "payload": json.loads(cmd.payload)}


def finish_command(cmd_id: int, status: str, error: str | None = None) -> None:
    with session_scope() as session:
        session.execute(
            update(CrawlCommand)
            .where(CrawlCommand.id == cmd_id)
            .values(status=status, finished_at=_utcnow(), error=error)
        )


def cancel_pending_commands() -> int:
    with session_scope() as session:
        res = session.execute(
            update(CrawlCommand)
            .where(CrawlCommand.status == "pending")
            .values(status="cancelled", finished_at=_utcnow())
        )
        return int(res.rowcount or 0)


def mark_orphaned_running(reason: str = "interrupted") -> int:
    """Commands left 'running' by a worker that died (call while holding the lease)."""
    with session_scope() as session:
        res = session.execute(
            update(CrawlCommand)
            .where(CrawlCommand.status == "running")
            .values(status=reason, finished_at=_utcnow(), error="worker restarted")
        )
        return int(res.rowcount or 0)


# ── worker lease ────────────────────────────────────────────────────────────

class WorkerLease:
    """Only one crawler worker may run. Postgres: session advisory lock held on
    a dedicated connection (auto-released if the worker dies). SQLite: no-op
    (single-process dev setup)."""

    def __init__(self) -> None:
        self._conn = None

    def try_acquire(self) -> bool:
        init_db()
        engine = get_engine()
        if engine.dialect.name != "postgresql":
            return True
        if self._conn is not None:
            return True
        conn = engine.connect()
        got = bool(
            conn.execute(
                text("SELECT pg_try_advisory_lock(:k)"), {"k": _WORKER_LOCK_KEY}
            ).scalar()
        )
        conn.commit()
        if got:
            self._conn = conn
        else:
            conn.close()
        return got

    def still_held(self) -> bool:
        if get_engine().dialect.name != "postgresql":
            return True
        if self._conn is None:
            return False
        try:
            self._conn.execute(text("SELECT 1"))
            self._conn.commit()
            return True
        except Exception:  # noqa: BLE001
            logger.warning("Worker lease connection lost")
            self.release()
            return False

    def release(self) -> None:
        if self._conn is None:
            return
        try:
            self._conn.execute(
                text("SELECT pg_advisory_unlock(:k)"), {"k": _WORKER_LOCK_KEY}
            )
            self._conn.commit()
        except Exception:  # noqa: BLE001
            pass
        try:
            self._conn.close()
        except Exception:  # noqa: BLE001
            pass
        self._conn = None
