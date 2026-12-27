"""Fetching pages: a plain HTTP tier and a headless-browser tier (Crawl4AI)."""
from __future__ import annotations

import asyncio
import html as html_lib
import json
import os
import re
import shutil
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

import httpx
from lxml import html as lxml_html

from .config import Settings, data_dir


class FetchError(RuntimeError):
    def __init__(self, message: str, status: int | None = None, *, browser_may_help: bool | None = None) -> None:
        super().__init__(message)
        self.status = status
        self._browser_may_help = browser_may_help

    @property
    def browser_may_help(self) -> bool:
        """Blocks and server hiccups can pass in a real browser; a 404 never will."""
        if self._browser_may_help is not None:
            return self._browser_may_help
        return self.status is None or self.status in (401, 403, 406, 429) or self.status >= 500


class BrowserUnavailable(FetchError):
    """Crawl4AI or its Chromium isn't installed / can't start."""


class LoginRequiredError(FetchError):
    """The site requires authentication before its content can be read."""

    def __init__(self, message: str, status: int | None = 401) -> None:
        super().__init__(message, status=status, browser_may_help=False)


@dataclass
class Page:
    url: str          # final URL after redirects (or the original URL for a saved page)
    html: str
    status: int
    tier: str         # "http" | "browser" | "file"


@dataclass
class Progressive:
    """Settings for loading a page that grows by itself ("show more" button / infinite scroll)
    or that pages with buttons instead of links (a pager without URLs)."""

    item_selector: str | None   # CSS selector of one item (None = the page is searched for the list)
    target: int                 # stop once the page holds this many items
    max_pages: int = 1000       # pages / "show more" batches it may click through (this page included)
    pause_ms: int = 1200        # wait after each scroll / click for new content to arrive
    max_rounds: int = 150
    budget_ms: int = 240_000    # hard time limit for the whole loop


@dataclass
class ProgressiveInfo:
    """What the in-page script reports back (read from attributes it leaves on <body>)."""

    clicks: int = 0
    pages: int = 1
    pager: bool = False
    items: int = 0
    report: dict | None = None
    follow: dict | None = None      # {"url", "text"}: a "show more" LINK whose click changed nothing


def read_progressive_info(page_html: str) -> ProgressiveInfo:
    head = page_html[:40000]

    def attr(name: str) -> str:
        m = re.search(rf'data-mm-{name}="(\d+)"', head)
        return m.group(1) if m else "0"

    def json_attr(name: str) -> dict | None:
        m = re.search(rf'data-mm-{name}="([^"]*)"', page_html)
        if not m:
            return None
        try:
            value = json.loads(html_lib.unescape(m.group(1)))
        except ValueError:
            return None
        return value if isinstance(value, dict) else None

    return ProgressiveInfo(
        clicks=int(attr("clicks")), pages=max(1, int(attr("pages"))), pager=attr("pager") == "1",
        items=int(attr("items")), report=json_attr("report"), follow=json_attr("follow"),
    )


class Fetcher(Protocol):
    tier: str

    def fetch(self, url: str) -> Page: ...
    def close(self) -> None: ...


