"""Crawling a web listing: page 1, then more, whichever way the site offers it.

After every page the next step is chosen again, in this order:

1. **A link** to the next page in the HTML: a "next" link, a "show more" link, numbered page links,
   the page number in the address counted up (``/page,2`` -> ``/page,3``), or, on page 1 only,
   guessed ``?page=`` style parameters. Fetched over plain HTTP (the browser if HTTP is refused).
2. **The browser on the current page**, when no link leads on: it clicks a "show more" button or a
   pager without links, or scrolls. A "show more" *link* whose click changes nothing hands its
   address back to step 1.

Sites change mechanism along the way (bulldogjob.pl: a "show more" link on page 1, a numbered pager
from page 2 on), which is why the choice is made per page rather than once.

The crawl stops at the record limit, the page limit (if set), or when nothing new appears.
"""
from __future__ import annotations

import threading
import time
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

from .auth import can_open_window as _can_open_window
from .collect import Collector, ScrapeOptions, row_key
from .config import Settings
from .errors import JobCancelled, UserError
from .extract import Extraction, Extractor
from .fetch import (
    BOT_CHECK_WAIT_S,
    ROBOTS_AGENT,
    BrowserUnavailable,
    Fetcher,
    FetchError,
    LoginRequiredError,
    Page,
    Progressive,
    ProgressiveInfo,
    has_saved_session,
    host_key,
    looks_like_bot_check,
    looks_like_js_shell,
    looks_like_login_wall,
    read_progressive_info,
    robots_rules,
)
from .pagination import Candidate, Paginator, looks_unfinished
from .structured import rows_from_captured

FetcherFactory = Callable[[str, Settings], Fetcher]
Log = Callable[[str], None]

MAX_PAGES = 1000            # "no page limit" still has a safety stop
MIN_LIST_FOR_SCROLL = 8     # a page-1 list this long may have more behind "show more" / scrolling
GONE = (404, 410)           # the next address does not exist: the list really ended


class ScrapeError(UserError):
    """A user-facing failure (shown in the UI)."""


class SiteRefused(ScrapeError):
    """The site refused or asked to slow down. The job stops (keeping what it has) instead of pushing on:
    retrying harder is what gets an address blocked."""


REFUSED = {
    401: "refused access (HTTP 401)",
    403: "refused access (HTTP 403)",
    429: "asked to slow down (HTTP 429 Too Many Requests)",
    503: "is overloaded or limiting requests (HTTP 503)",
}
_HOST_LOCKS: dict[str, threading.Lock] = defaultdict(threading.Lock)
_LAST_REQUEST: dict[str, float] = {}     # host -> when it was last asked, shared by jobs running at once


@dataclass
class _BrowserPass:
    added: int = 0
    pages: int = 0                       # pages / batches the browser went through beyond the first
    method: str = ""
    follow: Candidate | None = None      # a "show more" link to open instead


