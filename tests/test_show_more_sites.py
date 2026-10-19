"""bulldogjob.pl-style "Pokaż więcej ofert" controls, every plausible way they can work.

The replicas live in fake_show_more_sites.py. Each one holds 48 offers in 4 pages of 12. Real bulldogjob.pl
printed `3 clicks ... 50 records now (was 50)` and loaded nothing: its control did not react to a
scripted click. The cases below make sure that however such a control works, all pages are read, and
that a control that really does nothing is reported clearly instead of wiping or inventing results.
"""
from __future__ import annotations

import os

import pytest

from intelligent_web_scraper.config import get_settings
from intelligent_web_scraper.fetch import HttpFetcher
from intelligent_web_scraper.pipeline import Pipeline, ScrapeOptions
from intelligent_web_scraper.schema import normalize_schema
from intelligent_web_scraper.server import _browser_status

REQUIRED = os.environ.get("INTELLIGENT_WEB_SCRAPER_REQUIRE_BROWSER") == "1"
needs_browser = pytest.mark.skipif(
    not REQUIRED and not _browser_status()["ok"], reason="Chromium not installed"
)

ALL = [f"Senior Murex Specialist {n}" for n in range(1, 49)]
FIRST_PAGE = ALL[:12]

# What Claude would write for the offer cards (the tests never call a model).
CARD_SCHEMA = {
    "item_selector": "a.JobListItem_item__fYh8y",
    "fields": [
        {"name": "title", "selector": "h3", "type": "text"},
        {"name": "company", "selector": "span", "type": "text"},
        {"name": "url", "selector": "", "type": "attr", "attr": "href"},
    ],
    "next_page": None,
}


class Claude:
    """Stands in for the schema generator and counts how often the model would have been asked."""

    def __init__(self) -> None:
        self.calls = 0

    def __call__(self, url, html, feedback):
        self.calls += 1
        return normalize_schema(CARD_SCHEMA)


@pytest.fixture()
def claude():
    return Claude()


def run(db, url, claude, factory=None, settings=None, **kw):
    kw.setdefault("max_records", 1000)
    opts = ScrapeOptions(url=url, respect_robots=False, **kw)
    job_id = db.create_job(url, opts.to_json())
    extra = {"fetcher_factory": factory} if factory else {}
    Pipeline(db, settings or get_settings(), schema_generator=claude, sleep=lambda s: None, **extra).run(job_id, opts)
    return db.get_job(job_id), db.get_items(job_id)


def titles(items):
    return [i["title"] for i in items]


def messages(job):
    return [e["msg"] for e in job["log"]]


def http_only(tier, settings):
    if tier == "browser":
        raise AssertionError("a plain link needs no browser")
    return HttpFetcher(settings)


# ---------------------------------------------------- a plain link: no browser needed at all
def test_plain_show_more_link_is_followed_over_http(db, site, claude):
    job, items = run(db, f"{site}/more-link", claude, factory=http_only, max_pages=10)
    assert job["status"] == "done", (job["error"], messages(job))
    assert titles(items) == ALL, messages(job)
    assert claude.calls == 0
    assert any("'show more' link" in m for m in messages(job))


def test_show_more_link_respects_the_page_and_record_limits(db, site, claude):
    job, items = run(db, f"{site}/more-link", claude, factory=http_only, max_pages=2)
    assert titles(items) == ALL[:24] and any("page limit (2)" in m for m in messages(job)), messages(job)
    job, items = run(db, f"{site}/more-link", claude, factory=http_only, max_pages=10, max_records=30)
    assert titles(items) == ALL[:30], messages(job)


# ---------------------------------------------------- the browser pass
@needs_browser
def test_pages_that_refuse_plain_http_are_fetched_with_the_browser(db, site, claude):
    """Page 1 came over plain HTTP, but the pages behind the link answer 403 to scripts."""
    job, items = run(db, f"{site}/more-link-http-blocked", claude, max_pages=10)
    assert job["status"] == "done", (job["error"], messages(job))
    assert titles(items) == ALL, messages(job)
    log = messages(job)
    assert any("403" in m for m in log) and any("trying the browser" in m for m in log)
    assert sum("403" in m for m in log) == 1                    # refused once, then the browser is used throughout


@needs_browser
def test_link_added_by_script_is_followed_when_clicking_it_does_nothing(db, site, claude):
    """Nothing in the HTML names a next page; the browser finds the link, its click changes nothing,
    so its address is opened, and the pages after it are found by counting up the page number."""
    job, items = run(db, f"{site}/more-link-added-by-script", claude, max_pages=10)
    assert job["status"] == "done", (job["error"], messages(job))
    assert titles(items) == ALL, messages(job)
    assert claude.calls == 0                                 # nothing grew in the browser: no schema needed
    assert any("changed nothing, but it is a link" in m for m in messages(job))
    assert job["method"] == "embedded-json+links"


@needs_browser
def test_button_that_is_dead_until_the_cookie_banner_is_answered(db, site, claude):
    job, items = run(db, f"{site}/more-button-after-cookies", claude, max_pages=10)
    assert job["status"] == "done", (job["error"], messages(job))
    assert titles(items) == ALL, messages(job)
    assert any("cookie banner" in m for m in messages(job))


@needs_browser
def test_link_handled_by_script_that_loads_into_a_new_container(db, site, claude):
    """The watched list never grows, but every batch arrives as JSON, which is copied."""
    job, items = run(db, f"{site}/more-link-loads-json", claude, max_pages=10)
    assert job["status"] == "done", (job["error"], messages(job))
    assert titles(items) == ALL, messages(job)
    assert claude.calls == 0


