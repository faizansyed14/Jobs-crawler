from __future__ import annotations

import asyncio
import json
import logging
import shutil
import tempfile
import time
from pathlib import Path
from typing import Any, Optional

from browsers._limits import fetch_timeout, nodriver_start_kwargs

logger = logging.getLogger(__name__)


def _guest_browser_args() -> list[str]:
    return [
        "--guest",
        "--disable-sync",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-features=ChromeWhatsNewUI,AccountConsistency,DialMediaRouteProvider",
    ]


def _profile_browser_args() -> list[str]:
    """Normal (non-guest) window on a saved profile: cookies survive restarts."""
    return [
        "--disable-sync",
        "--no-first-run",
        "--no-default-browser-check",
        # Cookie encryption without a desktop keyring (server / Docker).
        "--password-store=basic",
        # The saved profile lives for months: cap its cache at 100 MB.
        "--disk-cache-size=104857600",
        "--disable-features=ChromeWhatsNewUI,AccountConsistency,DialMediaRouteProvider",
    ]


def prepare_profile_dir(path: str | Path) -> str:
    """Create the profile dir and drop stale locks a crashed Chrome left behind.

    Only one crawl runs at a time (worker lease), so a lock file here is never
    held by a live Chrome of ours - without this, Chrome would refuse to start
    after a crash ("profile in use").
    """
    p = Path(path)
    p.mkdir(parents=True, exist_ok=True)
    for name in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
        try:
            (p / name).unlink()
        except FileNotFoundError:
            pass
        except OSError as exc:
            logger.debug("Could not remove %s: %s", p / name, exc)
    return str(p)


def nodriver_fetch(
    url: str,
    user_data_dir: str | None = None,
    *,
    wait_css: str | None = None,
    sleep: float = 4,
    guest: bool = False,
) -> Optional[str]:
    """Fetch page HTML with headed Chrome (CDP).

    guest=True → Chrome Guest session (no Google account picker).
    """
    try:
        import nodriver as uc
    except ImportError:
        logger.warning("nodriver not installed")
        return None

    async def _run() -> str:
        if guest:
            # Fresh temp profile + --guest avoids profile/account chooser.
            kwargs = nodriver_start_kwargs(
                user_data_dir=tempfile.mkdtemp(prefix="nd-guest-"),
                browser_args=_guest_browser_args(),
            )
            logger.info("nodriver guest session to %s", url[:120])
        else:
            kwargs = nodriver_start_kwargs(user_data_dir=user_data_dir)

        browser = await uc.start(**kwargs)
        try:
            page = await browser.get(url)
            await page.sleep(sleep)
            if wait_css:
                for _ in range(16):
                    html = await page.get_content()
                    needle = wait_css.strip("[]#.")
                    if needle and needle in html:
                        break
                    if "data-job-id" in html:
                        break
                    if "Attention Required" in html or "Just a moment" in html:
                        # CF interstitial - give user time if visible
                        await page.sleep(2.0)
                        continue
                    await page.sleep(1.5)
            html = await page.get_content()
            if not html or len(html) < 200:
                raise RuntimeError("Empty HTML from Chrome guest session")
            return html
        finally:
            try:
                browser.stop()
            except Exception:  # noqa: BLE001
                pass

    try:
        return asyncio.run(asyncio.wait_for(_run(), timeout=fetch_timeout()))
    except asyncio.TimeoutError:
        logger.warning("nodriver HTML fetch timed out after %.0fs", fetch_timeout())
        return None
    except Exception as exc:  # noqa: BLE001
        logger.exception("nodriver HTML fetch failed: %s", exc)
        return None


