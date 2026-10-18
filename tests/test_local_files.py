from __future__ import annotations

import email.message
import json

import pytest

from intelligent_web_scraper.sources import SourceError, resolve_source

from conftest import listing_html
from test_pipeline import run
from test_server_cli import client, wait_done
from intelligent_web_scraper.cli import main


def make_pdf_table(path, rows):
    from reportlab.lib.pagesizes import A4
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle
    from reportlab.lib import colors

    table = Table(rows)
    table.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.5, colors.black)]))
    SimpleDocTemplate(str(path), pagesize=A4).build([table])


def make_pdf_text(path, lines):
    from reportlab.pdfgen import canvas

    c = canvas.Canvas(str(path))
    y = 800
    for line in lines:
        c.drawString(60, y, line)
        y -= 18
    c.save()


# ------------------------------------------------------------------ source resolution
def test_resolve_variants(tmp_path):
    f = tmp_path / "page.html"
    f.write_text("<html></html>", encoding="utf-8")
    assert resolve_source(str(f)).kind == "file"
    assert resolve_source(f'"{f}"').kind == "file"                       # Windows "Copy as path"
    assert resolve_source(f.as_uri()).kind == "file"
    assert resolve_source(str(tmp_path)).kind == "dir"
    assert resolve_source("https://example.com/x").kind == "web"
    web = resolve_source("localhost:3000/jobs")
    assert web.kind == "web" and web.location.startswith("http://localhost:3000")


def test_resolve_errors(tmp_path):
    (tmp_path / "x.exe").write_text("x")
    with pytest.raises(SourceError, match="Unsupported"):
        resolve_source(str(tmp_path / "x.exe"))
    with pytest.raises(SourceError):
        resolve_source(str(tmp_path / "missing.html"))
    with pytest.raises(SourceError):
        resolve_source("   ")


# ------------------------------------------------------------------ HTML / MHTML
def test_saved_html_file_uses_claude_once_then_cache(db, fake_claude, tmp_path):
    f = tmp_path / "jobs.html"
    f.write_text("<!-- saved from url=(0036)https://careers.test/jobs -->\n" + listing_html("jobs", 1), encoding="utf-8")
    job, items = run(db, str(f))
    assert job["status"] == "done" and len(items) == 4, job["error"]
    assert fake_claude.calls == 1
    g = tmp_path / "again.html"
    g.write_text(f.read_text(encoding="utf-8"), encoding="utf-8")
    job2, items2 = run(db, str(g))                                       # same original site -> cached schema
    assert len(items2) == 4 and fake_claude.calls == 1


def test_file_url_and_quotes(db, fake_claude, tmp_path):
    f = tmp_path / "list.html"
    f.write_text(listing_html("jobs", 1), encoding="utf-8")
    _, items = run(db, f.as_uri())
    assert len(items) == 4
    _, items = run(db, f'"{f}"', max_records=2)
    assert len(items) == 2


def test_non_utf8_html_is_decoded(db, fake_claude, tmp_path):
    html = listing_html("jobs", 1).replace("Python Developer 1", "Programista Łódź 1")
    html = html.replace("<head>", '<head><meta charset="windows-1250">', 1) if "<head>" in html else '<meta charset="windows-1250">' + html
    f = tmp_path / "pl.html"
    f.write_bytes(html.encode("cp1250"))
    _, items = run(db, str(f))
    assert items[0]["title"] == "Programista Łódź 1"


def test_mhtml_file(db, fake_claude, tmp_path):
    msg = email.message.EmailMessage()
    msg["Snapshot-Content-Location"] = "https://careers.test/jobs"
    msg["Subject"] = "saved"
    msg.set_content(listing_html("jobs", 1), subtype="html", charset="utf-8")
    f = tmp_path / "page.mhtml"
    f.write_bytes(msg.as_bytes())
    job, items = run(db, str(f))
    assert job["status"] == "done" and len(items) == 4, job["error"]


def test_empty_js_shell_file_explains(db, fake_claude, tmp_path):
    f = tmp_path / "shell.html"
    f.write_text('<html><body><div id="root"></div><script src="app.js"></script></body></html>', encoding="utf-8")
    job, _ = run(db, str(f))
    assert job["status"] == "error" and "fully loaded" in job["error"]
    assert fake_claude.calls == 0


# ------------------------------------------------------------------ JSON / text
def test_json_records_file(db, fake_claude, tmp_path):
    f = tmp_path / "offers.json"
    f.write_text(json.dumps({"offers": [{"title": "A", "pay": 1}, {"title": "B", "pay": 2}, {"title": "C", "pay": 3}]}))
    job, items = run(db, str(f))
    assert job["status"] == "done" and [i["title"] for i in items] == ["A", "B", "C"]
    assert fake_claude.calls == 0


def test_text_file_goes_through_claude(db, fake_claude, tmp_path):
    f = tmp_path / "notes.txt"
    f.write_text("Some pasted offers\n" * 20, encoding="utf-8")
    job, items = run(db, str(f))
    assert job["status"] == "done" and len(items) == 3
    assert items[0]["title"] == "Record 1-1"
    assert fake_claude.calls == 1


def test_text_file_with_no_records_fails_clearly(db, fake_claude, tmp_path):
    fake_claude.set_mode("empty")
    f = tmp_path / "notes.txt"
    f.write_text("nothing here", encoding="utf-8")
    job, _ = run(db, str(f))
    assert job["status"] == "error" and "No repeated records" in job["error"]


