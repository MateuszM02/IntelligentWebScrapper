"""Administrative, inspection, config, history, and AI helper CLI subcommands."""
from __future__ import annotations

import argparse
import datetime
import json
import os
import subprocess
import sys
from dataclasses import asdict, fields
from pathlib import Path
from typing import Any

from . import __version__
from .config import (
    ENV_MAP,
    Settings,
    _atomic_write_json,
    _settings_file,
    data_dir,
    get_settings,
    load_stored_settings,
    save_settings,
    settings_payload,
)

COMPLETION_FILES = {
    "zsh": "_intelligent-web-scraper",
    "bash": "intelligent-web-scraper.bash",
    "pwsh": "intelligent-web-scraper-completer.ps1",
}


def _fmt_ts(ts: float | None) -> str:
    if not ts:
        return "-"
    return datetime.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")


def cmd_version(args: argparse.Namespace) -> int:
    from . import updates

    status = updates.check(online=not args.offline)
    folder = status.folder
    git_info = updates.read_git_head_info(folder) if folder else {"commit": "", "branch": ""}
    meta = updates.read_install_metadata()
    pkg_dir = Path(__file__).resolve().parent
    info: dict[str, Any] = {
        "version": status.current,
        "commit": git_info["commit"] or meta.get("commit", ""),
        "branch": git_info["branch"] or meta.get("branch", ""),
        "package_dir": str(pkg_dir),
        "install_folder": str(folder) if folder else meta.get("folder", ""),
        "folder_version": status.folder_version or "",
        "github_version": status.github_version or "",
        "data_dir": str(data_dir()),
        "warnings": status.warnings,
    }
    if args.json:
        print(json.dumps(info, indent=2))
        return 0
    branch_part = f", {info['branch']}" if info["branch"] else ""
    sha_part = f" ({info['commit']}{branch_part})" if info["commit"] else ""
    print(f"intelligent-web-scraper v{info['version']}{sha_part}")
    print(f"  Package:     {info['package_dir']}")
    print(f"  Source dir:  {info['install_folder'] or '(standalone / unknown)'}")
    print(f"  Data dir:    {info['data_dir']}")
    if info["github_version"]:
        print(f"  Remote:      v{info['github_version']}")
    for w in status.warnings:
        print(f"  [MISMATCH]   {w}")
    if not status.warnings:
        print("  Status:      up to date")
    return 0


def cmd_update(args: argparse.Namespace) -> int:
    from . import updates

    return updates.update_repo(dry_run=bool(args.dry_run), force=bool(args.force))


def cmd_setup(_: argparse.Namespace) -> int:
    """Download Chromium for the browser tier."""
    print("Installing Chromium for the browser tier (about 150 MB, once)…")
    return subprocess.call([sys.executable, "-m", "playwright", "install", "chromium"])


def cmd_doctor(_: argparse.Namespace) -> int:
    from . import llm, updates
    from .server import _browser_status

    settings = get_settings()
    problems = 0
    print(f"IntelligentWebScraper {__version__}  |  Python {sys.version.split()[0]}  |  {sys.platform}")
    print(f"Data folder: {data_dir()}")

    ok, detail = llm.status(settings)
    print(f"{'[ok]  ' if ok else '[warn]'} AI: {detail}")
    if not ok:
        problems += 1
        print("       (Pages with JSON-LD data and sites with a cached schema still work without it.)")
    browser = _browser_status()
    print(f"{'[ok]  ' if browser['ok'] else '[warn]'} Browser tier: {browser['detail']}")
    problems += 0 if browser["ok"] else 1

    status = updates.check()
    for warning in status.warnings:
        problems += 1
        print(f"[warn] Version: {warning}")
    if not status.warnings:
        where = f"GitHub has {status.github_version}" if status.github_version else "GitHub not checked"
        print(f"[ok]   Version {status.current} is the newest ({where}).")
    return 0 if problems == 0 else 1


def _resolve_setting_key(raw: str) -> str | None:
    low = raw.strip().lower()
    for k in ENV_MAP:
        if k.lower() == low:
            return k
    return None


def _coerce_setting_value(key: str, raw: str) -> Any:
    field_types = {f.name: type(getattr(Settings(), f.name)) for f in fields(Settings)}
    target_t = field_types.get(key, str)
    if target_t is int:
        try:
            return int(raw.strip())
        except ValueError:
            raise ValueError(f"{key} must be an integer") from None
    if target_t is float:
        try:
            return float(raw.strip())
        except ValueError:
            raise ValueError(f"{key} must be a number") from None
    return raw


