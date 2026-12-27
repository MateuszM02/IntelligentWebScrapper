# IntelligentWebScraper uninstaller for Windows 10/11. Reverses install.ps1.
#
#   powershell -ExecutionPolicy Bypass -File IntelligentWebScrapper\uninstall.ps1
#
# Always removes: the intelligent-web-scraper command, the Chromium it downloaded (kept only while
# another Playwright program still uses it), the desktop shortcut, and every INTELLIGENT_WEB_SCRAPER_*
# environment variable saved for your user (and for the whole computer when run as administrator).
# Asks first (Enter = yes) before deleting your scrape history (with the AI you chose),
# and before removing what other programs may use too: the Claude CLI, Codex CLI, Antigravity CLI (agy), Git and uv (with
# the Python and download cache it keeps).
# %USERPROFILE%\.local\bin is taken off PATH once nothing is left in it.
#
# Environment variables:
#   INTELLIGENT_WEB_SCRAPER_AUTO_UNINSTALL=1   answer yes to every question (remove everything)

$ErrorActionPreference = "Continue"     # best effort: one failed step must not stop the others
$toolBin = Join-Path $env:USERPROFILE ".local\bin"
if ($env:PATH -notlike "*$toolBin*") { $env:PATH = "$toolBin$([IO.Path]::PathSeparator)$env:PATH" }
$envPrefix = "INTELLIGENT_WEB_SCRAPER_"

function Test-Command($name) { [bool](Get-Command $name -ErrorAction SilentlyContinue) }

# Yes/no question (default yes). Never blocks when nobody can answer: then the answer is no.
function Confirm-Step([string]$question) {
    if ($env:INTELLIGENT_WEB_SCRAPER_AUTO_UNINSTALL -eq "1") { Write-Host "$question yes (automatic)"; return $true }
    if (-not [Environment]::UserInteractive -or [Console]::IsInputRedirected) { return $false }
    $answer = Read-Host "$question [Y/n]"
    return -not ($answer -match "^\s*n(o)?\s*$")
}

# Everything that changes the registry or the desktop, or runs a program of its own, goes through
# these, so tests can replace them.
function Invoke-Uv { & (Join-Path $toolBin "uv.exe") @args }
function Invoke-Playwright([string]$python) { & $python -m playwright uninstall }
function Get-SavedVariables([string]$scope) { [Environment]::GetEnvironmentVariables($scope) }
function Remove-SavedVariable([string]$name, [string]$scope) { [Environment]::SetEnvironmentVariable($name, $null, $scope) }
function Get-UserPath {
    $key = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey("Environment")
    if (-not $key) { return "" }
    try { return [string]$key.GetValue("Path", "", "DoNotExpandEnvironmentNames") } finally { $key.Close() }
}
function Set-UserPath([string]$value) {
    # Written straight to the registry to keep its type (entries like %USERPROFILE%\... stay working).
    $key = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey("Environment", $true)
    try {
        $kind = [Microsoft.Win32.RegistryValueKind]::ExpandString
        try { $kind = $key.GetValueKind("Path") } catch { }
        $key.SetValue("Path", $value, $kind)
    } finally { $key.Close() }
    # Tells open programs (Explorer, new terminals) that the environment changed.
    [Environment]::SetEnvironmentVariable("INTELLIGENT_WEB_SCRAPER_PATH_CHANGED", $null, "User")
}
function Get-DesktopDir { [Environment]::GetFolderPath("Desktop") }

function Remove-Paths([string[]]$paths) {
    foreach ($path in $paths) {
        if (-not $path -or -not (Test-Path -LiteralPath $path)) { continue }
        try { Remove-Item -LiteralPath $path -Recurse -Force -ErrorAction Stop; Write-Host "Deleted $path" }
        catch { Write-Warning "Could not delete $path : $($_.Exception.Message)" }
    }
}

function Get-ToolDir {
    if (-not (Test-Command uv)) { return "" }
    return ((uv tool dir 2>$null) | Out-String).Trim()
}

