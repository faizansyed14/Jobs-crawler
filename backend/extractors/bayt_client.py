from __future__ import annotations

import logging
import re
from html import unescape
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

from config.portals import BaytConfig, LocationDef
from config.settings import get_settings
from core.html_totals import largest_jobs_found_count
from core.session_manager import CookieJar
from extractors.base import PortalBlocked
from extractors.blocking import looks_like_challenge, raise_if_blocked

logger = logging.getLogger(__name__)

_LI_RE = re.compile(
    r'<li(?P<attrs>[^>]*?)data-job-id="(?P<id>\d+)"(?P<attrs2>[^>]*)>(?P<body>.*?)</li>',
    flags=re.I | re.S,
)
# Promoted / featured / sponsored cards (pinned to the top of many pages).
_PROMO_RE = re.compile(
    r'(?:class|data-[\w-]+)="[^"]*\b(?:featured|premium|sponsored|promoted|highlighted)\b[^"]*"',
    flags=re.I,
)

_TITLE_RE = re.compile(
    r'<a[^>]*data-js-aid="jobID"[^>]*href="(?P<href>[^"]+)"[^>]*'
    r'(?:title="(?P<title_attr>[^"]*)")?[^>]*>\s*(?P<title>[^<]+)\s*</a>',
    flags=re.I | re.S,
)
_TITLE_ALT_RE = re.compile(
    r'href="(?P<href>/[^"]+/jobs/[^"]+-(?P<id>\d+)/?)"[^>]*'
    r'(?:title="(?P<title_attr>[^"]*)")?[^>]*>\s*(?P<title>[^<]+)\s*</a>',
    flags=re.I | re.S,
)
_COMPANY_RE = re.compile(
    r'class="job-company-location-wrapper"[^>]*>.*?<a[^>]*>\s*(?P<company>[^<]+)\s*</a>',
    flags=re.I | re.S,
)
_LOCATION_RE = re.compile(
    r'jb-label-location[^>]*>.*?<span>\s*(?P<city>[^<]+)\s*</span>',
    flags=re.I | re.S,
)
_SALARY_RE = re.compile(
    r'jb-label-salary[^>]*>.*?</i>\s*(?P<salary>[^<]+)',
    flags=re.I | re.S,
)
_DATE_EPOCH_RE = re.compile(
    r'data-automation-jobactivedate="(?P<epoch>\d+)"',
    flags=re.I,
)
_DATE_TEXT_RE = re.compile(
    r'data-automation-id="job-active-date"[^>]*>\s*(?P<date>[^<]+?)\s*<',
    flags=re.I | re.S,
)
_TOTAL_RE = re.compile(
    r"([\d.,]+)\s*([Kk])?\s+jobs?\s+found",
    flags=re.I,
)


