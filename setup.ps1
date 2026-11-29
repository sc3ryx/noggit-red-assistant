#Requires -Version 5.1
<#
Setup script for the Noggit Red assistant (Windows).
Installs uv (if needed), syncs dependencies, and creates a .env template.
Run from the project folder:  powershell -ExecutionPolicy Bypass -File setup.ps1
#>

$ErrorActionPreference = "Stop"

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Host "uv not found. Installing uv..." -ForegroundColor Cyan
    powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
    $env:Path = "$env:USERPROFILE\.local\bin;$env:Path"
    if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
        Write-Warning "uv was installed but not found in PATH. Open a new PowerShell window and run this script again."
        exit 1
    }
}

if (-not (Test-Path ".python-version")) { Set-Content -Path ".python-version" -Value "3.12" }

Write-Host "Syncing dependencies (this can take a few minutes on first run)..." -ForegroundColor Cyan
uv sync

if (-not (Test-Path ".env")) {
    Set-Content -Path ".env" -Value "MISTRAL_API_KEY="
    Write-Host "Created .env - open it in Notepad and paste your API key after MISTRAL_API_KEY=" -ForegroundColor Yellow
    Write-Host "  notepad .env"
    Write-Host "Get a key at https://console.mistral.ai/api-keys"
}

Write-Host ""
Write-Host "Done. Start the assistant with:" -ForegroundColor Green
Write-Host "  uv run --env-file .env agents chat"
Write-Host "Check the agent without a model:" -ForegroundColor Green
Write-Host "  uv run agents info"
