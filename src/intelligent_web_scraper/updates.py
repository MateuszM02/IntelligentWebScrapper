"""Version checks, git/archive updates, and delta release notes for IntelligentWebScraper.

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
import time
from dataclasses import dataclass, field
from importlib import metadata
from pathlib import Path
from urllib.parse import unquote, urlparse
from urllib.request import url2pathname, urlopen  # noqa: F401  (re-exported for updates_apply & tests)

from . import __version__
from .config import _atomic_write_json, data_dir

VERSION_FILE = Path("src") / "intelligent_web_scraper" / "__init__.py"
GIT_TIMEOUT_S = 6
UPDATE_GIT_TIMEOUT_S = 60
DEFAULT_VERSION_URL = "https://raw.githubusercontent.com/MateuszM02/IntelligentWebScrapper/main/src/intelligent_web_scraper/__init__.py"
DEFAULT_ZIP_URL = "https://github.com/MateuszM02/IntelligentWebScrapper/archive/refs/heads/main.zip"


def parse(version: str) -> tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"\d+", version))


def is_newer(candidate: str | None, than: str) -> bool:
    return bool(candidate) and parse(candidate) > parse(than)


def version_in(text: str) -> str | None:
    m = re.search(r'^__version__\s*=\s*["\']([^"\']+)["\']', text, re.MULTILINE)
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


def _git(folder: Path, *args: str, timeout: int = GIT_TIMEOUT_S) -> str | None:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never", "GIT_ASKPASS": "echo"}
    try:
        proc = subprocess.run(
            ["git", "-C", str(folder), *args], capture_output=True, text=True,
            timeout=timeout, env=env, stdin=subprocess.DEVNULL, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return proc.stdout if proc.returncode == 0 else None


def _git_proc(folder: Path, *args: str, timeout: int = UPDATE_GIT_TIMEOUT_S) -> tuple[bool, str]:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never", "GIT_ASKPASS": "echo"}
    try:
        proc = subprocess.run(
            ["git", "-C", str(folder), *args], capture_output=True, text=True,
            timeout=timeout, env=env, stdin=subprocess.DEVNULL, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, str(exc)
    out = (proc.stdout or "") + (proc.stderr or "")
    return proc.returncode == 0, out.strip()


def read_git_head_info(folder: Path) -> dict[str, str]:
    """Return short commit SHA and branch name for a git checkout folder (or empty strings)."""
    if not (folder / ".git").exists():
        return {"commit": "", "branch": ""}
    sha = (_git(folder, "rev-parse", "--short", "HEAD") or "").strip()
    branch = (_git(folder, "rev-parse", "--abbrev-ref", "HEAD") or "").strip()
    if branch == "HEAD":
        branch = "detached"
    return {"commit": sha, "branch": branch}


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


def parse_release_notes(changelog_path: Path, from_version: str | None, to_version: str) -> list[str]:
    """Extract bullet items from CHANGELOG.md for a fresh install (to_version) or upgrade ((from, to])."""
    if not changelog_path.is_file():
        return []
    sections: list[tuple[str, list[str]]] = []
    cur_ver: str | None = None
    cur_items: list[str] = []
    for line in changelog_path.read_text(encoding="utf-8", errors="replace").splitlines():
        m = re.match(r"^##\s+v?(\d+(?:\.\d+)+)", line)
        if m:
            if cur_ver is not None:
                sections.append((cur_ver, cur_items))
            cur_ver = m.group(1)
            cur_items = []
        elif cur_ver is not None:
            bm = re.match(r"^\s*[-*]\s+(.+)$", line)
            if bm:
                cur_items.append(bm.group(1).strip())
    if cur_ver is not None:
        sections.append((cur_ver, cur_items))

    from_p = parse(from_version) if from_version else ()
    to_p = parse(to_version)
    is_fresh = not from_p or from_p == to_p
    out: list[str] = []
    for ver, items in sections:
        vp = parse(ver)
        include = (vp == to_p) if is_fresh else (from_p < vp <= to_p)
        if include:
            out.extend(items)
    return out


def install_metadata_path() -> Path:
    return data_dir() / "installed.json"


def read_install_metadata() -> dict[str, str]:
    try:
        raw = json.loads(install_metadata_path().read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        return {}


def record_install_metadata(folder: Path, version: str | None = None) -> Path:
    git_info = read_git_head_info(folder)
    ver = version
    if not ver and (folder / VERSION_FILE).is_file():
        ver = version_in((folder / VERSION_FILE).read_text(encoding="utf-8", errors="replace"))
    payload = {
        "version": ver or __version__,
        "commit": git_info["commit"],
        "branch": git_info["branch"],
        "folder": str(folder),
    }
    p = install_metadata_path()
    _atomic_write_json(p, payload)
    return p


UPDATE_CACHE_TTL_S = 12 * 3600


def _update_cache_path() -> Path:
    return data_dir() / "update_check.json"


def _cached_github_version(folder: Path) -> str | None:
    cache_path = _update_cache_path()
    try:
        cached = json.loads(cache_path.read_text(encoding="utf-8"))
        if (
            isinstance(cached, dict)
            and cached.get("folder") == str(folder)
            and isinstance(cached.get("checked_at"), (int, float))
            and time.time() - float(cached["checked_at"]) < UPDATE_CACHE_TTL_S
        ):
            val = cached.get("github_version")
            return val if isinstance(val, str) or val is None else None
    except (OSError, ValueError):
        pass
    ver = github_version(folder)
    try:
        _atomic_write_json(cache_path, {
            "folder": str(folder),
            "checked_at": time.time(),
            "github_version": ver,
        })
    except OSError:
        pass
    return ver


def check(online: bool | None = None) -> UpdateStatus:
    """Compare this copy with its install folder and with GitHub; warnings say what to run.

    When `online` is None (automatic startup check), GitHub checks are disk-cached for 12 h.
    """
    status = UpdateStatus(current=__version__)
    folder = installed_from()
    if folder is None:
        return status
    status.folder = folder
    status.folder_version = version_in((folder / VERSION_FILE).read_text(encoding="utf-8", errors="replace"))
    auto_online = online is None
    if online is None:
        online = os.environ.get("INTELLIGENT_WEB_SCRAPER_NO_UPDATE_CHECK") != "1"
    if online:
        status.github_version = _cached_github_version(folder) if auto_online else github_version(folder)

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


from .updates_apply import (  # noqa: F401
    MAX_ARCHIVE_BYTES,
    _download_bytes_source,
    _git_apply_incoming,
    _git_handle_up_to_date,
    _git_remote_branch,
    _print_notes,
    _read_text_source,
    _reinstall_after_git,
    _safe_extract_zip,
    _update_from_archive,
    _update_from_git,
    run_platform_installer,
    update_repo,
)