# Bare hosts like "localhost:3000/x" or "192.168.1.5/page" default to http://, not https://.
_LOCAL_HOST = re.compile(
    r"^(localhost|127(\.\d{1,3}){3}|\[::1\]|10(\.\d{1,3}){3}|192\.168(\.\d{1,3}){2}"
    r"|172\.(1[6-9]|2\d|3[01])(\.\d{1,3}){2}|[^/:\s]+\.local)(:\d+)?([/?#]|$)",
    re.IGNORECASE,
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


# Cloudflare Turnstile / "Just a moment", DataDome, reCAPTCHA, hCaptcha and home-made captcha boxes.
BOT_CHECK = re.compile(r"challenges\.cloudflare\.com|cf-chl-|captcha-delivery\.com|class=\"[^\"]*(captcha|cf-turnstile)", re.IGNORECASE)
BOT_CHECK_GONE_JS = """() => !!document.body && (document.body.innerText.length > 800 || !document.querySelector(
  'script[src*="challenges.cloudflare.com"], iframe[src*="challenges.cloudflare.com"], [id^="cf-chl"], '
  + 'iframe[src*="captcha-delivery.com"], [class*="captcha"], .cf-turnstile'))"""
BOT_CHECK_WAIT_S = 300

_LOGIN_PATH_RE = re.compile(
    r"/(?:log-?in|sign-?in|auth|sso|oauth|account/login|zaloguj|logowanie)(?:/|$|[?#])",
    re.IGNORECASE,
)
_LOGIN_HOST_RE = re.compile(r"^(?:login|signin|auth|accounts|sso)\.", re.IGNORECASE)
_PASSWORD_INPUT_RE = re.compile(
    r"<input\b[^>]*(?:type\s*=\s*[\"']?password\b|autocomplete\s*=\s*[\"']?current-password\b)",
    re.IGNORECASE,
)
_LOGIN_COPY_RE = re.compile(
    r"(?:sign in to (?:continue|view|access)|log in to (?:continue|view|access)|"
    r"please (?:sign|log) in|authentication required|zaloguj się(?:,\s*aby|\s+aby)|"
    r"wymaga(?:ne)? logowani)",
    re.IGNORECASE,
)
GATE_DONE_JS = """() => {
  if (!document.body) return false;
  const botEl = document.querySelector(
    'script[src*="challenges.cloudflare.com"], iframe[src*="challenges.cloudflare.com"], [id^="cf-chl"], '
    + 'iframe[src*="captcha-delivery.com"], [class*="captcha"], .cf-turnstile'
  );
  const textLen = (document.body.innerText || '').length;
  if (botEl && textLen <= 800) return false;
  const onLoginPath = /\\/(?:log-?in|sign-?in|auth|sso|oauth|account\\/login|zaloguj|logowanie)(?:\\/|$|[?#])/i.test(location.pathname);
  const onLoginHost = /^(?:login|signin|auth|accounts|sso)\\./i.test(location.hostname);
  const hasPassword = !!document.querySelector('input[type="password"], input[autocomplete="current-password"]');
  if ((onLoginPath || onLoginHost) && textLen <= 2500) return false;
  if (hasPassword && textLen <= 2500) return false;
  return true;
}"""


def _is_login_url(url: str) -> bool:
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    return bool(_LOGIN_HOST_RE.match(host) or _LOGIN_PATH_RE.search(parsed.path or ""))


def looks_like_login_wall(
    page_html: str,
    final_url: str,
    requested_url: str = "",
    status: int = 200,
) -> str | None:
    """Return a short human reason when the page is an authentication gate, else None."""
    if status == 401:
        return "HTTP 401 Unauthorized"
    if requested_url and not _is_login_url(requested_url) and _is_login_url(final_url):
        return f"redirected to login page ({final_url})"
    if _PASSWORD_INPUT_RE.search(page_html) and visible_text_len(page_html) < 2500:
        return "page shows a login form"
    if visible_text_len(page_html) < 1200 and _LOGIN_COPY_RE.search(page_html):
        return "page asks to sign in"
    return None


def browser_profile_dir() -> Path:
    """Persistent Chromium profile directory storing cookies across interactive logins."""
    return data_dir() / "browser-profile"


def has_saved_session() -> bool:
    """True when a persistent browser profile exists with saved state."""
    p = browser_profile_dir()
    return p.is_dir() and any(p.iterdir())


def clear_browser_session() -> bool:
    """Delete the persistent Chromium profile. Returns True if a profile existed."""
    p = browser_profile_dir()
    if not p.exists():
        return False
    shutil.rmtree(p, ignore_errors=True)
    return not p.exists()


def looks_like_bot_check(page_html: str) -> bool:
    """A short page whose content is a captcha or a "checking your browser" challenge."""
    return bool(BOT_CHECK.search(page_html)) and visible_text_len(page_html) < 800


MAX_HTML_BYTES = 25 * 1024 * 1024
MAX_ROBOTS_BYTES = 512 * 1024
_BINARY_CONTENT_PREFIXES = ("image/", "video/", "audio/")
_BINARY_CONTENT_TYPES = {
    "application/octet-stream",
    "application/pdf",
    "application/zip",
    "application/x-gzip",
    "application/x-tar",
    "application/x-rar-compressed",
}


_TRANSIENT_STATUSES = (502, 503, 504)  # never retry HTTP 429 immediately: stop politely as tested
_RETRY_BACKOFF_S = (2.0, 6.0)
_MAX_RETRY_AFTER_S = 30.0


def _retry_after_seconds(resp: httpx.Response, fallback: float) -> float:
    raw = (resp.headers.get("retry-after") or "").strip()
    if raw.isdigit():
        return min(float(raw), _MAX_RETRY_AFTER_S)
    return fallback


class HttpFetcher:
    tier = "http"

    def __init__(self, settings: Settings, *, sleep: Callable[[float], None] = time.sleep, max_retries: int = 2) -> None:
        self._sleep = sleep
        self._max_retries = max_retries
        self._client = httpx.Client(
            follow_redirects=True,
            timeout=settings.http_timeout_s,
            headers={
                "User-Agent": settings.user_agent,
                "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.8",
                "Accept-Language": settings.accept_language,
            },
        )

    def fetch(self, url: str) -> Page:
        for attempt in range(self._max_retries + 1):
            try:
                with self._client.stream("GET", url) as resp:
                    if resp.status_code in _TRANSIENT_STATUSES and attempt < self._max_retries:
                        wait = _retry_after_seconds(resp, _RETRY_BACKOFF_S[min(attempt, len(_RETRY_BACKOFF_S) - 1)])
                        self._sleep(wait)
                        continue
                    if resp.status_code >= 400:
                        raise FetchError(f"{url} answered HTTP {resp.status_code}", status=resp.status_code)
                    ctype = (resp.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
                    if ctype.startswith(_BINARY_CONTENT_PREFIXES) or ctype in _BINARY_CONTENT_TYPES:
                        raise FetchError(f"{url} returned non-HTML content ({ctype})", browser_may_help=False)
                    chunks: list[bytes] = []
                    total = 0
                    for chunk in resp.iter_bytes():
                        total += len(chunk)
                        if total > MAX_HTML_BYTES:
                            raise FetchError(f"{url} exceeds the {MAX_HTML_BYTES // (1024 * 1024)} MB response limit", browser_may_help=False)
                        chunks.append(chunk)
                    raw = b"".join(chunks)
                    enc = resp.encoding or "utf-8"
                    text = raw.decode(enc, errors="replace")
                    return Page(url=str(resp.url), html=text, status=resp.status_code, tier="http")
            except httpx.HTTPError as exc:
                raise FetchError(f"HTTP request failed: {exc}") from exc
        raise FetchError(f"{url} failed after {self._max_retries + 1} attempts")

    def close(self) -> None:
        self._client.close()


# Runs inside the page, round after round, until nothing new appears, enough items were collected
# or the time budget is spent. Each round it (1) clicks a "show more" / "Rozwiń" button, else
# (2) clicks the next entry of a pager that has no links (buttons / <li>), and (3) scrolls down.
# Every item seen is copied, so lists that replace or virtualise their content lose nothing; at the
# end the copies are put back into the page. A cookie banner is dismissed first, and buttons are
# pressed the way a mouse does (pointer events, then the click). A "show more" LINK whose click
# changes nothing (the page expects a real navigation, e.g. a pre-rendered page served to crawlers)
# is reported back in data-mm-follow so the caller can fetch that address itself.
# __CFG__ is replaced by a JSON object.
PROGRESSIVE_JS = (Path(__file__).parent / "static" / "progressive.js").read_text(encoding="utf-8")


def _cookie_at_site_root(manager) -> None:  # type: ignore[no-untyped-def]
    """Crawl4AI gives each new browser context a `cookiesEnabled` cookie for the crawled URL, and Chromium
    rejects the whole fetch ("Invalid cookie fields") when that URL's directory has a ';' (pracuj.pl's
    /praca/python;kw/warszawa;wp) or is over 1 KB. Setting the cookie for the site root avoids both."""
    setup = manager.setup_context

    async def setup_context(context, crawlerRunConfig=None, is_default=False):  # type: ignore[no-untyped-def]
        url = getattr(crawlerRunConfig, "url", None)
        if not (isinstance(url, str) and url.startswith(("http://", "https://"))):
            return await setup(context, crawlerRunConfig, is_default)
        parsed = urlparse(url)
        crawlerRunConfig.url = f"{parsed.scheme}://{parsed.netloc}/"
        try:
            return await setup(context, crawlerRunConfig, is_default)
        finally:
            crawlerRunConfig.url = url

    manager.setup_context = setup_context


async def _wait_out_bot_check(page, **_):  # type: ignore[no-untyped-def]
    """After each page load in the window: wait for the user to pass a bot check or complete login.
    Unlike Crawl4AI's `wait_for`, Playwright's wait survives reloads and redirects."""
    try:
        await page.wait_for_function(GATE_DONE_JS, timeout=BOT_CHECK_WAIT_S * 1000, polling=500)
        await page.wait_for_load_state("load")
    except Exception:  # noqa: BLE001, S110 - not passed in time: the caller sees the gate page and says so
        pass
    return page


def open_login_window(url: str, settings: Settings | None = None) -> None:
    """Open visible persistent Chromium at `url` so the user can log in and reuse cookies later."""
    from .config import get_settings

    target = validate_url(url)
    s = settings or get_settings()
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise BrowserUnavailable("Playwright is not installed. Run: intelligent-web-scraper setup") from exc
    profile = browser_profile_dir()
    profile.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(
            str(profile),
            headless=os.environ.get("INTELLIGENT_WEB_SCRAPER_HIDE_WINDOW") == "1",
            user_agent=s.user_agent if os.environ.get("INTELLIGENT_WEB_SCRAPER_KEEP_UA") == "1" else None,
        )
        try:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            page.goto(target, wait_until="load", timeout=60_000)
            while ctx.pages:
                try:
                    ctx.pages[0].wait_for_timeout(1000)
                except Exception:  # noqa: BLE001 - browser/tab closed by user
                    break
        finally:
            try:
                ctx.close()
            except Exception:  # noqa: BLE001, S110
                pass


class BrowserFetcher:
    """Chromium through Crawl4AI. One browser stays open for a whole job.

    Headless by default. `visible=True` opens a window with a saved profile and the browser's own
    identity instead: sites that show a bot check to the headless scraper often let it through, a check
    the person passes there is waited for, and the profile keeps the cookie that proves it."""

    tier = "browser"

    def __init__(self, settings: Settings, visible: bool = False) -> None:
        try:
            from crawl4ai import AsyncWebCrawler, BrowserConfig
        except ImportError as exc:  # pragma: no cover - depends on the install
            raise BrowserUnavailable("crawl4ai is not installed") from exc
        self._settings, self.visible = settings, visible
        self._loop = asyncio.new_event_loop()
        window = {}
        if visible:
            window = {
                "headless": os.environ.get("INTELLIGENT_WEB_SCRAPER_HIDE_WINDOW") == "1",   # tests
                "use_persistent_context": True,
                "user_data_dir": str(browser_profile_dir()),
                "user_agent": "",    # the browser's own: sites (ceneo.pl) re-challenge the scraper's UA forever
            }
        elif has_saved_session() and os.environ.get("INTELLIGENT_WEB_SCRAPER_IGNORE_PROFILE") != "1":
            window = {
                "use_persistent_context": True,
                "user_data_dir": str(browser_profile_dir()),
            }
        self._crawler = AsyncWebCrawler(
            config=BrowserConfig(**{"headless": True, "verbose": False, "user_agent": settings.user_agent, **window})
        )
        _cookie_at_site_root(self._crawler.crawler_strategy.browser_manager)
        if visible:
            self._crawler.crawler_strategy.set_hook("after_goto", _wait_out_bot_check)
        try:
            self._loop.run_until_complete(self._crawler.start())
        except Exception as exc:
            self._loop.close()
            first_line = (str(exc).strip().splitlines() or ["unknown error"])[0][:200]
            raise BrowserUnavailable(
                f"Could not start Chromium ({first_line}). Run `intelligent-web-scraper setup` to install it."
            ) from exc

    def _run(self, url: str, config) -> Page:  # type: ignore[no-untyped-def]
        try:
            result = self._loop.run_until_complete(self._crawler.arun(url=url, config=config))
        except Exception as exc:
            raise FetchError(f"Browser fetch failed: {exc}") from exc
        if not result.success and not looks_like_bot_check(result.html or ""):   # the crawl handles bot checks
            raise FetchError(f"Browser fetch failed: {result.error_message or 'unknown error'}")
        return Page(
            url=result.redirected_url or url,
            html=result.html or "",
            status=result.status_code or 200,
            tier="browser",
        )

    def fetch(self, url: str) -> Page:
        from crawl4ai import CacheMode, CrawlerRunConfig

        pause_s = self._settings.scroll_pause_ms / 1000    # 1.2 s by default
        return self._run(
            url,
            CrawlerRunConfig(
                cache_mode=CacheMode.BYPASS,
                scan_full_page=True,        # scroll once to load lazy images / content
                scroll_delay=pause_s / 3,   # 0.4 s by default
                wait_until="load",
                page_timeout=60_000,
                delay_before_return_html=pause_s / 1.2,   # 1.0 s by default: let scripts finish rendering
                verbose=False,
            ),
        )

    def fetch_progressive(self, url: str, progressive: Progressive) -> Page:
        """Load `url`, then click "show more" and scroll until the page stops growing."""
        from crawl4ai import CacheMode, CrawlerRunConfig

        cfg = {
            "item": progressive.item_selector or "",
            "target": progressive.target,
            "maxPages": progressive.max_pages,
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
                page_timeout=progressive.budget_ms + 60_000,
                delay_before_return_html=progressive.pause_ms / 2400,   # 0.5 s by default
                remove_overlay_elements=True,   # cookie banners / modals that block clicks
                verbose=False,
            ),
        )

    def close(self) -> None:
        try:
            self._loop.run_until_complete(self._crawler.close())
        except Exception:  # noqa: BLE001, S110
            pass
        finally:
            self._loop.close()


ROBOTS_AGENT = "IntelligentWebScraper"     # robots.txt rules for this name apply, else those for "*"


def robots_rules(url: str, settings: Settings) -> RobotFileParser | None:
    """The site's robots.txt rules; None when there are none (missing, or the site can't be reached).
    An overloaded site (429 / 5xx) disallows everything for now, as RFC 9309 says."""
    parsed = urlparse(url)
    robots_url = f"{parsed.scheme}://{parsed.netloc}/robots.txt"
    try:
        with httpx.stream(
            "GET",
            robots_url,
            timeout=10,
            follow_redirects=True,
            headers={"User-Agent": settings.user_agent},
        ) as resp:
            status_code = resp.status_code
            if status_code == 429 or status_code >= 500:
                parser = RobotFileParser()
                parser.disallow_all = True
                return parser
            if status_code >= 400:
                return None
            chunks: list[bytes] = []
            total = 0
            for chunk in resp.iter_bytes():
                total += len(chunk)
                if total > MAX_ROBOTS_BYTES:
                    chunks.append(chunk[: MAX_ROBOTS_BYTES - (total - len(chunk))])
                    break
                chunks.append(chunk)
            text = b"".join(chunks).decode(resp.encoding or "utf-8", errors="replace")
    except httpx.HTTPError:
        return None
    parser = RobotFileParser()
    parser.parse(text.splitlines())
    return parser


def robots_allows(url: str, settings: Settings) -> bool:
    """True if robots.txt allows fetching `url` (or there is none)."""
    rules = robots_rules(url, settings)
    return rules is None or rules.can_fetch(ROBOTS_AGENT, url)


def host_key(url: str) -> str:
    """Cache key for schemas: host + first path segment (digits normalised)."""
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower().removeprefix("www.")
    segments = [s for s in parsed.path.split("/") if s]
    first = re.sub(r"\d+", "#", segments[0]) if segments else ""
    return f"{host}/{first}"
