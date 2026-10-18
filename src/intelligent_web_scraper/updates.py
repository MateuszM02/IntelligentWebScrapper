"""Is this the newest IntelligentWebScraper? Checked when the app starts.

Two ways to be out of date:
1. The folder it was installed from has a newer version (you ran `git pull` but not the installer).
2. GitHub has a newer version than that folder (you have not pulled yet). This uses the folder's own
   git checkout and your existing git login, with a short timeout and no prompts; skipped for ZIP
   downloads, when offline, or with INTELLIGENT_WEB_SCRAPER_NO_UPDATE_CHECK=1.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field
from importlib import metadata
from pathlib import Path
from urllib.parse import unquote, urlparse
from urllib.request import url2pathname

from . import __version__

VERSION_FILE = Path("src") / "intelligent_web_scraper" / "__init__.py"
GIT_TIMEOUT_S = 6


def parse(version: str) -> tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"\d+", version))


def is_newer(candidate: str | None, than: str) -> bool:
    return bool(candidate) and parse(candidate) > parse(than)


def version_in(text: str) -> str | None:
    m = re.search(r'^__version__\s*=\s*["\']([^"\']+)["\']', text, re.M)
    return m.group(1) if m else None


def installed_from() -> Path | None:
    """The folder this copy was installed from (recorded by the installer in direct_url.json)."""
    try:
        raw = metadata.distribution("intelligent-web-scraper").read_text("direct_url.json")
    except metadata.PackageNotFoundError:
        return None
    if not raw:
        return None
    try:
        url = json.loads(raw).get("url", "")
    except ValueError:
        return None
    parsed = urlparse(url)
    if parsed.scheme != "file":
        return None
    path = Path(url2pathname(unquote(parsed.path)) if os.name == "nt" else unquote(parsed.path))
    return path if (path / VERSION_FILE).is_file() else None


def _git(folder: Path, *args: str) -> str | None:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never", "GIT_ASKPASS": "echo"}
    try:
        proc = subprocess.run(
            ["git", "-C", str(folder), *args], capture_output=True, text=True,
            timeout=GIT_TIMEOUT_S, env=env, stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return proc.stdout if proc.returncode == 0 else None


def github_version(folder: Path) -> str | None:
    """The version on the branch the folder's git checkout tracks (fetched first), or None."""
    prefix = _git(folder, "rev-parse", "--show-prefix")
    if prefix is None:
        return None                          # not a git checkout (e.g. a ZIP download)
    _git(folder, "fetch", "--quiet")
    text = _git(folder, "show", f"@{{upstream}}:{prefix.strip()}{VERSION_FILE.as_posix()}")
    return version_in(text) if text else None


@dataclass
class UpdateStatus:
    current: str
    folder: Path | None = None
    folder_version: str | None = None
    github_version: str | None = None
    warnings: list[str] = field(default_factory=list)


def installer_command(folder: Path) -> str:
    if sys.platform == "win32":
        return f'powershell -ExecutionPolicy Bypass -File "{folder / "install.ps1"}"'
    return f'sh "{folder / "install.sh"}"'


def check(online: bool | None = None) -> UpdateStatus:
    """Compare this copy with its install folder and with GitHub; warnings say what to run."""
    status = UpdateStatus(current=__version__)
    folder = installed_from()
    if folder is None:
        return status
    status.folder = folder
    status.folder_version = version_in((folder / VERSION_FILE).read_text(encoding="utf-8", errors="replace"))
    if online is None:
        online = os.environ.get("INTELLIGENT_WEB_SCRAPER_NO_UPDATE_CHECK") != "1"
    if online:
        status.github_version = github_version(folder)

    if is_newer(status.folder_version, status.current):
        status.warnings.append(
            f"you are using IntelligentWebScraper {status.current} instead of the newest {status.folder_version} "
            f"(already downloaded to {folder}). Update with: {installer_command(folder)}"
        )
    newest_here = max(status.current, status.folder_version or status.current, key=parse)
    if is_newer(status.github_version, newest_here):
        status.warnings.append(
            f"you are using IntelligentWebScraper {status.current} instead of the newest {status.github_version} "
            f"(on GitHub). Update with: git -C \"{folder}\" pull, then {installer_command(folder)}"
        )
    return status
