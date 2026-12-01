"""Shared fixtures: a local test website and a fake `claude` CLI (no network, no LLM)."""
from __future__ import annotations

import json
import os
import stat
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

import fake_show_more_sites

GOOD_SCHEMA = {
    "item_selector": "div.job",
    "fields": [
        {"name": "title", "selector": "h2 a", "type": "text"},
        {"name": "url", "selector": "h2 a", "type": "attr", "attr": "href"},
        {"name": "company", "selector": ".company", "type": "text"},
        {"name": "location", "selector": ".loc", "type": "text"},
        {"name": "salary", "selector": ".salary", "type": "text"},
    ],
    "next_page": {"selector": "a.next", "attr": "href"},
}
BAD_SCHEMA = {
    "item_selector": "div.nothing-here",
    "fields": [{"name": "title", "selector": "h2", "type": "text"}],
    "next_page": None,
}


def card_html(category: str, n: int) -> str:
    return (
        f'<div class="job"><h2><a href="/{category}/offer-{n}">Python Developer {n}</a></h2>'
        f'<span class="company">Company {n}</span><span class="loc">Wrocław</span>'
        f'<span class="salary">{10000 + n * 100} PLN</span></div>'
    )


FILLER = "<p>" + ("Lorem ipsum dolor sit amet. " * 40) + "</p>"


def paged_html(category: str, page: int, param: str, nav: str, pages: int = 3, per_page: int = 4) -> str:
    """A listing whose pagination is only visible as numbered links / a text link / nothing."""
    count = per_page if page <= pages else 0
    cards = "".join(card_html(category, (page - 1) * per_page + i + 1) for i in range(count))
    if nav == "numeric":
        links = "".join(f'<a href="/{category}?{param}={i}">{i}</a>' for i in range(1, pages + 1))
        nav_html = f'<nav class="pager">{links}</nav>'
    elif nav == "text":
        cls = "nav-link" if page < pages else "nav-link disabled"
        extra = "" if page < pages else ' aria-disabled="true"'
        nav_html = f'<a class="{cls}"{extra} href="/{category}?{param}={page + 1}">Następna ›</a>'
    else:
        nav_html = ""
    return (
        f"<html><head><title>{category} p{page}</title></head><body>{FILLER}"
        f"<main>{cards}</main>{nav_html}</body></html>"
    )


def ld_paged_html(page: int, pages: int = 3, per_page: int = 4) -> str:
    """Records only as JSON-LD (like many job boards); pages reachable only via numbered links."""
    count = per_page if page <= pages else 0
    jobs = [
        {
            "@type": "JobPosting",
            "title": f"LD Job {(page - 1) * per_page + i + 1}",
            "hiringOrganization": {"@type": "Organization", "name": "ACME"},
            "jobLocation": {"@type": "Place", "address": {"addressLocality": "Poznań"}},
            "url": f"http://example.test/ld/{(page - 1) * per_page + i + 1}",
        }
        for i in range(count)
    ]
    links = "".join(f'<a href="/ldpaged?pn={i}">{i}</a>' for i in range(1, pages + 1))
    return (
        '<html><head><script type="application/ld+json">'
        + json.dumps({"@context": "https://schema.org", "@graph": jobs})
        + f"</script></head><body>{FILLER}<nav>{links}</nav></body></html>"
    )


GROW_CSS = "<style>.job{min-height:320px;border:1px solid #ccc}</style>"
GROW_JS = """<script>
var shown = __FIRST__, total = __TOTAL__, batch = __BATCH__;
function card(n) {
  return '<div class="job"><h2><a href="/__CAT__/offer-' + n + '">Python Developer ' + n + '</a></h2>' +
         '<span class="company">Company ' + n + '</span><span class="loc">Wrocław</span>' +
         '<span class="salary">' + (10000 + n * 100) + ' PLN</span></div>';
}
function more() {
  var html = '';
  for (var i = shown + 1; i <= Math.min(shown + batch, total); i++) html += card(i);
  shown = Math.min(shown + batch, total);
  document.getElementById('list').insertAdjacentHTML('beforeend', html);
  return shown >= total;
}
__TRIGGER__
</script>"""


