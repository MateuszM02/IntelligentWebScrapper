"""Zero-LLM login-wall detection and persistent browser session helpers."""
from __future__ import annotations

import os
import re
import shutil
import sys
from pathlib import Path
from urllib.parse import urlparse

from .config import data_dir

_LOGIN_PATH_RE = re.compile(
    r"/(?:log-?in|sign-?in|auth|sso|oauth|account/login|zaloguj|logowanie)(?:/|$|[?#])",
    re.IGNORECASE,
)
_LOGIN_HOST_RE = re.compile(r"^(?:login|signin|auth|accounts|sso)\.", re.IGNORECASE)
_PASSWORD_INPUT_RE = re.compile(
    r"<input\b[^>]*(?:type\s*=\s*[\"']?password\b|autocomplete\s*=\s*[\"']?current-password\b)",
    re.IGNORECASE,
)
_LOGIN_COPY_RE = re.compile(
    r"(?:sign in to (?:continue|view|access)|log in to (?:continue|view|access)|"
    r"please (?:sign|log) in|authentication required|zaloguj się(?:,\s*aby|\s+aby)|"
    r"wymaga(?:ne)? logowani)",
    re.IGNORECASE,
)
GATE_DONE_JS = """() => {
  if (!document.body) return false;
  const botEl = document.querySelector(
    'script[src*="challenges.cloudflare.com"], iframe[src*="challenges.cloudflare.com"], [id^="cf-chl"], '
    + 'iframe[src*="captcha-delivery.com"], [class*="captcha"], .cf-turnstile'
  );
  const textLen = (document.body.innerText || '').length;
  if (botEl && textLen <= 800) return false;
  const onLoginPath = /\\/(?:log-?in|sign-?in|auth|sso|oauth|account\\/login|zaloguj|logowanie)(?:\\/|$|[?#])/i.test(location.pathname);
  const onLoginHost = /^(?:login|signin|auth|accounts|sso)\\./i.test(location.hostname);
  const hasPassword = !!document.querySelector('input[type="password"], input[autocomplete="current-password"]');
  if ((onLoginPath || onLoginHost) && textLen <= 2500) return false;
  if (hasPassword && textLen <= 2500) return false;
  const bodyText = document.body.innerText || '';
  if (textLen <= 1200 && /(?:sign in to (?:continue|view|access)|log in to (?:continue|view|access)|please (?:sign|log) in|authentication required|zaloguj się(?:,\\s*aby|\\s+aby)|wymaga(?:ne)? logowani)/i.test(bodyText)) return false;
  return true;
}"""


def is_login_url(url: str) -> bool:
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    return bool(_LOGIN_HOST_RE.match(host) or _LOGIN_PATH_RE.search(parsed.path or ""))


def can_open_window() -> bool:
    if os.environ.get("INTELLIGENT_WEB_SCRAPER_NON_INTERACTIVE") == "1":
        return False
    return not (sys.platform.startswith("linux") and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")))


def browser_profile_dir() -> Path:
    """Persistent Chromium profile directory storing cookies across interactive logins."""
    return data_dir() / "browser-profile"


def has_saved_session() -> bool:
    """True when a persistent browser profile exists with saved state."""
    p = browser_profile_dir()
    return p.is_dir() and any(p.iterdir())


def clear_browser_session() -> bool:
    """Delete the persistent Chromium profile. Returns True if a profile existed."""
    p = browser_profile_dir()
    if not p.exists():
        return False
    shutil.rmtree(p, ignore_errors=True)
    return not p.exists()
