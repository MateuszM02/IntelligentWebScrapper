# Changelog

## 0.42.0
- Fixed `BrowserFetcher.__init__` to release `_PROFILE_LOCK` and close `self._loop` on any `BaseException` during crawler setup or startup.
- Re-raised `JobCancelled` before `except (UserError, ...)` in `Pipeline._scrape_local` so cancelling a directory scrape stops cleanly as `cancelled`.
- Minor polish: neutralized leading `\t`/`\r` formula triggers before whitespace replacement in UI `#copy-tsv`, excluded `POSITIONAL_ONLY` `cancel_event` in `server._run_job`, corrected `0.40.0` LOC note (`561` -> `265`), and added focused regression tests.

## 0.41.0
- Fixed verifier findings: inspected `runner.run` signature before passing `cancel_event` (no broad `TypeError` retry), stopped `--login-mode fail` from escalating HTTP login walls to headless Chromium when no saved session exists, and serialized persistent browser profile access with `_PROFILE_LOCK`.
- Made `cancel_queued_job` and `delete_finished_job` atomic in SQLite, popped `active_cancels` on submit errors, guarded `find_spec("crawl4ai")` against `ValueError`, added `math.isfinite` in `config._parse_float`, hardened `Retry-After` (`isascii()`) and closed retry streams before sleeping, added copy-only auth checks to `GATE_DONE_JS`, propagated `cancel_event` into local file loops, neutralized formulas in UI `#copy-tsv` (plus `×` button CSS & active-job cleanup), stripped `\r` in `export.to_tsv`, fixed `filter_and_order` falsy values (`0`/`False`), made `scrape --dry-run` work without `-n`, caught preview/login errors, updated `USAGE_HELP`, and re-exported `can_open_window` in `fetch.py`.

## 0.40.0
- Split `updates.py` into `updates.py` + `updates_apply.py` and extracted auth/session helpers to `auth.py` (dropping `updates.py` from 561 to 265 LOC and `max_cc` from 26 to 25).
- Table-driven `config.validate_settings_updates()` via `_validate_numeric_bounds()`, updated all 3 shell completions (`zsh`, `bash`, `pwsh`) for `login`, `session`, `--login-mode`, `--dry-run`, and `accept_language`, and updated `README.md`.

## 0.39.0
- Added job cancellation (`POST /api/jobs/{id}/cancel`, `cancel_event`, UI Stop button) and atomic history deletion (`DELETE /api/jobs/{id}`, 409 when running).
- Added bounded transient retry/backoff on HTTP 502/503/504 honoring `Retry-After` (capped at 30 s) while keeping HTTP 429 polite.
- Added configurable `accept_language`, filtered/column-ordered export (`?q=&cols=`) + UI Copy TSV, and zero-LLM page-1 dry-run preview (`POST /api/preview`, `scrape --dry-run`).

## 0.38.0
- Added zero-LLM login-wall detection (`looks_like_login_wall` checking HTTP 401, auth redirects, short-page password forms, and EN/PL sign-in copy with false-positive guard).
- Added `login_mode` enum (`window` | `fail`), automatic persistent browser profile reuse, `login <url>` & `session [status|clear]` CLI commands, `GET/DELETE /api/session`, and UI controls.

## 0.37.0
- Fixed `FetchError` `TypeError` when passing `browser_may_help=False` on non-HTML or >25 MB HTTP responses.
- Changed `POST /api/upload` cleanup to `except BaseException:`, streamed archive downloads capped at `MAX_ARCHIVE_BYTES`, hardened `get_settings()` against bool/non-string corrupt JSON and `save_preset()` against falsy non-lists, added UI `renderKey` content fingerprint, sped up `llm.extract_json_*`, checked `importlib.util.find_spec("crawl4ai")` before importing, and added guard tests.

## 0.36.0
- Fixed verifier findings: reject non-string preset names cleanly in `POST /api/presets`, check raw URL input for control characters in the Web UI, strip whitespace before `javascript:` check in `pagination._has_load_more_doc`, add backslash and decompressed-size caps to `updates._safe_extract_zip`, and wire `_BadFetcher` assertions in `tests/test_bugfixes.py`.

