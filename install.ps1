# MM-Scraper installer for Windows 10/11.
#
#   git clone https://github.com/MateuszM02/MyMobileApps
#   powershell -ExecutionPolicy Bypass -File MyMobileApps\MM-Scraper\install.ps1
#
# Installs uv (if missing), then MM-Scraper into its own isolated Python environment,
# then downloads Chromium for JavaScript-heavy sites. Safe to re-run to update
# (git pull first). Set MM_SCRAPER_SKIP_BROWSER=1 to skip the Chromium download.

$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$toolBin = Join-Path $env:USERPROFILE ".local\bin"

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Host "Installing uv (Python package manager)..."
    powershell -ExecutionPolicy ByPass -NoProfile -Command "irm https://astral.sh/uv/install.ps1 | iex"
    $env:Path = "$toolBin;$env:Path"
}
if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    throw "uv was installed but is not on PATH yet. Open a new terminal and run this script again."
}

Write-Host "Installing MM-Scraper..."
uv tool install --force --python 3.12 "$here"
if ($LASTEXITCODE -ne 0) { throw "uv tool install failed" }
uv tool update-shell | Out-Null
$env:Path = "$toolBin;$env:Path"

if ($env:MM_SCRAPER_SKIP_BROWSER -ne "1") {
    mm-scraper setup
    if ($LASTEXITCODE -ne 0) { Write-Warning "Chromium download failed. Retry later with: mm-scraper setup" }
}

# Optional desktop shortcut (best effort).
try {
    $exe = Join-Path $toolBin "mm-scraper.exe"
    if (Test-Path $exe) {
        $lnk = Join-Path ([Environment]::GetFolderPath("Desktop")) "MM-Scraper.lnk"
        $sc = (New-Object -ComObject WScript.Shell).CreateShortcut($lnk)
        $sc.TargetPath = $exe
        $sc.Arguments = "serve"
        $sc.Description = "MM-Scraper"
        $sc.Save()
    }
} catch { Write-Host "(Skipped desktop shortcut: $_)" }

Write-Host ""
mm-scraper doctor
Write-Host ""
Write-Host "Done. Start it with:  mm-scraper   (opens http://127.0.0.1:8765)"
if (-not (Get-Command claude -ErrorAction SilentlyContinue)) {
    Write-Host "Note: the Claude CLI is not installed. It is needed once per new website."
    Write-Host "      Install it (npm install -g @anthropic-ai/claude-code), then run 'claude' once to log in."
}
