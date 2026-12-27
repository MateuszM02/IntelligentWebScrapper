"""Tests for mandatory/forbidden column-name matching, zero-LLM schema gate, and saved presets."""
from __future__ import annotations

from fastapi.testclient import TestClient
from test_pipeline import run

# isort: split
from intelligent_web_scraper import server
from intelligent_web_scraper.collect import (
    Collector,
    ScrapeOptions,
    match_columns_deterministically,
)
from intelligent_web_scraper.config import get_settings
from intelligent_web_scraper.extract import Extractor
from intelligent_web_scraper.fetch import Page
from intelligent_web_scraper.pipeline import Pipeline


def test_deterministic_column_matcher_handles_case_and_separators_with_zero_llm():
    matched, unmatched = match_columns_deterministically(
        ["Title", "Job-Salary", "url", "unknown_col"],
        ["title", "job_salary", "url", "company"],
    )
    assert matched == {"Title": ["title"], "Job-Salary": ["job_salary"], "url": ["url"]}
    assert unmatched == ["unknown_col"]


def test_normalized_mandatory_and_forbidden_columns_make_zero_llm_calls(db, site, fake_claude):
    # First run learns & caches the schema (1 LLM call)
    run(db, f"{site}/jobs", max_pages=1)
    assert fake_claude.calls == 1

    # Second run requests Title/Salary (different case!) as mandatory and Company as forbidden:
    # cached schema covers all mandatory columns deterministically -> 0 extra LLM calls!
    job, items = run(
        db, f"{site}/jobs", max_pages=1,
        fields=["Title", "Salary", "url"],
        exclude=["Company"],
    )
    assert job["status"] == "done" and job["method"] == "schema"
    assert fake_claude.calls == 1  # ZERO schema LLM call AND ZERO field-match LLM call!
    assert items and list(items[0]) == ["title", "salary", "url"]
    assert all("company" not in row for row in items)


def test_unmatched_mandatory_columns_checked_by_llm_without_regenerating_schema_when_mapped(db, site, fake_claude):
    # Seed cached schema (1 LLM call)
    run(db, f"{site}/jobs", max_pages=1)
    assert fake_claude.calls == 1

    # Now request semantic aliases ("job", "pay", "link"):
    # LLM checks unmatched names -> maps all 3 to existing cached columns -> NO schema LLM call!
    # And Collector reuses Extractor's mapping so only 1 field-check LLM call happens (total calls = 2, not 3).
    job, items = run(db, f"{site}/jobs", max_pages=1, fields=["job", "pay", "link"])
    assert job["status"] == "done" and job["method"] == "schema"
    assert fake_claude.calls == 2  # 1 initial schema + 1 LLM column-check (0 schema regen, 0 duplicate field match)
    assert list(items[0]) == ["title", "salary", "url"]


def test_cached_schema_missing_mandatory_column_triggers_schema_regeneration_with_hints(db):
    html = """
    <div class="card"><h2 class="t">Dev A</h2><span class="p">10k</span><span class="d">2026-01-01</span></div>
    <div class="card"><h2 class="t">Dev B</h2><span class="p">12k</span><span class="d">2026-01-02</span></div>
    """
    # Cached schema only extracts title & salary (misses mandatory posted_date)
    old_schema = {
        "item_selector": ".card",
        "fields": [
            {"name": "title", "selector": ".t", "type": "text", "multiple": False},
            {"name": "salary", "selector": ".p", "type": "text", "multiple": False},
        ],
        "next_page": None,
    }
    db.save_schema("example.test", old_schema)

    gen_calls = []

    def fake_gen(url, page_html, feedback, required_fields=None, forbidden_fields=None):
        gen_calls.append((required_fields, forbidden_fields))
        return {
            "item_selector": ".card",
            "fields": [
                {"name": "title", "selector": ".t", "type": "text", "multiple": False},
                {"name": "posted_date", "selector": ".d", "type": "text", "multiple": False},
            ],
            "next_page": None,
        }

    # LLM column check confirms "posted_date" is NOT in ["salary", "title"] -> triggers schema regeneration!
    llm_checks = []

    def fake_match(names, cols):
        llm_checks.append((names, cols))
        return {n: [] for n in names}

    logs = []
    extractor = Extractor(db, fake_gen, logs.append)
    res = extractor.extract(
        "example.test",
        Page(url="https://example.test/jobs", html=html, status=200, tier="http"),
        required_fields=["title", "posted_date"],
        forbidden_fields=["salary"],
        match_fields=fake_match,
    )
    assert res is not None and res.method == "schema-new"
    assert llm_checks == [(["posted_date"], ["salary", "title"])]
    assert gen_calls == [(["title", "posted_date"], ["salary"])]
    assert all("posted_date" in r and "salary" not in r for r in res.rows)