class BaytClient:
    """Bayt listing client.

    BAYT_TRANSPORT=browser (default): every page through real Chrome, no curl.
    BAYT_TRANSPORT=auto: curl until the first Cloudflare block, then Chrome for
    the rest of this crawl (never keeps hitting Cloudflare with curl).
    """

    def __init__(self, config: BaytConfig | None = None) -> None:
        self.config = config or BaytConfig()
        self.settings = get_settings()
        self.cookies = CookieJar(self.config.name)
        self._curl_session = None
        self._browser_session = None  # lazy NodriverSession, reused across calls
        self.last_method = "browser"
        mode = (self.settings.bayt_transport or "browser").strip().lower()
        # Once True, curl is never tried again by this client.
        self._browser_only = mode != "auto"
        self._init_transport()

    def _init_transport(self) -> None:
        if self._browser_only:
            logger.info("Bayt transport: real Chrome only (BAYT_TRANSPORT=browser)")
            return
        try:
            from curl_cffi import CurlHttpVersion
            from curl_cffi import requests as curl_requests

            self._curl_session = curl_requests.Session(
                impersonate="chrome131",
                http_version=CurlHttpVersion.V1_1,
            )
            for name, value in self.cookies.cookies.items():
                self._curl_session.cookies.set(name, value)
            logger.info("Bayt transport: curl_cffi HTTP/1.1 (+ browser fallback)")
        except Exception as exc:  # noqa: BLE001
            self._curl_session = None
            logger.warning("curl_cffi unavailable (%s)", exc)

    def _headers(self, *, referer: str) -> dict[str, str]:
        return {
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
            "Referer": referer or self.config.base_url,
            "User-Agent": self.settings.crawler_user_agent,
        }

    def fetch_listing_page(
        self,
        *,
        location: LocationDef,
        industry_key: str | None,
        page: int = 1,
    ) -> dict[str, Any]:
        url = self.config.listing_url(
            location=location, industry_key=industry_key, page=page
        )
        referer = self.config.listing_url(
            location=location, industry_key=industry_key, page=max(1, page - 1)
        )

        html = self._fetch_html(url, referer=referer)

        if not html:
            raise RuntimeError(f"Bayt listing fetch returned empty HTML for {url}")

        rows = self.parse_listing_rows(html)
        total = self._parse_total(html)
        self._persist_cookies()
        return {
            "url": url,
            "positions": rows,
            "total_results": total,
            "page": page,
        }

    def parse_listing_rows(self, html: str) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for m in _LI_RE.finditer(html):
            parsed = self._parse_card(m.group("id"), m.group("body"))
            if parsed:
                card_head = (m.group("attrs") or "") + (m.group("attrs2") or "")
                parsed["promoted"] = bool(
                    _PROMO_RE.search(card_head) or _PROMO_RE.search(m.group("body") or "")
                )
                rows.append(parsed)
        return rows

    def _parse_card(self, job_id: str, body: str) -> dict[str, Any] | None:
        tm = _TITLE_RE.search(body) or _TITLE_ALT_RE.search(body)
        if not tm:
            return None
        title = unescape(
            re.sub(r"\s+", " ", (tm.group("title_attr") or tm.group("title") or "")).strip()
        )
        if not title:
            return None
        href = tm.group("href").strip()
        company = ""
        cm = _COMPANY_RE.search(body)
        if cm:
            company = unescape(re.sub(r"\s+", " ", cm.group("company")).strip())
        location = ""
        lm = _LOCATION_RE.search(body)
        if lm:
            location = unescape(re.sub(r"\s+", " ", lm.group("city")).strip())
        salary = ""
        sm = _SALARY_RE.search(body)
        if sm:
            salary = unescape(re.sub(r"\s+", " ", sm.group("salary")).strip())
        posted_epoch = None
        em = _DATE_EPOCH_RE.search(body)
        if em:
            posted_epoch = em.group("epoch")
        posted_text = ""
        dm = _DATE_TEXT_RE.search(body)
        if dm:
            posted_text = re.sub(r"\s+", " ", dm.group("date")).strip()

        return {
            "id": str(job_id),
            "title": title,
            "company_name": company or "Unknown",
            "location": location,
            "link": urljoin(self.config.base_url + "/", href.lstrip("/")),
            "salary": salary,
            "posted_text": posted_text,
            "posted_epoch": posted_epoch,
        }

    def _parse_total(self, html: str) -> int | None:
        return largest_jobs_found_count(html, _TOTAL_RE, k_suffix_group=2)

    def _looks_blocked(self, html: str) -> bool:
        low = html.lower()
        if "attention required" in low and "cloudflare" in low:
            return True
        if "cf-browser-verification" in low or "just a moment" in low:
            return True
        if "data-job-id" not in html and "jobs found" not in low:
            return True
        return False

    def _fetch_html(self, url: str, *, referer: str) -> str:
        if not self._browser_only:
            try:
                html = self._curl_get_html(url, referer=referer)
                if self._looks_blocked(html):
                    raise RuntimeError("Cloudflare / challenge page from curl")
                self.last_method = "curl"
                self._persist_cookies()
                return html
            except PortalBlocked:
                raise  # 429: the rate limit is per IP - Chrome would not help
            except Exception as curl_exc:  # noqa: BLE001
                self._browser_only = True
                logger.warning(
                    "Bayt curl blocked/failed (%s): using Chrome for the rest of this crawl",
                    curl_exc,
                )
        html = self._browser_get_html(url)
        self.last_method = "browser"
        return html

    def _curl_get_html(self, url: str, *, referer: str) -> str:
        if self._curl_session is None:
            raise RuntimeError("curl_cffi session not available")
        response = self._curl_session.get(
            url, headers=self._headers(referer=referer), timeout=35
        )
        if response.status_code == 429:
            raise_if_blocked("Bayt", response)
        if response.status_code >= 400:
            raise RuntimeError(f"HTTP {response.status_code}")
        return response.text or ""

    def _browser_get_html(self, url: str) -> str:
        """Try each configured browser fallback (BROWSER_FALLBACKS), in order.

        Every attempt is time-limited, so a CAPTCHA / Cloudflare wall that never
        clears ends in a RuntimeError - the page counts as failed, the unit is
        skipped after a few failures, and the crawl moves on.
        """
        from browsers.camoufox_fallback import camoufox_fetch
        from browsers.nodriver_fallback import NodriverSession
        from browsers.seleniumbase_fallback import seleniumbase_fetch

        fallbacks = self.settings.browser_fallback_list
        if not fallbacks:
            raise RuntimeError("Bayt blocked and browser fallback is disabled")
        tried: list[str] = []
        walled = False
        for name in fallbacks:
            html: str | None = None
            if name == "nodriver":
                # One Chrome reused for every fallback fetch in this crawl.
                if self._browser_session is None:
                    if self.settings.bayt_persistent_profile:
                        self._browser_session = NodriverSession(
                            profile_dir=Path(self.settings.browser_profile_dir) / "bayt"
                        )
                    else:
                        self._browser_session = NodriverSession(guest=True)
                html = self._browser_session.fetch(url, wait_css="data-job-id", sleep=8)
            elif name == "seleniumbase":
                html = seleniumbase_fetch(url, guest=True)
            elif name == "camoufox":
                html = camoufox_fetch(url)
            else:
                logger.warning("Unknown browser fallback %r: ignored", name)
                continue
            if html and not self._looks_blocked(html):
                return html
            if html and looks_like_challenge(html):
                walled = True
            tried.append(f"{name}:{'blocked' if html else 'no html/timeout'}")
            logger.warning("Bayt %s fallback failed (%s)", name, tried[-1])
        msg = (
            "Bayt still blocked after browser fallbacks "
            f"({', '.join(tried)}): CAPTCHA/Cloudflare; skipping"
        )
        if walled:
            # Real Chrome got a challenge page: the IP itself is being refused.
            raise PortalBlocked(msg)
        raise RuntimeError(msg)  # crash / timeout - normal failure rules

    def _persist_cookies(self) -> None:
        if self._curl_session is None:
            return
        jar: dict[str, str] = {}
        try:
            for cookie in self._curl_session.cookies:
                name = getattr(cookie, "name", None) or cookie
                value = getattr(cookie, "value", None)
                if name and value is not None:
                    jar[str(name)] = str(value)
        except Exception:  # noqa: BLE001
            jar = {k: str(v) for k, v in dict(self._curl_session.cookies).items()}
        if jar:
            self.cookies.update(jar)

    def fetch_job_detail_html(self, url: str) -> str:
        """Job detail page - used to read exact PostedDate when listing is vague."""
        return self._fetch_html(url, referer=self.config.base_url)

    def close(self) -> None:
        if self._curl_session is not None:
            try:
                self._curl_session.close()
            except Exception:  # noqa: BLE001
                pass
        if self._browser_session is not None:
            self._browser_session.close()
            self._browser_session = None
