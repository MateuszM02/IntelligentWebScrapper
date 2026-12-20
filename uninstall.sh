#!/usr/bin/env sh
# IntelligentWebScraper uninstaller for macOS and Linux. Reverses install.sh.
#
#   sh IntelligentWebScrapper/uninstall.sh
#
# Always removes: the intelligent-web-scraper command, the Chromium it downloaded (kept only while
# another Playwright program still uses it), and every INTELLIGENT_WEB_SCRAPER_* variable set in
# your shell startup files (~/.profile, ~/.bashrc, ~/.zshrc, fish's config.fish, ...).
# Asks first (Enter = yes) before deleting your scrape history (with the AI you chose),
# and before removing what other programs may use too: the Claude CLI, Codex CLI, Antigravity CLI (agy), Git and uv (with
# the Python and download cache it keeps).
# ~/.local/bin is taken off PATH once nothing is left in it.
#
# Environment variables:
#   INTELLIGENT_WEB_SCRAPER_AUTO_UNINSTALL=1   answer yes to every question (remove everything)
set -u

tool_bin="$HOME/.local/bin"
PATH="$tool_bin:$PATH"
export PATH

have() { command -v "$1" >/dev/null 2>&1; }

# Ask a yes/no question (default yes). Never blocks when there is nobody to answer: then it is no.
confirm() {
  if [ "${INTELLIGENT_WEB_SCRAPER_AUTO_UNINSTALL:-0}" = "1" ]; then echo "$1 yes (automatic)"; return 0; fi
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

delete() {
  for path in "$@"; do
    if [ -n "$path" ] && { [ -e "$path" ] || [ -L "$path" ]; }; then
      if rm -rf "$path"; then echo "Deleted $path"; else echo "Could not delete $path" >&2; fi
    fi
  done
}

# Delete the lines matching an extended regex from the shell startup files, saying which.
drop_lines() {
  for file in "$HOME/.profile" "$HOME/.bashrc" "$HOME/.bash_profile" "$HOME/.bash_login" \
              "$HOME/.zshrc" "$HOME/.zshenv" "$HOME/.zprofile" "$HOME/.config/fish/config.fish"; do
    [ -f "$file" ] && grep -Eq "$1" "$file" || continue
    grep -E "$1" "$file" | while IFS= read -r line; do echo "Removed from $file: $line"; done
    grep -Ev "$1" "$file" > "$file.uninstall-tmp" || true
    cat "$file.uninstall-tmp" > "$file" && rm -f "$file.uninstall-tmp"    # keeps permissions and symlinks
  done
}

# $HOME as a regex (a home folder name may contain dots and the like).
home_re() { printf '%s' "$HOME" | sed 's/[][\.*^$+?(){}|/]/\\&/g'; }

# Chromium first: Playwright (inside the app's own Python) knows which browsers it downloaded.
remove_browsers() {
  browsers="${PLAYWRIGHT_BROWSERS_PATH:-}"
  if [ -z "$browsers" ]; then
    if [ "$(uname -s)" = "Darwin" ]; then browsers="$HOME/Library/Caches/ms-playwright"
    else browsers="${XDG_CACHE_HOME:-$HOME/.cache}/ms-playwright"; fi
  fi
  if [ ! -d "$browsers/.links" ]; then
    echo "Chromium: none was downloaded (or it lives inside the app and goes with it)."
    return 0
  fi
  python=""
  if have uv; then python="$(uv tool dir 2>/dev/null)/intelligent-web-scraper/bin/python"; fi
  if [ -z "$python" ] || [ ! -x "$python" ]; then
    echo "Chromium: the app's Python was not found, so there is no Chromium of its own to remove."
    return 0
  fi
  echo "Removing the Chromium downloaded for IntelligentWebScraper (kept if another Playwright program uses it)..."
  "$python" -m playwright uninstall || echo "Could not remove Chromium." >&2
}

remove_completions() {
  for rc in "$HOME/.zshrc" "$HOME/.bashrc" "$HOME/.bash_profile" "$HOME/.profile"; do
    [ -f "$rc" ] && grep -Fq "# >>> intelligent-web-scraper completion >>>" "$rc" 2>/dev/null || continue
    awk '/^# >>> intelligent-web-scraper completion >>>$/{skip=1;next}/^# <<< intelligent-web-scraper completion <<<$/{skip=0;next}!skip' "$rc" > "$rc.uninstall-tmp" || true
    cat "$rc.uninstall-tmp" > "$rc" && rm -f "$rc.uninstall-tmp"
    echo "Removed intelligent-web-scraper completion block from $rc"
  done
  pwsh_prof="$HOME/.config/powershell/Microsoft.PowerShell_profile.ps1"
  if [ -f "$pwsh_prof" ] && grep -Fq "intelligent-web-scraper-completer.ps1" "$pwsh_prof" 2>/dev/null; then
    grep -Fv "intelligent-web-scraper-completer.ps1" "$pwsh_prof" > "$pwsh_prof.uninstall-tmp" || true
    cat "$pwsh_prof.uninstall-tmp" > "$pwsh_prof" && rm -f "$pwsh_prof.uninstall-tmp"
  fi
  delete \
    "$HOME/.local/share/zsh/site-functions/_intelligent-web-scraper" \
    "$HOME/.local/share/bash-completion/completions/intelligent-web-scraper" \
    "$HOME/.config/powershell/intelligent-web-scraper-completer.ps1"
}

remove_app() {
  if have uv; then
    echo "Removing the intelligent-web-scraper command..."
    uv tool uninstall intelligent-web-scraper || true
  fi
  delete "$tool_bin/intelligent-web-scraper" "$tool_bin/intelligentWebScraper"
  remove_completions
}

remove_data() {
  if [ -n "${INTELLIGENT_WEB_SCRAPER_HOME:-}" ]; then
    echo "Your data folder $INTELLIGENT_WEB_SCRAPER_HOME was chosen with INTELLIGENT_WEB_SCRAPER_HOME; it may hold other files, so it is left as it is. Delete it yourself if you no longer need it."
  fi
  if [ "$(uname -s)" = "Darwin" ]; then data="$HOME/Library/Application Support/intelligent-web-scraper"
  else data="${XDG_DATA_HOME:-$HOME/.local/share}/intelligent-web-scraper"; fi
  cache="${CRAWL4_AI_BASE_DIRECTORY:-$HOME}/.crawl4ai"
  found=""
  for path in "$data" "$cache"; do [ -e "$path" ] && found="${found:+$found, }$path"; done
  [ -n "$found" ] || return 0
  if confirm "Delete your scrape history, saved site recipes, AI choice and page cache ($found)?"; then
    delete "$data" "$cache"
  else
    echo "Kept: $found"
  fi
}

remove_saved_environment_variables() {
  drop_lines '^[[:space:]]*(export[[:space:]]+)?INTELLIGENT_WEB_SCRAPER_[A-Za-z0-9_]*=|^[[:space:]]*set[[:space:]]+(-[A-Za-z]+[[:space:]]+)*INTELLIGENT_WEB_SCRAPER_'
}

remove_claude() {
  if [ ! -e "$tool_bin/claude" ] && [ ! -e "$HOME/.local/share/claude" ]; then
    if have claude; then echo "The Claude CLI at $(command -v claude) was not installed by install.sh; remove it with the tool that installed it."; fi
    return 0
  fi
  if ! confirm "Remove the Claude CLI too? Other programs, like Claude Code, may use it."; then
    echo "Kept the Claude CLI."; return 0
  fi
  delete "$tool_bin/claude" "$HOME/.local/share/claude"
  echo "Your Claude settings and login (~/.claude, ~/.claude.json) were kept; delete them too if you want them gone."
}

# The Codex CLI as its official installer leaves it: a link in ~/.local/bin, the program in ~/.codex/packages.
remove_codex() {
  packages="$HOME/.codex/packages/standalone"
  if [ ! -e "$tool_bin/codex" ] && [ ! -e "$packages" ]; then
    if have codex; then echo "The Codex CLI at $(command -v codex) was not installed by install.sh; remove it with the tool that installed it."; fi
    return 0
  fi
  if ! confirm "Remove the Codex CLI too? Other programs, like the Codex app, may use it."; then
    echo "Kept the Codex CLI."; return 0
  fi
  delete "$tool_bin/codex" "$tool_bin/codex-code-mode-host" "$packages"
  echo "Your Codex settings and login (~/.codex) were kept; delete them too if you want them gone."
}

# The Antigravity CLI (agy) as its official installer leaves it: ~/.local/bin/agy.
remove_agy() {
  if [ ! -e "$tool_bin/agy" ]; then
    if have agy; then echo "The Antigravity CLI at $(command -v agy) was not installed by install.sh; remove it manually."; fi
    return 0
  fi
  if ! confirm "Remove the Antigravity CLI (agy) too? Other programs may use it."; then
    echo "Kept the Antigravity CLI."; return 0
  fi
  delete "$tool_bin/agy" "$HOME/.cache/antigravity"
  echo "Your Antigravity settings and login (~/.gemini) were kept; delete them too if you want them gone."
}

remove_git() {
  have git || return 0
  if [ "$(uname -s)" = "Darwin" ] && ! { have brew && brew list git >/dev/null 2>&1; }; then
    echo "Git comes with Apple's Command Line Tools here, which macOS needs; it was not removed."
    return 0
  fi
  if ! confirm "Remove Git too? Other programs may use it."; then echo "Kept Git."; return 0; fi
  if have brew && brew list git >/dev/null 2>&1; then brew uninstall git
  elif have apt-get; then as_root apt-get remove -y git
  elif have dnf; then as_root dnf remove -y git
  elif have pacman; then as_root pacman -R --noconfirm git
  elif have zypper; then as_root zypper --non-interactive remove git
  elif have apk; then as_root apk del git
  else echo "No supported package manager found; remove Git with the tool that installed it." >&2; return 0
  fi && echo "Git removed." || echo "Git was not removed (see the message above)." >&2
}

remove_uv() {
  if [ ! -e "$tool_bin/uv" ]; then
    if have uv; then echo "uv at $(command -v uv) was not installed by install.sh; remove it with the tool that installed it."; fi
    return 0
  fi
  others="$("$tool_bin/uv" tool list 2>/dev/null | grep -Ev '^(-|[[:space:]]|intelligent-web-scraper |No tools)' | cut -d' ' -f1 | tr '\n' ' ' | sed 's/ *$//')"
  note=""
  [ -n "$others" ] && note=" These tools it installed would go too: $others."
  if ! confirm "Remove uv too (with the Python and download cache it keeps)?$note"; then echo "Kept uv."; return 0; fi
  python_dir="$("$tool_bin/uv" python dir 2>/dev/null)"
  tool_dir="$("$tool_bin/uv" tool dir 2>/dev/null)"
  "$tool_bin/uv" tool uninstall --all >/dev/null 2>&1 || true
  "$tool_bin/uv" cache clean || true
  delete "$python_dir" "$tool_dir" "$tool_bin/uv" "$tool_bin/uvx"
}

# Only when nothing else lives there: the Claude CLI and other tools use the same folder.
# uv's helper scripts (env, env.fish) only add that folder to PATH, so they go with it.
clean_tool_bin() {
  [ -d "$tool_bin" ] || return 0
  if [ -n "$(ls -A "$tool_bin" | grep -Ev '^env(\.fish)?$')" ]; then return 0; fi
  delete "$tool_bin"
  home="$(home_re)"
  drop_lines "^[[:space:]]*(\.|source)[[:space:]]+\"?(\\\$HOME|$home|~)/\.local/bin/env(\.fish)?\"?[[:space:]]*\$|^[[:space:]]*export[[:space:]]+PATH=\"?(\\\$HOME|$home|~)/\.local/bin:\\\$PATH\"?[[:space:]]*\$|^[[:space:]]*fish_add_path[[:space:]].*(\\\$HOME|$home|~)/\.local/bin\"?[[:space:]]*\$|^# uv\$"
}

uninstall_all() {
  echo "Uninstalling IntelligentWebScraper..."
  remove_browsers
  remove_app
  remove_data
  remove_saved_environment_variables
  remove_claude
  remove_codex
  remove_agy
  remove_git
  remove_uv
  clean_tool_bin
  echo
  echo "Done. Open a new terminal so the changes apply. You can delete this folder ($(cd "$(dirname "$0")" 2>/dev/null && pwd)) now."
}

# Lets tests load the functions above without removing anything.
if [ "${INTELLIGENT_WEB_SCRAPER_UNINSTALL_SOURCE_ONLY:-0}" = "1" ]; then return 0 2>/dev/null || exit 0; fi

uninstall_all