def grow_html(category: str, mode: str, jsonld: bool = False) -> str:
    """First 4 items are in the HTML; the rest appears via a 'show more' button or on scroll."""
    first_count, total, batch = (4, 20, 4) if mode == "button" else (10, 30, 5)
    first = "".join(card_html(category, n) for n in range(1, first_count + 1))
    if mode == "button":
        control = '<button id="more">Pokaż więcej</button>'
        trigger = "document.getElementById('more').addEventListener('click', function () { if (more()) this.style.display = 'none'; });"
    else:
        control = '<div id="sentinel" style="height:20px"></div>'
        trigger = (
            "new IntersectionObserver(function (e) { if (e[0].isIntersecting && shown < total) more(); })"
            ".observe(document.getElementById('sentinel'));"
        )
    script = (
        GROW_JS.replace("__CAT__", category).replace("__TRIGGER__", trigger)
        .replace("__FIRST__", str(first_count)).replace("__TOTAL__", str(total)).replace("__BATCH__", str(batch))
    )
    head_extra = ""
    if jsonld:   # the first batch is also available as JSON-LD (the later ones are not)
        jobs = [
            {"@type": "JobPosting", "title": f"Python Developer {n}",
             "hiringOrganization": {"@type": "Organization", "name": f"Company {n}"},
             "jobLocation": {"@type": "Place", "address": {"addressLocality": "Wrocław"}},
             "url": f"http://example.test/{category}/{n}"}
            for n in range(1, first_count + 1)
        ]
        head_extra = (
            '<script type="application/ld+json">'
            + json.dumps({"@context": "https://schema.org", "@graph": jobs}) + "</script>"
        )
    return (
        f"<html><head><title>{category}</title>{GROW_CSS}{head_extra}</head><body>{FILLER}"
        f'<main id="list">{first}</main>{control}{script}</body></html>'
    )


# --- sites that behave like bulldogjob.pl: click-only pager, "Rozwiń" button, virtualised scroll ---------
CLICK_PAGER_JS = """<script>
var cat = '__CAT__', page = 1, pages = __PAGES__, per = __PER__, variant = '__VARIANT__';
function card(n) {
  return '<div class="job"><h2><a href="/' + cat + '/offer-' + n + '">Python Developer ' + n + '</a></h2>' +
         '<span class="company">Company ' + n + '</span><span class="loc">Wrocław</span>' +
         '<span class="salary">' + (10000 + n * 100) + ' PLN</span></div>';
}
function shown() {            // 1 2 3 4 5 ... N, like the real site (window slides with the page)
  var out = [], lo = Math.max(1, Math.min(page - 2, pages - 4)), hi = Math.min(pages, lo + 4);
  for (var i = lo; i <= hi; i++) out.push(i);
  return out;
}
function renderPager() {
  var buttons = variant === 'buttons', arrows = variant === 'arrows' || buttons;
  function arrow(cls, label, off) {
    var attrs = ' class="' + cls + (off ? ' Mui-disabled' : '') + '"' + (off ? ' aria-disabled="true"' : '') + ' aria-label="' + label + '"';
    return buttons ? '<li><button' + attrs + '><svg width="8" height="8"></svg></button></li>' : '<li' + attrs + '><svg width="8" height="8"></svg></li>';
  }
  function num(i) {
    var cur = i === page;
    if (buttons) return '<li><button data-p="' + i + '" aria-label="Go to page ' + i + '"' + (cur ? ' aria-current="true"' : '') + '>' + i + '</button></li>';
    var label = variant === 'anchors' ? '<a href="/' + cat + '?page=' + i + '">' + i + '</a>' : i;
    return '<li class="' + (cur ? 'active' : '') + '" data-p="' + i + '">' + label + '</li>';
  }
  var html = arrows ? arrow('prev', 'Go to previous page', page === 1) : '';
  shown().forEach(function (i) { html += num(i); });
  if (shown()[shown().length - 1] < pages) html += '<li class="gap">…</li>' + num(pages);
  if (arrows) html += arrow('next', 'Go to next page', page === pages);
  document.getElementById('pager').innerHTML = html;
}
function go(p) {
  setTimeout(function () {    // the real site fetches its data first
    page = p; var html = '';
    for (var i = 1; i <= per; i++) html += card((p - 1) * per + i);
    document.getElementById('list').innerHTML = html; renderPager();
  }, 200);
}
document.getElementById('pager').addEventListener('click', function (e) {
  if (variant === 'anchors') e.preventDefault();       // client-side routing: the href is only decoration
  var t = e.target.closest('[data-p], .next'); if (!t || t.getAttribute('aria-disabled') === 'true') return;
  if (t.dataset.p) go(parseInt(t.dataset.p, 10));
  else go(page + 1);
});
renderPager();
</script>"""


