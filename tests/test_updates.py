"""Version checks: the startup warning, and the installers' "reuse the cache only for the same version"."""
from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

# isort: split
from intelligent_web_scraper import __version__, updates
from intelligent_web_scraper.cli import main

ROOT = Path(__file__).resolve().parent.parent
PWSH = shutil.which("pwsh") or os.environ.get("INTELLIGENT_WEB_SCRAPER_TEST_PWSH")


def make_source(folder: Path, version: str) -> Path:
    (folder / "src" / "intelligent_web_scraper").mkdir(parents=True, exist_ok=True)
    (folder / "src" / "intelligent_web_scraper" / "__init__.py").write_text(f'__version__ = "{version}"\n')
    return folder


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True,
                          env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
                               "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}).stdout


# ---------------------------------------------------------------- comparing versions
def test_versions_compare_as_numbers():
    assert updates.is_newer("0.10.0", "0.9.0") and updates.is_newer("1.0.0", "0.99.9")
    assert not updates.is_newer("0.3.0", "0.3.0") and not updates.is_newer(None, "0.1.0")
    assert updates.version_in('x = 1\n__version__ = "2.4.0"\n') == "2.4.0"


def test_version_lives_in_one_place():
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert 'dynamic = ["version"]' in text and "\nversion =" not in text
    assert updates.version_in((ROOT / "src" / "intelligent_web_scraper" / "__init__.py").read_text()) == __version__


# ---------------------------------------------------------------- the startup warning
def test_warns_when_the_install_folder_is_newer(tmp_path, monkeypatch):
    folder = make_source(tmp_path / "IntelligentWebScraper", "99.0.0")
    monkeypatch.setattr(updates, "installed_from", lambda: folder)
    status = updates.check(online=False)
    assert len(status.warnings) == 1
    assert f"using IntelligentWebScraper {__version__} instead of the newest 99.0.0" in status.warnings[0]
    assert "install." in status.warnings[0]                        # says which installer to run


def test_no_warning_when_up_to_date_or_not_installed_from_a_folder(tmp_path, monkeypatch):
    folder = make_source(tmp_path / "IntelligentWebScraper", __version__)
    monkeypatch.setattr(updates, "installed_from", lambda: folder)
    assert updates.check(online=False).warnings == []
    monkeypatch.setattr(updates, "installed_from", lambda: None)
    assert updates.check(online=True).warnings == []


def test_github_version_comes_from_the_tracked_branch(tmp_path, monkeypatch):
    """A real git remote: someone pushed a newer version that this checkout has not pulled yet."""
    origin = tmp_path / "origin.git"
    git(tmp_path, "init", "--bare", "-b", "main", str(origin))
    mine, theirs = tmp_path / "mine", tmp_path / "theirs"
    for clone in (mine, theirs):
        git(tmp_path, "clone", "-q", str(origin), str(clone))
    make_source(theirs / "IntelligentWebScraper", __version__)
    git(theirs, "add", "-A"); git(theirs, "commit", "-qm", "v1"); git(theirs, "push", "-q", "origin", "HEAD:main")
    git(mine, "pull", "-q", "origin", "main"); git(mine, "branch", "-q", "--set-upstream-to=origin/main")
    make_source(theirs / "IntelligentWebScraper", "99.1.0")
    git(theirs, "commit", "-qam", "v2"); git(theirs, "push", "-q", "origin", "HEAD:main")

    folder = mine / "IntelligentWebScraper"
    assert updates.github_version(folder) == "99.1.0"           # fetched; the folder itself is still old
    monkeypatch.setattr(updates, "installed_from", lambda: folder)
    status = updates.check(online=True)
    assert status.folder_version == __version__ and status.github_version == "99.1.0"
    assert any("instead of the newest 99.1.0 (on GitHub)" in w and "pull" in w for w in status.warnings)


def test_not_a_git_checkout_skips_github(tmp_path):
    assert updates.github_version(make_source(tmp_path / "zip-download", "1.0.0")) is None


