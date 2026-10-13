"""Fetching pages: a plain HTTP tier and a headless-browser tier (Crawl4AI)."""
from __future__ import annotations

import asyncio
import json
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
    url: str          # final URL after redirects (or the original URL for a saved page)
    html: str
    status: int
    tier: str         # "http" | "browser" | "file"


@dataclass
class Progressive:
    """Settings for loading a page that grows by itself ("show more" button / infinite scroll)."""

    item_selector: str | None   # CSS selector of one item, to count them (None = watch page height)
    target: int                 # stop once this many items are on the page
    pause_ms: int = 1200        # wait after each scroll / click for new content to arrive
    max_rounds: int = 150
    budget_ms: int = 240_000    # hard time limit for the whole loop


class Fetcher(Protocol):
    tier: str

    def fetch(self, url: str) -> Page: ...
    def close(self) -> None: ...


# Bare hosts like "localhost:3000/x" or "192.168.1.5/page" default to http://, not https://.
_LOCAL_HOST = re.compile(
    r"^(localhost|127(\.\d{1,3}){3}|\[::1\]|10(\.\d{1,3}){3}|192\.168(\.\d{1,3}){2}"
    r"|172\.(1[6-9]|2\d|3[01])(\.\d{1,3}){2}|[^/:\s]+\.local)(:\d+)?([/?#]|$)",
    re.I,
)


def validate_url(url: str) -> str:
    url = url.strip()
    if "://" not in url:
        # "javascript:alert(1)", "mailto:x" ... have a scheme; "example.com:8080/x" is host:port.
        if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:(?!\d)", url):
            raise FetchError("Only http(s) URLs with a host name are supported")
        url = ("http://" if _LOCAL_HOST.match(url) else "https://") + url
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


# Runs inside the page. Clicks "show more"-style buttons and scrolls to the bottom, round after
# round, until the page stops growing, enough items are present, or the time budget is spent.
# __CFG__ is replaced by a JSON object.
PROGRESSIVE_JS = r"""
const cfg = __CFG__;
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const started = Date.now();
const count = () => {
  if (!cfg.item) return 0;
  try { return document.querySelectorAll(cfg.item).length; } catch (e) { return 0; }
};
const height = () => Math.max(
  document.body ? document.body.scrollHeight : 0, document.documentElement.scrollHeight);
const MORE = new RegExp(
  '(show|load|see|view|display)\\s+(more|next)|more\\s+(jobs|offers|results|items|products|listings)' +
  '|poka[żz]\\s+(wi[ęe]cej|kolejne|nast[ęe]pne)|zobacz\\s+(wi[ęe]cej|kolejne)|wczytaj\\s+wi[ęe]cej' +
  '|za[łl]aduj\\s+(wi[ęe]cej|kolejne)|wi[ęe]cej\\s+(ofert|wynik)|mehr\\s+(anzeigen|laden)' +
  '|weitere\\s+(laden|anzeigen)|afficher\\s+plus|voir\\s+plus|cargar\\s+m[áa]s|ver\\s+m[áa]s' +
  '|mostrar\\s+m[áa]s', 'i');
const visible = (el) => {
  const r = el.getBoundingClientRect();
  const s = getComputedStyle(el);
  return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none';
};
const findMore = () => {
  const nodes = document.querySelectorAll(
    'button, [role=button], input[type=button], input[type=submit], a');
  for (const el of nodes) {
    const text = String(el.innerText || el.value || el.getAttribute('aria-label') || '').trim();
    if (!text || text.length > 60 || !MORE.test(text) || el.disabled || !visible(el)) continue;
    if (el.tagName === 'A') {                 // a real link would leave the page
      const href = el.getAttribute('href');
      if (href && href !== '#' && !href.startsWith('javascript:')) continue;
    }
    return el;
  }
  return null;
};
let stable = 0, clicks = 0, rounds = 0;
let last = [count(), height()];
for (; rounds < cfg.rounds; rounds++) {
  if (cfg.target && count() >= cfg.target) break;
  if (Date.now() - started > cfg.budget) break;
  const button = findMore();
  if (button) {
    button.scrollIntoView({ block: 'center' });
    button.click();
    clicks++;
  }
  window.scrollTo(0, height());
  await sleep(cfg.pause);
  const now = [count(), height()];
  if (now[0] === last[0] && now[1] === last[1]) { if (++stable >= 3) break; } else { stable = 0; }
  last = now;
}
window.scrollTo(0, 0);
return { rounds: rounds, clicks: clicks, items: count() };
"""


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

    def _run(self, url: str, config) -> Page:  # type: ignore[no-untyped-def]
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

    def fetch(self, url: str) -> Page:
        from crawl4ai import CacheMode, CrawlerRunConfig  # noqa: PLC0415

        return self._run(
            url,
            CrawlerRunConfig(
                cache_mode=CacheMode.BYPASS,
                scan_full_page=True,        # scroll once to load lazy images / content
                scroll_delay=0.4,
                wait_until="load",
                page_timeout=60_000,
                delay_before_return_html=1.0,
                verbose=False,
            ),
        )

    def fetch_progressive(self, url: str, progressive: Progressive) -> Page:
        """Load `url`, then click "show more" and scroll until the page stops growing."""
        from crawl4ai import CacheMode, CrawlerRunConfig  # noqa: PLC0415

        cfg = {
            "item": progressive.item_selector or "",
            "target": progressive.target,
            "pause": progressive.pause_ms,
            "rounds": progressive.max_rounds,
            "budget": progressive.budget_ms,
        }
        js = PROGRESSIVE_JS.replace("__CFG__", json.dumps(cfg))
        return self._run(
            url,
            CrawlerRunConfig(
                cache_mode=CacheMode.BYPASS,
                js_code=[js],
                wait_until="load",
                page_timeout=90_000,
                delay_before_return_html=0.5,
                remove_overlay_elements=True,   # cookie banners / modals that block clicks
                verbose=False,
            ),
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
