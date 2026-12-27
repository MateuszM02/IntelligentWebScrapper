from __future__ import annotations

from conftest import listing_html

# isort: split
from intelligent_web_scraper.config import get_settings
from intelligent_web_scraper.fetch import (
    BrowserUnavailable,
    HttpFetcher,
    Page,
)
from intelligent_web_scraper.pipeline import Pipeline, ScrapeOptions

BIG = 1000          # record limit for tests that are about something else


def run(db, url, fetcher_factory=None, **kw):
    kw.setdefault("max_records", BIG)
    opts = ScrapeOptions(url=url, respect_robots=kw.pop("respect_robots", True), **kw)
    job_id = db.create_job(url, opts.to_json())
    kwargs = {"fetcher_factory": fetcher_factory} if fetcher_factory else {}
    Pipeline(db, get_settings(), sleep=lambda s: None, **kwargs).run(job_id, opts)
    return db.get_job(job_id), db.get_items(job_id)


def no_browser(tier, settings):
    assert tier != "browser", "a 2-record page must not start the browser"
    return HttpFetcher(settings)


def test_jsonld_needs_no_llm_no_browser_and_no_guessed_pages(db, site, fake_claude):
    job, items = run(db, f"{site}/ld", fetcher_factory=no_browser, max_pages=5)   # 2 records, no pages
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
        {"name": "title", "selector": "h2", "type": "text", "multiple": False}], "next_page": None, "tier": "http"})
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


def test_site_asking_to_slow_down_stops_the_job_and_keeps_its_records(db, site, fake_claude):
    from conftest import HITS

    HITS.clear()
    job, items = run(db, f"{site}/throttled", max_pages=5)
    assert job["status"] == "done" and len(items) == 4                   # page 1 kept
    assert any("HTTP 429" in e["msg"] for e in job["log"])
    assert HITS.count("/throttled?page=2") == 1                          # not retried in the browser
    job, _ = run(db, f"{site}/throttled?page=2")
    assert job["status"] == "error" and "HTTP 429" in job["error"]


def test_robots_txt_is_checked_for_every_page_and_its_crawl_delay_kept(db, site, fake_claude, monkeypatch):
    from urllib.robotparser import RobotFileParser

    # isort: split
    from intelligent_web_scraper import crawl

    rules = RobotFileParser()
    rules.parse(["User-agent: IntelligentWebScraper", "Crawl-delay: 7", "Disallow: /remote?page=3"])
    monkeypatch.setattr(crawl, "robots_rules", lambda url, settings: rules)
    slept: list[float] = []
    opts = ScrapeOptions(url=f"{site}/remote", max_records=BIG, max_pages=5)
    job_id = db.create_job(opts.url, opts.to_json())
    Pipeline(db, get_settings(), sleep=slept.append).run(job_id, opts)
    log = " ".join(e["msg"] for e in db.get_job(job_id)["log"])
    assert len(db.get_items(job_id)) == 8 and "robots.txt does not allow" in log    # pages 1-2, not 3
    assert slept and all(6 < s <= 7 for s in slept)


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


