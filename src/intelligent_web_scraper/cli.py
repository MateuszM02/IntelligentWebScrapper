"""Command line: serve the UI, scrape from the terminal, inspect history/schemas, and update."""
from __future__ import annotations

import argparse
import datetime
import json
import os
import socket
import subprocess
import sys
import threading
import webbrowser
from dataclasses import asdict, fields, replace
from pathlib import Path
from typing import Any

from . import __version__
from .collect import FIELD_MATCH_MODES, MAX_RECORDS
from .config import (
    ENV_MAP,
    PROVIDERS,
    Settings,
    _atomic_write_json,
    _settings_file,
    data_dir,
    gemini_key,
    get_settings,
    load_stored_settings,
    save_settings,
    settings_payload,
    store_gemini_key,
    store_provider,
    stored_provider,
)

COMPLETION_FILES = {
    "zsh": "_intelligent-web-scraper",
    "bash": "intelligent-web-scraper.bash",
    "pwsh": "intelligent-web-scraper-completer.ps1",
}


def _utf8_console() -> None:
    """Windows consoles default to a legacy code page that chokes on Polish letters / emoji."""
    os.environ.setdefault("PYTHONUTF8", "1")
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
        except (AttributeError, ValueError):
            pass


def _free_port(preferred: int) -> int:
    for port in range(preferred, preferred + 30):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
            except OSError:
                continue
            return port
    raise SystemExit(f"No free port found near {preferred}")


def _fmt_ts(ts: float | None) -> str:
    if not ts:
        return "-"
    return datetime.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")


def cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn  # noqa: PLC0415

    from .server import create_app  # noqa: PLC0415

    port = _free_port(args.port)
    url = f"http://127.0.0.1:{port}"
    print(f"IntelligentWebScraper {__version__} running at {url}  (Ctrl+C to stop)")
    print(f"Data folder: {data_dir()}")
    if not args.no_browser:
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    uvicorn.run(create_app(), host="127.0.0.1", port=port, log_level="warning")
    return 0


def cmd_scrape(args: argparse.Namespace) -> int:
    from .db import Database  # noqa: PLC0415
    from .errors import UserError  # noqa: PLC0415
    from .export import EXPORTERS  # noqa: PLC0415
    from .pipeline import Pipeline, ScrapeOptions  # noqa: PLC0415
    from .sources import resolve_source  # noqa: PLC0415

    try:
        url = resolve_source(args.url).location
    except UserError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    options = ScrapeOptions(
        url=url,
        fields=[f.strip() for f in args.fields.split(",") if f.strip()] if args.fields else None,
        exclude=[f.strip() for f in (args.exclude or "").split(",") if f.strip()],
        field_match=args.field_match,
        max_pages=args.max_pages,
        max_records=args.max_records,
        respect_robots=not args.no_robots,
        force_browser=args.browser,
        regenerate_schema=args.regenerate,
    )
    db = Database()
    try:
        job_id = db.create_job(url, options.to_json())
        Pipeline(db).run(job_id, options)
        job = db.get_job(job_id)
        assert job is not None
        for entry in job["log"]:
            print(f"  {entry['msg']}", file=sys.stderr)
        if job["status"] != "done":
            print(f"Error: {job['error']}", file=sys.stderr)
            return 1
        render, _, ext = EXPORTERS[args.format]
        out = Path(args.output) if args.output else Path(f"intelligent-web-scraper-{job_id}.{ext}")
        out.write_bytes(render(db.get_items(job_id)))
        print(f"{job['item_count']} items -> {out} (job {job_id})")
        return 0
    finally:
        db.close()