class WebCrawl:
    """One web job: holds the state that the steps share (fetchers, counters, the extraction)."""

    def __init__(
        self,
        url: str,
        opts: ScrapeOptions,
        settings: Settings,
        collector: Collector,
        extractor: Extractor,
        fetchers: dict[str, Fetcher],
        fetcher_factory: FetcherFactory,
        sleep: Callable[[float], None],
        log: Log,
        match_fields=None,
        field_cache: dict[str, list[str]] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> None:
        self.url, self.opts, self.settings = url, opts, settings
        self.collector, self.extractor, self.log = collector, extractor, log
        self._fetchers, self._factory, self._sleep = fetchers, fetcher_factory, sleep
        self._match_fields = match_fields
        self._field_cache = field_cache
        self._cancel = cancel_event
        self.key = host_key(url)
        self.max_pages = min(opts.max_pages or MAX_PAGES, MAX_PAGES)
        self.pages = 0                    # pages (or batches) read so far
        self.visited: set[str] = set()
        self.tier = "http"                # fetcher for further pages; becomes "browser" if HTTP is refused
        self.last_status: int | None = None
        self.extraction: Extraction | None = None
        self.robots = None                # the site's robots.txt rules, when they are respected
        self.delay = settings.delay_s     # between requests to this site; robots.txt may ask for more

    # ------------------------------------------------------------------ the crawl
    def run(self) -> str:
        """Collect records; returns how they were read (shown in the UI)."""
        if self.opts.respect_robots:
            self.robots = robots_rules(self.url, self.settings)
            if not self._allowed(self.url):
                raise ScrapeError(
                    "robots.txt disallows this URL for automated access. Untick "
                    "'Respect robots.txt' only if you are sure you may scrape it."
                )
            asked = self.robots and self.robots.crawl_delay(ROBOTS_AGENT)
            if asked:
                capped = min(float(asked), 60.0)
                if capped > self.delay:
                    self.delay = capped
                    note = " (capped at 60 s)" if float(asked) > 60.0 else ""
                    self.log(f"robots.txt asks for {float(asked):g} s between requests; keeping to {self.delay:g} s{note}.")
        page = self._first_page()
        method = self.extraction.method
        try:
            return self._more_pages(page, method)
        except SiteRefused as exc:
            self.log(str(exc))
            return method

    def _check_cancelled(self) -> None:
        if self._cancel is not None and self._cancel.is_set():
            raise JobCancelled("Cancelled by user")

    def _more_pages(self, page: Page, method: str) -> str:
        paginator = Paginator(self.extraction.schema)
        pending: Candidate | None = None          # an address the browser pass handed back
        browsed: set[str] = set()

        while not self._limit_reached():
            self._check_cancelled()
            if pending:
                candidates, authoritative, pending = [pending], True, None
            else:
                candidates, authoritative = paginator.candidates(page.html, page.url, self.pages)
            nxt = self._follow_link([c for c in candidates if c.url not in self.visited], authoritative, paginator)
            paginator.give_up_guessing()          # blind ?page= guesses only ever on page 1
            if nxt:
                page = nxt
                continue
            if page.url in browsed or not self._worth_a_browser_pass(page):
                break
            browsed.add(page.url)
            result = self._browser_pass(page)
            if result.follow and result.follow.url not in self.visited:
                pending, method = result.follow, f"{self.extraction.method}+links"
                continue
            if result.added:
                self.pages += result.pages
                method = f"{result.method}+scroll"
            break
        self._log_stop()
        return method

    def _limit_reached(self) -> bool:
        return self.collector.full or self.pages >= self.max_pages

    def _log_stop(self) -> None:
        if self.collector.full:
            self.log(f"Reached the record limit ({self.collector.limit}).")
        elif self.pages >= self.max_pages and self.opts.max_pages:
            self.log(f"Stopped at the page limit ({self.max_pages}).")
        else:
            self.log(f"No more pages: {self.collector.total} of the {self.collector.limit} records wanted.")

    # ------------------------------------------------------------------ page 1
    def _first_page(self) -> Page:
        # A cached schema remembers the tier it works on: one learned in the browser starts there, and
        # one not proven over HTTP gets a browser try before any AI call (solid.jobs: 2 calls per run).
        cached = None if self.opts.regenerate_schema else self.extractor.db.get_schema(self.key)
        learned_on = (cached or {}).get("tier")
        if self.opts.force_browser:
            tiers = ["browser"]
        else:
            tiers = ["browser", "http"] if learned_on == "browser" else ["http", "browser"]
        last_error = ""
        for tier in tiers:
            try:
                self._fetcher(tier)
                self.log(f"Fetching page 1 with the {tier} tier…")
                page = self._get(tier, self.url)
            except BrowserUnavailable as exc:
                last_error = str(exc)
                self.log(f"Browser tier unavailable: {exc}")
                continue
            except FetchError as exc:
                if tier == "http" and "browser" in tiers and exc.browser_may_help:
                    self.log(f"HTTP fetch failed ({exc}); trying the browser tier.")
                    last_error = str(exc)
                    continue
                raise
            cache_wants_browser = tier == "http" and cached and learned_on != "http"
            can_generate = tier == tiers[-1] or not (looks_like_js_shell(page.html) or cache_wants_browser)
            extraction = self.extractor.extract(
                self.key, page,
                regenerate=self.opts.regenerate_schema,
                can_generate=can_generate,
                required_fields=self.opts.fields if self.opts.field_match == "llm" else None,
                forbidden_fields=self.opts.exclude or None,
                match_fields=self._match_fields,
                field_cache=self._field_cache,
            )
            if extraction:
                self.extraction, self.tier, self.pages = extraction, tier, 1
                self.visited.add(page.url)
                self.log(f"Page 1: {len(extraction.rows)} items via {extraction.method}.")
                self.collector.add(extraction.rows, base_url=page.url)
                self.extractor.remember(self.key, extraction, tier)
                return page
            if tier == "http" and tier != tiers[-1]:
                self.log("Nothing extractable over plain HTTP (page may need JavaScript).")
        hint = f" Last problem: {last_error}" if last_error else ""
        raise ScrapeError("Could not extract any items from this page." + hint)

    # ------------------------------------------------------------------ step 1: links
    def _follow_link(self, candidates: list[Candidate], authoritative: bool, paginator: Paginator) -> Page | None:
        """Open the first candidate that brings new records. Guesses are tried one after another;
        a link the page itself names is tried alone."""
        for cand in candidates:
            self.visited.add(cand.url)
            if not self._allowed(cand.url):
                self.log(f"robots.txt does not allow {cand.url}; not fetched.")
                if authoritative:
                    break
                continue
            number = self.pages + 1
            self.log(f"Fetching page {number} ({cand.how})…")
            page, added = self._fetch_rows(cand.url, number, retry_empty=authoritative and not cand.guess)
            if added:
                paginator.learn(cand)
                self.pages = number
                self.log(f"Page {number}: {added} new items.")
                return page
            if page is not None:
                self.log(f"Page {number}: no new items.")
            if authoritative:
                break
        return None

    def _fetch_rows(self, url: str, number: int, retry_empty: bool) -> tuple[Page | None, int]:
        """Fetch a page and store its records: (the page, or None if it failed; how many were new).

        Over plain HTTP a page that is refused (blocked, server error) gets one more try in the browser,
        and so does a page the site itself linked to that shows nothing new (it may need JavaScript).
        If the browser works, later pages use it too.
        """
        tiers = [self.tier] + (["browser"] if self.tier == "http" else [])
        page: Page | None = None
        for index, tier in enumerate(tiers):
            try:
                if index:
                    self.log(f"Page {number}: trying the browser for it.")
                page = self._get(tier, url)
                self.last_status = page.status
            except BrowserUnavailable:
                break
            except FetchError as exc:
                self.last_status = exc.status
                self.log(f"Page {number}: {exc}")
                if exc.browser_may_help:
                    continue
                break
            added = self.collector.add(self.extraction.rows_for(page), base_url=page.url)
            if added:
                self.tier = tier
                return page, added
            if not retry_empty:
                break
        return page, 0

    # ------------------------------------------------------------------ step 2: the browser
    def _worth_a_browser_pass(self, page: Page) -> bool:
        if self.pages == 1:
            return self.collector.total >= MIN_LIST_FOR_SCROLL or looks_unfinished(page.html)
        # a later page: only if it shows a control the links could not use, and the list didn't simply end
        return self.last_status not in GONE and looks_unfinished(page.html)

    def _browser_pass(self, page: Page) -> _BrowserPass:
        """Open `page` in the browser, click "show more" / its pager / scroll, and read what appeared."""
        where = "" if self.pages == 1 else f" on page {self.pages}"
        self.log(f"No link to a further page{where}; trying the browser: a 'show more' button, a pager without links or scrolling…")
        try:
            browser = self._fetcher("browser")
        except BrowserUnavailable as exc:
            self.log(
                f"Skipped: {exc} If this site loads more items with a 'show more' button or by "
                "scrolling, the browser tier is needed."
            )
            return _BrowserPass()
        on_page = self.extraction.rows_for(page)
        progressive = Progressive(
            item_selector=(self.extraction.schema or {}).get("item_selector"),
            target=self.collector.room + len(on_page),       # the browser counts this page's items too
            max_pages=self.max_pages - self.pages + 1,
            pause_ms=self.settings.scroll_pause_ms,
        )
        self._pause()
        try:
            grown = browser.fetch_progressive(page.url, progressive)
        except FetchError as exc:
            self.log(f"The browser pass failed: {exc}")
            return _BrowserPass()

        info = read_progressive_info(grown.html)
        report = info.report or {}
        if report.get("consent"):
            self.log(f"Answered the cookie banner ('{report['consent']}').")
        rows, method, schema = self._read_grown(grown, info, on_page)
        before = self.collector.total
        self._log_report(info, rows, len(on_page), before)
        if self.pages == 1 and len(rows) > before:
            self.collector.replace(rows, base_url=grown.url)   # the grown page 1 lists everything, maybe read a better way
        else:
            self.collector.add(rows, base_url=grown.url)
        if schema:
            self.extractor.db.save_schema(self.key, schema)
        added = self.collector.total - before

        if not added and info.follow and info.follow.get("url"):
            label = info.follow.get("text") or "show more"
            self.log(f"Clicking '{label}' changed nothing, but it is a link: opening {info.follow['url']} instead.")
            return _BrowserPass(follow=Candidate(info.follow["url"], f"the '{label}' link"))
        if not added:
            self.log(
                f"Nothing more could be loaded: still {self.collector.total} items. The page's 'show more' control or "
                "pager did not respond to clicks; the details above show what it is."
            )
            return _BrowserPass()
        how = f"clicking through {info.pages} pages of the pager" if info.pager else "clicking 'show more' / scrolling"
        self.log(f"Loaded {added} more items by {how}.")
        return _BrowserPass(added=added, pages=max(0, info.pages - 1), method=method)

    def _read_grown(
        self, grown: Page, info: ProgressiveInfo, on_page: list[dict[str, Any]]
    ) -> tuple[list[dict[str, Any]], str, dict[str, Any] | None]:
        """Rows of the page after the browser pass: (rows, method, a new schema worth caching or None)."""
        ex = self.extraction
        if ex.schema:
            return ex.rows_for(grown), ex.method, None
        # Structured data in the HTML only covers the first batch. Preferred: the JSON the page itself
        # received for the later batches; otherwise read the grown page with a schema.
        rows: list[dict[str, Any]] = []
        captured = rows_from_captured(grown.html, on_page)
        if captured:
            merged = {row_key(r): r for r in on_page}
            merged.update({row_key(r): r for r in captured})
            rows = list(merged.values())
            self.log(f"The page's own data requests returned {len(captured)} records ({len(rows)} with this page's).")
        report = info.report or {}
        grew = info.items > len(on_page) or report.get("textGrowth", 0) > 1500 or bool(report.get("json"))
        if len(rows) <= len(on_page) and grew:     # no point asking the AI about a page that did not grow
            better = self.extractor.extract(
                self.key, grown,
                regenerate=self.opts.regenerate_schema,
                use_structured=False,
                required_fields=self.opts.fields if self.opts.field_match == "llm" else None,
                forbidden_fields=self.opts.exclude or None,
                match_fields=self._match_fields,
                field_cache=self._field_cache,
            )
            if better and len(better.rows) > len(rows):
                return better.rows, better.method, better.schema if better.method == "schema-new" else None
        return rows, ex.method, None

    def _log_report(self, info: ProgressiveInfo, rows: list[dict[str, Any]], on_page: int, before: int) -> None:
        rep = info.report or {}
        found = f"{len(rows)} records on the page (this page had {on_page})" if rows else "no records read"
        self.log(
            f"Browser pass: {info.clicks} clicks, {info.pages} page(s), list of {rep.get('items', '?')} items "
            f"[{rep.get('selector', '')}], {rep.get('json', 0)} JSON responses copied; {found}."
        )
        if len(rows) > on_page:
            return
        more = rep.get("more")
        if more:
            where = f" href={more['href']}" if more.get("href") else ""
            self.log(f"Control pressed {info.clicks}x: <{more.get('tag')}{where}> '{more.get('text')}'. HTML: {more.get('html')}")
        if rep.get("firstItem"):
            self.log(f"First item seen: {rep['firstItem']!r}")
        if rep.get("controls"):
            self.log("Buttons / links on the page: " + " | ".join(rep["controls"]))

    # ------------------------------------------------------------------ fetchers
    def _fetcher(self, tier: str) -> Fetcher:
        if tier not in self._fetchers:
            self._fetchers[tier] = self._factory(tier, self.settings)
        return self._fetchers[tier]

    def _allowed(self, url: str) -> bool:
        return self.robots is None or self.robots.can_fetch(ROBOTS_AGENT, url)

    def _pause(self) -> None:
        """Requests to one site are at least `delay` apart, also across jobs running at the same time."""
        self._check_cancelled()
        host = urlparse(self.url).netloc
        with _HOST_LOCKS[host]:
            wait = _LAST_REQUEST.get(host, float("-inf")) + self.delay - time.monotonic()
            if wait > 0:
                if self._cancel is not None:
                    if self._cancel.wait(wait):
                        raise JobCancelled("Cancelled by user")
                else:
                    self._sleep(wait)
            _LAST_REQUEST[host] = time.monotonic()

    def _refused(self, status: int | None, browser: bool) -> None:
        """Stop at the first sign the site objects. A page refused over plain HTTP gets one try in the
        browser (many sites refuse non-browser clients); 429 / 503 and refusals of the browser stop."""
        if status in REFUSED and (browser or status in (429, 503)):
            got = f" after {self.pages} page(s); the records so far are kept" if self.pages else ""
            raise SiteRefused(
                f"Stopped: the site {REFUSED[status]}{got}. Pushing on is what gets an address blocked; "
                "try again later, with fewer pages."
            )

    def _handle_login_wall(self, tier: str, url: str, reason: str) -> Page:
        if self.pages:
            raise SiteRefused(
                f"Stopped: login required ({reason}) after {self.pages} page(s); records so far are kept."
            )
        if tier == "http":
            if self.opts.login_mode == "fail" and not has_saved_session():
                raise LoginRequiredError(
                    f"Login required ({reason}). Sign in once with: "
                    f"intelligent-web-scraper login \"{self.url}\" (or use --login-mode window)."
                )
            raise FetchError(f"login required ({reason})", status=401)
        if getattr(self._fetchers["browser"], "visible", False):
            raise LoginRequiredError(
                f"Login was not completed ({reason}). Sign in with: intelligent-web-scraper login \"{self.url}\""
            )
        if self.opts.login_mode == "fail" or not _can_open_window():
            raise LoginRequiredError(
                f"Login required ({reason}). Sign in once with: "
                f"intelligent-web-scraper login \"{self.url}\" (or use --login-mode window)."
            )
        self.log(
            f"Login required ({reason}). Opening a browser window: sign in there and leave the window open; "
            f"the scrape continues automatically (waits up to {BOT_CHECK_WAIT_S // 60} minutes)."
        )
        self._fetchers.pop("browser").close()
        self._fetchers["browser"] = self._factory("window", self.settings)
        return self._get("browser", url)

    def _get(self, tier: str, url: str) -> Page:
        """Fetch `url`, paced. A refusal stops the job (see `_refused`). A bot check (captcha) or login wall
        is handled cleanly: escalating to the persistent-profile window on page 1 when allowed, or failing fast."""
        self._pause()
        try:
            page = self._fetcher(tier).fetch(url)
        except FetchError as exc:
            self._refused(exc.status, browser=tier != "http")
            raise
        if not looks_like_bot_check(page.html):
            login_reason = looks_like_login_wall(page.html, page.url, url, page.status)
            if login_reason:
                return self._handle_login_wall(tier, url, login_reason)
            if not getattr(self._fetcher(tier), "visible", False):   # the window's status is the check's
                self._refused(page.status, browser=tier != "http")
            return page
        if self.pages:
            raise SiteRefused(
                f"Stopped: the site showed a bot check (captcha) after {self.pages} page(s), so it has noticed "
                "the scraper. The records so far are kept; try again later, with fewer pages."
            )
        if tier == "http":
            raise FetchError("the site answered with a bot check (captcha)")
        if getattr(self._fetchers["browser"], "visible", False):
            raise FetchError(f"The bot check (captcha) was not passed within {BOT_CHECK_WAIT_S // 60} minutes.", status=403)
        self.log(
            "The site shows a bot check (captcha) to the headless browser. Opening a browser window: if it asks, "
            f"pass the check there and leave the window open; the scrape continues by itself (waits up to {BOT_CHECK_WAIT_S // 60} minutes)."
        )
        self._fetchers.pop("browser").close()
        self._fetchers["browser"] = self._factory("window", self.settings)
        return self._get("browser", url)


def default_fetcher_factory(tier: str, settings: Settings) -> Fetcher:
    from .fetch import BrowserFetcher, HttpFetcher

    if tier == "http":
        return HttpFetcher(settings)
    return BrowserFetcher(settings, visible=tier == "window")

