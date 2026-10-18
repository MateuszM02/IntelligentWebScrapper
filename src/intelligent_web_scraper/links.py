"""The address of each record's own page (the offer itself), kept in its "url" column.

Records without one get no "url" at all, so a list without links shows no empty column.
"""
from __future__ import annotations

import re
from typing import Any
from urllib.parse import urljoin

# Field names that hold the record's own address, best first. Only top-level names: nested ones
# such as "hiringOrganization.url" belong to something else (the company).
OFFER_LINK_KEYS = (
    "url", "link", "href", "offer_url", "job_url", "product_url", "detail_url", "details_url",
    "permalink", "canonical_url", "apply_url",
)
NOT_A_PAGE = ("javascript:", "#", "mailto:", "tel:", "data:")
_SCRIPTED = re.compile(r"""(?:location(?:\.href)?\s*=|location\.assign\(|window\.open\()\s*['"]([^'"]+)['"]""")


def _usable(raw: Any) -> str:
    text = raw.strip() if isinstance(raw, str) else ""
    return "" if not text or text.lower().startswith(NOT_A_PAGE) else text


def absolute(link: str, base_url: str) -> str:
    """Relative addresses are resolved against the page they came from (web pages only)."""
    return urljoin(base_url, link) if base_url.startswith(("http://", "https://")) else link


def offer_url(row: dict[str, Any], base_url: str = "") -> tuple[str, str | None]:
    """(the record's own address or "", the field it came from)."""
    by_lower = {k.lower(): k for k in row}
    for name in OFFER_LINK_KEYS:
        key = by_lower.get(name)
        if key is not None:
            link = _usable(row[key])
            if link:
                return absolute(link, base_url), key
    return "", None


def with_offer_url(row: dict[str, Any], base_url: str = "") -> dict[str, Any]:
    """The row with its address in "url" (moved there from e.g. "link"), or without "url" when it has none."""
    link, key = offer_url(row, base_url)
    if not link:
        return {k: v for k, v in row.items() if k != "url"}
    if key == "url":
        return {**row, "url": link}
    out = {k: v for k, v in row.items() if k != key}
    out["url"] = link
    return out


def item_link(item: Any, base_url: str) -> str:
    """A card's own link: the card itself when it is a link, else the first link or button in it that
    leads somewhere (href, data-href / data-url / data-link, or an onclick that changes the address)."""
    for el in [item, *item.xpath(".//*[@href or @data-href or @data-url or @data-link or @onclick]")]:
        for attr in ("href", "data-href", "data-url", "data-link"):
            link = _usable(el.get(attr))
            if link:
                return absolute(link, base_url)
        found = _SCRIPTED.search(el.get("onclick") or "")
        if found and _usable(found.group(1)):
            return absolute(found.group(1), base_url)
    return ""
