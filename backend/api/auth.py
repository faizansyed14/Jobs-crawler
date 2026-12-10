"""Sign-in for the UI and API: one login, from UI_USERNAME / UI_PASSWORD in .env.

- A successful sign-in sets a signed, HttpOnly, SameSite=Strict session cookie.
  The signing key is derived from the username and password, so changing
  either in .env (and restarting) signs everyone out at once.
- Every API route except the ones in PUBLIC_PATHS needs that cookie.
- Wrong passwords are rate limited per client IP and across all IPs. The
  counters live in the database so every API worker process shares them.
  nginx adds a per-IP request limit on the login URL in front of this.
- Nothing is configured, or the password is shorter than 10 characters:
  nobody can sign in (fail closed).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import time
from typing import Any, Callable

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from config.settings import get_settings
from core import shared_state

logger = logging.getLogger(__name__)

COOKIE_NAME = "gj_session"
MIN_PASSWORD_LENGTH = 10
PUBLIC_PATHS = frozenset({"/health", "/auth/login", "/auth/logout", "/auth/me"})
_FAIL_DELAY_SECONDS = 0.4  # every wrong password costs the caller this much

router = APIRouter(prefix="/auth", tags=["auth"])

# Indirection so tests can swap the store without a database.
kv_get: Callable[[str], Any] = shared_state.kv_get
kv_put: Callable[[str, Any], None] = shared_state.kv_put


# ── configuration ───────────────────────────────────────────────────────────

def _credentials() -> tuple[str, str] | None:
    s = get_settings()
    user, password = s.ui_username.strip(), s.ui_password
    if not user or len(password) < MIN_PASSWORD_LENGTH:
        return None
    return user, password


def _key(user: str, password: str) -> bytes:
    return hashlib.sha256(
        b"gulf-jobs-session-v1\0" + user.encode() + b"\0" + password.encode()
    ).digest()


def _same(a: str, b: str) -> bool:
    # Hash first so the comparison time does not reveal the length.
    return hmac.compare_digest(
        hashlib.sha256(a.encode()).digest(), hashlib.sha256(b.encode()).digest()
    )


# ── session token ───────────────────────────────────────────────────────────

def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def make_token(now: float | None = None) -> str:
    creds = _credentials()
    if creds is None:
        raise RuntimeError("login is not configured")
    user, password = creds
    now = time.time() if now is None else now
    exp = int(now + get_settings().session_hours * 3600)
    body = _b64(json.dumps({"u": user, "exp": exp}, separators=(",", ":")).encode())
    sig = _b64(hmac.new(_key(user, password), body.encode(), hashlib.sha256).digest())
    return f"{body}.{sig}"


def session_user(token: str | None, now: float | None = None) -> str | None:
    """The signed-in username, or None if the token is missing/invalid/expired."""
    creds = _credentials()
    if not token or creds is None or token.count(".") != 1:
        return None
    user, password = creds
    body, sig = token.split(".")
    want = _b64(hmac.new(_key(user, password), body.encode(), hashlib.sha256).digest())
    if not hmac.compare_digest(sig, want):
        return None
    try:
        data = json.loads(_unb64(body))
    except (ValueError, json.JSONDecodeError):
        return None
    now = time.time() if now is None else now
    if data.get("u") != user or not isinstance(data.get("exp"), int) or data["exp"] <= now:
        return None
    return user


# ── rate limiting ───────────────────────────────────────────────────────────

def client_ip(request: Request) -> str:
    # nginx overwrites X-Real-IP with the real address; the API port itself is
    # never published, so a client cannot set this header directly.
    return request.headers.get("x-real-ip") or (request.client.host if request.client else "?")


def _locked_for(key: str, now: float) -> float:
    rec = kv_get(key) or {}
    return max(0.0, float(rec.get("locked_until", 0)) - now)


def _record_failure(key: str, limit: int, window: float, now: float) -> int:
    """Count a failure; returns attempts left before the lock (0 = now locked)."""
    rec = kv_get(key) or {}
    if now - float(rec.get("since", 0)) > window:
        rec = {"count": 0, "since": now}
    rec["count"] = int(rec.get("count", 0)) + 1
    left = max(0, limit - rec["count"])
    if left == 0:
        rec = {"count": 0, "since": now, "locked_until": now + window}
    kv_put(key, rec)
    return left


def _too_many(seconds: float) -> JSONResponse:
    wait = int(seconds) + 1
    minutes = max(1, round(wait / 60))
    return JSONResponse(
        status_code=429,
        content={
            "detail": f"Too many failed sign-in attempts. Try again in {minutes} minute{'s' if minutes != 1 else ''}.",
            "retry_after": wait,
        },
        headers={"Retry-After": str(wait)},
    )


# ── routes ──────────────────────────────────────────────────────────────────

class LoginIn(BaseModel):
    username: str = Field(..., max_length=200)
    password: str = Field(..., max_length=500)


def _secure(request: Request) -> bool:
    return request.headers.get("x-forwarded-proto") == "https" or request.url.scheme == "https"


@router.post("/login")
def login(payload: LoginIn, request: Request) -> Response:
    creds = _credentials()
    if creds is None:
        logger.error("Sign-in refused: UI_USERNAME / UI_PASSWORD (10+ chars) not set in .env")
        return JSONResponse(status_code=503, content={"detail": "Sign-in is not configured on the server."})

    s = get_settings()
    window = s.login_window_minutes * 60
    now = time.time()
    ip = client_ip(request)
    ip_key, all_key = f"login:ip:{ip}", "login:all"

    locked = max(_locked_for(ip_key, now), _locked_for(all_key, now))
    if locked > 0:
        return _too_many(locked)

    user, password = creds
    if _same(payload.username.strip(), user) and _same(payload.password, password):
        kv_put(ip_key, {})
        response = JSONResponse({"username": user})
        response.set_cookie(
            COOKIE_NAME,
            make_token(now),
            max_age=int(s.session_hours * 3600),
            httponly=True,
            secure=_secure(request),
            samesite="strict",
            path="/",
        )
        logger.info("Sign-in OK from %s", ip)
        return response

    time.sleep(_FAIL_DELAY_SECONDS)
    left = _record_failure(ip_key, s.login_max_failures, window, now)
    global_left = _record_failure(all_key, s.login_global_max_failures, window, now)
    logger.warning("Sign-in failed from %s (%d attempts left)", ip, left)
    if left == 0 or global_left == 0:
        return _too_many(window)
    return JSONResponse(
        status_code=401,
        content={
            "detail": "Wrong username or password.",
            "attempts_left": left,
        },
    )


@router.post("/logout")
def logout(request: Request) -> Response:
    response = JSONResponse({"ok": True})
    response.delete_cookie(COOKIE_NAME, path="/", secure=_secure(request), httponly=True, samesite="strict")
    return response


@router.get("/me")
def me(request: Request) -> Response:
    user = session_user(request.cookies.get(COOKIE_NAME))
    if user is None:
        return JSONResponse(status_code=401, content={"detail": "Sign in required."})
    return JSONResponse({"username": user})


async def require_session(request: Request, call_next):
    """Middleware: every route except PUBLIC_PATHS needs a valid session."""
    if request.method == "OPTIONS" or request.url.path in PUBLIC_PATHS:
        return await call_next(request)
    if session_user(request.cookies.get(COOKIE_NAME)) is None:
        return JSONResponse(status_code=401, content={"detail": "Sign in required."})
    return await call_next(request)