# Chromium first: Playwright (inside the app's own Python) knows which browsers it downloaded.
function Remove-Browsers {
    $browsers = if ($env:PLAYWRIGHT_BROWSERS_PATH) { $env:PLAYWRIGHT_BROWSERS_PATH } else { Join-Path $env:LOCALAPPDATA "ms-playwright" }
    if (-not (Test-Path -LiteralPath (Join-Path $browsers ".links"))) {
        Write-Host "Chromium: none was downloaded (or it lives inside the app and goes with it)."
        return
    }
    $dir = Get-ToolDir
    $python = if ($dir) { Join-Path $dir "intelligent-web-scraper\Scripts\python.exe" } else { "" }
    if (-not $python -or -not (Test-Path -LiteralPath $python)) {
        Write-Host "Chromium: the app's Python was not found, so there is no Chromium of its own to remove."
        return
    }
    Write-Host "Removing the Chromium downloaded for IntelligentWebScraper (kept if another Playwright program uses it)..."
    Invoke-Playwright $python
    if ($LASTEXITCODE -ne 0) { Write-Warning "Could not remove Chromium (exit code $LASTEXITCODE)." }
}

function Remove-Completions {
    $docs = [Environment]::GetFolderPath("MyDocuments")
    if ($docs) {
        foreach ($rel in "PowerShell\Microsoft.PowerShell_profile.ps1", "WindowsPowerShell\Microsoft.PowerShell_profile.ps1") {
            $prof = Join-Path $docs $rel
            if (-not (Test-Path -LiteralPath $prof)) { continue }
            $raw = Get-Content -LiteralPath $prof -Raw -ErrorAction SilentlyContinue
            if ($raw -and $raw -match "# >>> intelligent-web-scraper completion >>>") {
                $cleaned = [regex]::Replace($raw, "(?ms)\r?\n?# >>> intelligent-web-scraper completion >>>.*?# <<< intelligent-web-scraper completion <<<\r?\n?", "")
                [IO.File]::WriteAllText($prof, $cleaned, [System.Text.UTF8Encoding]::new($false))
                Write-Host "Removed intelligent-web-scraper completion block from $prof"
            }
        }
    }
    Remove-Paths @((Join-Path $env:LOCALAPPDATA "intelligent-web-scraper\completions"))
}

function Remove-App {
    $exe = Join-Path $toolBin "intelligent-web-scraper.exe"
    $exe2 = Join-Path $toolBin "intelligentWebScraper.exe"
    if (Test-Command uv) {
        Write-Host "Removing the intelligent-web-scraper command..."
        uv tool uninstall intelligent-web-scraper
    }
    if (Test-Path -LiteralPath $exe) {
        Remove-Paths @($exe)
        if (Test-Path -LiteralPath $exe) {
            Write-Warning "intelligent-web-scraper is still running. Close it (its window, or Ctrl+C) and run this again."
        }
    }
    $toRemove = @($exe2)
    $desktop = Get-DesktopDir
    if ($desktop) { $toRemove += (Join-Path $desktop "IntelligentWebScraper.lnk") }
    Remove-Paths $toRemove
    Remove-Completions
}

function Remove-Data {
    $custom = $env:INTELLIGENT_WEB_SCRAPER_HOME
    if (-not $custom) { $custom = (Get-SavedVariables "User")["INTELLIGENT_WEB_SCRAPER_HOME"] }
    if ($custom) {
        Write-Host "Your data folder $custom was chosen with INTELLIGENT_WEB_SCRAPER_HOME; it may hold other files, so it is left as it is. Delete it yourself if you no longer need it."
    }
    $crawlBase = if ($env:CRAWL4_AI_BASE_DIRECTORY) { $env:CRAWL4_AI_BASE_DIRECTORY } else { $env:USERPROFILE }
    $found = @((Join-Path $env:LOCALAPPDATA "intelligent-web-scraper"), (Join-Path $crawlBase ".crawl4ai")) |
        Where-Object { Test-Path -LiteralPath $_ }
    if (-not $found) { return }
    if (Confirm-Step "Delete your scrape history, saved site recipes, AI choice and page cache ($($found -join ', '))?") {
        Remove-Paths $found
    } else {
        Write-Host "Kept: $($found -join ', ')"
    }
}

