"""What a job asks for (ScrapeOptions) and where its records go (Collector)."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from .db import Database

URL_FIELDS = ("url", "link", "apply_url", "href")
MAX_RECORDS = 10_000          # upper bound for the record limit (UI / API)


@dataclass
class ScrapeOptions:
    url: str                                # web address, file path, file:// URL or folder
    max_records: int                        # required: the crawl stops here
    max_pages: int | None = None            # optional extra limit (None = no page limit)
    fields: list[str] | None = None         # include only these (None = all fields)
    exclude: list[str] = field(default_factory=list)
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

    def __init__(self, db: Database, job_id: str, opts: ScrapeOptions) -> None:
        self.db, self.job_id, self.opts = db, job_id, opts
        self.limit = opts.max_records
        self.seen: set[str] = set()
        self.total = 0

    @property
    def full(self) -> bool:
        return self.total >= self.limit

    @property
    def room(self) -> int:
        return max(0, self.limit - self.total)

    def add(self, rows: list[dict[str, Any]], extra: dict[str, Any] | None = None) -> int:
        """Store the rows not seen before (up to the limit); returns how many were new."""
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
        """Start over with these rows (a grown page that lists everything, read a better way)."""
        self.db.clear_items(self.job_id)
        self.seen.clear()
        self.total = 0
        return self.add(rows)
