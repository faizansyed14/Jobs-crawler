"""GulfTalent `/api/jobs/search` client (curl_cffi, Chrome TLS fingerprint)."""
from __future__ import annotations

import logging
from typing import Any

from config.portals import GulfTalentConfig
from core.session_manager import CookieJar
from extractors.blocking import raise_if_blocked

logger = logging.getLogger(__name__)


class GulfTalentAPIClient:
    def __init__(self, config: GulfTalentConfig | None = None) -> None:
        self.config = config or GulfTalentConfig()
        self.cookies = CookieJar(self.config.name)
        self._session: Any = None
        self._warmed = False
        self._init_transport()

    def _init_transport(self) -> None:
        try:
            from curl_cffi import CurlHttpVersion
            from curl_cffi import requests as curl_requests

            self._session = curl_requests.Session(
                impersonate="chrome131", http_version=CurlHttpVersion.V1_1
            )
            for name, value in self.cookies.cookies.items():
                self._session.cookies.set(name, value)
        except Exception as exc:  # noqa: BLE001
            self._session = None
            logger.warning("curl_cffi unavailable (%s)", exc)

    def warmup(self) -> None:
        """Visit the public jobs page once, like a browser would, for cookies."""
        if self._warmed or self._session is None:
            return
        try:
            self._session.get(self.config.base_url + self.config.warmup_path, timeout=30)
            self._warmed = True
            self._persist_cookies()
        except Exception as exc:  # noqa: BLE001
            logger.warning("GulfTalent warmup failed (%s)", exc)

    def fetch_page(self, offset: int) -> dict[str, Any]:
        """{"positions": [...], "total_results": N} for one page of the feed.

        Raises PortalBlocked on 429/403/challenge (never retried here).
        """
        if self._session is None:
            raise RuntimeError("curl_cffi session not available")
        response = self._session.get(
            self.config.search_url,
            params={"limit": self.config.page_size, "offset": offset},
            headers={
                "Accept": "application/json, text/plain, */*",
                "Referer": self.config.base_url + self.config.warmup_path,
                "X-Requested-With": "XMLHttpRequest",
            },
            timeout=120,  # their side takes ~10-25 s for 500-1000 jobs
        )
        raise_if_blocked("GulfTalent", response)
        if response.status_code >= 400:
            raise RuntimeError(f"HTTP {response.status_code}: {response.text[:200]}")
        try:
            data = response.json()
        except ValueError as exc:
            raise RuntimeError(
                f"GulfTalent API returned non-JSON ({response.text[:120]!r})"
            ) from exc
        if not isinstance(data, dict) or not isinstance(data.get("positions"), list):
            raise RuntimeError("GulfTalent API answer has no 'positions' list")
        self._persist_cookies()
        return data

    def _persist_cookies(self) -> None:
        try:
            jar = {c.name: c.value for c in self._session.cookies.jar}
        except Exception:  # noqa: BLE001
            jar = {}
        if jar:
            self.cookies.update(jar)

    def close(self) -> None:
        if self._session is not None:
            try:
                self._session.close()
            except Exception:  # noqa: BLE001
                pass
