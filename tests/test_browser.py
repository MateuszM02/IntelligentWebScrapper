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
