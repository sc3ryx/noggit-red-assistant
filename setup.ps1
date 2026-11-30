#Requires -Version 5.1
<#
Setup script for the Noggit Red assistant (Windows).
Default backend is Ollama (free, local). Installs uv, syncs dependencies,
creates a .env template, and checks Ollama.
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
    Set-Content -Path ".env" -Value "NOGGIT_BACKEND=ollama"
    Write-Host "Created .env (backend: Ollama, free and local). No API key needed." -ForegroundColor Yellow
}

Write-Host "Checking Ollama..." -ForegroundColor Cyan
if (Get-Command ollama -ErrorAction SilentlyContinue) {
    $models = ollama list 2>$null
    if ($models -match "qwen2.5:7b-instruct") {
        Write-Host "Ollama model qwen2.5:7b-instruct is ready." -ForegroundColor Green
    } else {
        Write-Host "Ollama is installed, but the model is missing. Download it (~4.7 GB, one time):" -ForegroundColor Yellow
        Write-Host "  ollama pull qwen2.5:7b-instruct"
    }
} else {
    Write-Host "Ollama is not installed. Install it (free, ~2 GB):" -ForegroundColor Yellow
    Write-Host "  1. Download and run https://ollama.com/download/OllamaSetup.exe"
    Write-Host "  2. Then download the model (one time, ~4.7 GB):  ollama pull qwen2.5:7b-instruct"
    Write-Host "  3. Ollama must be running (green llama icon in the tray)."
}

if (Test-Path (Join-Path (Split-Path -Parent $MyInvocation.MyCommand.Path) "make_shortcut.ps1")) {
    try {
        powershell -ExecutionPolicy Bypass -File (Join-Path (Split-Path -Parent $MyInvocation.MyCommand.Path) "make_shortcut.ps1")
    } catch {
        Write-Host "Could not create the desktop shortcut: $_" -ForegroundColor Yellow
    }
}

Write-Host ""
Write-Host "Done. Start the assistant with:" -ForegroundColor Green
Write-Host "  uv run --env-file .env agents chat"
Write-Host "Check the agent without a model:" -ForegroundColor Green
Write-Host "  uv run agents info"
