"""Clear blocks stop a portal at once (no retries); Bayt keeps its Chrome profile."""
from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

from core import live_status, portal_blocks
from extractors.base import PortalBlocked
from extractors.blocking import parse_retry_after, raise_if_blocked
from tests.test_resilience import _job, sqlite_db  # noqa: F401  (fixture)


def _resp(status, text="", headers=None):
    return SimpleNamespace(status_code=status, text=text, headers=headers or {})


# ── detection ───────────────────────────────────────────────────────────────

def test_raise_if_blocked_classifies_responses():
    with pytest.raises(PortalBlocked) as e:
        raise_if_blocked("X", _resp(429, headers={"Retry-After": "120"}))
    assert e.value.retry_after == 120
    with pytest.raises(PortalBlocked) as e:
        raise_if_blocked("X", _resp(403))
    assert e.value.retry_after is None
    with pytest.raises(PortalBlocked):
        raise_if_blocked("X", _resp(503, "<title>Just a moment...</title>"))
    # Not blocks: plain outage, not found, OK.
    for r in (_resp(503, "Service Unavailable"), _resp(500), _resp(404), _resp(200)):
        raise_if_blocked("X", r)


NORMAL_PAGES = [
    # Cloudflare injects this script into NORMAL pages
    '<html><head><title>Jobs in Dubai | Bayt.com</title></head><body>'
    '<script src="/cdn-cgi/challenge-platform/scripts/jsd/main.js"></script>'
    '<li data-job-id="1">Engineer</li></body></html>',
    # empty results page with a reCAPTCHA on a newsletter form
    '<html><title>No jobs found</title><div class="g-recaptcha"></div>0 jobs</html>',
    # job description that mentions "access denied" / "just a moment"
    '<html><title>IT Support jobs</title><p>Handle access denied tickets; '
    'just a moment of your time</p></html>',
    "",
]
BLOCK_PAGES = [
    "<html><head><title>Just a moment...</title></head></html>",
    "<title>Attention Required! | Cloudflare</title>",
    '<div id="cf-error-details">Sorry, you have been blocked</div>',
    "<script>window._cf_chl_opt={cvId:'3'}</script>",
    '<form action="/cdn-cgi/challenge-platform/h/b/orchestrate/x">',
    "<TITLE>Access Denied</TITLE>Reference #18.abc https://errors.edgesuite.net/",
    "<title>Pardon Our Interruption</title>",
]


@pytest.mark.parametrize("html", NORMAL_PAGES)
def test_normal_pages_are_not_blocks(html):
    from extractors.blocking import looks_like_challenge

    assert not looks_like_challenge(html)


@pytest.mark.parametrize("html", BLOCK_PAGES)
def test_block_pages_are_detected(html):
    from extractors.blocking import looks_like_challenge

    assert looks_like_challenge(html)


def test_bayt_empty_or_slow_page_in_chrome_is_not_a_block(monkeypatch):
    """Page without jobs (empty result / still loading) → normal failure, not a block."""
    import browsers.nodriver_fallback as nd
    from extractors.bayt_client import BaytClient

    class S:
        def __init__(self, **k):
            pass

        page = NORMAL_PAGES[1] + "x" * 300

        def fetch(self, *a, **k):
            return S.page

        def close(self):
            pass

    monkeypatch.setattr(nd, "NodriverSession", S)
    c = BaytClient()
    monkeypatch.setattr(c.settings, "browser_fallbacks", "nodriver")
    # Empty result page ("No jobs found") is a valid page with 0 jobs.
    assert c._browser_get_html("https://www.bayt.com/x") == S.page
    assert c.parse_listing_rows(S.page) == []
    # Half-loaded page (Cloudflare script, no jobs yet) → normal failure.
    S.page = NORMAL_PAGES[0].replace('<li data-job-id="1">Engineer</li>', "") + "x" * 300
    c._browser_session = None
    with pytest.raises(RuntimeError) as e:
        c._browser_get_html("https://www.bayt.com/x")
    assert not isinstance(e.value, PortalBlocked)


