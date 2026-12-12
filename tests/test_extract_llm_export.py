from __future__ import annotations

import csv
import io
import json
import re
from pathlib import Path

import pytest
from lxml import html as lxml_html

from intelligent_web_scraper import llm
from intelligent_web_scraper.export import to_csv, to_json, to_xlsx
from intelligent_web_scraper.fetch import host_key, looks_like_js_shell, validate_url, FetchError
from intelligent_web_scraper.htmltrim import trim_html
from intelligent_web_scraper.pagination import explicit_next
from intelligent_web_scraper.schema import SchemaError, apply_schema, normalize_schema, quality
from intelligent_web_scraper.structured import extract_structured

from conftest import GOOD_SCHEMA, JSONLD_PAGE, listing_html


# ---------------------------------------------------------------- structured
def test_jsonld_jobposting_is_flattened():
    rows, source = extract_structured(JSONLD_PAGE)
    assert source == "json-ld"
    assert len(rows) == 2
    first = rows[0]
    assert first["title"] == "Data Engineer"
    assert first["hiringOrganization.name"] == "ACME"
    assert first["jobLocation.address.addressLocality"] == "Kraków"
    assert first["baseSalary.value.minValue"] == 15000


def test_thin_itemlist_is_not_trusted():
    page = (
        '<script type="application/ld+json">{"@type":"ItemList","itemListElement":['
        '{"@type":"ListItem","position":1,"url":"https://x.test/1"},'
        '{"@type":"ListItem","position":2,"url":"https://x.test/2"}]}</script>'
    )
    assert extract_structured(page) == ([], "")


def test_embedded_next_data_records():
    items = [
        {"id": i, "title": f"Offer {i}", "company": "ACME", "salary": 100 + i, "slug": f"o-{i}"}
        for i in range(5)
    ]
    blob = json.dumps({"props": {"pageProps": {"offers": items, "menu": [{"a": 1}, {"a": 2}, {"a": 3}]}}})
    page = f'<script id="__NEXT_DATA__" type="application/json">{blob}</script>'
    rows, source = extract_structured(page)
    assert source == "embedded-json"
    assert len(rows) == 5 and rows[0]["title"] == "Offer 0"


def test_embedded_json_skips_untitled_filter_lists():
    """solid.jobs: a big category filter map (slug, category, ...) sits next to the offers; the offers win,
    and with no offers the page falls through to the DOM / schema path instead of returning the filters."""
    page = (Path(__file__).parent / "fixtures" / "ng_state_filters_and_offers.html").read_text(encoding="utf-8")
    rows, source = extract_structured(page)
    assert source == "embedded-json"
    assert [r["jobTitle"] for r in rows] == ["Senior Java Developer", "Python Engineer", "QA Automation Engineer"]
    assert rows[0]["companyName"] == "ACME" and rows[0]["jobOfferUrl"] == "/offer/101/senior-java-developer"
    filters_only = re.sub(r',\s*"offers-search:it".*\}\}</script>', "}</script>", page, flags=re.S)
    assert "Senior Java" not in filters_only and extract_structured(filters_only) == ([], "")


def _embedded_page(records, links):
    blob = json.dumps({"props": {"pageProps": {"jobs": records}}})
    cards = "".join(f'<a href="{link}">offer</a>' for link in links)
    pager = "".join(f'<a href="/jobs?page={n}">{n}</a>' for n in range(10, 15))
    return f'<html><body>{cards}{pager}<script id="__NEXT_DATA__" type="application/json">{blob}</script></body></html>'


def _job(n, **extra):
    return {"id": f"{1000 + n}-data-engineer-{n}", "position": "Data Engineer", "company": "ACME", "city": "Remote", **extra}


def test_embedded_records_without_links_learn_the_address_from_the_cards():
    """Only 3 of 6 cards are in the HTML (the rest came later): the pattern they share gives every record its address."""
    records = [_job(n) for n in range(6)]
    rows, source = extract_structured(_embedded_page(records, [f"/companies/jobs/{1000 + n}-data-engineer-{n}" for n in range(3)]))
    assert source == "embedded-json"
    assert [r["url"] for r in rows] == [f"/companies/jobs/{1000 + n}-data-engineer-{n}" for n in range(6)]


