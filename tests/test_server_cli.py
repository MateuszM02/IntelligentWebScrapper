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
        assert health["claude_cli"]["ok"] is True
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
