"""Fetching pages: a plain HTTP tier and a headless-browser tier (Crawl4AI)."""
from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from typing import Protocol
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

import httpx
from lxml import html as lxml_html

from .config import Settings


class FetchError(RuntimeError):
    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status

    @property
    def browser_may_help(self) -> bool:
        """Blocks and server hiccups can pass in a real browser; a 404 never will."""
        return self.status is None or self.status in (401, 403, 406, 429) or self.status >= 500


class BrowserUnavailable(FetchError):
    """Crawl4AI or its Chromium isn't installed / can't start."""


@dataclass
class Page:
    url: str          # final URL after redirects
    html: str
    status: int
    tier: str         # "http" | "browser"


class Fetcher(Protocol):
    tier: str

    def fetch(self, url: str) -> Page: ...
    def close(self) -> None: ...


def validate_url(url: str) -> str:
    url = url.strip()
    if "://" not in url:
        # "javascript:alert(1)", "mailto:x" ... have a scheme; "example.com:8080/x" is host:port.
        if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:(?!\d)", url):
            raise FetchError("Only http(s) URLs with a host name are supported")
        url = "https://" + url
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise FetchError("Only http(s) URLs with a host name are supported")
    return url


def visible_text_len(page_html: str) -> int:
    try:
        doc = lxml_html.fromstring(page_html)
    except Exception:  # noqa: BLE001
        return 0
    for bad in doc.xpath("//script|//style|//noscript"):
        bad.getparent().remove(bad)
    return len(" ".join(doc.text_content().split()))


def looks_like_js_shell(page_html: str) -> bool:
    """Little real text in the HTML usually means the content is rendered by JavaScript."""
    return visible_text_len(page_html) < 600


class HttpFetcher:
    tier = "http"

    def __init__(self, settings: Settings) -> None:
        self._client = httpx.Client(
            follow_redirects=True,
            timeout=settings.http_timeout_s,
            headers={
                "User-Agent": settings.user_agent,
                "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "en,pl;q=0.8",
            },
        )

    def fetch(self, url: str) -> Page:
        try:
            resp = self._client.get(url)
        except httpx.HTTPError as exc:
            raise FetchError(f"HTTP request failed: {exc}") from exc
        if resp.status_code >= 400:
            raise FetchError(f"{url} answered HTTP {resp.status_code}", status=resp.status_code)
        return Page(url=str(resp.url), html=resp.text, status=resp.status_code, tier="http")

    def close(self) -> None:
        self._client.close()


class BrowserFetcher:
    """Headless Chromium through Crawl4AI. One browser stays open for a whole job."""

    tier = "browser"

    def __init__(self, settings: Settings) -> None:
        try:
            from crawl4ai import AsyncWebCrawler, BrowserConfig  # noqa: PLC0415
        except ImportError as exc:  # pragma: no cover - depends on the install
            raise BrowserUnavailable("crawl4ai is not installed") from exc
        self._settings = settings
        self._loop = asyncio.new_event_loop()
        self._crawler = AsyncWebCrawler(
            config=BrowserConfig(headless=True, verbose=False, user_agent=settings.user_agent)
        )
        try:
            self._loop.run_until_complete(self._crawler.start())
        except Exception as exc:  # noqa: BLE001
            self._loop.close()
            first_line = (str(exc).strip().splitlines() or ["unknown error"])[0][:200]
            raise BrowserUnavailable(
                f"Could not start Chromium ({first_line}). Run `mm-scraper setup` to install it."
            ) from exc

    def fetch(self, url: str) -> Page:
        from crawl4ai import CacheMode, CrawlerRunConfig  # noqa: PLC0415

        config = CrawlerRunConfig(
            cache_mode=CacheMode.BYPASS,
            scan_full_page=True,        # scroll to load lazy / infinite-scroll content
            scroll_delay=0.4,
            wait_until="load",
            page_timeout=60_000,
            delay_before_return_html=1.0,
            verbose=False,
        )
        try:
            result = self._loop.run_until_complete(self._crawler.arun(url=url, config=config))
        except Exception as exc:  # noqa: BLE001
            raise FetchError(f"Browser fetch failed: {exc}") from exc
        if not result.success:
            raise FetchError(f"Browser fetch failed: {result.error_message or 'unknown error'}")
        return Page(
            url=result.redirected_url or url,
            html=result.html or "",
            status=result.status_code or 200,
            tier="browser",
        )

    def close(self) -> None:
        try:
            self._loop.run_until_complete(self._crawler.close())
        except Exception:  # noqa: BLE001
            pass
        finally:
            self._loop.close()


def robots_allows(url: str, settings: Settings) -> bool:
    """True if robots.txt allows fetching `url` (or can't be read)."""
    parsed = urlparse(url)
    robots_url = f"{parsed.scheme}://{parsed.netloc}/robots.txt"
    try:
        resp = httpx.get(
            robots_url,
            timeout=10,
            follow_redirects=True,
            headers={"User-Agent": settings.user_agent},
        )
    except httpx.HTTPError:
        return True
    if resp.status_code >= 400:
        return True
    parser = RobotFileParser()
    parser.parse(resp.text.splitlines())
    return parser.can_fetch("*", url)


def host_key(url: str) -> str:
    """Cache key for schemas: host + first path segment (digits normalised)."""
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower().removeprefix("www.")
    segments = [s for s in parsed.path.split("/") if s]
    first = re.sub(r"\d+", "#", segments[0]) if segments else ""
    return f"{host}/{first}"