def cmd_config(args: argparse.Namespace) -> int:
    act = (args.action or "list").lower()
    if act == "list":
        payload = settings_payload()
        if args.json:
            print(json.dumps(payload, indent=2))
            return 0
        defaults = asdict(Settings())
        print("Settings (* = saved in settings.json; [env] = overridden by environment variable):")
        for k, env_name in ENV_MAP.items():
            mark = "*" if k in payload["saved"] else " "
            val = payload["values"][k]
            note = f"  [env: {env_name}]" if k in payload["env_overrides"] else ""
            shown = val if val != "" else "(unset)"
            if not note and k not in payload["saved"] and val == defaults[k]:
                note = "  (default)"
            print(f"  {mark} {k:<17} {shown}{note}")
        print("Change with: intelligent-web-scraper config set <key> <value>  |  Reset: ... config reset <key>")
        return 0

    if not args.key:
        print(f"Error: 'config {act}' requires a setting key. Allowed: {', '.join(ENV_MAP)}", file=sys.stderr)
        return 2
    key = _resolve_setting_key(args.key)
    if key is None:
        print(f"Error: unknown setting '{args.key}'. Allowed: {', '.join(ENV_MAP)}", file=sys.stderr)
        return 2

    if act == "get":
        val = getattr(get_settings(), key)
        if args.json:
            print(json.dumps({key: val}))
        else:
            print(val)
        return 0

    if act == "set":
        if args.value is None:
            print(f"Error: usage: intelligent-web-scraper config set {key} <value>", file=sys.stderr)
            return 2
        try:
            coerced = _coerce_setting_value(key, args.value)
        except ValueError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 2
        errors = save_settings({key: coerced})
        if errors:
            print(f"Error: {'; '.join(errors)}", file=sys.stderr)
            return 2
        saved_val = load_stored_settings().get(key, coerced)
        env_var = ENV_MAP.get(key)
        note = f" (currently overridden by env {env_var}={os.environ[env_var]})" if env_var and os.environ.get(env_var) not in (None, "") else ""
        print(f"config: set {key} = {saved_val}{note}")
        return 0

    if act == "reset":
        saved = load_stored_settings()
        if key in saved:
            saved.pop(key, None)
            _atomic_write_json(_settings_file(), saved)
            print(f"config: reset {key} to default ({asdict(Settings())[key]!r})")
        else:
            print(f"config: {key} already uses default ({asdict(Settings())[key]!r})")
        return 0

    print(f"Error: unknown config action '{act}'. Use list, get, set, or reset.", file=sys.stderr)
    return 2


def cmd_schemas(args: argparse.Namespace) -> int:
    from .db import Database

    db = Database()
    try:
        act = (args.action or "list").lower()
        if act == "list":
            rows = db.list_schemas()
            if args.json:
                print(json.dumps(rows, indent=2))
                return 0
            if not rows:
                print("No cached site schemas yet.")
                return 0
            print(f"  {'schema key':<42} {'fails':<6} {'last ok':<17} {'created'}")
            for r in rows:
                print(f"  {r['key']:<42} {r['fail_count']:<6} {_fmt_ts(r['last_ok_at']):<17} {_fmt_ts(r['created_at'])}")
            return 0

        if act == "inspect":
            if not args.key:
                print("Error: usage: intelligent-web-scraper schemas inspect <key>", file=sys.stderr)
                return 2
            schema = db.get_schema(args.key)
            if schema is None:
                print(f"Error: schema '{args.key}' not found.", file=sys.stderr)
                return 1
            print(json.dumps(schema, indent=2, ensure_ascii=False))
            return 0

        if act == "clear":
            if args.all:
                count = db.clear_schemas()
                print(f"Cleared {count} cached schema(s).")
                return 0
            if not args.key:
                print("Error: specify a schema key or pass --all (intelligent-web-scraper schemas clear --all)", file=sys.stderr)
                return 2
            if not db.delete_schema(args.key):
                print(f"Error: schema '{args.key}' not found.", file=sys.stderr)
                return 1
            print(f"Deleted cached schema '{args.key}'.")
            return 0

        print(f"Error: unknown schemas action '{act}'. Use list, inspect, or clear.", file=sys.stderr)
        return 2
    finally:
        db.close()


