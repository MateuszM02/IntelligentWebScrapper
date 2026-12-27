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
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from collections.abc import Callable
from dataclasses import dataclass, field
from importlib import metadata
from pathlib import Path
from urllib.parse import unquote, urlparse
from urllib.request import Request, url2pathname, urlopen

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


def run_platform_installer(folder: Path, skip_browser: bool = True) -> tuple[bool, str]:
    """Run install.sh / install.ps1 in folder without prompts, keeping browser if already installed."""
    env = {**os.environ, "INTELLIGENT_WEB_SCRAPER_NO_EXTRAS": "1"}
    if skip_browser:
        env["INTELLIGENT_WEB_SCRAPER_SKIP_BROWSER"] = "1"
    if sys.platform == "win32":
        script = folder / "install.ps1"
        if not script.is_file():
            return False, f"Installer not found at {script}"
        cmd = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)]
    else:
        script = folder / "install.sh"
        if not script.is_file():
            return False, f"Installer not found at {script}"
        cmd = ["sh", str(script)]
    proc = subprocess.run(cmd, env=env, capture_output=True, text=True, stdin=subprocess.DEVNULL, check=False)
    out = (proc.stdout or "") + (proc.stderr or "")
    return proc.returncode == 0, out.strip()


def _print_notes(folder: Path, old_ver: str, old_sha: str, new_ver: str, new_sha: str, emit: Callable[[str], None]) -> None:
    notes = parse_release_notes(folder / "CHANGELOG.md", old_ver, new_ver)
    if not notes and old_sha and new_sha and old_sha != new_sha and (folder / ".git").exists():
        log_txt = _git(folder, "log", "--format=%s (%h)", f"{old_sha}..HEAD")
        if log_txt:
            notes = [ln.strip() for ln in log_txt.splitlines() if ln.strip()]
    if notes:
        emit("What's new:")
        for item in notes:
            emit(f"  - {item}")


def _read_text_source(url_or_path: str, timeout: int = 20) -> str:
    if re.match(r"^(?:https?|file)://", url_or_path, re.IGNORECASE):
        req = Request(url_or_path, headers={"User-Agent": "intelligent-web-scraper-updater"})
        with urlopen(req, timeout=timeout) as resp:
            return resp.read().decode("utf-8", errors="replace")
    return Path(url_or_path).read_text(encoding="utf-8", errors="replace")


MAX_ARCHIVE_BYTES = 100 * 1024 * 1024


def _download_bytes_source(
    url_or_path: str,
    dst: Path,
    timeout: int = 60,
    max_bytes: int = MAX_ARCHIVE_BYTES,
) -> None:
    if re.match(r"^(?:https?|file)://", url_or_path, re.IGNORECASE):
        req = Request(url_or_path, headers={"User-Agent": "intelligent-web-scraper-updater"})
        total = 0
        try:
            with urlopen(req, timeout=timeout) as resp, dst.open("wb") as out:
                while chunk := resp.read(65536):
                    total += len(chunk)
                    if total > max_bytes:
                        raise ValueError("Archive download exceeds maximum size limit")
                    out.write(chunk)
        except BaseException:
            if dst.exists():
                dst.unlink(missing_ok=True)
            raise
        return
    src = Path(url_or_path)
    if src.stat().st_size > max_bytes:
        raise ValueError("Archive file exceeds maximum size limit")
    shutil.copy2(src, dst)


def _git_remote_branch(folder: Path) -> tuple[str, str]:
    remote, branch = "origin", "main"
    ok_up, up_out = _git_proc(folder, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}")
    if ok_up and "/" in up_out:
        return tuple(up_out.split("/", 1))  # type: ignore[return-value]
    head_info = read_git_head_info(folder)
    if head_info["branch"] and head_info["branch"] != "detached":
        branch = head_info["branch"]
    return remote, branch


def _git_handle_up_to_date(
    folder: Path,
    remote: str,
    branch: str,
    head_sha: str,
    remote_sha: str,
    ahead: int,
    dirty: bool,
    dry_run: bool,
    force: bool,
    emit: Callable[[str], None],
) -> int:
    folder_ver = version_in((folder / VERSION_FILE).read_text(encoding="utf-8", errors="replace")) or __version__
    meta = read_install_metadata()
    if ahead > 0 and not force:
        emit(f"No need to update — already on newest version (v{folder_ver}, commit {head_sha}; {ahead} unpushed commit(s)).")
        return 0
    if force and (ahead > 0 or dirty):
        if dry_run:
            emit(f"dry-run: would reset {folder} to {remote}/{branch} ({remote_sha}) and reinstall.")
            return 0
        emit(f"update: resetting {folder} to {remote}/{branch} ({remote_sha}) (--force)...")
        ok_rs, rs_err = _git_proc(folder, "reset", "--hard", "FETCH_HEAD")
        if not ok_rs:
            emit(f"ERROR: git reset failed: {rs_err}")
            return 1
        return _reinstall_after_git(folder, head_sha, remote_sha, emit, "Reset succeeded")
    matches = (
        folder_ver == __version__
        and (not meta.get("commit") or meta.get("commit") == head_sha)
        and (not meta.get("folder") or Path(meta["folder"]).resolve() == folder.resolve())
    )
    if not force and matches:
        emit(f"No need to update — already on newest version (v{__version__}, commit {head_sha}).")
        return 0
    if dry_run:
        emit(f"dry-run: repository is at v{folder_ver} ({head_sha}); would reinstall to refresh package & completions.")
        return 0
    emit(f"update: refreshing install from {folder} (v{folder_ver}, {head_sha})...")
    ok_inst, inst_out = run_platform_installer(folder)
    if not ok_inst:
        emit(f"ERROR: Refreshing install failed:\n{inst_out}")
        return 1
    emit(f"Updated IntelligentWebScraper from v{__version__} to v{folder_ver} ({head_sha}).")
    _print_notes(folder, __version__, meta.get("commit", ""), folder_ver, head_sha, emit)
    return 0


