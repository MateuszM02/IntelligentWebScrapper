"""Paths and settings. Everything user-specific lives in the OS app-data folder."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from platformdirs import user_data_dir

APP_NAME = "mm-scraper"

DEFAULT_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0 Safari/537.36 MM-Scraper/0.1 (personal use)"
)


def data_dir() -> Path:
    """Folder for the database and exports. Override with MM_SCRAPER_HOME."""
    override = os.environ.get("MM_SCRAPER_HOME")
    path = Path(override) if override else Path(user_data_dir(APP_NAME, appauthor=False))
    path.mkdir(parents=True, exist_ok=True)
    return path


def db_path() -> Path:
    return data_dir() / "mm_scraper.sqlite3"


def uploads_dir() -> Path:
    """Where files chosen in the web UI are stored (cleaned up after a week)."""
    path = data_dir() / "uploads"
    path.mkdir(parents=True, exist_ok=True)
    return path


@dataclass(frozen=True)
class Settings:
    # Claude CLI used to write extraction schemas (uses the user's subscription login).
    claude_bin: str = "claude"
    claude_model: str = "sonnet"
    claude_timeout_s: int = 300
    # Politeness defaults.
    delay_s: float = 1.5
    http_timeout_s: float = 30.0
    max_pages_default: int = 5
    max_pages_cap: int = 100
    # When a site has no pages ("show more" button / infinite scroll) and the user set no
    # record limit, stop after this many records.
    progressive_records: int = 200
    # True when MM_SCRAPER_PROGRESSIVE_RECORDS is set: then that number is never raised for big --max-pages.
    progressive_records_explicit: bool = False
    # Pause between scroll / "show more" rounds in the browser (slow sites need more).
    scroll_pause_ms: int = 1200
    user_agent: str = DEFAULT_UA
    # How much trimmed HTML is sent to Claude (characters).
    sample_chars: int = 60_000


def get_settings() -> Settings:
    """Read settings from the environment at call time (so tests can override them)."""
    env = os.environ.get
    return Settings(
        claude_bin=env("MM_SCRAPER_CLAUDE_BIN", "claude"),
        claude_model=env("MM_SCRAPER_MODEL", "sonnet"),
        claude_timeout_s=int(env("MM_SCRAPER_CLAUDE_TIMEOUT", "300")),
        delay_s=float(env("MM_SCRAPER_DELAY", "1.5")),
        progressive_records=int(env("MM_SCRAPER_PROGRESSIVE_RECORDS", "200")),
        progressive_records_explicit="MM_SCRAPER_PROGRESSIVE_RECORDS" in os.environ,
        scroll_pause_ms=int(env("MM_SCRAPER_SCROLL_PAUSE_MS", "1200")),
        user_agent=env("MM_SCRAPER_UA", DEFAULT_UA),
    )
