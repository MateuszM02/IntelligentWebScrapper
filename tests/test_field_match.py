"""'Only these fields' / 'Leave out these fields': by meaning (LLM call, the default) or exact names (no LLM call)."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from intelligent_web_scraper import llm
from intelligent_web_scraper.cli import build_parser
from intelligent_web_scraper.collect import Collector, ScrapeOptions
from intelligent_web_scraper.config import get_settings
from intelligent_web_scraper.pipeline import Pipeline
from intelligent_web_scraper.server import create_app

from test_pipeline import run


def logs(job):
    return " | ".join(entry["msg"] for entry in job["log"])


def test_smart_match_is_the_default():
    assert ScrapeOptions(url="https://x.test", max_records=1).field_match == "llm"


def test_exact_column_names_need_no_llm_call(db, site, fake_claude):
    _, items = run(db, f"{site}/jobs", max_pages=1, fields=["title", "salary", "url"])
    assert list(items[0]) == ["title", "salary", "url"]
    _, items = run(db, f"{site}/jobs", max_pages=1, exclude=["location", "company"])
    assert set(items[0]) == {"title", "url", "salary"}
    assert fake_claude.calls == 1                       # the schema only (cached for the second run)


def test_smart_match_finds_columns_by_meaning(db, site, fake_claude):
    job, items = run(db, f"{site}/jobs", max_pages=1, fields=["job", "pay", "link"])
    assert list(items[0]) == ["title", "salary", "url"]   # "no_such_column" from Claude is ignored
    assert fake_claude.calls == 2                       # schema + one field-matching call
    assert "Matched field names with the AI" in logs(job)
    assert "REQUESTED: [\"job\", \"pay\", \"link\"]" in fake_claude.last_stdin


def test_smart_match_for_left_out_fields(db, site, fake_claude):
    _, items = run(db, f"{site}/jobs", max_pages=1, exclude=["firma"])
    assert "company" not in items[0] and {"title", "salary", "url"} <= set(items[0])


def test_exact_mode_never_calls_the_llm(db, site, fake_claude):
    _, items = run(db, f"{site}/jobs", max_pages=1, fields=["job", "pay"], field_match="exact")
    assert items and all(item == {} for item in items)   # no column is called "job" or "pay"
    _, items = run(db, f"{site}/jobs", max_pages=1, exclude=["firma"], field_match="exact")
    assert "company" in items[0]
    assert fake_claude.calls == 1                       # the schema only (cached for the second run)


def test_failed_smart_match_falls_back_to_exact_names(db, site, fake_claude):
    fake_claude.set_mode("fail")                        # JSON-LD page: the schema needs no Claude
    job, items = run(db, f"{site}/ld", fields=["title", "job"])
    assert job["status"] == "done"
    assert [list(i) for i in items] == [["title"], ["title"]]
    assert "Smart field matching failed" in logs(job)


def test_claude_is_asked_again_only_when_new_columns_appear(db):
    asked = []

    def matcher(names, columns):
        asked.append((names, columns))
        return {"pay": ["salary"]}

    opts = ScrapeOptions(url="https://x.test", max_records=100, fields=["title", "pay"])
    collector = Collector(db, db.create_job(opts.url, opts.to_json()), opts, matcher)
    collector.add([{"title": "A", "salary": "1", "city": "X"}])
    collector.add([{"title": "B", "salary": "2", "city": "Y"}])
    assert asked == [(["pay"], ["city", "salary", "title"])]   # exact names are not sent to Claude
    collector.add([{"title": "C", "salary": "3", "bonus": "5"}])
    assert len(asked) == 2
    assert collector.db.get_items(collector.job_id) == [
        {"title": "A", "salary": "1"}, {"title": "B", "salary": "2"}, {"title": "C", "salary": "3"},
    ]


def test_a_failed_later_call_keeps_the_earlier_matches(db):
    replies = iter([{"pay": ["salary"]}, {}])         # the second call fails ({} = nothing from Claude)
    opts = ScrapeOptions(url="https://x.test", max_records=100, fields=["pay"])
    collector = Collector(db, db.create_job(opts.url, opts.to_json()), opts, lambda *a: next(replies))
    collector.add([{"salary": "1"}])
    collector.add([{"salary": "2", "bonus": "5"}])     # new column: Claude is asked again
    assert collector.db.get_items(collector.job_id) == [{"salary": "1"}, {"salary": "2"}]


def test_exact_mode_ignores_the_matcher(db):
    opts = ScrapeOptions(url="https://x.test", max_records=100, fields=["pay"], field_match="exact")
    collector = Collector(db, db.create_job(opts.url, opts.to_json()), opts, lambda *a: pytest.fail("LLM called"))
    collector.add([{"salary": "1"}])
    assert collector.db.get_items(collector.job_id) == [{}]


def test_match_fields_returns_only_real_columns(fake_claude):
    assert llm.match_fields(["link", "zzz"], ["title", "url"], get_settings()) == {"link": ["url"], "zzz": []}


def test_match_fields_rejects_an_unusable_reply(fake_claude):
    fake_claude.set_mode("garbage")
    with pytest.raises(llm.LLMError):
        llm.match_fields(["pay"], ["salary"], get_settings())


def test_api_and_ui_offer_both_modes(db):
    app = create_app(db=db, pipeline=Pipeline(db, get_settings()))
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        page = c.get("/").text
        assert 'id="exactfields" type="checkbox" aria' in page and "Only exact matches" in page   # off by default
        assert "Uses an LLM call" in page and "No LLM call" in page          # one per option, shown one at a time
        for which in ("only", "skip"):                                       # lists with an add box + button
            assert f'id="{which}-list"' in page and f'id="{which}-new"' in page and f'id="{which}-add"' in page
        for mode in ("llm", "exact"):
            r = c.post("/api/jobs", json={"url": "https://x.test", "max_records": 1, "field_match": mode})
            assert db.get_job(r.json()["id"])["options"]["field_match"] == mode
        r = c.post("/api/jobs", json={"url": "https://x.test", "max_records": 1})
        assert db.get_job(r.json()["id"])["options"]["field_match"] == "llm"
        assert c.post("/api/jobs", json={"url": "https://x.test", "max_records": 1, "field_match": "fuzzy"}).status_code == 422


def test_cli_field_match_option():
    parse = lambda *a: build_parser().parse_args(["scrape", "https://x.test", "-n", "5", *a])  # noqa: E731
    assert parse().field_match == "llm"
    assert parse("--field-match", "exact").field_match == "exact"
    with pytest.raises(SystemExit):
        parse("--field-match", "fuzzy")
