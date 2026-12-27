"""Tests for Round 2 Wave 3: cancel/delete jobs, transient retry, accept_language, filtered export, and preview."""
from __future__ import annotations

import json
import threading

from fastapi.testclient import TestClient

# isort: split
from intelligent_web_scraper import cli, config, export, fetch, server
from intelligent_web_scraper.collect import ScrapeOptions
from intelligent_web_scraper.pipeline import Pipeline


def _ld_html() -> str:
    ld = json.dumps([
        {"@type": "JobPosting", "title": "Python Dev", "hiringOrganization": {"name": "Acme"}, "jobLocation": "Warsaw"},
        {"@type": "JobPosting", "title": "Go Engineer", "hiringOrganization": {"name": "Beta"}, "jobLocation": "Remote"},
    ])
    return f'<html><body><script type="application/ld+json">{ld}</script></body></html>'


def test_job_cancel_and_delete(db):
    ev = threading.Event()
    ev.set()
    pipe = Pipeline(db, settings=config.Settings(delay_s=0.0))
    jid = db.create_job("https://example.com/jobs", {})
    pipe.run(jid, ScrapeOptions(url="https://example.com/jobs", max_records=5, respect_robots=False), cancel_event=ev)
    job = db.get_job(jid)
    assert job is not None and job["status"] == "cancelled"

    app = server.create_app(db=db, pipeline=pipe)
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        running_id = db.create_job("https://example.com/r", {})
        db.update_job(running_id, status="running")
        assert c.delete(f"/api/jobs/{running_id}").status_code == 409
        assert c.post("/api/jobs/missing/cancel").status_code == 404
        assert c.delete("/api/jobs/missing").status_code == 404

        done_id = db.create_job("https://example.com/d", {})
        db.add_items(done_id, [{"title": "A"}])
        db.update_job(done_id, status="done")
        assert c.delete(f"/api/jobs/{done_id}").json() == {"deleted": True}
        assert db.get_job(done_id) is None and db.get_items(done_id) == []


def test_http_fetcher_retries_transient_status_with_retry_after_cap(monkeypatch):
    slept: list[float] = []
    attempts = 0

    class _FakeResp:
        def __init__(self, status_code: int, headers: dict[str, str], body: bytes) -> None:
            self.status_code = status_code
            self.headers = headers
            self.encoding = "utf-8"
            self.url = "https://example.com/jobs"
            self._body = body

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def iter_bytes(self):
            yield self._body

    def fake_stream(*_a, **_kw):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return _FakeResp(503, {"retry-after": "120"}, b"")
        if attempts == 2:
            return _FakeResp(502, {}, b"")
        return _FakeResp(200, {"content-type": "text/html"}, b"<html><body>OK</body></html>")

    fetcher = fetch.HttpFetcher(config.Settings(), sleep=slept.append, max_retries=2)
    try:
        monkeypatch.setattr(fetcher._client, "stream", fake_stream)
        page = fetcher.fetch("https://example.com/jobs")
        assert page.status == 200 and "OK" in page.html
        assert attempts == 3
        assert slept == [30.0, 6.0]
    finally:
        fetcher.close()


def test_accept_language_and_filtered_ordered_export(db, monkeypatch, tmp_path):
    monkeypatch.setenv("INTELLIGENT_WEB_SCRAPER_HOME", str(tmp_path))
    assert config.save_settings({"accept_language": "pl,en;q=0.9"}) == []
    assert config.get_settings().accept_language == "pl,en;q=0.9"
    assert config.save_settings({"accept_language": "bad\nlang"}) != []

    rows = [
        {"title": "Python Dev", "company": "Acme", "location": "Warsaw"},
        {"title": "Go Dev", "company": "Beta", "location": "Remote"},
    ]
    filtered = export.filter_and_order(rows, q="python", cols=["location", "title"])
    assert filtered == [{"location": "Warsaw", "title": "Python Dev"}]
    assert "location\ttitle\nWarsaw\tPython Dev" == export.to_tsv(filtered)

    app = server.create_app(db=db, pipeline=Pipeline(db))
    jid = db.create_job("https://example.com/jobs", {})
    db.add_items(jid, rows)
    db.update_job(jid, status="done")
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        resp = c.get(f"/api/jobs/{jid}/export?format=json&q=go&cols=location,title")
        assert resp.status_code == 200
        assert resp.json() == [{"location": "Remote", "title": "Go Dev"}]


