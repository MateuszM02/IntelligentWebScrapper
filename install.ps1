# IntelligentWebScraper installer for Windows 10/11.
#
#   git clone https://github.com/MateuszM02/IntelligentWebScrapper
#   powershell -ExecutionPolicy Bypass -File IntelligentWebScrapper\install.ps1
#
# No git yet? Download the repository as a ZIP from GitHub, unzip it and run this script.
#
# Installs uv (if missing), then IntelligentWebScraper into its own isolated Python environment,
# then downloads Chromium for JavaScript-heavy sites. Then it asks which AI to use (Claude, ChatGPT
# or Antigravity), and offers to install Git and that AI's CLI if they are missing, and to log in.
# Safe to re-run to update (git pull first). uninstall.ps1 removes it all again.
#
# Environment variables:
#   INTELLIGENT_WEB_SCRAPER_PROVIDER             claude, chatgpt or antigravity: use it without asking
#   INTELLIGENT_WEB_SCRAPER_SKIP_BROWSER=1       skip the Chromium download
#   INTELLIGENT_WEB_SCRAPER_AUTO_INSTALL=1       install Git / the AI's CLI without asking
#   INTELLIGENT_WEB_SCRAPER_NO_EXTRAS=1          never offer Git / the AI's CLI
#   INTELLIGENT_WEB_SCRAPER_GIT_FORCE_DIRECT=1   download the Git installer instead of using winget
#   INTELLIGENT_WEB_SCRAPER_LLM_INSTALL_CMD      replace the official install command of the AI's CLI

$ErrorActionPreference = "Stop"
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
$toolBin = Join-Path $env:USERPROFILE ".local\bin"

function Test-Command($name) { [bool](Get-Command $name -ErrorAction SilentlyContinue) }

# Make tools installed during this run visible without opening a new terminal.
function Update-SessionPath {
    $sep = [IO.Path]::PathSeparator
    $parts = @($toolBin)
    foreach ($scope in "Machine", "User") {
        $value = [Environment]::GetEnvironmentVariable("Path", $scope)
        if ($value) { $parts += $value -split [regex]::Escape($sep) }
    }
    $parts += $env:PATH -split [regex]::Escape($sep)
    $gitDirs = @()
    if ($env:ProgramFiles) { $gitDirs += (Join-Path $env:ProgramFiles "Git\cmd") }
    if ($env:LOCALAPPDATA) { $gitDirs += (Join-Path $env:LOCALAPPDATA "Programs\Git\cmd") }
    foreach ($dir in $gitDirs) { if (Test-Path $dir) { $parts += $dir } }
    $env:PATH = (($parts | Where-Object { $_ } | Select-Object -Unique) -join $sep)
}

# Yes/no question (default yes). Never blocks when nobody can answer.
function Confirm-Step([string]$question) {
    if ($env:INTELLIGENT_WEB_SCRAPER_AUTO_INSTALL -eq "1") { return $true }
    if (-not [Environment]::UserInteractive -or [Console]::IsInputRedirected) { return $false }
    $answer = Read-Host "$question [Y/n]"
    return -not ($answer -match "^\s*n(o)?\s*$")
}

