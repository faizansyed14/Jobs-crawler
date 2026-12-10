"""Shared guards so a browser fallback can never hang a crawl."""
from __future__ import annotations

import logging
import threading
from typing import Any, Callable, Optional

from config.settings import get_settings

logger = logging.getLogger(__name__)


def fetch_timeout() -> float:
    return max(15.0, float(get_settings().browser_fetch_timeout_seconds))


def run_with_timeout(
    fn: Callable[[], Optional[Any]], *, label: str, timeout: float | None = None
) -> Optional[Any]:
    """Run a blocking browser call in a daemon thread; give up after `timeout`.

    A stuck call (CAPTCHA page that never settles, dead driver) is abandoned:
    the crawl moves on and the daemon thread dies with its browser later.
    """
    limit = timeout or fetch_timeout()
    box: dict[str, Any] = {}

    def _target() -> None:
        try:
            box["value"] = fn()
        except Exception as exc:  # noqa: BLE001
            box["error"] = exc

    t = threading.Thread(target=_target, name=f"browser-{label}", daemon=True)
    t.start()
    t.join(limit)
    if t.is_alive():
        logger.warning("%s timed out after %.0fs: moving on", label, limit)
        return None
    if "error" in box:
        logger.warning("%s failed: %s", label, box["error"])
        return None
    return box.get("value")


def reap_zombie_children() -> int:
    """Collect finished (zombie) child processes of this process - Chrome
    leaves one behind each time a browser is stopped. Targets only our own
    already-dead children by PID, so it never steals the exit status of a live
    subprocess. Linux only; a no-op elsewhere."""
    import os

    if not os.path.isdir("/proc"):
        return 0
    me, reaped = os.getpid(), 0
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        try:
            with open(f"/proc/{name}/stat", "rb") as fh:
                # "pid (comm) S ppid ..." - comm may contain spaces/parens
                rest = fh.read().rsplit(b")", 1)[1].split()
            state, ppid = rest[0], int(rest[1])
        except (OSError, IndexError, ValueError):
            continue
        if state == b"Z" and ppid == me:
            try:
                os.waitpid(int(name), os.WNOHANG)
                reaped += 1
            except ChildProcessError:
                pass
    return reaped


def nodriver_start_kwargs(
    *, user_data_dir: str | None, browser_args: list[str] | None = None
) -> dict[str, Any]:
    s = get_settings()
    kwargs: dict[str, Any] = {"headless": bool(s.browser_headless)}
    if user_data_dir:
        kwargs["user_data_dir"] = user_data_dir
    if browser_args:
        kwargs["browser_args"] = list(browser_args)
    if s.browser_no_sandbox:
        kwargs["sandbox"] = False
    if s.browser_executable_path:
        kwargs["browser_executable_path"] = s.browser_executable_path
    return kwargs
