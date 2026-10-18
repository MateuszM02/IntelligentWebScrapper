"""What a job asks for (ScrapeOptions) and where its records go (Collector)."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Callable

from .db import Database
from .links import with_offer_url

URL_FIELDS = ("url", "link", "apply_url", "href")
MAX_RECORDS = 10_000          # upper bound for the record limit (UI / API)
FIELD_MATCH_MODES = ("llm", "exact")

# (requested names, column names) -> {requested name: [matching column names]}
FieldMatcher = Callable[[list[str], list[str]], dict[str, list[str]]]


@dataclass
class ScrapeOptions:
    url: str                                # web address, file path, file:// URL or folder
    max_records: int                        # required: the crawl stops here
    max_pages: int | None = None            # optional extra limit (None = no page limit)
    fields: list[str] | None = None         # include only these (None = all fields)
    exclude: list[str] = field(default_factory=list)
    # How `fields` / `exclude` find columns: "llm" = by meaning, asking Claude when a name is not
    # an exact column name ("pay" -> "salary"); "exact" = exact column names only, no LLM call.
    field_match: str = "llm"
    respect_robots: bool = True
    force_browser: bool = False
    regenerate_schema: bool = False

    def to_json(self) -> dict[str, Any]:
        return asdict(self)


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
    ) -> None:
        self.db, self.job_id, self.opts = db, job_id, opts
        self.limit = opts.max_records
        self.seen: set[str] = set()
        self.total = 0
        self._match = match_fields if opts.field_match == "llm" else None
        self._log = log
        self._columns: set[str] = set()
        self._mapping: dict[str, list[str]] = {}      # what Claude matched so far (kept if a later call fails)
        self._include, self._exclude = opts.fields, opts.exclude

    def _resolve_fields(self, rows: list[dict[str, Any]]) -> None:
        """Smart mode: map the requested names onto the columns, again only when new columns appear.

        Names that already are column names are kept as they are; Claude is asked only about the rest.
        """
        wanted = [*(self.opts.fields or []), *self.opts.exclude]
        columns = {k for row in rows for k in row}
        if self._match is None or not wanted or columns <= self._columns:
            return
        self._columns |= columns
        unknown = [name for name in dict.fromkeys(wanted) if name not in self._columns]
        new = self._match(unknown, sorted(self._columns)) if unknown else {}
        if new:
            found = ", ".join(f"{n} -> {'/'.join(cols) or '(none)'}" for n, cols in new.items())
            self._log(f"Matched field names with Claude: {found}.")
        for name, cols in new.items():
            self._mapping[name] = list(dict.fromkeys([*self._mapping.get(name, []), *cols]))

        def expand(names: list[str]) -> list[str]:
            out: list[str] = []
            for name in names:
                for col in [name] if name in self._columns else self._mapping.get(name, []):
                    if col not in out:
                        out.append(col)
            return out

        # Nothing matched at all: keep the names as typed, so the result is the same as exact mode.
        self._include = (expand(self.opts.fields) or self.opts.fields) if self.opts.fields else None
        self._exclude = expand(self.opts.exclude)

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
