"""Command line: serve the UI, scrape from the terminal, check the install."""
from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import threading
import webbrowser
from dataclasses import replace
from pathlib import Path

from . import __version__
from .collect import FIELD_MATCH_MODES, MAX_RECORDS
from .config import PROVIDERS, data_dir, gemini_key, get_settings, store_gemini_key, store_provider, stored_provider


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
    from .export import EXPORTERS  # noqa: PLC0415
    from .errors import UserError  # noqa: PLC0415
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
    print(f"{job['item_count']} items -> {out}")
    return 0


def cmd_links(args: argparse.Namespace) -> int:
    """Every link of a page, as JSON: what other programs need to find their way around a website
    (e.g. JobFinder looking for a job board's listing pages). Plain HTTP first; the browser when the
    page is blocked, rendered by JavaScript, or shows no links without it."""
    import json  # noqa: PLC0415

    from .fetch import (  # noqa: PLC0415
        BrowserFetcher, FetchError, HttpFetcher, looks_like_bot_check, looks_like_js_shell, robots_allows, validate_url,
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


EXAMPLES = """\
examples:
  intelligent-web-scraper                                  open the localhost Web UI (http://127.0.0.1:8765)
  intelligent-web-scraper --port 9000 --no-browser         start the Web UI on port 9000 without opening a tab
  intelligent-web-scraper scrape URL -n 100 --fields title,salary,url --exclude logo
  intelligent-web-scraper links URL                        print all links on a page as JSON
  intelligent-web-scraper provider                         choose Claude, ChatGPT or Gemini
  intelligent-web-scraper doctor                           check AI, Chromium, and version status
"""


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="intelligent-web-scraper",
        description="Local web scraper for job offers, deals, and structured tables. "
                    "Running with no subcommand opens the localhost Web UI.",
        epilog=EXAMPLES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action="version", version=f"intelligent-web-scraper {__version__}",
                        help="show program version and exit")
    sub = parser.add_subparsers(dest="command", title="subcommands")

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
             "LLM checks only unmatched names (and skips schema LLM call when cached columns already match). "
             "exact: exact column names only, no LLM call",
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
    return parser


def main(argv: list[str] | None = None) -> int:
    _utf8_console()
    parser = build_parser()
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    # Bare `intelligent-web-scraper --port 9000 --no-browser` defaults to `serve` seamlessly
    if raw_argv and raw_argv[0] in ("--port", "--no-browser") or (raw_argv and raw_argv[0].startswith("--port=")):
        raw_argv = ["serve", *raw_argv]
    args = parser.parse_args(raw_argv)
    if not getattr(args, "func", None):
        args = parser.parse_args(["serve", *raw_argv])
    if args.func not in (cmd_doctor, cmd_ask, cmd_provider):   # doctor reports it itself; ask is for programs
        warn_if_outdated()
    try:
        return int(args.func(args) or 0)
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
