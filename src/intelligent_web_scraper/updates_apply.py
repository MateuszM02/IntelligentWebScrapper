"""Applying IntelligentWebScraper updates via git checkout or safe ZIP archive."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from collections.abc import Callable
from pathlib import Path
from urllib.request import Request

from . import __version__

MAX_ARCHIVE_BYTES = 100 * 1024 * 1024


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
    from . import updates as _u

    notes = _u.parse_release_notes(folder / "CHANGELOG.md", old_ver, new_ver)
    if not notes and old_sha and new_sha and old_sha != new_sha and (folder / ".git").exists():
        log_txt = _u._git(folder, "log", "--format=%s (%h)", f"{old_sha}..HEAD")
        if log_txt:
            notes = [ln.strip() for ln in log_txt.splitlines() if ln.strip()]
    if notes:
        emit("What's new:")
        for item in notes:
            emit(f"  - {item}")


def _read_text_source(url_or_path: str, timeout: int = 20) -> str:
    from . import updates as _u

    if re.match(r"^(?:https?|file)://", url_or_path, re.IGNORECASE):
        req = Request(url_or_path, headers={"User-Agent": "intelligent-web-scraper-updater"})
        with _u.urlopen(req, timeout=timeout) as resp:
            return resp.read().decode("utf-8", errors="replace")
    return Path(url_or_path).read_text(encoding="utf-8", errors="replace")


def _download_bytes_source(
    url_or_path: str,
    dst: Path,
    timeout: int = 60,
    max_bytes: int = MAX_ARCHIVE_BYTES,
) -> None:
    from . import updates as _u

    if re.match(r"^(?:https?|file)://", url_or_path, re.IGNORECASE):
        req = Request(url_or_path, headers={"User-Agent": "intelligent-web-scraper-updater"})
        total = 0
        try:
            with _u.urlopen(req, timeout=timeout) as resp, dst.open("wb") as out:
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
    from . import updates as _u

    remote, branch = "origin", "main"
    ok_up, up_out = _u._git_proc(folder, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}")
    if ok_up and "/" in up_out:
        return tuple(up_out.split("/", 1))  # type: ignore[return-value]
    head_info = _u.read_git_head_info(folder)
    if head_info["branch"] and head_info["branch"] != "detached":
        branch = head_info["branch"]
    return remote, branch


def _reinstall_after_git(
    folder: Path,
    old_sha: str,
    new_sha: str,
    emit: Callable[[str], None],
    fail_prefix: str,
) -> int:
    from . import updates as _u

    new_ver = _u.version_in((folder / _u.VERSION_FILE).read_text(encoding="utf-8", errors="replace")) or __version__
    ok_inst, inst_out = _u.run_platform_installer(folder)
    if not ok_inst:
        emit(f"ERROR: {fail_prefix}, but installer failed:\n{inst_out}")
        return 1
    emit(f"Updated IntelligentWebScraper from v{__version__} ({old_sha}) to v{new_ver} ({new_sha}).")
    _print_notes(folder, __version__, old_sha, new_ver, new_sha, emit)
    return 0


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
    from . import updates as _u

    folder_ver = _u.version_in((folder / _u.VERSION_FILE).read_text(encoding="utf-8", errors="replace")) or __version__
    meta = _u.read_install_metadata()
    if ahead > 0 and not force:
        emit(f"No need to update — already on newest version (v{folder_ver}, commit {head_sha}; {ahead} unpushed commit(s)).")
        return 0
    if force and (ahead > 0 or dirty):
        if dry_run:
            emit(f"dry-run: would reset {folder} to {remote}/{branch} ({remote_sha}) and reinstall.")
            return 0
        emit(f"update: resetting {folder} to {remote}/{branch} ({remote_sha}) (--force)...")
        ok_rs, rs_err = _u._git_proc(folder, "reset", "--hard", "FETCH_HEAD")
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
    ok_inst, inst_out = _u.run_platform_installer(folder)
    if not ok_inst:
        emit(f"ERROR: Refreshing install failed:\n{inst_out}")
        return 1
    emit(f"Updated IntelligentWebScraper from v{__version__} to v{folder_ver} ({head_sha}).")
    _print_notes(folder, __version__, meta.get("commit", ""), folder_ver, head_sha, emit)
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
    from . import updates as _u

    if ahead > 0 and not force:
        emit(f"ERROR: Local branch diverged from {remote}/{branch} ({ahead} ahead, {behind} behind). Resolve with git or pass --force.")
        return 1
    _, incoming = _u._git_proc(folder, "log", "--format=  - %s (%h)", "HEAD..FETCH_HEAD")
    if dry_run:
        emit(f"dry-run: {behind} update(s) available ({head_sha} -> {remote_sha}):")
        if incoming:
            emit(incoming)
        emit("dry-run: would pull updates and re-run the installer (no files changed).")
        return 0
    emit(f"update: pulling {behind} update(s) ({head_sha} -> {remote_sha})...")
    pull_cmd = ("reset", "--hard", "FETCH_HEAD") if (force and (ahead > 0 or dirty)) else ("merge", "--ff-only", "FETCH_HEAD")
    ok_pull, pull_err = _u._git_proc(folder, *pull_cmd)
    if not ok_pull:
        emit(f"ERROR: Failed to apply git update: {pull_err}")
        return 1
    _, new_sha = _u._git_proc(folder, "rev-parse", "--short", "HEAD")
    return _reinstall_after_git(folder, head_sha, new_sha, emit, f"Pulled ({new_sha})")


def _update_from_git(folder: Path, dry_run: bool, force: bool, emit: Callable[[str], None]) -> int:
    from . import updates as _u

    ok_dirty, dirty_out = _u._git_proc(folder, "status", "--porcelain")
    dirty = bool(dirty_out.strip()) if ok_dirty else False
    if dirty and not force:
        emit(f"ERROR: Local uncommitted changes found in {folder}. Commit or stash them first, or pass --force to overwrite.")
        return 1
    remote, branch = _git_remote_branch(folder)
    emit(f"update: checking {remote}/{branch} for updates...")
    ok_ft, ft_err = _u._git_proc(folder, "fetch", "--quiet", remote, branch)
    if not ok_ft:
        emit(f"ERROR: Could not check for updates from {remote}/{branch}: {ft_err}")
        return 1
    _, head_sha = _u._git_proc(folder, "rev-parse", "--short", "HEAD")
    _, remote_sha = _u._git_proc(folder, "rev-parse", "--short", "FETCH_HEAD")
    ok_cnt, cnt_out = _u._git_proc(folder, "rev-list", "--left-right", "--count", "HEAD...FETCH_HEAD")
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
    from . import updates as _u

    ver_url = os.environ.get("INTELLIGENT_WEB_SCRAPER_UPDATE_VERSION_URL") or _u.DEFAULT_VERSION_URL
    zip_url = os.environ.get("INTELLIGENT_WEB_SCRAPER_UPDATE_ZIP_URL") or _u.DEFAULT_ZIP_URL
    emit(f"update: checking latest version from {ver_url}...")
    try:
        remote_text = _read_text_source(ver_url)
    except Exception as exc:  # noqa: BLE001 - network/FS errors reported to user
        emit(f"ERROR: Could not check latest version online: {exc}")
        return 1
    remote_ver = _u.version_in(remote_text)
    if not remote_ver:
        emit("ERROR: Remote version file did not declare __version__.")
        return 1
    if not _u.is_newer(remote_ver, __version__) and not force:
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
        src_root: Path | None = ext_dir if (ext_dir / _u.VERSION_FILE).is_file() else None
        if src_root is None:
            src_root = next((p for p in ext_dir.iterdir() if p.is_dir() and (p / _u.VERSION_FILE).is_file()), None)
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

    ok_inst, inst_out = _u.run_platform_installer(folder)
    if not ok_inst:
        emit(f"ERROR: Extracted v{remote_ver}, but installer failed:\n{inst_out}")
        return 1
    emit(f"Updated IntelligentWebScraper from v{__version__} to v{remote_ver}.")
    _print_notes(folder, __version__, "", remote_ver, "", emit)
    return 0


def update_repo(*, dry_run: bool = False, force: bool = False, folder: Path | None = None,
                emit: Callable[[str], None] = print) -> int:
    """Update IntelligentWebScraper via git checkout (preferred) or ZIP archive fallback."""
    from . import updates as _u

    target = folder or _u.installed_from()
    if target is None:
        repo_guess = Path(__file__).resolve().parents[2]
        if (repo_guess / _u.VERSION_FILE).is_file():
            target = repo_guess
    if target is not None and (target / ".git").exists() and shutil.which("git"):
        return _update_from_git(target, dry_run=dry_run, force=force, emit=emit)
    return _update_from_archive(target, dry_run=dry_run, force=force, emit=emit)