def click_pager_html(category: str, variant: str, pages: int = 6, per_page: int = 10) -> str:
    """Page 1 is server-rendered with JSON-LD; the pager has NO hrefs and the server ignores ?page."""
    first = "".join(card_html(category, n) for n in range(1, per_page + 1))
    jobs = [
        {"@type": "JobPosting", "title": f"Python Developer {n}",
         "hiringOrganization": {"@type": "Organization", "name": f"Company {n}"},
         "jobLocation": {"@type": "Place", "address": {"addressLocality": "Wrocław"}},
         "url": f"http://example.test/{category}/offer-{n}"}
        for n in range(1, per_page + 1)
    ]
    ld = '<script type="application/ld+json">' + json.dumps({"@context": "https://schema.org", "@graph": jobs}) + "</script>"
    script = (CLICK_PAGER_JS.replace("__CAT__", category).replace("__PAGES__", str(pages))
              .replace("__PER__", str(per_page)).replace("__VARIANT__", variant))
    return (
        f"<html><head><title>{category}</title>{GROW_CSS}{ld}</head><body><header><button>Filtry</button>"
        f"<button>Więcej filtrów</button></header>{FILLER}<main id=\"list\">{first}</main>"
        f'<ul class="pagination" id="pager"></ul>{script}</body></html>'
    )


def expand_html(category: str, label: str) -> str:
    """8 offers, then a button (label configurable) that adds 8 more each time, 40 in total."""
    first = "".join(card_html(category, n) for n in range(1, 9))
    script = """<script>
var shown = 8, total = 40;
document.getElementById('x').addEventListener('click', function () {
  setTimeout(function () {
    var html = '';
    for (var i = shown + 1; i <= Math.min(shown + 8, total); i++)
      html += '<div class="job"><h2><a href="/__CAT__/offer-' + i + '">Python Developer ' + i + '</a></h2>' +
              '<span class="company">Company ' + i + '</span><span class="loc">Wrocław</span>' +
              '<span class="salary">' + (10000 + i * 100) + ' PLN</span></div>';
    shown = Math.min(shown + 8, total);
    document.getElementById('list').insertAdjacentHTML('beforeend', html);
    if (shown >= total) document.getElementById('x').style.display = 'none';
  }, 150);
});
</script>""".replace("__CAT__", category)
    return (
        f"<html><head><title>{category}</title>{GROW_CSS}</head><body><nav><button>Więcej</button></nav>{FILLER}"
        f'<main id="list">{first}</main><footer><button id="x" class="btn"><span>{label}</span></button>'
        f"</footer>{script}</body></html>"
    )


def virtual_html(category: str) -> str:
    """Endless scroll that only keeps the newest 30 offers in the DOM (virtualised list), 60 in total."""
    first = "".join(card_html(category, n) for n in range(1, 11))
    script = """<script>
var shown = 10, total = 60;
function card(n) {
  return '<div class="job"><h2><a href="/__CAT__/offer-' + n + '">Python Developer ' + n + '</a></h2>' +
         '<span class="company">Company ' + n + '</span><span class="loc">Wrocław</span>' +
         '<span class="salary">' + (10000 + n * 100) + ' PLN</span></div>';
}
new IntersectionObserver(function (e) {
  if (!e[0].isIntersecting || shown >= total) return;
  var list = document.getElementById('list'), html = '';
  for (var i = shown + 1; i <= Math.min(shown + 10, total); i++) html += card(i);
  shown = Math.min(shown + 10, total);
  list.insertAdjacentHTML('beforeend', html);
  while (list.children.length > 30) list.removeChild(list.firstChild);
}).observe(document.getElementById('sentinel'));
</script>""".replace("__CAT__", category)
    return (
        f"<html><head><title>{category}</title>{GROW_CSS}</head><body>{FILLER}"
        f'<main id="list">{first}</main><div id="sentinel" style="height:20px"></div>{script}</body></html>'
    )