def test_forbidden_columns_always_excluded_even_when_listed_in_mandatory(db):
    opts = ScrapeOptions(url="https://x.test", max_records=10, fields=["title", "secret"], exclude=["secret"])
    collector = Collector(db, db.create_job(opts.url, opts.to_json()), opts, lambda *a: {})
    collector.add([{"title": "Dev", "secret": "hidden", "extra": "1"}])
    assert db.get_items(collector.job_id) == [{"title": "Dev"}]


def test_presets_api_crud(db, monkeypatch, tmp_path):
    monkeypatch.setenv("INTELLIGENT_WEB_SCRAPER_HOME", str(tmp_path))
    app = server.create_app(db=db, pipeline=Pipeline(db, get_settings()))
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        assert c.get("/api/presets").json() == {}
        r = c.post("/api/presets", json={
            "name": "Polish Jobs",
            "url": "https://justjoin.it",
            "max_records": 200,
            "fields": ["title", "salary", "url"],
            "exclude": ["logo"],
            "field_match": "llm",
        })
        assert r.status_code == 200 and "Polish Jobs" in r.json()["presets"]
        assert c.get("/api/presets").json()["Polish Jobs"]["fields"] == ["title", "salary", "url"]
        assert c.delete("/api/presets/Polish%20Jobs").status_code == 200
        assert c.get("/api/presets").json() == {}
        assert c.delete("/api/presets/Nope").status_code == 404


def test_htmltrim_strips_base64_data_uris_media_tags_and_empty_attrs():
    from intelligent_web_scraper.htmltrim import trim_html

    raw = (
        '<div class="   " id="">'
        '<canvas>ignored</canvas><video src="x.mp4">v</video>'
        '<img src="data:image/png;base64,' + ("A" * 500) + '" class="logo">'
        '<a href="javascript:void(0)">noop</a>'
        '<a href="/job/1" class="job-link">Python Dev</a>'
        '</div>'
    )
    trimmed = trim_html(raw)
    assert "data:image/png" not in trimmed
    assert "javascript:" not in trimmed
    assert "<canvas" not in trimmed and "<video" not in trimmed
    assert 'class=""' not in trimmed and 'id=""' not in trimmed
    assert 'href="/job/1"' in trimmed and "Python Dev" in trimmed


def test_per_job_llm_usage_is_tracked_in_db(db, site, fake_claude):
    # First run generates schema -> 1 AI call with tokens recorded
    job1, _ = run(db, f"{site}/jobs", max_pages=1)
    assert job1["usage"]["calls"] == 1
    assert job1["usage"]["input_tokens"] > 0

    # Second run uses cached schema + deterministic column match -> 0 AI calls, 0 tokens!
    job2, _ = run(db, f"{site}/jobs", max_pages=1, fields=["Title", "Salary", "url"])
    assert job2["usage"] == {"calls": 0, "input_tokens": 0, "output_tokens": 0}