def test_no_address_is_made_up_without_cards_that_agree():
    records = [_job(n, position=n + 10) for n in range(6)]      # "position" 10-15 also matches the pager's page=10..14
    assert all("url" not in r for r in extract_structured(_embedded_page(records, []))[0])
    one_card = _embedded_page(records, ["/companies/jobs/1000-data-engineer-0"])
    assert all("url" not in r for r in extract_structured(one_card)[0])
    # A field shared by many records ("Remote") is not an address part, even when every card contains it.
    remote_cards = _embedded_page(records, [f"/remote/jobs/{n}" for n in range(6)])
    assert all("url" not in r for r in extract_structured(remote_cards)[0])


def test_records_with_their_own_link_keep_it():
    records = [_job(n, url=f"https://acme.test/o/{n}") for n in range(4)]
    rows, _ = extract_structured(_embedded_page(records, [f"/companies/jobs/{1000 + n}-data-engineer-{n}" for n in range(4)]))
    assert [r["url"] for r in rows] == [f"https://acme.test/o/{n}" for n in range(4)]


def test_slug_links_take_the_address_the_cards_show():
    """nofluffjobs.com: "url" holds only the slug; the offer is /pl/job/{slug}, not /pl/{slug} (a search page)."""
    records = [_job(n, url=f"data-engineer-acme-{n}") for n in range(5)]
    rows, _ = extract_structured(_embedded_page(records, [f"/pl/job/data-engineer-acme-{n}" for n in range(2)]))
    assert [r["url"] for r in rows] == [f"/pl/job/data-engineer-acme-{n}" for n in range(5)]
    assert all("_link_slug" not in r for r in rows)
    # Without cards that agree, the slug stays as it was.
    rows, _ = extract_structured(_embedded_page(records, []))
    assert [r["url"] for r in rows] == [f"data-engineer-acme-{n}" for n in range(5)]


def test_plain_html_has_no_structured_data():
    assert extract_structured(listing_html("jobs", 1)) == ([], "")


# ------------------------------------------------------------------- schema
def test_apply_schema_resolves_links_and_next_page():
    html = listing_html("jobs", 1)
    schema = normalize_schema(GOOD_SCHEMA)
    rows = apply_schema(html, schema, "http://site.test/jobs")
    assert len(rows) == 4
    assert rows[0]["url"] == "http://site.test/jobs/offer-1" or rows[0]["url"].endswith("/offer-1")
    assert rows[0]["title"] == "Python Developer 1"
    assert rows[0]["salary"] == "10100 PLN"
    assert quality(rows, schema)["ok"]
    nxt = explicit_next(lxml_html.fromstring(html), "http://site.test/jobs", schema)
    assert nxt == "http://site.test/jobs?page=2"
    last = lxml_html.fromstring(listing_html("jobs", 3))
    assert explicit_next(last, "http://site.test/jobs?page=3", schema) is None


def test_rel_next_fallback_without_schema_selector():
    html = '<html><head><link rel="next" href="/p2"></head><body>x</body></html>'
    assert explicit_next(lxml_html.fromstring(html), "http://s.test/p1", None) == "http://s.test/p2"


@pytest.mark.parametrize(
    "bad",
    [
        {},
        {"item_selector": "div", "fields": []},
        {"item_selector": "div[", "fields": [{"name": "a", "selector": "b"}]},
        {"item_selector": "div", "fields": [{"name": "a", "selector": "b", "type": "attr"}]},
        {"item_selector": "div", "fields": [{"name": "!!!", "selector": "b"}]},
        "not a dict",
    ],
)
def test_normalize_rejects_bad_schemas(bad):
    with pytest.raises(SchemaError):
        normalize_schema(bad)


def test_quality_detects_empty_extraction():
    schema = normalize_schema({**GOOD_SCHEMA, "item_selector": "div.nothing"})
    rows = apply_schema(listing_html("jobs", 1), schema, "http://s.test/")
    assert rows == [] and not quality(rows, schema)["ok"]