## 0.35.0
- Extracted `PROGRESSIVE_JS` to `static/progressive.js` and admin CLI handlers to `cli_commands.py` (dropping both `fetch.py` and `cli.py` below 500 LOC with full re-exports).
- Removed `build_parser()` disk side effect (`--timeout` defaults to `None`, resolved inside `cmd_ask`).
- Decomposed `updates._update_from_git()` into smaller helpers, cleaned all `ruff` findings across `src/` and `tests/`, documented `INTELLIGENT_WEB_SCRAPER_UA`, updated `.gitignore`, removed stale `.loop-state-iws.md` and `UX_PROPOSALS.md`, and expanded unit test coverage.

## 0.34.0
- Short-circuited `looks_like_bot_check()` on regex before DOM parsing, parsed HTML once in `looks_unfinished()`, switched `llm.extract_json_*` to zero-copy `raw_decode(text, start)`, precomputed `unquote` in `links.learn_link_pattern()`, and fixed per-round `usedPager` tracking in `progressive.js`.

## 0.33.0
- Routed `llm.match_fields()` to the `fast` tier, added locked TTL caches for `/api/health` LLM and browser checks, added 12 h disk cache for automatic update checks, skipped update warnings on read-only CLI commands, and avoided idle UI polling / unchanged table rebuilds.

## 0.32.0
- Fixed Python 3.10/3.11 f-string syntax errors (`cli.py`, `tests/fake_show_more_sites.py`) and wired `agy_bin` in `config.get_settings()`.
- Changed model selection to a validated enum (`<select>` in Web UI, `allowed_models()` in config/CLI) and enforced strict text/numeric validation across settings, jobs, presets, and uploads without crashing the web app.
- Hardened security & robustness: Zip Slip / symlink guard in `updates.py`, same-host & case-insensitive scheme check in `pagination.py`, CSV/XLSX formula header & nested value handling, empty/malformed HTML guard in `schema.py`, SQLite WAL + `busy_timeout`, `Crawl-delay` cap (60 s), error usage persistence & safe fetcher close, API key stripping for Claude/Codex, streamed HTTP/local file size caps, HTTP security headers, and cross-OS installer/completion fixes.

## 0.31.0
- Updated default `antigravity` models to Gemini 4 (`fast`: `gemini-4-hydrogen-low`, `strong`: `gemini-4-neon-high`) and auto-upgraded legacy Gemini <= gen-3 model names in `resolve_model()`.

## 0.30.0
- Fixed `agy` CLI invocation in `llm._antigravity` by removing unsupported `--mode default` / `"agentMode": "default"` so Antigravity requests succeed cleanly with `"toolPermission": "strict"`.

## 0.29.0
- Added `antigravity` AI provider using the official Antigravity CLI (`agy login`, `agy --input-format stream-json --output-format stream-json`) so Google AI Pro users draw from their Antigravity quota pool.
- Removed the free-tier Gemini API key (`gemini` / `GEMINI_API_KEY`) provider option across installers, CLI, settings, web UI, completions, and tests.
- Added Antigravity CLI (`agy`) cleanup support to `uninstall.sh` and `uninstall.ps1`.

## 0.26.0
- Added `update` (`--dry-run`, `--force`) and `version` (`--offline`, `--json`) CLI commands with install-folder and GitHub mismatch checks plus delta release notes.
- Added unified `help` command and aligned usage output while keeping `--version` and per-command `-h` flags.
- Added `config` (`list`, `get`, `set`, `reset`), `schemas` (`list`, `inspect`, `clear`), `history` (`list`, `show`), `export`, and `completion` (`zsh`, `bash`, `pwsh`) CLI commands.
- Added zsh, bash, and PowerShell tab autocompletion wired into `install.sh` / `install.ps1` and removed cleanly by `uninstall.sh` / `uninstall.ps1`.

## 0.25.0
- Cleared stale `field_cache` entries before schema regeneration, preserved working cached schemas when AI is offline, and validated preset limits and names with slashes.