def cmd_links(args: argparse.Namespace) -> int:
    """Every link of a page, as JSON: what other programs need to find their way around a website."""
    from .fetch import (  # noqa: PLC0415
        BrowserFetcher,
        FetchError,
        HttpFetcher,
        looks_like_bot_check,
        looks_like_js_shell,
        robots_allows,
        validate_url,
    )
    from .links import page_links  # noqa: PLC0415

    settings = get_settings()
    try:
        url = validate_url(args.url)
    except FetchError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    if not args.no_robots and not robots_allows(url, settings):
        print(f"Error: robots.txt of this website does not allow reading {url} (--no-robots ignores it)", file=sys.stderr)
        return 1

    page, links, why = None, [], "--browser was given"
    if not args.browser:
        http = HttpFetcher(settings)
        try:
            page = http.fetch(url)
            links = page_links(page.html, page.url)
            if not links:
                why = "no links over plain HTTP"
            elif looks_like_js_shell(page.html):
                why = "the page is rendered by JavaScript"
            else:
                why = ""
        except FetchError as exc:
            if not exc.browser_may_help:
                print(f"Error: {exc}", file=sys.stderr)
                return 1
            why = str(exc)
        finally:
            http.close()
    if why:
        print(f"  {why}: reading the page with the browser…", file=sys.stderr)
        try:
            for visible in (False, True):
                browser = BrowserFetcher(settings, visible=visible)
                try:
                    page = browser.fetch(url)
                finally:
                    browser.close()
                if not looks_like_bot_check(page.html):
                    break
                if not visible:
                    print("  The site shows a bot check (captcha): opening a browser window, pass it there if asked…", file=sys.stderr)
            links = page_links(page.html, page.url)
        except FetchError as exc:
            if page is None:
                print(f"Error: {exc}", file=sys.stderr)
                return 1
            print(f"  The browser could not read it either ({exc}); the links from plain HTTP are used.", file=sys.stderr)
    assert page is not None
    result = json.dumps({"url": page.url, "tier": page.tier, "links": links}, ensure_ascii=False, indent=1)
    if args.output:
        Path(args.output).write_text(result, encoding="utf-8")
    else:
        print(result)
    print(f"  {len(links)} links on {page.url} ({page.tier})", file=sys.stderr)
    return 0


def warn_if_outdated() -> None:
    from . import updates  # noqa: PLC0415

    for warning in updates.check().warnings:
        print(f"WARNING: {warning}", file=sys.stderr)


def cmd_version(args: argparse.Namespace) -> int:
    from . import updates  # noqa: PLC0415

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
    sha_part = f" ({info['commit']}{f', {info['branch']}' if info['branch'] else ''})" if info["commit"] else ""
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
    from . import updates  # noqa: PLC0415

    return updates.update_repo(dry_run=bool(args.dry_run), force=bool(args.force))


def cmd_setup(_: argparse.Namespace) -> int:
    """Download Chromium for the browser tier."""
    print("Installing Chromium for the browser tier (about 150 MB, once)…")
    return subprocess.call([sys.executable, "-m", "playwright", "install", "chromium"])


def cmd_doctor(_: argparse.Namespace) -> int:
    from .server import _browser_status  # noqa: PLC0415

    settings = get_settings()
    problems = 0
    print(f"IntelligentWebScraper {__version__}  |  Python {sys.version.split()[0]}  |  {sys.platform}")
    print(f"Data folder: {data_dir()}")
    from . import llm  # noqa: PLC0415

    ok, detail = llm.status(settings)
    print(f"{'[ok]  ' if ok else '[warn]'} AI: {detail}")
    if not ok:
        problems += 1
        print("       (Pages with JSON-LD data and sites with a cached schema still work without it.)")
    browser = _browser_status()
    print(f"{'[ok]  ' if browser['ok'] else '[warn]'} Browser tier: {browser['detail']}")
    problems += 0 if browser["ok"] else 1

    from . import updates  # noqa: PLC0415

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
    from .db import Database  # noqa: PLC0415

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
    from .db import Database  # noqa: PLC0415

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
    from .db import Database  # noqa: PLC0415
    from .export import EXPORTERS  # noqa: PLC0415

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


def _interactive() -> bool:
    """A person can answer. On Windows NUL counts as a tty too, so there it must be a real console."""
    if not sys.stdin.isatty():
        return False
    if os.name != "nt":
        return True
    import ctypes  # noqa: PLC0415
    import msvcrt  # noqa: PLC0415

    mode = ctypes.c_ulong()
    handle = msvcrt.get_osfhandle(sys.stdin.fileno())
    return bool(ctypes.windll.kernel32.GetConsoleMode(handle, ctypes.byref(mode)))  # type: ignore[attr-defined]


