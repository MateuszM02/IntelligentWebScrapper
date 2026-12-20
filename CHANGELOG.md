# Changelog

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
