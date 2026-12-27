"""Tests for IntelligentWebScraper CLI upgrades: help, version, update, config, schemas, history, export, completions."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

from intelligent_web_scraper import __version__, updates
from intelligent_web_scraper.cli import COMPLETION_FILES, main
from intelligent_web_scraper.config import get_settings
from intelligent_web_scraper.db import Database

ROOT = Path(__file__).resolve().parent.parent


def _git(cwd: Path, *args: str) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@t",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@t",
    }
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True, env=env).stdout


def test_help_and_version_commands(capsys):
    assert main(["help"]) == 0
    out = capsys.readouterr().out
    for tok in ("Usage: intelligent-web-scraper", "update", "version", "config", "schemas", "history", "export", "completion", "--version"):
        assert tok in out

    assert main(["help", "scrape"]) == 0
    assert "--max-records" in capsys.readouterr().out

    assert main(["version", "--offline", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["version"] == __version__
    assert payload["data_dir"]


def test_completion_outputs_and_installer_roundtrip(tmp_path, capsys):
    for sh in COMPLETION_FILES:
        assert main(["completion", sh]) == 0
        txt = capsys.readouterr().out
        assert "intelligent-web-scraper" in txt
        for cmd in ("update", "version", "config", "schemas", "history", "export", "completion"):
            assert cmd in txt

    bash = shutil.which("bash")
    if bash:
        r_bash = subprocess.run([bash, "-n", str(ROOT / "src" / "intelligent_web_scraper" / "completions" / "intelligent-web-scraper.bash")],
                                capture_output=True, text=True, check=False)
        assert r_bash.returncode == 0, r_bash.stderr

    zsh = shutil.which("zsh")
    if zsh:
        r_zsh = subprocess.run([zsh, "-n", str(ROOT / "src" / "intelligent_web_scraper" / "completions" / "_intelligent-web-scraper")],
                               capture_output=True, text=True, check=False)
        assert r_zsh.returncode == 0, r_zsh.stderr

    pwsh = shutil.which("pwsh")
    if pwsh:
        script = str(ROOT / "src" / "intelligent_web_scraper" / "completions" / "intelligent-web-scraper-completer.ps1")
        r_ps = subprocess.run([pwsh, "-NoProfile", "-Command", f". '{script}'"], capture_output=True, text=True, check=False)
        assert r_ps.returncode == 0, r_ps.stderr

    if sys.platform != "win32":
        home = tmp_path / "inst_home"
        home.mkdir()
        (home / ".zshrc").write_text("# user zsh\n", encoding="utf-8")
        (home / ".bashrc").write_text("# user bash\n", encoding="utf-8")
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(home), "INTELLIGENT_WEB_SCRAPER_INSTALL_SOURCE_ONLY": "1"}
        r_inst = subprocess.run(
            ["sh", "-c", f'. "{ROOT / "install.sh"}"; install_completions "{ROOT}"'],
            env=env, capture_output=True, text=True, check=True,
        )
        assert r_inst.returncode == 0
        assert (home / ".local" / "share" / "zsh" / "site-functions" / "_intelligent-web-scraper").is_file()
        assert (home / ".local" / "share" / "bash-completion" / "completions" / "intelligent-web-scraper").is_file()
        assert "# >>> intelligent-web-scraper completion >>>" in (home / ".zshrc").read_text()
        assert "# >>> intelligent-web-scraper completion >>>" in (home / ".bashrc").read_text()

        env_u = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(home), "INTELLIGENT_WEB_SCRAPER_UNINSTALL_SOURCE_ONLY": "1"}
        r_un = subprocess.run(
            ["sh", "-c", f'. "{ROOT / "uninstall.sh"}"; remove_completions'],
            env=env_u, capture_output=True, text=True, check=True,
        )
        assert r_un.returncode == 0
        assert not (home / ".local" / "share" / "zsh" / "site-functions" / "_intelligent-web-scraper").exists()
        assert not (home / ".local" / "share" / "bash-completion" / "completions" / "intelligent-web-scraper").exists()
        assert (home / ".zshrc").read_text().strip() == "# user zsh"
        assert (home / ".bashrc").read_text().strip() == "# user bash"


def test_config_cli_list_get_set_reset(monkeypatch, capsys):
    monkeypatch.delenv("INTELLIGENT_WEB_SCRAPER_DELAY", raising=False)
    assert main(["config", "list"]) == 0
    assert "delay_s" in capsys.readouterr().out

    assert main(["config", "set", "delay_s", "2.5"]) == 0
    assert "delay_s = 2.5" in capsys.readouterr().out
    assert get_settings().delay_s == 2.5

    assert main(["config", "get", "delay_s"]) == 0
    assert capsys.readouterr().out.strip() == "2.5"

    assert main(["config", "set", "delay_s", "999"]) == 2
    capsys.readouterr()

    assert main(["config", "reset", "delay_s"]) == 0
    capsys.readouterr()
    assert get_settings().delay_s == 1.5


def test_schemas_history_and_export_cli(tmp_path, capsys):
    db = Database()
    try:
        db.save_schema("example.com/list", {"items": [{"name": "title", "selector": "h2", "type": "text"}]})
        jid = db.create_job("https://example.com/jobs", {"max_records": 10})
        db.update_job(jid, status="done", method="schema")
        db.append_log(jid, "Fetched 2 records.")
        db.add_items(jid, [{"title": "Dev"}, {"title": "QA"}])
    finally:
        db.close()

    assert main(["schemas", "list"]) == 0
    assert "example.com/list" in capsys.readouterr().out

    assert main(["schemas", "inspect", "example.com/list"]) == 0
    assert json.loads(capsys.readouterr().out)["items"][0]["name"] == "title"

    assert main(["history", "list"]) == 0
    assert jid in capsys.readouterr().out

    assert main(["history", "show", jid]) == 0
    hist_out = capsys.readouterr().out
    assert "Fetched 2 records." in hist_out

    csv_out = tmp_path / "reexport.csv"
    assert main(["export", jid, "--format", "csv", "-o", str(csv_out)]) == 0
    assert "Dev" in csv_out.read_text(encoding="utf-8-sig")
    capsys.readouterr()

    assert main(["schemas", "clear", "example.com/list"]) == 0
    capsys.readouterr()
    assert main(["schemas", "inspect", "example.com/list"]) == 1
    capsys.readouterr()

    db = Database()
    try:
        db.save_schema("a.com/x", {"items": []})
    finally:
        db.close()
    assert main(["schemas", "clear", "--all"]) == 0
    assert "Cleared 1 cached schema(s)." in capsys.readouterr().out


def test_update_git_and_archive_flows(tmp_path, monkeypatch, capsys):
    origin = tmp_path / "origin.git"
    _git(tmp_path, "init", "--bare", "-b", "main", str(origin))
    mine, theirs = tmp_path / "mine", tmp_path / "theirs"
    _git(tmp_path, "clone", "-q", str(origin), str(mine))
    _git(tmp_path, "clone", "-q", str(origin), str(theirs))

    def write_repo(repo: Path, ver: str, notes: str) -> None:
        (repo / "src" / "intelligent_web_scraper").mkdir(parents=True, exist_ok=True)
        (repo / "src" / "intelligent_web_scraper" / "__init__.py").write_text(f'__version__ = "{ver}"\n', encoding="utf-8")
        (repo / "CHANGELOG.md").write_text(notes, encoding="utf-8")

    write_repo(theirs, __version__, f"## {__version__}\n- Initial release\n")
    _git(theirs, "add", "-A")
    _git(theirs, "commit", "-qm", "v1")
    _git(theirs, "push", "-q", "origin", "HEAD:main")
    _git(mine, "pull", "-q", "origin", "main")
    _git(mine, "branch", "-q", "--set-upstream-to=origin/main")

    write_repo(theirs, "99.2.0", f"## 99.2.0\n- Awesome CLI update feature\n\n## {__version__}\n- Initial release\n")
    _git(theirs, "commit", "-qam", "bump 99.2.0")
    _git(theirs, "push", "-q", "origin", "HEAD:main")

    # Dirty tree blocks without --force
    (mine / "dirty.txt").write_text("wip", encoding="utf-8")
    monkeypatch.setattr(updates, "installed_from", lambda: mine)
    assert main(["update"]) == 1
    assert "uncommitted changes" in capsys.readouterr().out
    (mine / "dirty.txt").unlink()

    # Dry-run shows pending commit without modifying repo
    assert main(["update", "--dry-run"]) == 0
    dry_out = capsys.readouterr().out
    assert "bump 99.2.0" in dry_out and f'__version__ = "{__version__}"' in (mine / "src" / "intelligent_web_scraper" / "__init__.py").read_text()

    # Real update pulls and runs platform installer
    installer_calls: list[Path] = []
    monkeypatch.setattr(updates, "run_platform_installer", lambda folder, skip_browser=True: (installer_calls.append(folder) or (True, "ok")))
    assert main(["update"]) == 0
    upd_out = capsys.readouterr().out
    assert "99.2.0" in upd_out and "Awesome CLI update feature" in upd_out
    assert installer_calls == [mine]
    assert '99.2.0' in (mine / "src" / "intelligent_web_scraper" / "__init__.py").read_text()

    # Archive ZIP fallback flow when not a git repo
    zip_target = tmp_path / "zip-install"
    write_repo(zip_target, __version__, "")
    src_payload = tmp_path / "src-zip"
    write_repo(src_payload / "IntelligentWebScrapper-main", "99.5.0", "## 99.5.0\n- Archive delivery\n")
    zip_file = tmp_path / "release.zip"
    with zipfile.ZipFile(zip_file, "w") as zf:
        for p in (src_payload / "IntelligentWebScrapper-main").rglob("*"):
            if p.is_file():
                zf.write(p, p.relative_to(src_payload))
    remote_ver_file = tmp_path / "remote_init.py"
    remote_ver_file.write_text('__version__ = "99.5.0"\n', encoding="utf-8")

    monkeypatch.setattr(updates, "installed_from", lambda: zip_target)
    monkeypatch.setenv("INTELLIGENT_WEB_SCRAPER_UPDATE_VERSION_URL", str(remote_ver_file))
    monkeypatch.setenv("INTELLIGENT_WEB_SCRAPER_UPDATE_ZIP_URL", str(zip_file))
    installer_calls.clear()
    assert main(["update"]) == 0
    zip_out = capsys.readouterr().out
    assert "99.5.0" in zip_out and "Archive delivery" in zip_out and installer_calls == [zip_target]
