"""Command line: serve the UI, scrape from the terminal, inspect history/schemas, and update."""
from __future__ import annotations

import argparse
import json
import os
import socket
import sys
import threading
import webbrowser
from dataclasses import replace
from pathlib import Path

from . import __version__
from .cli_commands import (
    COMPLETION_FILES,
    _interactive,
    cmd_completion,
    cmd_config,
    cmd_doctor,
    cmd_export,
    cmd_history,
    cmd_login,
    cmd_schemas,
    cmd_session,
    cmd_setup,
    cmd_update,
    cmd_version,
)
from .collect import FIELD_MATCH_MODES, LOGIN_MODES, MAX_RECORDS
from .config import (
    ENV_MAP,
    PROVIDERS,
    data_dir,
    get_settings,
    store_provider,
    stored_provider,
)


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


def cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    from .server import create_app

    port = _free_port(args.port)
    url = f"http://127.0.0.1:{port}"
    print(f"IntelligentWebScraper {__version__} running at {url}  (Ctrl+C to stop)")
    print(f"Data folder: {data_dir()}")
    if not args.no_browser:
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    uvicorn.run(create_app(), host="127.0.0.1", port=port, log_level="warning")
    return 0


def cmd_scrape(args: argparse.Namespace) -> int:
    from .db import Database
    from .errors import UserError
    from .export import EXPORTERS
    from .pipeline import Pipeline, ScrapeOptions
    from .sources import resolve_source

    try:
        url = resolve_source(args.url).location
    except UserError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    if not args.dry_run and args.max_records is None:
        print("Error: -n / --max-records is required unless --dry-run is used.", file=sys.stderr)
        return 2
    options = ScrapeOptions(
        url=url,
        fields=[f.strip() for f in args.fields.split(",") if f.strip()] if args.fields else None,
        exclude=[f.strip() for f in (args.exclude or "").split(",") if f.strip()],
        field_match=args.field_match,
        login_mode=args.login_mode,
        max_pages=args.max_pages,
        max_records=args.max_records or 1,
        respect_robots=not args.no_robots,
        force_browser=args.browser,
        regenerate_schema=args.regenerate,
    )
    db = Database()
    try:
        if args.dry_run:
            from .fetch import FetchError

            try:
                info = Pipeline(db).preview(url, respect_robots=not args.no_robots, force_browser=args.browser)
            except (UserError, FetchError) as exc:
                print(f"Error: {exc}", file=sys.stderr)
                return 1
            print(f"Preview: {info['url']} ({info['tier']}, HTTP {info['status']})")
            if info["bot_check"]:
                print("  Warning: page shows a bot check (captcha).")
            if info["login_wall"]:
                print(f"  Warning: login required ({info['login_wall']}).")
            if info["js_shell"]:
                print("  Note: page looks like a JavaScript shell (browser tier needed).")
            if info["method"]:
                print(f"  Extraction: {info['method']} ({info['total_on_page']} item(s) on page 1, 0 AI calls)")
                print(f"  Columns: {', '.join(info['columns'])}")
            elif info["needs_ai"]:
                print("  Extraction: no structured data or cached schema yet (would use 1 AI call).")
            return 0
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
    from .fetch import (
        BrowserFetcher,
        FetchError,
        HttpFetcher,
        looks_like_bot_check,
        looks_like_js_shell,
        robots_allows,
        validate_url,
    )
    from .links import page_links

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
    from . import updates

    for warning in updates.check().warnings:
        print(f"WARNING: {warning}", file=sys.stderr)


def _choose_provider() -> str:
    print("Which AI should IntelligentWebScraper (and JobFinder) use?")
    print("  1. Claude       (Claude CLI, your Claude subscription)")
    print("  2. ChatGPT      (Codex CLI, your ChatGPT subscription)")
    print("  3. Antigravity  (Antigravity CLI `agy`, your Google AI Pro / Antigravity pool)")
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
              "Choose one with: intelligent-web-scraper provider claude|chatgpt|antigravity")
        return 0 if args.setup else 1
    if name not in PROVIDERS:
        print(f"Unknown AI '{name}': choose one of {', '.join(PROVIDERS)}", file=sys.stderr)
        return 2
    store_provider(name)
    p = PROVIDERS[name]
    print(f"AI: {p['label']} (models: {p['fast']} for quick tasks, {p['strong']} for the rest).")
    return 0