def _api_job(category: str, n: int) -> dict:
    return {"title": f"Python Developer {n}", "company": f"Company {n}", "city": "Wrocław",
            "salary": f"{10000 + n * 100} PLN", "slug": f"{category}-offer-{n}", "url": f"/{category}/offer-{n}"}


API_PAGER_JS = """<script>
var cat = '__CAT__', page = 1, pages = 4;
function render(list) {     // every card gets its own class: nothing here looks like a repeated group
  var html = '';
  list.forEach(function (j, i) { html += '<section class="c' + j.slug + '"><a href="' + j.url + '">' + j.title + ' at ' + j.company + ' in ' + j.city + '</a></section>'; });
  document.getElementById('list').innerHTML = html;
}
function pager() {
  var h = '';
  for (var i = 1; i <= pages; i++) h += '<li class="' + (i === page ? 'active' : '') + '" data-p="' + i + '">' + i + '</li>';
  document.getElementById('pager').innerHTML = h;
}
document.getElementById('pager').addEventListener('click', function (e) {
  var p = parseInt(e.target.dataset.p, 10); if (!p) return;
  fetch('/api/' + cat + '?page=' + p).then(function (r) { return r.json(); }).then(function (d) {
    page = p; render(d.data.offers); pager();
  });
});
pager();
</script>"""


def api_pager_html(category: str, per_page: int = 10) -> str:
    """Records only in __NEXT_DATA__; a pager without links loads later pages from a JSON API."""
    first = [_api_job(category, n) for n in range(1, per_page + 1)]
    cards = "".join(
        f'<section class="c{j["slug"]}"><a href="{j["url"]}">{j["title"]} at {j["company"]} in {j["city"]}</a></section>'
        for j in first
    )
    data = json.dumps({"props": {"pageProps": {"offers": first}}})
    return (
        f'<html><head><script id="__NEXT_DATA__" type="application/json">{data}</script></head><body>{FILLER}'
        f'<main id="list">{cards}</main><ul id="pager"></ul>{API_PAGER_JS.replace("__CAT__", category)}</body></html>'
    )


def listing_html(category: str, page: int, pages: int = 3, per_page: int = 4) -> str:
    cards = []
    for i in range(per_page if page <= pages else 0):
        n = (page - 1) * per_page + i + 1
        cards.append(card_html(category, n))
    nxt = f'<a class="next" href="/{category}?page={page + 1}">Next</a>' if page < pages else ""
    filler = "<p>" + ("Lorem ipsum dolor sit amet. " * 40) + "</p>"
    return (
        f"<html><head><title>{category} p{page}</title></head><body><nav>{filler}</nav>"
        f"<main>{''.join(cards)}</main>{nxt}</body></html>"
    )


JSONLD_PAGE = """<html><head><script type="application/ld+json">
{"@context":"https://schema.org","@graph":[
 {"@type":"JobPosting","title":"Data Engineer","hiringOrganization":{"@type":"Organization","name":"ACME"},
  "jobLocation":{"@type":"Place","address":{"addressLocality":"Kraków"}},
  "baseSalary":{"@type":"MonetaryAmount","currency":"PLN","value":{"minValue":15000,"maxValue":20000}},
  "url":"https://example.test/j/1"},
 {"@type":"JobPosting","title":"ML Engineer","hiringOrganization":{"@type":"Organization","name":"Globex"},
  "jobLocation":{"@type":"Place","address":{"addressLocality":"Warszawa"}},
  "baseSalary":{"@type":"MonetaryAmount","currency":"PLN","value":{"minValue":18000,"maxValue":25000}},
  "url":"https://example.test/j/2"}
]}</script></head><body><p>x</p></body></html>"""