function Install-Git {
    if ((Test-Command winget) -and $env:INTELLIGENT_WEB_SCRAPER_GIT_FORCE_DIRECT -ne "1") {
        winget install --id Git.Git -e --source winget --silent --accept-package-agreements --accept-source-agreements
        if ($LASTEXITCODE -eq 0) { return }
        Write-Warning "winget could not install Git (exit $LASTEXITCODE); trying the direct download."
    }
    $arch = if ($env:PROCESSOR_ARCHITECTURE -eq "ARM64") { "arm64" } else { "64-bit" }
    $name = $null; $url = $null
    try {
        $headers = @{ "User-Agent" = "intelligent-web-scraper-installer" }
        if ($env:GITHUB_TOKEN) { $headers["Authorization"] = "Bearer $($env:GITHUB_TOKEN)" }   # avoids API rate limits on shared CI machines
        $release = Invoke-RestMethod "https://api.github.com/repos/git-for-windows/git/releases/latest" -Headers $headers
        $asset = $release.assets | Where-Object { $_.name -match "^Git-.*-$arch\.exe$" } | Select-Object -First 1
        if ($asset) { $name = $asset.name; $url = $asset.browser_download_url }
    } catch { Write-Host "(GitHub API unavailable: $($_.Exception.Message); using the release page instead)" }
    if (-not $url) {
        # The 'latest' page redirects to the newest tag, e.g. v2.47.1.windows.2 -> Git-2.47.1.2-64-bit.exe
        $resp = Invoke-WebRequest "https://github.com/git-for-windows/git/releases/latest" -UseBasicParsing
        $final = if ($resp.BaseResponse.ResponseUri) { $resp.BaseResponse.ResponseUri.AbsoluteUri } else { $resp.BaseResponse.RequestMessage.RequestUri.AbsoluteUri }
        if ($final -notmatch "/tag/(v[\d.]+\.windows\.\d+)$") { throw "Could not find the latest Git for Windows release ($final)" }
        $tag = $Matches[1]
        if ($tag -notmatch "^v(\d+\.\d+\.\d+)\.windows\.(\d+)$") { throw "Unexpected Git for Windows tag: $tag" }
        $version = if ($Matches[2] -eq "1") { $Matches[1] } else { "$($Matches[1]).$($Matches[2])" }
        $name = "Git-$version-$arch.exe"
        $url = "https://github.com/git-for-windows/git/releases/download/$tag/$name"
    }
    $file = Join-Path ([IO.Path]::GetTempPath()) $name
    Write-Host "Downloading $name..."
    Invoke-WebRequest $url -OutFile $file -UseBasicParsing
    try {
        $p = Start-Process $file -ArgumentList "/VERYSILENT", "/NORESTART", "/SUPPRESSMSGBOXES" -Wait -PassThru
        if ($p.ExitCode -ne 0) { throw "The Git installer exited with code $($p.ExitCode)" }
    } finally { Remove-Item $file -ErrorAction SilentlyContinue }
}

# The CLI of the chosen AI, with its official install and login commands.
$llmClis = @{
    claude      = @{ Cli = "claude"; Name = "Claude CLI"; Install = "irm https://claude.ai/install.ps1 | iex"; Login = "claude auth login" }
    chatgpt     = @{ Cli = "codex"; Name = "Codex CLI"; Install = "irm https://chatgpt.com/codex/install.ps1 | iex"; Login = "codex login" }
    antigravity = @{ Cli = "agy"; Name = "Antigravity CLI"; Install = "irm https://antigravity.google/cli/install.ps1 | iex"; Login = "agy login" }
}

function Install-Cli($c) {
    if ($env:INTELLIGENT_WEB_SCRAPER_LLM_INSTALL_CMD) {
        $global:LASTEXITCODE = 0
        Invoke-Expression $env:INTELLIGENT_WEB_SCRAPER_LLM_INSTALL_CMD
        if ($LASTEXITCODE -ne 0) { throw "The $($c.Name) installer exited with code $LASTEXITCODE" }
        return
    }
    $tlsCmd = "[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12; " + $c.Install
    powershell -ExecutionPolicy Bypass -NoProfile -Command $tlsCmd
    if ($LASTEXITCODE -ne 0) { throw "The $($c.Name) installer exited with code $LASTEXITCODE" }
}

function Test-CliLoggedIn($c) {
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        if ($c.Cli -eq "codex") { codex login status *> $null; return $LASTEXITCODE -eq 0 }
        if ($c.Cli -eq "agy") { agy login --status *> $null; return $LASTEXITCODE -eq 0 }
        $out = (claude auth status 2>$null) -join ""
        return [bool]($out -match '"loggedIn"\s*:\s*true')
    } catch {
        return $false
    } finally {
        $ErrorActionPreference = $prevEap
    }
}

