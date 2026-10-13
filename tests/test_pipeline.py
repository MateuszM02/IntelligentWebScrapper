from __future__ import annotations

from mm_scraper.config import get_settings
from mm_scraper.fetch import BrowserUnavailable, FetchError, HttpFetcher, Page
from mm_scraper.pipeline import Pipeline, ScrapeOptions

from conftest import listing_html


def run(db, url, fetcher_factory=None, **kw):
    opts = ScrapeOptions(url=url, respect_robots=kw.pop("respect_robots", True), **kw)
    job_id = db.create_job(url, opts.to_json())
    kwargs = {"fetcher_factory": fetcher_factory} if fetcher_factory else {}
    Pipeline(db, get_settings(), sleep=lambda s: None, **kwargs).run(job_id, opts)
    return db.get_job(job_id), db.get_items(job_id)


def test_jsonld_needs_no_llm(db, site, fake_claude):
    job, items = run(db, f"{site}/ld")
    assert job["status"] == "done" and job["method"] == "json-ld"
    assert [i["title"] for i in items] == ["Data Engineer", "ML Engineer"]
    assert fake_claude.calls == 0


def test_one_claude_call_then_cached_schema_reused(db, site, fake_claude):
    job, items = run(db, f"{site}/jobs", max_pages=5)
    assert job["status"] == "done" and job["method"] == "schema-new"
    assert len(items) == 12                                  # 3 pages x 4, paginated
    assert items[0]["title"] == "Python Developer 1"
    assert items[-1]["title"] == "Python Developer 12"
    assert fake_claude.calls == 1
    assert db.list_schemas()[0]["key"].endswith("/jobs")

    # Same site and page type: schema comes from the cache, Claude is NOT called again.
    job2, items2 = run(db, f"{site}/jobs?page=2", max_pages=1)
    assert job2["method"] == "schema" and len(items2) == 4
    assert fake_claude.calls == 1


def test_max_pages_limits_crawl(db, site, fake_claude):
    _, items = run(db, f"{site}/jobs", max_pages=2)
    assert len(items) == 8


def test_field_include_and_exclude(db, site, fake_claude):
    _, items = run(db, f"{site}/jobs", max_pages=1, fields=["title", "salary", "url"])
    assert list(items[0]) == ["title", "salary", "url"]
    _, items = run(db, f"{site}/jobs", max_pages=1, exclude=["location", "company"])
    assert set(items[0]) == {"title", "url", "salary"}


def test_weak_schema_is_retried_with_feedback(db, site, fake_claude):
    fake_claude.set_mode("bad_then_good")
    job, items = run(db, f"{site}/jobs", max_pages=1)
    assert job["status"] == "done" and len(items) == 4
    assert fake_claude.calls == 2
    assert "YOUR PREVIOUS ATTEMPT FAILED" in fake_claude.last_stdin


def test_hopeless_schema_fails_cleanly(db, site, fake_claude):
    fake_claude.set_mode("bad")
    job, items = run(db, f"{site}/jobs")
    assert job["status"] == "error" and items == []
    assert "Could not extract" in job["error"]
    assert db.list_schemas() == []                           # a bad schema is never cached


def test_broken_cached_schema_is_regenerated(db, site, fake_claude):
    run(db, f"{site}/jobs", max_pages=1)
    cached = db.list_schemas()[0]["key"]
    db.save_schema(cached, {"item_selector": "div.old-layout", "fields": [
        {"name": "title", "selector": "h2", "type": "text", "multiple": False}], "next_page": None})
    job, items = run(db, f"{site}/jobs", max_pages=1)
    assert job["status"] == "done" and job["method"] == "schema-new" and len(items) == 4
    assert fake_claude.calls == 2


def test_claude_cli_failure_is_reported(db, site, fake_claude):
    fake_claude.set_mode("fail")
    job, _ = run(db, f"{site}/jobs")
    assert job["status"] == "error" and "Claude CLI" in job["error"]


def test_robots_txt_is_respected_and_can_be_overridden(db, site, fake_claude):
    job, _ = run(db, f"{site}/private/list")                 # 404 page, blocked first
    assert job["status"] == "error" and "robots.txt" in job["error"]
    job, items = run(db, f"{site}/private", respect_robots=False, max_pages=1)
    assert job["status"] == "done" and len(items) == 4


def test_http_errors_are_reported(db, site, fake_claude):
    job, _ = run(db, f"{site}/missing")
    assert job["status"] == "error" and "404" in job["error"]


class FakeBrowser:
    """Returns the rendered page a real browser would produce."""
    tier = "browser"

    def __init__(self, html):
        self.html, self.closed = html, False

    def fetch(self, url):
        return Page(url=url, html=self.html, status=200, tier="browser")

    def close(self):
        self.closed = True


def test_js_shell_escalates_to_browser(db, site, fake_claude):
    rendered = listing_html("jobs", 3)                       # last page: no next link

    def factory(tier, settings):
        return HttpFetcher(settings) if tier == "http" else FakeBrowser(rendered)

    job, items = run(db, f"{site}/shell", fetcher_factory=factory)
    assert job["status"] == "done" and len(items) == 4
    assert fake_claude.calls == 1                            # no wasted call on the empty shell
    assert any("browser tier" in e["msg"] for e in job["log"])


def test_browser_unavailable_gives_clear_error(db, site, fake_claude):
    def factory(tier, settings):
        if tier == "browser":
            raise BrowserUnavailable("Chromium missing")
        return HttpFetcher(settings)

    job, _ = run(db, f"{site}/shell", fetcher_factory=factory)
    assert job["status"] == "error"
    assert "Chromium missing" in job["error"]
    assert fake_claude.calls == 0


def test_unexpected_crash_never_leaves_job_running(db, site, fake_claude):
    class Boom(HttpFetcher):
        def fetch(self, url):
            raise ZeroDivisionError("kaboom")

    job, _ = run(db, f"{site}/jobs", fetcher_factory=lambda t, s: Boom(s))
    assert job["status"] == "error" and "kaboom" in job["error"]