def _choose_provider() -> str:
    print("Which AI should IntelligentWebScraper (and JobFinder) use?")
    print("  1. Claude   (Claude CLI, your Claude subscription)")
    print("  2. ChatGPT  (Codex CLI, your ChatGPT subscription)")
    print("  3. Gemini   (Gemini API, a free key from https://aistudio.google.com/apikey)")
    while True:
        try:
            answer = input("Choose 1, 2 or 3: ").strip().lower()
        except EOFError:
            return ""
        for number, name in enumerate(PROVIDERS, 1):
            if answer in (str(number), name, PROVIDERS[name]["label"].lower()):
                return name


def cmd_provider(args: argparse.Namespace) -> int:
    """Show or choose the AI; saved in the data folder, so every later run uses it."""
    stored = stored_provider()
    if args.show:
        print(stored)
        return 0
    name = args.name or (os.environ.get("INTELLIGENT_WEB_SCRAPER_PROVIDER") if args.setup else None)
    if not name and args.setup and stored:     # installers: keep an earlier choice
        print(f"AI: {PROVIDERS[stored]['label']} (change it with: intelligent-web-scraper provider)")
        return 0
    if not name and _interactive():
        name = _choose_provider()
    if not name:
        print(f"AI: {PROVIDERS[stored]['label'] if stored else 'none chosen yet'}. "
              "Choose one with: intelligent-web-scraper provider claude|chatgpt|gemini")
        return 0 if args.setup else 1
    if name not in PROVIDERS:
        print(f"Unknown AI '{name}': choose one of {', '.join(PROVIDERS)}", file=sys.stderr)
        return 2
    store_provider(name)
    p = PROVIDERS[name]
    print(f"AI: {p['label']} (models: {p['fast']} for quick tasks, {p['strong']} for the rest).")
    if name == "gemini" and not gemini_key():
        if _interactive():
            import getpass  # noqa: PLC0415

            key = getpass.getpass("Paste your Gemini API key (https://aistudio.google.com/apikey; hidden): ").strip()
            if key:
                store_gemini_key(key)
                print(f"Saved it in {data_dir() / '.env'} (only your user account can read it).")
        if not gemini_key():
            print("No Gemini API key yet: run this again, or set the GEMINI_API_KEY environment variable.")
    return 0


def cmd_ask(args: argparse.Namespace) -> int:
    """One call to the chosen AI for other programs (JobFinder): the request on stdin, JSON on stdout."""
    from . import llm  # noqa: PLC0415

    settings = replace(get_settings(), llm_timeout_s=args.timeout)
    try:
        text, usage, model = llm.complete(sys.stdin.buffer.read().decode("utf-8", "replace"),
                                          args.model, args.system or llm.SYSTEM, settings)
    except llm.LLMError as exc:
        print(exc, file=sys.stderr)
        return 1
    print(json.dumps({"model": model, "text": text, "usage": usage}))   # ASCII-only: safe on any console
    return 0


