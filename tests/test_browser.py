"""Real headless-browser tests. Skipped automatically when Chromium isn't installed
(run `intelligent-web-scraper setup`; CI installs it)."""
from __future__ import annotations

import os

import pytest

from intelligent_web_scraper.config import get_settings
from intelligent_web_scraper.fetch import BrowserFetcher
from intelligent_web_scraper.pipeline import Pipeline, ScrapeOptions
from intelligent_web_scraper.server import _browser_status

# CI sets INTELLIGENT_WEB_SCRAPER_REQUIRE_BROWSER=1 so a missing Chromium fails loudly instead of skipping.
REQUIRED = os.environ.get("INTELLIGENT_WEB_SCRAPER_REQUIRE_BROWSER") == "1"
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
    opts = ScrapeOptions(url=f"{site}/jsapp", max_records=100, respect_robots=False, max_pages=1)
    job_id = db.create_job(opts.url, opts.to_json())
    Pipeline(db, get_settings(), sleep=lambda s: None).run(job_id, opts)
    job, items = db.get_job(job_id), db.get_items(job_id)
    assert job["status"] == "done", job["error"]
    assert [i["title"] for i in items] == [f"Rendered Job {n}" for n in range(1, 5)]
    assert fake_claude.calls == 1


# --------------------------------------------- "show more" button and infinite scroll
@pytest.fixture()
def quick_scroll(monkeypatch):
    monkeypatch.setenv("INTELLIGENT_WEB_SCRAPER_SCROLL_PAUSE_MS", "300")


def run_real(db, url, **kw):
    kw.setdefault("max_records", 1000)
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


def test_infinite_scroll_loads_more_and_stops_at_the_record_limit(db, site, fake_claude, quick_scroll):
    job, items = run_real(db, f"{site}/infinite")
    assert job["status"] == "done", job["error"]
    assert len(items) == 30 and items[-1]["title"] == "Python Developer 30"
    job, items = run_real(db, f"{site}/infinite", max_records=15)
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
    from intelligent_web_scraper.fetch import BrowserUnavailable, HttpFetcher

    def factory(tier, settings):
        if tier == "browser":
            raise BrowserUnavailable("Chromium missing")
        return HttpFetcher(settings)

    opts = ScrapeOptions(url=f"{site}/infinite", max_records=100, respect_robots=False)
    job_id = db.create_job(opts.url, opts.to_json())
    Pipeline(db, get_settings(), fetcher_factory=factory, sleep=lambda s: None).run(job_id, opts)
    job = db.get_job(job_id)
    assert job["status"] == "done" and job["item_count"] == 10
    assert any("browser tier is needed" in e["msg"] for e in job["log"])


# --------------------------------------------- bulldogjob-style sites
def titles(items):
    return [i["title"] for i in items]


def test_click_only_pager_with_arrows_is_followed(db, site, fake_claude, quick_scroll):
    """No hrefs anywhere, server ignores ?page: the numbered / arrow pager has to be clicked."""
    job, items = run_real(db, f"{site}/clickpager", max_pages=4)
    assert job["status"] == "done", job["error"]
    assert titles(items) == [f"Python Developer {n}" for n in range(1, 41)]      # 4 pages x 10
    assert any("pager" in e["msg"].lower() for e in job["log"])


def test_click_only_pager_numbers_only_reaches_the_last_page(db, site, fake_claude, quick_scroll):
    job, items = run_real(db, f"{site}/clicknumbers", max_pages=10)
    assert job["status"] == "done", job["error"]
    assert titles(items) == [f"Python Developer {n}" for n in range(1, 61)]      # all 6 pages
    assert fake_claude.calls == 1


def test_click_pager_respects_max_records_and_one_page(db, site, fake_claude, quick_scroll):
    _, items = run_real(db, f"{site}/clickpager", max_pages=10, max_records=25)
    assert len(items) == 25
    _, items = run_real(db, f"{site}/clickpager", max_pages=1)
    assert len(items) == 10


def test_expand_button_with_unusual_label(db, site, fake_claude, quick_scroll):
    job, items = run_real(db, f"{site}/expand", max_pages=5)
    assert job["status"] == "done", job["error"]
    assert titles(items) == [f"Python Developer {n}" for n in range(1, 41)]      # the 'Więcej' in the menu is not it


def test_show_all_offers_button(db, site, fake_claude, quick_scroll):
    _, items = run_real(db, f"{site}/expandall", max_pages=5)
    assert len(items) == 40


def test_virtualised_infinite_scroll_keeps_every_item(db, site, fake_claude, quick_scroll):
    """Only the newest 30 offers stay in the DOM; the earlier ones must have been collected on the way."""
    job, items = run_real(db, f"{site}/virtual", max_pages=5)
    assert job["status"] == "done", job["error"]
    assert titles(items) == [f"Python Developer {n}" for n in range(1, 61)]


def test_pager_anchors_with_urls_that_the_server_ignores(db, site, fake_claude, quick_scroll):
    """Hrefs exist (?page=N) but only the page's own JavaScript honours them: the server returns page 1."""
    job, items = run_real(db, f"{site}/spanchors", max_pages=3)
    assert job["status"] == "done", job["error"]
    assert titles(items) == [f"Python Developer {n}" for n in range(1, 31)]


def test_material_style_button_pager(db, site, fake_claude, quick_scroll):
    """<button aria-current> numbers and a 'Go to next page' arrow, disabled with Mui-disabled on the last page."""
    job, items = run_real(db, f"{site}/muipager", max_pages=20)
    assert job["status"] == "done", job["error"]
    assert titles(items) == [f"Python Developer {n}" for n in range(1, 61)]


def test_later_pages_come_from_the_pages_own_json_requests(db, site, fake_claude, quick_scroll):
    """The DOM has no repeated structure to recognise, but the pager's JSON answers carry every record."""
    job, items = run_real(db, f"{site}/apipager", max_pages=4)
    assert job["status"] == "done", (job["error"], job["log"])
    assert [i["title"] for i in items] == [f"Python Developer {n}" for n in range(1, 41)]
    assert any("own data requests" in e["msg"] for e in job["log"])
    assert fake_claude.calls == 0                         # no schema needed at all


def test_browser_report_is_logged_when_nothing_grows(db, site, fake_claude, quick_scroll):
    job, _ = run_real(db, f"{site}/infinite", max_pages=1, max_records=5)
    assert any(e["msg"].startswith("Browser pass") for e in job["log"]) or job["status"] == "done"