JS_APP_PAGE = """<html><head><title>app</title></head><body><div id="root"></div><script>
setTimeout(function () {
  var cards = '';
  for (var i = 1; i <= 4; i++) {
    cards += '<div class="job"><h2><a href="/jobs/offer-' + i + '">Rendered Job ' + i + '</a></h2>' +
             '<span class="company">Company ' + i + '</span><span class="loc">Gdańsk</span>' +
             '<span class="salary">' + (9000 + i * 100) + ' PLN</span></div>';
  }
  document.getElementById('root').innerHTML = '<main>' + cards + '</main>';
}, 100);
</script></body></html>"""

BOT_CHECK_PAGE = """<html><head><script src="https://challenges.cloudflare.com/turnstile/v0/api.js"></script></head>
<body><div class="card-form captcha-bot"><form method="post" action="/Captcha/Add"><div class="cf-turnstile"></div>
<button type="submit">Przejdź dalej</button></form></div></body></html>"""

SHELL_PAGE ="<html><head><title>app</title></head><body><div id='root'></div><script>1</script></body></html>"
ROBOTS_BLOCKED = "User-agent: *\nDisallow: /private\n"


HITS: list[str] = []      # every request path the test site received


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # silence
        pass

    def _send(self, body: str, status: int = 200, ctype: str = "text/html; charset=utf-8") -> None:
        data = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:  # noqa: N802
        HITS.append(self.path)
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)
        page = int(query.get("page", ["1"])[0])
        if path == "/robots.txt":
            self._send(ROBOTS_BLOCKED, ctype="text/plain")
        elif path.startswith("/private"):
            self._send(listing_html("private", page))
        elif path in ("/jobs", "/remote"):
            self._send(listing_html(path.strip("/"), page))
        elif path == "/numeric":
            self._send(paged_html("numeric", int(query.get("pn", ["1"])[0]), "pn", "numeric"))
        elif path == "/nexttext":
            self._send(paged_html("nexttext", page, "page", "text"))
        elif path == "/guess":
            self._send(paged_html("guess", page, "page", "none"))
        elif path == "/guessalt":
            self._send(paged_html("guessalt", int(query.get("pn", ["1"])[0]), "pn", "none"))
        elif path == "/ldpaged":
            self._send(ld_paged_html(int(query.get("pn", ["1"])[0])))
        elif path == "/loadmore":
            self._send(grow_html("loadmore", "button"))
        elif path == "/infinite":
            self._send(grow_html("infinite", "scroll"))
        elif path == "/ldmore":
            self._send(grow_html("ldmore", "scroll", jsonld=True))
        elif path == "/clickpager":
            self._send(click_pager_html("clickpager", "arrows"))
        elif path == "/apipager":
            self._send(api_pager_html("apipager"))
        elif path == "/api/apipager":
            p = int(query.get("page", ["1"])[0])
            offers = [_api_job("apipager", (p - 1) * 10 + i) for i in range(1, 11)]
            self._send(json.dumps({"data": {"offers": offers}}), ctype="application/json")
        elif path == "/muipager":
            self._send(click_pager_html("muipager", "buttons"))
        elif path == "/spanchors":
            self._send(click_pager_html("spanchors", "anchors"))
        elif path == "/clicknumbers":
            self._send(click_pager_html("clicknumbers", "numbers"))
        elif path == "/expand":
            self._send(expand_html("expand", "Rozwiń"))
        elif path == "/expandall":
            self._send(expand_html("expandall", "Pokaż wszystkie oferty"))
        elif path == "/virtual":
            self._send(virtual_html("virtual"))
        elif path == "/ld":
            self._send(JSONLD_PAGE)
        elif path == "/jsapp":
            self._send(JS_APP_PAGE)
        elif path == "/throttled":          # page 1 is fine, then "Too Many Requests"
            self._send(listing_html("throttled", page) if page == 1 else "slow down", status=200 if page == 1 else 429)
        elif path == "/botcheck":           # ceneo.pl: the scraper's UA always gets the check; a browser passes it
            if "human=1" in (self.headers.get("Cookie") or ""):
                self._send(listing_html("botcheck", page))
            elif "IntelligentWebScraper" in (self.headers.get("User-Agent") or ""):
                self._send(BOT_CHECK_PAGE)
            else:   # the person passes the check: a cookie, then the page reloads
                self._send(BOT_CHECK_PAGE.replace("</body>", "<script>setTimeout(() => {"
                           "document.cookie = 'human=1; path=/'; location.reload(); }, 1500)</script></body>"))
        elif path.startswith("/praca/"):    # pracuj.pl-style ";kw" segments, e.g. /praca/python;kw/warszawa;wp
            self._send(JS_APP_PAGE)
        elif path == "/shell":
            self._send(SHELL_PAGE)
        elif (replica := fake_show_more_sites.route(path, query, dict(self.headers))) is not None:
            self._send(replica[0], status=replica[2] if len(replica) > 2 else 200, ctype=replica[1])
        elif path == "/missing":
            self._send("nope", status=404)
        else:
            self._send("not found", status=404)


