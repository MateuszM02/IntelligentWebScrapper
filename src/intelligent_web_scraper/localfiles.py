"""Reading saved web pages (HTML, MHTML), PDFs, text and JSON files from disk."""
from __future__ import annotations

import codecs
import json
import re
from dataclasses import dataclass
from email import policy
from email.parser import BytesParser
from pathlib import Path
from typing import Any

from lxml import html as lxml_html

from .errors import UserError
from .structured import _find_record_lists, _scalar_count, flatten

MAX_PDF_PAGES = 300
CHUNK_CHARS = 14_000
MAX_CHUNKS = 10
SAVED_FROM = re.compile(r"<!--\s*saved from url=\(\d+\)(\S+?)\s*-->", re.IGNORECASE)


class LocalFileError(UserError):
    """A file can't be read or has nothing to extract."""


# ----------------------------------------------------------------------------- text / html
def decode_text(data: bytes) -> str:
    """Bytes of an HTML/text file -> str, honouring BOMs and <meta charset> (Polish pages!)."""
    if data.startswith(codecs.BOM_UTF8):
        return data[3:].decode("utf-8", "replace")
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return data.decode("utf-16", "replace")
    head = data[:4096].decode("ascii", "ignore")
    declared = re.search(r"""<meta[^>]+charset\s*=\s*["']?\s*([\w\-:.]+)""", head, re.IGNORECASE) or re.search(
        r"""<\?xml[^>]*encoding\s*=\s*["']([\w\-]+)""", head, re.IGNORECASE
    )
    if declared:
        try:
            return data.decode(declared.group(1), "replace")
        except LookupError:
            pass
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("cp1250", "replace")


def _strip_xml_declaration(text: str) -> str:
    # lxml refuses str input that still carries an encoding declaration.
    return re.sub(r"^\s*<\?xml[^>]*\?>", "", text)


def original_url(html: str) -> str | None:
    """The web address a saved page came from, if the file says so."""
    m = SAVED_FROM.search(html[:3000])
    if m and m.group(1).startswith(("http://", "https://")):
        return m.group(1)
    try:
        doc = lxml_html.fromstring(html)
    except Exception:  # noqa: BLE001
        return None
    for xpath in ("//base/@href", "//link[@rel='canonical']/@href", "//meta[@property='og:url']/@content"):
        for value in doc.xpath(xpath):
            value = str(value).strip()
            if value.startswith(("http://", "https://")):
                return value
    return None


MAX_LOCAL_FILE_BYTES = 100 * 1024 * 1024


def _read_bytes_capped(path: Path, max_bytes: int = MAX_LOCAL_FILE_BYTES) -> bytes:
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise LocalFileError(f"Could not read {path.name}: {exc}") from exc
    if size > max_bytes:
        raise LocalFileError(f"{path.name} is larger than {max_bytes // (1024 * 1024)} MB")
    return path.read_bytes()


def load_html(path: Path) -> tuple[str, str | None]:
    html = _strip_xml_declaration(decode_text(_read_bytes_capped(path)))
    return html, original_url(html)


def load_mhtml(path: Path) -> tuple[str, str | None]:
    """Chrome's 'Webpage, Single File' (.mhtml): a MIME bundle with the HTML as one part."""
    try:
        msg = BytesParser(policy=policy.default).parsebytes(_read_bytes_capped(path))
    except LocalFileError:
        raise
    except Exception as exc:
        raise LocalFileError(f"Could not read {path.name}: {exc}") from exc
    part = msg if msg.get_content_type() == "text/html" else next(
        (p for p in msg.walk() if p.get_content_type() == "text/html"), None
    )
    if part is None:
        raise LocalFileError(f"No HTML page found inside {path.name}")
    try:
        html = part.get_content()
    except Exception:  # noqa: BLE001 - unknown charset etc.
        html = decode_text(part.get_payload(decode=True) or b"")
    html = _strip_xml_declaration(html)
    where = msg.get("Snapshot-Content-Location") or part.get("Content-Location") or msg.get("Content-Location")
    where = str(where).strip() if where else None
    if not (where and where.startswith(("http://", "https://"))):
        where = original_url(html)
    return html, where


