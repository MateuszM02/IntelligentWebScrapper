#!/usr/bin/env sh
# IntelligentWebScraper installer for macOS and Linux.
#
#   git clone https://github.com/MateuszM02/IntelligentWebScrapper
#   sh IntelligentWebScrapper/install.sh
#
# No git yet? Download the repository as a ZIP from GitHub, unzip it and run this script.
#
# Installs uv (if missing), then IntelligentWebScraper into its own isolated Python environment,
# then downloads Chromium for JavaScript-heavy sites. Then it asks which AI to use (Claude, ChatGPT
# or Antigravity), and offers to install Git and that AI's CLI if they are missing, and to log in.
# Safe to re-run to update (git pull first). uninstall.sh removes it all again.
#
# Environment variables:
#   INTELLIGENT_WEB_SCRAPER_PROVIDER             claude, chatgpt or antigravity: use it without asking
#   INTELLIGENT_WEB_SCRAPER_SKIP_BROWSER=1       skip the Chromium download
#   INTELLIGENT_WEB_SCRAPER_AUTO_INSTALL=1       install Git / the AI's CLI without asking
#   INTELLIGENT_WEB_SCRAPER_NO_EXTRAS=1          never offer Git / the AI's CLI
#   INTELLIGENT_WEB_SCRAPER_LLM_INSTALL_CMD      replace the official install command of the AI's CLI
set -eu

tool_bin="$HOME/.local/bin"
PATH="$tool_bin:$PATH"
export PATH

have() { command -v "$1" >/dev/null 2>&1; }

# Ask a yes/no question (default yes). Never blocks or guesses when there is nobody to answer.
confirm() {
  if [ "${INTELLIGENT_WEB_SCRAPER_AUTO_INSTALL:-0}" = "1" ]; then return 0; fi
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

# The CLI of the chosen AI ($1: claude, chatgpt or antigravity): sets
# cli, name, install (its official install command) and login.
pick_cli() {
  case "$1" in
    claude) cli=claude name="Claude CLI" install_url="https://claude.ai/install.sh" install_sh=bash install="curl -fsSL https://claude.ai/install.sh | bash" login="claude auth login" ;;
    chatgpt) cli=codex name="Codex CLI" install_url="https://chatgpt.com/codex/install.sh" install_sh=sh install="curl -fsSL https://chatgpt.com/codex/install.sh | sh" login="codex login" ;;
    antigravity) cli=agy name="Antigravity CLI" install_url="https://antigravity.google/cli/install.sh" install_sh=bash install="curl -fsSL https://antigravity.google/cli/install.sh | bash" login="agy login" ;;
    *) return 1 ;;
  esac
}

install_cli() {
  if [ -n "${INTELLIGENT_WEB_SCRAPER_LLM_INSTALL_CMD:-}" ]; then sh -c "$INTELLIGENT_WEB_SCRAPER_LLM_INSTALL_CMD"; return; fi
  have curl || { echo "curl is needed to install the $name." >&2; return 1; }
  tmp_inst="$(mktemp)" || return 1
  if ! curl -fsSL "$install_url" -o "$tmp_inst"; then
    rm -f "$tmp_inst"
    return 1
  fi
  "$install_sh" "$tmp_inst"
  rc=$?
  rm -f "$tmp_inst"
  return "$rc"
}

cli_logged_in() {
  if [ "$cli" = codex ]; then codex login status >/dev/null 2>&1; return; fi
  if [ "$cli" = agy ]; then agy login --status >/dev/null 2>&1; return; fi
  out="$(claude auth status 2>/dev/null || true)"
  case "$out" in *'"loggedIn": true'*|*'"loggedIn":true'*) return 0 ;; esac
  return 1
}

# Asks which AI to use (unless INTELLIGENT_WEB_SCRAPER_PROVIDER says it, or an earlier install chose one).
choose_provider() {
  if [ ! -t 0 ] && [ "${INTELLIGENT_WEB_SCRAPER_NO_EXTRAS:-0}" != "1" ] && (: </dev/tty) 2>/dev/null; then intelligent-web-scraper provider --setup </dev/tty || true
  else intelligent-web-scraper provider --setup || true; fi
}

