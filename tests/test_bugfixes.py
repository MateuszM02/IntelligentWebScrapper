"""Regression tests for audited IntelligentWebScrapper bugs (Iteration 1)."""
from __future__ import annotations

import json
import subprocess

from intelligent_web_scraper import cli, config, llm, localfiles, server
from intelligent_web_scraper.pipeline import Pipeline


def test_bug1_invalid_env_vars_do_not_crash_get_settings_and_store_provider_preserves_other_keys(monkeypatch, tmp_path):
    monkeypatch.setenv("INTELLIGENT_WEB_SCRAPER_HOME", str(tmp_path))
    monkeypatch.setenv("INTELLIGENT_WEB_SCRAPER_DELAY", "not-a-float")
    monkeypatch.setenv("INTELLIGENT_WEB_SCRAPER_LLM_TIMEOUT", "")
    monkeypatch.setenv("INTELLIGENT_WEB_SCRAPER_SCROLL_PAUSE_MS", "-10")
    s = config.get_settings()
    assert s.delay_s == 1.5 and s.llm_timeout_s == 300 and s.scroll_pause_ms == 1200

    # store_provider preserves other saved settings instead of wiping settings.json
    (tmp_path / "settings.json").write_text(json.dumps({"provider": "claude", "delay_s": 2.5}), encoding="utf-8")
    config.store_provider("antigravity")
    saved = json.loads((tmp_path / "settings.json").read_text(encoding="utf-8"))
    assert saved == {"provider": "antigravity", "delay_s": 2.5}


def test_bug2_pipeline_reads_live_settings_when_unpinned_and_server_guards_headers(db, monkeypatch, tmp_path):
    monkeypatch.setenv("INTELLIGENT_WEB_SCRAPER_HOME", str(tmp_path))
    monkeypatch.delenv("INTELLIGENT_WEB_SCRAPER_PROVIDER", raising=False)
    config.store_provider("claude")
    pipe = Pipeline(db)
    assert pipe.settings.provider == "claude"
    config.store_provider("antigravity")
    assert pipe.settings.provider == "antigravity"

    from fastapi.testclient import TestClient

    app = server.create_app(db=db, pipeline=pipe)
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        # Case-insensitive & trailing-slash Origin for same local host is allowed
        r_ok = c.get("/api/jobs", headers={"Origin": "http://127.0.0.1:8765/"})
        assert r_ok.status_code == 200
        # Non-numeric Content-Length returns 400 instead of 500
        r_bad = c.post("/api/upload?name=test.txt", content=b"hello", headers={"Content-Length": "abc"})
        assert r_bad.status_code == 400


def test_bug3_llm_token_accounting_tolerates_none_values(monkeypatch):
    def fake_run(cmd, stdin_text, s, name, cwd=None, env=None):
        stdout = json.dumps({"result": '{"ok": true}', "usage": {"input_tokens": 12, "cache_read_input_tokens": None, "output_tokens": None}})
        return subprocess.CompletedProcess(cmd, 0, stdout=stdout, stderr="")

    monkeypatch.setattr(llm, "_cli", lambda s: ("/bin/fake", "Claude CLI"))
    monkeypatch.setattr(llm, "_run", fake_run)
    text, usage = llm._claude("hi", "sonnet", "sys", config.Settings(provider="claude"))
    assert text == '{"ok": true}' and usage == {"input_tokens": 12, "output_tokens": 0}


def test_bug4_split_long_chunks_oversized_single_line():
    giant = "x" * 2500
    chunks = localfiles._split_long(giant, max_chars=1000)
    assert len(chunks) == 3 and all(len(c) <= 1000 for c in chunks) and "".join(chunks) == giant


def test_bug5_bare_port_and_no_browser_flags_default_to_serve(monkeypatch):
    seen = []
    monkeypatch.setattr(cli, "cmd_serve", lambda args: (seen.append((args.port, args.no_browser)), 0)[1])
    monkeypatch.setattr(cli, "warn_if_outdated", lambda: None)
    assert cli.main(["--port", "9123", "--no-browser"]) == 0
    assert seen == [(9123, True)]


