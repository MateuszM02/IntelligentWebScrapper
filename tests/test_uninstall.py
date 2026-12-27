"""uninstall.sh / uninstall.ps1 in a sandbox: a fake home folder and fake uv / git / package managers.

Nothing here touches the real machine: HOME / USERPROFILE point into tmp_path, PATH holds only fakes and
the system's basic tools, and on Windows the registry and desktop helpers are replaced.
"""
from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SH = ROOT / "uninstall.sh"
PS1 = ROOT / "uninstall.ps1"

unix = pytest.mark.skipif(sys.platform == "win32", reason="uninstall.sh is for macOS/Linux")


def _exe(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


def _touch(path: Path, text: str = "x") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _calls(log: Path) -> list[str]:
    return [line.strip() for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []


# ------------------------------------------------------------------ uninstall.sh
RC_KEPT = ["alias ll='ls -l'", 'export PATH="$HOME/bin:$PATH"', "export OTHER_TOOL_HOME=/opt/x"]


@pytest.fixture
def unix_home(tmp_path):
    """A home folder as install.sh leaves it, plus the Claude and Codex CLIs, Git from apt-get and one more uv tool."""
    home, fake, log = tmp_path / "home", tmp_path / "fakebin", tmp_path / "calls.log"
    bin_dir, share = home / ".local" / "bin", home / ".local" / "share"
    _exe(bin_dir / "uv", f'echo "uv $*" >> "{log}"\n'
         'case "$1 $2" in\n'
         f'  "tool dir") echo "{share}/uv/tools";;\n'
         f'  "python dir") echo "{share}/uv/python";;\n'
         '  "tool list") printf "intelligent-web-scraper v0.4.0\\n- intelligent-web-scraper\\nruff v0.6.0\\n- ruff\\n";;\n'
         'esac\n')
    for name in ("uvx", "intelligent-web-scraper", "claude", "codex"):
        _exe(bin_dir / name, "exit 0\n")
    _touch(home / ".codex" / "packages" / "standalone" / "current" / "bin" / "codex")
    _touch(home / ".codex" / "auth.json", "{}")
    _touch(bin_dir / "env", "# uv's PATH helper\n")
    _exe(share / "uv" / "tools" / "intelligent-web-scraper" / "bin" / "python", f'echo "python $*" >> "{log}"\n')
    _touch(share / "uv" / "python" / "cpython-3.12" / "bin" / "python3")
    _touch(share / "claude" / "versions" / "9.9.9")
    _touch(share / "intelligent-web-scraper" / "intelligent_web_scraper.sqlite3")
    _touch(home / ".crawl4ai" / "crawl4ai.db")
    _touch(home / ".claude" / "settings.json", "{}")
    _touch(home / ".cache" / "ms-playwright" / ".links" / "abc123")      # Chromium was downloaded
    _touch(home / ".bashrc", "\n".join([
        RC_KEPT[0], "export INTELLIGENT_WEB_SCRAPER_MODEL=opus", "INTELLIGENT_WEB_SCRAPER_DELAY=2",
        '. "$HOME/.local/bin/env"', RC_KEPT[1], "# uv", f'export PATH="{bin_dir}:$PATH"', RC_KEPT[2], "",
    ]))
    _touch(home / ".config" / "fish" / "config.fish", "\n".join([
        "set -gx INTELLIGENT_WEB_SCRAPER_UA test", f'fish_add_path "{bin_dir}"', "set -gx EDITOR vim", "",
    ]))
    _exe(fake / "uname", "echo Linux\n")              # the Linux code path, whatever OS runs the test
    _exe(fake / "sudo", 'exec "$@"\n')
    _exe(fake / "git", "echo git version 9\n")
    _exe(fake / "apt-get", f'echo "apt-get $*" >> "{log}"\n')
    return {"home": home, "bin": bin_dir, "share": share, "fake": fake, "log": log, "tmp": tmp_path}


def run_sh(box, **env_extra):
    env = {"PATH": os.pathsep.join([str(box["fake"]), "/usr/bin", "/bin"]), "HOME": str(box["home"]), **env_extra}
    proc = subprocess.run(["/bin/sh", str(SH)], env=env, stdin=subprocess.DEVNULL, capture_output=True,
                          text=True, timeout=60, start_new_session=True, check=False)    # no terminal: nobody to ask
    return proc, _calls(box["log"])


@unix
def test_sh_removes_everything_when_told_to(unix_home):
    b = unix_home
    proc, calls = run_sh(b, INTELLIGENT_WEB_SCRAPER_AUTO_UNINSTALL="1")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    # Chromium goes first, while the app's Python still exists.
    assert calls.index("python -m playwright uninstall") < calls.index("uv tool uninstall intelligent-web-scraper")
    assert "apt-get remove -y git" in calls
    assert "uv tool uninstall --all" in calls and "uv cache clean" in calls
    assert "would go too: ruff" in proc.stdout
    for gone in (b["bin"], b["share"] / "uv" / "tools", b["share"] / "uv" / "python", b["share"] / "claude",
                 b["share"] / "intelligent-web-scraper", b["home"] / ".crawl4ai",
                 b["home"] / ".codex" / "packages" / "standalone"):
        assert not gone.exists(), gone
    assert (b["home"] / ".claude" / "settings.json").exists()        # Claude settings and login stay
    assert (b["home"] / ".codex" / "auth.json").exists()             # so do Codex's
    assert (b["home"] / ".bashrc").read_text().splitlines() == RC_KEPT
    assert (b["home"] / ".config" / "fish" / "config.fish").read_text().splitlines() == ["set -gx EDITOR vim"]


@unix
def test_sh_without_a_person_removes_only_the_app_and_its_variables(unix_home):
    b = unix_home
    shutil.rmtree(b["home"] / ".cache")                              # and Chromium was never downloaded
    proc, calls = run_sh(b)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "uv tool uninstall intelligent-web-scraper" in calls
    assert "python -m playwright uninstall" not in calls and "none was downloaded" in proc.stdout
    assert not any(c.startswith("apt-get") or c in ("uv tool uninstall --all", "uv cache clean") for c in calls)
    assert not (b["bin"] / "intelligent-web-scraper").exists()
    for kept in (b["bin"] / "claude", b["bin"] / "codex", b["bin"] / "uv", b["share"] / "claude",
                 b["share"] / "intelligent-web-scraper", b["home"] / ".crawl4ai"):
        assert kept.exists(), kept
    bashrc = (b["home"] / ".bashrc").read_text()
    assert "INTELLIGENT_WEB_SCRAPER" not in bashrc
    assert '. "$HOME/.local/bin/env"' in bashrc                      # uv stays, so ~/.local/bin stays on PATH
    assert "Kept the Claude CLI" in proc.stdout and "Kept the Codex CLI" in proc.stdout
    assert "Kept Git" in proc.stdout and "Kept uv" in proc.stdout


@unix
def test_sh_keeps_local_bin_on_path_while_other_tools_live_there(unix_home):
    b = unix_home
    _exe(b["bin"] / "other-tool", "exit 0\n")
    proc, _ = run_sh(b, INTELLIGENT_WEB_SCRAPER_AUTO_UNINSTALL="1")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert (b["bin"] / "other-tool").exists()
    assert f'export PATH="{b["bin"]}:$PATH"' in (b["home"] / ".bashrc").read_text()


@unix
def test_sh_leaves_a_custom_data_folder_alone(unix_home):
    b = unix_home
    custom = b["tmp"] / "my-data"
    _touch(custom / "intelligent_web_scraper.sqlite3")
    proc, _ = run_sh(b, INTELLIGENT_WEB_SCRAPER_AUTO_UNINSTALL="1", INTELLIGENT_WEB_SCRAPER_HOME=str(custom))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert (custom / "intelligent_web_scraper.sqlite3").exists()
    assert "left as it is" in proc.stdout


# ------------------------------------------------------------------ uninstall.ps1
PS = shutil.which("pwsh") or shutil.which("powershell")
windows = pytest.mark.skipif(os.name != "nt" or PS is None, reason="uninstall.ps1 is for Windows")


@pytest.fixture
def win_home(tmp_path):
    """A profile as install.ps1 leaves it, plus the Claude and Codex CLIs and one more uv tool."""
    home, local, fake, log = tmp_path / "home", tmp_path / "local", tmp_path / "fakebin", tmp_path / "calls.log"
    bin_dir = home / ".local" / "bin"
    tools, pythons, desktop = tmp_path / "uv" / "tools", tmp_path / "uv" / "python", tmp_path / "Desktop"
    for name in ("intelligent-web-scraper.exe", "claude.exe", "uv.exe", "uvx.exe", "uvw.exe"):
        _touch(bin_dir / name)
    _touch(home / ".local" / "share" / "claude" / "versions" / "9.9.9")
    _touch(local / "intelligent-web-scraper" / "intelligent_web_scraper.sqlite3")
    _touch(local / "ms-playwright" / ".links" / "abc123")               # Chromium was downloaded
    _touch(home / ".crawl4ai" / "crawl4ai.db")
    _touch(home / ".claude" / "settings.json", "{}")
    codex_bin = local / "Programs" / "OpenAI" / "Codex" / "bin"
    _touch(codex_bin / "codex.exe")
    _touch(home / ".codex" / "packages" / "standalone" / "current" / "codex.exe")
    _touch(home / ".codex" / "auth.json", "{}")
    _touch(tools / "intelligent-web-scraper" / "Scripts" / "python.exe")
    _touch(pythons / "cpython-3.12" / "python.exe")
    _touch(desktop / "IntelligentWebScraper.lnk")
    fake.mkdir()
    (fake / "uv.cmd").write_text(
        "@echo off\r\n"
        f'echo uv %*>>"{log}"\r\n'
        f'if "%1 %2"=="tool dir" echo {tools}\r\n'
        f'if "%1 %2"=="python dir" echo {pythons}\r\n'
        f'if "%1 %2 %3"=="tool uninstall intelligent-web-scraper" del "{bin_dir}\\intelligent-web-scraper.exe"\r\n'
        'if "%1 %2"=="tool list" (\r\n  echo intelligent-web-scraper v0.4.0\r\n  echo - intelligent-web-scraper\r\n'
        "  echo ruff v0.6.0\r\n  echo - ruff\r\n)\r\n"
    )
    user_path = tmp_path / "user-path.txt"
    user_path.write_text(f"C:\\Other;%USERPROFILE%\\.local\\bin;{bin_dir};{codex_bin}", encoding="utf-8")
    return {"home": home, "local": local, "bin": bin_dir, "fake": fake, "log": log, "tools": tools,
            "pythons": pythons, "desktop": desktop, "user_path": user_path, "tmp": tmp_path}


def run_ps1(box, **env_extra):
    saved = box["tmp"] / "saved.json"
    script = f"""
. '{PS1}'
$global:saved = @{{ User = @{{ INTELLIGENT_WEB_SCRAPER_MODEL = 'opus'; INTELLIGENT_WEB_SCRAPER_DELAY = '2'; OTHER_VAR = 'x' }};
                   Machine = @{{ INTELLIGENT_WEB_SCRAPER_UA = 'y' }} }}
function Get-SavedVariables($scope) {{ $global:saved[$scope] }}
function Remove-SavedVariable($name, $scope) {{ if ($scope -eq 'Machine') {{ throw 'Access denied' }}; $global:saved[$scope].Remove($name) }}
function Get-UserPath {{ Get-Content -LiteralPath '{box["user_path"]}' -Raw }}
function Set-UserPath($value) {{ Set-Content -LiteralPath '{box["user_path"]}' -Value $value -NoNewline }}
function Get-DesktopDir {{ '{box["desktop"]}' }}
function Invoke-Uv {{ & uv @args }}
function Invoke-Playwright($python) {{ Add-Content -LiteralPath '{box["log"]}' "python $python -m playwright uninstall" }}
Invoke-Uninstall
$global:saved | ConvertTo-Json | Set-Content -LiteralPath '{saved}'
"""
    env = {k: v for k, v in os.environ.items()
           if not k.upper().startswith(("INTELLIGENT_WEB_SCRAPER_", "CRAWL4_AI_", "PLAYWRIGHT_"))}
    system32 = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"
    env.update({"PATH": os.pathsep.join([str(box["fake"]), str(system32), str(Path(PS).parent)]),
                "USERPROFILE": str(box["home"]), "LOCALAPPDATA": str(box["local"]),
                "INTELLIGENT_WEB_SCRAPER_UNINSTALL_SOURCE_ONLY": "1", **env_extra})
    proc = subprocess.run([PS, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", script], env=env,
                          stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=180, check=False)
    return proc, _calls(box["log"]), json.loads(saved.read_text(encoding="utf-8-sig"))


@windows
def test_ps1_removes_everything_when_told_to(win_home):
    b = win_home
    proc, calls, saved = run_ps1(b, INTELLIGENT_WEB_SCRAPER_AUTO_UNINSTALL="1")
    out = proc.stdout + proc.stderr
    assert proc.returncode == 0, out
    python = b["tools"] / "intelligent-web-scraper" / "Scripts" / "python.exe"
    assert calls.index(f"python {python} -m playwright uninstall") < calls.index("uv tool uninstall intelligent-web-scraper")
    assert "uv tool uninstall --all" in calls and "uv cache clean" in calls
    assert "would go too: ruff" in out
    for gone in (b["bin"], b["home"] / ".local" / "share" / "claude", b["local"] / "intelligent-web-scraper",
                 b["home"] / ".crawl4ai", b["tools"], b["pythons"], b["desktop"] / "IntelligentWebScraper.lnk",
                 b["local"] / "Programs" / "OpenAI" / "Codex", b["home"] / ".codex" / "packages" / "standalone"):
        assert not gone.exists(), gone
    assert (b["home"] / ".claude" / "settings.json").exists()        # Claude settings and login stay
    assert (b["home"] / ".codex" / "auth.json").exists()             # so do Codex's
    assert saved["User"] == {"OTHER_VAR": "x"}
    assert saved["Machine"] == {"INTELLIGENT_WEB_SCRAPER_UA": "y"} and "administrator" in out
    assert b["user_path"].read_text(encoding="utf-8").strip() == "C:\\Other"


@windows
def test_ps1_without_a_person_removes_only_the_app_and_its_variables(win_home):
    b = win_home
    shutil.rmtree(b["local"] / "ms-playwright")                      # and Chromium was never downloaded
    proc, calls, saved = run_ps1(b)
    out = proc.stdout + proc.stderr
    assert proc.returncode == 0, out
    assert "uv tool uninstall intelligent-web-scraper" in calls
    assert not any(c.startswith("python ") for c in calls) and "none was downloaded" in out
    assert "uv tool uninstall --all" not in calls and "uv cache clean" not in calls
    assert not (b["bin"] / "intelligent-web-scraper.exe").exists()
    assert not (b["desktop"] / "IntelligentWebScraper.lnk").exists()
    for kept in (b["bin"] / "claude.exe", b["bin"] / "uv.exe", b["local"] / "intelligent-web-scraper",
                 b["local"] / "Programs" / "OpenAI" / "Codex" / "bin" / "codex.exe",
                 b["home"] / ".crawl4ai", b["tools"]):
        assert kept.exists(), kept
    assert saved["User"] == {"OTHER_VAR": "x"}
    assert "%USERPROFILE%\\.local\\bin" in b["user_path"].read_text(encoding="utf-8")
    assert "Kept the Claude CLI" in out and "Kept the Codex CLI" in out and "Kept uv" in out