def test_a_schema_that_works_only_in_the_browser_costs_no_ai_call_next_time(db, fake_claude):
    """solid.jobs: plain HTTP has plenty of text but no offers. Its cached schema failed there, so every
    run asked the AI twice before the browser tier used that same cached schema successfully."""
    plain = "<html><body>" + "<p>Offers, filters and categories, rendered by JavaScript.</p>" * 20 + "</body></html>"
    rendered = listing_html("jobs", 3)
    fetched: list[str] = []

    class Fake(FakeBrowser):
        def __init__(self, tier):
            super().__init__(rendered if tier == "browser" else plain)
            self.tier = tier

        def fetch(self, url):
            fetched.append(self.tier)
            return Page(url=url, html=self.html, status=200, tier=self.tier)

    def scrape():
        fetched.clear()
        return run(db, "https://jobs.example/offers/it", fetcher_factory=lambda tier, s: Fake(tier),
                   respect_robots=False, max_pages=1)

    assert scrape()[0]["status"] == "done"
    learned = fake_claude.calls
    key = db.list_schemas()[0]["key"]
    assert db.get_schema(key)["tier"] == "browser"

    db.save_schema(key, {k: v for k, v in db.get_schema(key).items() if k != "tier"})   # cached before tiers
    job, items = scrape()
    assert (job["method"], len(items), fake_claude.calls) == ("schema", 4, learned)
    assert db.get_schema(key)["tier"] == "browser"

    job, items = scrape()                                    # now it starts in the browser
    assert (job["method"], len(items), fake_claude.calls, fetched[0]) == ("schema", 4, learned, "browser")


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


# ------------------------------------------------------------------ pagination (HTTP only)
from conftest import HITS


def test_numbered_pages_without_any_next_link_until_the_list_ends(db, site, fake_claude):
    job, items = run(db, f"{site}/numeric", max_records=100)
    assert job["status"] == "done"
    assert [i["title"] for i in items][:2] == ["Python Developer 1", "Python Developer 2"]
    assert len(items) == 12                                   # all 3 pages, stopped on the empty 4th
    log = " | ".join(e["msg"] for e in job["log"])
    assert "numbered pages (pn)" in log and "No more pages: 12 of the 100 records wanted" in log


def test_text_next_link_is_followed_and_disabled_one_is_not(db, site, fake_claude):
    HITS.clear()
    _, items = run(db, f"{site}/nexttext", max_pages=10)
    assert len(items) == 12
    assert "/nexttext?page=4" not in HITS                    # the disabled 'Następna' on page 3


def test_structured_data_pages_are_paginated_too(db, site, fake_claude):
    """JSON-LD pages have no schema; numbered links are the only way forward (the real-world bug)."""
    job, items = run(db, f"{site}/ldpaged", max_pages=10)
    assert job["status"] == "done" and job["method"] == "json-ld"
    assert len(items) == 12 and items[-1]["title"] == "LD Job 12"
    assert fake_claude.calls == 0


def test_page_parameter_is_guessed_when_site_shows_no_pagination(db, site, fake_claude):
    _, items = run(db, f"{site}/guess", max_pages=10)
    assert len(items) == 12
    HITS.clear()
    _, items = run(db, f"{site}/guessalt", max_pages=10)       # needs ?pn=, 'page' is ignored
    assert len(items) == 12
    assert any("guessing ?pn=" in e["msg"] for e in db.get_job(db.list_jobs()[0]["id"])["log"])


def test_guessing_stops_quietly_when_there_is_nothing(db, site, fake_claude):
    job, _ = run(db, f"{site}/shell", max_pages=5)         # not a listing at all
    assert job["status"] == "error"


# ---------------------------------------------------- records are the limit, pages an optional extra
def test_the_record_count_decides_without_a_page_limit(db, site, fake_claude):
    _, items = run(db, f"{site}/numeric", max_records=3)              # within the first page
    assert len(items) == 3
    HITS.clear()
    job, items = run(db, f"{site}/numeric", max_records=6)            # 4 per page: page 2 is trimmed
    assert len(items) == 6 and any("record limit (6)" in e["msg"] for e in job["log"])
    assert "/numeric?pn=3" not in HITS                         # no page fetched past the limit


def test_page_limit_wins_when_it_comes_first(db, site, fake_claude):
    job, items = run(db, f"{site}/jobs", max_records=100, max_pages=2)       # "next" links
    assert len(items) == 8 and any("page limit (2)" in e["msg"] for e in job["log"])
    job, items = run(db, f"{site}/numeric", max_records=100, max_pages=1)    # numbered pages
    assert len(items) == 4 and any("page limit (1)" in e["msg"] for e in job["log"])
