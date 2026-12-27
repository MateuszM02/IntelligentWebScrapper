"""Tests for GET/PUT /api/settings, persistence, env overrides, and write-only secret handling."""
from __future__ import annotations

import json

from intelligent_web_scraper import config, server
from intelligent_web_scraper.pipeline import Pipeline


def test_settings_api_roundtrip_and_persistence(db, monkeypatch, tmp_path):
    from fastapi.testclient import TestClient

    monkeypatch.setenv("INTELLIGENT_WEB_SCRAPER_HOME", str(tmp_path))
    for env_name in config.ENV_MAP.values():
        monkeypatch.delenv(env_name, raising=False)

    app = server.create_app(db=db, pipeline=Pipeline(db))
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        page = c.get("/").text
        assert 'id="settings-card"' in page and 'id="settings-save"' in page
        assert "gemini_api_key" not in page and 'value="gemini"' not in page

        initial = c.get("/api/settings").json()
        assert initial["values"]["model"] == "strong"
        assert initial["values"]["delay_s"] == 1.5
        assert "gemini" not in initial["providers"]
        assert "antigravity" in initial["providers"]

        resp = c.put("/api/settings", json={
            "values": {
                "provider": "antigravity",
                "model": "fast",
                "delay_s": 0.75,
                "llm_timeout_s": 180,
                "http_timeout_s": 25.0,
                "scroll_pause_ms": 800,
                "sample_chars": 40000,
                "claude_bin": "claude",
                "codex_bin": "codex",
                "agy_bin": "agy",
                "user_agent": "CustomUA/1.0",
            },
        })
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["values"]["provider"] == "antigravity"
        assert data["values"]["model"] == "fast"
        assert data["values"]["delay_s"] == 0.75
        assert data["values"]["sample_chars"] == 40000

        # Persisted cleanly on disk & reloaded via GET /api/settings
        saved_json = json.loads((tmp_path / "settings.json").read_text(encoding="utf-8"))
        assert saved_json["delay_s"] == 0.75 and saved_json["model"] == "fast"

        reloaded = c.get("/api/settings").json()
        assert reloaded["values"]["delay_s"] == 0.75 and reloaded["values"]["provider"] == "antigravity"


def test_settings_api_rejects_invalid_values_and_reports_env_overrides(db, monkeypatch, tmp_path):
    from fastapi.testclient import TestClient

    monkeypatch.setenv("INTELLIGENT_WEB_SCRAPER_HOME", str(tmp_path))
    monkeypatch.setenv("INTELLIGENT_WEB_SCRAPER_DELAY", "3.0")

    app = server.create_app(db=db, pipeline=Pipeline(db))
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        s = c.get("/api/settings").json()
        assert s["values"]["delay_s"] == 3.0
        assert s["env_overrides"]["delay_s"] == "INTELLIGENT_WEB_SCRAPER_DELAY"

        bad = c.put("/api/settings", json={"values": {"provider": "unknown-ai", "delay_s": -5, "sample_chars": 10}})
        assert bad.status_code == 400
        assert not (tmp_path / "settings.json").exists()


def test_settings_model_enum_agy_bin_and_strict_text_validation(db, monkeypatch, tmp_path):
    from fastapi.testclient import TestClient

    monkeypatch.setenv("INTELLIGENT_WEB_SCRAPER_HOME", str(tmp_path))
    for env_name in config.ENV_MAP.values():
        monkeypatch.delenv(env_name, raising=False)

    app = server.create_app(db=db, pipeline=Pipeline(db))
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        page = c.get("/").text
        assert '<select id="cfg-model">' in page
        assert '<input id="cfg-model"' not in page

        initial = c.get("/api/settings").json()
        assert "antigravity" in initial["allowed_models"]
        assert "gemini-4-hydrogen-low" in initial["allowed_models"]["antigravity"]

        # Non-default agy_bin persists and honors env override
        ok = c.put("/api/settings", json={"values": {"provider": "antigravity", "model": "gemini-4-hydrogen-low", "agy_bin": "/opt/bin/agy"}})
        assert ok.status_code == 200, ok.text
        assert c.get("/api/settings").json()["values"]["agy_bin"] == "/opt/bin/agy"
        monkeypatch.setenv("INTELLIGENT_WEB_SCRAPER_AGY_BIN", "/env/bin/agy")
        assert c.get("/api/settings").json()["values"]["agy_bin"] == "/env/bin/agy"

        # Arbitrary model text, unknown key, shell metacharacters, and control chars are rejected
        for bad_values in (
            {"provider": "antigravity", "model": "arbitrary-fake-model"},
            {"provider": "antigravity", "model": "haiku"},
            {"unknown_key": "value"},
            {"claude_bin": "claude; rm -rf /"},
            {"user_agent": "UA\nX-Injected: 1"},
        ):
            resp = c.put("/api/settings", json={"values": bad_values})
            assert resp.status_code == 400, (bad_values, resp.text)

        # Strict job & preset text validation returns clean 4xx without crashing server
        bad_job = c.post("/api/jobs", json={"url": "https://example.com\nfoo", "max_records": 5})
        assert bad_job.status_code == 422
        bad_fields = c.post("/api/jobs", json={"url": "https://example.com", "max_records": 5, "fields": ["  "]})
        assert bad_fields.status_code == 422
        bad_preset = c.post("/api/presets", json={"name": "ok", "url": "https://example.com", "fields": ["title\tbad"]})
        assert bad_preset.status_code == 400
        assert c.get("/api/health").status_code == 200