# ------------------------------------------------------------------ PDF
def test_pdf_table_needs_no_claude(db, fake_claude, tmp_path):
    f = tmp_path / "prices.pdf"
    make_pdf_table(f, [["Product", "Price"], ["Laptop", "3000"], ["Mouse", "50"], ["Monitor", "900"]])
    job, items = run(db, str(f))
    assert job["status"] == "done" and job["method"] == "pdf-table", job["error"]
    assert items == [
        {"Product": "Laptop", "Price": "3000"},
        {"Product": "Mouse", "Price": "50"},
        {"Product": "Monitor", "Price": "900"},
    ]
    assert fake_claude.calls == 0


def test_pdf_text_is_sent_to_claude(db, fake_claude, tmp_path):
    f = tmp_path / "offer.pdf"
    make_pdf_text(f, [f"Senior Engineer position number {n} at ACME" for n in range(10)])
    job, items = run(db, str(f))
    assert job["status"] == "done" and job["method"] == "pdf-text", job["error"]
    assert len(items) == 3 and fake_claude.calls == 1
    assert "Senior Engineer position number 3" in fake_claude.last_stdin


def test_pdf_without_text_layer_is_explained(db, fake_claude, tmp_path):
    from reportlab.pdfgen import canvas

    f = tmp_path / "scan.pdf"
    c = canvas.Canvas(str(f))
    c.rect(50, 50, 100, 100)
    c.save()
    job, _ = run(db, str(f))
    assert job["status"] == "error" and "no text layer" in job["error"]
    assert fake_claude.calls == 0


def test_broken_pdf_is_a_clean_error(db, fake_claude, tmp_path):
    f = tmp_path / "bad.pdf"
    f.write_bytes(b"this is not a pdf")
    job, _ = run(db, str(f))
    assert job["status"] == "error" and job["error"]


# ------------------------------------------------------------------ folders
def test_folder_mode_adds_source_file_and_skips_bad_files(db, fake_claude, tmp_path):
    d = tmp_path / "saved"
    d.mkdir()
    (d / "a.json").write_text(json.dumps([{"title": "A1", "pay": 1}, {"title": "A2", "pay": 2}, {"title": "A3", "pay": 3}]))
    (d / "b.json").write_text(json.dumps([{"title": "B1", "pay": 1}, {"title": "B2", "pay": 2}, {"title": "B3", "pay": 3}]))
    (d / "c.html").write_text('<html><body><div id="root"></div></body></html>', encoding="utf-8")
    (d / "ignore.exe").write_text("x")
    job, items = run(db, str(d))
    assert job["status"] == "done", job["error"]
    assert [(i["source_file"], i["title"]) for i in items][:2] == [("a.json", "A1"), ("a.json", "A2")]
    assert len(items) == 6
    assert any("c.html: skipped" in e["msg"] for e in job["log"])


def test_folder_record_limit(db, fake_claude, tmp_path):
    d = tmp_path / "saved"
    d.mkdir()
    for name in "ab":
        (d / f"{name}.json").write_text(json.dumps([{"title": f"{name}{n}", "pay": n} for n in range(5)]))
    _, items = run(db, str(d), max_records=7)
    assert len(items) == 7


def test_empty_folder(db, fake_claude, tmp_path):
    d = tmp_path / "empty"
    d.mkdir()
    job, _ = run(db, str(d))
    assert job["status"] == "error" and "No supported files" in job["error"]


# ------------------------------------------------------------------ server / CLI
def test_upload_then_scrape(db, fake_claude, tmp_path):
    with client(db) as c:
        r = c.post("/api/upload", params={"name": "jobs.html"}, content=listing_html("jobs", 1).encode("utf-8"))
        assert r.status_code == 200, r.text
        path = r.json()["path"]
        job = wait_done(c, c.post("/api/jobs", json={"url": path, "max_records": 100}).json()["id"])
        assert job["status"] == "done" and len(job["items"]) == 4


def test_upload_rejects_bad_names_and_types(db):
    with client(db) as c:
        assert c.post("/api/upload", params={"name": "evil.exe"}, content=b"x").status_code == 400
        assert c.post("/api/upload", params={"name": "../../x.html"}, content=b"<html></html>").status_code in (200, 400)
        assert c.post("/api/upload", params={"name": "a.html"}, content=b"").status_code == 400
        r = c.post("/api/upload", params={"name": "../../x.html"}, content=b"<html></html>")
        if r.status_code == 200:
            from pathlib import Path
            assert Path(r.json()["path"]).name == "x.html"             # directory part is dropped


def test_job_with_missing_file_is_rejected(db, tmp_path):
    with client(db) as c:
        assert c.post("/api/jobs", json={"url": str(tmp_path / "nope.html"), "max_records": 10}).status_code == 400


def test_cli_scrape_of_a_file(fake_claude, tmp_path, capsys):
    f = tmp_path / "x.json"
    f.write_text(json.dumps([{"title": "A", "pay": 1}, {"title": "B", "pay": 2}, {"title": "C", "pay": 3}]))
    out = tmp_path / "out.json"
    assert main(["scrape", str(f), "-n", "50", "--format", "json", "-o", str(out)]) == 0
    assert len(json.loads(out.read_text(encoding="utf-8"))) == 3