def test_parse_retry_after():
    assert parse_retry_after("30") == 30
    assert parse_retry_after(None) is None
    assert parse_retry_after("soon") is None
    assert parse_retry_after("Wed, 21 Oct 2015 07:28:00 GMT") == 0  # past date


# ── clients never retry a block ─────────────────────────────────────────────

class _Session:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = 0
        self.cookies = {}

    def get(self, *a, **k):
        self.calls += 1
        return self.responses.pop(0) if self.responses else _resp(200, "{}")


def test_gulftalent_403_is_not_retried():
    from extractors.gulftalent_client import GulfTalentAPIClient

    c = GulfTalentAPIClient()
    c._session = _Session([_resp(403), _resp(403)])
    with pytest.raises(PortalBlocked):
        c.fetch_page(0)
    assert c._session.calls == 1


def test_naukrigulf_429_skips_browser_and_403_tries_browser_once(monkeypatch):
    from extractors.api_client import NaukrigulfAPIClient

    c = NaukrigulfAPIClient()
    monkeypatch.setattr(c, "warmup", lambda **k: None)
    browser_calls = []

    c._curl_session = _Session([_resp(429, headers={"Retry-After": "60"})])
    monkeypatch.setattr(c, "_browser_get_json", lambda **k: browser_calls.append(1) or {})
    with pytest.raises(PortalBlocked) as e:
        c.search_jobs(location="uae")
    assert e.value.retry_after == 60 and browser_calls == [] and c._curl_session.calls == 1

    # 403 → real browser once; it works → data.
    c._curl_session = _Session([_resp(403)])
    monkeypatch.setattr(c, "_browser_get_json", lambda **k: {"jobs": []})
    assert c.search_jobs(location="uae") == {"jobs": []}

    # 403 and the browser fails too → blocked.
    c._curl_session = _Session([_resp(403)])

    def boom(**k):
        raise RuntimeError("no data")

    monkeypatch.setattr(c, "_browser_get_json", boom)
    with pytest.raises(PortalBlocked):
        c.search_jobs(location="uae")


def test_bayt_challenge_in_real_chrome_is_a_block(monkeypatch):
    from extractors.bayt_client import BaytClient

    c = BaytClient()
    monkeypatch.setattr(c.settings, "browser_fallbacks", "nodriver")

    class FakeSession:
        def __init__(self, **k):
            pass

        def fetch(self, *a, **k):
            return "<html><title>Just a moment...</title>" + "x" * 300 + "</html>"

        def close(self):
            pass

    import browsers.nodriver_fallback as nd

    monkeypatch.setattr(nd, "NodriverSession", FakeSession)
    with pytest.raises(PortalBlocked):
        c._browser_get_html("https://www.bayt.com/x")

    # Chrome timed out (no HTML): not a block, normal failure rules.
    FakeSession.fetch = lambda self, *a, **k: None
    c._browser_session = None
    with pytest.raises(RuntimeError) as e:
        c._browser_get_html("https://www.bayt.com/x")
    assert not isinstance(e.value, PortalBlocked)


# ── orchestrator ────────────────────────────────────────────────────────────

class _Ext:
    def __init__(self, portal, location, exc=None):
        self.portal, self.location, self.exc = portal, location, exc
        self.pages_crawled = 0
        self.last_extraction_method = "fake"

    def fetch_listings(self):
        if self.exc is not None:
            raise self.exc
        self.pages_crawled = 1
        for i in range(3):
            yield _job(self.portal, i, self.location)

    def close(self):
        pass


def _run(orch, units):
    result = orch.CrawlResult(portal="x", locations=[], industry="x")
    live_status.reset_for_crawl([], "x", None)
    orch._run_units(units=units, max_pages=None, result=result, run_label="x")
    return result


def _units(orch, n_bayt=10, n_ng=3):
    return orch.interleave_portal_units(
        [
            [orch.CrawlUnit("naukrigulf", f"c{i}", "it") for i in range(n_ng)],
            [orch.CrawlUnit("bayt", f"c{i}", "it") for i in range(n_bayt)],
        ]
    )