def test_verifier_bug1_regenerated_synonym_column_not_dropped_by_stale_field_cache(db):
    html = """
    <div class="card"><h2 class="t">Dev A</h2><span class="p">10k</span><span class="d">2026-01-01</span></div>
    <div class="card"><h2 class="t">Dev B</h2><span class="p">12k</span><span class="d">2026-01-02</span></div>
    """
    db.save_schema("example.test", {
        "item_selector": ".card",
        "fields": [
            {"name": "title", "selector": ".t", "type": "text", "multiple": False},
            {"name": "salary", "selector": ".p", "type": "text", "multiple": False},
        ],
        "next_page": None,
    })

    def fake_gen(url, page_html, feedback, required_fields=None, forbidden_fields=None):
        # Regenerated schema names the new field "posted_at" (synonym of requested "posting_date")
        return {
            "item_selector": ".card",
            "fields": [
                {"name": "title", "selector": ".t", "type": "text", "multiple": False},
                {"name": "posted_at", "selector": ".d", "type": "text", "multiple": False},
            ],
            "next_page": None,
        }

    def fake_match(names, cols):
        return {n: (["posted_at"] if n == "posting_date" and "posted_at" in cols else []) for n in names}

    shared_mapping: dict[str, list[str]] = {}
    opts = ScrapeOptions(url="https://example.test/jobs", max_records=10, fields=["title", "posting_date"])
    job_id = db.create_job(opts.url, opts.to_json())
    collector = Collector(db, job_id, opts, fake_match, shared_mapping=shared_mapping)
    extractor = Extractor(db, fake_gen, lambda _: None)
    res = extractor.extract(
        "example.test",
        Page(url=opts.url, html=html, status=200, tier="http"),
        required_fields=opts.fields,
        match_fields=fake_match,
        field_cache=shared_mapping,
    )
    assert res is not None and res.method == "schema-new"
    collector.add(res.rows, base_url=opts.url)
    stored = db.get_items(job_id)
    assert stored == [
        {"title": "Dev A", "posted_at": "2026-01-01"},
        {"title": "Dev B", "posted_at": "2026-01-02"},
    ]
    assert collector.missing_mandatory == []


def test_verifier_bug2_offline_ai_preserves_working_cached_schema(db, site, fake_claude):
    # Seed cached schema while AI is online
    run(db, f"{site}/jobs", max_pages=1)
    # Now AI goes offline; requesting an alias in `fields` must NOT discard the working cached schema
    fake_claude.set_mode("fail")
    job, items = run(db, f"{site}/jobs", max_pages=1, fields=["title", "job"])
    assert job["status"] == "done" and job["method"] == "schema"
    assert len(items) == 4 and all(list(i) == ["title"] for i in items)


def test_verifier_bug3_presets_validate_numeric_limits_and_support_slashes_in_names(db, monkeypatch, tmp_path):
    monkeypatch.setenv("INTELLIGENT_WEB_SCRAPER_HOME", str(tmp_path))
    app = server.create_app(db=db, pipeline=Pipeline(db, get_settings()))
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        assert c.post("/api/presets", json={"name": "Bad", "max_records": "abc"}).status_code == 400
        assert c.post("/api/presets", json={"name": "Bad2", "max_records": 0}).status_code == 400
        assert c.post("/api/presets", json={"name": "Bad3", "max_records": True}).status_code == 400
        assert c.post("/api/presets", json={"name": "Bad4", "max_pages": "ten"}).status_code == 400

        # Preset name containing "/" can be created and deleted cleanly via query param AND path
        assert c.post("/api/presets", json={"name": "Jobs / Warsaw", "max_records": 50}).status_code == 200
        assert c.delete("/api/presets", params={"name": "Jobs / Warsaw"}).status_code == 200
        assert c.get("/api/presets").json() == {}

        assert c.post("/api/presets", json={"name": "A/B", "max_records": 50}).status_code == 200
        assert c.delete("/api/presets/A/B").status_code == 200
        assert c.get("/api/presets").json() == {}


def test_verifier_low1_forbidden_wins_over_mandatory_in_extractor_hints(db):
    html = """
    <div class="card"><h2 class="t">Dev A</h2><span class="p">10k</span></div>
    <div class="card"><h2 class="t">Dev B</h2><span class="p">12k</span></div>
    """
    db.save_schema("example.test", {
        "item_selector": ".card",
        "fields": [{"name": "title", "selector": ".t", "type": "text", "multiple": False}],
        "next_page": None,
    })
    gen_calls = []
    extractor = Extractor(db, lambda *a, **k: gen_calls.append((a, k)) or {}, lambda _: None)
    # "secret" is in BOTH mandatory and forbidden -> forbidden wins, so cached schema is NOT regenerated!
    res = extractor.extract(
        "example.test",
        Page(url="https://example.test/jobs", html=html, status=200, tier="http"),
        required_fields=["title", "secret"],
        forbidden_fields=["secret"],
        match_fields=lambda names, cols: {n: [] for n in names},
    )
    assert res is not None and res.method == "schema" and gen_calls == []