function Remove-SavedEnvironmentVariables {
    foreach ($scope in "User", "Machine") {
        $names = @((Get-SavedVariables $scope).Keys | Where-Object { $_ -like "$envPrefix*" } | Sort-Object)
        foreach ($name in $names) {
            try {
                Remove-SavedVariable $name $scope
                Write-Host "Removed the environment variable $name ($scope)."
            } catch {
                Write-Warning "Could not remove the environment variable $name ($scope). Run this again as administrator."
            }
        }
    }
}

function Remove-ClaudeCli {
    $exe = Join-Path $toolBin "claude.exe"
    $versions = Join-Path $env:USERPROFILE ".local\share\claude"
    if (-not (Test-Path -LiteralPath $exe) -and -not (Test-Path -LiteralPath $versions)) {
        if (Test-Command claude) {
            Write-Host "The Claude CLI at $((Get-Command claude).Source) was not installed by install.ps1; remove it with the tool that installed it."
        }
        return
    }
    if (-not (Confirm-Step "Remove the Claude CLI too? Other programs, like Claude Code, may use it.")) {
        Write-Host "Kept the Claude CLI."
        return
    }
    Remove-Paths @($exe, $versions)
    Write-Host "Your Claude settings and login ($env:USERPROFILE\.claude, $env:USERPROFILE\.claude.json) were kept; delete them too if you want them gone."
}