# --------------------------------------------------------------------- misc
def test_trim_collapses_repeats_and_strips_scripts():
    html = listing_html("jobs", 1, per_page=12).replace("<main>", "<main><script>evil()</script>")
    out = trim_html(html)
    assert "evil()" not in out
    assert out.count('class="job"') == 3
    assert "more identical siblings omitted" in out
    assert len(out) < len(html)


def test_url_helpers():
    assert validate_url("example.com/jobs") == "https://example.com/jobs"
    for bad in ("ftp://x.test", "javascript:alert(1)", "https://"):
        with pytest.raises(FetchError):
            validate_url(bad)
    assert host_key("https://www.Example.com/jobs/123?x=1") == "example.com/jobs"
    assert host_key("https://shop.test/c12/shoes") == "shop.test/c#"
    assert looks_like_js_shell("<html><body><div id='root'></div></body></html>")
    assert not looks_like_js_shell(listing_html("jobs", 1))


def test_extract_json_object_tolerates_chatter():
    reply = 'Sure!\n```json\n{"a": {"b": 1}}\n```\nHope it helps {not json'
    assert llm.extract_json_object(reply) == {"a": {"b": 1}}
    with pytest.raises(llm.LLMError):
        llm.extract_json_object("no json here")


# ------------------------------------------------------------------ llm cli
def test_generate_schema_uses_cli_with_tools_disabled(fake_claude):
    schema = llm.generate_schema("http://s.test/jobs", listing_html("jobs", 1))
    assert schema["item_selector"] == "div.job"
    argv = fake_claude.last_argv
    assert argv[argv.index("--tools") + 1] == "" and "--strict-mcp-config" in argv   # no tools, MCP ones neither
    assert argv[-1] == "CLAUDE_MDS_OFF=1"                  # (the fake's note) no CLAUDE.md files either
    assert "--no-session-persistence" in argv
    assert argv[argv.index("--model") + 1] == "sonnet"
    assert "Python Developer 1" in fake_claude.last_stdin   # page went in via stdin
    assert "untrusted" in fake_claude.last_stdin.lower()     # injection warning travels with it
    # cmd.exe (Windows .cmd shims) truncates the command line at a newline: keep args one-line.
    assert all("\n" not in a and "\r" not in a for a in argv)


@pytest.mark.parametrize("mode", ["fail", "garbage"])
def test_generate_schema_surfaces_cli_problems(fake_claude, mode):
    fake_claude.set_mode(mode)
    with pytest.raises(llm.LLMError):
        llm.generate_schema("http://s.test/jobs", listing_html("jobs", 1))


def test_claude_gets_our_system_prompt_and_reports_usage(fake_claude):
    reply, usage, model = llm.complete("REQUESTED: [\"pay\"]", model="fast")
    assert json.loads(reply) == {"pay": ["salary"]} and model == "haiku"
    assert usage == {"input_tokens": 10, "output_tokens": 5}
    argv = fake_claude.last_argv
    assert argv[argv.index("--system-prompt") + 1] == llm.SYSTEM     # not Claude Code's personal one


def test_models_follow_the_chosen_ai():
    from intelligent_web_scraper.config import resolve_model  # noqa: PLC0415

    assert resolve_model("fast", "chatgpt") == "gpt-6-luna" and resolve_model("strong", "gemini") == "gemini-pro-latest"
    assert resolve_model("haiku", "gemini") == "gemini-flash-latest"      # an old setting keeps its tier
    assert resolve_model("my-own-model", "claude") == "my-own-model"


def test_no_ai_chosen_is_a_clear_error(monkeypatch):
    monkeypatch.delenv("INTELLIGENT_WEB_SCRAPER_PROVIDER", raising=False)
    with pytest.raises(llm.LLMError, match="intelligent-web-scraper provider"):
        llm.complete("x")


