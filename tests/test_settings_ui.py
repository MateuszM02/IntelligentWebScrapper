"""Tests for GET/PUT /api/settings, persistence, env overrides, and write-only secret handling."""
from __future__ import annotations

import json

from fastapi.testclient import TestClient

from intelligent_web_scraper import config, server
from intelligent_web_scraper.pipeline import Pipeline


def test_settings_api_roundtrip_and_persistence(db, monkeypatch, tmp_path):
    monkeypatch.setenv("INTELLIGENT_WEB_SCRAPER_HOME", str(tmp_path))
    for env_name in config.ENV_MAP.values():
        monkeypatch.delenv(env_name, raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)

    app = server.create_app(db=db, pipeline=Pipeline(db))
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        page = c.get("/").text
        assert 'id="settings-card"' in page and 'id="settings-save"' in page

        initial = c.get("/api/settings").json()
        assert initial["values"]["model"] == "strong"
        assert initial["values"]["delay_s"] == 1.5
        assert initial["gemini_key_set"] is False

        resp = c.put("/api/settings", json={
            "values": {
                "provider": "gemini",
                "model": "fast",
                "delay_s": 0.75,
                "llm_timeout_s": 180,
                "http_timeout_s": 25.0,
                "scroll_pause_ms": 800,
                "sample_chars": 40000,
                "claude_bin": "claude",
                "codex_bin": "codex",
                "user_agent": "CustomUA/1.0",
            },
            "gemini_api_key": "test-secret-key-xyz",
        })
        assert resp.status_code == 200, resp.text
        body_text = resp.text
        # Secret MUST NEVER be echoed back in API responses
        assert "test-secret-key-xyz" not in body_text
        data = resp.json()
        assert data["values"]["provider"] == "gemini"
        assert data["values"]["model"] == "fast"
        assert data["values"]["delay_s"] == 0.75
        assert data["values"]["sample_chars"] == 40000
        assert data["gemini_key_set"] is True

        # Persisted cleanly on disk & reloaded via GET /api/settings
        saved_json = json.loads((tmp_path / "settings.json").read_text(encoding="utf-8"))
        assert saved_json["delay_s"] == 0.75 and saved_json["model"] == "fast"
        assert "test-secret-key-xyz" not in (tmp_path / "settings.json").read_text(encoding="utf-8")
        assert config.gemini_key() == "test-secret-key-xyz"

        reloaded = c.get("/api/settings").json()
        assert reloaded["values"]["delay_s"] == 0.75 and reloaded["gemini_key_set"] is True


def test_settings_api_rejects_invalid_values_and_reports_env_overrides(db, monkeypatch, tmp_path):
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