# $provider: the chosen AI (claude, chatgpt or antigravity).
function Invoke-Extras([string]$provider) {
    if ($env:INTELLIGENT_WEB_SCRAPER_NO_EXTRAS -eq "1") { return }
    if (-not (Test-Command git)) {
        Write-Host ""
        Write-Host "Git is not installed. It is only needed to download updates of IntelligentWebScraper."
        if (Confirm-Step "Install Git now?") {
            try { Install-Git } catch { Write-Warning "Git was not installed: $_" }
            Update-SessionPath
            if (Test-Command git) { Write-Host "Git installed." }
        } else {
            Write-Host "Skipped. Without Git you can update by downloading the ZIP from GitHub again."
        }
    }
    $c = $llmClis[$provider]
    if (-not $c) { return }
    if (-not (Test-Command $c.Cli)) {
        Write-Host ""
        Write-Host "The $($c.Name) is not installed. IntelligentWebScraper uses it once per new website (it uses your subscription)."
        if (Confirm-Step "Install the $($c.Name) now?") {
            try { Install-Cli $c } catch { Write-Warning "$($c.Name) install failed: $_ . Try: $($c.Install)" }
            Update-SessionPath
            if (Test-Command $c.Cli) {
                $prevEap = $ErrorActionPreference
                $ErrorActionPreference = "Continue"
                try { $ver = (& $c.Cli --version 2>$null) -join " " } catch { $ver = "ok" } finally { $ErrorActionPreference = $prevEap }
                Write-Host "$($c.Name) installed: $ver"
            }
        } else {
            Write-Host "Skipped. Install later with: $($c.Install)"
        }
    }
    if ((Test-Command $c.Cli) -and -not (Test-CliLoggedIn $c)) {
        Write-Host ""
        Write-Host "The $($c.Name) is not logged in yet."
        if ($env:INTELLIGENT_WEB_SCRAPER_AUTO_INSTALL -eq "1") {
            Write-Host "Run '$($c.Login)' (it opens your browser) before your first scrape of a new site."
        } elseif (Confirm-Step "Log in now? (opens your browser)") {
            $global:LASTEXITCODE = 0
            try {
                Invoke-Expression $c.Login
                if ($LASTEXITCODE -ne 0) { Write-Warning "Login did not finish. Run '$($c.Login)' later." }
            } catch { Write-Warning "Login did not finish. Run '$($c.Login)' later." }
        } else {
            Write-Host "Skipped. Run '$($c.Login)' before your first scrape of a new site."
        }
    }
}

# The version in this folder (src\intelligent_web_scraper\__init__.py) and the one installed now ("" if none).
function Get-SourceVersion([string]$dir) {
    $line = Select-String -Path ([IO.Path]::Combine($dir, "src", "intelligent_web_scraper", "__init__.py")) -Pattern '^__version__ = "([^"]+)"' | Select-Object -First 1
    if ($line) { return $line.Matches[0].Groups[1].Value }
    return ""
}
function Get-InstalledVersion {
    if (-not (Test-Command intelligent-web-scraper)) { return "" }
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $out = (& intelligent-web-scraper --version 2>$null | Out-String)
    } catch {
        return ""
    } finally {
        $ErrorActionPreference = $prevEap
    }
    if ($out -match 'intelligent-web-scraper\s+(\S+)') { return $Matches[1] }
    return ""
}

# Same version as installed: uv may reuse its cached build. Any other version: IntelligentWebScraper itself is
# rebuilt from this folder, never taken from the cache (its dependencies still come from the cache;
# they are pinned by version, so that is safe).
function Install-IntelligentWebScraper([string]$dir) {
    $new = Get-SourceVersion $dir
    $old = Get-InstalledVersion
    if ($old -and $old -eq $new) {
        Write-Host "Installing IntelligentWebScraper $new (already installed: reusing the cached build)..."
        uv tool install --force --python 3.12 "$dir"
    } else {
        $was = if ($old) { $old } else { "none" }
        Write-Host "Installing IntelligentWebScraper $new (installed: $was; building it fresh, without the cache)..."
        uv tool install --force --reinstall-package intelligent-web-scraper --refresh-package intelligent-web-scraper --python 3.12 "$dir"
    }
    if ($LASTEXITCODE -ne 0) { throw "uv tool install failed" }
}

