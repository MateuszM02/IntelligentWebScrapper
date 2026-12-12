"""Free structured data: schema.org JSON-LD and big JSON blobs embedded in the page.

When a page already carries its records as JSON (very common for job boards and
shops, for SEO), we read them directly: no LLM, no CSS selectors.
"""
from __future__ import annotations

import json
import re
from typing import Any

from lxml import html as lxml_html

from .links import add_links_from_cards

RECORD_TYPES = {
    "jobposting", "product", "event", "recipe", "realestatelisting", "vehicle",
    "course", "book", "movie", "softwareapplication", "apartment", "house",
}
USEFUL_KEYS = ("title", "name", "price", "salary", "company", "url", "link", "slug", "location")
# A page's main items carry a human-readable title; lists without one (filter / category maps) are not them.
TITLE_KEYS = ("title", "name", "position", "headline")
MIN_AVG_FIELDS = 3.0


def _loads_lenient(text: str) -> Any | None:
    text = text.strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    # Some sites leave trailing commas / control characters in JSON-LD.
    cleaned = re.sub(r"[\x00-\x1f]+", " ", text)
    cleaned = re.sub(r",\s*([}\]])", r"\1", cleaned)
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        return None


def _strip_html(value: str) -> str:
    if "<" not in value:
        return value.strip()
    try:
        return " ".join(lxml_html.fromstring(f"<div>{value}</div>").text_content().split())
    except Exception:  # noqa: BLE001 - malformed fragments just stay as-is
        return value.strip()


def flatten(obj: Any, prefix: str = "") -> dict[str, Any]:
    """Flatten nested JSON into one level: {'hiringOrganization.name': 'ACME'}."""
    out: dict[str, Any] = {}
    if isinstance(obj, dict):
        for key, value in obj.items():
            if key.startswith("@") or key == "__typename":      # JSON-LD / GraphQL bookkeeping, not data
                continue
            path = f"{prefix}.{key}" if prefix else key
            out.update(flatten(value, path))
    elif isinstance(obj, list):
        if all(not isinstance(v, (dict, list)) for v in obj):
            joined = ", ".join(str(v) for v in obj if v not in (None, ""))
            if joined:
                out[prefix] = joined
        elif len(obj) == 1:
            out.update(flatten(obj[0], prefix))
        else:
            for i, value in enumerate(obj[:10]):
                out.update(flatten(value, f"{prefix}[{i}]"))
    elif obj is not None and obj != "":
        out[prefix] = _strip_html(obj) if isinstance(obj, str) else obj
    return out


def _type_names(node: dict[str, Any]) -> set[str]:
    raw = node.get("@type")
    if isinstance(raw, str):
        return {raw.lower()}
    if isinstance(raw, list):
        return {str(t).lower() for t in raw}
    return set()


def _walk_jsonld(node: Any, records: list[dict[str, Any]]) -> None:
    if isinstance(node, list):
        for child in node:
            _walk_jsonld(child, records)
        return
    if not isinstance(node, dict):
        return
    types = _type_names(node)
    if types & RECORD_TYPES:
        records.append(node)
        return  # nested records (e.g. a Product's offers) are flattened with the parent
    if "itemlist" in types:
        for element in node.get("itemListElement", []) or []:
            item = element.get("item", element) if isinstance(element, dict) else element
            _walk_jsonld(item, records)
        return
    for key, value in node.items():
        if key in ("@graph", "mainEntity", "mainEntityOfPage") or isinstance(value, (list, dict)):
            _walk_jsonld(value, records)


def _quality_ok(rows: list[dict[str, Any]]) -> bool:
    if not rows:
        return False
    avg = sum(len(r) for r in rows) / len(rows)
    return avg >= MIN_AVG_FIELDS


def from_jsonld(doc: lxml_html.HtmlElement) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for script in doc.xpath("//script[@type='application/ld+json']"):
        data = _loads_lenient(script.text_content())
        if data is not None:
            _walk_jsonld(data, records)
    rows = [flatten(r) for r in records]
    return rows if _quality_ok(rows) else []


