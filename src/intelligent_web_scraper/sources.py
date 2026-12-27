"""What the user typed in the URL box: a web address, a file, or a folder.

Accepts https://..., localhost:3000/x, file:///C:/x/page.html, C:\\x\\page.html, ~/x/report.pdf,
and quoted paths (Windows "Copy as path" adds quotes).
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import url2pathname

from .errors import UserError
from .fetch import FetchError, validate_url

HTML_EXT = {".html", ".htm", ".xhtml"}
MHTML_EXT = {".mhtml", ".mht"}
TEXT_EXT = {".txt", ".md"}
SUPPORTED_EXT = HTML_EXT | MHTML_EXT | TEXT_EXT | {".pdf", ".json"}
MAX_DIR_FILES = 200

_PATHISH = re.compile(r"^(?:[A-Za-z]:[\\/]|\\\\|/|\./|\.\./|\.\\|\.\.\\|~(?:[\\/]|$))")


class SourceError(UserError):
    """The input isn't a usable URL, file or folder."""


@dataclass(frozen=True)
class Source:
    kind: str       # "web" | "file" | "dir"
    location: str   # normalised URL, or absolute path


def _clean(text: str) -> str:
    t = text.strip()
    if len(t) >= 2 and t[0] == t[-1] and t[0] in "\"'":
        t = t[1:-1].strip()
    return t


def _file_url_to_path(url: str) -> Path:
    parsed = urlparse(url)
    if parsed.netloc and parsed.netloc.lower() != "localhost":
        return Path(url2pathname("//" + parsed.netloc + parsed.path))   # UNC share
    return Path(url2pathname(parsed.path))


def _local(path: Path) -> Source:
    path = path.resolve()
    if path.is_dir():
        return Source("dir", str(path))
    if path.is_file():
        ext = path.suffix.lower()
        if ext not in SUPPORTED_EXT:
            raise SourceError(
                f"Unsupported file type '{ext or path.name}'. Supported: "
                + ", ".join(sorted(SUPPORTED_EXT))
            )
        return Source("file", str(path))
    raise SourceError(f"Not a file or folder: {path}")


def resolve_source(text: str) -> Source:
    t = _clean(text or "")
    if not t:
        raise SourceError("Enter a web address or the path of a file or folder")
    if re.match(r"^https?://", t, re.IGNORECASE):
        return Source("web", _validated(t))
    if t.lower().startswith("file:"):
        path = _file_url_to_path(t)
        if not path.exists():
            raise SourceError(f"File or folder not found: {path}")
        return _local(path)

    candidate = Path(os.path.expandvars(os.path.expanduser(t)))
    try:
        exists = candidate.exists()
    except OSError:
        exists = False
    if exists:
        return _local(candidate)
    bare_name = "/" not in t and "\\" not in t
    if _PATHISH.match(t) or (bare_name and Path(t).suffix.lower() in SUPPORTED_EXT):
        raise SourceError(f"File or folder not found: {t}")
    return Source("web", _validated(t))


def _validated(url: str) -> str:
    try:
        return validate_url(url)
    except FetchError as exc:
        raise SourceError(str(exc)) from exc


def list_dir_files(folder: Path) -> list[Path]:
    """Supported files directly inside `folder` (not sub-folders), sorted by name."""
    files = [
        p for p in folder.iterdir()
        if p.is_file() and p.suffix.lower() in SUPPORTED_EXT
        and not p.name.startswith((".", "~$"))
    ]
    files.sort(key=lambda p: p.name.lower())
    return files[:MAX_DIR_FILES]
