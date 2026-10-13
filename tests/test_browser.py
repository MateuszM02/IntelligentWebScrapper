"""Real headless-browser tests. Skipped automatically when Chromium isn't installed
(run `mm-scraper setup`; CI installs it)."""
from __future__ import annotations

import os

import pytest

from mm_scraper.config import get_settings
from mm_scraper.fetch import BrowserFetcher
from mm_scraper.pipeline import Pipeline, ScrapeOptions
from mm_scraper.server import _browser_status

# CI sets MM_SCRAPER_REQUIRE_BROWSER=1 so a missing Chromium fails loudly instead of skipping.
REQUIRED = os.environ.get("MM_SCRAPER_REQUIRE_BROWSER") == "1"
pytestmark = pytest.mark.skipif(
    not REQUIRED and not _browser_status()["ok"], reason="Chromium not installed"
)


def test_browser_fetcher_renders_javascript(site):
    fetcher = BrowserFetcher(get_settings())
    try:
        page = fetcher.fetch(f"{site}/jsapp")
    finally:
        fetcher.close()
    assert page.tier == "browser" and page.status == 200
    assert "Rendered Job 1" in page.html and "Rendered Job 4" in page.html


def test_pipeline_escalates_from_http_to_real_browser(db, site, fake_claude):
    opts = ScrapeOptions(url=f"{site}/jsapp", respect_robots=False, max_pages=1)
    job_id = db.create_job(opts.url, opts.to_json())
    Pipeline(db, get_settings(), sleep=lambda s: None).run(job_id, opts)
    job, items = db.get_job(job_id), db.get_items(job_id)
    assert job["status"] == "done", job["error"]
    assert [i["title"] for i in items] == [f"Rendered Job {n}" for n in range(1, 5)]
    assert fake_claude.calls == 1


# --------------------------------------------- "show more" button and infinite scroll
@pytest.fixture()
def quick_scroll(monkeypatch):
    monkeypatch.setenv("MM_SCRAPER_SCROLL_PAUSE_MS", "300")


def run_real(db, url, **kw):
    opts = ScrapeOptions(url=url, respect_robots=False, **kw)
    job_id = db.create_job(url, opts.to_json())
    Pipeline(db, get_settings(), sleep=lambda s: None).run(job_id, opts)
    return db.get_job(job_id), db.get_items(job_id)


def test_show_more_button_is_clicked_until_everything_is_loaded(db, site, fake_claude, quick_scroll):
    job, items = run_real(db, f"{site}/loadmore", max_pages=10)  # no URL pages here: the button is used
    assert job["status"] == "done", job["error"]
    assert [i["title"] for i in items] == [f"Python Developer {n}" for n in range(1, 21)]
    assert job["method"].endswith("+scroll")
    assert fake_claude.calls == 1                              # one schema call for the whole site


def test_max_records_stops_show_more_early(db, site, fake_claude, quick_scroll):
    job, items = run_real(db, f"{site}/loadmore", max_records=10)
    assert job["status"] == "done" and len(items) == 10
    assert any("record limit (10)" in e["msg"] for e in job["log"])


def test_infinite_scroll_loads_more_and_is_capped_by_auto_limit(db, site, fake_claude, quick_scroll, monkeypatch):
    job, items = run_real(db, f"{site}/infinite")
    assert job["status"] == "done", job["error"]
    assert len(items) == 30 and items[-1]["title"] == "Python Developer 30"
    monkeypatch.setenv("MM_SCRAPER_PROGRESSIVE_RECORDS", "15")     # the 'auto' limit
    job, items = run_real(db, f"{site}/infinite")
    assert len(items) == 15


def test_structured_first_batch_is_replaced_by_the_grown_page(db, site, fake_claude, quick_scroll):
    """JSON-LD only lists the first 10; the rest exists only in the DOM, so Claude's schema is used."""
    job, items = run_real(db, f"{site}/ldmore")
    assert job["status"] == "done", job["error"]
    assert len(items) == 30
    assert all(i["title"].startswith("Python Developer") for i in items)
    assert fake_claude.calls == 1
    assert db.list_schemas()                                      # schema cached for next time


def test_browser_unavailable_keeps_first_batch_and_explains(db, site, fake_claude):
    from mm_scraper.fetch import BrowserUnavailable, HttpFetcher

    def factory(tier, settings):
        if tier == "browser":
            raise BrowserUnavailable("Chromium missing")
        return HttpFetcher(settings)

    opts = ScrapeOptions(url=f"{site}/infinite", respect_robots=False)
    job_id = db.create_job(opts.url, opts.to_json())
    Pipeline(db, get_settings(), fetcher_factory=factory, sleep=lambda s: None).run(job_id, opts)
    job = db.get_job(job_id)
    assert job["status"] == "done" and job["item_count"] == 10
    assert any("browser tier is needed" in e["msg"] for e in job["log"])
