"""Paths and settings. Everything user-specific lives in the OS app-data folder."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from platformdirs import user_data_dir

APP_NAME = "intelligent-web-scraper"

DEFAULT_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0 Safari/537.36 IntelligentWebScraper/0.1 (personal use)"
)


def data_dir() -> Path:
    """Folder for the database and exports. Override with INTELLIGENT_WEB_SCRAPER_HOME."""
    override = os.environ.get("INTELLIGENT_WEB_SCRAPER_HOME")
    path = Path(override) if override else Path(user_data_dir(APP_NAME, appauthor=False))
    path.mkdir(parents=True, exist_ok=True)
    return path


def db_path() -> Path:
    return data_dir() / "intelligent_web_scraper.sqlite3"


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
    # Pause between scroll / "show more" rounds in the browser (slow sites need more).
    scroll_pause_ms: int = 1200
    user_agent: str = DEFAULT_UA
    # How much trimmed HTML is sent to Claude (characters).
    sample_chars: int = 60_000


def get_settings() -> Settings:
    """Read settings from the environment at call time (so tests can override them)."""
    env = os.environ.get
    return Settings(
        claude_bin=env("INTELLIGENT_WEB_SCRAPER_CLAUDE_BIN", "claude"),
        claude_model=env("INTELLIGENT_WEB_SCRAPER_MODEL", "sonnet"),
        claude_timeout_s=int(env("INTELLIGENT_WEB_SCRAPER_CLAUDE_TIMEOUT", "300")),
        delay_s=float(env("INTELLIGENT_WEB_SCRAPER_DELAY", "1.5")),
        scroll_pause_ms=int(env("INTELLIGENT_WEB_SCRAPER_SCROLL_PAUSE_MS", "1200")),
        user_agent=env("INTELLIGENT_WEB_SCRAPER_UA", DEFAULT_UA),
    )