# ----------------------------------------------------------------------------------- json
def rows_from_json_file(path: Path) -> list[dict[str, Any]]:
    try:
        data = json.loads(decode_text(_read_bytes_capped(path)).lstrip("\ufeff"))
    except json.JSONDecodeError as exc:
        raise LocalFileError(f"{path.name} is not valid JSON: {exc}") from exc
    if isinstance(data, dict):
        found: list[list[dict[str, Any]]] = []
        _find_record_lists(data, found)
        data = max(found, key=lambda lst: len(lst) * sum(_scalar_count(d) for d in lst), default=[data])
    if not isinstance(data, list) or not all(isinstance(x, dict) for x in data) or not data:
        raise LocalFileError(f"{path.name} contains no list of records")
    return [flatten(d) for d in data]     # the user chose this file: accept whatever records it holds


# ------------------------------------------------------------------------------------ pdf
@dataclass
class PdfContent:
    pages: list[str]
    tables: list[list[list[str | None]]]   # every table found, in reading order
    truncated: bool = False


def read_pdf(path: Path, max_pages: int = MAX_PDF_PAGES) -> PdfContent:
    try:
        import pdfplumber
    except ImportError as exc:  # pragma: no cover - depends on the install
        raise LocalFileError("PDF support is not installed (pip install pdfplumber)") from exc
    pages: list[str] = []
    tables: list[list[list[str | None]]] = []
    try:
        with pdfplumber.open(path) as pdf:
            total = len(pdf.pages)
            for page in pdf.pages[:max_pages]:
                pages.append(page.extract_text() or "")
                tables.extend(page.extract_tables() or [])
    except Exception as exc:
        name = type(exc).__name__
        if "Password" in name or "Encrypt" in name:
            raise LocalFileError(f"{path.name} is password-protected") from exc
        raise LocalFileError(f"Could not read {path.name}: {name}: {exc}") from exc
    return PdfContent(pages=pages, tables=tables, truncated=total > max_pages)


def _cell(value: str | None) -> str:
    return " ".join((value or "").split())


def _looks_like_header(cells: list[str]) -> bool:
    filled = [c for c in cells if c]
    if len(filled) < max(2, len(cells) // 2):
        return False
    if len(set(filled)) != len(filled):
        return False
    numeric = sum(1 for c in filled if re.fullmatch(r"[\d\s.,%/:+\-–€$zł]+(zł|pln|eur)?", c, re.IGNORECASE))
    return numeric <= len(filled) // 3


def _unique_names(cells: list[str]) -> list[str]:
    names: list[str] = []
    for i, cell in enumerate(cells, 1):
        name = cell or f"col{i}"
        base, n = name, 2
        while name in names:
            name, n = f"{base}_{n}", n + 1
        names.append(name)
    return names


def tables_to_rows(tables: list[list[list[str | None]]]) -> list[dict[str, Any]]:
    """Turn PDF tables into records. A header row repeated on every page is recognised."""
    rows: list[dict[str, Any]] = []
    header: list[str] | None = None
    for table in tables:
        cleaned = [[_cell(c) for c in row] for row in table if row and any(_cell(c) for c in row)]
        if not cleaned or max(len(r) for r in cleaned) < 2:
            continue
        first, body = cleaned[0], cleaned[1:]
        if header is not None and first == header:
            pass                                         # repeated header on a continuation page
        elif _looks_like_header(first):
            header, body = first, cleaned[1:]
        elif header is not None and len(first) == len(header):
            body = cleaned                               # continuation without a header row
        else:
            header, body = [f"col{i}" for i in range(1, len(first) + 1)], cleaned
        names = _unique_names(header)
        for row in body:
            if row == header:
                continue
            record = {n: (row[i] if i < len(row) else "") for i, n in enumerate(names)}
            if any(record.values()):
                rows.append(record)
    return rows if len(rows) >= 2 else []


def chunk_pages(pages: list[str], max_chars: int = CHUNK_CHARS) -> list[str]:
    """Group page texts into chunks of at most `max_chars`, splitting only on page/line breaks."""
    chunks: list[str] = []
    current = ""
    for text in pages:
        for piece in _split_long(text, max_chars):
            if current and len(current) + len(piece) + 2 > max_chars:
                chunks.append(current)
                current = ""
            current = f"{current}\n\n{piece}" if current else piece
    if current.strip():
        chunks.append(current)
    return chunks


def _split_long(text: str, max_chars: int) -> list[str]:
    text = text.strip()
    if len(text) <= max_chars:
        return [text] if text else []
    out, buf = [], ""
    for line in text.splitlines():
        pieces = [line] if len(line) <= max_chars else [
            line[i:i + max_chars] for i in range(0, len(line), max_chars)
        ]
        for piece in pieces:
            if buf and len(buf) + len(piece) + 1 > max_chars:
                out.append(buf)
                buf = ""
            buf = f"{buf}\n{piece}" if buf else piece
    if buf:
        out.append(buf)
    return out
