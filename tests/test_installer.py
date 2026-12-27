"""The optional 'install Git / Claude CLI' step of install.sh, with fake package managers."""
from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="install.sh is for macOS/Linux")

SCRIPT = Path(__file__).resolve().parent.parent / "install.sh"


def _exe(path: Path, body: str) -> None:
    path.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


@pytest.fixture
def box(tmp_path):
    """A PATH that holds only fake tools, so 'git' and 'claude' are missing until installed."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("sh", "bash", "id", "dirname", "cat", "grep", "chmod", "touch", "mkdir", "mktemp", "rm"):
        found = shutil.which(name)
        if found:
            (bin_dir / name).symlink_to(found)
    log = tmp_path / "calls.log"
    _exe(bin_dir / "uname", 'echo Linux\n')          # the Linux code path, whatever OS runs the test
    _exe(bin_dir / "sudo", 'exec "$@"\n')           # runners are not root; the fake package manager is
    # apt-get "installs" git by creating a fake git next to itself.
    _exe(bin_dir / "apt-get", f'echo "apt-get $*" >> "{log}"\n'
         f'[ "$1" = "install" ] && printf "#!/bin/sh\\necho git version 9\\n" > "{bin_dir}/git" && chmod +x "{bin_dir}/git"\nexit 0\n')
    # curl prints an install script for the Claude CLI (what 'curl ... | bash' would run).
    claude_body = (
        f'echo "claude $*" >> "{log}"\n'
        'case "$1" in\n'
        '  --version) echo "9.9.9 (Claude Code)";;\n'
        f'  auth) if [ "$2" = "status" ]; then if [ -f "{tmp_path}/logged_in" ]; then echo \'{{"loggedIn": true}}\'; else echo \'{{"loggedIn": false}}\'; fi;\n'
        f'        elif [ "$2" = "login" ]; then touch "{tmp_path}/logged_in"; fi;;\n'
        'esac\n'
    )
    installer = (
        f'echo "claude-installer" >> "{log}"\n'
        f"cat > \"{bin_dir}/claude\" <<'EOS'\n#!/bin/sh\n{claude_body}EOS\n"
        f'chmod +x "{bin_dir}/claude"\n'
    )
    _exe(
        bin_dir / "curl",
        f'echo "curl $*" >> "{log}"\n'
        'out=""\n'
        'while [ $# -gt 0 ]; do\n'
        '  if [ "$1" = "-o" ]; then out="$2"; shift 2; else shift; fi\n'
        'done\n'
        f'if [ -n "$out" ]; then cat <<\'EOF\' > "$out"\n{installer}EOF\n'
        f'else cat <<\'EOF\'\n{installer}EOF\nfi\n',
    )
    return {"bin": bin_dir, "log": log, "home": tmp_path / "home"}


def run_extras(box, *, env_extra=None, stdin=subprocess.DEVNULL, session=True, provider="claude"):
    (box["home"]).mkdir(exist_ok=True)
    env = {"PATH": str(box["bin"]), "HOME": str(box["home"]), "INTELLIGENT_WEB_SCRAPER_INSTALL_SOURCE_ONLY": "1"}
    env.update(env_extra or {})
    proc = subprocess.run(
        [str(box["bin"] / "sh"), "-c", f'. "{SCRIPT}"; offer_extras {provider}'],
        env=env, stdin=stdin, capture_output=True, text=True, timeout=60, start_new_session=session, check=False,
    )
    calls = box["log"].read_text(encoding="utf-8").splitlines() if box["log"].exists() else []
    return proc, calls


def test_auto_install_adds_git_and_claude_but_never_starts_login(box):
    proc, calls = run_extras(box, env_extra={"INTELLIGENT_WEB_SCRAPER_AUTO_INSTALL": "1"})
    assert proc.returncode == 0, proc.stderr
    assert "apt-get install -y git" in calls
    assert any(c.startswith("curl") and "claude.ai/install.sh" in c for c in calls)
    assert "claude-installer" in calls
    assert "claude auth login" not in calls          # opens a browser: only ever started by a person
    assert "claude auth login" in proc.stdout
    assert "Git installed" in proc.stdout and "Claude CLI installed" in proc.stdout


def test_the_chosen_ai_decides_which_cli_is_offered(box):
    _exe(box["bin"] / "git", "echo git version 9\n")
    auto = {"INTELLIGENT_WEB_SCRAPER_AUTO_INSTALL": "1"}
    proc, calls = run_extras(box, env_extra=auto, provider="chatgpt")
    assert any(c.startswith("curl") and "chatgpt.com/codex/install.sh" in c for c in calls), calls
    assert "Codex CLI" in proc.stdout and "claude.ai" not in " ".join(calls)
    box["log"].unlink()
    proc, calls = run_extras(box, env_extra=auto, provider="antigravity")
    assert any(c.startswith("curl") and "antigravity.google/cli/install.sh" in c for c in calls), calls
    assert "Antigravity CLI" in proc.stdout and "claude.ai" not in " ".join(calls)


def test_nothing_is_installed_without_a_person_to_ask(box):
    proc, calls = run_extras(box)                       # no tty, no AUTO flag
    assert proc.returncode == 0
    assert calls == []
    assert "Skipped" in proc.stdout


def run_with_answers(box, answers):
    """Run offer_extras on a real terminal and type an answer whenever a '[Y/n]' prompt appears."""
    import pty
    import select
    import signal
    import time

    box["home"].mkdir(exist_ok=True)
    master, slave = pty.openpty()
    env = {"PATH": str(box["bin"]), "HOME": str(box["home"]), "INTELLIGENT_WEB_SCRAPER_INSTALL_SOURCE_ONLY": "1"}
    proc = subprocess.Popen(
        [str(box["bin"] / "sh"), "-c", f'. "{SCRIPT}"; offer_extras claude'],
        env=env, stdin=slave, stdout=slave, stderr=slave, start_new_session=True, close_fds=True,
    )
    os.close(slave)
    typed, output, deadline = 0, b"", time.time() + 45
    try:
        while time.time() < deadline:
            ready, _, _ = select.select([master], [], [], 0.2)
            if ready:
                try:
                    chunk = os.read(master, 4096)
                except OSError:                      # the terminal closed: the script is done
                    break
                if not chunk:
                    break
                output += chunk
                if output.count(b"[Y/n]") > typed and typed < len(answers):
                    os.write(master, answers[typed].encode() + b"\n")
                    typed += 1
            elif proc.poll() is not None:
                break
        proc.wait(timeout=10)
    finally:
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
        os.close(master)
    calls = box["log"].read_text(encoding="utf-8").splitlines() if box["log"].exists() else []
    return proc.returncode, output.decode(errors="replace"), calls, typed


def test_answering_no_skips_everything(box):
    code, out, calls, asked = run_with_answers(box, ["n", "n"])
    assert code == 0, out
    assert asked == 2                                   # Git, Claude CLI; no login question without Claude
    assert calls == []


def test_answering_yes_installs(box):
    code, out, calls, asked = run_with_answers(box, ["", "y", ""])   # Enter = default yes
    assert code == 0, out
    assert asked == 3                                   # Git, Claude CLI, login
    assert "claude-installer" in calls and "claude auth login" in calls


def test_declining_only_the_login(box):
    code, out, calls, _ = run_with_answers(box, ["y", "y", "n"])
    assert code == 0, out
    assert "claude-installer" in calls and "claude auth login" not in calls


def test_installed_tools_are_left_alone(box):
    _exe(box["bin"] / "git", "echo git version 9\n")
    _exe(box["bin"] / "claude", f'echo "claude $*" >> "{box["log"]}"\n'
         'case "$2" in status) echo \'{"loggedIn": true}\';; esac\n')
    proc, calls = run_extras(box, env_extra={"INTELLIGENT_WEB_SCRAPER_AUTO_INSTALL": "1"})
    assert proc.returncode == 0
    assert not any("apt-get" in c or c.startswith("curl") or "login" in c for c in calls)


def test_custom_claude_install_command(box):
    marker = box["log"].parent / "custom_ran"
    run_extras(box, env_extra={
        "INTELLIGENT_WEB_SCRAPER_AUTO_INSTALL": "1", "INTELLIGENT_WEB_SCRAPER_NO_EXTRAS": "0",
        "INTELLIGENT_WEB_SCRAPER_LLM_INSTALL_CMD": f'touch "{marker}"',
    })
    assert marker.exists()


def test_failed_installs_do_not_abort(box):
    _exe(box["bin"] / "apt-get", "exit 1\n")
    _exe(box["bin"] / "curl", "exit 22\n")
    proc, _ = run_extras(box, env_extra={"INTELLIGENT_WEB_SCRAPER_AUTO_INSTALL": "1"})
    assert proc.returncode == 0
    assert "failed" in proc.stderr.lower() or "not installed" in proc.stderr.lower()


def test_no_extras_flag(box):
    proc, calls = run_extras(box, env_extra={"INTELLIGENT_WEB_SCRAPER_AUTO_INSTALL": "1", "INTELLIGENT_WEB_SCRAPER_NO_EXTRAS": "1"})
    assert calls == [] and proc.stdout == ""


# ------------------------------------------------------------------ install.ps1 (run with PowerShell Core when present)
PS1 = SCRIPT.with_name("install.ps1")
PWSH = shutil.which("pwsh")


ANY_PS = PWSH or shutil.which("powershell")     # Windows PowerShell 5.1 parses the scripts too


@pytest.mark.skipif(ANY_PS is None, reason="PowerShell is not installed")
def test_powershell_scripts_parse():
    paths = ",".join(f"'{p}'" for p in (PS1, PS1.with_name("uninstall.ps1")))
    cmd = (f"foreach($f in @({paths})){{ $e=$null; [void][System.Management.Automation.Language.Parser]::ParseFile("
           "$f,[ref]$null,[ref]$e); if($e){ $e|%{ \"$f : $($_.ToString())\" }; exit 1 } }")
    proc = subprocess.run([ANY_PS, "-NoProfile", "-Command", cmd], capture_output=True, text=True, timeout=120, check=False)
    assert proc.returncode == 0, proc.stdout + proc.stderr


@pytest.mark.skipif(PWSH is None or os.name == "nt", reason="needs pwsh on macOS/Linux")
def test_powershell_extras_install_claude_and_stay_quiet_without_a_person(box):
    tools = box["log"].parent / "tools"
    tools.mkdir()
    for name in ("sh", "cp", "touch", "cat", "uname"):
        found = shutil.which(name)
        if found:
            (tools / name).symlink_to(found)
    fake = box["log"].parent / "claude_src"
    fake.write_text('#!/bin/sh\n[ "$1" = "--version" ] && echo 9.9\ncase "$2" in status) echo \'{"loggedIn": false}\';; esac\nexit 0\n')
    fake.chmod(0o755)
    base = {"HOME": str(box["home"]), "USERPROFILE": str(box["home"]), "PATH": str(tools),
            "INTELLIGENT_WEB_SCRAPER_INSTALL_SOURCE_ONLY": "1", "DOTNET_SYSTEM_GLOBALIZATION_INVARIANT": "1"}
    box["home"].mkdir(exist_ok=True)
    # Nobody to ask: nothing is installed.
    quiet = subprocess.run([PWSH, "-NoProfile", "-Command", f". '{PS1}'; Invoke-Extras claude"], env=base,
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120, check=False)
    assert "Skipped" in quiet.stdout and not (box["bin"] / "claude").exists()
    # Automatic mode with a custom install command (no Git: the sandbox cannot download it).
    auto = dict(base, INTELLIGENT_WEB_SCRAPER_AUTO_INSTALL="1", INTELLIGENT_WEB_SCRAPER_NO_GIT_TEST="1",
                INTELLIGENT_WEB_SCRAPER_LLM_INSTALL_CMD=f"cp '{fake}' '{box['bin']}/claude'")
    cmd = f". '{PS1}'; $env:PATH = '{box['bin']}:' + $env:PATH; function Test-Command($n) {{ if ($n -eq 'git') {{ $true }} else {{ [bool](Get-Command $n -ErrorAction SilentlyContinue) }} }}; Invoke-Extras claude"
    done = subprocess.run([PWSH, "-NoProfile", "-Command", cmd], env=auto, stdin=subprocess.DEVNULL,
                          capture_output=True, text=True, timeout=120, check=False)
    assert "Claude CLI installed" in done.stdout, done.stdout + done.stderr
    assert "claude auth login" in done.stdout