@pytest.fixture()
def fast_confirm(monkeypatch):
    import orchestrator as orch

    monkeypatch.setattr(orch._settings, "portal_block_confirm_minutes", 0.0)  # floor 1 s


def test_block_confirmed_by_probe_then_persists(sqlite_db, fast_confirm, monkeypatch):  # noqa: F811
    import orchestrator as orch

    calls: list[str] = []

    def build(portal, locations, industry, max_pages=None, *, industries=None):
        calls.append(portal)
        exc = PortalBlocked("Bayt: HTTP 403 Forbidden") if portal == "bayt" else None
        return _Ext(portal, locations[0], exc)

    monkeypatch.setattr(orch, "build_extractor", build)
    result = _run(orch, _units(orch))

    assert calls.count("bayt") == 2          # block → pause → 1 probe → confirmed
    assert calls.count("naukrigulf") == 3    # other portals unaffected
    assert result.stop_reason == "portal_blocked"
    assert "bayt 10 units" in result.error and "403" in result.error
    assert "bayt" in portal_blocks.active()

    # The next crawl (e.g. a manual one later that day) skips Bayt entirely.
    calls.clear()
    result = _run(orch, _units(orch))
    assert calls.count("bayt") == 0 and calls.count("naukrigulf") == 3
    assert "blocked earlier" in result.error

    # Cleared from the UI → Bayt is crawled again.
    portal_blocks.clear("Bayt")              # any spelling of the key
    calls.clear()
    monkeypatch.setattr(
        orch, "build_extractor",
        lambda p, l, i, max_pages=None, *, industries=None: calls.append(p) or _Ext(p, l[0]),
    )
    _run(orch, _units(orch, n_bayt=2))
    assert calls.count("bayt") == 2


def test_one_off_block_is_not_a_false_positive(sqlite_db, fast_confirm, monkeypatch):  # noqa: F811
    """A single odd 403 → pause + probe works → portal carries on, nothing saved."""
    import orchestrator as orch

    n = {"bayt": 0}

    def build(portal, locations, industry, max_pages=None, *, industries=None):
        if portal == "bayt":
            n["bayt"] += 1
            if n["bayt"] == 1:
                return _Ext(portal, locations[0], PortalBlocked("Bayt: HTTP 403 Forbidden"))
        return _Ext(portal, locations[0])

    monkeypatch.setattr(orch, "build_extractor", build)
    result = _run(orch, _units(orch, n_bayt=5, n_ng=2))
    assert n["bayt"] == 6                     # 5 units + the redone one
    assert result.stop_reason != "portal_blocked"
    assert portal_blocks.active() == {}
    assert result.jobs_new == (5 + 2) * 3     # nothing lost


def test_repeated_blocks_in_one_run_confirm(sqlite_db, fast_confirm, monkeypatch):  # noqa: F811
    """Block, recover, block, recover, block → stop (no endless pause loop)."""
    import orchestrator as orch

    n = {"bayt": 0}

    def build(portal, locations, industry, max_pages=None, *, industries=None):
        if portal == "bayt":
            n["bayt"] += 1
            if n["bayt"] % 2 == 1:            # every other request refused
                return _Ext(portal, locations[0], PortalBlocked("Bayt: HTTP 403"))
        return _Ext(portal, locations[0])

    monkeypatch.setattr(orch, "build_extractor", build)
    result = _run(orch, _units(orch, n_bayt=10, n_ng=1))
    assert n["bayt"] == 5                     # 2 pauses allowed, 3rd block confirms
    assert "bayt" in portal_blocks.active()
    assert result.stop_reason == "portal_blocked"


