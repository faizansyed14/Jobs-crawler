"""Crawler worker: runs queued crawls and the daily schedule.

APP_ROLE=all    → started as a background thread inside the API process.
APP_ROLE=worker → `python main.py worker` (its own process / container).

Only one worker crawls at a time (Postgres advisory lock). Extra workers wait
on standby and take over automatically if the active one dies.
"""
from __future__ import annotations

import logging
import threading
from typing import Any

from browsers._limits import reap_zombie_children
from core import live_status, scheduler, shared_state

logger = logging.getLogger(__name__)

_POLL_SECONDS = 2.0
_HEARTBEAT_SECONDS = 5.0
_LEASE_CHECK_SECONDS = 30.0
_STANDBY_RETRY_SECONDS = 15.0


def execute_crawl_payload(payload: dict[str, Any]) -> Any:
    """Run a crawl request (same shape as the API's CrawlRequest)."""
    from orchestrator import run_crawl, run_distributed_crawl

    portals: list[str] = []
    for raw in payload.get("portals") or []:
        key = str(raw).strip().lower()
        if key and key not in portals:
            portals.append(key)
    if not portals:
        portals = [payload.get("portal") or "naukrigulf"]

    if len(portals) > 1 or payload.get("all_industries"):
        return run_distributed_crawl(
            portals=portals,
            locations=payload["locations"],
            industries=payload.get("industries"),
            all_industries=bool(payload.get("all_industries")),
            max_pages=payload.get("max_pages"),
        )
    return run_crawl(
        portal=portals[0],
        locations=payload["locations"],
        industry=payload.get("industry"),
        industries=payload.get("industries"),
        max_pages=payload.get("max_pages"),
    )