def _scalar_count(d: dict[str, Any]) -> int:
    return sum(1 for v in d.values() if v is not None and not isinstance(v, (dict, list)))


def _find_record_lists(node: Any, found: list[list[dict[str, Any]]], depth: int = 0) -> None:
    if depth > 12:
        return
    if isinstance(node, list):
        if len(node) >= 3 and all(isinstance(x, dict) for x in node):
            found.append(node)
        for child in node[:200]:
            _find_record_lists(child, found, depth + 1)
    elif isinstance(node, dict):
        for child in node.values():
            _find_record_lists(child, found, depth + 1)


def from_embedded_json(doc: lxml_html.HtmlElement) -> list[dict[str, Any]]:
    """Largest list of similar, record-looking dicts inside JSON <script> blobs."""
    blobs: list[Any] = []
    for script in doc.xpath(
        "//script[@id='__NEXT_DATA__' or @id='__NUXT_DATA__' or @type='application/json']"
    ):
        data = _loads_lenient(script.text_content())
        if data is not None:
            blobs.append(data)
    best: list[dict[str, Any]] = []
    best_score = 0.0
    for blob in blobs:
        lists: list[list[dict[str, Any]]] = []
        _find_record_lists(blob, lists)
        for candidate in lists:
            counts = [_scalar_count(d) for d in candidate]
            avg = sum(counts) / len(counts)
            keys_text = " ".join(k.lower() for d in candidate[:5] for k in d)
            if avg < 4 or not any(k in keys_text for k in TITLE_KEYS):
                continue
            score = len(candidate) * avg
            if score > best_score:
                best, best_score = candidate, score
    rows = [flatten(d) for d in best]
    return rows if _quality_ok(rows) else []


def extract_structured(page_html: str) -> tuple[list[dict[str, Any]], str]:
    """Return (rows, source). Source is '' when nothing usable was found."""
    try:
        doc = lxml_html.fromstring(page_html)
    except Exception:  # noqa: BLE001
        return [], ""
    hrefs = doc.xpath("//a/@href")
    rows = from_jsonld(doc)
    if rows:
        return add_links_from_cards(rows, hrefs), "json-ld"
    rows = from_embedded_json(doc)
    if rows:
        return add_links_from_cards(rows, hrefs), "embedded-json"
    return [], ""


def rows_from_captured(page_html: str, like: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """Records found in the JSON answers the browser pass copied into the page (`data-mm-json`).

    `like` = the rows read from the first page; captured lists must resemble them (same fields).
    The biggest group of look-alike lists wins; the rows come out de-duplicated, and those without a
    link get the address their cards (or the first page's linked rows) show they have.
    """
    try:
        doc = lxml_html.fromstring(page_html)
    except Exception:  # noqa: BLE001
        return []
    wanted = set().union(*(set(r) for r in (like or [])[:20])) if like else set()
    groups: dict[frozenset[str], list[dict[str, Any]]] = {}
    for script in doc.xpath("//script[@data-mm-json]"):
        data = _loads_lenient(script.text_content())
        if data is None:
            continue
        lists: list[list[dict[str, Any]]] = []
        _find_record_lists(data, lists)
        for candidate in lists:
            rows = [flatten(d) for d in candidate]
            if not _quality_ok(rows):
                continue
            keys = frozenset().union(*(set(r) for r in rows[:20]))
            if wanted:
                if len(keys & wanted) / max(1, len(keys | wanted)) < 0.4:
                    continue
            elif not any(k in " ".join(x.lower() for x in keys) for k in USEFUL_KEYS):
                continue
            groups.setdefault(frozenset(sorted(keys)[:12]), []).extend(rows)
    if not groups:
        return []
    best = max(groups.values(), key=len)
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for row in best:
        marker = json.dumps(row, sort_keys=True, default=str)
        if marker not in seen:
            seen.add(marker)
            out.append(row)
    return add_links_from_cards(out, doc.xpath("//a/@href"), like or [])