@pytest.fixture(scope="session")
def site():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


@pytest.fixture()
def fake_claude(tmp_path, monkeypatch):
    """A stand-in `claude` executable. Counts calls; behaviour set via .set_mode()."""
    counter = tmp_path / "calls.txt"
    mode_file = tmp_path / "mode.txt"
    stdin_dump = tmp_path / "stdin.txt"
    argv_dump = tmp_path / "argv.txt"
    mode_file.write_text("good")
    script = tmp_path / "fake_claude.py"
    script.write_text(
        "import sys, json, os, pathlib, re\n"
        f"mode = pathlib.Path({str(mode_file)!r}).read_text().strip()\n"
        "if sys.argv[1:3] == ['auth', 'status']:\n"
        "    print(json.dumps({'loggedIn': mode != 'loggedout'})); sys.exit(0)\n"
        "_print = print\n"
        "def print(text):  # replies come wrapped, as `claude -p --output-format json` prints them\n"
        "    _print(json.dumps({'result': text, 'usage': {'input_tokens': 10, 'output_tokens': 5}}))\n"
        f"counter = pathlib.Path({str(counter)!r})\n"
        "n = int(counter.read_text() or 0) + 1 if counter.exists() else 1\n"
        "counter.write_text(str(n))\n"
        "data = sys.stdin.buffer.read().decode('utf-8')\n"
        f"pathlib.Path({str(stdin_dump)!r}).write_text(data, encoding='utf-8')\n"
        f"pathlib.Path({str(argv_dump)!r}).write_text(json.dumps(sys.argv[1:] + ['CLAUDE_MDS_OFF=' + os.environ.get('CLAUDE_CODE_DISABLE_CLAUDE_MDS', '')]), encoding='utf-8')\n"
        f"good = json.loads({json.dumps(json.dumps(GOOD_SCHEMA))})\n"
        f"bad = json.loads({json.dumps(json.dumps(BAD_SCHEMA))})\n"
        "if mode == 'fail':\n"
        "    sys.stderr.write('not logged in'); sys.exit(1)\n"
        "if mode == 'garbage':\n"
        "    print('I cannot help with that.'); sys.exit(0)\n"
        "if 'REQUESTED: ' in data:\n"            # smart field matching: a few synonyms, plus one made-up column
        "    req = json.loads(re.search(r'REQUESTED: (.*)', data).group(1))\n"
        "    syn = {'pay': ['salary'], 'job': ['title'], 'firma': ['company'], 'link': ['url', 'no_such_column']}\n"
        "    print(json.dumps({n: syn.get(n, []) for n in req})); sys.exit(0)\n"
        "if 'JSON array' in data:\n"
        "    if mode == 'empty':\n"
        "        print('[]'); sys.exit(0)\n"
        "    m = re.search(r'part (\\d+) of (\\d+)', data)\n"
        "    part = int(m.group(1)) if m else 1\n"
        "    recs = [{'title': 'Record %d-%d' % (part, i), 'company': 'ACME', 'salary': str(10000 + i)} for i in (1, 2, 3)]\n"
        "    print('Sure:\\n' + json.dumps(recs)); sys.exit(0)\n"
        "if mode == 'bad_then_good' and n == 1:\n"
        "    print(json.dumps(bad)); sys.exit(0)\n"
        "if mode == 'bad':\n"
        "    print(json.dumps(bad)); sys.exit(0)\n"
        "print('Here you go:\\n```json\\n' + json.dumps(good) + '\\n```')\n"
    )
    if os.name == "nt":
        launcher = tmp_path / "fakeclaude.cmd"
        launcher.write_text(f'@echo off\r\n"{sys.executable}" "{script}" %*\r\n')
    else:
        launcher = tmp_path / "fakeclaude"
        launcher.write_text(f"#!{sys.executable}\n" + script.read_text())
        launcher.chmod(launcher.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("INTELLIGENT_WEB_SCRAPER_CLAUDE_BIN", str(launcher))
    monkeypatch.setenv("INTELLIGENT_WEB_SCRAPER_PROVIDER", "claude")

    class Fake:
        def set_mode(self, mode: str) -> None:
            mode_file.write_text(mode)

        @property
        def calls(self) -> int:
            return int(counter.read_text()) if counter.exists() else 0

        @property
        def last_stdin(self) -> str:
            return stdin_dump.read_text(encoding="utf-8")

        @property
        def last_argv(self) -> list[str]:
            return json.loads(argv_dump.read_text(encoding="utf-8"))

    return Fake()


@pytest.fixture()
def db(tmp_path):
    from intelligent_web_scraper.db import Database

    database = Database(tmp_path / "test.sqlite3")
    yield database
    database.close()


@pytest.fixture(autouse=True)
def quick_timing(monkeypatch):
    """The local test sites answer at once: no politeness delay, short waits for scripts to react."""
    monkeypatch.setenv("INTELLIGENT_WEB_SCRAPER_DELAY", "0")
    monkeypatch.setenv("INTELLIGENT_WEB_SCRAPER_SCROLL_PAUSE_MS", "200")
    monkeypatch.setenv("INTELLIGENT_WEB_SCRAPER_HIDE_WINDOW", "1")    # the bot-check "window" runs headless


@pytest.fixture(scope="session")
def _one_browser():
    """Chromium is started once for the whole run (each start costs 1-2 s) and closed at the end."""
    state: dict = {}
    yield state
    if state.get("fetcher"):
        state["fetcher"].close()


@pytest.fixture(autouse=True)
def reuse_one_browser(_one_browser, monkeypatch):
    """Every BrowserFetcher a test (or the pipeline) creates is the shared one; close() keeps it open.

    The test sites keep no state in the browser (no cookies or storage), so tests cannot affect each other.
    """
    from intelligent_web_scraper import fetch

    real = fetch.BrowserFetcher

    class SharedBrowser:
        tier = "browser"

        def __init__(self, settings, visible=False):
            if visible:                                 # its own browser (saved profile), closed with the job
                self._fetcher = real(settings, visible=True)
                self.close = self._fetcher.close
                return
            if "error" in _one_browser:
                raise _one_browser["error"]
            if "fetcher" not in _one_browser:
                try:
                    _one_browser["fetcher"] = real(settings)
                except fetch.BrowserUnavailable as exc:
                    _one_browser["error"] = exc
                    raise
            self._fetcher = _one_browser["fetcher"]
            self._fetcher._settings = settings          # this test's waits

        def __getattr__(self, name):
            return getattr(self._fetcher, name)

        def close(self):
            pass

    monkeypatch.setattr(fetch, "BrowserFetcher", SharedBrowser)


@pytest.fixture(autouse=True)
def no_update_check(monkeypatch):
    """Tests never ask GitHub for the newest version (test_updates.py checks that part with a local repo)."""
    monkeypatch.setenv("INTELLIGENT_WEB_SCRAPER_NO_UPDATE_CHECK", "1")


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    monkeypatch.setenv("INTELLIGENT_WEB_SCRAPER_HOME", str(tmp_path / "home"))