# $1: the chosen AI (claude, chatgpt or antigravity).
offer_extras() {
  [ "${INTELLIGENT_WEB_SCRAPER_NO_EXTRAS:-0}" = "1" ] && return 0
  if ! have git; then
    echo
    echo "Git is not installed. It is only needed to download updates of IntelligentWebScraper."
    if confirm "Install Git now?"; then
      install_git && have git && echo "Git installed." || echo "Git was not installed (see the message above)." >&2
    else
      echo "Skipped. Without Git you can update by downloading the ZIP from GitHub again."
    fi
  fi
  pick_cli "${1:-}" || return 0
  if ! have "$cli"; then
    echo
    echo "The $name is not installed. IntelligentWebScraper uses it once per new website (it uses your subscription)."
    if confirm "Install the $name now?"; then
      install_cli || echo "$name install failed. Try: $install" >&2
      hash -r 2>/dev/null || true
      if have "$cli"; then echo "$name installed: $($cli --version 2>/dev/null || echo ok)"; fi
    else
      echo "Skipped. Install later with: $install"
    fi
  fi
  if have "$cli" && ! cli_logged_in; then
    echo
    echo "The $name is not logged in yet."
    if [ "${INTELLIGENT_WEB_SCRAPER_AUTO_INSTALL:-0}" = "1" ]; then
      echo "Run '$login' (it opens your browser) before your first scrape of a new site."
    elif confirm "Log in now? (opens your browser)"; then
      $login || echo "Login did not finish. Run '$login' later." >&2
    else
      echo "Skipped. Run '$login' before your first scrape of a new site."
    fi
  fi
}

# The version in this folder (src/intelligent_web_scraper/__init__.py) and the one installed now (empty if none).
source_version() { sed -n 's/^__version__ = "\([^"]*\)".*/\1/p' "$1/src/intelligent_web_scraper/__init__.py" | head -n 1; }
installed_version() { have intelligent-web-scraper && intelligent-web-scraper --version 2>/dev/null | sed -n 's/^intelligent-web-scraper \(.*\)$/\1/p'; }

# Same version as installed: uv may reuse its cached build. Any other version: IntelligentWebScraper itself is
# rebuilt from this folder, never taken from the cache (its dependencies still come from the cache;
# they are pinned by version, so that is safe).
install_intelligent_web_scraper() {
  new="$(source_version "$1")"
  old="$(installed_version || true)"
  if [ -n "$old" ] && [ "$old" = "$new" ]; then
    echo "Installing IntelligentWebScraper $new (already installed: reusing the cached build)..."
    uv tool install --force --python 3.12 "$1"
  else
    echo "Installing IntelligentWebScraper $new (installed: ${old:-none}; building it fresh, without the cache)..."
    uv tool install --force --reinstall-package intelligent-web-scraper --refresh-package intelligent-web-scraper --python 3.12 "$1"
  fi
}

install_completions() {
  comp_src="$1/src/intelligent_web_scraper/completions"
  [ -d "$comp_src" ] || return 0
  zsh_dir="$HOME/.local/share/zsh/site-functions"
  bash_dir="$HOME/.local/share/bash-completion/completions"
  mkdir -p "$zsh_dir" "$bash_dir"
  [ -f "$comp_src/_intelligent-web-scraper" ] && cp "$comp_src/_intelligent-web-scraper" "$zsh_dir/_intelligent-web-scraper"
  [ -f "$comp_src/intelligent-web-scraper.bash" ] && cp "$comp_src/intelligent-web-scraper.bash" "$bash_dir/intelligent-web-scraper"

  if [ "$(uname -s)" = "Darwin" ] || [ -f "$HOME/.zshrc" ]; then
    touch "$HOME/.zshrc"
    if grep -Fq "# >>> intelligent-web-scraper completion >>>" "$HOME/.zshrc" 2>/dev/null; then
      awk '/^# >>> intelligent-web-scraper completion >>>$/{skip=1;next}/^# <<< intelligent-web-scraper completion <<<$/{skip=0;next}!skip' "$HOME/.zshrc" > "$HOME/.zshrc.iws.tmp" && mv "$HOME/.zshrc.iws.tmp" "$HOME/.zshrc"
    fi
    cat >> "$HOME/.zshrc" <<'EOF'

# >>> intelligent-web-scraper completion >>>
fpath=("$HOME/.local/share/zsh/site-functions" $fpath)
if (( $+functions[compdef] )); then
  autoload -Uz _intelligent-web-scraper && compdef _intelligent-web-scraper intelligent-web-scraper intelligentWebScraper
else
  autoload -Uz compinit && compinit -i
fi
# <<< intelligent-web-scraper completion <<<
EOF
    rm -f "$HOME"/.zcompdump* 2>/dev/null || true
  fi

  if [ -f "$HOME/.bashrc" ]; then
    if grep -Fq "# >>> intelligent-web-scraper completion >>>" "$HOME/.bashrc" 2>/dev/null; then
      awk '/^# >>> intelligent-web-scraper completion >>>$/{skip=1;next}/^# <<< intelligent-web-scraper completion <<<$/{skip=0;next}!skip' "$HOME/.bashrc" > "$HOME/.bashrc.iws.tmp" && mv "$HOME/.bashrc.iws.tmp" "$HOME/.bashrc"
    fi
    cat >> "$HOME/.bashrc" <<'EOF'

# >>> intelligent-web-scraper completion >>>
[ -f "$HOME/.local/share/bash-completion/completions/intelligent-web-scraper" ] && . "$HOME/.local/share/bash-completion/completions/intelligent-web-scraper"
# <<< intelligent-web-scraper completion <<<
EOF
  fi

  if have pwsh || [ -d "$HOME/.config/powershell" ]; then
    pwsh_dir="$HOME/.config/powershell"
    pwsh_comp="$pwsh_dir/intelligent-web-scraper-completer.ps1"
    pwsh_prof="$pwsh_dir/Microsoft.PowerShell_profile.ps1"
    mkdir -p "$pwsh_dir"
    [ -f "$comp_src/intelligent-web-scraper-completer.ps1" ] && cp "$comp_src/intelligent-web-scraper-completer.ps1" "$pwsh_comp"
    if ! grep -Fq "# >>> intelligent-web-scraper completion >>>" "$pwsh_prof" 2>/dev/null; then
      pwsh_comp_esc="$(printf '%s' "$pwsh_comp" | sed "s/'/''/g")"
      printf "\n# >>> intelligent-web-scraper completion >>>\nif (Test-Path -LiteralPath '%s') { . '%s' }\n# <<< intelligent-web-scraper completion <<<\n" "$pwsh_comp_esc" "$pwsh_comp_esc" >> "$pwsh_prof"
    fi
  fi
}

