from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    database_url: str = Field(
        default="postgresql+psycopg2://postgres:postgres@localhost:5432/gulf_crawler",
        alias="DATABASE_URL",
    )
    crawler_user_agent: str = Field(
        default="GulfJobCrawler/1.0 (+contact@example.com)",
        alias="CRAWLER_USER_AGENT",
    )
    min_delay_seconds: float = Field(default=4.0, alias="MIN_DELAY_SECONDS")
    max_delay_seconds: float = Field(default=30.0, alias="MAX_DELAY_SECONDS")
    warmup_delay_seconds: float = Field(default=4.0, alias="WARMUP_DELAY_SECONDS")
    duplicate_stop_streak: int = Field(default=30, alias="DUPLICATE_STOP_STREAK")
    page_delay_min_seconds: float = Field(default=6.0, alias="PAGE_DELAY_MIN_SECONDS")
    page_delay_max_seconds: float = Field(default=12.0, alias="PAGE_DELAY_MAX_SECONDS")
    location_gap_seconds: float = Field(default=5.0, alias="LOCATION_GAP_SECONDS")
    max_pages_per_run: int = Field(default=20, alias="MAX_PAGES_PER_RUN")
    max_consecutive_failures: int = Field(default=3, alias="MAX_CONSECUTIVE_FAILURES")
    empty_page_stop_streak: int = Field(default=2, alias="EMPTY_PAGE_STOP_STREAK")
    uncapped_max_pages: int = Field(default=500, alias="UNCAPPED_MAX_PAGES")
    cookie_dir: Path = Field(default=Path("./cookies"), alias="COOKIE_DIR")
    browser_profile_dir: Path = Field(
        default=Path("./browser_profiles"),
        alias="BROWSER_PROFILE_DIR",
    )
    # ── Process role ──────────────────────────────────────────────────────
    # all    = API + crawler worker in one process (local dev, single server)
    # api    = HTTP only; crawls are queued in the DB for a worker
    # worker = crawler + daily scheduler only (run exactly one; extras wait
    #          on standby thanks to a Postgres advisory lock)
    app_role: str = Field(default="all", alias="APP_ROLE")
    api_workers: int = Field(default=1, alias="API_WORKERS")

    # ── Database pool ─────────────────────────────────────────────────────
    db_pool_size: int = Field(default=10, alias="DB_POOL_SIZE")
    db_max_overflow: int = Field(default=20, alias="DB_MAX_OVERFLOW")
    db_pool_recycle_seconds: int = Field(default=1800, alias="DB_POOL_RECYCLE_SECONDS")

    # ── Never-get-stuck guards ────────────────────────────────────────────
    # Hard cap for one browser page load (Chrome / SeleniumBase / Camoufox).
    browser_fetch_timeout_seconds: float = Field(
        default=90.0, alias="BROWSER_FETCH_TIMEOUT_SECONDS"
    )
    # A single city×industry unit never runs longer than this.
    unit_max_minutes: float = Field(default=45.0, alias="UNIT_MAX_MINUTES")
    # N failed units in a row on one portal → pause that portal (others go on).
    portal_failure_threshold: int = Field(default=3, alias="PORTAL_FAILURE_THRESHOLD")
    portal_cooldown_minutes: float = Field(default=30.0, alias="PORTAL_COOLDOWN_MINUTES")
    # After this many pauses, skip the portal's remaining units for this run.
    portal_max_trips: int = Field(default=2, alias="PORTAL_MAX_TRIPS")
    # A CLEAR block (HTTP 429/403, CAPTCHA, Cloudflare wall) stops that portal
    # at once - no cool-down retries - for this many hours, in every crawl.
    # 20 h = over before the next scheduled day. The IP is shared: going back
    # to a site that is refusing us makes the block longer and wider.
    portal_block_hours: float = Field(default=20.0, alias="PORTAL_BLOCK_HOURS")
    # A 429 with Retry-After up to this many minutes is obeyed once (pause the
    # portal exactly that long, then continue). Longer, or a second 429 → block.
    # First clear block → pause the portal this long, then ONE probe unit.
    # Probe blocked too → confirmed, stop for PORTAL_BLOCK_HOURS. Probe fine →
    # carry on (it was a one-off, e.g. a single odd 403). Guards against false
    # positives at the cost of one extra request after the pause.
    portal_block_confirm_minutes: float = Field(
        default=10.0, alias="PORTAL_BLOCK_CONFIRM_MINUTES"
    )
    portal_retry_after_max_minutes: float = Field(
        default=15.0, alias="PORTAL_RETRY_AFTER_MAX_MINUTES"
    )

    # ── Browser fallback ──────────────────────────────────────────────────
    # Comma list, in order. Docker image ships Chromium for "nodriver" only.
    browser_fallbacks: str = Field(default="nodriver,seleniumbase", alias="BROWSER_FALLBACKS")
    # Bayt (Cloudflare) rejects plain HTTP clients with 403 every time, and
    # every rejected request counts against our IP. "browser" (default) goes
    # straight to real Chrome. "auto" tries curl once per crawl and switches to
    # Chrome for the rest of the crawl at the first block.
    bayt_transport: str = Field(default="browser", alias="BAYT_TRANSPORT")
    # Keep Bayt's Chrome profile (cookies incl. Cloudflare clearance) in
    # BROWSER_PROFILE_DIR/bayt between crawls: Bayt sees a returning visitor
    # and challenges less. false = fresh throw-away profile every crawl.
    bayt_persistent_profile: bool = Field(default=True, alias="BAYT_PERSISTENT_PROFILE")
    browser_headless: bool = Field(default=False, alias="BROWSER_HEADLESS")
    browser_no_sandbox: bool = Field(default=False, alias="BROWSER_NO_SANDBOX")
    browser_executable_path: str = Field(default="", alias="BROWSER_EXECUTABLE_PATH")

    # ── Exports ───────────────────────────────────────────────────────────
    export_dir: Path = Field(default=Path("./exports"), alias="EXPORT_DIR")
    export_retention_hours: float = Field(default=24.0, alias="EXPORT_RETENTION_HOURS")
    export_max_concurrent: int = Field(default=2, alias="EXPORT_MAX_CONCURRENT")

    # ── Daily full-sweep scheduler (on/off + time live in the DB, set via UI)
    # Legacy file - imported once into the DB if present.
    schedule_file: Path = Field(
        default=Path("./crawler_state/schedule.json"),
        alias="SCHEDULE_FILE",
    )
    # IANA name, e.g. Asia/Dubai. Empty = server local time.
    schedule_timezone: str = Field(default="", alias="SCHEDULE_TIMEZONE")
    # If the server was down / busy at the planned time, still run if it comes
    # back within this many hours the same day.
    schedule_catchup_hours: float = Field(default=6.0, alias="SCHEDULE_CATCHUP_HOURS")
    log_level: str = Field(default="INFO", alias="LOG_LEVEL")
    api_host: str = Field(default="127.0.0.1", alias="API_HOST")
    api_port: int = Field(default=8000, alias="API_PORT")
    cors_origins: str = Field(
        default="http://localhost:5173,http://127.0.0.1:5173",
        alias="CORS_ORIGINS",
    )
    # The ONE login for the UI and API (.env is the only source of truth).
    # Unset, or a password under 10 characters: nobody can sign in.
    ui_username: str = Field(default="", alias="UI_USERNAME")
    ui_password: str = Field(default="", alias="UI_PASSWORD")
    # How long a sign-in lasts before the login page shows again.
    session_hours: float = Field(default=12.0, alias="SESSION_HOURS")
    # Sign-in rate limits: this many wrong passwords from one IP within the
    # window locks that IP out for the window; the global limit (all IPs
    # together) slows down guessing spread over many addresses.
    login_max_failures: int = Field(default=5, alias="LOGIN_MAX_FAILURES")
    login_global_max_failures: int = Field(default=30, alias="LOGIN_GLOBAL_MAX_FAILURES")
    login_window_minutes: float = Field(default=15.0, alias="LOGIN_WINDOW_MINUTES")

    def ensure_dirs(self) -> None:
        self.cookie_dir.mkdir(parents=True, exist_ok=True)
        self.browser_profile_dir.mkdir(parents=True, exist_ok=True)
        self.export_dir.mkdir(parents=True, exist_ok=True)

    @property
    def browser_fallback_list(self) -> list[str]:
        return [x.strip().lower() for x in self.browser_fallbacks.split(",") if x.strip()]

    @property
    def role(self) -> str:
        r = (self.app_role or "all").strip().lower()
        return r if r in {"all", "api", "worker"} else "all"

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    settings = Settings()
    settings.ensure_dirs()
    return settings