def _reinstall_after_git(
    folder: Path,
    old_sha: str,
    new_sha: str,
    emit: Callable[[str], None],
    fail_prefix: str,
) -> int:
    new_ver = version_in((folder / VERSION_FILE).read_text(encoding="utf-8", errors="replace")) or __version__
    ok_inst, inst_out = run_platform_installer(folder)
    if not ok_inst:
        emit(f"ERROR: {fail_prefix}, but installer failed:\n{inst_out}")
        return 1
    emit(f"Updated IntelligentWebScraper from v{__version__} ({old_sha}) to v{new_ver} ({new_sha}).")
    _print_notes(folder, __version__, old_sha, new_ver, new_sha, emit)
    return 0


def _git_apply_incoming(
    folder: Path,
    remote: str,
    branch: str,
    head_sha: str,
    remote_sha: str,
    ahead: int,
    behind: int,
    dirty: bool,
    dry_run: bool,
    force: bool,
    emit: Callable[[str], None],
) -> int:
    if ahead > 0 and not force:
        emit(f"ERROR: Local branch diverged from {remote}/{branch} ({ahead} ahead, {behind} behind). Resolve with git or pass --force.")
        return 1
    _, incoming = _git_proc(folder, "log", "--format=  - %s (%h)", "HEAD..FETCH_HEAD")
    if dry_run:
        emit(f"dry-run: {behind} update(s) available ({head_sha} -> {remote_sha}):")
        if incoming:
            emit(incoming)
        emit("dry-run: would pull updates and re-run the installer (no files changed).")
        return 0
    emit(f"update: pulling {behind} update(s) ({head_sha} -> {remote_sha})...")
    pull_cmd = ("reset", "--hard", "FETCH_HEAD") if (force and (ahead > 0 or dirty)) else ("merge", "--ff-only", "FETCH_HEAD")
    ok_pull, pull_err = _git_proc(folder, *pull_cmd)
    if not ok_pull:
        emit(f"ERROR: Failed to apply git update: {pull_err}")
        return 1
    _, new_sha = _git_proc(folder, "rev-parse", "--short", "HEAD")
    return _reinstall_after_git(folder, head_sha, new_sha, emit, f"Pulled ({new_sha})")


def _update_from_git(folder: Path, dry_run: bool, force: bool, emit: Callable[[str], None]) -> int:
    ok_dirty, dirty_out = _git_proc(folder, "status", "--porcelain")
    dirty = bool(dirty_out.strip()) if ok_dirty else False
    if dirty and not force:
        emit(f"ERROR: Local uncommitted changes found in {folder}. Commit or stash them first, or pass --force to overwrite.")
        return 1
    remote, branch = _git_remote_branch(folder)
    emit(f"update: checking {remote}/{branch} for updates...")
    ok_ft, ft_err = _git_proc(folder, "fetch", "--quiet", remote, branch)
    if not ok_ft:
        emit(f"ERROR: Could not check for updates from {remote}/{branch}: {ft_err}")
        return 1
    _, head_sha = _git_proc(folder, "rev-parse", "--short", "HEAD")
    _, remote_sha = _git_proc(folder, "rev-parse", "--short", "FETCH_HEAD")
    ok_cnt, cnt_out = _git_proc(folder, "rev-list", "--left-right", "--count", "HEAD...FETCH_HEAD")
    m = re.match(r"^(\d+)\s+(\d+)$", cnt_out) if ok_cnt else None
    ahead, behind = (int(m.group(1)), int(m.group(2))) if m else (0, 0)
    if behind == 0:
        return _git_handle_up_to_date(folder, remote, branch, head_sha, remote_sha, ahead, dirty, dry_run, force, emit)
    return _git_apply_incoming(folder, remote, branch, head_sha, remote_sha, ahead, behind, dirty, dry_run, force, emit)


