#!/usr/bin/env sh
# MM-Scraper installer for macOS and Linux.
#
#   git clone https://github.com/MateuszM02/MyMobileApps
#   sh MyMobileApps/MM-Scraper/install.sh
#
# Installs uv (if missing), then MM-Scraper into its own isolated Python environment,
# then downloads Chromium for JavaScript-heavy sites. Safe to re-run to update
# (git pull first). Set MM_SCRAPER_SKIP_BROWSER=1 to skip the Chromium download.
set -eu

here="$(cd "$(dirname "$0")" && pwd)"
tool_bin="$HOME/.local/bin"
PATH="$tool_bin:$PATH"
export PATH

if ! command -v uv >/dev/null 2>&1; then
  echo "Installing uv (Python package manager)..."
  curl -LsSf https://astral.sh/uv/install.sh | sh
  PATH="$tool_bin:$PATH"
fi
command -v uv >/dev/null 2>&1 || { echo "uv is not on PATH; open a new terminal and re-run." >&2; exit 1; }

echo "Installing MM-Scraper..."
uv tool install --force --python 3.12 "$here"
uv tool update-shell >/dev/null 2>&1 || true

if [ "${MM_SCRAPER_SKIP_BROWSER:-0}" != "1" ]; then
  mm-scraper setup || echo "Chromium download failed. Retry later with: mm-scraper setup" >&2
fi

echo
mm-scraper doctor || true
echo
echo "Done. Start it with:  mm-scraper   (opens http://127.0.0.1:8765)"
echo "If the command is not found, open a new terminal (PATH now includes $tool_bin)."
if ! command -v claude >/dev/null 2>&1; then
  echo "Note: the Claude CLI is not installed. It is needed once per new website."
  echo "      Install it (npm install -g @anthropic-ai/claude-code), then run 'claude' once to log in."
fi
