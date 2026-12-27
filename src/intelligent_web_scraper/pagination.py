"""Find the next page of a listing without knowing the site in advance.

Signals, strongest first:
1. the schema's own "next page" selector,
2. <link rel=next> / <a rel=next>,
3. a link labelled "Next", "Następna", "Dalej", "›", ... (disabled ones are ignored),
4. numbered page links (1 2 3 ...): the URL pattern is learned from them (?page=2, ?pn=2, /page/2),
5. the page number in the current address, counted up (/page,2 -> /page,3), for pages that name no
   next page themselves (e.g. their pager is buttons without addresses),
6. on page 1, as a last resort, the usual query parameters are tried one by one ("guessing").

A "Show more" / "Pokaż więcej ofert" control that is a real link (<a href="/jobs/page,2">) is a
next-page link too (signal 3b). Sites that serve crawlers plain pre-rendered HTML have no JavaScript
to run a button, only that link.

Whether a guess or a detected pattern really leads somewhere is decided by the caller: a page
that adds no new items ends the crawl.
"""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qsl, urlencode, urljoin, urlparse, urlunparse

from lxml import html as lxml_html
from lxml.cssselect import CSSSelector

SYMBOL_NEXT = {"›", "»", "→", ">", ">>", "»»", "⟩", "❯", "▶", "►", "next >", "next »", "next ›"}
WORD_NEXT = re.compile(
    r"^(next( page)?|następn\w+( strona)?|dalej|weiter|nächste( seite)?|suivante?|siguiente|volgende|avanti)$",
    re.IGNORECASE,
)
LABEL_NEXT = re.compile(r"\b(next|następn\w*|dalej|nächste|suivant\w*|siguiente)\b", re.IGNORECASE)
LABEL_PAGE_NUMBER = re.compile(r"(?:page|strona|seite|str\.?)\s*(\d+)", re.IGNORECASE)
GUESS_PARAMS = ("page", "pn", "p", "pageNumber", "strona")
# A link that continues a list names a page / offset / cursor somewhere in its address
# (?page=2, /page,2, /strona/2, ?offset=50, ?after=abc ...). Links to other things don't.
PAGING_HINT = re.compile(
    r"(?:^|[/?&,;=_.-])(?:page|pages|pagina|pg|pn|p|strona|str|seite|offset|start|skip|from|cursor|after|more|wiecej|limit)"
    r"(?:$|[/?&,;=_.\d-])",
    re.IGNORECASE,
)
# Same phrases the browser script looks for (keep in sync with PROGRESSIVE_JS in fetch.py).
LOAD_MORE = re.compile(
    r"(show|load|see|view|display)\s+(more|next|all)|more\s+(jobs|offers|results|items|products|listings)"
    r"|expand(\s+(all|list|results|offers))?\s*$|pokaż\s+(więcej|kolejne|następne|wszystkie)"
    r"|zobacz\s+(więcej|kolejne|wszystkie)|wyświetl\s+więcej|wczytaj\s+więcej"
    r"|załaduj\s+(więcej|kolejne)|więcej\s+(ofert|wynik)|rozwiń(\s+(listę|wyniki|więcej|ofert\w*))?\s*$"
    r"|mehr\s+(anzeigen|laden)|weitere\s+(laden|anzeigen)|afficher\s+plus|voir\s+plus|cargar\s+más"
    r"|ver\s+más|mostrar\s+más",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class PageStyle:
    """How page numbers appear in URLs."""

    kind: str          # "query" (?name=N) or "path" (/prefix/N/)
    name: str          # query parameter, or path prefix ending in "/" for kind="path"
    suffix: str = ""   # path style only: trailing "/" or ""


@dataclass
class Candidate:
    url: str
    how: str
    style: PageStyle | None = None
    guess: bool = False        # derived by us, not named by the page (worth less effort when it fails)


def _host(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    return host.removeprefix("www.")


def _no_fragment(url: str) -> str:
    return urlunparse(urlparse(url)._replace(fragment=""))


def _norm_path(path: str) -> str:
    return path.rstrip("/") or "/"


def is_next_label(text: str) -> bool:
    t = " ".join(text.split()).lower()
    if not t:
        return False
    if t in SYMBOL_NEXT:
        return True
    core = re.sub(r"^[^\w]+|[^\w]+$", "", t)
    return bool(WORD_NEXT.match(core))


def _usable(el, base_url: str) -> str | None:
    """Absolute http(s) URL of an anchor on the same site, or None."""
    href = (el.get("href") or "").strip()
    if not href or href.startswith(("#", "javascript:", "mailto:", "tel:")):
        return None
    url = _no_fragment(urljoin(base_url, href))
    if urlparse(url).scheme not in ("http", "https") or _host(url) != _host(base_url):
        return None
    return url


def _disabled(el) -> bool:
    if el.get("aria-disabled") == "true" or el.get("disabled") is not None:
        return True
    for node in (el, el.getparent()):
        if node is not None and "disabled" in (node.get("class") or "").lower():
            return True
    return False


def _has_load_more_doc(doc) -> bool:
    for el in doc.xpath("//button | //*[@role='button'] | //input[@type='button' or @type='submit'] | //a"):
        text = " ".join((el.text_content() or el.get("value") or el.get("aria-label") or "").split())
        if not text or len(text) > 60 or not LOAD_MORE.search(text):
            continue
        if el.tag == "a" and (el.get("href") or "#") not in ("#",) and not (el.get("href") or "").strip().lower().startswith("javascript:"):
            continue
        return True
    return False


def has_load_more(page_html: str) -> bool:
    """Does the page have a 'show more' style button (one that doesn't navigate away)?"""
    try:
        doc = lxml_html.fromstring(page_html)
    except Exception:  # noqa: BLE001
        return False
    return _has_load_more_doc(doc)


def _continues_list(url: str, here: str) -> bool:
    """Does `url` look like the next chunk of the list at `here` (not some unrelated page)?"""
    a, b = urlparse(url), urlparse(here)
    if _norm_path(a.path) == _norm_path(b.path):
        return True                                   # only the query differs: ?page=2, ?limit=100
    return bool(PAGING_HINT.search(a.path + "?" + a.query))


def load_more_link(doc, base_url: str) -> str | None:
    """A "Show more" style control that is an ordinary link to the next chunk of the list."""
    here = _no_fragment(base_url)
    for el in doc.iter("a"):
        if _disabled(el):
            continue
        text = " ".join((el.text_content() or el.get("aria-label") or el.get("title") or "").split())
        if not text or len(text) > 60 or not LOAD_MORE.search(text):
            continue
        url = _usable(el, base_url)
        if url and url != here and _continues_list(url, here):
            return url
    return None


_PAGE_KEYS = re.compile(r"^(page|pagenumber|pagina|pg|pn|p|strona|str|seite|pageno|page_no)$", re.IGNORECASE)
_PATH_NUMBER = re.compile(r"((?:page|pages|pagina|pg|pn|p|strona|str|seite)[/,=_.-]?)(\d+)(?=$|[/?&,;])", re.IGNORECASE)


def bump_page_number(url: str, current: int) -> str | None:
    """`url` is page `current` of a list: the same address one page further, or None.

    /jobs/s/page,2 -> /jobs/s/page,3    ?page=2 -> ?page=3    /strona/2/ -> /strona/3/
    Used when a page names no "next" link itself but the address of the page before it showed the pattern.
    """
    parsed = urlparse(url)
    pairs = parse_qsl(parsed.query, keep_blank_values=True)
    for i, (key, value) in enumerate(pairs):
        if _PAGE_KEYS.match(key) and value == str(current):
            pairs[i] = (key, str(current + 1))
            return urlunparse(parsed._replace(query=urlencode(pairs), fragment=""))
    hits = [m for m in _PATH_NUMBER.finditer(parsed.path) if int(m.group(2)) == current]
    if hits:
        m = hits[-1]
        path = parsed.path[: m.start(2)] + str(current + 1) + parsed.path[m.end(2):]
        return urlunparse(parsed._replace(path=path, fragment=""))
    return None


def says_last_page(doc) -> bool:
    """A disabled "Next" control: the page itself says the list ends here."""
    for el in doc.xpath("//a | //button | //li | //span"):
        text = " ".join(el.text_content().split())
        label = f"{el.get('aria-label') or ''} {el.get('title') or ''}".strip()
        if (is_next_label(text) or (label and LABEL_NEXT.search(label) and len(text) < 20)) and _disabled(el):
            return True
    return False


def _has_pager_controls_doc(doc) -> bool:
    numbers: dict[Any, set[int]] = {}
    for el in doc.iter("button", "li", "span", "a", "div"):
        if len(el) > 1:
            continue
        text = " ".join(el.text_content().split())
        if not text.isdigit() or not 1 <= int(text) <= 9999:
            continue
        if el.tag == "a" and _usable(el, "http://page.invalid/"):
            continue                               # a real link: the paginator follows those itself
        box = el.getparent()
        if box is not None and box.tag == "li":   # <ul><li><button>2</button></li>…
            box = box.getparent()
        if box is not None:
            numbers.setdefault(box, set()).add(int(text))
    return any(len(found) >= 3 and min(found) <= 2 for found in numbers.values())


def has_pager_controls(page_html: str) -> bool:
    """Numbered page controls (1 2 3 ...) that are not plain links: only a browser can use them."""
    try:
        doc = lxml_html.fromstring(page_html)
    except Exception:  # noqa: BLE001
        return False
    return _has_pager_controls_doc(doc)


def looks_unfinished(page_html: str) -> bool:
    """Does the page show a "show more" button or a pager that only the browser can use?"""
    try:
        doc = lxml_html.fromstring(page_html)
    except Exception:  # noqa: BLE001
        return False
    return _has_load_more_doc(doc) or _has_pager_controls_doc(doc)


def explicit_next(doc, base_url: str, schema: dict | None) -> str | None:
    """A 'next page' link that the page itself declares."""
    here = _no_fragment(base_url)
    candidates: list[str] = []
    if schema and schema.get("next_page"):
        try:
            for el in CSSSelector(schema["next_page"]["selector"])(doc):
                if not _disabled(el):
                    candidates.append(_usable_attr(el, schema["next_page"]["attr"], base_url))
        except Exception:  # noqa: BLE001, S110 - a bad cached selector must not crash a job
            pass
    for el in doc.xpath("//a[@rel] | //link[@rel]"):
        if "next" in (el.get("rel") or "").lower().split() and not _disabled(el):
            candidates.append(_usable(el, base_url))
    for el in doc.iter("a"):
        if _disabled(el):
            continue
        text = " ".join(el.text_content().split())
        label = f"{el.get('aria-label') or ''} {el.get('title') or ''}".strip()
        if is_next_label(text) or (label and LABEL_NEXT.search(label) and len(text) < 20):
            candidates.append(_usable(el, base_url))
    for url in candidates:
        if url and url != here:
            return url
    return None


def _usable_attr(el, attr: str, base_url: str) -> str | None:
    value = (el.get(attr) or "").strip()
    if not value or value.lower().startswith(("#", "javascript:", "data:", "mailto:", "tel:")):
        return None
    url = _no_fragment(urljoin(base_url, value))
    if urlparse(url).scheme not in ("http", "https") or _host(url) != _host(base_url):
        return None
    return url


def detect_style(doc, url: str) -> PageStyle | None:
    """Learn the URL pattern from numbered page links (1 2 3 ... N)."""
    cur = urlparse(url)
    cur_path = _norm_path(cur.path)
    cur_base = _norm_path(re.sub(r"/\d+/?$", "", cur.path) or "/")
    query_votes: Counter[str] = Counter()
    path_votes: Counter[tuple[str, str]] = Counter()
    for a in doc.iter("a"):
        abs_url = _usable(a, url)
        if not abs_url:
            continue
        text = " ".join(a.text_content().split())
        number: int | None = int(text) if text.isdigit() else None
        if number is None:
            m = LABEL_PAGE_NUMBER.search(a.get("aria-label") or "")
            number = int(m.group(1)) if m else None
        if number is None or not 1 <= number <= 100_000:
            continue
        link = urlparse(abs_url)
        if _norm_path(link.path) == cur_path:
            for key, value in parse_qsl(link.query, keep_blank_values=True):
                if value == str(number):
                    query_votes[key] += 1
        m = re.match(r"^(.*?)(\d+)(/?)$", link.path)
        if m and int(m.group(2)) == number and m.group(1):
            base = _norm_path(m.group(1))
            if base == cur_base or base.startswith(cur_base.rstrip("/") + "/"):
                path_votes[(m.group(1), m.group(3))] += 1
    best_query = query_votes.most_common(1)
    best_path = path_votes.most_common(1)
    if best_query and (not best_path or best_query[0][1] >= best_path[0][1]):
        return PageStyle("query", best_query[0][0])
    if best_path:
        (prefix, suffix), _ = best_path[0]
        return PageStyle("path", prefix, suffix)
    return None


def current_number(style: PageStyle, url: str) -> int:
    parsed = urlparse(url)
    if style.kind == "query":
        for key, value in parse_qsl(parsed.query, keep_blank_values=True):
            if key == style.name and value.isdigit():
                return int(value)
        return 1
    m = re.match(re.escape(style.name) + r"(\d+)" + re.escape(style.suffix) + r"$", parsed.path)
    return int(m.group(1)) if m else 1


def apply_style(style: PageStyle, url: str, number: int) -> str:
    parsed = urlparse(url)
    if style.kind == "query":
        pairs = [(k, v) for k, v in parse_qsl(parsed.query, keep_blank_values=True) if k != style.name]
        pairs.append((style.name, str(number)))
        return urlunparse(parsed._replace(query=urlencode(pairs), fragment=""))
    return urlunparse(parsed._replace(path=f"{style.name}{number}{style.suffix}", fragment=""))


class Paginator:
    """Stateful helper for one crawl: remembers the pattern once it has worked."""

    def __init__(self, schema: dict | None = None) -> None:
        self.schema = schema
        self.style: PageStyle | None = None
        self._guessing = True

    def candidates(self, page_html: str, url: str, page_number: int = 1) -> tuple[list[Candidate], bool]:
        """Possible next-page URLs, best first, and whether they are authoritative.

        `page_number` is the number of the page `url` shows (counted by the caller).

        Authoritative candidates come from the page itself (try only the first). Guesses are
        tried one after another until one yields new items.
        """
        try:
            doc = lxml_html.fromstring(page_html)
        except Exception:  # noqa: BLE001
            return [], True
        link = explicit_next(doc, url, self.schema)
        if link:
            return [Candidate(link, "next link")], True
        link = load_more_link(doc, url)
        if link:
            return [Candidate(link, "'show more' link")], True
        style = self.style or detect_style(doc, url)
        if style:
            nxt = apply_style(style, url, current_number(style, url) + 1)
            return [Candidate(nxt, f"numbered pages ({style.name.strip('/')})", style)], True
        counted = None if says_last_page(doc) else bump_page_number(url, page_number)
        if counted:
            return [Candidate(counted, "counting up the page number", guess=True)], True
        if self._guessing:
            present = {k for k, _ in parse_qsl(urlparse(url).query)}
            names = sorted(GUESS_PARAMS, key=lambda n: n not in present)  # stable: present first
            out = []
            for name in names:
                s = PageStyle("query", name)
                out.append(Candidate(apply_style(s, url, current_number(s, url) + 1), f"guessing ?{name}=", s, guess=True))
            return out, False
        return [], True

    def learn(self, candidate: Candidate) -> None:
        if candidate.style:
            self.style = candidate.style

    def give_up_guessing(self) -> None:
        self._guessing = False
