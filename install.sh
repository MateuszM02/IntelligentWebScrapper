#!/usr/bin/env sh
# MM-Scraper installer for macOS and Linux.
#
#   git clone https://github.com/MateuszM02/MyMobileApps
#   sh MyMobileApps/MM-Scraper/install.sh
#
# No git yet? Download the repository as a ZIP from GitHub, unzip it and run this script.
#
# Installs uv (if missing), then MM-Scraper into its own isolated Python environment,
# then downloads Chromium for JavaScript-heavy sites. At the end it offers to install Git and
# the Claude CLI if they are missing, and to log in to Claude.
# Safe to re-run to update (git pull first).
#
# Environment variables:
#   MM_SCRAPER_SKIP_BROWSER=1       skip the Chromium download
#   MM_SCRAPER_AUTO_INSTALL=1       install Git / Claude CLI without asking
#   MM_SCRAPER_NO_EXTRAS=1          never offer Git / Claude CLI
#   MM_SCRAPER_CLAUDE_INSTALL_CMD   replace the official Claude CLI install command
set -eu

tool_bin="$HOME/.local/bin"
PATH="$tool_bin:$PATH"
export PATH

have() { command -v "$1" >/dev/null 2>&1; }

# Ask a yes/no question (default yes). Never blocks or guesses when there is nobody to answer.
confirm() {
  if [ "${MM_SCRAPER_AUTO_INSTALL:-0}" = "1" ]; then return 0; fi
  if [ -t 0 ]; then source_tty=""
  elif (: </dev/tty) 2>/dev/null; then source_tty="/dev/tty"
  else return 1; fi
  printf '%s [Y/n] ' "$1"
  answer=""
  if [ -z "$source_tty" ]; then read -r answer || return 1; else read -r answer <"$source_tty" || return 1; fi
  case "$answer" in n|N|no|NO|No) return 1 ;; *) return 0 ;; esac
}

as_root() {
  if [ "$(id -u)" = "0" ]; then "$@"; elif have sudo; then sudo "$@"; else
    echo "Need administrator rights to run: $*  (sudo not found)" >&2; return 1; fi
}

install_git() {
  if have brew; then brew install git; return; fi
  if [ "$(uname -s)" = "Darwin" ]; then
    echo "Opening Apple's Command Line Tools installer (it includes Git). Finish it, then re-run this script."
    xcode-select --install || true
    return 1
  fi
  if have apt-get; then as_root apt-get update && as_root apt-get install -y git
  elif have dnf; then as_root dnf install -y git
  elif have pacman; then as_root pacman -S --noconfirm git
  elif have zypper; then as_root zypper --non-interactive install git
  elif have apk; then as_root apk add git
  else echo "No supported package manager found. Install Git from https://git-scm.com/downloads" >&2; return 1
  fi
}

install_claude() {
  if [ -n "${MM_SCRAPER_CLAUDE_INSTALL_CMD:-}" ]; then sh -c "$MM_SCRAPER_CLAUDE_INSTALL_CMD"; return; fi
  have curl || { echo "curl is needed to install the Claude CLI." >&2; return 1; }
  curl -fsSL https://claude.ai/install.sh | bash
}

claude_logged_in() {
  out="$(claude auth status 2>/dev/null || true)"
  case "$out" in *'"loggedIn": true'*|*'"loggedIn":true'*) return 0 ;; esac
  return 1
}

offer_extras() {
  [ "${MM_SCRAPER_NO_EXTRAS:-0}" = "1" ] && return 0
  if ! have git; then
    echo
    echo "Git is not installed. It is only needed to download updates of MM-Scraper."
    if confirm "Install Git now?"; then
      install_git && have git && echo "Git installed." || echo "Git was not installed (see the message above)." >&2
    else
      echo "Skipped. Without Git you can update by downloading the ZIP from GitHub again."
    fi
  fi
  if ! have claude; then
    echo
    echo "The Claude CLI is not installed. MM-Scraper uses it once per new website (it uses your Claude subscription)."
    if confirm "Install the Claude CLI now?"; then
      install_claude || echo "Claude CLI install failed. Try: curl -fsSL https://claude.ai/install.sh | bash" >&2
      hash -r 2>/dev/null || true
      if have claude; then echo "Claude CLI installed: $(claude --version 2>/dev/null || echo ok)"; fi
    else
      echo "Skipped. Install later with: curl -fsSL https://claude.ai/install.sh | bash"
    fi
  fi
  if have claude && ! claude_logged_in; then
    echo
    echo "The Claude CLI is not logged in yet."
    if [ "${MM_SCRAPER_AUTO_INSTALL:-0}" = "1" ]; then
      echo "Run 'claude auth login' (it opens your browser) before your first scrape of a new site."
    elif confirm "Log in to Claude now? (opens your browser)"; then
      claude auth login || echo "Login did not finish. Run 'claude auth login' later." >&2
    else
      echo "Skipped. Run 'claude auth login' (or just 'claude') before your first scrape of a new site."
    fi
  fi
}

# The version in this folder (src/mm_scraper/__init__.py) and the one installed now (empty if none).
source_version() { sed -n 's/^__version__ = "\([^"]*\)".*/\1/p' "$1/src/mm_scraper/__init__.py" | head -n 1; }
installed_version() { have mm-scraper && mm-scraper --version 2>/dev/null | sed -n 's/^mm-scraper \(.*\)$/\1/p'; }

# Same version as installed: uv may reuse its cached build. Any other version: MM-Scraper itself is
# rebuilt from this folder, never taken from the cache (its dependencies still come from the cache;
# they are pinned by version, so that is safe).
install_mm_scraper() {
  new="$(source_version "$1")"
  old="$(installed_version || true)"
  if [ -n "$old" ] && [ "$old" = "$new" ]; then
    echo "Installing MM-Scraper $new (already installed: reusing the cached build)..."
    uv tool install --force --python 3.12 "$1"
  else
    echo "Installing MM-Scraper $new (installed: ${old:-none}; building it fresh, without the cache)..."
    uv tool install --force --reinstall-package mm-scraper --refresh-package mm-scraper --python 3.12 "$1"
  fi
}

# Lets tests load the functions above without installing anything.
if [ "${MM_SCRAPER_INSTALL_SOURCE_ONLY:-0}" = "1" ]; then return 0 2>/dev/null || exit 0; fi

here="$(cd "$(dirname "$0")" && pwd)"

if ! have uv; then
  echo "Installing uv (Python package manager)..."
  curl -LsSf https://astral.sh/uv/install.sh | sh
  PATH="$tool_bin:$PATH"
fi
have uv || { echo "uv is not on PATH; open a new terminal and re-run." >&2; exit 1; }

install_mm_scraper "$here" || { echo "uv tool install failed" >&2; exit 1; }
uv tool update-shell >/dev/null 2>&1 || true

if [ "${MM_SCRAPER_SKIP_BROWSER:-0}" != "1" ]; then
  mm-scraper setup || echo "Chromium download failed. Retry later with: mm-scraper setup" >&2
fi

offer_extras

echo
mm-scraper doctor || true
echo
echo "Done. Start it with:  mm-scraper   (opens http://127.0.0.1:8765)"
echo "If the command is not found, open a new terminal (PATH now includes $tool_bin)."