def _positive(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be 1 or more")
    return number


def _records(value: str) -> int:
    number = _positive(value)
    if number > MAX_RECORDS:
        raise argparse.ArgumentTypeError(f"at most {MAX_RECORDS}")
    return number


USAGE_HELP = """\
Usage: intelligent-web-scraper <command> [options]
Local web scraper for job offers, deals, and structured tables. Running with no command opens the Web UI.

  help [command]                 show this list (also: -h, --help)
  version [--offline] [--json]   show version, git commit/branch, and check for mismatched installs
  update [--dry-run] [--force]   update to the newest version from git or GitHub (or confirm up to date)
  serve [--port N] [--no-browser]
                                 start the localhost web UI at http://127.0.0.1:8765 (default command)
  scrape <url> -n N [...]        scrape a URL, HTML/PDF/text/JSON file, or folder to CSV / Excel / JSON
  links <url> [-o FILE]          print every link on a page as JSON (HTTP first, browser fallback)
  config [list|get|set|reset] [key] [value]
                                 view, change, or reset settings overrides in settings.json
  schemas [list|inspect|clear] [key] [--all]
                                 inspect or remove cached site extraction schemas
  history [list|show] [job-id]   list recent scrape jobs or inspect a job log
  export <job-id> [--format csv|json|xlsx] [-o FILE]
                                 re-export items from a past scrape job without re-scraping
  provider [claude|chatgpt|gemini]
                                 show or choose the AI provider used for schema generation
  setup                          download Chromium for the headless browser tier
  doctor                         check AI provider, Chromium browser tier, and update status
  ask [--model fast|strong]      one AI call: prompt on stdin, JSON reply on stdout
  completion <zsh|bash|pwsh>     print shell tab-completion script

Global flags:
  -h, --help                     show this help message and exit
  --version                      show program version and exit

Examples:
  intelligent-web-scraper
  intelligent-web-scraper scrape https://example.com/jobs -n 100 --fields title,salary,url --format xlsx
  intelligent-web-scraper config set delay_s 2.0
  intelligent-web-scraper history
  intelligent-web-scraper export a1b2c3d4 --format json -o out.json
  intelligent-web-scraper update --dry-run
"""


def _format_top_help() -> str:
    return f"intelligent-web-scraper {__version__}\n{USAGE_HELP}"


class _TopLevelParser(argparse.ArgumentParser):
    def format_help(self) -> str:
        return _format_top_help()


def build_parser() -> argparse.ArgumentParser:
    parser = _TopLevelParser(
        prog="intelligent-web-scraper",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action="version", version=f"intelligent-web-scraper {__version__}",
                        help="show program version and exit")
    sub = parser.add_subparsers(dest="command", title="subcommands", parser_class=argparse.ArgumentParser)

    help_p = sub.add_parser("help", help="Show commands and usage")
    help_p.add_argument("topic", nargs="?", help="optional subcommand to show detailed help for")

    ver_p = sub.add_parser("version", help="Show version, commit/branch, and install mismatch info")
    ver_p.add_argument("--offline", action="store_true", help="Skip GitHub remote check")
    ver_p.add_argument("--json", action="store_true", help="Emit JSON output")
    ver_p.set_defaults(func=cmd_version)

    upd_p = sub.add_parser("update", help="Update IntelligentWebScraper to the newest version")
    upd_p.add_argument("--dry-run", action="store_true", help="Preview available updates without changing files")
    upd_p.add_argument("--force", action="store_true", help="Reset local git changes or force reinstall")
    upd_p.set_defaults(func=cmd_update)

    serve = sub.add_parser("serve", help="Start the local web UI (default when run with no subcommand)")
    serve.add_argument("--port", type=int, default=8765, help="localhost port to bind (default: 8765)")
    serve.add_argument("--no-browser", action="store_true", help="Don't open a browser tab automatically")
    serve.set_defaults(func=cmd_serve)

    scrape = sub.add_parser("scrape", help="Scrape a URL, file or folder from the terminal")
    scrape.add_argument("url", help="web address, or the path of an HTML/PDF/text/JSON file or folder")
    scrape.add_argument("--fields", help="Mandatory columns to keep, comma-separated (0 LLM calls when matched directly)")
    scrape.add_argument("--exclude", help="Forbidden columns to leave out, comma-separated")
    scrape.add_argument(
        "--field-match", choices=FIELD_MATCH_MODES, default="llm",
        help="How --fields / --exclude find columns. llm (default): exact/normalized match first (0 LLM calls), "
             "LLM checks only unmatched names. exact: exact column names only, no LLM call",
    )
    scrape.add_argument(
        "-n", "--max-records", type=_records, required=True, metavar="N",
        help=f"How many records to collect (required, 1-{MAX_RECORDS})",
    )
    scrape.add_argument(
        "--max-pages", type=_positive, default=None, metavar="P",
        help="Optional page limit (default: none). Scraping stops at whichever limit comes first",
    )
    scrape.add_argument("--format", choices=["csv", "json", "xlsx"], default="csv")
    scrape.add_argument("-o", "--output", help="Output file (default: intelligent-web-scraper-<id>.<ext>)")
    scrape.add_argument("--browser", action="store_true", help="Always use the headless browser")
    scrape.add_argument("--no-robots", action="store_true", help="Ignore robots.txt")
    scrape.add_argument("--regenerate", action="store_true", help="Ask the AI for a fresh schema")
    scrape.set_defaults(func=cmd_scrape)

    links = sub.add_parser("links", help="Print every link of a page as JSON (address and text)")
    links.add_argument("url", help="web address of the page")
    links.add_argument("-o", "--output", help="Write the JSON to this file instead of the screen")
    links.add_argument("--browser", action="store_true", help="Always use the headless browser")
    links.add_argument("--no-robots", action="store_true", help="Ignore robots.txt")
    links.set_defaults(func=cmd_links)

    cfg = sub.add_parser("config", help="View, change, or reset settings overrides in settings.json")
    cfg.add_argument("action", nargs="?", default="list", choices=["list", "get", "set", "reset"],
                     help="Action (default: list)")
    cfg.add_argument("key", nargs="?", help=f"Setting key ({', '.join(ENV_MAP)})")
    cfg.add_argument("value", nargs="?", help="New value (for 'set')")
    cfg.add_argument("--json", action="store_true", help="Emit JSON output")
    cfg.set_defaults(func=cmd_config)

    sch = sub.add_parser("schemas", help="List, inspect, or clear cached extraction schemas")
    sch.add_argument("action", nargs="?", default="list", choices=["list", "inspect", "clear"],
                     help="Action (default: list)")
    sch.add_argument("key", nargs="?", help="Schema key")
    sch.add_argument("--all", action="store_true", help="Clear all cached schemas (with 'clear')")
    sch.add_argument("--json", action="store_true", help="Emit JSON output")
    sch.set_defaults(func=cmd_schemas)

    hist = sub.add_parser("history", help="List recent scrape jobs or inspect a job log")
    hist.add_argument("action", nargs="?", default="list", help="'list' (default), 'show', or a job id")
    hist.add_argument("job_id", nargs="?", help="Job id for 'show'")
    hist.add_argument("--limit", type=_positive, default=20, help="Max jobs to show (default: 20)")
    hist.add_argument("--json", action="store_true", help="Emit JSON output")
    hist.set_defaults(func=cmd_history)

    exp = sub.add_parser("export", help="Re-export items from a past scrape job")
    exp.add_argument("job_id", help="Recorded job id (from `intelligent-web-scraper history`)")
    exp.add_argument("--format", choices=["csv", "json", "xlsx"], default="csv")
    exp.add_argument("-o", "--output", help="Output file path")
    exp.set_defaults(func=cmd_export)

    sub.add_parser("setup", help="Download Chromium for the browser tier").set_defaults(func=cmd_setup)
    sub.add_parser("doctor", help="Check the installation").set_defaults(func=cmd_doctor)

    provider = sub.add_parser("provider", help="Choose the AI: claude, chatgpt or gemini (asks when not given)")
    provider.add_argument("name", nargs="?", help="claude, chatgpt or gemini")
    provider.add_argument("--show", action="store_true", help="Print the chosen one ('' if none)")
    provider.add_argument("--setup", action="store_true", help=argparse.SUPPRESS)   # installers
    provider.set_defaults(func=cmd_provider)

    ask = sub.add_parser("ask", help="One call to the chosen AI: request on stdin, JSON reply on stdout")
    ask.add_argument("--model", default=None, help="fast, strong (default) or a model name")
    ask.add_argument("--system", default=None, help="System prompt (one line)")
    ask.add_argument("--timeout", type=_positive, default=get_settings().llm_timeout_s, help="Seconds")
    ask.set_defaults(func=cmd_ask)

    comp = sub.add_parser("completion", help="Print shell tab-completion script")
    comp.add_argument("shell", choices=tuple(COMPLETION_FILES), help="Target shell (zsh, bash, pwsh)")
    comp.set_defaults(func=cmd_completion)
    return parser


def main(argv: list[str] | None = None) -> int:
    _utf8_console()
    parser = build_parser()
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    # Bare `intelligent-web-scraper --port 9000 --no-browser` defaults to `serve` seamlessly
    if raw_argv and raw_argv[0] in ("--port", "--no-browser") or (raw_argv and raw_argv[0].startswith("--port=")):
        raw_argv = ["serve", *raw_argv]
    args = parser.parse_args(raw_argv)
    if args.command == "help":
        if args.topic:
            try:
                parser.parse_args([args.topic, "--help"])
            except SystemExit as exc:
                return int(exc.code or 0)
        print(_format_top_help(), end="")
        return 0
    if not getattr(args, "func", None):
        args = parser.parse_args(["serve", *raw_argv])
    skip_update_warn = {cmd_doctor, cmd_ask, cmd_provider, cmd_update, cmd_version, cmd_completion}
    if args.func not in skip_update_warn:   # doctor/version report it themselves; ask/completion are for scripts
        warn_if_outdated()
    try:
        return int(args.func(args) or 0)
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
