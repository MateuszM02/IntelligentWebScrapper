"""Extraction schemas: validate, apply with CSS selectors, find the next page.

A schema is plain JSON, so it can be cached per site and (later) synced between devices:

    {
      "item_selector": "div.job-card",
      "fields": [
        {"name": "title", "selector": "h2 a", "type": "text"},
        {"name": "url", "selector": "h2 a", "type": "attr", "attr": "href"}
      ],
      "next_page": {"selector": "a.next", "attr": "href"}      # or null
    }
"""
from __future__ import annotations

import re
from typing import Any
from urllib.parse import urljoin, urlparse

from cssselect import SelectorSyntaxError
from lxml import html as lxml_html
from lxml.cssselect import CSSSelector

URL_ATTRS = {"href", "src", "data-href", "data-src", "srcset"}
NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,40}$")


class SchemaError(ValueError):
    """The schema is malformed or can't be compiled."""


def _compile(selector: str, what: str) -> CSSSelector:
    try:
        return CSSSelector(selector)
    except (SelectorSyntaxError, SyntaxError, ValueError) as exc:
        raise SchemaError(f"{what}: invalid CSS selector {selector!r} ({exc})") from exc


def normalize_schema(raw: Any) -> dict[str, Any]:
    """Validate shape and return a cleaned copy. Raises SchemaError."""
    if not isinstance(raw, dict):
        raise SchemaError("schema must be a JSON object")
    item_selector = raw.get("item_selector")
    if not isinstance(item_selector, str) or not item_selector.strip():
        raise SchemaError("item_selector is required")
    _compile(item_selector, "item_selector")

    fields_in = raw.get("fields")
    if not isinstance(fields_in, list) or not fields_in:
        raise SchemaError("fields must be a non-empty list")
    fields: list[dict[str, Any]] = []
    seen: set[str] = set()
    for f in fields_in:
        if not isinstance(f, dict):
            raise SchemaError("each field must be an object")
        name = str(f.get("name", "")).strip().lower()
        name = re.sub(r"[^a-z0-9_]+", "_", name).strip("_")
        if not NAME_RE.match(name):
            raise SchemaError(f"bad field name {f.get('name')!r}")
        if name in seen:
            continue
        seen.add(name)
        selector = str(f.get("selector", "") or "").strip()
        if selector not in ("", "."):
            _compile(selector, f"field {name}")
        ftype = f.get("type", "text")
        if ftype not in ("text", "attr"):
            raise SchemaError(f"field {name}: type must be 'text' or 'attr'")
        entry: dict[str, Any] = {
            "name": name,
            "selector": selector,
            "type": ftype,
            "multiple": bool(f.get("multiple", False)),
        }
        if ftype == "attr":
            attr = str(f.get("attr", "")).strip()
            if not attr:
                raise SchemaError(f"field {name}: attr is required for type 'attr'")
            entry["attr"] = attr
        fields.append(entry)

    next_page = raw.get("next_page")
    clean_next = None
    if isinstance(next_page, dict) and next_page.get("selector"):
        _compile(str(next_page["selector"]), "next_page")
        clean_next = {"selector": str(next_page["selector"]), "attr": str(next_page.get("attr") or "href")}
    return {"item_selector": item_selector.strip(), "fields": fields, "next_page": clean_next}


def _clean_text(el: Any) -> str:
    return " ".join(el.text_content().split())


def _value(el: Any, field: dict[str, Any], base_url: str) -> str:
    if field["type"] == "text":
        return _clean_text(el)
    attr = field["attr"]
    raw = (el.get(attr) or "").strip()
    if attr in URL_ATTRS and raw and not raw.startswith(("javascript:", "#", "data:")):
        if attr == "srcset":
            raw = raw.split(",")[0].strip().split(" ")[0]
        return urljoin(base_url, raw)
    return raw


def apply_schema(page_html: str, schema: dict[str, Any], base_url: str) -> list[dict[str, Any]]:
    """Extract one row per matched item. Rows with no values at all are dropped."""
    doc = lxml_html.fromstring(page_html)
    items = CSSSelector(schema["item_selector"])(doc)
    compiled = {
        f["name"]: (None if f["selector"] in ("", ".") else CSSSelector(f["selector"]))
        for f in schema["fields"]
    }
    rows: list[dict[str, Any]] = []
    for item in items:
        row: dict[str, Any] = {}
        for field in schema["fields"]:
            sel = compiled[field["name"]]
            matches = [item] if sel is None else sel(item)
            if not matches:
                row[field["name"]] = ""
                continue
            if field["multiple"]:
                values = [v for v in (_value(m, field, base_url) for m in matches) if v]
                row[field["name"]] = " | ".join(dict.fromkeys(values))
            else:
                row[field["name"]] = _value(matches[0], field, base_url)
        if any(row.values()):
            rows.append(row)
    return rows


def next_page_url(page_html: str, schema: dict[str, Any] | None, base_url: str) -> str | None:
    """Absolute URL of the next results page, or None."""
    doc = lxml_html.fromstring(page_html)
    candidates: list[tuple[str, str]] = []
    if schema and schema.get("next_page"):
        candidates.append((schema["next_page"]["selector"], schema["next_page"]["attr"]))
    candidates += [("a[rel~=next]", "href"), ("link[rel~=next]", "href")]
    for selector, attr in candidates:
        try:
            matches = CSSSelector(selector)(doc)
        except Exception:  # noqa: BLE001 - a bad selector from the cache must not crash a job
            continue
        for el in matches:
            href = (el.get(attr) or "").strip()
            if href and not href.startswith(("#", "javascript:")):
                url = urljoin(base_url, href)
                if urlparse(url).scheme in ("http", "https") and url != base_url:
                    return url
    return None


def quality(rows: list[dict[str, Any]], schema: dict[str, Any]) -> dict[str, Any]:
    """How good is this extraction? Used to decide whether to trust a cached schema."""
    names = [f["name"] for f in schema["fields"]]
    if not rows or not names:
        return {"count": len(rows), "fill_rate": 0.0, "filled_fields": 0, "ok": False}
    filled = {n for n in names if any(r.get(n) for r in rows)}
    fill = sum(1 for r in rows for n in names if r.get(n)) / (len(rows) * len(names))
    ok = len(filled) >= min(2, len(names)) and fill >= 0.4
    return {"count": len(rows), "fill_rate": round(fill, 2), "filled_fields": len(filled), "ok": ok}