function Install-Completions([string]$dir) {
    $src = [IO.Path]::Combine($dir, "src", "intelligent_web_scraper", "completions", "intelligent-web-scraper-completer.ps1")
    if (-not (Test-Path -LiteralPath $src)) { return }
    $compDir = Join-Path $env:LOCALAPPDATA "intelligent-web-scraper\completions"
    New-Item -ItemType Directory -Force -Path $compDir | Out-Null
    $dst = Join-Path $compDir "intelligent-web-scraper-completer.ps1"
    Copy-Item -LiteralPath $src -Destination $dst -Force

    $docs = [Environment]::GetFolderPath("MyDocuments")
    if (-not $docs) { return }
    $profiles = @(
        (Join-Path $docs "PowerShell\Microsoft.PowerShell_profile.ps1"),
        (Join-Path $docs "WindowsPowerShell\Microsoft.PowerShell_profile.ps1")
    )
    $dstEsc = $dst -replace "'", "''"
    $block = "`n# >>> intelligent-web-scraper completion >>>`nif (Test-Path -LiteralPath '$dstEsc') { . '$dstEsc' }`n# <<< intelligent-web-scraper completion <<<`n"
    foreach ($prof in $profiles) {
        $pDir = Split-Path -Parent $prof
        if (-not (Test-Path -LiteralPath $pDir)) {
            if ($prof -like "*\WindowsPowerShell\*") { New-Item -ItemType Directory -Force -Path $pDir | Out-Null }
            else { continue }
        }
        $raw = if (Test-Path -LiteralPath $prof) { Get-Content -LiteralPath $prof -Raw -ErrorAction SilentlyContinue } else { "" }
        if ($null -eq $raw) { $raw = "" }
        $cleaned = [regex]::Replace($raw, "(?ms)\r?\n?# >>> intelligent-web-scraper completion >>>.*?# <<< intelligent-web-scraper completion <<<\r?\n?", "")
        [IO.File]::WriteAllText($prof, ($cleaned.TrimEnd() + $block), [System.Text.UTF8Encoding]::new($false))
    }
}

# Lets tests load the functions above without installing anything.
if ($env:INTELLIGENT_WEB_SCRAPER_INSTALL_SOURCE_ONLY -eq "1") { return }

$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$prevVer = Get-InstalledVersion
$newVer = Get-SourceVersion $here

if (-not (Test-Command uv)) {
    Write-Host "Installing uv (Python package manager)..."
    powershell -ExecutionPolicy ByPass -NoProfile -Command "[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12; irm https://astral.sh/uv/install.ps1 | iex"
    Update-SessionPath
}
if (-not (Test-Command uv)) {
    throw "uv was installed but is not on PATH yet. Open a new terminal and run this script again."
}

Install-IntelligentWebScraper $here
uv tool update-shell | Out-Null
$env:PATH = "$toolBin;$env:PATH"
Install-Completions $here

$prevEap = $ErrorActionPreference
$ErrorActionPreference = "Continue"
try {
    $tdir = ((uv tool dir 2>$null) | Out-String).Trim()
    $appPy = if ($tdir) { Join-Path $tdir "intelligent-web-scraper\Scripts\python.exe" } else { "" }
    if ($appPy -and (Test-Path -LiteralPath $appPy)) {
        & $appPy -c "import sys; from pathlib import Path; from intelligent_web_scraper import updates; f = Path(sys.argv[1]); ov, nv = sys.argv[2], sys.argv[3]; m = updates.read_install_metadata(); updates.record_install_metadata(f, nv); ns = updates.parse_release_notes(f / 'CHANGELOG.md', ov, nv); print('What\'s new:') if ns else None; [print(f'  - {x}') for x in ns]" "$here" "$prevVer" "$newVer" 2>$null
    }
} catch {} finally {
    $ErrorActionPreference = $prevEap
}

if ($env:INTELLIGENT_WEB_SCRAPER_SKIP_BROWSER -ne "1") {
    intelligent-web-scraper setup
    if ($LASTEXITCODE -ne 0) { Write-Warning "Chromium download failed. Retry later with: intelligent-web-scraper setup" }
}

# Optional desktop shortcut (best effort).
try {
    $exe = Join-Path $toolBin "intelligent-web-scraper.exe"
    if (Test-Path $exe) {
        $lnk = Join-Path ([Environment]::GetFolderPath("Desktop")) "IntelligentWebScraper.lnk"
        $sc = (New-Object -ComObject WScript.Shell).CreateShortcut($lnk)
        $sc.TargetPath = $exe
        $sc.Arguments = "serve"
        $sc.Description = "IntelligentWebScraper"
        $sc.Save()
    }
} catch { Write-Host "(Skipped desktop shortcut: $_)" }

# Which AI to use: INTELLIGENT_WEB_SCRAPER_PROVIDER, else an earlier choice, else it asks.
Write-Host ""
intelligent-web-scraper provider --setup
Invoke-Extras ((intelligent-web-scraper provider --show) -join "").Trim()

Write-Host ""
intelligent-web-scraper doctor
Write-Host ""
Write-Host "Done. Start it with:  intelligent-web-scraper   (opens http://127.0.0.1:8765)"
