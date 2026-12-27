"""Every record carries the address of its own offer in "url"; records without one have no "url" column."""
from __future__ import annotations

import json

import pytest
from conftest import GOOD_SCHEMA, listing_html
from lxml import html as lxml_html
from test_pipeline import run

# isort: split
from intelligent_web_scraper.links import item_link, with_offer_url
from intelligent_web_scraper.schema import apply_schema, normalize_schema

BASE = "https://shop.test/list?page=2"


@pytest.mark.parametrize("row,expected", [
    ({"title": "A", "url": "/offer/1"}, {"title": "A", "url": "https://shop.test/offer/1"}),     # made absolute
    ({"link": "/o/2", "title": "B"}, {"title": "B", "url": "https://shop.test/o/2"}),            # moved to "url"
    ({"URL": "https://x.test/3"}, {"url": "https://x.test/3"}),
    ({"title": "C", "url": "", "apply_url": "o/4"}, {"title": "C", "url": "https://shop.test/o/4"}),
    ({"title": "D", "hiringOrganization.url": "https://acme.test"},                              # the company's page,
     {"title": "D", "hiringOrganization.url": "https://acme.test"}),                             # not the offer's
    ({"title": "E", "url": "javascript:void(0)"}, {"title": "E"}),                               # no usable link:
    ({"title": "F", "url": ""}, {"title": "F"}),                                                 # no "url" column
])
def test_with_offer_url(row, expected):
    assert with_offer_url(row, BASE) == expected


def test_relative_links_from_local_files_stay_as_they_are():
    assert with_offer_url({"url": "/o/1"}, "")["url"] == "/o/1"


@pytest.mark.parametrize("card,expected", [
    ('<a class="card" href="/o/1"><h3>T</h3></a>', "https://shop.test/o/1"),                   # the card is the link
    ('<div><a href="#">x</a><h3><a href="/o/2">T</a></h3></div>', "https://shop.test/o/2"),     # first real link
    ('<div><h3>T</h3><button data-href="/o/3">Zobacz</button></div>', "https://shop.test/o/3"),
    ('<div><h3>T</h3><button onclick="location.href=\'/o/4\'">Zobacz</button></div>', "https://shop.test/o/4"),
    ('<div><h3>T</h3><button onclick="window.open(\'https://x.test/5\')">Go</button></div>', "https://x.test/5"),
    ('<div><h3>T</h3><a href="mailto:hr@x.test">mail</a><button>Apply</button></div>', ""),
])
def test_item_link(card, expected):
    assert item_link(lxml_html.fragment_fromstring(card), BASE) == expected


def test_schema_without_a_working_link_field_uses_the_cards_own_link():
    schema = dict(GOOD_SCHEMA, fields=[f for f in GOOD_SCHEMA["fields"] if f["name"] != "url"])
    rows = apply_schema(listing_html("jobs", 1), normalize_schema(schema), "http://site.test/jobs")
    assert rows[0]["url"] == "http://site.test/jobs/offer-1"
    broken = dict(GOOD_SCHEMA, fields=[dict(f, selector="a.nope") if f["name"] == "url" else f
                                      for f in GOOD_SCHEMA["fields"]])
    rows = apply_schema(listing_html("jobs", 1), normalize_schema(broken), "http://site.test/jobs")
    assert rows[0]["url"] == "http://site.test/jobs/offer-1"


def test_scraped_records_link_to_their_offers_and_lists_without_links_have_no_url_column(db, site, fake_claude, tmp_path):
    _, items = run(db, f"{site}/jobs", max_pages=1)
    assert all(i["url"].startswith(f"{site}/jobs/offer-") for i in items)
    f = tmp_path / "prices.json"
    f.write_text(json.dumps([{"title": "A", "price": 1}, {"title": "B", "price": 2}, {"title": "C", "price": 3}]))
    _, items = run(db, str(f))
    assert items and all("url" not in i for i in items)
