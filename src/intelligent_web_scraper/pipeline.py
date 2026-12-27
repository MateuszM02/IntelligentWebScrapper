"""A scrape job end to end: where the input comes from, and recording the outcome.

Web addresses are crawled by crawl.WebCrawl (page 1, then further pages / "show more" / scrolling).
Local sources (saved HTML / MHTML, PDF, text, JSON, folders) are read here and need no fetching.
Rows always come out of extract.Extractor (structured data -> cached schema -> the AI) into a Collector.
"""
from __future__ import annotations

import json
import re
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import llm
from .collect import Collector, ScrapeOptions
from .config import Settings, get_settings
from .crawl import FetcherFactory, ScrapeError, WebCrawl, default_fetcher_factory
from .db import Database
from .errors import JobCancelled, UserError
from .extract import Extractor, SchemaGenerator
from .fetch import Fetcher, FetchError, Page, host_key, looks_like_js_shell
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
from .schema import SchemaError
from .sources import (
    HTML_EXT,
    MHTML_EXT,
    SUPPORTED_EXT,
    TEXT_EXT,
    Source,
    list_dir_files,
    resolve_source,
)

__all__ = ["Pipeline", "ScrapeError", "ScrapeOptions"]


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
        self._explicit_settings = settings
        self._factory = fetcher_factory
        self._generate = schema_generator or (
            lambda url, html, feedback, required_fields=None, forbidden_fields=None: llm.generate_schema(
                url, html, feedback, self.settings,
                required_fields=required_fields,
                forbidden_fields=forbidden_fields,
            )
        )
        self._sleep = sleep

    @property
    def settings(self) -> Settings:
        """Read fresh settings when none were pinned explicitly (so live Settings UI edits apply immediately)."""
        return self._explicit_settings if self._explicit_settings is not None else get_settings()

    def _match_fields(self, names: list[str], columns: list[str], log: Callable[[str], None]) -> dict[str, list[str]]:
        """Smart field matching; without the AI the names are used exactly as typed."""
        try:
            return llm.match_fields(names, columns, self.settings)
        except llm.LLMError as exc:
            log(f"Smart field matching failed ({exc}); using the field names exactly as typed.")
            return {}

    def run(
        self,
        job_id: str,
        options: ScrapeOptions,
        cancel_event: threading.Event | None = None,
    ) -> None:
        """Execute a job, recording progress and the outcome in the database."""
        log = lambda msg: self.db.append_log(job_id, msg)
        if cancel_event is not None and cancel_event.is_set():
            log("Cancelled before starting.")
            self.db.update_job(job_id, status="cancelled", error="Cancelled by user", finished_at=time.time(),
                               usage_json=json.dumps({"calls": 0, "input_tokens": 0, "output_tokens": 0}))
            return
        self.db.update_job(job_id, status="running")
        fetchers: dict[str, Fetcher] = {}
        usage = {"calls": 0, "input_tokens": 0, "output_tokens": 0}
        collector: Collector | None = None
        try:
            with llm.track_usage() as tracked:
                usage = tracked
                shared_mapping: dict[str, list[str]] = {}
                matcher = (lambda names, cols: self._match_fields(names, cols, log)) if options.field_match == "llm" else None
                collector = Collector(
                    self.db, job_id, options,
                    matcher, log, shared_mapping=shared_mapping,
                )
                extractor = Extractor(self.db, self._generate, log)
                source = resolve_source(options.url)
                if source.kind == "web":
                    method = WebCrawl(
                        source.location, options, self.settings, collector, extractor,
                        fetchers, self._factory, self._sleep, log,
                        match_fields=matcher, field_cache=shared_mapping,
                        cancel_event=cancel_event,
                    ).run()
                else:
                    method = self._scrape_local(
                        options, source, log, collector, extractor, matcher, shared_mapping, cancel_event=cancel_event
                    )
                if collector.missing_mandatory:
                    log(f"Warning: mandatory column(s) not found on page: {', '.join(collector.missing_mandatory)}.")
            self.db.update_job(
                job_id, status="done", method=method, finished_at=time.time(),
                usage_json=json.dumps(usage),
            )
            ai_summary = f", {usage['calls']} AI call(s), {usage['input_tokens'] + usage['output_tokens']} tokens" if usage["calls"] else ", 0 AI calls"
            log(f"Done: {collector.total} items ({method}{ai_summary}).")
        except JobCancelled as exc:
            kept = collector.total if collector is not None else 0
            log(f"Cancelled by user (kept {kept} items).")
            self.db.update_job(
                job_id, status="cancelled", error=str(exc), finished_at=time.time(),
                usage_json=json.dumps(usage),
            )
        except (UserError, FetchError, llm.LLMError, SchemaError) as exc:
            log(f"Failed: {exc}")
            self.db.update_job(
                job_id, status="error", error=str(exc), finished_at=time.time(),
                usage_json=json.dumps(usage),
            )
        except Exception as exc:  # noqa: BLE001 - never leave a job stuck on 'running'
            log(f"Unexpected error: {type(exc).__name__}: {exc}")
            self.db.update_job(
                job_id, status="error", error=f"Unexpected error: {exc}", finished_at=time.time(),
                usage_json=json.dumps(usage),
            )
        finally:
            for fetcher in fetchers.values():
                try:
                    fetcher.close()
                except Exception:  # noqa: BLE001, S110 - ensure all remaining fetchers close
                    pass

    def preview(
        self,
        url: str,
        *,
        respect_robots: bool = True,
        force_browser: bool = False,
    ) -> dict[str, Any]:
        """Zero-LLM dry-run on page 1: report method, columns, sample rows, and auth/bot gates."""
        from .fetch import (
            host_key,
            looks_like_bot_check,
            looks_like_js_shell,
            looks_like_login_wall,
            robots_rules,
        )

        source = resolve_source(url)
        if source.kind != "web":
            raise UserError("Preview currently supports web URLs only.")
        target = source.location
        if respect_robots:
            rules = robots_rules(target, self.settings)
            if rules is not None and not rules.can_fetch("IntelligentWebScraper", target):
                raise ScrapeError("robots.txt disallows this URL for automated access.")
        tiers = ["browser"] if force_browser else ["http", "browser"]
        page = None
        last_err = ""
        extractor = Extractor(self.db, self._generate, lambda _m: None)
        for tier in tiers:
            fetcher = self._factory(tier, self.settings)
            try:
                page = fetcher.fetch(target)
                break
            except FetchError as exc:
                last_err = str(exc)
                if tier == "http" and "browser" in tiers and exc.browser_may_help:
                    continue
                raise
            finally:
                try:
                    fetcher.close()
                except Exception:  # noqa: BLE001, S110
                    pass
        if page is None:
            raise ScrapeError(last_err or "Could not fetch page for preview.")
        bot_check = looks_like_bot_check(page.html)
        login_wall = looks_like_login_wall(page.html, page.url, target, page.status)
        js_shell = looks_like_js_shell(page.html)
        extraction = extractor.extract(host_key(page.url), page, can_generate=False) if not (bot_check or login_wall) else None
        rows = extraction.rows if extraction else []
        cols = list(dict.fromkeys(k for r in rows for k in r))
        return {
            "url": page.url,
            "tier": page.tier,
            "status": page.status,
            "method": extraction.method if extraction else None,
            "columns": cols,
            "sample_rows": rows[:3],
            "total_on_page": len(rows),
            "js_shell": js_shell,
            "bot_check": bot_check,
            "login_wall": login_wall,
            "needs_ai": extraction is None and not bot_check and not login_wall,
        }

    # ---------------------------------------------------------------- local
    def _scrape_local(
        self,
        opts: ScrapeOptions,
        source: Source,
        log: Callable[[str], None],
        collector: Collector,
        extractor: Extractor,
        matcher=None,
        field_cache: dict[str, list[str]] | None = None,
        cancel_event: threading.Event | None = None,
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
            if cancel_event is not None and cancel_event.is_set():
                raise JobCancelled("Cancelled by user")
            if collector.full:
                log(f"Reached the record limit ({collector.limit}).")
                break
            label = f" ({index}/{len(files)})" if is_dir else ""
            log(f"Reading {file.name}{label}…")
            before = collector.total
            try:
                used = self._read_local_file(
                    file, opts, collector, extractor, log,
                    {"source_file": file.name} if is_dir else None,
                    matcher=matcher, field_cache=field_cache, cancel_event=cancel_event,
                )
            except JobCancelled:
                raise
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
        extractor: Extractor,
        log: Callable[[str], None],
        extra: dict | None,
        matcher=None,
        field_cache: dict[str, list[str]] | None = None,
        cancel_event: threading.Event | None = None,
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
                extraction = extractor.extract(
                    _local_key(original, path), page,
                    regenerate=opts.regenerate_schema,
                    required_fields=opts.fields if opts.field_match == "llm" else None,
                    forbidden_fields=opts.exclude or None,
                    match_fields=matcher,
                    field_cache=field_cache,
                )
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
            extractor.remember(_local_key(original, path), extraction)
            collector.add(extraction.rows, extra, base_url=page.url)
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
            return self._records_from_text(content.pages, path.name, collector, log, extra, "pdf-text", cancel_event)
        if ext in TEXT_EXT:
            text = decode_text(path.read_bytes())
            return self._records_from_text([text], path.name, collector, log, extra, "text", cancel_event)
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
        extra: dict | None,
        method: str,
        cancel_event: threading.Event | None = None,
    ) -> str:
        chunks = chunk_pages(pages)
        if not chunks:
            raise ScrapeError(f"{label} contains no text.")
        if len(chunks) > MAX_CHUNKS:
            log(f"{label} is long: reading the first {MAX_CHUNKS} of {len(chunks)} parts.")
            chunks = chunks[:MAX_CHUNKS]
        before = collector.total
        for number, chunk in enumerate(chunks, 1):
            if cancel_event is not None and cancel_event.is_set():
                raise JobCancelled("Cancelled by user")
            if collector.full:
                break
            log(f"Asking the AI to read part {number}/{len(chunks)} of {label}…")
            records = llm.extract_records(chunk, label, number, len(chunks), self.settings)
            collector.add(records, extra)
        if collector.total == before:
            raise ScrapeError(f"No repeated records were found in {label}.")
        return method
