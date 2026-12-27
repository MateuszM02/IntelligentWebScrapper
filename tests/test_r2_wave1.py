"""Regression tests for Round 2 Wave 1 fixes and security/DoS guards."""
from __future__ import annotations

import io
import json
import stat
import zipfile
from urllib.robotparser import RobotFileParser

import pytest

# isort: split
from intelligent_web_scraper import config, crawl, fetch, llm, updates
from intelligent_web_scraper.collect import ScrapeOptions


def test_http_fetcher_rejects_non_html_and_oversized_without_typeerror(monkeypatch):
    class _FakeResp:
        def __init__(self, status_code: int, content_type: str, chunks: list[bytes]) -> None:
            self.status_code = status_code
            self.headers = {"content-type": content_type}
            self.encoding = "utf-8"
            self.url = "https://example.com/file"
            self._chunks = chunks

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def iter_bytes(self):
            return iter(self._chunks)

    fetcher = fetch.HttpFetcher(config.Settings())
    try:
        monkeypatch.setattr(fetcher._client, "stream", lambda *_a, **_kw: _FakeResp(200, "application/pdf", [b"%PDF-1.4"]))
        with pytest.raises(fetch.FetchError, match="non-HTML") as exc_info:
            fetcher.fetch("https://example.com/file.pdf")
        assert exc_info.value.browser_may_help is False

        monkeypatch.setattr(fetch, "MAX_HTML_BYTES", 20)
        monkeypatch.setattr(fetcher._client, "stream", lambda *_a, **_kw: _FakeResp(200, "text/html", [b"a" * 15, b"b" * 15]))
        with pytest.raises(fetch.FetchError, match="limit") as size_exc:
            fetcher.fetch("https://example.com/huge")
        assert size_exc.value.browser_may_help is False
    finally:
        fetcher.close()


def test_archive_zip_and_download_guards(tmp_path, monkeypatch):
    # Backslash path rejected
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("a\\evil.txt", "x")
    buf.seek(0)
    with zipfile.ZipFile(buf) as zf, pytest.raises(ValueError, match="backslash"):
        updates._safe_extract_zip(zf, tmp_path / "ext1")

    # POSIX symlink rejected
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        info = zipfile.ZipInfo("link")
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        zf.writestr(info, "/etc/passwd")
    buf.seek(0)
    with zipfile.ZipFile(buf) as zf, pytest.raises(ValueError, match="symlink"):
        updates._safe_extract_zip(zf, tmp_path / "ext2")

    # Zip-bomb / max_bytes rejected
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("big.txt", "x" * 200)
    buf.seek(0)
    with zipfile.ZipFile(buf) as zf, pytest.raises(ValueError, match="size limit"):
        updates._safe_extract_zip(zf, tmp_path / "ext3", max_bytes=100)

    # _download_bytes_source caps streamed download and cleans partial file
    class _BigStream:
        def __init__(self, *_a, **_kw) -> None:
            self._left = 3

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def read(self, _n: int = 65536) -> bytes:
            if self._left <= 0:
                return b""
            self._left -= 1
            return b"z" * 50

    monkeypatch.setattr(updates, "urlopen", _BigStream)
    dst = tmp_path / "dl.zip"
    with pytest.raises(ValueError, match="size limit"):
        updates._download_bytes_source("https://example.com/a.zip", dst, max_bytes=100)
    assert not dst.exists()


def test_robots_size_cap_and_crawl_delay_cap(db, monkeypatch):
    class _RobotsResp:
        status_code = 200
        encoding = "utf-8"

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def iter_bytes(self):
            yield b"User-agent: *\nAllow: /\n# " + (b"x" * 500) + b"\nDisallow: /secret\n"

    monkeypatch.setattr(fetch, "MAX_ROBOTS_BYTES", 80)
    monkeypatch.setattr(fetch.httpx, "stream", lambda *_a, **_kw: _RobotsResp())
    parsed = fetch.robots_rules("https://example.com/jobs", config.Settings())
    assert parsed is not None and parsed.can_fetch(fetch.ROBOTS_AGENT, "https://example.com/secret") is True

    # Crawl-delay: 999 is capped at 60 s
    rules = RobotFileParser()
    rules.parse(["User-agent: *", "Crawl-delay: 999"])
    monkeypatch.setattr(crawl, "robots_rules", lambda _u, _s: rules)
    logs: list[str] = []

    class _DoneHTTP:
        tier = "http"

        def fetch(self, url: str) -> fetch.Page:
            ld = json.dumps([
                {"@type": "JobPosting", "title": "Dev 1", "hiringOrganization": {"name": "A"}, "jobLocation": "Warsaw"},
                {"@type": "JobPosting", "title": "Dev 2", "hiringOrganization": {"name": "B"}, "jobLocation": "Krakow"},
            ])
            return fetch.Page(url=url, html=f'<html><body><script type="application/ld+json">{ld}</script></body></html>', status=200, tier="http")

        def close(self) -> None:
            pass

    from intelligent_web_scraper.collect import Collector
    from intelligent_web_scraper.extract import Extractor

    opts = ScrapeOptions(url="https://example.com/jobs", max_records=10, max_pages=1)
    job_id = db.create_job(opts.url, opts.to_json())
    collector = Collector(db, job_id, opts, None, logs.append)
    extractor = Extractor(db, lambda *a, **k: {}, logs.append)
    wc = crawl.WebCrawl(
        opts.url, opts, config.Settings(delay_s=0.0), collector, extractor,
        {}, lambda _t, _s: _DoneHTTP(), lambda _s: None, logs.append,
    )
    wc.run()
    assert wc.delay == 60.0 and any("capped at 60 s" in m for m in logs)


def test_corrupt_settings_and_falsy_preset_fields(monkeypatch, tmp_path):
    monkeypatch.setenv("INTELLIGENT_WEB_SCRAPER_HOME", str(tmp_path))
    for name in config.ENV_MAP.values():
        monkeypatch.delenv(name, raising=False)
    (tmp_path / "settings.json").write_text(
        json.dumps({
            "provider": 123,
            "model": ["bad"],
            "claude_bin": True,
            "llm_timeout_s": True,
            "delay_s": 0.0,
            "scroll_pause_ms": 0,
            "sample_chars": False,
        }),
        encoding="utf-8",
    )
    s = config.get_settings()
    assert s.provider == "" and s.model == "strong" and s.claude_bin == "claude"
    assert s.llm_timeout_s == 300 and s.sample_chars == 60_000
    assert s.delay_s == 0.0 and s.scroll_pause_ms == 0

    assert config.save_preset("bad1", {"fields": False}) == ["fields must be a list of strings"]
    assert config.save_preset("bad2", {"exclude": ""}) == ["exclude must be a list of strings"]
    assert config.save_preset("bad3", {"fields": 0}) == ["fields must be a list of strings"]
    assert llm.extract_json_object("chatter {bad " * 5 + '{"k": 1}') == {"k": 1}
    assert llm.extract_json_array("chatter [bad " * 5 + '[{"k": 1}]') == [{"k": 1}]
