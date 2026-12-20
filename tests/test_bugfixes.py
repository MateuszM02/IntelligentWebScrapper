"""Regression tests for audited IntelligentWebScrapper bugs (Iteration 1)."""
from __future__ import annotations

import json
import subprocess

from fastapi.testclient import TestClient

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