def test_wave1_security_and_robustness_regressions(db, monkeypatch, tmp_path):
    import io
    import zipfile

    import pytest
    from fastapi.testclient import TestClient
    from lxml import html as lxml_html
    from openpyxl import load_workbook

    # 1. Zip Slip rejected
    buf = io.BytesIO()
    from intelligent_web_scraper import export, pagination, schema, updates
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("../escape.txt", "pwned")
    buf.seek(0)
    with zipfile.ZipFile(buf) as zf, pytest.raises(ValueError, match="unsafe path"):
        updates._safe_extract_zip(zf, tmp_path / "ext")

    # 2. Cross-host and mixed-case javascript: next_page rejected
    doc = lxml_html.fromstring('<a class="nxt" href="https://evil.example/p2">Next</a><a class="js" href="JavaScript:alert(1)">Next</a>')
    assert pagination._usable_attr(doc.cssselect(".nxt")[0], "href", "https://good.example/p1") is None
    assert pagination._usable_attr(doc.cssselect(".js")[0], "href", "https://good.example/p1") is None

    # 3. CSV header formula neutralization & XLSX header/nested values
    rows = [{"=CMD()": ["a", "b"], "nested": {"k": 1}}]
    csv_text = export.to_csv(rows).decode("utf-8-sig")
    assert csv_text.startswith("'=CMD(),nested")
    wb = load_workbook(io.BytesIO(export.to_xlsx(rows)))
    ws = wb.active
    assert ws["A1"].data_type == "s" and ws["A2"].value == '["a", "b"]' and ws["B2"].value == '{"k": 1}'

    # 4. Empty / malformed HTML returns [] in apply_schema; uppercase JavaScript: untouched
    s = {"item_selector": "div", "fields": [{"name": "url", "selector": "a", "type": "attr", "attr": "href", "multiple": False}]}
    assert schema.apply_schema("", s, "https://example.com") == []
    assert schema.apply_schema("<div><a href='JavaScript:void(0)'>x</a></div>", s, "https://example.com") == [{"url": "JavaScript:void(0)"}]

    # 5. Security headers on localhost server & upload control-char rejection
    monkeypatch.setenv("INTELLIGENT_WEB_SCRAPER_HOME", str(tmp_path))
    app = server.create_app(db=db, pipeline=Pipeline(db))
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        resp = c.get("/api/jobs")
        assert resp.headers["x-content-type-options"] == "nosniff"
        assert resp.headers["x-frame-options"] == "DENY"
        assert resp.headers["referrer-policy"] == "no-referrer"
        assert "default-src 'self'" in resp.headers["content-security-policy"]
        assert c.post("/api/upload?name=bad%00.txt", content=b"hi").status_code == 400

    # 6. Claude & Codex strip metered API keys from subprocess env
    seen_envs: list[dict[str, str]] = []

    def fake_run(cmd, stdin_text, s_obj, name, cwd=None, env=None):
        seen_envs.append(dict(env or {}))
        return subprocess.CompletedProcess(cmd, 0, stdout='{"result":"ok","usage":{}}', stderr="")

    monkeypatch.setenv("ANTHROPIC_API_KEY", "secret-a")
    monkeypatch.setenv("OPENAI_API_KEY", "secret-o")
    monkeypatch.setattr(llm, "_cli", lambda s_obj: ("/bin/fake", "CLI"))
    monkeypatch.setattr(llm, "_run", fake_run)
    llm._claude("hi", "sonnet", "sys", config.Settings(provider="claude"))
    assert "ANTHROPIC_API_KEY" not in seen_envs[-1]

    def fake_codex(cmd, stdin_text, s_obj, name, cwd=None, env=None):
        seen_envs.append(dict(env or {}))
        (cwd / "reply.txt").write_text("ok", encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, stdout='{"type":"turn.completed","usage":{}}', stderr="")

    monkeypatch.setattr(llm, "_run", fake_codex)
    llm._codex("hi", "gpt-6.2-sol", "sys", config.Settings(provider="chatgpt"))
    assert "OPENAI_API_KEY" not in seen_envs[-1]

    # 7. Pipeline persists usage_json even on job error & closes all fetchers even if one .close() fails
    closed: list[str] = []

    class _BadFetcher:
        def __init__(self, tag: str) -> None:
            self.tag = tag

        def fetch(self, _url: str):
            from intelligent_web_scraper.fetch import Page

            return Page(url="https://example.com", html="<html><body><div id='__next'></div></body></html>", status=200, tier=self.tag)

        def close(self) -> None:
            closed.append(self.tag)
            if self.tag == "http":
                raise RuntimeError("boom")

    def bad_factory(tier: str, _settings, **_kw):
        return _BadFetcher(tier)

    from intelligent_web_scraper.pipeline import ScrapeOptions

    pipe = Pipeline(db, settings=config.Settings(provider="claude"), fetcher_factory=bad_factory)
    job_id = db.create_job("https://example.com", {})
    pipe.run(job_id, ScrapeOptions(url="https://example.com", max_records=5, respect_robots=False))
    job = db.get_job(job_id)
    assert job is not None and job["status"] == "error" and job["usage"] == {"calls": 0, "input_tokens": 0, "output_tokens": 0}
    assert "http" in closed and "browser" in closed and len(closed) == 2

    # 8. CLI ask rejects arbitrary model name outside enum + server rejects non-string preset name
    monkeypatch.setattr(cli, "get_settings", lambda: config.Settings(provider="antigravity"))
    monkeypatch.setattr(cli, "warn_if_outdated", lambda: None)
    assert cli.main(["ask", "--model", "not-a-real-model"]) == 2
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        assert c.post("/api/presets", json={"name": 123, "url": "https://example.com"}).status_code == 400


