"""Sign-in: only the .env login works, sessions are signed, wrong passwords are rate limited."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from api import auth
from api.app import app
from config.settings import get_settings

USER, PASSWORD = "admin", "correct-horse-battery"


@pytest.fixture()
def client(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "ui_username", USER)
    monkeypatch.setattr(s, "ui_password", PASSWORD)
    monkeypatch.setattr(s, "session_hours", 12.0)
    monkeypatch.setattr(s, "login_max_failures", 3)
    monkeypatch.setattr(s, "login_global_max_failures", 10)
    monkeypatch.setattr(s, "login_window_minutes", 15.0)
    store: dict = {}
    monkeypatch.setattr(auth, "kv_get", store.get)
    monkeypatch.setattr(auth, "kv_put", store.__setitem__)
    monkeypatch.setattr(auth, "_FAIL_DELAY_SECONDS", 0)
    return TestClient(app, base_url="https://testserver")


def _login(c, user=USER, password=PASSWORD, ip="10.0.0.1"):
    return c.post("/auth/login", json={"username": user, "password": password},
                  headers={"X-Real-IP": ip})


def test_api_needs_sign_in(client):
    assert client.get("/meta/portals").status_code == 401
    assert client.get("/docs").status_code == 401
    assert client.get("/openapi.json").status_code == 401
    assert client.get("/auth/me").status_code == 401


def test_health_stays_open_for_docker(client):
    assert client.get("/health").status_code != 401


def test_correct_login_sets_secure_cookie_and_unlocks_api(client):
    r = _login(client)
    assert r.status_code == 200 and r.json() == {"username": USER}
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie and "secure" in cookie
    assert client.get("/auth/me").json() == {"username": USER}
    assert client.get("/meta/portals").status_code == 200


def test_logout_ends_session(client):
    _login(client)
    client.post("/auth/logout")
    assert client.get("/meta/portals").status_code == 401


@pytest.mark.parametrize("user,password", [
    (USER, "wrong-password-123"),
    ("someone", PASSWORD),
    ("admin ", "correct-horse-batter"),
    ("", ""),
])
def test_only_the_env_login_works(client, user, password):
    r = _login(client, user, password)
    assert r.status_code == 401
    assert client.get("/meta/portals").status_code == 401


def test_forged_or_expired_tokens_rejected(client, monkeypatch):
    good = auth.make_token()
    assert auth.session_user(good) == USER
    body, sig = good.split(".")
    assert auth.session_user(body + "." + sig[:-2] + "AA") is None       # tampered signature
    assert auth.session_user(good, now=10**12) is None                    # expired
    assert auth.session_user("not-a-token") is None
    # Changing the password in .env signs everyone out.
    monkeypatch.setattr(get_settings(), "ui_password", "another-password-456")
    assert auth.session_user(good) is None


def test_no_login_configured_means_nobody_gets_in(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "ui_password", "short")   # under 10 chars
    assert _login(client, USER, "short").status_code == 503
    assert client.get("/meta/portals").status_code == 401


def test_wrong_passwords_lock_out_that_ip(client):
    assert _login(client, password="bad-password-1").json()["attempts_left"] == 2
    assert _login(client, password="bad-password-2").json()["attempts_left"] == 1
    r = _login(client, password="bad-password-3")
    assert r.status_code == 429 and int(r.headers["Retry-After"]) > 0
    # Even the right password is refused while locked out...
    assert _login(client).status_code == 429
    # ...but another IP can still sign in.
    assert _login(client, ip="10.0.0.2").status_code == 200


def test_success_resets_the_ip_counter(client):
    _login(client, password="bad-password-1")
    _login(client, password="bad-password-2")
    assert _login(client).status_code == 200
    assert _login(client, password="bad-password-3").json()["attempts_left"] == 2


def test_global_limit_across_many_ips(client):
    for i in range(10):
        _login(client, password=f"bad-password-{i}", ip=f"10.1.0.{i}")
    assert _login(client, ip="10.9.9.9").status_code == 429


def test_lock_expires_after_window(client, monkeypatch):
    for i in range(3):
        _login(client, password=f"bad-password-{i}")
    assert _login(client).status_code == 429
    real = auth.time.time
    monkeypatch.setattr(auth.time, "time", lambda: real() + 16 * 60)
    assert _login(client).status_code == 200
