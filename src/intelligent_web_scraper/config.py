"""Paths and settings. Everything user-specific lives in the OS app-data folder."""
from __future__ import annotations

import json
import os
import re
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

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


# The AIs IntelligentWebScraper can use, and each one's fast and strong model. Each runs through its CLI
# (the user's subscription or Google AI Pro / Antigravity account pool).
PROVIDERS = {
    "claude": {"label": "Claude", "fast": "haiku", "strong": "sonnet"},
    "chatgpt": {"label": "ChatGPT", "fast": "gpt-6-luna", "strong": "gpt-6.2-sol"},
    "antigravity": {"label": "Antigravity", "fast": "gemini-4-hydrogen-low", "strong": "gemini-4-neon-high"},
}
TIERS = ("fast", "strong")
_LEGACY_GEMINI_TIERS = {
    "gemini-flash-latest": "fast",
    "gemini-pro-latest": "strong",
}
_LEGACY_GEN_RE = re.compile(r"^gemini-(?:[123](?:[.-]|$))")


def resolve_model(model: str, provider: str) -> str:
    """"fast" / "strong", or any provider's model of that tier (e.g. "haiku"), -> this provider's model.
    Legacy Gemini <= gen 3 names are also upgraded to the active provider's tier; any other name is kept."""
    for tier in TIERS:
        if model == tier or model in (p[tier] for p in PROVIDERS.values()):
            return PROVIDERS[provider][tier]
    low = model.strip().lower()
    if low in _LEGACY_GEMINI_TIERS:
        return PROVIDERS[provider][_LEGACY_GEMINI_TIERS[low]]
    if _LEGACY_GEN_RE.match(low):
        tier = "strong" if "pro" in low else "fast"
        return PROVIDERS[provider][tier]
    return model


def _settings_file() -> Path:
    return data_dir() / "settings.json"


