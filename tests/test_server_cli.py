from __future__ import annotations

import time

from fastapi.testclient import TestClient

from intelligent_web_scraper.cli import main
from intelligent_web_scraper.pipeline import Pipeline
from intelligent_web_scraper.config import get_settings
from intelligent_web_scraper.server import create_app


def client(db):
    app = create_app(db=db, pipeline=Pipeline(db, get_settings(), sleep=lambda s: None))
    return TestClient(app, base_url="http://127.0.0.1:8765")


def wait_done(c, job_id, timeout=20):
    end = time.time() + timeout
    while time.time() < end:
        job = c.get(f"/api/jobs/{job_id}").json()
        if job["status"] in ("done", "error"):
            return job
        time.sleep(0.1)
    raise AssertionError("job did not finish")


def test_full_flow_through_api(db, site, fake_claude):
    with client(db) as c:
        assert "IntelligentWebScraper" in c.get("/").text
        health = c.get("/api/health").json()
        assert health["llm"]["ok"] is True
        r = c.post("/api/jobs", json={"url": f"{site}/jobs", "max_records": 100, "max_pages": 2})
        job = wait_done(c, r.json()["id"])
        assert job["status"] == "done" and len(job["items"]) == 8
        jid = job["id"]
        assert c.get("/api/jobs").json()[0]["id"] == jid

        csv_resp = c.get(f"/api/jobs/{jid}/export?format=csv")
        assert csv_resp.headers["content-type"].startswith("text/csv")
        assert "Python Developer 1" in csv_resp.content.decode("utf-8-sig")
        assert c.get(f"/api/jobs/{jid}/export?format=xlsx").content[:2] == b"PK"
        assert c.get(f"/api/jobs/{jid}/export?format=exe").status_code == 400
        assert c.get("/api/jobs/nope").status_code == 404

        key = c.get("/api/schemas").json()[0]["key"]
        assert c.delete("/api/schemas", params={"key": key}).json() == {"deleted": True}


def test_rejects_bad_input(db):
    with client(db) as c:
        assert c.post("/api/jobs", json={"url": "ftp://x.test", "max_records": 10}).status_code == 400
        assert c.post("/api/jobs", json={"url": "https://x.test", "max_records": 10, "max_pages": 9999}).status_code == 422
        assert c.post("/api/jobs", json={"url": "https://x.test"}).status_code == 422          # record count is required
        assert c.post("/api/jobs", json={"url": "https://x.test", "max_records": 0}).status_code == 422


def test_blocks_foreign_hosts_and_origins(db):
    app = create_app(db=db, pipeline=Pipeline(db, get_settings()))
    with TestClient(app, base_url="http://evil.example") as c:       # DNS rebinding
        assert c.get("/api/jobs").status_code == 403
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:     # cross-site request
        r = c.post("/api/jobs", json={"url": "https://x.test"}, headers={"Origin": "https://evil.example"})
        assert r.status_code == 403
        assert c.get("/api/jobs").status_code == 200


def test_stale_jobs_are_closed_on_startup(db):
    job_id = db.create_job("https://x.test", {})
    db.update_job(job_id, status="running")
    create_app(db=db, pipeline=Pipeline(db, get_settings()))
    assert db.get_job(job_id)["status"] == "error"


def test_cli_scrape_writes_file(site, fake_claude, tmp_path, capsys):
    out = tmp_path / "jobs.json"
    code = main(["scrape", f"{site}/jobs", "-n", "100", "--max-pages", "1", "--format", "json", "-o", str(out)])
    assert code == 0 and out.exists()
    assert "4 items" in capsys.readouterr().out


def test_cli_scrape_reports_failure(site, fake_claude, capsys):
    fake_claude.set_mode("fail")
    assert main(["scrape", f"{site}/jobs", "-n", "10"]) == 1
    assert "Claude CLI" in capsys.readouterr().err


def test_cli_scrape_requires_a_record_count(site, capsys):
    import pytest  # noqa: PLC0415

    for args in ([], ["-n", "0"], ["-n", "lots"], ["-n", "5", "--max-pages", "0"]):
        with pytest.raises(SystemExit) as exc:
            main(["scrape", f"{site}/jobs", *args])
        assert exc.value.code == 2, args
    assert "--max-records" in capsys.readouterr().err


def test_cli_doctor_runs(fake_claude, capsys):
    main(["doctor"])
    out = capsys.readouterr().out
    assert "Claude CLI" in out and "Browser tier" in out


def test_cli_provider_is_stored_and_kept_by_installers(monkeypatch, capsys):
    monkeypatch.delenv("INTELLIGENT_WEB_SCRAPER_PROVIDER", raising=False)
    assert main(["provider", "--show"]) == 0 and capsys.readouterr().out.strip() == ""
    assert main(["provider", "gemini"]) == 2
    assert main(["provider", "chatgpt"]) == 0
    assert get_settings().provider == "chatgpt"
    monkeypatch.setenv("INTELLIGENT_WEB_SCRAPER_PROVIDER", "antigravity")
    assert main(["provider", "--setup"]) == 0                    # the installer's environment variable wins
    monkeypatch.delenv("INTELLIGENT_WEB_SCRAPER_PROVIDER")
    capsys.readouterr()
    assert main(["provider", "--setup"]) == 0                    # a later reinstall keeps it
    assert "Antigravity" in capsys.readouterr().out and get_settings().provider == "antigravity"
    import intelligent_web_scraper.cli as cli  # noqa: PLC0415

    answers = iter(["openai", "2"])                               # a person picks from the list
    monkeypatch.setattr(cli, "_interactive", lambda: True)
    monkeypatch.setattr("builtins.input", lambda prompt: next(answers))
    assert main(["provider"]) == 0 and get_settings().provider == "chatgpt"


def test_cli_ask_answers_other_programs_in_json(fake_claude, monkeypatch, capsys):
    import io  # noqa: PLC0415
    import json  # noqa: PLC0415

    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO('REQUESTED: ["pay", "żółw"]'.encode())))
    assert main(["ask", "--model", "fast", "--system", "Be brief."]) == 0
    out = capsys.readouterr().out
    assert out.isascii() and json.loads(out) == {
        "model": "haiku", "text": '{"pay": ["salary"], "\\u017c\\u00f3\\u0142w": []}',
        "usage": {"input_tokens": 10, "output_tokens": 5}}
    assert "żółw" in fake_claude.last_stdin
    argv = fake_claude.last_argv
    assert argv[argv.index("--system-prompt") + 1] == "Be brief."
    fake_claude.set_mode("fail")
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(b"x")))
    assert main(["ask"]) == 1 and "Claude CLI failed" in capsys.readouterr().err


def test_cli_help_lists_all_subcommands_and_flags(capsys):
    import pytest  # noqa: PLC0415

    with pytest.raises(SystemExit) as exc:
        main(["--help"])
    assert exc.value.code == 0
    out = capsys.readouterr().out
    for token in ("--version", "serve", "scrape", "links", "setup", "doctor", "provider", "ask"):
        assert token in out
