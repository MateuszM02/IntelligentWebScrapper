"""What a job asks for (ScrapeOptions) and where its records go (Collector)."""
from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from typing import Any

from .db import Database
from .links import with_offer_url

URL_FIELDS = ("url", "link", "apply_url", "href")
MAX_RECORDS = 10_000          # upper bound for the record limit (UI / API)
FIELD_MATCH_MODES = ("llm", "exact")
LOGIN_MODES = ("window", "fail")

# (requested names, column names) -> {requested name: [matching column names]}
FieldMatcher = Callable[[list[str], list[str]], dict[str, list[str]]]


@dataclass
class ScrapeOptions:
    url: str                                # web address, file path, file:// URL or folder
    max_records: int                        # required: the crawl stops here
    max_pages: int | None = None            # optional extra limit (None = no page limit)
    fields: list[str] | None = None         # include only these (None = all fields)
    exclude: list[str] = field(default_factory=list)
    # How `fields` / `exclude` find columns: "llm" = by meaning, asking the AI when a name is not
    # an exact column name ("pay" -> "salary"); "exact" = exact column names only, no LLM call.
    field_match: str = "llm"
    respect_robots: bool = True
    force_browser: bool = False
    regenerate_schema: bool = False
    login_mode: str = "window"

    def to_json(self) -> dict[str, Any]:
        return asdict(self)


def normalize_column_name(name: str) -> str:
    """Canonical form for deterministic column matching (case- and separator-insensitive)."""
    return re.sub(r"[\s\-./]+", "_", (name or "").strip().lower()).strip("_")


def match_columns_deterministically(
    requested: list[str], available: list[str],
) -> tuple[dict[str, list[str]], list[str]]:
    """Match requested column names to available columns with 0 LLM calls.

    Returns (matched_map, unmatched_names). Checks exact name first, then case/separator-normalized name.
    """
    avail_set = set(available)
    by_norm: dict[str, list[str]] = {}
    for col in available:
        norm = normalize_column_name(col)
        if norm:
            by_norm.setdefault(norm, []).append(col)

    matched: dict[str, list[str]] = {}
    unmatched: list[str] = []
    for name in dict.fromkeys(requested):
        if name in avail_set:
            matched[name] = [name]
        else:
            norm = normalize_column_name(name)
            if norm and norm in by_norm:
                matched[name] = list(by_norm[norm])
            else:
                unmatched.append(name)
    return matched, unmatched


def filter_fields(row: dict[str, Any], include: list[str] | None, exclude: list[str]) -> dict[str, Any]:
    out = {k: v for k, v in row.items() if k not in exclude}
    if include:
        out = {k: out[k] for k in include if k in out}
    return out


def row_key(row: dict[str, Any]) -> str:
    """Identity of a record: its address when it has one, else all of its values."""
    for name in URL_FIELDS:
        if row.get(name):
            return f"{name}={row[name]}"
    return repr(sorted((k, str(v)) for k, v in row.items()))


class Collector:
    """Stores a job's rows: de-duplicates, applies the field filters, enforces the record limit."""

    def __init__(
        self,
        db: Database,
        job_id: str,
        opts: ScrapeOptions,
        match_fields: FieldMatcher | None = None,
        log: Callable[[str], None] = lambda msg: None,
        shared_mapping: dict[str, list[str]] | None = None,
    ) -> None:
        self.db, self.job_id, self.opts = db, job_id, opts
        self.limit = opts.max_records
        self.seen: set[str] = set()
        self.total = 0
        self._match = match_fields if opts.field_match == "llm" else None
        self._log = log
        self._columns: set[str] = set()
        self._mapping: dict[str, list[str]] = shared_mapping if shared_mapping is not None else {}
        self._include, self._exclude = opts.fields, opts.exclude
        self.missing_mandatory: list[str] = []

    def _resolve_fields(self, rows: list[dict[str, Any]]) -> None:
        """Match mandatory (fields) & forbidden (exclude) column names.

        1. Exact and case/separator-normalized matches are resolved deterministically (0 LLM calls).
        2. Only genuinely unmatched names are sent to the AI, and only when new columns appear.
        """
        wanted = [*(self.opts.fields or []), *self.opts.exclude]
        columns = {k for row in rows for k in row}
        if self._match is None or not wanted or columns <= self._columns:
            return
        prev_columns = set(self._columns)
        self._columns |= columns
        sorted_cols = sorted(self._columns)

        det_matched, unknown = match_columns_deterministically(wanted, sorted_cols)
        for name, cols in det_matched.items():
            self._mapping[name] = list(dict.fromkeys([*self._mapping.get(name, []), *cols]))

        # Ask LLM only for names not matched deterministically, and skip already-resolved names if no new columns arrived
        to_ask = [
            name for name in unknown
            if name not in self._mapping or not self._mapping[name] or (columns - prev_columns)
        ]
        # Avoid re-asking LLM if Extractor already resolved all `to_ask` against the exact same column set
        if not prev_columns and to_ask and all(name in self._mapping for name in to_ask):
            to_ask = []

        new = self._match(to_ask, sorted_cols) if to_ask else {}
        if new:
            found = ", ".join(f"{n} -> {'/'.join(cols) or '(none)'}" for n, cols in new.items())
            self._log(f"Matched field names with the AI: {found}.")
        for name, cols in new.items():
            self._mapping[name] = list(dict.fromkeys([*self._mapping.get(name, []), *cols]))

        def expand(names: list[str]) -> list[str]:
            out: list[str] = []
            for name in names:
                resolved = [name] if name in self._columns else self._mapping.get(name, [])
                for col in resolved:
                    if col in self._columns and col not in out:
                        out.append(col)
            return out

        # Forbidden columns are always strictly excluded; mandatory columns track any unresolved names
        self._exclude = expand(self.opts.exclude)
        if self.opts.fields:
            expanded_inc = expand(self.opts.fields)
            self._include = expanded_inc or self.opts.fields
            self.missing_mandatory = [
                name for name in self.opts.fields
                if not ([name] if name in self._columns else [c for c in self._mapping.get(name, []) if c in self._columns])
            ]
        else:
            self._include = None
            self.missing_mandatory = []

    @property
    def full(self) -> bool:
        return self.total >= self.limit

    @property
    def room(self) -> int:
        return max(0, self.limit - self.total)

    def add(self, rows: list[dict[str, Any]], extra: dict[str, Any] | None = None, base_url: str = "") -> int:
        """Store the rows not seen before (up to the limit); returns how many were new.

        `base_url` = the page the rows come from, so their links to the offers can be made absolute.
        """
        out: list[dict[str, Any]] = []
        merged_rows = [with_offer_url({**extra, **row} if extra else row, base_url) for row in rows]
        self._resolve_fields(merged_rows)
        for merged in merged_rows:
            if self.full:
                break
            key = row_key(merged)
            if key in self.seen:
                continue
            self.seen.add(key)
            out.append(filter_fields(merged, self._include, self._exclude))
            self.total += 1
        if out:
            self.db.add_items(self.job_id, out)
        return len(out)

    def replace(self, rows: list[dict[str, Any]], base_url: str = "") -> int:
        """Start over with these rows (a grown page that lists everything, read a better way)."""
        self.db.clear_items(self.job_id)
        self.seen.clear()
        self.total = 0
        return self.add(rows, base_url=base_url)
