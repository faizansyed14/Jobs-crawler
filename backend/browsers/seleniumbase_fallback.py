from __future__ import annotations

import logging
from typing import Optional

from browsers._limits import run_with_timeout
from config.settings import get_settings

logger = logging.getLogger(__name__)


def _fetch(url: str, user_data_dir: str | None, guest: bool) -> Optional[str]:
    from seleniumbase import SB

    s = get_settings()
    kwargs: dict = {"uc": True, "test": True, "headless": bool(s.browser_headless)}
    if s.browser_executable_path:
        kwargs["binary_location"] = s.browser_executable_path
    if guest or not user_data_dir:
        kwargs["guest_mode"] = True
    else:
        kwargs["user_data_dir"] = user_data_dir
    try:
        with SB(**kwargs) as sb:
            sb.uc_open_with_reconnect(url, reconnect_time=6)
            sb.sleep(3)
            return sb.get_page_source()
    except TypeError:
        # Older seleniumbase without guest_mode / binary_location kwargs
        with SB(uc=True, test=True, headless=bool(s.browser_headless)) as sb:
            sb.uc_open_with_reconnect(url, reconnect_time=6)
            sb.sleep(3)
            return sb.get_page_source()


def seleniumbase_fetch(
    url: str,
    user_data_dir: str | None = None,
    *,
    guest: bool = False,
) -> Optional[str]:
    """SECONDARY fallback - SeleniumBase UC for challenge pages.

    Hard time limit (BROWSER_FETCH_TIMEOUT_SECONDS): a CAPTCHA page that never
    resolves returns None instead of blocking the crawl.
    """
    try:
        import seleniumbase  # noqa: F401
    except ImportError:
        logger.warning("seleniumbase not installed")
        return None
    return run_with_timeout(
        lambda: _fetch(url, user_data_dir, guest), label="seleniumbase"
    )
