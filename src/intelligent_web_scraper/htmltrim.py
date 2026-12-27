"""Shrink a page's HTML so the AI can read its structure cheaply.

Scripts, styles and most attributes are dropped, long text is clipped, and runs of
repeated siblings (the job cards / product tiles) are cut to a few examples.
"""
from __future__ import annotations

import re
from collections import OrderedDict

from lxml import etree
from lxml import html as lxml_html

KEEP_ATTRS = {
    "id", "class", "href", "src", "itemprop", "itemtype", "itemscope", "datetime",
    "content", "data-testid", "data-test", "data-qa", "data-id", "role", "rel", "aria-label",
}
DROP_TAGS = {
    "script", "style", "svg", "noscript", "iframe", "link", "meta", "template", "path", "head",
    "canvas", "audio", "video", "source", "track",
}
MAX_TEXT = 160
KEEP_REPEATS = 3
REPEAT_THRESHOLD = 5


def _clip(text: str | None) -> str | None:
    if not text:
        return text
    text = re.sub(r"\s+", " ", text)
    return text if len(text) <= MAX_TEXT else text[:MAX_TEXT] + "…"


def _signature(el: etree._Element) -> tuple[str, str]:
    return (el.tag if isinstance(el.tag, str) else "?", (el.get("class") or "").strip())


def _collapse_repeats(el: etree._Element) -> None:
    groups: OrderedDict[tuple[str, str], list[etree._Element]] = OrderedDict()
    for child in el:
        if isinstance(child.tag, str):
            groups.setdefault(_signature(child), []).append(child)
    for members in groups.values():
        if len(members) >= REPEAT_THRESHOLD:
            for extra in members[KEEP_REPEATS:]:
                el.remove(extra)
            note = etree.Comment(f" {len(members) - KEEP_REPEATS} more identical siblings omitted ")
            members[KEEP_REPEATS - 1].addnext(note)
    for child in el:
        if isinstance(child.tag, str):
            _collapse_repeats(child)


def trim_html(raw_html: str, max_chars: int = 60_000) -> str:
    """Return a compact HTML string describing the page's structure."""
    if not raw_html.strip():
        return ""
    try:
        root = lxml_html.fromstring(raw_html)
    except (etree.ParserError, ValueError):
        return raw_html[:max_chars]

    for bad in list(root.iter(*DROP_TAGS)):
        parent = bad.getparent()
        if parent is not None:
            parent.remove(bad)
    for comment in list(root.iter(etree.Comment)):
        parent = comment.getparent()
        if parent is not None:
            parent.remove(comment)

    for el in root.iter():
        if not isinstance(el.tag, str):
            continue
        for attr in list(el.attrib):
            if attr not in KEEP_ATTRS:
                del el.attrib[attr]
            elif attr in ("href", "src"):
                value = el.attrib[attr].strip()
                if not value or value.lower().startswith(("data:", "javascript:")):
                    del el.attrib[attr]
                else:
                    el.attrib[attr] = value if len(value) <= 120 else value[:120] + "…"
            elif attr == "class":
                compact_cls = " ".join(el.attrib[attr].split()[:6])
                if compact_cls:
                    el.attrib[attr] = compact_cls
                else:
                    del el.attrib[attr]
            elif not el.attrib[attr].strip():
                del el.attrib[attr]
        el.text = _clip(el.text)
        el.tail = _clip(el.tail)

    _collapse_repeats(root)
    out = etree.tostring(root, encoding="unicode", method="html")
    out = re.sub(r"\s+", " ", out)
    out = re.sub(r">\s+<", "><", out)
    return out[:max_chars]