class NodriverSession:
    """One headed Chrome instance reused across many fetches.

    A fresh `uc.start()` launches a whole new Chrome process - fine for a
    single one-off fetch, wasteful (and visibly annoying) when a crawl needs
    the browser fallback repeatedly (e.g. once per Bayt category). This
    keeps one browser + one event loop alive for the caller's lifetime;
    call `close()` when the crawl is done.
    """

    def __init__(self, *, guest: bool = True, profile_dir: str | Path | None = None) -> None:
        """profile_dir: keep cookies (e.g. Cloudflare clearance) between crawls,
        so the site sees a returning visitor. Otherwise guest → fresh profile."""
        self._guest = guest
        self._profile_dir = Path(profile_dir) if profile_dir else None
        self._profile_reset_done = False
        self._loop: asyncio.AbstractEventLoop | None = None
        self._browser: Any = None

    def _ensure_browser(self) -> Any:
        if self._browser is not None:
            return self._browser
        try:
            import nodriver as uc
        except ImportError:
            logger.warning("nodriver not installed")
            return None

        if self._loop is None:
            self._loop = asyncio.new_event_loop()

        def _kwargs() -> dict[str, Any]:
            if self._profile_dir is not None:
                return nodriver_start_kwargs(
                    user_data_dir=prepare_profile_dir(self._profile_dir),
                    browser_args=_profile_browser_args(),
                )
            if self._guest:
                return nodriver_start_kwargs(
                    user_data_dir=tempfile.mkdtemp(prefix="nd-guest-"),
                    browser_args=_guest_browser_args(),
                )
            return nodriver_start_kwargs(user_data_dir=None)

        async def _start(kwargs: dict[str, Any]) -> Any:
            return await uc.start(**kwargs)

        logger.info(
            "nodriver session starting (reused across this crawl; profile: %s)",
            self._profile_dir or ("guest" if self._guest else "default"),
        )
        try:
            self._browser = self._loop.run_until_complete(
                asyncio.wait_for(_start(_kwargs()), timeout=fetch_timeout())
            )
        except Exception as exc:  # noqa: BLE001
            if self._profile_dir is not None and not self._profile_reset_done:
                # A corrupt saved profile must not stop Bayt for good: move it
                # aside once and start with a fresh one.
                self._profile_reset_done = True
                aside = self._profile_dir.with_name(
                    f"{self._profile_dir.name}.broken-{int(time.time())}"
                )
                logger.warning(
                    "Chrome would not start on saved profile (%s): moving it to %s "
                    "and starting fresh",
                    exc, aside,
                )
                try:
                    shutil.rmtree(aside, ignore_errors=True)
                    self._profile_dir.rename(aside)
                except OSError:
                    shutil.rmtree(self._profile_dir, ignore_errors=True)
                self._browser = None
                return self._ensure_browser()
            logger.warning("nodriver could not start Chrome: %s", exc)
            self.close()
            return None
        return self._browser

    def fetch(
        self, url: str, *, wait_css: str | None = None, sleep: float = 4
    ) -> Optional[str]:
        browser = self._ensure_browser()
        if browser is None or self._loop is None:
            return None

        async def _get() -> str:
            page = await browser.get(url)
            await page.sleep(sleep)
            if wait_css:
                needle = wait_css.strip("[]#.")
                for _ in range(16):
                    html = await page.get_content()
                    if needle and needle in html:
                        break
                    if "Attention Required" in html or "Just a moment" in html:
                        await page.sleep(2.0)
                        continue
                    await page.sleep(1.5)
            html = await page.get_content()
            if not html or len(html) < 200:
                raise RuntimeError("Empty HTML from reused Chrome session")
            return html

        try:
            return self._loop.run_until_complete(
                asyncio.wait_for(_get(), timeout=fetch_timeout())
            )
        except asyncio.TimeoutError:
            logger.warning(
                "nodriver fetch timed out after %.0fs (CAPTCHA / stuck page): "
                "restarting browser next time",
                fetch_timeout(),
            )
            self.close()
            return None
        except Exception as exc:  # noqa: BLE001
            logger.exception("nodriver reused-session fetch failed: %s", exc)
            # Session may be wedged (crashed tab/CF loop) - drop it so the
            # next fetch() call starts a clean browser instead of hanging.
            self.close()
            return None

    def _graceful_shutdown(self) -> None:
        """Ask Chrome to quit by itself so it writes cookies to the profile.

        nodriver's stop() terminates the process at once, and Chrome writes
        cookies to disk only every ~30 s or on a clean exit - so with a saved
        profile the Cloudflare cookie would be lost. Bounded: at most ~10 s.
        """
        browser, loop = self._browser, self._loop
        if browser is None or loop is None or loop.is_closed():
            return
        try:
            import nodriver as uc

            async def _quit() -> None:
                try:
                    await asyncio.wait_for(browser.send(uc.cdp.browser.close()), timeout=5)
                except Exception:  # noqa: BLE001 - the connection drops as Chrome exits
                    pass
                proc = getattr(browser, "_process", None)
                for _ in range(40):
                    if proc is None or proc.returncode is not None:
                        return
                    await asyncio.sleep(0.25)

            loop.run_until_complete(asyncio.wait_for(_quit(), timeout=12))
        except Exception as exc:  # noqa: BLE001
            logger.debug("Graceful Chrome shutdown failed (%s): terminating", exc)

    def _wait_exit(self, proc: Any) -> None:
        if proc is None or self._loop is None or self._loop.is_closed():
            return

        async def _wait() -> None:
            for _ in range(40):
                if proc.returncode is not None:
                    return
                await asyncio.sleep(0.25)
            try:
                proc.kill()
            except Exception:  # noqa: BLE001
                pass

        try:
            self._loop.run_until_complete(asyncio.wait_for(_wait(), timeout=12))
        except Exception as exc:  # noqa: BLE001
            logger.debug("Waiting for Chrome to exit failed: %s", exc)

    def close(self) -> None:
        if self._browser is not None:
            if self._profile_dir is not None:
                self._graceful_shutdown()
            proc = getattr(self._browser, "_process", None)
            try:
                self._browser.stop()
            except Exception:  # noqa: BLE001
                pass
            if self._profile_dir is not None:
                # The next unit starts Chrome on this same profile (and clears
                # its lock file): this Chrome must really be gone first, or
                # two Chromes would write the profile at once.
                self._wait_exit(proc)
            self._browser = None
        if self._loop is not None:
            try:
                self._loop.close()
            except Exception:  # noqa: BLE001
                pass
            self._loop = None