class CrawlWorker:
    def __init__(self) -> None:
        self._stop = threading.Event()
        self._lease = shared_state.WorkerLease()
        self._lease_lost = threading.Event()

    def stop(self) -> None:
        self._stop.set()
        if live_status.is_owner() and live_status.is_running():
            live_status.request_cancel()

    # ── lifecycle ──────────────────────────────────────────────────────────
    def run_forever(self) -> None:
        while not self._stop.is_set():
            if not self._acquire():
                return
            try:
                self._serve()
            finally:
                live_status.set_owner(False)
                self._lease.release()
            if self._lease_lost.is_set() and not self._stop.is_set():
                logger.error("Worker lease lost: returning to standby")
                self._lease_lost.clear()

    def _acquire(self) -> bool:
        logged = False
        while not self._stop.is_set():
            try:
                if self._lease.try_acquire():
                    logger.info("Crawler worker active (lease acquired)")
                    return True
            except Exception:  # noqa: BLE001 - DB not up yet
                logger.warning("Worker could not reach DB: retrying", exc_info=True)
            if not logged:
                logger.info("Another crawler worker is active: standing by")
                logged = True
            self._stop.wait(_STANDBY_RETRY_SECONDS)
        return False

    def _serve(self) -> None:
        live_status.set_owner(True)
        n = shared_state.mark_orphaned_running()
        if n:
            logger.warning("Marked %s crawl command(s) left running as interrupted", n)
        scheduler.recover_after_restart()
        live_status.publish(force=True)  # overwrite any stale "running" status
        self._upgrade_fingerprints()
        self._classify_jobs()

        hb_stop = threading.Event()
        hb = threading.Thread(
            target=self._heartbeat, args=(hb_stop,), name="worker-heartbeat", daemon=True
        )
        hb.start()
        try:
            while not self._stop.is_set() and not self._lease_lost.is_set():
                try:
                    cmd = shared_state.claim_next()
                    if cmd:
                        self._execute(cmd)
                        continue
                    scheduler.tick()
                except Exception:  # noqa: BLE001 - the loop must survive anything
                    logger.exception("Worker loop error")
                self._stop.wait(_POLL_SECONDS)
        finally:
            hb_stop.set()

    @staticmethod
    def _upgrade_fingerprints() -> None:
        """One-time: recompute duplicate fingerprints after the recipe changed."""
        from core.job_fingerprint import FINGERPRINT_VERSION
        from database.db import refingerprint_all_jobs

        try:
            current = (shared_state.kv_get("fingerprint_version") or {}).get("v")
            if current == FINGERPRINT_VERSION:
                return
            logger.info("Updating duplicate fingerprints to v%s…", FINGERPRINT_VERSION)
            n = refingerprint_all_jobs()
            shared_state.kv_put("fingerprint_version", {"v": FINGERPRINT_VERSION})
            logger.info("Fingerprints updated for %s stored jobs", n)
        except Exception:  # noqa: BLE001 - never block crawling on this
            logger.exception("Fingerprint upgrade failed: will retry on next start")

    @staticmethod
    def _classify_jobs() -> None:
        """One-time (per classifier version): country + ICT/non-ICT on old jobs."""
        from core.sector import CLASSIFIER_VERSION
        from database.db import reclassify_all_jobs

        try:
            current = (shared_state.kv_get("classifier_version") or {}).get("v")
            if current == CLASSIFIER_VERSION:
                return
            logger.info("Classifying stored jobs (country, ICT/non-ICT) v%s…", CLASSIFIER_VERSION)
            n = reclassify_all_jobs()
            shared_state.kv_put("classifier_version", {"v": CLASSIFIER_VERSION})
            logger.info("Classified %s stored jobs", n)
        except Exception:  # noqa: BLE001 - never block crawling on this
            logger.exception("Job classification failed: will retry on next start")

    def _heartbeat(self, stop: threading.Event) -> None:
        since_lease_check = 0.0
        while not stop.wait(_HEARTBEAT_SECONDS):
            live_status.publish(force=True)
            reap_zombie_children()  # finished Chrome processes
            since_lease_check += _HEARTBEAT_SECONDS
            if since_lease_check >= _LEASE_CHECK_SECONDS:
                since_lease_check = 0.0
                if not self._lease.still_held() and not self._lease.try_acquire():
                    # Another worker took over - stop crawling here.
                    self._lease_lost.set()
                    if live_status.is_running():
                        live_status.request_cancel()
                    return

    # ── commands ───────────────────────────────────────────────────────────
    def _execute(self, cmd: dict[str, Any]) -> None:
        cmd_id = int(cmd["id"])
        kind = cmd["kind"]
        payload = cmd.get("payload") or {}
        logger.info("Running command #%s (%s)", cmd_id, kind)
        live_status.set_run_token(f"cmd-{cmd_id}")
        status, error = "done", None
        try:
            if kind == "full_sweep":
                summary = scheduler.run_full_sweep(trigger=payload.get("trigger", "manual"))
                if summary is None:
                    status, error = "failed", "a crawl was already running"
                elif summary.get("stop_reason") == "cancelled":
                    status = "cancelled"
                elif summary.get("error"):
                    error = str(summary["error"])
            elif kind == "crawl":
                result = execute_crawl_payload(payload)
                if result.stop_reason == "cancelled":
                    status = "cancelled"
                elif not result.success:
                    status, error = "failed", result.error
            else:
                status, error = "failed", f"unknown command kind {kind!r}"
        except Exception as exc:  # noqa: BLE001
            logger.exception("Command #%s failed", cmd_id)
            status, error = "failed", str(exc)
            if live_status.is_running():
                live_status.finish(result=None, error=str(exc))
        finally:
            shared_state.finish_command(cmd_id, status, error)
            live_status.set_run_token(None)


_embedded: CrawlWorker | None = None
_embedded_thread: threading.Thread | None = None


def start_embedded() -> None:
    """APP_ROLE=all: run the worker inside the API process."""
    global _embedded, _embedded_thread
    if _embedded_thread and _embedded_thread.is_alive():
        return
    _embedded = CrawlWorker()
    _embedded_thread = threading.Thread(
        target=_embedded.run_forever, name="crawler-worker", daemon=True
    )
    _embedded_thread.start()


def stop_embedded() -> None:
    if _embedded is not None:
        _embedded.stop()
