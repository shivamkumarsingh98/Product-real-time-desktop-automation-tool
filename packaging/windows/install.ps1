# DeskPilot One-Line Windows Installer (PowerShell)
# Usage: irm https://github.com/shivamkumarsingh98/Product-real-time-desktop-automation-tool/releases/latest/download/install.ps1 | iex

$ErrorActionPreference = "Stop"

$Repo = if ($env:DESKPILOT_REPO) { $env:DESKPILOT_REPO } else { "shivamkumarsingh98/Product-real-time-desktop-automation-tool" }
$InstallerUrl = "https://github.com/$Repo/releases/latest/download/DeskPilot-Setup.exe"
$TmpInstaller = Join-Path $env:TEMP "DeskPilot-Setup.exe"

Write-Host "=== DeskPilot Installer ===" -ForegroundColor Cyan

if ($Repo -eq "<OWNER>/<REPO>") {
    Write-Host "ERROR: Set DESKPILOT_REPO (e.g. 'username/deskpilot') or update `$Repo in install.ps1 before hosting." -ForegroundColor Red
    exit 1
}

Write-Host "Downloading DeskPilot-Setup.exe from $InstallerUrl ..."
Invoke-WebRequest -Uri $InstallerUrl -OutFile $TmpInstaller -UseBasicParsing

if ($env:DESKPILOT_SHA256) {
    $Actual = (Get-FileHash -Path $TmpInstaller -Algorithm SHA256).Hash
    if ($Actual.ToUpper() -ne $env:DESKPILOT_SHA256.Trim().ToUpper()) {
        Remove-Item $TmpInstaller -Force -ErrorAction SilentlyContinue
        Write-Host "ERROR: SHA256 mismatch! Expected $($env:DESKPILOT_SHA256), got $Actual" -ForegroundColor Red
        exit 1
    }
    Write-Host "SHA256 verified OK." -ForegroundColor Green
}

Write-Host "Installing DeskPilot silently..."
Start-Process -FilePath $TmpInstaller -ArgumentList "/SILENT", "/NORESTART" -Wait

Remove-Item $TmpInstaller -Force -ErrorAction SilentlyContinue
Write-Host "Done! Open a new terminal and run: deskpilot setup" -ForegroundColor Green
