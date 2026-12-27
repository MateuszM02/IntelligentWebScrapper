"""Turning one page into rows, cheapest way first.

1. Structured data in the page (JSON-LD, embedded JSON): free.
2. The CSS schema cached for this site: free.
3. Ask the AI once for a schema, check it against the page (retry once with feedback), cache it.
"""
from __future__ import annotations

import inspect
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from .collect import (
    FieldMatcher,
    match_columns_deterministically,
    normalize_column_name,
)
from .db import Database
from .fetch import Page
from .llm import LLMError
from .schema import SchemaError, apply_schema, quality
from .structured import extract_structured

SchemaGenerator = Callable[..., dict[str, Any]]


@dataclass
class Extraction:
    rows: list[dict[str, Any]]
    method: str                         # json-ld | embedded-json | schema | schema-new
    schema: dict[str, Any] | None = None

    def rows_for(self, page: Page) -> list[dict[str, Any]]:
        """The same kind of rows from another page of the same list."""
        if self.schema:
            return apply_schema(page.html, self.schema, page.url)
        rows, _ = extract_structured(page.html)
        return rows


class Extractor:
    def __init__(self, db: Database, generate: SchemaGenerator, log: Callable[[str], None]) -> None:
        self.db, self._generate, self.log = db, generate, log
        try:
            params = inspect.signature(generate).parameters
            self._accepts_column_hints = "required_fields" in params or any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
            )
        except (TypeError, ValueError):
            self._accepts_column_hints = False

    def _call_generate(
        self,
        url: str,
        html: str,
        feedback: str | None,
        required_fields: list[str] | None,
        forbidden_fields: list[str] | None,
    ) -> dict[str, Any]:
        if self._accepts_column_hints:
            return self._generate(
                url, html, feedback,
                required_fields=required_fields,
                forbidden_fields=forbidden_fields,
            )
        return self._generate(url, html, feedback)

    def _missing_mandatory_columns(
        self,
        rows: list[dict[str, Any]],
        required_fields: list[str] | None,
        match_fields: FieldMatcher | None,
    ) -> tuple[list[str], dict[str, list[str]]]:
        """Return (missing_mandatory_names, resolved_mapping) for `rows`.

        Deterministic exact/normalized match runs first (0 LLM calls). LLM checks only unmatched names.
        If `match_fields` returns an empty dict `{}` (AI offline/failed), treat it as inconclusive and
        return no missing columns so a working cached schema is preserved instead of crashing the job.
        """
        if not required_fields or not rows:
            return [], {}
        available = sorted({k for r in rows for k in r})
        det_matched, unmatched = match_columns_deterministically(required_fields, available)
        resolved = {name: list(cols) for name, cols in det_matched.items()}
        if not unmatched:
            return [], resolved
        if match_fields is None:
            return unmatched, resolved
        llm_matched = match_fields(unmatched, available)
        if not llm_matched:
            # AI call failed/offline (returned {}); keep working cached schema and let Collector fall back cleanly
            return [], resolved
        for name in unmatched:
            cols = llm_matched.get(name, [])
            resolved[name] = list(dict.fromkeys([*resolved.get(name, []), *cols]))
        found = ", ".join(f"{n} -> {'/'.join(cols) or '(none)'}" for n, cols in llm_matched.items())
        self.log(f"Checked mandatory columns with the AI: {found}.")
        missing = [name for name in unmatched if not llm_matched.get(name)]
        return missing, resolved

    def extract(
        self,
        key: str,
        page: Page,
        *,
        regenerate: bool = False,
        can_generate: bool = True,
        use_structured: bool = True,
        required_fields: list[str] | None = None,
        forbidden_fields: list[str] | None = None,
        match_fields: FieldMatcher | None = None,
        field_cache: dict[str, list[str]] | None = None,
    ) -> Extraction | None:
        if use_structured:
            rows, source = extract_structured(page.html)
            if rows:
                return Extraction(rows=rows, method=source)

        # Forbidden columns strictly take precedence over mandatory columns (prevents contradictory prompts)
        effective_required = required_fields
        if required_fields and forbidden_fields:
            forb_norm = {normalize_column_name(f) for f in forbidden_fields if normalize_column_name(f)}
            effective_required = [
                f for f in required_fields
                if f not in forbidden_fields and normalize_column_name(f) not in forb_norm
            ] or None

        cached = None if regenerate else self.db.get_schema(key)
        cached_fallback: Extraction | None = None
        if cached:
            rows = apply_schema(page.html, cached, page.url)
            q = quality(rows, cached)
            if q["ok"]:
                missing, resolved = self._missing_mandatory_columns(rows, effective_required, match_fields)
                if not missing or not can_generate:
                    if field_cache is not None:
                        for name, cols in resolved.items():
                            field_cache[name] = list(dict.fromkeys([*field_cache.get(name, []), *cols]))
                    self.log(f"Using cached schema for {key}.")
                    return Extraction(rows=rows, method="schema", schema=cached)
                cached_fallback = Extraction(rows=rows, method="schema", schema=cached)
                if field_cache is not None:
                    field_cache.clear()  # never leak stale [] entries from discarded schema into Collector
                self.log(
                    f"Cached schema for {key} is missing mandatory column(s) ({', '.join(missing)}); "
                    "asking the AI for an updated schema."
                )
            elif not can_generate:
                self.log(f"Cached schema for {key} finds nothing on this page.")
            else:
                self.log(f"Cached schema for {key} no longer fits ({q}); asking the AI for a new one.")
                self.db.mark_schema_failed(key)

        if not can_generate:
            return None
        feedback: str | None = None
        for attempt in (1, 2):
            self.log(f"Asking the AI for a schema (attempt {attempt})…")
            try:
                schema = self._call_generate(page.url, page.html, feedback, effective_required, forbidden_fields)
            except SchemaError as exc:
                feedback = f"the schema was invalid: {exc}"
                continue
            except LLMError as exc:
                if cached_fallback is not None:
                    self.log(f"Schema regeneration failed ({exc}); keeping cached schema for {key}.")
                    return cached_fallback
                raise
            rows = apply_schema(page.html, schema, page.url)
            q = quality(rows, schema)
            if q["ok"]:
                return Extraction(rows=rows, method="schema-new", schema=schema)
            feedback = (
                f"item_selector {schema['item_selector']!r} produced {q['count']} items with "
                f"fill rate {q['fill_rate']} ({q['filled_fields']} fields had any value)"
            )
            self.log(f"Schema attempt {attempt} was weak: {feedback}")
        if cached_fallback is not None:
            self.log(f"Updated schema attempts were weak; keeping cached schema for {key}.")
            return cached_fallback
        return None

    def remember(self, key: str, extraction: Extraction, tier: str | None = None) -> None:
        """Cache a new schema with the tier it works on, or record that the cached one still works."""
        schema = extraction.schema
        if schema and (extraction.method == "schema-new" or (tier and schema.get("tier") != tier)):
            self.db.save_schema(key, {**schema, "tier": tier} if tier else schema)
        elif extraction.method == "schema":
            self.db.mark_schema_ok(key)