def test_slow_or_timing_out_portal_never_gets_a_day_block(sqlite_db, monkeypatch):  # noqa: F811
    """Timeouts / crashes are not blocks: run-only pause rules, nothing saved."""
    import orchestrator as orch

    def build(portal, locations, industry, max_pages=None, *, industries=None):
        exc = TimeoutError("page took too long") if portal == "bayt" else None
        return _Ext(portal, locations[0], exc)

    monkeypatch.setattr(orch, "build_extractor", build)
    monkeypatch.setattr(orch._settings, "portal_cooldown_minutes", 0.01)
    result = _run(orch, _units(orch, n_bayt=8, n_ng=2))
    assert portal_blocks.active() == {}       # next crawl will try Bayt again
    assert result.jobs_new == 2 * 3


def test_confirmed_block_resets_saved_profile(sqlite_db, fast_confirm, tmp_path, monkeypatch):  # noqa: F811
    import orchestrator as orch

    monkeypatch.setattr(orch._settings, "browser_profile_dir", tmp_path)
    (tmp_path / "bayt" / "Default").mkdir(parents=True)
    monkeypatch.setattr(
        orch, "build_extractor",
        lambda p, l, i, max_pages=None, *, industries=None: _Ext(
            p, l[0], PortalBlocked("Bayt: challenge") if p == "bayt" else None
        ),
    )
    _run(orch, _units(orch, n_bayt=2, n_ng=1))
    assert not (tmp_path / "bayt").exists()


def test_block_expires(sqlite_db):  # noqa: F811
    portal_blocks.block("bayt", "test", hours=-1)
    assert portal_blocks.blocked_until("bayt") is None


def test_short_retry_after_is_obeyed_once(sqlite_db, monkeypatch):  # noqa: F811
    import orchestrator as orch

    attempts = {"bayt": 0}

    def build(portal, locations, industry, max_pages=None, *, industries=None):
        if portal == "bayt":
            attempts["bayt"] += 1
            if attempts["bayt"] == 1:
                return _Ext(portal, locations[0], PortalBlocked("Bayt: HTTP 429", retry_after=1))
        return _Ext(portal, locations[0])

    monkeypatch.setattr(orch, "build_extractor", build)
    started = time.monotonic()
    result = _run(orch, _units(orch, n_bayt=3, n_ng=1))
    assert attempts["bayt"] == 4          # the 429'd unit was redone after the wait
    assert result.stop_reason != "portal_blocked"
    assert portal_blocks.active() == {}
    assert time.monotonic() - started >= 4.5   # waited (floor 5 s)


def test_long_retry_after_blocks(sqlite_db, monkeypatch):  # noqa: F811
    import orchestrator as orch

    def build(portal, locations, industry, max_pages=None, *, industries=None):
        exc = PortalBlocked("Bayt: HTTP 429", retry_after=3600) if portal == "bayt" else None
        return _Ext(portal, locations[0], exc)

    monkeypatch.setattr(orch, "build_extractor", build)
    result = _run(orch, _units(orch, n_bayt=3, n_ng=1))
    assert result.stop_reason == "portal_blocked"
    assert "bayt" in portal_blocks.active()


# ── persistent Chrome profile ───────────────────────────────────────────────

def test_bayt_uses_saved_profile_and_clears_stale_locks(tmp_path, monkeypatch):
    import browsers.nodriver_fallback as nd
    from extractors.bayt_client import BaytClient

    created = {}

    class FakeSession:
        def __init__(self, **k):
            created.update(k)

        def fetch(self, *a, **k):
            return '<li data-job-id="1">x</li> 1 jobs found'

        def close(self):
            pass

    monkeypatch.setattr(nd, "NodriverSession", FakeSession)
    c = BaytClient()
    monkeypatch.setattr(c.settings, "browser_fallbacks", "nodriver")
    monkeypatch.setattr(c.settings, "browser_profile_dir", tmp_path)
    c._browser_get_html("https://www.bayt.com/x")
    assert created == {"profile_dir": tmp_path / "bayt"}

    prof = tmp_path / "p"
    prof.mkdir()
    (prof / "SingletonLock").write_text("x")
    (prof / "Default").mkdir()
    nd.prepare_profile_dir(prof)
    assert not (prof / "SingletonLock").exists() and (prof / "Default").exists()
    assert "--guest" not in nd._profile_browser_args()
