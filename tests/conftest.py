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


def listing_html(category: str, page: int, pages: int = 3, per_page: int = 4) -> str:
    cards = []
    for i in range(per_page):
        n = (page - 1) * per_page + i + 1
        cards.append(
            f'<div class="job"><h2><a href="/{category}/offer-{n}">Python Developer {n}</a></h2>'
            f'<span class="company">Company {n}</span><span class="loc">Wrocław</span>'
            f'<span class="salary">{10000 + n * 100} PLN</span></div>'
        )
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

SHELL_PAGE = "<html><head><title>app</title></head><body><div id='root'></div><script>1</script></body></html>"
ROBOTS_BLOCKED = "User-agent: *\nDisallow: /private\n"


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
        parsed = urlparse(self.path)
        path = parsed.path
        page = int(parse_qs(parsed.query).get("page", ["1"])[0])
        if path == "/robots.txt":
            self._send(ROBOTS_BLOCKED, ctype="text/plain")
        elif path.startswith("/private"):
            self._send(listing_html("private", page))
        elif path in ("/jobs", "/remote"):
            self._send(listing_html(path.strip("/"), page))
        elif path == "/ld":
            self._send(JSONLD_PAGE)
        elif path == "/jsapp":
            self._send(JS_APP_PAGE)
        elif path == "/shell":
            self._send(SHELL_PAGE)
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
        "import sys, json, pathlib\n"
        f"counter = pathlib.Path({str(counter)!r}); mode = pathlib.Path({str(mode_file)!r}).read_text().strip()\n"
        "n = int(counter.read_text() or 0) + 1 if counter.exists() else 1\n"
        "counter.write_text(str(n))\n"
        f"pathlib.Path({str(stdin_dump)!r}).write_text(sys.stdin.read(), encoding='utf-8')\n"
        f"pathlib.Path({str(argv_dump)!r}).write_text(json.dumps(sys.argv[1:]), encoding='utf-8')\n"
        f"good = json.loads({json.dumps(json.dumps(GOOD_SCHEMA))})\n"
        f"bad = json.loads({json.dumps(json.dumps(BAD_SCHEMA))})\n"
        "if mode == 'fail':\n"
        "    sys.stderr.write('not logged in'); sys.exit(1)\n"
        "if mode == 'garbage':\n"
        "    print('I cannot help with that.'); sys.exit(0)\n"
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
    monkeypatch.setenv("MM_SCRAPER_CLAUDE_BIN", str(launcher))
    monkeypatch.setenv("MM_SCRAPER_DELAY", "0")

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
    from mm_scraper.db import Database

    database = Database(tmp_path / "test.sqlite3")
    yield database
    database.close()


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    monkeypatch.setenv("MM_SCRAPER_HOME", str(tmp_path / "home"))
