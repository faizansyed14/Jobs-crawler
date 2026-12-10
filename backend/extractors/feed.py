"""Shared pacing / progress helpers for the API-feed extractors."""
from __future__ import annotations

from typing import Callable

from config.settings import get_settings
from core import live_status
from core.rate_limiter import AdaptiveRateLimiter
from extractors.base import BaseExtractor, CrawlCancelled

_WHY_DELAY = "Polite random pause between requests: one request at a time."


class FeedExtractor(BaseExtractor):
    """Base for portals read through a JSON API (Naukrigulf, GulfTalent)."""

    def __init__(self, *, max_pages: int | None) -> None:
        self.settings = get_settings()
        self.max_pages = max_pages  # None = read the whole feed
        self.rate_limiter = AdaptiveRateLimiter()
        self.pages_crawled = 0
        self.last_extraction_method = "api"

    def _page_label(self, page: int) -> str:
        return f"page {page}" if self.max_pages is None else f"page {page}/{self.max_pages}"

    @staticmethod
    def _check_cancel() -> None:
        if live_status.is_cancel_requested():
            raise CrawlCancelled("Cancelled by user")

    def _ticker(self, label: str) -> Callable[[float, float], None]:
        def tick(remaining: float, total: float) -> None:
            self._check_cancel()
            live_status.update_progress(
                phase="waiting",
                message=f"{label}: {remaining:.0f}s left of {total:.0f}s",
                why=_WHY_DELAY,
                delay_seconds=round(total, 1),
                delay_remaining=round(remaining, 1),
                delay_reason=label,
            )

        return tick

    def _warmup_pause(self) -> None:
        self.rate_limiter.wait_after_warmup(on_tick=self._ticker("Post-warmup pause"))

    def _page_gap(self, label: str) -> None:
        self.rate_limiter.wait_between_pages(reason=label, on_tick=self._ticker(label))

    def _segment_gap(self, label: str) -> None:
        self.rate_limiter.wait_between_locations(on_tick=self._ticker(label))

    def _retry_backoff(self) -> None:
        self.rate_limiter.on_rate_limit()
        self.rate_limiter.wait(reason="retry backoff", on_tick=self._ticker("Retry backoff"))