def _safe_extract_zip(zf: zipfile.ZipFile, dest: Path, max_bytes: int = MAX_ARCHIVE_BYTES) -> None:
    """Extract a ZIP archive while blocking Zip Slip traversal, backslashes, symlinks, and zip bombs."""
    dest_root = dest.resolve()
    dest_root.mkdir(parents=True, exist_ok=True)
    total_written = 0
    for info in zf.infolist():
        name = info.filename
        if "\\" in name:
            raise ValueError(f"Archive contains disallowed backslash path: {name}")
        # Block symlinks (POSIX S_IFLNK = 0o120000)
        mode = (info.external_attr >> 16) & 0o170000
        if mode == 0o120000:
            raise ValueError(f"Archive contains disallowed symlink: {name}")
        rel = Path(name)
        if rel.is_absolute() or ".." in rel.parts:
            raise ValueError(f"Archive contains unsafe path: {name}")
        target = (dest_root / rel).resolve()
        if not target.is_relative_to(dest_root):
            raise ValueError(f"Archive member escapes target directory: {name}")
        if info.is_dir():
            target.mkdir(parents=True, exist_ok=True)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as src, target.open("wb") as out:
                while chunk := src.read(65536):
                    total_written += len(chunk)
                    if total_written > max_bytes:
                        raise ValueError("Archive exceeds maximum extracted size limit")
                    out.write(chunk)


def _update_from_archive(folder: Path | None, dry_run: bool, force: bool, emit: Callable[[str], None]) -> int:
    ver_url = os.environ.get("INTELLIGENT_WEB_SCRAPER_UPDATE_VERSION_URL") or DEFAULT_VERSION_URL
    zip_url = os.environ.get("INTELLIGENT_WEB_SCRAPER_UPDATE_ZIP_URL") or DEFAULT_ZIP_URL
    emit(f"update: checking latest version from {ver_url}...")
    try:
        remote_text = _read_text_source(ver_url)
    except Exception as exc:  # noqa: BLE001 - network/FS errors reported to user
        emit(f"ERROR: Could not check latest version online: {exc}")
        return 1
    remote_ver = version_in(remote_text)
    if not remote_ver:
        emit("ERROR: Remote version file did not declare __version__.")
        return 1

    if not is_newer(remote_ver, __version__) and not force:
        emit(f"No need to update — already on newest version (v{__version__}).")
        return 0

    if dry_run:
        emit(f"dry-run: update available v{__version__} -> v{remote_ver} (would download archive from {zip_url} and run installer).")
        return 0

    if folder is None:
        emit(f"Update available (v{__version__} -> v{remote_ver}). Download from {zip_url} and run the installer.")
        return 1

    tmp_dir = Path(tempfile.mkdtemp(prefix="iws-update-"))
    try:
        zip_path = tmp_dir / "source.zip"
        ext_dir = tmp_dir / "extracted"
        emit(f"update: downloading v{remote_ver}...")
        _download_bytes_source(zip_url, zip_path)
        with zipfile.ZipFile(zip_path) as zf:
            _safe_extract_zip(zf, ext_dir)
        src_root: Path | None = ext_dir if (ext_dir / VERSION_FILE).is_file() else None
        if src_root is None:
            src_root = next((p for p in ext_dir.iterdir() if p.is_dir() and (p / VERSION_FILE).is_file()), None)
        if src_root is None:
            emit("ERROR: Downloaded archive is missing package source; update aborted.")
            return 1
        emit(f"update: copying v{remote_ver} files into {folder}...")
        for entry in src_root.iterdir():
            if entry.name == ".git":
                continue
            dst = folder / entry.name
            if entry.is_dir():
                shutil.copytree(entry, dst, dirs_exist_ok=True)
            else:
                shutil.copy2(entry, dst)
    except Exception as exc:  # noqa: BLE001 - archive errors reported to user
        emit(f"ERROR: Failed to apply archive update: {exc}")
        return 1
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)

    ok_inst, inst_out = run_platform_installer(folder)
    if not ok_inst:
        emit(f"ERROR: Extracted v{remote_ver}, but installer failed:\n{inst_out}")
        return 1
    emit(f"Updated IntelligentWebScraper from v{__version__} to v{remote_ver}.")
    _print_notes(folder, __version__, "", remote_ver, "", emit)
    return 0


def update_repo(*, dry_run: bool = False, force: bool = False, folder: Path | None = None,
                emit: Callable[[str], None] = print) -> int:
    """Update IntelligentWebScraper via git checkout (preferred) or ZIP archive fallback."""
    target = folder or installed_from()
    if target is None:
        repo_guess = Path(__file__).resolve().parents[2]
        if (repo_guess / VERSION_FILE).is_file():
            target = repo_guess
    if target is not None and (target / ".git").exists() and shutil.which("git"):
        return _update_from_git(target, dry_run=dry_run, force=force, emit=emit)
    return _update_from_archive(target, dry_run=dry_run, force=force, emit=emit)
