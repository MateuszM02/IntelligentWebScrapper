"""The address of each record's own page (the offer itself), kept in its "url" column.

Records without one get no "url" at all, so a list without links shows no empty column.
"""
from __future__ import annotations

import re
from collections import Counter
from typing import Any
from urllib.parse import quote, unquote, urldefrag, urljoin

from lxml import html as lxml_html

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


# ------------------------------------------------------------- records that carry no link of their own
# Structured records often hold only the offer's id or slug (bulldogjob.pl: "id": "258861-senior-...-pwc"),
# while the page's cards link to it (/companies/jobs/258861-senior-...-pwc). The pattern those links share
# (/companies/jobs/{id}) gives every record its address, also the ones whose card is not in the HTML.
MIN_KEY_VALUE = 4          # shorter values ("12") also turn up in pager links (?page=12)
_PLACEHOLDER = re.compile(r"\{([^{}]+)\}")
_BOUNDARY = r"/\-_.,=?&#"


def _key_fields(rows: list[dict[str, Any]]) -> list[str]:
    """Top-level fields that tell the records apart (ids, slugs): every record has its own value."""
    fields = []
    for name in {k for r in rows for k in r if "." not in k and "[" not in k}:
        values = [r[name] for r in rows if name in r]
        texts = [str(v) for v in values if isinstance(v, (str, int)) and not isinstance(v, bool)]
        if len(texts) >= 2 and len(texts) == len(values) and len(set(texts)) == len(texts) \
                and all(len(t) >= MIN_KEY_VALUE for t in texts):
            fields.append(name)
    return sorted(fields)


def _pattern(row: dict[str, Any], link: str, fields: list[str]) -> str | None:
    """The link with this record's id / slug values replaced by {field}, or None when none of them is in it."""
    text, found = unquote(link), False
    for name in sorted((f for f in fields if f in row), key=lambda f: (-len(str(row[f])), f)):
        value = re.escape(str(row[name]))
        text, n = re.subn(rf"(?<![^{_BOUNDARY}]){value}(?![^{_BOUNDARY}])", "{" + name + "}", text)
        found = found or n > 0
    return text if found else None


def learn_link_pattern(
    rows: list[dict[str, Any]], hrefs: list[str], linked: list[dict[str, Any]] = ()
) -> str | None:
    """The address pattern the records' links share, e.g. "/companies/jobs/{id}", or None.

    Examples are the page's links (`hrefs`) that contain a record's id / slug, and records that already
    have a link (`linked`). The pattern must be backed by at least 2 examples and most of them.
    """
    fields = _key_fields(rows)
    if not fields:
        return None
    hrefs = list(dict.fromkeys(h for h in (_usable(h) for h in hrefs) if h))
    unquoted = [(h, unquote(h)) for h in hrefs]
    patterns: list[str] = []
    for row in linked:
        link = offer_url(row)[0]
        pattern = _pattern(row, link, fields) if link else None
        if pattern:
            patterns.append(pattern)
    for row in rows[:40]:
        if offer_url(row)[0]:
            continue
        # The card holding one of this record's values as a whole part ("...-1" is not in "...-10"),
        # longest value first: a title as long as the slug must not hide the slug.
        for name in sorted((f for f in fields if f in row), key=lambda f: (-len(str(row[f])), f)):
            needle = str(row[name])
            found = (_pattern(row, h, fields) for h, uh in unquoted if needle in uh)
            pattern = next((p for p in found if p and "{" + name + "}" in p), None)
            if pattern:
                patterns.append(pattern)
                break
    if not patterns:
        return None
    best, count = Counter(patterns).most_common(1)[0]
    return best if count >= 2 and count * 2 >= len(patterns) else None


def fill_from_pattern(rows: list[dict[str, Any]], pattern: str | None) -> list[dict[str, Any]]:
    """Rows without a link get the pattern's address (only when they have every field it needs)."""
    if not pattern:
        return rows
    names = _PLACEHOLDER.findall(pattern)
    out = []
    for row in rows:
        if not offer_url(row)[0] and all(row.get(n) not in (None, "") for n in names):
            link = _PLACEHOLDER.sub(lambda m, r=row: quote(str(r[m.group(1)]), safe="-_.~!$&'()*+,;=:@"), pattern)
            row = {"url": link, **{k: v for k, v in row.items() if k != "url"}}
        out.append(row)
    return out


_SLUG = "_link_slug"


def _slug_link_key(row: dict[str, Any]) -> str | None:
    """The field whose link is only a slug ("senior-dev-acme": no path, no address), if any."""
    key = offer_url(row)[1]
    return key if key and not any(c in str(row[key]) for c in "/:?#.") else None


def add_links_from_cards(
    rows: list[dict[str, Any]], hrefs: list[str], linked: list[dict[str, Any]] = ()
) -> list[dict[str, Any]]:
    """`rows`, those without a link given the address their cards (or `linked` records) show they have.

    A link that is only a slug counts as none: nofluffjobs.com's records say "url": "senior-dev-acme" while
    the offer lives at /pl/job/senior-dev-acme (next to the list page, /pl/senior-dev-acme, is a search).
    It stays as it was when the cards show no pattern.
    """
    keys = [_slug_link_key(r) for r in rows]
    parked = [r if k is None else {**{n: v for n, v in r.items() if n != k}, _SLUG: r[k]} for r, k in zip(rows, keys)]
    if all(offer_url(r)[0] for r in parked):
        return rows
    filled = fill_from_pattern(parked, learn_link_pattern(parked, hrefs, linked))
    return [
        new if k is None else {n: v for n, v in new.items() if n != _SLUG} if offer_url(new)[0] else old
        for old, new, k in zip(rows, filled, keys)
    ]


# ------------------------------------------------------------- every link of a page (`links` command)
def page_links(page_html: str, base_url: str, limit: int = 2000) -> list[dict[str, str]]:
    """The page's links that lead to another page: [{"url": absolute address, "text": what it says}].

    Each address once (without its #fragment), with the first text found for it: the link's words, or
    its aria-label / title / image alt when it has none.
    """
    try:
        doc = lxml_html.fromstring(page_html)
    except Exception:  # noqa: BLE001 - not HTML at all
        return []
    found: dict[str, str] = {}
    for a in doc.xpath("//a[@href]"):
        href = _usable(a.get("href"))
        if not href:
            continue
        url = urldefrag(absolute(href, base_url))[0]
        if not url.startswith(("http://", "https://")):
            continue
        text = " ".join(a.text_content().split()) or a.get("aria-label") or a.get("title") or \
            next((img.get("alt") for img in a.xpath(".//img[@alt]")), "") or ""
        if url not in found or (not found[url] and text):
            found[url] = text.strip()[:150]
        if len(found) >= limit:
            break
    return [{"url": url, "text": text} for url, text in found.items()]
