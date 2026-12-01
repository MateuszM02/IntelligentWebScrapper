"""Paths and settings. Everything user-specific lives in the OS app-data folder."""
from __future__ import annotations

import json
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


# The AIs IntelligentWebScraper can use, and each one's fast and strong model. Claude and ChatGPT run
# through their CLIs (the user's subscription login), Gemini through its API (a free AI Studio key).
PROVIDERS = {
    "claude": {"label": "Claude", "fast": "haiku", "strong": "sonnet"},
    "chatgpt": {"label": "ChatGPT", "fast": "gpt-6-luna", "strong": "gpt-6.2-sol"},
    "gemini": {"label": "Gemini", "fast": "gemini-flash-latest", "strong": "gemini-pro-latest"},
}
TIERS = ("fast", "strong")


def resolve_model(model: str, provider: str) -> str:
    """"fast" / "strong", or any provider's model of that tier (e.g. "haiku"), -> this provider's model.
    Any other name is used as it is."""
    for tier in TIERS:
        if model == tier or model in (p[tier] for p in PROVIDERS.values()):
            return PROVIDERS[provider][tier]
    return model


def _settings_file() -> Path:
    return data_dir() / "settings.json"


def stored_provider() -> str:
    """The AI chosen when installing (`intelligent-web-scraper provider`), or "" when none was."""
    try:
        name = json.loads(_settings_file().read_text(encoding="utf-8")).get("provider", "")
    except (OSError, ValueError, AttributeError):
        return ""
    return name if name in PROVIDERS else ""


def store_provider(name: str) -> None:
    _settings_file().write_text(json.dumps({"provider": name}), encoding="utf-8")


def _key_file() -> Path:
    return data_dir() / ".env"


def gemini_key() -> str:
    """GEMINI_API_KEY (or GOOGLE_API_KEY) from the environment, else from the data folder's .env."""
    key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
    if key:
        return key
    try:
        lines = _key_file().read_text(encoding="utf-8").splitlines()
    except OSError:
        return ""
    return next((line.split("=", 1)[1].strip() for line in lines if line.startswith("GEMINI_API_KEY=")), "")


def store_gemini_key(key: str) -> None:
    path = _key_file()
    path.write_text(f"GEMINI_API_KEY={key}\n", encoding="utf-8")
    path.chmod(0o600)


@dataclass(frozen=True)
class Settings:
    # The AI that writes extraction schemas: a key of PROVIDERS ("" = not chosen yet), and its model
    # ("fast", "strong" or a model name).
    provider: str = ""
    model: str = "strong"
    claude_bin: str = "claude"
    codex_bin: str = "codex"
    llm_timeout_s: int = 300
    # Politeness defaults.
    delay_s: float = 1.5
    http_timeout_s: float = 30.0
    # Pause between scroll / "show more" rounds in the browser (slow sites need more).
    scroll_pause_ms: int = 1200
    user_agent: str = DEFAULT_UA
    # How much trimmed HTML is sent to the AI (characters).
    sample_chars: int = 60_000


def get_settings() -> Settings:
    """Read settings from the environment at call time (so tests can override them)."""
    env = os.environ.get
    return Settings(
        provider=env("INTELLIGENT_WEB_SCRAPER_PROVIDER") or stored_provider(),
        model=env("INTELLIGENT_WEB_SCRAPER_MODEL", "strong"),
        claude_bin=env("INTELLIGENT_WEB_SCRAPER_CLAUDE_BIN", "claude"),
        codex_bin=env("INTELLIGENT_WEB_SCRAPER_CODEX_BIN", "codex"),
        llm_timeout_s=int(env("INTELLIGENT_WEB_SCRAPER_LLM_TIMEOUT", "300")),
        delay_s=float(env("INTELLIGENT_WEB_SCRAPER_DELAY", "1.5")),
        scroll_pause_ms=int(env("INTELLIGENT_WEB_SCRAPER_SCROLL_PAUSE_MS", "1200")),
        user_agent=env("INTELLIGENT_WEB_SCRAPER_UA", DEFAULT_UA),
    )