def _atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}_", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(payload)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def load_stored_settings() -> dict[str, Any]:
    """Read raw user-saved settings from settings.json (or {} when missing/corrupt)."""
    try:
        data = json.loads(_settings_file().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def stored_provider() -> str:
    """The AI chosen when installing (`intelligent-web-scraper provider`), or "" when none was."""
    name = load_stored_settings().get("provider", "")
    return name if isinstance(name, str) and name in PROVIDERS else ""


def store_provider(name: str) -> None:
    data = load_stored_settings()
    data["provider"] = name
    _atomic_write_json(_settings_file(), data)


@dataclass(frozen=True)
class Settings:
    # The AI that writes extraction schemas: a key of PROVIDERS ("" = not chosen yet), and its model
    # ("fast", "strong" or a model name).
    provider: str = ""
    model: str = "strong"
    claude_bin: str = "claude"
    codex_bin: str = "codex"
    agy_bin: str = "agy"
    llm_timeout_s: int = 300
    # Politeness defaults.
    delay_s: float = 1.5
    http_timeout_s: float = 30.0
    # Pause between scroll / "show more" rounds in the browser (slow sites need more).
    scroll_pause_ms: int = 1200
    user_agent: str = DEFAULT_UA
    accept_language: str = "en,pl;q=0.8"
    # How much trimmed HTML is sent to the AI (characters).
    sample_chars: int = 60_000


ENV_MAP = {
    "provider": "INTELLIGENT_WEB_SCRAPER_PROVIDER",
    "model": "INTELLIGENT_WEB_SCRAPER_MODEL",
    "claude_bin": "INTELLIGENT_WEB_SCRAPER_CLAUDE_BIN",
    "codex_bin": "INTELLIGENT_WEB_SCRAPER_CODEX_BIN",
    "agy_bin": "INTELLIGENT_WEB_SCRAPER_AGY_BIN",
    "llm_timeout_s": "INTELLIGENT_WEB_SCRAPER_LLM_TIMEOUT",
    "delay_s": "INTELLIGENT_WEB_SCRAPER_DELAY",
    "http_timeout_s": "INTELLIGENT_WEB_SCRAPER_HTTP_TIMEOUT",
    "scroll_pause_ms": "INTELLIGENT_WEB_SCRAPER_SCROLL_PAUSE_MS",
    "user_agent": "INTELLIGENT_WEB_SCRAPER_UA",
    "accept_language": "INTELLIGENT_WEB_SCRAPER_ACCEPT_LANGUAGE",
    "sample_chars": "INTELLIGENT_WEB_SCRAPER_SAMPLE_CHARS",
}


def allowed_models(provider: str = "") -> tuple[str, ...]:
    """Allowed model tier/name enum values for a provider (or all providers if unset)."""
    if provider in PROVIDERS:
        return tuple(dict.fromkeys(("strong", "fast", PROVIDERS[provider]["strong"], PROVIDERS[provider]["fast"])))
    return tuple(dict.fromkeys((
        "strong",
        "fast",
        *(p[t] for p in PROVIDERS.values() for t in ("strong", "fast")),
    )))


def _has_control_chars(value: str) -> bool:
    return any(ord(c) < 32 or ord(c) == 127 for c in value)


def _validate_text(
    name: str,
    val: Any,
    *,
    max_len: int,
    allow_empty: bool = False,
    forbid_shell: bool = False,
) -> tuple[str, str | None]:
    if not isinstance(val, str):
        return "", f"{name} must be a string"
    if _has_control_chars(val):
        return "", f"{name} must not contain control characters"
    cleaned = val.strip()
    if not allow_empty and not cleaned:
        return "", f"{name} must be a non-empty string"
    if len(cleaned) > max_len:
        return "", f"{name} must be at most {max_len} characters"
    if forbid_shell and any(c in ";&|`$<>" for c in cleaned):
        return "", f"{name} contains forbidden shell characters"
    return cleaned, None


def validate_settings_updates(updates: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Validate and coerce settings values for settings.json. Returns (cleaned, errors)."""
    if not isinstance(updates, dict):
        return {}, ["settings payload must be a JSON object"]
    cleaned: dict[str, Any] = {}
    errors: list[str] = []

    unknown = sorted(set(updates) - set(ENV_MAP))
    if unknown:
        errors.append(f"unknown setting(s): {', '.join(unknown)}")

    if "provider" in updates:
        val = updates["provider"]
        if not isinstance(val, str) or (val.strip() and val.strip() not in PROVIDERS):
            errors.append(f"provider must be one of {', '.join(PROVIDERS)} or empty")
        else:
            cleaned["provider"] = val.strip()

    if "model" in updates:
        raw_model = updates["model"]
        effective_provider = cleaned.get("provider") if "provider" in cleaned else stored_provider()
        allowed = allowed_models(effective_provider)
        val_clean, err = _validate_text("model", raw_model, max_len=100)
        if err:
            errors.append(err)
        elif val_clean not in allowed:
            errors.append(f"model must be one of: {', '.join(allowed)}")
        else:
            cleaned["model"] = val_clean

    for bin_key in ("claude_bin", "codex_bin", "agy_bin"):
        if bin_key in updates:
            val_clean, err = _validate_text(bin_key, updates[bin_key], max_len=260, forbid_shell=True)
            if err:
                errors.append(err)
            else:
                cleaned[bin_key] = val_clean

    if "user_agent" in updates:
        val_clean, err = _validate_text("user_agent", updates["user_agent"], max_len=500)
        if err:
            errors.append(err)
        else:
            cleaned["user_agent"] = val_clean

    if "accept_language" in updates:
        val_clean, err = _validate_text("accept_language", updates["accept_language"], max_len=120)
        if err:
            errors.append(err)
        else:
            cleaned["accept_language"] = val_clean

    int_bounds = {
        "llm_timeout_s": (5, 3600),
        "scroll_pause_ms": (0, 30_000),
        "sample_chars": (1000, 250_000),
    }
    for key, (lo, hi) in int_bounds.items():
        if key in updates:
            raw = updates[key]
            if isinstance(raw, bool) or not isinstance(raw, int) or not (lo <= raw <= hi):
                errors.append(f"{key} must be an integer between {lo} and {hi}")
            else:
                cleaned[key] = raw

    float_bounds = {
        "delay_s": (0.0, 60.0),
        "http_timeout_s": (1.0, 300.0),
    }
    for key, (lo, hi) in float_bounds.items():
        if key in updates:
            raw = updates[key]
            if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not (lo <= float(raw) <= hi):
                errors.append(f"{key} must be a number between {lo:g} and {hi:g}")
            else:
                cleaned[key] = round(float(raw), 3)

    return cleaned, errors


def save_settings(updates: dict[str, Any]) -> list[str]:
    """Validate and atomically save settings to settings.json."""
    cleaned, errors = validate_settings_updates(updates)
    if errors:
        return errors

    data = load_stored_settings()
    data.update(cleaned)
    _atomic_write_json(_settings_file(), data)
    return []


def settings_payload() -> dict[str, Any]:
    """Full settings state for the localhost UI (never exposes secrets)."""
    effective = asdict(get_settings())
    saved = load_stored_settings()
    env_overrides = {
        key: env_name
        for key, env_name in ENV_MAP.items()
        if os.environ.get(env_name) not in (None, "")
    }
    return {
        "values": effective,
        "saved": {k: saved[k] for k in ENV_MAP if k in saved},
        "env_overrides": env_overrides,
        "providers": PROVIDERS,
        "allowed_models": {p: list(allowed_models(p)) for p in ("", *PROVIDERS)},
        "data_dir": str(data_dir()),
    }


def _presets_file() -> Path:
    return data_dir() / "presets.json"


def load_presets() -> dict[str, dict[str, Any]]:
    try:
        data = json.loads(_presets_file().read_text(encoding="utf-8"))
        return {k: v for k, v in data.items() if isinstance(k, str) and isinstance(v, dict)} if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_preset(name: str, preset: dict[str, Any]) -> list[str]:
    clean_name, name_err = _validate_text("preset name", name, max_len=80)
    if name_err:
        return [name_err]
    if not isinstance(preset, dict):
        return ["preset must be an object"]
    raw_url = preset.get("url")
    if raw_url is None:
        clean_url = ""
    else:
        clean_url, url_err = _validate_text("url", raw_url, max_len=2000, allow_empty=True)
        if url_err:
            return [url_err]
    raw_fields = preset.get("fields")
    raw_exclude = preset.get("exclude")
    fields = [] if raw_fields is None else raw_fields
    exclude = [] if raw_exclude is None else raw_exclude
    clean_fields: list[str] = []
    clean_exclude: list[str] = []
    for label, items, target in (("fields", fields, clean_fields), ("exclude", exclude, clean_exclude)):
        if not isinstance(items, list):
            return [f"{label} must be a list of strings"]
        if len(items) > 50:
            return [f"{label} may contain at most 50 entries"]
        for item in items:
            cleaned_item, item_err = _validate_text("field name", item, max_len=100)
            if item_err:
                return [item_err]
            target.append(cleaned_item)
    field_match = preset.get("field_match", "llm")
    if field_match not in ("llm", "exact"):
        return ["field_match must be 'llm' or 'exact'"]
    login_mode = preset.get("login_mode", "window")
    if login_mode not in ("window", "fail"):
        return ["login_mode must be 'window' or 'fail'"]

    raw_records = preset.get("max_records", 100)
    if raw_records is None:
        raw_records = 100
    if isinstance(raw_records, bool) or not isinstance(raw_records, int) or not (1 <= raw_records <= 10_000):
        return ["max_records must be an integer between 1 and 10000"]

    raw_pages = preset.get("max_pages")
    if raw_pages is not None and (isinstance(raw_pages, bool) or not isinstance(raw_pages, int) or not (1 <= raw_pages <= 1000)):
        return ["max_pages must be an integer between 1 and 1000"]

    presets = load_presets()
    presets[clean_name] = {
        "url": clean_url,
        "max_records": raw_records,
        "max_pages": raw_pages,
        "fields": clean_fields,
        "exclude": clean_exclude,
        "field_match": field_match,
        "login_mode": login_mode,
        "respect_robots": bool(preset.get("respect_robots", True)),
        "force_browser": bool(preset.get("force_browser", False)),
    }
    _atomic_write_json(_presets_file(), presets)
    return []


def delete_preset(name: str) -> bool:
    presets = load_presets()
    if name not in presets:
        return False
    del presets[name]
    _atomic_write_json(_presets_file(), presets)
    return True


def _parse_int(raw: Any, default: int, minimum: int = 1) -> int:
    if isinstance(raw, bool):
        return default
    try:
        val = int(raw)
        return val if val >= minimum else default
    except (TypeError, ValueError):
        return default


def _parse_float(raw: Any, default: float, minimum: float = 0.0) -> float:
    if isinstance(raw, bool):
        return default
    try:
        val = float(raw)
        return val if val >= minimum else default
    except (TypeError, ValueError):
        return default


def _parse_str(env_val: str | None, saved_val: Any, default: str) -> str:
    if isinstance(env_val, str) and env_val.strip():
        return env_val.strip()
    if isinstance(saved_val, str) and saved_val.strip():
        return saved_val.strip()
    return default


def _pick_num(env_val: str | None, saved_val: Any) -> Any:
    return env_val if env_val not in (None, "") else saved_val


def get_settings() -> Settings:
    """Read settings: explicit environment variables override saved settings.json, which overrides defaults."""
    env = os.environ.get
    saved = load_stored_settings()
    provider_raw = _parse_str(env("INTELLIGENT_WEB_SCRAPER_PROVIDER"), saved.get("provider"), "")
    provider = provider_raw if provider_raw in PROVIDERS else ""
    return Settings(
        provider=provider,
        model=_parse_str(env("INTELLIGENT_WEB_SCRAPER_MODEL"), saved.get("model"), "strong"),
        claude_bin=_parse_str(env("INTELLIGENT_WEB_SCRAPER_CLAUDE_BIN"), saved.get("claude_bin"), "claude"),
        codex_bin=_parse_str(env("INTELLIGENT_WEB_SCRAPER_CODEX_BIN"), saved.get("codex_bin"), "codex"),
        agy_bin=_parse_str(env("INTELLIGENT_WEB_SCRAPER_AGY_BIN"), saved.get("agy_bin"), "agy"),
        llm_timeout_s=_parse_int(_pick_num(env("INTELLIGENT_WEB_SCRAPER_LLM_TIMEOUT"), saved.get("llm_timeout_s")), 300, minimum=1),
        delay_s=_parse_float(_pick_num(env("INTELLIGENT_WEB_SCRAPER_DELAY"), saved.get("delay_s")), 1.5, minimum=0.0),
        http_timeout_s=_parse_float(_pick_num(env("INTELLIGENT_WEB_SCRAPER_HTTP_TIMEOUT"), saved.get("http_timeout_s")), 30.0, minimum=1.0),
        scroll_pause_ms=_parse_int(_pick_num(env("INTELLIGENT_WEB_SCRAPER_SCROLL_PAUSE_MS"), saved.get("scroll_pause_ms")), 1200, minimum=0),
        user_agent=_parse_str(env("INTELLIGENT_WEB_SCRAPER_UA"), saved.get("user_agent"), DEFAULT_UA),
        accept_language=_parse_str(env("INTELLIGENT_WEB_SCRAPER_ACCEPT_LANGUAGE"), saved.get("accept_language"), "en,pl;q=0.8"),
        sample_chars=_parse_int(_pick_num(env("INTELLIGENT_WEB_SCRAPER_SAMPLE_CHARS"), saved.get("sample_chars")), 60_000, minimum=1000),
    )