def cmd_history(args: argparse.Namespace) -> int:
    from .db import Database

    db = Database()
    try:
        act = (args.action or "list").lower()
        job_id = args.job_id
        # Support `history <job_id>` shorthand cleanly when first positional arg is not list/show.
        if act not in ("list", "show"):
            job_id = args.action
            act = "show"

        if act == "list":
            jobs = db.list_jobs(limit=args.limit)
            if args.json:
                print(json.dumps(jobs, indent=2))
                return 0
            if not jobs:
                print("No scrape jobs recorded yet.")
                return 0
            print(f"  {'job id':<13} {'status':<8} {'items':<7} {'method':<12} {'created':<17} {'url'}")
            for j in jobs:
                print(
                    f"  {j['id']:<13} {j['status']:<8} {j['item_count']:<7} "
                    f"{(j['method'] or '-'):<12} {_fmt_ts(j['created_at']):<17} {j['url']}"
                )
            return 0

        if not job_id:
            print("Error: usage: intelligent-web-scraper history show <job-id>", file=sys.stderr)
            return 2
        job = db.get_job(job_id)
        if job is None:
            print(f"Error: job '{job_id}' not found.", file=sys.stderr)
            return 1
        if args.json:
            print(json.dumps(job, indent=2, ensure_ascii=False))
            return 0
        print(f"Job {job['id']}: {job['status']} ({job['item_count']} items, method={job['method'] or '-'})")
        print(f"  URL:      {job['url']}")
        print(f"  Created:  {_fmt_ts(job['created_at'])}   Finished: {_fmt_ts(job['finished_at'])}")
        if job["error"]:
            print(f"  Error:    {job['error']}")
        if job["log"]:
            print("  Log:")
            for entry in job["log"]:
                print(f"    - {entry['msg']}")
        return 0
    finally:
        db.close()


def cmd_export(args: argparse.Namespace) -> int:
    from .db import Database
    from .export import EXPORTERS

    db = Database()
    try:
        job = db.get_job(args.job_id)
        if job is None:
            print(f"Error: job '{args.job_id}' not found.", file=sys.stderr)
            return 1
        items = db.get_items(args.job_id)
        if not items:
            print(f"Error: job '{args.job_id}' has 0 recorded items to export.", file=sys.stderr)
            return 1
        render, _, ext = EXPORTERS[args.format]
        out = Path(args.output) if args.output else Path(f"intelligent-web-scraper-{args.job_id}.{ext}")
        out.write_bytes(render(items))
        print(f"{len(items)} items -> {out}")
        return 0
    finally:
        db.close()


def cmd_completion(args: argparse.Namespace) -> int:
    filename = COMPLETION_FILES[args.shell]
    path = Path(__file__).resolve().parent / "completions" / filename
    if not path.is_file():
        print(f"Error: completion script missing at {path}", file=sys.stderr)
        return 1
    sys.stdout.write(path.read_text(encoding="utf-8"))
    return 0


def cmd_login(args: argparse.Namespace) -> int:
    """Open visible persistent Chromium at a URL so the user can sign in and save cookies."""
    from .fetch import FetchError, open_login_window

    print(f"Opening browser window for {args.url}. Sign in, then close the browser window when done…")
    try:
        open_login_window(args.url, get_settings())
    except (FetchError, OSError, RuntimeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nLogin window closed.")
        return 130
    print("Browser session saved.")
    return 0


def cmd_session(args: argparse.Namespace) -> int:
    """Inspect or clear the saved persistent browser session (cookies/localStorage)."""
    from .fetch import browser_profile_dir, clear_browser_session, has_saved_session

    act = (args.action or "status").lower()
    if act == "status":
        saved = has_saved_session()
        path = str(browser_profile_dir())
        if args.json:
            print(json.dumps({"saved": saved, "path": path}))
        else:
            print(f"Browser session: {'saved' if saved else 'none'} ({path})")
        return 0
    if act == "clear":
        cleared = clear_browser_session()
        if args.json:
            print(json.dumps({"cleared": cleared}))
        else:
            print("Cleared saved browser session." if cleared else "No saved browser session to clear.")
        return 0
    print(f"Error: unknown session action '{act}'. Use status or clear.", file=sys.stderr)
    return 2


def _interactive() -> bool:
    """A person can answer. On Windows NUL counts as a tty too, so there it must be a real console."""
    if not sys.stdin.isatty():
        return False
    if os.name != "nt":
        return True
    import ctypes
    import msvcrt

    mode = ctypes.c_ulong()
    handle = msvcrt.get_osfhandle(sys.stdin.fileno())
    return bool(ctypes.windll.kernel32.GetConsoleMode(handle, ctypes.byref(mode)))  # type: ignore[attr-defined]