def test_cli_prints_the_warning_at_start(site, fake_claude, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(updates, "check", lambda: updates.UpdateStatus(__version__, warnings=["you are using IntelligentWebScraper x instead of the newest y"]))
    main(["scrape", f"{site}/jobs", "-n", "4", "-o", str(tmp_path / "o.csv")])
    assert "WARNING: you are using IntelligentWebScraper x instead of the newest y" in capsys.readouterr().err


# ---------------------------------------------------------------- installers: cache only for the same version
def _fake_tools(tmp_path: Path, installed: str | None) -> tuple[Path, Path]:
    bin_dir, log = tmp_path / "bin", tmp_path / "uv.log"
    bin_dir.mkdir()
    for name in ("sh", "sed", "head", "cat", "dirname"):
        if shutil.which(name):
            (bin_dir / name).symlink_to(shutil.which(name))
    uv = bin_dir / "uv"
    uv.write_text(f'#!/bin/sh\necho "uv $*" >> "{log}"\n')
    uv.chmod(uv.stat().st_mode | stat.S_IEXEC)
    if installed:
        exe = bin_dir / "intelligent-web-scraper"
        exe.write_text(f'#!/bin/sh\n[ "$1" = "--version" ] && echo "intelligent-web-scraper {installed}"\n')
        exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    return bin_dir, log


INSTALL_CASES = [            # (installed version, source version, cache reused?)
    ("0.3.0", "0.3.0", True),
    ("0.2.0", "0.3.0", False),
    (None, "0.3.0", False),
]


@pytest.mark.skipif(sys.platform == "win32", reason="install.sh is for macOS/Linux")
@pytest.mark.parametrize("installed,source,cached", INSTALL_CASES)
def test_install_sh_rebuilds_unless_the_version_matches(tmp_path, installed, source, cached):
    bin_dir, log = _fake_tools(tmp_path, installed)
    src = make_source(tmp_path / "IntelligentWebScraper", source)
    proc = subprocess.run(
        [str(bin_dir / "sh"), "-c", f'. "{ROOT / "install.sh"}"; install_intelligent_web_scraper "{src}"'],
        env={"PATH": str(bin_dir), "HOME": str(tmp_path), "INTELLIGENT_WEB_SCRAPER_INSTALL_SOURCE_ONLY": "1"},
        capture_output=True, text=True, timeout=60, check=False,
    )
    assert proc.returncode == 0, proc.stderr
    call = log.read_text().strip()
    assert call.startswith("uv tool install --force") and call.endswith(str(src))
    assert ("--reinstall-package intelligent-web-scraper" not in call) is cached, call
    assert ("reusing the cached build" in proc.stdout) is cached, proc.stdout


@pytest.mark.skipif(not PWSH, reason="PowerShell (pwsh) not installed")
@pytest.mark.parametrize("installed,source,cached", INSTALL_CASES)
def test_install_ps1_rebuilds_unless_the_version_matches(tmp_path, installed, source, cached):
    bin_dir, log = _fake_tools(tmp_path, installed)
    src = make_source(tmp_path / "IntelligentWebScraper", source)
    script = f'. "{ROOT / "install.ps1"}"; Install-IntelligentWebScraper "{src}"'
    proc = subprocess.run(
        [PWSH, "-NoProfile", "-NonInteractive", "-Command", script],
        # only the fake uv / intelligent-web-scraper (and pwsh itself) on PATH
        env={**os.environ, "PATH": os.pathsep.join([str(bin_dir), str(Path(PWSH).parent)]), "INTELLIGENT_WEB_SCRAPER_INSTALL_SOURCE_ONLY": "1",
             "USERPROFILE": str(tmp_path), "LOCALAPPDATA": str(tmp_path)},     # always set on Windows
        capture_output=True, text=True, timeout=120, check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    call = log.read_text().strip()
    assert call.startswith("uv tool install --force") and call.endswith(str(src))
    assert ("--reinstall-package intelligent-web-scraper" not in call) is cached, call
    assert ("reusing the cached build" in proc.stdout) is cached, proc.stdout
