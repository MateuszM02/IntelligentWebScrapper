# Native PowerShell argument completer for intelligent-web-scraper and intelligentWebScraper.
Register-ArgumentCompleter -Native -CommandName @('intelligent-web-scraper', 'intelligentWebScraper', 'intelligent-web-scraper.exe', 'intelligentWebScraper.exe') -ScriptBlock {
    param($wordToComplete, $commandAst, $cursorPosition)

    $commands = @(
        'help', 'version', 'update', 'serve', 'scrape', 'links',
        'config', 'schemas', 'history', 'export', 'provider', 'setup', 'doctor', 'login', 'session', 'ask', 'completion'
    )
    $configActions = @('list', 'get', 'set', 'reset')
    $configKeys = @(
        'provider', 'model', 'claude_bin', 'codex_bin', 'agy_bin', 'llm_timeout_s',
        'delay_s', 'http_timeout_s', 'scroll_pause_ms', 'user_agent', 'accept_language', 'sample_chars'
    )
    $flagsByCmd = @{
        'serve'   = @('--port', '--no-browser')
        'scrape'  = @('-n', '--max-records', '--max-pages', '--fields', '--exclude', '--field-match', '--login-mode', '--dry-run', '--format', '-o', '--output', '--browser', '--no-robots', '--regenerate')
        'links'   = @('-o', '--output', '--browser', '--no-robots')
        'update'  = @('--dry-run', '--force')
        'version' = @('--offline', '--json')
        'config'  = @('--json')
        'schemas' = @('--all', '--json')
        'history' = @('--limit', '--json')
        'export'  = @('--format', '-o', '--output')
        'provider'= @('--show')
        'session' = @('--json')
        'ask'     = @('--model', '--system', '--timeout')
    }

    $tokens = @($commandAst.CommandElements | ForEach-Object { $_.Extent.Text })
    $argIdx = if ([string]::IsNullOrEmpty($wordToComplete)) { $tokens.Count } else { $tokens.Count - 1 }
    $cmd = if ($tokens.Count -ge 2) { $tokens[1] } else { '' }
    $prev = if ($argIdx -ge 2 -and ($argIdx - 1) -lt $tokens.Count) { $tokens[$argIdx - 1] } else { '' }

    $candidates = @()
    if ($argIdx -le 1) {
        if ($wordToComplete -like '-*') {
            $candidates = @('-h', '--help', '--version', '--port', '--no-browser')
        } else {
            $candidates = $commands
        }
    } elseif ($prev -eq '--format') {
        $candidates = @('csv', 'json', 'xlsx')
    } elseif ($prev -eq '--field-match') {
        $candidates = @('llm', 'exact')
    } elseif ($prev -eq '--login-mode') {
        $candidates = @('window', 'fail')
    } elseif ($prev -eq '--model') {
        $candidates = @('fast', 'strong')
    } elseif ($wordToComplete -like '-*') {
        $candidates = if ($flagsByCmd.ContainsKey($cmd)) { $flagsByCmd[$cmd] } else { @() }
    } else {
        switch ($cmd) {
            'config' {
                if ($argIdx -eq 2) { $candidates = $configActions }
                elseif ($argIdx -eq 3 -and $tokens[2] -in 'get', 'set', 'reset') { $candidates = $configKeys }
                elseif ($argIdx -eq 4 -and $tokens[2] -eq 'set' -and $tokens[3] -eq 'provider') { $candidates = @('claude', 'chatgpt', 'antigravity') }
                elseif ($argIdx -eq 4 -and $tokens[2] -eq 'set' -and $tokens[3] -eq 'model') { $candidates = @('fast', 'strong') }
            }
            'schemas' {
                if ($argIdx -eq 2) { $candidates = @('list', 'inspect', 'clear') }
            }
            'history' {
                if ($argIdx -eq 2) { $candidates = @('list', 'show') }
            }
            'provider' {
                if ($argIdx -eq 2) { $candidates = @('claude', 'chatgpt', 'antigravity') }
            }
            'session' {
                if ($argIdx -eq 2) { $candidates = @('status', 'clear') }
            }
            'completion' {
                if ($argIdx -eq 2) { $candidates = @('zsh', 'bash', 'pwsh') }
            }
        }
    }

    $pattern = [System.Management.Automation.WildcardPattern]::Escape($wordToComplete) + '*'
    $candidates | Where-Object { $_ -like $pattern } | ForEach-Object {
        [System.Management.Automation.CompletionResult]::new($_, $_, 'ParameterValue', $_)
    }
}
