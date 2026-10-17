"""The scrape pipeline: cheapest method first.

1. Read free structured data (JSON-LD / embedded JSON) -> no LLM.
2. Reuse a cached CSS schema for this site -> no LLM.
3. Otherwise ask Claude once for a schema, validate it, cache it.
Plain HTTP is tried first; the headless browser is used when the page is a JS shell.

More items: follow "next page" links / numbered pages / URL parameters (up to max_pages), or, when
the site has no pages, click "show more" and scroll in the browser (up to max_records).

Local sources (saved HTML / MHTML, PDF, text, JSON, folders) skip fetching and pagination.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from . import llm
from .config import Settings, get_settings
from .db import Database
from .errors import UserError
from .fetch import (
    BrowserFetcher,
    BrowserUnavailable,
    FetchError,
    Fetcher,
    HttpFetcher,
    Page,
    Progressive,
    read_progressive_info,
    host_key,
    looks_like_js_shell,
    robots_allows,
)
from .localfiles import (
    MAX_CHUNKS,
    chunk_pages,
    decode_text,
    load_html,
    load_mhtml,
    read_pdf,
    rows_from_json_file,
    tables_to_rows,
)
from .pagination import Paginator, bump_page_number, has_load_more
from .schema import SchemaError, apply_schema, quality
from .sources import HTML_EXT, MHTML_EXT, SUPPORTED_EXT, TEXT_EXT, Source, list_dir_files, resolve_source
from .structured import extract_structured, rows_from_captured

SchemaGenerator = Callable[[str, str, "str | None"], dict[str, Any]]
FetcherFactory = Callable[[str, Settings], Fetcher]

URL_FIELDS = ("url", "link", "apply_url", "href")
# A page without page links that already lists this many items probably has more behind
# "show more" / scrolling; smaller results are taken as complete.
MIN_LIST_FOR_SCROLL = 8


class ScrapeError(UserError):
    """A user-facing failure (shown in the UI)."""


@dataclass
class ScrapeOptions:
    url: str                                # web address, file path, file:// URL or folder
    fields: list[str] | None = None         # include only these (None = all fields)
    exclude: list[str] = field(default_factory=list)
    max_pages: int = 5                      # limit when the site has numbered / next pages
    max_records: int | None = None          # None = auto: pages decide; 200 when there are no pages
    respect_robots: bool = True
    force_browser: bool = False
    regenerate_schema: bool = False

    def to_json(self) -> dict[str, Any]:
        return dict(self.__dict__)


def default_fetcher_factory(tier: str, settings: Settings) -> Fetcher:
    return BrowserFetcher(settings) if tier == "browser" else HttpFetcher(settings)


def filter_fields(row: dict[str, Any], include: list[str] | None, exclude: list[str]) -> dict[str, Any]:
    out = {k: v for k, v in row.items() if k not in exclude}
    if include:
        wanted = [f for f in include if f in out]
        out = {k: out[k] for k in wanted}
    return out


def row_key(row: dict[str, Any]) -> str:
    for name in URL_FIELDS:
        if row.get(name):
            return f"{name}={row[name]}"
    return repr(sorted((k, str(v)) for k, v in row.items()))


class Collector:
    """Stores rows for a job: de-duplicates, applies field filters, enforces the record limit."""

    def __init__(self, db: Database, job_id: str, opts: ScrapeOptions) -> None:
        self.db, self.job_id, self.opts = db, job_id, opts
        self.limit: int | None = opts.max_records
        self.seen: set[str] = set()
        self.total = 0

    @property
    def full(self) -> bool:
        return self.limit is not None and self.total >= self.limit

    def add(self, rows: list[dict[str, Any]], extra: dict[str, Any] | None = None) -> int:
        out: list[dict[str, Any]] = []
        for row in rows:
            if self.full:
                break
            merged = {**extra, **row} if extra else row
            key = row_key(merged)
            if key in self.seen:
                continue
            self.seen.add(key)
            out.append(filter_fields(merged, self.opts.fields, self.opts.exclude))
            self.total += 1
        if out:
            self.db.add_items(self.job_id, out)
        return len(out)

    def replace(self, rows: list[dict[str, Any]]) -> int:
        self.db.clear_items(self.job_id)
        self.seen.clear()
        self.total = 0
        return self.add(rows)


@dataclass
class _Extraction:
    rows: list[dict[str, Any]]
    method: str                      # json-ld | embedded-json | schema | schema-new
    schema: dict[str, Any] | None = None


def _local_key(original_url: str | None, path: Path) -> str:
    """Schema-cache key for a saved page: the site it came from, else its file-name pattern."""
    if original_url and original_url.startswith(("http://", "https://")):
        return host_key(original_url)
    return "local/" + re.sub(r"\d+", "#", path.stem.lower())


class Pipeline:
    def __init__(
        self,
        db: Database,
        settings: Settings | None = None,
        fetcher_factory: FetcherFactory = default_fetcher_factory,
        schema_generator: SchemaGenerator | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.db = db
        self.settings = settings or get_settings()
        self._factory = fetcher_factory
        self._generate = schema_generator or (
            lambda url, html, feedback: llm.generate_schema(url, html, feedback, self.settings)
        )
        self._sleep = sleep

    # ------------------------------------------------------------------ run
    def run(self, job_id: str, options: ScrapeOptions) -> None:
        """Execute a job end to end, recording progress and the outcome in the database."""
        log = lambda msg: self.db.append_log(job_id, msg)  # noqa: E731
        self.db.update_job(job_id, status="running")
        fetchers: dict[str, Fetcher] = {}
        try:
            count, method = self._scrape(job_id, options, fetchers, log)
            self.db.update_job(job_id, status="done", method=method, finished_at=time.time())
            log(f"Done: {count} items ({method}).")
        except (UserError, FetchError, llm.LLMError, SchemaError) as exc:
            log(f"Failed: {exc}")
            self.db.update_job(job_id, status="error", error=str(exc), finished_at=time.time())
        except Exception as exc:  # noqa: BLE001 - never leave a job stuck on 'running'
            log(f"Unexpected error: {type(exc).__name__}: {exc}")
            self.db.update_job(
                job_id, status="error", error=f"Unexpected error: {exc}", finished_at=time.time()
            )
        finally:
            for fetcher in fetchers.values():
                fetcher.close()

    # ------------------------------------------------------------- internals
    def _fetcher(self, tier: str, fetchers: dict[str, Fetcher]) -> Fetcher:
        if tier not in fetchers:
            fetchers[tier] = self._factory(tier, self.settings)
        return fetchers[tier]

    def _scrape(
        self,
        job_id: str,
        opts: ScrapeOptions,
        fetchers: dict[str, Fetcher],
        log: Callable[[str], None],
    ) -> tuple[int, str]:
        source = resolve_source(opts.url)
        collector = Collector(self.db, job_id, opts)
        if source.kind == "web":
            method = self._scrape_web(opts, source.location, fetchers, log, collector)
        else:
            method = self._scrape_local(opts, source, log, collector)
        return collector.total, method

    # ------------------------------------------------------------------ web
    def _scrape_web(
        self,
        opts: ScrapeOptions,
        url: str,
        fetchers: dict[str, Fetcher],
        log: Callable[[str], None],
        collector: Collector,
    ) -> str:
        max_pages = max(1, min(opts.max_pages, self.settings.max_pages_cap))
        if opts.respect_robots and not robots_allows(url, self.settings):
            raise ScrapeError(
                "robots.txt disallows this URL for automated access. Untick "
                "'Respect robots.txt' only if you are sure you may scrape it."
            )

        tiers = ["browser"] if opts.force_browser else ["http", "browser"]
        key = host_key(url)
        first_page: Page | None = None
        extraction: _Extraction | None = None
        used_tier = ""
        last_error = ""

        for tier in tiers:
            try:
                fetcher = self._fetcher(tier, fetchers)
                log(f"Fetching page 1 with the {tier} tier…")
                page = fetcher.fetch(url)
            except BrowserUnavailable as exc:
                last_error = str(exc)
                log(f"Browser tier unavailable: {exc}")
                continue
            except FetchError as exc:
                if tier == "http" and "browser" in tiers and exc.browser_may_help:
                    log(f"HTTP fetch failed ({exc}); trying the browser tier.")
                    last_error = str(exc)
                    continue
                raise
            can_generate = tier == tiers[-1] or not looks_like_js_shell(page.html)
            extraction = self._extract(key, page, opts, can_generate, log)
            first_page, used_tier = page, tier
            if extraction:
                break
            if tier != tiers[-1]:
                log("Nothing extractable over plain HTTP (page may need JavaScript).")

        if extraction is None or first_page is None:
            hint = f" Last problem: {last_error}" if last_error else ""
            raise ScrapeError("Could not extract any items from this page." + hint)

        log(f"Page 1: {len(extraction.rows)} items via {extraction.method}.")
        collector.add(extraction.rows)
        self._remember_schema(key, extraction)
        method = extraction.method
        if collector.full:
            log(f"Reached the record limit ({collector.limit}).")
            return method

        # ---- more pages: next links, numbered pages, URL parameters
        fetcher = self._fetcher(used_tier, fetchers)
        paginator = Paginator(extraction.schema)
        current, visited, pages = first_page, {first_page.url}, 1
        while pages < max_pages and not collector.full:
            candidates, authoritative = paginator.candidates(current.html, current.url)
            candidates = [c for c in candidates if c.url not in visited]
            if not candidates:
                break
            moved = False
            for cand in candidates:
                visited.add(cand.url)
                self._sleep(self.settings.delay_s)
                log(f"Fetching page {pages + 1} ({cand.how})…")
                # A page the site itself links to is worth a second try in the browser; blind guesses are not.
                page, added = self._fetch_rows(cand.url, fetcher, fetchers, extraction, collector, pages + 1, log, authoritative)
                if page is not None and added and page.tier == "browser" and fetcher.tier != "browser":
                    fetcher = self._fetcher("browser", fetchers)      # plain HTTP is refused: stay in the browser
                if added == 0:
                    if page is not None:
                        log(f"Page {pages + 1}: no new items.")
                    if authoritative:
                        break
                    continue
                paginator.learn(cand)
                paginator.give_up_guessing()      # blind guesses only ever on page 1
                current, pages, moved = page, pages + 1, True
                log(f"Page {pages}: {added} new items.")
                break
            if not moved:
                paginator.give_up_guessing()
                break
        if collector.full:
            log(f"Reached the record limit ({collector.limit}).")
        elif pages >= max_pages and pages > 1:
            log(f"Stopped at the page limit ({max_pages}).")

        # ---- no pages at all: "show more" button / infinite scroll
        only_first_page_wanted = max_pages == 1 and opts.max_records is None
        may_have_more = bool(opts.max_records) or collector.total >= MIN_LIST_FOR_SCROLL or has_load_more(first_page.html)
        if pages == 1 and not collector.full and not only_first_page_wanted and may_have_more:
            more = self._load_more(opts, key, first_page, extraction, fetchers, log, collector, used_tier)
            if more:
                method = more
        return method

    def _load_more(
        self,
        opts: ScrapeOptions,
        key: str,
        first_page: Page,
        extraction: _Extraction,
        fetchers: dict[str, Fetcher],
        log: Callable[[str], None],
        collector: Collector,
        used_tier: str = "http",
    ) -> str | None:
        """Re-open page 1 in the browser, click 'show more' / scroll, and re-extract."""
        target = opts.max_records or 0
        max_pages = max(1, min(opts.max_pages, self.settings.max_pages_cap))
        auto = self.settings.progressive_records
        if not self.settings.progressive_records_explicit:
            # One "page" = one batch: --max-pages 10 on a site that adds 50 offers per click means ~500.
            auto = max(auto, len(extraction.rows) * max_pages)
        log("No further pages found; checking for a 'show more' button, a button pager or infinite scroll…")
        try:
            browser = self._fetcher("browser", fetchers)
        except BrowserUnavailable as exc:
            log(
                f"Skipped: {exc} If this site loads more items with a 'show more' button or by "
                "scrolling, the browser tier is needed."
            )
            return None
        load = getattr(browser, "fetch_progressive", None)
        if load is None:
            return None
        item_selector = (extraction.schema or {}).get("item_selector")
        progressive = Progressive(
            item_selector=item_selector, target=target, auto=auto, max_pages=max_pages,
            pause_ms=self.settings.scroll_pause_ms,
        )
        self._sleep(self.settings.delay_s)
        try:
            page = load(first_page.url, progressive)
        except FetchError as exc:
            log(f"Scrolling failed: {exc}")
            return None

        info = read_progressive_info(page.html)
        before = collector.total
        report = info.report or {}
        # Did the page really get bigger? (items found, or a good amount of new text)
        grew = info.items > before or report.get("textGrowth", 0) > 1500 or bool(report.get("json"))
        if report.get("consent"):
            log(f"Answered the cookie banner ('{report['consent']}').")
        if extraction.schema:
            rows, method, schema = apply_schema(page.html, extraction.schema, page.url), extraction.method, None
        else:
            # Structured data in the HTML only covers the first batch. Preferred: the JSON the page
            # itself received for the later batches; otherwise read the grown page.
            captured = rows_from_captured(page.html, extraction.rows)
            rows, method, schema = [], extraction.method, None
            if captured:
                merged = {row_key(r): r for r in extraction.rows}
                merged.update({row_key(r): r for r in captured})
                rows = list(merged.values())
                method = extraction.method
                log(f"The page's own data requests returned {len(captured)} records ({len(rows)} with the first batch).")
            if len(rows) <= collector.total and grew:         # no point asking Claude about a page that did not grow
                grown = self._extract(key, page, opts, True, log, use_structured=False)
                if grown and len(grown.rows) > len(rows):
                    rows = grown.rows
                    method = grown.method
                    schema = grown.schema if grown.method == "schema-new" else None
        self._log_progressive_report(info, len(rows), collector.total, log)
        if collector.limit is None and not info.pager:
            collector.limit = auto          # no pages to count: the record cap is the only limit
        if len(rows) > collector.total:
            collector.replace(rows)         # the grown page lists everything, first batch included
        elif rows:
            collector.add(rows)             # never throw away what page 1 gave us
        if schema:
            self.db.save_schema(key, schema)

        # The control is a plain LINK and clicking it did nothing (a page without working JavaScript,
        # e.g. a pre-rendered page served to crawlers): open its address ourselves, page after page.
        if collector.total <= before and info.follow and not collector.full:
            if self._follow_more_links(info.follow, first_page, extraction, fetchers, used_tier, log, collector, max_pages):
                return f"{extraction.method}+links"

        if collector.total <= before:
            log(
                f"Nothing more could be loaded: still {collector.total} items. The page's 'show more' control or "
                "pager did not respond to clicks; the details above show what it is."
            )
            return None
        elif info.pager:
            log(f"Loaded {collector.total} items by clicking through {info.pages} pages of the pager.")
        else:
            log(f"Loaded {collector.total} items by clicking 'show more' / scrolling.")
        if collector.full:
            log(f"Reached the record limit ({collector.limit}).")
        return f"{method}+scroll"

    def _fetch_rows(
        self,
        url: str,
        fetcher: Fetcher,
        fetchers: dict[str, Fetcher],
        extraction: _Extraction,
        collector: Collector,
        number: int,
        log: Callable[[str], None],
        retry_in_browser: bool,
    ) -> tuple[Page | None, int]:
        """Fetch one more page and add its records: (page or None if it failed, how many were new).

        When the plain-HTTP fetch fails in a way a browser might get past (blocked, server hiccup) or
        shows nothing new (the records may need JavaScript), the browser tier tries once more.
        """
        page: Page | None = None
        added = 0
        tiers: list[Fetcher | None] = [fetcher]
        if retry_in_browser and fetcher.tier == "http":
            tiers.append(None)                        # None = the browser, created only if needed
        for index, current in enumerate(tiers):
            try:
                if current is None:
                    current = self._fetcher("browser", fetchers)
                    log(f"Page {number}: trying the browser for it.")
                page = current.fetch(url)
            except BrowserUnavailable:
                break
            except FetchError as exc:
                log(f"Page {number}: {exc}")
                if index == 0 and exc.browser_may_help:
                    continue
                break
            added = collector.add(self._rows_for(page, extraction))
            if added:
                break
        return page, added

    def _follow_more_links(
        self,
        follow: dict[str, Any],
        first_page: Page,
        extraction: _Extraction,
        fetchers: dict[str, Fetcher],
        used_tier: str,
        log: Callable[[str], None],
        collector: Collector,
        max_pages: int,
    ) -> bool:
        """Open the address behind a 'show more' link, then the one after it, until nothing new appears."""
        url, label = follow.get("url") or "", follow.get("text") or "show more"
        log(f"Clicking '{label}' changed nothing, but it is a link: opening {url} instead.")
        paginator = Paginator(extraction.schema)
        fetcher = self._fetcher(used_tier, fetchers)
        visited = {first_page.url}
        pages, moved = 1, False
        while url and pages < max_pages and not collector.full and url not in visited:
            visited.add(url)
            self._sleep(self.settings.delay_s)
            log(f"Fetching page {pages + 1} (the '{label}' link)…")
            page, added = self._fetch_rows(url, fetcher, fetchers, extraction, collector, pages + 1, log, True)
            if page is not None and added and page.tier == "browser" and fetcher.tier != "browser":
                fetcher = self._fetcher("browser", fetchers)
            if added == 0:
                if page is not None:
                    log(f"Page {pages + 1}: no new items.")
                break
            pages, moved = pages + 1, True
            log(f"Page {pages}: {added} new items.")
            candidates, authoritative = paginator.candidates(page.html, page.url)
            # the page's own next link, else the same address with the page number raised
            url = candidates[0].url if candidates and authoritative else (bump_page_number(page.url, pages) or "")
        if collector.full:
            log(f"Reached the record limit ({collector.limit}).")
        elif pages >= max_pages and pages > 1:
            log(f"Stopped at the page limit ({max_pages}).")
        return moved

    @staticmethod
    def _log_progressive_report(info: Any, rows: int, before: int, log: Callable[[str], None]) -> None:
        rep = info.report or {}
        found = f"{rows} records now (was {before})" if rows else f"no new records (page 1 had {before})"
        log(
            f"Browser pass: {info.clicks} clicks, {info.pages} page(s), list of {rep.get('items', '?')} items "
            f"[{rep.get('selector', '')}], {rep.get('json', 0)} JSON responses copied; {found}."
        )
        if rows <= before:
            more = rep.get("more")
            if more:
                where = f" href={more['href']}" if more.get("href") else ""
                log(f"Control pressed {info.clicks}x: <{more.get('tag')}{where}> '{more.get('text')}'. HTML: {more.get('html')}")
            if rep.get("firstItem"):
                log(f"First item seen: {rep['firstItem']!r}")
            if rep.get("controls"):
                log("Buttons / links on the page: " + " | ".join(rep["controls"]))

    def _remember_schema(self, key: str, extraction: _Extraction) -> None:
        if extraction.schema and extraction.method == "schema-new":
            self.db.save_schema(key, extraction.schema)
        elif extraction.method == "schema":
            self.db.mark_schema_ok(key)

    def _rows_for(self, page: Page, extraction: _Extraction) -> list[dict[str, Any]]:
        if extraction.schema:
            return apply_schema(page.html, extraction.schema, page.url)
        rows, _ = extract_structured(page.html)
        return rows

    def _extract(
        self,
        key: str,
        page: Page,
        opts: ScrapeOptions,
        can_generate: bool,
        log: Callable[[str], None],
        use_structured: bool = True,
    ) -> _Extraction | None:
        # 1) free structured data
        if use_structured:
            rows, source = extract_structured(page.html)
            if rows:
                return _Extraction(rows=rows, method=source)

        # 2) cached schema for this site
        cached = None if opts.regenerate_schema else self.db.get_schema(key)
        if cached:
            rows = apply_schema(page.html, cached, page.url)
            q = quality(rows, cached)
            if q["ok"]:
                log(f"Using cached schema for {key}.")
                return _Extraction(rows=rows, method="schema", schema=cached)
            log(f"Cached schema for {key} no longer fits ({q}); asking Claude for a new one.")
            self.db.mark_schema_failed(key)

        # 3) ask Claude once
        if not can_generate:
            return None
        feedback: str | None = None
        for attempt in (1, 2):
            log(f"Asking Claude for a schema (attempt {attempt})…")
            try:
                schema = self._generate(page.url, page.html, feedback)
            except SchemaError as exc:
                feedback = f"the schema was invalid: {exc}"
                continue
            rows = apply_schema(page.html, schema, page.url)
            q = quality(rows, schema)
            if q["ok"]:
                return _Extraction(rows=rows, method="schema-new", schema=schema)
            feedback = (
                f"item_selector {schema['item_selector']!r} produced {q['count']} items with "
                f"fill rate {q['fill_rate']} ({q['filled_fields']} fields had any value)"
            )
            log(f"Schema attempt {attempt} was weak: {feedback}")
        return None

    # ---------------------------------------------------------------- local
    def _scrape_local(
        self,
        opts: ScrapeOptions,
        source: Source,
        log: Callable[[str], None],
        collector: Collector,
    ) -> str:
        path = Path(source.location)
        is_dir = source.kind == "dir"
        files = list_dir_files(path) if is_dir else [path]
        if not files:
            raise ScrapeError(
                f"No supported files in {path} (supported: {', '.join(sorted(SUPPORTED_EXT))})"
            )
        method = ""
        for index, file in enumerate(files, 1):
            if collector.full:
                log(f"Reached the record limit ({collector.limit}).")
                break
            label = f" ({index}/{len(files)})" if is_dir else ""
            log(f"Reading {file.name}{label}…")
            before = collector.total
            try:
                used = self._read_local_file(file, opts, collector, log, {"source_file": file.name} if is_dir else None)
            except (UserError, llm.LLMError, SchemaError) as exc:
                if not is_dir:
                    raise
                log(f"{file.name}: skipped ({exc})")
                continue
            method = method or used
            log(f"{file.name}: {collector.total - before} items ({used}).")
        if collector.total == 0:
            raise ScrapeError(f"Nothing could be extracted from {path.name or path}.")
        return method or "file"

    def _read_local_file(
        self,
        path: Path,
        opts: ScrapeOptions,
        collector: Collector,
        log: Callable[[str], None],
        extra: dict[str, Any] | None,
    ) -> str:
        ext = path.suffix.lower()
        if ext in HTML_EXT or ext in MHTML_EXT:
            html, original = load_mhtml(path) if ext in MHTML_EXT else load_html(path)
            page = Page(url=original or path.as_uri(), html=html, status=200, tier="file")
            shell_msg = (
                f"{path.name} holds no rendered content (an empty JavaScript page). Save the "
                "page again after it has fully loaded, or scrape the live URL instead."
            )
            try:
                extraction = self._extract(_local_key(original, path), page, opts, True, log)
            except llm.LLMError:
                if looks_like_js_shell(html) or len(html) < 400:
                    raise ScrapeError(shell_msg) from None
                raise
            if extraction is None:
                if looks_like_js_shell(html):
                    raise ScrapeError(
                        f"{path.name} holds no rendered content (an empty JavaScript page). Save the "
                        "page again after it has fully loaded, or scrape the live URL instead."
                    )
                raise ScrapeError(f"Could not extract any items from {path.name}.")
            self._remember_schema(_local_key(original, path), extraction)
            collector.add(extraction.rows, extra)
            return extraction.method
        if ext == ".pdf":
            content = read_pdf(path)
            if not any(p.strip() for p in content.pages):
                raise ScrapeError(f"{path.name} has no text layer (it looks like a scan). OCR is not supported yet.")
            rows = tables_to_rows(content.tables)
            if rows:
                log(f"Found {len(rows)} table rows in the PDF.")
                collector.add(rows, extra)
                return "pdf-table"
            if content.truncated:
                log("Only the first pages of this long PDF are read.")
            return self._records_from_text(content.pages, path.name, collector, log, extra, "pdf-text")
        if ext in TEXT_EXT:
            text = decode_text(path.read_bytes())
            return self._records_from_text([text], path.name, collector, log, extra, "text")
        if ext == ".json":
            collector.add(rows_from_json_file(path), extra)
            return "json"
        raise ScrapeError(f"Unsupported file type: {path.suffix}")

    def _records_from_text(
        self,
        pages: list[str],
        label: str,
        collector: Collector,
        log: Callable[[str], None],
        extra: dict[str, Any] | None,
        method: str,
    ) -> str:
        chunks = chunk_pages(pages)
        if not chunks:
            raise ScrapeError(f"{label} contains no text.")
        if len(chunks) > MAX_CHUNKS:
            log(f"{label} is long: reading the first {MAX_CHUNKS} of {len(chunks)} parts.")
            chunks = chunks[:MAX_CHUNKS]
        before = collector.total
        for number, chunk in enumerate(chunks, 1):
            if collector.full:
                break
            log(f"Asking Claude to read part {number}/{len(chunks)} of {label}…")
            records = llm.extract_records(chunk, label, number, len(chunks), self.settings)
            collector.add(records, extra)
        if collector.total == before:
            raise ScrapeError(f"No repeated records were found in {label}.")
        return method
