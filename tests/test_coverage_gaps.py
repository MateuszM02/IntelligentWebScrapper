"""Targeted unit tests for previously uncovered branches across config, llm, schema, structured, htmltrim, and fetch."""
from __future__ import annotations

import json
import subprocess

from intelligent_web_scraper import config, fetch, htmltrim, llm, schema, structured


def test_codex_jsonl_token_parsing(monkeypatch):
    def fake_run(cmd, stdin_text, s, name, cwd=None, env=None):
        (cwd / "reply.txt").write_text('{"ok": true}', encoding="utf-8")
        stdout = "\n".join([
            "not json noise",
            json.dumps({"type": "item.completed", "text": "thinking"}),
            json.dumps({"type": "turn.completed", "usage": {"input_tokens": 42, "output_tokens": 11}}),
        ])
        return subprocess.CompletedProcess(cmd, 0, stdout=stdout, stderr="")

    monkeypatch.setattr(llm, "_cli", lambda _s: ("/bin/codex", "Codex CLI"))
    monkeypatch.setattr(llm, "_run", fake_run)
    reply, usage = llm._codex("prompt", "gpt-6.2-sol", "sys", config.Settings(provider="chatgpt"))
    assert reply == '{"ok": true}'
    assert usage == {"input_tokens": 42, "output_tokens": 11}


def test_resolve_model_upgrades_legacy_gemini_names():
    assert config.resolve_model("gemini-2.5-pro", "antigravity") == config.PROVIDERS["antigravity"]["strong"]
    assert config.resolve_model("gemini-2.5-flash", "antigravity") == config.PROVIDERS["antigravity"]["fast"]
    assert config.resolve_model("gemini-flash-latest", "claude") == config.PROVIDERS["claude"]["fast"]
    assert config.resolve_model("gemini-pro-latest", "chatgpt") == config.PROVIDERS["chatgpt"]["strong"]
    assert config.resolve_model("fast", "antigravity") == config.PROVIDERS["antigravity"]["fast"]


def test_schema_validation_multiple_srcset_and_quality():
    import pytest

    with pytest.raises(schema.SchemaError):
        schema.normalize_schema({"item_selector": "", "fields": []})
    with pytest.raises(schema.SchemaError):
        schema.normalize_schema({"item_selector": "div", "fields": [{"name": "x", "selector": "a", "type": "attr"}]})
    with pytest.raises(schema.SchemaError):
        schema.normalize_schema({"item_selector": "div[[[", "fields": [{"name": "x", "selector": "a", "type": "text"}]})

    norm = schema.normalize_schema({
        "item_selector": ".card",
        "fields": [
            {"name": "tags", "selector": ".tag", "type": "text", "multiple": True},
            {"name": "img", "selector": "img", "type": "attr", "attr": "srcset"},
        ],
    })
    html = (
        '<div class="card"><span class="tag">Py</span><span class="tag">Go</span>'
        '<span class="tag">Py</span><img srcset="/a.png 1x, /b.png 2x"></div>'
    )
    rows = schema.apply_schema(html, norm, "https://example.com/list")
    assert rows == [{"tags": "Py | Go", "img": "https://example.com/a.png"}]
    assert schema.quality([], norm) == {"count": 0, "fill_rate": 0.0, "filled_fields": 0, "ok": False}
    q = schema.quality(rows, norm)
    assert q["ok"] is True and q["count"] == 1 and q["fill_rate"] == 1.0


def test_structured_lenient_json_flatten_and_jaccard_filter():
    raw = '{"items": [{"id": 1, "tags": [1,2,3,4,5,6,7,8,9,10,11,12],},],}'
    parsed = structured._loads_lenient(raw)
    assert parsed is not None and parsed["items"][0]["id"] == 1
    flat = structured.flatten({"id": 1, "tags": list(range(15))})
    assert flat["tags"].startswith("0, 1, 2") and flat["tags"].endswith("14")

    # Low-overlap captured JSON responses should be rejected by the Jaccard < 0.4 filter
    good = [
        {"title": "Dev", "company": "Acme", "salary": "10k"},
        {"title": "QA", "company": "Beta", "salary": "8k"},
        {"title": "SRE", "company": "Gamma", "salary": "12k"},
    ]
    noise = [
        {"foo": 1, "bar": 2, "baz": 3},
        {"foo": 4, "bar": 5, "baz": 6},
        {"foo": 7, "bar": 8, "baz": 9},
    ]
    html = (
        f'<html><body>'
        f'<script type="application/json" data-mm-json="1">{json.dumps(good)}</script>'
        f'<script type="application/json" data-mm-json="1">{json.dumps(noise)}</script>'
        f'</body></html>'
    )
    rows = structured.rows_from_captured(html, good)
    assert len(rows) == 3 and all("title" in r for r in rows)


def test_htmltrim_repeat_collapse_and_max_chars():
    items = "".join(
        f'<div class="card"><h3>Job {i}</h3><a href="/j/{i}">Apply</a><span class="c1 c2 c3 c4 c5 c6 c7 c8">Tag</span></div>'
        for i in range(12)
    )
    trimmed = htmltrim.trim_html(f"<html><body><main>{items}</main></body></html>", max_chars=2500)
    assert len(trimmed) <= 2500
    assert trimmed.count('class="card"') <= htmltrim.KEEP_REPEATS + 1
    # Fallback on malformed/empty-like text does not crash
    plain = htmltrim.trim_html("plain text fallback", max_chars=10)
    assert len(plain) <= 10 and "plai" in plain


def test_fetch_validate_url_and_robots_overload(monkeypatch):
    import pytest

    assert fetch.validate_url("127.0.0.1:8080/jobs") == "http://127.0.0.1:8080/jobs"
    assert fetch.validate_url("service.local/list") == "http://service.local/list"
    assert fetch.validate_url("example.com/jobs") == "https://example.com/jobs"
    with pytest.raises(fetch.FetchError):
        fetch.validate_url("ftp://example.com/file")

    class _FakeResp:
        def __init__(self, status_code: int) -> None:
            self.status_code = status_code
            self.encoding = "utf-8"

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def iter_bytes(self):
            return iter(())

    monkeypatch.setattr(fetch.httpx, "stream", lambda *_a, **_kw: _FakeResp(503))
    rules = fetch.robots_rules("https://example.com/jobs", config.Settings())
    assert rules is not None and rules.disallow_all is True
    monkeypatch.setattr(fetch.httpx, "stream", lambda *_a, **_kw: _FakeResp(429))
    rules_429 = fetch.robots_rules("https://example.com/jobs", config.Settings())
    assert rules_429 is not None and rules_429.disallow_all is True