@needs_browser
def test_control_that_does_nothing_keeps_page_one_and_says_what_it_is(db, site, claude):
    job, items = run(db, f"{site}/more-button-dead", claude, max_pages=10)
    assert job["status"] == "done", (job["error"], messages(job))
    assert titles(items) == FIRST_PAGE, messages(job)                       # nothing lost, nothing invented
    assert claude.calls == 0                                 # and no pointless call to Claude
    log = " ".join(messages(job))
    assert "Nothing more could be loaded" in log
    assert "<button" in log and "Pokaż więcej ofert" in log   # the log names the control that did not respond
    assert job["method"] == "embedded-json"                  # not mislabelled "schema-new+scroll"


@needs_browser
def test_show_more_clicks_count_as_pages(db, site, claude):
    """One page = one batch: --max-pages 3 on a 'show more' site gives 3 batches of 12.
    The button only reacts to pointer events, so the 2 batches after the first also prove those clicks work."""
    job, items = run(db, f"{site}/more-button-pointer-only", claude, max_pages=3)
    assert job["status"] == "done", (job["error"], messages(job))
    assert titles(items) == ALL[:36], messages(job)
    assert any("page limit (3)" in m for m in messages(job))


@needs_browser
def test_record_limit_stops_show_more_before_the_page_limit(db, site, claude):
    job, items = run(db, f"{site}/more-button-pointer-only", claude, max_records=20, max_pages=10)
    assert job["status"] == "done", (job["error"], messages(job))
    assert titles(items) == ALL[:20], messages(job)
    assert any("record limit (20)" in m for m in messages(job))


# ---------------------------------------------------- the site switches mechanism after page 1
SWITCH_ALL = [f"Senior Murex Specialist {n}" for n in range(1, 73)]       # 6 pages of 12


def test_show_more_link_then_a_pager_without_links_counts_up_the_address(db, site, claude):
    """bulldogjob.pl: page 1 links to /s/page,2; page 2 on has only buttons. Before the fix the crawl
    stopped after page 2 ("100 items" of the 500 wanted)."""
    job, items = run(db, f"{site}/more-then-pager", claude, factory=http_only)
    assert job["status"] == "done", (job["error"], messages(job))
    assert titles(items) == SWITCH_ALL, messages(job)
    log = messages(job)
    assert any("'show more' link" in m for m in log) and any("counting up the page number" in m for m in log)
    assert claude.calls == 0


def test_counting_up_stops_at_the_page_limit_and_the_record_limit(db, site, claude):
    job, items = run(db, f"{site}/more-then-pager", claude, factory=http_only, max_pages=3)
    assert titles(items) == SWITCH_ALL[:36] and any("page limit (3)" in m for m in messages(job))
    job, items = run(db, f"{site}/more-then-pager", claude, factory=http_only, max_records=30)
    assert titles(items) == SWITCH_ALL[:30] and any("record limit (30)" in m for m in messages(job))


@needs_browser
def test_when_the_address_is_ignored_the_browser_clicks_the_later_pages_pager(db, site, claude):
    """Counting up shows page 2 again (the server ignores the number), so the browser uses the pager
    on page 2, whose pages arrive as JSON."""
    job, items = run(db, f"{site}/more-then-script-pager", claude)
    assert job["status"] == "done", (job["error"], messages(job))
    assert sorted(titles(items), key=lambda t: int(t.split()[-1])) == SWITCH_ALL, messages(job)
    assert any("on page 2" in m for m in messages(job))


# ---------------------------------------------------- records that carry no link of their own
def offer_links(site, numbers, address=lambda n: f"{9000 + n}-senior-murex-specialist-{n}"):
    return [f"{site}/companies/jobs/{address(n)}" for n in numbers]


def test_records_without_a_link_get_the_address_their_cards_link_to(db, site, claude):
    """The embedded records hold "id" and "slug" but no link; the cards link to /companies/jobs/<id>-<slug>."""
    job, items = run(db, f"{site}/more-link", claude, factory=http_only, max_pages=10)
    assert job["status"] == "done", (job["error"], messages(job))
    assert [i.get("url") for i in items] == offer_links(site, range(1, 49)), messages(job)


def test_bulldogjob_records_get_their_address_and_no_graphql_type_names(db, site, claude):
    """Like bulldogjob.pl: GraphQL records whose "id" is the address segment of the card's link."""
    job, items = run(db, f"{site}/more-button-graphql", claude, factory=http_only, max_pages=1)
    assert job["method"] == "embedded-json", messages(job)
    assert [i.get("url") for i in items] == offer_links(site, range(1, 13)), messages(job)
    assert items[0]["company.name"] == "Company 1"
    assert not [k for i in items for k in i if "__typename" in k]


@needs_browser
def test_bulldogjob_records_loaded_by_show_more_get_their_address(db, site, claude):
    """Batches 2-4 arrive as GraphQL JSON after clicks; they get their address from the same learned pattern."""
    job, items = run(db, f"{site}/more-button-graphql", claude, max_pages=10)
    assert job["status"] == "done", (job["error"], messages(job))
    assert [i["position"] for i in items] == ALL, messages(job)
    assert [i.get("url") for i in items] == offer_links(site, range(1, 49)), messages(job)
    assert claude.calls == 0
