"""The scrape pipeline: cheapest method first.

1. Read free structured data (JSON-LD / embedded JSON) -> no LLM.
2. Reuse a cached CSS schema for this site -> no LLM.
3. Otherwise ask Claude once for a schema, validate it, cache it.
Plain HTTP is tried first; the headless browser is used when the page is a JS shell.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable

from . import llm
from .config import Settings, get_settings
from .db import Database
from .fetch import (
    BrowserFetcher,
    BrowserUnavailable,
    FetchError,
    Fetcher,
    HttpFetcher,
    Page,
    host_key,
    looks_like_js_shell,
    robots_allows,
    validate_url,
)
from .schema import SchemaError, apply_schema, next_page_url, quality
from .structured import extract_structured

SchemaGenerator = Callable[[str, str, "str | None"], dict[str, Any]]
FetcherFactory = Callable[[str, Settings], Fetcher]

URL_FIELDS = ("url", "link", "apply_url", "href")


class ScrapeError(RuntimeError):
    """A user-facing failure (shown in the UI)."""


@dataclass
class ScrapeOptions:
    url: str
    fields: list[str] | None = None        # include only these (None = all fields)
    exclude: list[str] = field(default_factory=list)
    max_pages: int = 5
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


@dataclass
class _Extraction:
    rows: list[dict[str, Any]]
    method: str                      # json-ld | embedded-json | schema | schema-new
    schema: dict[str, Any] | None = None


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
        except (ScrapeError, FetchError, llm.LLMError, SchemaError) as exc:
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
        url = validate_url(opts.url)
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
        total = self._store(job_id, extraction.rows, opts)
        seen = {row_key(r) for r in extraction.rows}
        if extraction.schema and extraction.method == "schema-new":
            self.db.save_schema(key, extraction.schema)
        elif extraction.method == "schema":
            self.db.mark_schema_ok(key)

        # ---- further pages
        current = first_page
        fetcher = self._fetcher(used_tier, fetchers)
        visited = {current.url}
        for page_no in range(2, max_pages + 1):
            nxt = next_page_url(current.html, extraction.schema, current.url)
            if not nxt or nxt in visited:
                break
            visited.add(nxt)
            self._sleep(self.settings.delay_s)
            try:
                log(f"Fetching page {page_no}…")
                current = fetcher.fetch(nxt)
            except FetchError as exc:
                log(f"Stopped at page {page_no}: {exc}")
                break
            rows = self._rows_for(current, extraction)
            fresh = [r for r in rows if row_key(r) not in seen]
            if not fresh:
                log(f"Page {page_no}: no new items, stopping.")
                break
            seen.update(row_key(r) for r in fresh)
            total += self._store(job_id, fresh, opts)
            log(f"Page {page_no}: {len(fresh)} new items.")
        return total, extraction.method

    def _rows_for(self, page: Page, extraction: _Extraction) -> list[dict[str, Any]]:
        if extraction.schema:
            return apply_schema(page.html, extraction.schema, page.url)
        rows, _ = extract_structured(page.html)
        return rows

    def _store(self, job_id: str, rows: list[dict[str, Any]], opts: ScrapeOptions) -> int:
        """Save rows (de-duplicated within the batch) after applying field filters."""
        out: list[dict[str, Any]] = []
        local: set[str] = set()
        for row in rows:
            k = row_key(row)
            if k in local:
                continue
            local.add(k)
            out.append(filter_fields(row, opts.fields, opts.exclude))
        self.db.add_items(job_id, out)
        return len(out)

    def _extract(
        self,
        key: str,
        page: Page,
        opts: ScrapeOptions,
        can_generate: bool,
        log: Callable[[str], None],
    ) -> _Extraction | None:
        # 1) free structured data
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
