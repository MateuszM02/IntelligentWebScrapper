# Bash completion for intelligent-web-scraper and intelligentWebScraper
_intelligent_web_scraper_complete() {
  local cur prev cmd
  cur="${COMP_WORDS[COMP_CWORD]:-}"
  prev=""
  if (( COMP_CWORD > 0 )); then
    prev="${COMP_WORDS[COMP_CWORD-1]:-}"
  fi
  cmd="${COMP_WORDS[1]:-}"

  local commands="help version update serve scrape links config schemas history export provider setup doctor login session ask completion"
  local config_actions="list get set reset"
  local config_keys="provider model claude_bin codex_bin agy_bin llm_timeout_s delay_s http_timeout_s scroll_pause_ms user_agent accept_language sample_chars"
  local schema_actions="list inspect clear"
  local history_actions="list show"

  if [ "$COMP_CWORD" -eq 1 ]; then
    COMPREPLY=( $(compgen -W "$commands -h --help --version --port --no-browser" -- "$cur") )
    return 0
  fi

  case "$cmd" in
    serve)
      COMPREPLY=( $(compgen -W "--port --no-browser" -- "$cur") )
      ;;
    scrape)
      case "$prev" in
        --format) COMPREPLY=( $(compgen -W "csv json xlsx" -- "$cur") ); return 0 ;;
        --field-match) COMPREPLY=( $(compgen -W "llm exact" -- "$cur") ); return 0 ;;
        --login-mode) COMPREPLY=( $(compgen -W "window fail" -- "$cur") ); return 0 ;;
        -o|--output) COMPREPLY=( $(compgen -f -- "$cur") ); return 0 ;;
      esac
      if [[ "$cur" == -* ]]; then
        COMPREPLY=( $(compgen -W "-n --max-records --max-pages --fields --exclude --field-match --login-mode --dry-run --format -o --output --browser --no-robots --regenerate" -- "$cur") )
      elif [ "$COMP_CWORD" -eq 2 ]; then
        COMPREPLY=( $(compgen -f -- "$cur") )
      fi
      ;;
    links)
      case "$prev" in
        -o|--output) COMPREPLY=( $(compgen -f -- "$cur") ); return 0 ;;
      esac
      if [[ "$cur" == -* ]]; then
        COMPREPLY=( $(compgen -W "-o --output --browser --no-robots" -- "$cur") )
      fi
      ;;
    update)
      COMPREPLY=( $(compgen -W "--dry-run --force" -- "$cur") )
      ;;
    version)
      COMPREPLY=( $(compgen -W "--offline --json" -- "$cur") )
      ;;
    config)
      if [[ "$cur" == -* ]]; then
        COMPREPLY=( $(compgen -W "--json" -- "$cur") )
      elif [ "$COMP_CWORD" -eq 2 ]; then
        COMPREPLY=( $(compgen -W "$config_actions" -- "$cur") )
      elif [ "$COMP_CWORD" -eq 3 ] && [[ "$prev" == "get" || "$prev" == "set" || "$prev" == "reset" ]]; then
        COMPREPLY=( $(compgen -W "$config_keys" -- "$cur") )
      elif [ "$COMP_CWORD" -eq 4 ] && [ "${COMP_WORDS[2]}" = "set" ] && [ "${COMP_WORDS[3]}" = "provider" ]; then
        COMPREPLY=( $(compgen -W "claude chatgpt antigravity" -- "$cur") )
      elif [ "$COMP_CWORD" -eq 4 ] && [ "${COMP_WORDS[2]}" = "set" ] && [ "${COMP_WORDS[3]}" = "model" ]; then
        COMPREPLY=( $(compgen -W "fast strong" -- "$cur") )
      fi
      ;;
    schemas)
      if [[ "$cur" == -* ]]; then
        COMPREPLY=( $(compgen -W "--all --json" -- "$cur") )
      elif [ "$COMP_CWORD" -eq 2 ]; then
        COMPREPLY=( $(compgen -W "$schema_actions" -- "$cur") )
      fi
      ;;
    history)
      if [[ "$cur" == -* ]]; then
        COMPREPLY=( $(compgen -W "--limit --json" -- "$cur") )
      elif [ "$COMP_CWORD" -eq 2 ]; then
        COMPREPLY=( $(compgen -W "$history_actions" -- "$cur") )
      fi
      ;;
    export)
      case "$prev" in
        --format) COMPREPLY=( $(compgen -W "csv json xlsx" -- "$cur") ); return 0 ;;
        -o|--output) COMPREPLY=( $(compgen -f -- "$cur") ); return 0 ;;
      esac
      if [[ "$cur" == -* ]]; then
        COMPREPLY=( $(compgen -W "--format -o --output" -- "$cur") )
      fi
      ;;
    provider)
      if [[ "$cur" == -* ]]; then
        COMPREPLY=( $(compgen -W "--show" -- "$cur") )
      elif [ "$COMP_CWORD" -eq 2 ]; then
        COMPREPLY=( $(compgen -W "claude chatgpt antigravity" -- "$cur") )
      fi
      ;;
    ask)
      if [ "$prev" = "--model" ]; then
        COMPREPLY=( $(compgen -W "fast strong" -- "$cur") )
      elif [[ "$cur" == -* ]]; then
        COMPREPLY=( $(compgen -W "--model --system --timeout" -- "$cur") )
      fi
      ;;
    session)
      if [[ "$cur" == -* ]]; then
        COMPREPLY=( $(compgen -W "--json" -- "$cur") )
      elif [ "$COMP_CWORD" -eq 2 ]; then
        COMPREPLY=( $(compgen -W "status clear" -- "$cur") )
      fi
      ;;
    completion)
      if [ "$COMP_CWORD" -eq 2 ]; then
        COMPREPLY=( $(compgen -W "zsh bash pwsh" -- "$cur") )
      fi
      ;;
  esac
}

complete -F _intelligent_web_scraper_complete intelligent-web-scraper
complete -F _intelligent_web_scraper_complete intelligentWebScraper
