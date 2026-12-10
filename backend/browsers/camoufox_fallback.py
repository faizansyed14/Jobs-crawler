from __future__ import annotations

import asyncio
import logging
from typing import Optional

from browsers._limits import fetch_timeout
from config.settings import get_settings

logger = logging.getLogger(__name__)


def camoufox_fetch(url: str) -> Optional[str]:
    """TERTIARY fallback - Camoufox (free Firefox engine). Time-limited."""
    try:
        from camoufox.async_api import AsyncCamoufox
    except ImportError:
        logger.warning("camoufox not installed")
        return None

    async def _run() -> str:
        async with AsyncCamoufox(headless=bool(get_settings().browser_headless)) as browser:
            page = await browser.new_page()
            await page.goto(url, wait_until="domcontentloaded")
            await page.wait_for_timeout(4000)
            return await page.content()

    try:
        return asyncio.run(asyncio.wait_for(_run(), timeout=fetch_timeout()))
    except asyncio.TimeoutError:
        logger.warning("camoufox fetch timed out after %.0fs", fetch_timeout())
        return None
    except Exception as exc:  # noqa: BLE001
        logger.exception("camoufox fetch failed: %s", exc)
        return None
