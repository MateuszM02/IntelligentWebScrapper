"""`intelligent-web-scraper links URL`: every link of a page as JSON, with the browser when the page
shows no links (or is rendered by JavaScript) over plain HTTP."""
from __future__ import annotations

import json
import os

import pytest

from intelligent_web_scraper.cli import main
from intelligent_web_scraper.links import page_links
from intelligent_web_scraper.server import _browser_status

REQUIRED = os.environ.get("INTELLIGENT_WEB_SCRAPER_REQUIRE_BROWSER") == "1"
needs_browser = pytest.mark.skipif(not REQUIRED and not _browser_status()["ok"], reason="Chromium not installed")


def test_page_links_are_absolute_unique_and_named():
    page = """<html><body>
      <a href="/job-offers/wroclaw">Wrocław</a>
      <a href="/job-offers/wroclaw#top">Wrocław again</a>
      <a href="https://other.test/x?a=1">  Other
         site </a>
      <a href="/remote" aria-label="Remote jobs"></a>
      <a href="/logo"><img src="l.png" alt="Home"></a>
      <a href="/empty"></a>
      <a href="/empty">Empty, then named</a>
      <a href="javascript:void(0)">Script</a> <a href="#menu">Menu</a> <a href="mailto:x@y.z">Mail</a>
      <a>No address</a>
    </body></html>"""
    assert page_links(page, "https://jobs.test/pl/") == [
        {"url": "https://jobs.test/job-offers/wroclaw", "text": "Wrocław"},
        {"url": "https://other.test/x?a=1", "text": "Other site"},
        {"url": "https://jobs.test/remote", "text": "Remote jobs"},
        {"url": "https://jobs.test/logo", "text": "Home"},
        {"url": "https://jobs.test/empty", "text": "Empty, then named"},
    ]


def test_page_links_of_something_that_is_not_html():
    assert page_links("", "https://jobs.test/") == []
    assert page_links("just text", "https://jobs.test/") == []


def run_links(capsys, *args):
    code = main(["links", *args])
    out, err = capsys.readouterr()
    return code, (json.loads(out) if code == 0 and out.strip() else None), err


def test_links_of_a_page_over_http(site, capsys):
    code, result, err = run_links(capsys, f"{site}/jobs", "--no-robots")
    assert code == 0, err
    assert result["url"] == f"{site}/jobs" and result["tier"] == "http"
    urls = [link["url"] for link in result["links"]]
    assert f"{site}/jobs/offer-1" in urls and f"{site}/jobs?page=2" in urls
    assert "links on" in err and "(http)" in err


def test_links_can_be_written_to_a_file(site, tmp_path, capsys):
    out = tmp_path / "links.json"
    assert main(["links", f"{site}/jobs", "--no-robots", "-o", str(out)]) == 0
    assert json.loads(out.read_text(encoding="utf-8"))["links"]


@pytest.mark.parametrize("path, message", [
    ("/missing", "answered HTTP 404"),
    ("/private", "robots.txt of this website does not allow reading"),
])
def test_links_says_why_it_failed(site, capsys, path, message):
    args = [f"{site}{path}"] + (["--no-robots"] if path == "/missing" else [])
    code, result, err = run_links(capsys, *args)
    assert code == 1 and result is None and message in err


def test_links_needs_a_web_address(capsys):
    code, _, err = run_links(capsys, "mailto:someone@example.com")
    assert code == 2 and "Only http(s) URLs" in err


@needs_browser
def test_links_rendered_by_javascript_are_read_with_the_browser(site, capsys):
    """/jsapp has no links in its HTML; they appear once its script runs."""
    code, result, err = run_links(capsys, f"{site}/jsapp", "--no-robots")
    assert code == 0, err
    assert "no links over plain HTTP: reading the page with the browser" in err
    assert result["tier"] == "browser"
    assert [link["text"] for link in result["links"]] == [f"Rendered Job {i}" for i in range(1, 5)]