def test_preview_api_and_cli_dry_run_use_zero_ai_calls(db, monkeypatch, capsys):
    class _FakeHTTP:
        tier = "http"

        def fetch(self, url: str) -> fetch.Page:
            return fetch.Page(url=url, html=_ld_html(), status=200, tier="http")

        def close(self) -> None:
            pass

    pipe = Pipeline(db, settings=config.Settings(delay_s=0.0), fetcher_factory=lambda _t, _s: _FakeHTTP())
    app = server.create_app(db=db, pipeline=pipe)
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        resp = c.post("/api/preview", json={"url": "https://example.com/jobs", "respect_robots": False})
        assert resp.status_code == 200
        data = resp.json()
        assert data["method"] == "json-ld" and data["total_on_page"] == 2 and data["needs_ai"] is False
        assert data["login_wall"] is None

    monkeypatch.setattr(cli, "warn_if_outdated", lambda: None)
    import intelligent_web_scraper.db as db_mod
    import intelligent_web_scraper.pipeline as pipe_mod

    monkeypatch.setattr(db_mod, "Database", lambda: db)
    orig_close = db.close
    monkeypatch.setattr(db, "close", lambda: None)
    monkeypatch.setattr(pipe_mod, "Pipeline", lambda _d: pipe)
    try:
        assert cli.main(["scrape", "https://example.com/jobs", "--no-robots", "--dry-run"]) == 0
        out = capsys.readouterr().out
        assert "Preview:" in out and "json-ld" in out and "0 AI calls" in out
    finally:
        monkeypatch.setattr(db, "close", orig_close)


def test_v041_verifier_regressions(db):
    import time

    # _run_job must not double-execute when runner.run raises TypeError internally.
    calls = 0

    class _BuggyPipe:
        def run(self, job_id, options, cancel_event=None):
            nonlocal calls
            calls += 1
            raise TypeError("internal bug")

    app = server.create_app(db=db, pipeline=_BuggyPipe())  # type: ignore[arg-type]
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        resp = c.post("/api/jobs", json={"url": "https://example.com/jobs", "max_records": 5})
        assert resp.status_code == 200
        time.sleep(0.15)
    assert calls == 1

    # Atomic cancel/delete helpers never overwrite done jobs or delete running jobs.
    done_id = db.create_job("https://example.com/done", {})
    db.update_job(done_id, status="done")
    assert db.cancel_queued_job(done_id) is False
    assert db.get_job(done_id)["status"] == "done"

    run_id = db.create_job("https://example.com/run", {})
    db.update_job(run_id, status="running")
    assert db.delete_finished_job(run_id) == "active"
    assert db.delete_finished_job("missing") == "not_found"

    # Finite float parsing, falsy filter_and_order values, \r stripping in to_tsv, ASCII retry-after.
    assert config._parse_float("inf", 1.5) == 1.5
    assert export.filter_and_order([{"n": 0, "ok": False}], q="0") == [{"n": 0, "ok": False}]
    assert export.filter_and_order([{"n": 0, "ok": False}], q="false") == [{"n": 0, "ok": False}]
    assert "\r" not in export.to_tsv([{"a": "line1\r\nline2"}])

    from types import SimpleNamespace

    assert fetch._retry_after_seconds(SimpleNamespace(headers={"retry-after": "²"}), 2.0) == 2.0  # type: ignore[arg-type]
