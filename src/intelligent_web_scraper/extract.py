"""Turning one page into rows, cheapest way first.

1. Structured data in the page (JSON-LD, embedded JSON): free.
2. The CSS schema cached for this site: free.
3. Ask Claude once for a schema, check it against the page (retry once with feedback), cache it.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from .db import Database
from .fetch import Page
from .schema import SchemaError, apply_schema, quality
from .structured import extract_structured

SchemaGenerator = Callable[[str, str, "str | None"], dict[str, Any]]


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

    def extract(
        self,
        key: str,
        page: Page,
        *,
        regenerate: bool = False,
        can_generate: bool = True,
        use_structured: bool = True,
    ) -> Extraction | None:
        if use_structured:
            rows, source = extract_structured(page.html)
            if rows:
                return Extraction(rows=rows, method=source)

        cached = None if regenerate else self.db.get_schema(key)
        if cached:
            rows = apply_schema(page.html, cached, page.url)
            q = quality(rows, cached)
            if q["ok"]:
                self.log(f"Using cached schema for {key}.")
                return Extraction(rows=rows, method="schema", schema=cached)
            self.log(f"Cached schema for {key} no longer fits ({q}); asking Claude for a new one.")
            self.db.mark_schema_failed(key)

        if not can_generate:
            return None
        feedback: str | None = None
        for attempt in (1, 2):
            self.log(f"Asking Claude for a schema (attempt {attempt})…")
            try:
                schema = self._generate(page.url, page.html, feedback)
            except SchemaError as exc:
                feedback = f"the schema was invalid: {exc}"
                continue
            rows = apply_schema(page.html, schema, page.url)
            q = quality(rows, schema)
            if q["ok"]:
                return Extraction(rows=rows, method="schema-new", schema=schema)
            feedback = (
                f"item_selector {schema['item_selector']!r} produced {q['count']} items with "
                f"fill rate {q['fill_rate']} ({q['filled_fields']} fields had any value)"
            )
            self.log(f"Schema attempt {attempt} was weak: {feedback}")
        return None

    def remember(self, key: str, extraction: Extraction) -> None:
        """Cache a new schema, or record that the cached one still works."""
        if extraction.schema and extraction.method == "schema-new":
            self.db.save_schema(key, extraction.schema)
        elif extraction.method == "schema":
            self.db.mark_schema_ok(key)
