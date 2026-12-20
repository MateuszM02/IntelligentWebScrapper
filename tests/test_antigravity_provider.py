"""Tests for the Antigravity CLI (`agy`) provider (Google Pro pool)."""
from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest

from intelligent_web_scraper import cli, config, llm


def _make_fake_agy(bin_dir: Path, log_file: Path, *, logged_in: bool = True, fail: bool = False) -> Path:
    exe = bin_dir / "agy"
    script = f"""#!/usr/bin/env python3
import json, os, sys
from pathlib import Path

log_file = Path({str(log_file)!r})
argv = sys.argv[1:]
settings_payload = None
if "--settings" in argv:
    idx = argv.index("--settings")
    if idx + 1 < len(argv):
        settings_payload = json.loads(Path(argv[idx + 1]).read_text(encoding="utf-8"))
with log_file.open("a", encoding="utf-8") as f:
    f.write(json.dumps({{
        "argv": argv,
        "settings": settings_payload,
        "has_gemini_key": "GEMINI_API_KEY" in os.environ,
        "has_google_key": "GOOGLE_API_KEY" in os.environ,
        "cwd": os.getcwd(),
    }}) + "\\n")

if argv[:2] == ["login", "--status"]:
    sys.exit(0 if {logged_in!r} else 1)

stdin_data = sys.stdin.read()
with log_file.open("a", encoding="utf-8") as f:
    f.write("STDIN:" + stdin_data.strip() + "\\n")

if {fail!r}:
    print(json.dumps({{
        "event": "result",
        "result": {{"status": "ERROR", "response": "", "error": "quota exhausted"}},
    }}))
    sys.exit(1)

print(json.dumps({{"event": "init", "conversation_id": "abc"}}))
print(json.dumps({{"event": "step_update", "step_update": {{"state": "DONE"}}}}))
print(json.dumps({{
    "event": "result",
    "result": {{
        "status": "SUCCESS",
        "response": '{{"ok": true, "pool": "antigravity"}}',
        "usage": {{"input_tokens": 120, "cache_read_tokens": 80, "output_tokens": 25}},
    }},
}}))
"""
    exe.write_text(script, encoding="utf-8")
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    return exe


def test_antigravity_provider_executes_isolated_stream_json_and_strips_api_keys(monkeypatch, tmp_path):
    monkeypatch.setenv("INTELLIGENT_WEB_SCRAPER_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("GEMINI_API_KEY", "free-tier-key-should-not-pass")
    monkeypatch.setenv("GOOGLE_API_KEY", "google-key-should-not-pass")

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log_file = tmp_path / "agy.log"
    _make_fake_agy(bin_dir, log_file, logged_in=True, fail=False)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")

    assert cli.main(["provider", "antigravity"]) == 0
    assert config.stored_provider() == "antigravity"

    settings = config.get_settings()
    ok, detail = llm.status(settings)
    assert ok is True
    assert "Antigravity" in detail

    with llm.track_usage() as bucket:
        reply, usage, used_model = llm.complete("hello", model="fast", system="Reply JSON", settings=settings)

    assert json.loads(reply) == {"ok": True, "pool": "antigravity"}
    assert used_model == config.PROVIDERS["antigravity"]["fast"]
    assert usage == {"input_tokens": 200, "output_tokens": 25}
    assert bucket == {"calls": 1, "input_tokens": 200, "output_tokens": 25}

    lines = log_file.read_text(encoding="utf-8").splitlines()
    inv_info = json.loads(lines[1])
    assert "--input-format" in inv_info["argv"] and "stream-json" in inv_info["argv"]
    assert "--output-format" in inv_info["argv"]
    assert "--disable-slash-commands" in inv_info["argv"]
    assert "--mode" not in inv_info["argv"]
    assert inv_info["settings"] == {"toolPermission": "strict", "notifications": False}
    assert "--model" in inv_info["argv"] and used_model in inv_info["argv"]
    assert inv_info["has_gemini_key"] is False
    assert inv_info["has_google_key"] is False


def test_antigravity_provider_reports_logged_out_and_errors_cleanly(monkeypatch, tmp_path):
    monkeypatch.setenv("INTELLIGENT_WEB_SCRAPER_HOME", str(tmp_path / "home"))
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log_file = tmp_path / "agy.log"
    _make_fake_agy(bin_dir, log_file, logged_in=False, fail=True)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")

    settings = config.Settings(provider="antigravity")
    ok, detail = llm.status(settings)
    assert ok is False
    assert "agy login" in detail

    with pytest.raises(llm.LLMError, match="quota exhausted"):
        llm.complete("hello", settings=settings)
