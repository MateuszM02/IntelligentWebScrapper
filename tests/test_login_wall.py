"""Tests for zero-LLM login-wall detection, escalation modes, and persistent session management."""
from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

# isort: split
from intelligent_web_scraper import cli, config, crawl, fetch, server
from intelligent_web_scraper.collect import Collector, ScrapeOptions
from intelligent_web_scraper.extract import Extractor
from intelligent_web_scraper.pipeline import Pipeline


def _ld_page(prefix: str = "Dev") -> str:
    ld = json.dumps([
        {"@type": "JobPosting", "title": f"{prefix} 1", "hiringOrganization": {"name": "A"}, "jobLocation": "Warsaw"},
        {"@type": "JobPosting", "title": f"{prefix} 2", "hiringOrganization": {"name": "B"}, "jobLocation": "Krakow"},
    ])
    return f'<html><body><script type="application/ld+json">{ld}</script><a rel="next" href="/jobs?page=2">Next</a></body></html>'


def test_looks_like_login_wall_signals_and_false_positives():
    # 1. HTTP 401
    assert fetch.looks_like_login_wall("<html></html>", "https://example.com/jobs", "https://example.com/jobs", 401)
    # 2. Redirect from non-login URL to login path / subdomain
    assert fetch.looks_like_login_wall("<html></html>", "https://example.com/login?next=/jobs", "https://example.com/jobs")
    assert fetch.looks_like_login_wall("<html></html>", "https://accounts.example.com/start", "https://example.com/jobs")
    # 3. Password form on short page
    assert fetch.looks_like_login_wall('<form><input type="password" name="pw"></form>', "https://example.com/jobs")
    # 4. EN / PL auth-gate copy on short page
    assert fetch.looks_like_login_wall("<div>Please sign in to continue viewing offers.</div>", "https://example.com/jobs")
    assert fetch.looks_like_login_wall("<div>Zaloguj się, aby zobaczyć oferty.</div>", "https://example.com/jobs")
    # Negative: full listing page with header Sign-in modal/password input is NOT flagged
    big = "<html><body>" + ("<p>Senior Python developer job listing in Warsaw.</p>" * 80) + '<input type="password">Sign in to continue</body></html>'
    assert fetch.looks_like_login_wall(big, "https://example.com/jobs") is None
    # Negative: explicitly visiting a login URL itself is not flagged as a redirect
    assert fetch.looks_like_login_wall("<div>Welcome</div>", "https://example.com/login", "https://example.com/login") is None


def test_login_wall_fail_mode_exits_fast_with_zero_ai_calls(db, monkeypatch):
    monkeypatch.setattr(crawl, "has_saved_session", lambda: False)
    ai_calls = 0
    tiers_opened: list[str] = []

    def fake_gen(*_a, **_kw):
        nonlocal ai_calls
        ai_calls += 1
        return {}

    class _LoginFetcher:
        def __init__(self, tier: str) -> None:
            self.tier = tier
            self.visible = tier == "window"
            tiers_opened.append(tier)

        def fetch(self, url: str) -> fetch.Page:
            return fetch.Page(url="https://example.com/login", html='<form><input type="password"></form>', status=200, tier=self.tier)

        def close(self) -> None:
            pass

    opts = ScrapeOptions(url="https://example.com/jobs", max_records=10, respect_robots=False, login_mode="fail")
    job_id = db.create_job(opts.url, opts.to_json())
    collector = Collector(db, job_id, opts, None, lambda _m: None)
    extractor = Extractor(db, fake_gen, lambda _m: None)
    wc = crawl.WebCrawl(
        opts.url, opts, config.Settings(delay_s=0.0), collector, extractor,
        {}, lambda t, _s: _LoginFetcher(t), lambda _s: None, lambda _m: None,
    )
    with pytest.raises(fetch.LoginRequiredError, match="login"):
        wc.run()
    assert ai_calls == 0
    assert tiers_opened == ["http"]


def test_login_wall_window_escalation_and_page2_expiry(db, monkeypatch):
    monkeypatch.setattr(crawl, "_can_open_window", lambda: True)
    tiers_opened: list[str] = []

    class _TierFetcher:
        def __init__(self, tier: str) -> None:
            self.tier = tier
            self.visible = tier == "window"
            tiers_opened.append(tier)

        def fetch(self, url: str) -> fetch.Page:
            if self.tier in ("http", "browser"):
                return fetch.Page(url="https://example.com/signin", html="<form><input type='password'></form>", status=200, tier=self.tier)
            if "page=2" in url:
                return fetch.Page(url="https://example.com/login", html="<form><input type='password'></form>", status=200, tier="browser")
            return fetch.Page(url=url, html=_ld_page("Authed"), status=200, tier="browser")

        def close(self) -> None:
            pass

    logs: list[str] = []
    opts = ScrapeOptions(url="https://example.com/jobs", max_records=10, max_pages=3, respect_robots=False, login_mode="window")
    job_id = db.create_job(opts.url, opts.to_json())
    collector = Collector(db, job_id, opts, None, logs.append)
    extractor = Extractor(db, lambda *a, **k: {}, logs.append)
    wc = crawl.WebCrawl(
        opts.url, opts, config.Settings(delay_s=0.0), collector, extractor,
        {}, lambda t, _s: _TierFetcher(t), lambda _s: None, logs.append,
    )
    wc.run()
    assert tiers_opened == ["http", "browser", "window"]
    assert collector.total == 2
    assert any("after 1 page(s)" in m for m in logs)


def test_session_api_and_cli(db, monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("INTELLIGENT_WEB_SCRAPER_HOME", str(tmp_path))
    app = server.create_app(db=db, pipeline=Pipeline(db))
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        assert c.get("/api/session").json()["saved"] is False
        prof = fetch.browser_profile_dir()
        prof.mkdir(parents=True)
        (prof / "Cookies").write_text("mock", encoding="utf-8")
        assert c.get("/api/session").json()["saved"] is True
        assert cli.main(["session", "status", "--json"]) == 0
        assert json.loads(capsys.readouterr().out)["saved"] is True
        assert c.delete("/api/session").json()["cleared"] is True
        assert c.get("/api/session").json()["saved"] is False
        assert cli.main(["session", "clear"]) == 0