def cmd_ask(args: argparse.Namespace) -> int:
    """One call to the chosen AI for other programs (JobFinder): the request on stdin, JSON on stdout."""
    from . import llm
    from .config import allowed_models

    base = get_settings()
    timeout = args.timeout if args.timeout is not None else base.llm_timeout_s
    settings = replace(base, llm_timeout_s=timeout)
    if args.model is not None:
        valid = allowed_models(settings.provider)
        if args.model not in valid:
            print(f"Error: invalid model '{args.model}'. Allowed: {', '.join(valid)}", file=sys.stderr)
            return 2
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
  scrape <url> [-n N | --dry-run] [...]
                                 scrape a URL, file, or folder (or preview page 1 with 0 AI calls)
  links <url> [-o FILE]          print every link on a page as JSON (HTTP first, browser fallback)
  login <url>                    open persistent browser window to sign in once
  session [status|clear] [--json]
                                 inspect or clear the saved persistent browser session
  config [list|get|set|reset] [key] [value]
                                 view, change, or reset settings overrides in settings.json
  schemas [list|inspect|clear] [key] [--all]
                                 inspect or remove cached site extraction schemas
  history [list|show] [job-id]   list recent scrape jobs or inspect a job log
  export <job-id> [--format csv|json|xlsx] [-o FILE]
                                 re-export items from a past scrape job without re-scraping
  provider [claude|chatgpt|antigravity]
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
        "-n", "--max-records", type=_records, default=None, metavar="N",
        help=f"How many records to collect (required unless --dry-run, 1-{MAX_RECORDS})",
    )
    scrape.add_argument(
        "--max-pages", type=_positive, default=None, metavar="P",
        help="Optional page limit (default: none). Scraping stops at whichever limit comes first",
    )
    scrape.add_argument(
        "--login-mode", choices=LOGIN_MODES, default="window",
        help="What to do on a login wall: window (open persistent browser to sign in) or fail (abort with 0 AI calls)",
    )
    scrape.add_argument("--format", choices=["csv", "json", "xlsx"], default="csv")
    scrape.add_argument("-o", "--output", help="Output file (default: intelligent-web-scraper-<id>.<ext>)")
    scrape.add_argument("--browser", action="store_true", help="Always use the headless browser")
    scrape.add_argument("--no-robots", action="store_true", help="Ignore robots.txt")
    scrape.add_argument("--regenerate", action="store_true", help="Ask the AI for a fresh schema")
    scrape.add_argument("--dry-run", action="store_true", help="Preview page 1 without saving or calling the AI")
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

    login = sub.add_parser("login", help="Open persistent browser window to sign in to a site once")
    login.add_argument("url", help="Login page or protected URL to open")
    login.set_defaults(func=cmd_login)

    sess = sub.add_parser("session", help="Inspect or clear the saved persistent browser session")
    sess.add_argument("action", nargs="?", default="status", choices=["status", "clear"], help="Action (default: status)")
    sess.add_argument("--json", action="store_true", help="Emit JSON output")
    sess.set_defaults(func=cmd_session)

    provider = sub.add_parser("provider", help="Choose the AI: claude, chatgpt or antigravity (asks when not given)")
    provider.add_argument("name", nargs="?", help="claude, chatgpt or antigravity")
    provider.add_argument("--show", action="store_true", help="Print the chosen one ('' if none)")
    provider.add_argument("--setup", action="store_true", help=argparse.SUPPRESS)   # installers
    provider.set_defaults(func=cmd_provider)

    ask = sub.add_parser("ask", help="One call to the chosen AI: request on stdin, JSON reply on stdout")
    ask.add_argument("--model", default=None, help="fast, strong (default) or a model name")
    ask.add_argument("--system", default=None, help="System prompt (one line)")
    ask.add_argument("--timeout", type=_positive, default=None, help="Seconds")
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
    if args.command == "scrape" and not args.dry_run and args.max_records is None:
        parser.error("the following arguments are required: -n/--max-records (unless --dry-run is used)")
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
    skip_update_warn = {
        cmd_doctor, cmd_ask, cmd_provider, cmd_update, cmd_version, cmd_completion,
        cmd_config, cmd_schemas, cmd_history, cmd_export, cmd_session,
    }
    if args.func not in skip_update_warn:   # doctor/version report it themselves; ask/completion are for scripts
        warn_if_outdated()
    try:
        return int(args.func(args) or 0)
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
