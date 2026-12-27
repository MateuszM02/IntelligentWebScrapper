"""Real headless-browser tests. Skipped automatically when Chromium isn't installed
(run `intelligent-web-scraper setup`; CI installs it)."""
from __future__ import annotations

import os

import pytest

# isort: split
from intelligent_web_scraper.config import get_settings
from intelligent_web_scraper.fetch import (
    BrowserFetcher as RealBrowserFetcher,  # before conftest swaps it
)
from intelligent_web_scraper.pipeline import Pipeline, ScrapeOptions
from intelligent_web_scraper.server import _browser_status

# CI sets INTELLIGENT_WEB_SCRAPER_REQUIRE_BROWSER=1 so a missing Chromium fails loudly instead of skipping.
REQUIRED = os.environ.get("INTELLIGENT_WEB_SCRAPER_REQUIRE_BROWSER") == "1"
pytestmark = pytest.mark.skipif(
    not REQUIRED and not _browser_status()["ok"], reason="Chromium not installed"
)


def test_pipeline_escalates_from_http_to_real_browser(db, site, fake_claude):
    opts = ScrapeOptions(url=f"{site}/jsapp", max_records=100, respect_robots=False, max_pages=1)
    job_id = db.create_job(opts.url, opts.to_json())
    Pipeline(db, get_settings(), sleep=lambda s: None).run(job_id, opts)
    job, items = db.get_job(job_id), db.get_items(job_id)
    assert job["status"] == "done", job["error"]
    assert [i["title"] for i in items] == [f"Rendered Job {n}" for n in range(1, 5)]
    assert fake_claude.calls == 1


@pytest.mark.parametrize("path", ["/praca/python;kw/warszawa;wp", "/praca/" + "x" * 1100 + "/warszawa"])
def test_url_chromium_rejects_as_cookie_url_still_loads(site, path):
    """Crawl4AI sets a cookie for the crawled URL's directory; Chromium refused one with ';' or over 1 KB."""
    fetcher = RealBrowserFetcher(get_settings())   # a fresh browser: the cookie is set when a context is made
    try:
        assert "Rendered Job 4" in fetcher.fetch(site + path).html
    finally:
        fetcher.close()


def test_bot_check_opens_a_window_that_waits_for_the_person(db, site, fake_claude):
    """ceneo.pl: HTTP and the headless scraper always get a captcha; the window gets through, every page."""
    job, items = run_real(db, f"{site}/botcheck", max_pages=3)
    assert job["status"] == "done", job["error"]
    assert [i["title"] for i in items] == [f"Python Developer {n}" for n in range(1, 13)]
    log = " ".join(e["msg"] for e in job["log"])
    assert "bot check (captcha)" in log and "Opening a browser window" in log and fake_claude.calls == 1


def test_bot_check_is_not_mistaken_for_a_page():
    from conftest import BOT_CHECK_PAGE, listing_html

    # isort: split
    from intelligent_web_scraper.fetch import looks_like_bot_check

    assert looks_like_bot_check(BOT_CHECK_PAGE)
    assert not looks_like_bot_check(listing_html("jobs", 1).replace("<main>", '<div class="g-recaptcha"></div><main>'))


# --------------------------------------------- "show more" button and infinite scroll
def run_real(db, url, **kw):
    kw.setdefault("max_records", 1000)
    opts = ScrapeOptions(url=url, respect_robots=False, **kw)
    job_id = db.create_job(url, opts.to_json())
    Pipeline(db, get_settings(), sleep=lambda s: None).run(job_id, opts)
    return db.get_job(job_id), db.get_items(job_id)


def test_show_more_button_is_clicked_until_everything_is_loaded(db, site, fake_claude):
    job, items = run_real(db, f"{site}/loadmore", max_pages=10)  # no URL pages here: the button is used
    assert job["status"] == "done", job["error"]
    assert [i["title"] for i in items] == [f"Python Developer {n}" for n in range(1, 21)]
    assert job["method"].endswith("+scroll")
    assert fake_claude.calls == 1                              # one schema call for the whole site


def test_infinite_scroll_loads_more_until_the_end(db, site, fake_claude):
    job, items = run_real(db, f"{site}/infinite")
    assert job["status"] == "done", job["error"]
    assert len(items) == 30 and items[-1]["title"] == "Python Developer 30"


def test_structured_first_batch_is_replaced_by_the_grown_page(db, site, fake_claude):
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


def test_click_only_pager_with_arrows_is_followed(db, site, fake_claude):
    """No hrefs anywhere, server ignores ?page: the numbered / arrow pager has to be clicked."""
    job, items = run_real(db, f"{site}/clickpager", max_pages=4)
    assert job["status"] == "done", job["error"]
    assert titles(items) == [f"Python Developer {n}" for n in range(1, 41)]      # 4 pages x 10
    assert any("pager" in e["msg"].lower() for e in job["log"])


def test_click_only_pager_numbers_only_reaches_the_last_page(db, site, fake_claude):
    job, items = run_real(db, f"{site}/clicknumbers", max_pages=10)
    assert job["status"] == "done", job["error"]
    assert titles(items) == [f"Python Developer {n}" for n in range(1, 61)]      # all 6 pages
    assert fake_claude.calls == 1


def test_click_pager_respects_max_records(db, site, fake_claude):
    _, items = run_real(db, f"{site}/clickpager", max_pages=10, max_records=25)
    assert len(items) == 25


def test_expand_button_with_unusual_label(db, site, fake_claude):
    job, items = run_real(db, f"{site}/expand", max_pages=5)
    assert job["status"] == "done", job["error"]
    assert titles(items) == [f"Python Developer {n}" for n in range(1, 41)]      # the 'Więcej' in the menu is not it


def test_show_all_offers_button(db, site, fake_claude):
    _, items = run_real(db, f"{site}/expandall", max_pages=5)
    assert len(items) == 40


def test_virtualised_infinite_scroll_keeps_every_item(db, site, fake_claude):
    """Only the newest 30 offers stay in the DOM; the earlier ones must have been collected on the way."""
    job, items = run_real(db, f"{site}/virtual", max_pages=5)
    assert job["status"] == "done", job["error"]
    assert titles(items) == [f"Python Developer {n}" for n in range(1, 61)]


def test_pager_anchors_with_urls_that_the_server_ignores(db, site, fake_claude):
    """Hrefs exist (?page=N) but only the page's own JavaScript honours them: the server returns page 1."""
    job, items = run_real(db, f"{site}/spanchors", max_pages=3)
    assert job["status"] == "done", job["error"]
    assert titles(items) == [f"Python Developer {n}" for n in range(1, 31)]


def test_material_style_button_pager(db, site, fake_claude):
    """<button aria-current> numbers and a 'Go to next page' arrow, disabled with Mui-disabled on the last page."""
    job, items = run_real(db, f"{site}/muipager", max_pages=20)
    assert job["status"] == "done", job["error"]
    assert titles(items) == [f"Python Developer {n}" for n in range(1, 61)]


def test_later_pages_come_from_the_pages_own_json_requests(db, site, fake_claude):
    """The DOM has no repeated structure to recognise, but the pager's JSON answers carry every record."""
    job, items = run_real(db, f"{site}/apipager", max_pages=4)
    assert job["status"] == "done", (job["error"], job["log"])
    assert [i["title"] for i in items] == [f"Python Developer {n}" for n in range(1, 41)]
    assert any("own data requests" in e["msg"] for e in job["log"])
    assert fake_claude.calls == 0                         # no schema needed at all