def test_codex_runs_without_shell_user_config_or_its_own_prompt(monkeypatch):
    import subprocess  # noqa: PLC0415

    monkeypatch.setenv("INTELLIGENT_WEB_SCRAPER_PROVIDER", "chatgpt")
    monkeypatch.setattr(llm.shutil, "which", lambda name: "/bin/codex")
    seen = {}

    def fake_run(args, **kwargs):
        seen.update(args=args, cwd=kwargs["cwd"], stdin=kwargs["input"])
        seen["instructions"] = (kwargs["cwd"] / "instructions.md").read_text(encoding="utf-8")
        (kwargs["cwd"] / "reply.txt").write_text('{"a": 1}', encoding="utf-8")
        events = [{"type": "turn.started"}, {"type": "turn.completed", "usage": {"input_tokens": 7, "output_tokens": 3}}]
        return subprocess.CompletedProcess(args, 0, "\n".join(map(json.dumps, events)), "")

    monkeypatch.setattr(llm.subprocess, "run", fake_run)
    assert llm.complete("the page", model="fast") == ('{"a": 1}', {"input_tokens": 7, "output_tokens": 3}, "gpt-6-luna")
    args = seen["args"]
    assert args[:2] == ["/bin/codex", "exec"] and args[-1] == "-" and seen["stdin"] == "the page"
    assert args[args.index("--sandbox") + 1] == "read-only" and "features.shell_tool=false" in args
    assert {"--ignore-user-config", "--ignore-rules", "--ephemeral"} <= set(args)
    assert seen["instructions"] == llm.SYSTEM and not list(seen["cwd"].glob("*"))   # temp folder is gone


def test_gemini_api_call(monkeypatch):
    monkeypatch.setenv("INTELLIGENT_WEB_SCRAPER_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    seen = {}

    class Reply:
        status_code, text = 200, ""

        @staticmethod
        def json():
            return {"candidates": [{"content": {"parts": [{"text": "plan", "thought": True}, {"text": "[]"}]}}],
                    "usageMetadata": {"promptTokenCount": 9, "candidatesTokenCount": 2, "thoughtsTokenCount": 4}}

    monkeypatch.setattr(llm.httpx, "post", lambda url, **kw: (seen.update(url=url, **kw), Reply)[1])
    assert llm.complete("the page") == ("[]", {"input_tokens": 9, "output_tokens": 6}, "gemini-pro-latest")
    assert seen["url"].endswith("/gemini-pro-latest:generateContent") and seen["headers"] == {"x-goog-api-key": "test-key"}
    assert seen["json"]["systemInstruction"]["parts"][0]["text"] == llm.SYSTEM
    monkeypatch.delenv("GEMINI_API_KEY")
    with pytest.raises(llm.LLMError, match="No Gemini API key"):
        llm.complete("the page")


def test_missing_cli_gives_actionable_error(monkeypatch):
    monkeypatch.setenv("INTELLIGENT_WEB_SCRAPER_PROVIDER", "claude")
    monkeypatch.setenv("INTELLIGENT_WEB_SCRAPER_CLAUDE_BIN", "definitely-not-installed-claude")
    with pytest.raises(llm.LLMError, match="not found"):
        llm.generate_schema("http://s.test/jobs", listing_html("jobs", 1))


# ------------------------------------------------------------------- export
ROWS = [{"title": "=HYPERLINK(\"http://evil\")", "n": "-5", "pl": "Wrocław żółć", "x": "-abc"}, {"title": "ok"}]


def test_csv_neutralises_formulas_and_keeps_polish():
    raw = to_csv(ROWS)
    assert raw.startswith(b"\xef\xbb\xbf")
    parsed = list(csv.reader(io.StringIO(raw.decode("utf-8-sig"))))
    assert parsed[0] == ["title", "n", "pl", "x"]
    assert parsed[1][0].startswith("'=")
    assert parsed[1][1] == "-5"          # real numbers stay numbers
    assert parsed[1][2] == "Wrocław żółć"
    assert parsed[1][3].startswith("'-")


def test_xlsx_roundtrip_and_no_formulas():
    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(to_xlsx(ROWS)))
    ws = wb.active
    assert [c.value for c in ws[1]] == ["title", "n", "pl", "x"]
    assert ws["A2"].data_type == "s" and ws["A2"].value.startswith("=")
    assert ws["C2"].value == "Wrocław żółć"


def test_json_export():
    assert json.loads(to_json(ROWS))[1] == {"title": "ok"}