# The Codex CLI as its official installer leaves it: the program in %LOCALAPPDATA%\Programs\OpenAI\Codex
# (its bin folder on your PATH) and in %USERPROFILE%\.codex\packages.
function Remove-CodexCli {
    $dir = Join-Path $env:LOCALAPPDATA "Programs\OpenAI\Codex"
    $packages = Join-Path $env:USERPROFILE ".codex\packages\standalone"
    if (-not (Test-Path -LiteralPath $dir) -and -not (Test-Path -LiteralPath $packages)) {
        if (Test-Command codex) {
            Write-Host "The Codex CLI at $((Get-Command codex).Source) was not installed by install.ps1; remove it with the tool that installed it."
        }
        return
    }
    if (-not (Confirm-Step "Remove the Codex CLI too? Other programs, like the Codex app, may use it.")) {
        Write-Host "Kept the Codex CLI."
        return
    }
    Remove-Paths @($dir, $packages)
    $bin = Join-Path $dir "bin"
    $entries = @((Get-UserPath) -split ";" | Where-Object { $_ })
    $keep = @($entries | Where-Object { [Environment]::ExpandEnvironmentVariables($_).TrimEnd("\") -ne $bin })
    if ($keep.Count -ne $entries.Count) { Set-UserPath ($keep -join ";") }
    Write-Host "Your Codex settings and login ($env:USERPROFILE\.codex) were kept; delete them too if you want them gone."
}

function Remove-AgyCli {
    $dir = Join-Path $env:LOCALAPPDATA "agy"
    $binExe = Join-Path $dir "bin\agy.exe"
    $toolExe = Join-Path $toolBin "agy.exe"
    if (-not (Test-Path -LiteralPath $dir) -and -not (Test-Path -LiteralPath $binExe) -and -not (Test-Path -LiteralPath $toolExe)) {
        if (Test-Command agy) {
            Write-Host "The Antigravity CLI at $((Get-Command agy).Source) was not installed by install.ps1; remove it manually."
        }
        return
    }
    if (-not (Confirm-Step "Remove the Antigravity CLI (agy) too? Other programs may use it.")) {
        Write-Host "Kept the Antigravity CLI."
        return
    }
    Remove-Paths @($dir, $toolExe)
    $bin = Join-Path $dir "bin"
    $entries = @((Get-UserPath) -split ";" | Where-Object { $_ })
    $keep = @($entries | Where-Object { [Environment]::ExpandEnvironmentVariables($_).TrimEnd("\") -ne $bin })
    if ($keep.Count -ne $entries.Count) { Set-UserPath ($keep -join ";") }
    Write-Host "Your Antigravity settings and login ($env:USERPROFILE\.gemini) were kept; delete them too if you want them gone."
}

function Remove-Git {
    if (-not (Test-Command git)) { return }
    if (-not (Confirm-Step "Remove Git too? Other programs may use it.")) {
        Write-Host "Kept Git."
        return
    }
    if (Test-Command winget) {
        winget uninstall --id Git.Git -e --silent --accept-source-agreements
        if ($LASTEXITCODE -eq 0) { Write-Host "Git removed."; return }
    }
    # Git for Windows' own uninstaller sits a few folders above git.exe (...\Git\cmd\git.exe).
    $dir = Split-Path -Parent (Get-Command git).Source
    for ($i = 0; $i -lt 3 -and $dir; $i++) {
        $uninstaller = Join-Path $dir "unins000.exe"
        if (Test-Path -LiteralPath $uninstaller) {
            $p = Start-Process $uninstaller -ArgumentList "/VERYSILENT", "/NORESTART", "/SUPPRESSMSGBOXES" -Wait -PassThru
            if ($p.ExitCode -eq 0) { Write-Host "Git removed." } else { Write-Warning "The Git uninstaller exited with code $($p.ExitCode)." }
            return
        }
        $dir = Split-Path -Parent $dir
    }
    Write-Warning "Git at $((Get-Command git).Source) was not installed with Git for Windows' installer; remove it with the tool that installed it."
}

function Remove-Uv {
    $exe = Join-Path $toolBin "uv.exe"
    if (-not (Test-Path -LiteralPath $exe)) {
        if (Test-Command uv) {
            Write-Host "uv at $((Get-Command uv).Source) was not installed by install.ps1; remove it with the tool that installed it."
        }
        return
    }
    $others = @((Invoke-Uv tool list 2>$null) | Where-Object { $_ -match "^[^\s-]" -and $_ -notmatch "^(intelligent-web-scraper |No tools)" } |
        ForEach-Object { ($_ -split "\s+")[0] })
    $note = if ($others) { " These tools it installed would go too: $($others -join ', ')." } else { "" }
    if (-not (Confirm-Step "Remove uv too (with the Python and download cache it keeps)?$note")) {
        Write-Host "Kept uv."
        return
    }
    $pythonDir = ((Invoke-Uv python dir 2>$null) | Out-String).Trim()
    $toolDir = ((Invoke-Uv tool dir 2>$null) | Out-String).Trim()
    Invoke-Uv tool uninstall --all 2>$null | Out-Null
    Invoke-Uv cache clean
    Remove-Paths @($pythonDir, $toolDir)
    Remove-Paths @("uv.exe", "uvx.exe", "uvw.exe" | ForEach-Object { Join-Path $toolBin $_ })
}

# Only when nothing else lives there: the Claude CLI and other tools use the same folder.
function Remove-ToolBinFromPath {
    if ((Test-Path -LiteralPath $toolBin) -and (Get-ChildItem -LiteralPath $toolBin -Force | Select-Object -First 1)) { return }
    Remove-Paths @($toolBin)
    $entries = @((Get-UserPath) -split ";" | Where-Object { $_ })
    $keep = @($entries | Where-Object { [Environment]::ExpandEnvironmentVariables($_).TrimEnd("\") -ne $toolBin.TrimEnd("\") })
    if ($keep.Count -ne $entries.Count) {
        Set-UserPath ($keep -join ";")
        Write-Host "Removed $toolBin from your PATH."
    }
}

function Invoke-Uninstall {
    Write-Host "Uninstalling IntelligentWebScraper..."
    foreach ($step in "Remove-Browsers", "Remove-App", "Remove-Data", "Remove-SavedEnvironmentVariables",
                      "Remove-ClaudeCli", "Remove-CodexCli", "Remove-AgyCli", "Remove-Git", "Remove-Uv", "Remove-ToolBinFromPath") {
        try { & $step } catch { Write-Warning "$step failed: $($_.Exception.Message)" }
    }
    Write-Host ""
    Write-Host "Done. Open a new terminal so the environment changes apply. You can delete this folder ($PSScriptRoot) now."
}

# Lets tests load the functions above without removing anything.
if ($env:INTELLIGENT_WEB_SCRAPER_UNINSTALL_SOURCE_ONLY -eq "1") { return }

Invoke-Uninstall