# Lets tests load the functions above without installing anything.
if [ "${INTELLIGENT_WEB_SCRAPER_INSTALL_SOURCE_ONLY:-0}" = "1" ]; then return 0 2>/dev/null || exit 0; fi

here="$(cd "$(dirname "$0")" && pwd)"
prev_ver="$(installed_version || true)"
new_ver="$(source_version "$here")"

if ! have uv; then
  echo "Installing uv (Python package manager)..."
  curl -LsSf https://astral.sh/uv/install.sh | sh
  PATH="$tool_bin:$PATH"
fi
have uv || { echo "uv is not on PATH; open a new terminal and re-run." >&2; exit 1; }

install_intelligent_web_scraper "$here" || { echo "uv tool install failed" >&2; exit 1; }
uv tool update-shell >/dev/null 2>&1 || true
install_completions "$here" || true

app_py="$(uv tool dir 2>/dev/null)/intelligent-web-scraper/bin/python"
if [ -x "$app_py" ]; then
  "$app_py" - "$here" "$prev_ver" "$new_ver" <<'PY' 2>/dev/null || true
import sys
from pathlib import Path
from intelligent_web_scraper import updates

folder = Path(sys.argv[1])
old_ver, new_ver = sys.argv[2], sys.argv[3]
meta = updates.read_install_metadata()
old_sha = meta.get("commit", "")
updates.record_install_metadata(folder, new_ver)
new_sha = updates.read_git_head_info(folder).get("commit", "")
notes = updates.parse_release_notes(folder / "CHANGELOG.md", old_ver, new_ver)
if not notes and old_ver == new_ver and old_sha and new_sha and old_sha != new_sha:
    log = updates._git(folder, "log", "--format=%s (%h)", f"{old_sha}..HEAD")
    if log:
        notes = [ln.strip() for ln in log.splitlines() if ln.strip()]
if notes:
    print("What's new:")
    for item in notes:
        print(f"  - {item}")
PY
fi

if [ "${INTELLIGENT_WEB_SCRAPER_SKIP_BROWSER:-0}" != "1" ]; then
  intelligent-web-scraper setup || echo "Chromium download failed. Retry later with: intelligent-web-scraper setup" >&2
fi

echo
choose_provider
offer_extras "$(intelligent-web-scraper provider --show 2>/dev/null || true)"

echo
intelligent-web-scraper doctor || true
echo
echo "Done. Start it with:  intelligent-web-scraper   (opens http://127.0.0.1:8765)"
echo "If the command is not found, open a new terminal (PATH now includes $tool_bin)."
