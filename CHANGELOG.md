# Changelog

## 0.26.0
- Added `update` (`--dry-run`, `--force`) and `version` (`--offline`, `--json`) CLI commands with install-folder and GitHub mismatch checks plus delta release notes.
- Added unified `help` command and aligned usage output while keeping `--version` and per-command `-h` flags.
- Added `config` (`list`, `get`, `set`, `reset`), `schemas` (`list`, `inspect`, `clear`), `history` (`list`, `show`), `export`, and `completion` (`zsh`, `bash`, `pwsh`) CLI commands.
- Added zsh, bash, and PowerShell tab autocompletion wired into `install.sh` / `install.ps1` and removed cleanly by `uninstall.sh` / `uninstall.ps1`.

## 0.25.0
- Cleared stale `field_cache` entries before schema regeneration, preserved working cached schemas when AI is offline, and validated preset limits and names with slashes.