def nodriver_fetch_json(
    *,
    page_url: str,
    api_url: str,
    headers: dict[str, str],
    user_data_dir: str,
) -> Optional[dict[str, Any]]:
    """Open listing page, then call search API via in-page XHR (bypasses Akamai TLS issues)."""
    try:
        import nodriver as uc
    except ImportError:
        logger.warning("nodriver not installed")
        return None

    headers_json = json.dumps(headers)
    api_json = json.dumps(api_url)

    script = f"""
    (() => {{
      const headers = {headers_json};
      const apiUrl = {api_json};
      return new Promise((resolve) => {{
        const xhr = new XMLHttpRequest();
        xhr.open("GET", apiUrl, true);
        xhr.withCredentials = true;
        Object.entries(headers).forEach(([k, v]) => {{
          try {{ xhr.setRequestHeader(k, String(v)); }} catch (e) {{}}
        }});
        xhr.onload = () => resolve({{ status: xhr.status, body: xhr.responseText }});
        xhr.onerror = () => resolve({{ status: 0, body: "network_error" }});
        xhr.ontimeout = () => resolve({{ status: 0, body: "timeout" }});
        xhr.timeout = 30000;
        xhr.send();
      }});
    }})()
    """

    async def _run() -> dict[str, Any]:
        browser = await uc.start(
            **nodriver_start_kwargs(
                user_data_dir=tempfile.mkdtemp(prefix="nd-xhr-"),
                browser_args=_guest_browser_args(),
            )
        )
        try:
            page = await browser.get(page_url)
            await page.sleep(5)
            raw = await page.evaluate(script)
            if isinstance(raw, str):
                raw = json.loads(raw)
            if not isinstance(raw, dict):
                raise RuntimeError(f"Unexpected evaluate result: {type(raw)}")
            status = raw.get("status")
            body = raw.get("body") or ""
            if status != 200:
                raise RuntimeError(f"Browser XHR HTTP {status}: {str(body)[:200]}")
            data = json.loads(body)
            if not isinstance(data, dict):
                raise RuntimeError("Browser XHR did not return a JSON object")
            return data
        finally:
            try:
                browser.stop()
            except Exception:  # noqa: BLE001
                pass

    try:
        logger.info("Browser XHR fallback to %s", api_url[:120])
        return asyncio.run(asyncio.wait_for(_run(), timeout=fetch_timeout()))
    except asyncio.TimeoutError:
        logger.warning("Browser XHR fallback timed out after %.0fs", fetch_timeout())
        return None
    except Exception as exc:  # noqa: BLE001
        logger.exception("nodriver JSON fetch failed: %s", exc)
        return None