def test_wave2_token_and_latency_regressions(monkeypatch, tmp_path):
    from intelligent_web_scraper import collect, updates

    # 1. match_fields routes to "fast" tier instead of default "strong"
    seen_models: list[str | None] = []

    def fake_complete(text, model=None, system=llm.SYSTEM, settings=None):
        seen_models.append(model)
        return '{"pay": ["salary"]}', {"input_tokens": 5, "output_tokens": 3}, "mock-fast"

    monkeypatch.setattr(llm, "complete", fake_complete)
    assert llm.match_fields(["pay"], ["title", "salary"]) == {"pay": ["salary"]}
    assert seen_models == ["fast"]

    # 2. Collector._resolve_fields skips re-asking when no new columns appear (and checks new columns)
    calls: list[list[str]] = []

    def fake_match(names: list[str], cols: list[str]) -> dict[str, list[str]]:
        calls.append(list(names))
        return {n: ["salary"] if n == "pay" and "salary" in cols else [] for n in names}

    class _MemDB:
        def clear_items(self, job_id: str) -> None:
            pass

        def add_items(self, job_id: str, rows: list[dict]) -> None:
            pass

    opts = collect.ScrapeOptions(url="https://example.com", fields=["pay"], exclude=[], field_match="llm", max_records=10)
    collector = collect.Collector(_MemDB(), "j1", opts, fake_match, lambda _: None)
    collector.add([{"title": "A", "salary": "1"}])
    collector.add([{"title": "B", "salary": "2"}])
    assert calls == [["pay"]]

    # 3. _browser_status_cached avoids repeated Playwright checks within TTL
    probes = 0

    def fake_browser_status():
        nonlocal probes
        probes += 1
        return {"ok": True, "detail": "cached test"}

    monkeypatch.setattr(server, "_browser_status", fake_browser_status)
    with server._STATUS_LOCK:
        server._browser_cache.update(at=0.0, value=None)
    assert server._browser_status_cached()["ok"] is True
    assert server._browser_status_cached()["ok"] is True
    assert probes == 1

    # 4. updates.check() (auto mode) caches github_version on disk within TTL
    monkeypatch.setenv("INTELLIGENT_WEB_SCRAPER_HOME", str(tmp_path))
    monkeypatch.delenv("INTELLIGENT_WEB_SCRAPER_NO_UPDATE_CHECK", raising=False)
    folder = tmp_path / "repo"
    (folder / "src" / "intelligent_web_scraper").mkdir(parents=True)
    (folder / "src" / "intelligent_web_scraper" / "__init__.py").write_text('__version__ = "0.1.0"\n', encoding="utf-8")
    gh_calls = 0

    def fake_gh(_folder):
        nonlocal gh_calls
        gh_calls += 1
        return "99.0.0"

    monkeypatch.setattr(updates, "installed_from", lambda: folder)
    monkeypatch.setattr(updates, "github_version", fake_gh)
    assert updates.check().github_version == "99.0.0"
    assert updates.check().github_version == "99.0.0"
    assert gh_calls == 1


def test_wave3_hot_loop_and_parser_regressions(monkeypatch):
    from intelligent_web_scraper import fetch, links, pagination

    # 1. looks_like_bot_check short-circuits before visible_text_len when no bot-check marker exists
    def fail_parse(_html):
        raise AssertionError("visible_text_len should not be called on clean HTML")

    monkeypatch.setattr(fetch, "visible_text_len", fail_parse)
    assert fetch.looks_like_bot_check("<html><body><p>Normal page</p></body></html>") is False

    # 2. looks_unfinished detects load-more and pager controls in one pass
    assert pagination.looks_unfinished('<button>Load more</button>') is True
    assert pagination.looks_unfinished('<ul><li><button>1</button></li><li><button>2</button></li><li><button>3</button></li></ul>') is True
    assert pagination.looks_unfinished('<main><p>Plain text</p></main>') is False
    assert pagination.looks_unfinished('') is False

    # 3. Zero-copy raw_decode ignores leading decoy braces/brackets
    chatter = "{bad {not json " * 20 + '{"ok": 1}'
    assert llm.extract_json_object(chatter) == {"ok": 1}
    assert llm.extract_json_array("[bad " * 10 + '[{"a": 1}]') == [{"a": 1}]

    # 4. learn_link_pattern still finds pattern with URL-encoded hrefs
    rows = [{"id": str(i), "slug": f"item-{i}"} for i in range(1000, 1050)]
    hrefs = [f"https://example.com/jobs/{i}-item-{i}?q=a%20b" for i in range(1000, 1050)]
    assert links.learn_link_pattern(rows, hrefs, []) == "https://example.com/jobs/{id}-{slug}?q=a b"
