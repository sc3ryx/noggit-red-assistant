# Creates a desktop shortcut "NoggitRedAssistant" with the app icon.
# Run from the project folder:  powershell -ExecutionPolicy Bypass -File make_shortcut.ps1
$ErrorActionPreference = "Stop"

$project = Split-Path -Parent $MyInvocation.MyCommand.Path
$bat = Join-Path $project "start_assistant.bat"
$ico = Join-Path $project "assets\assistant.ico"

if (-not (Test-Path $bat)) {
    Write-Error "start_assistant.bat not found next to this script"
    exit 1
}

$desktop = [Environment]::GetFolderPath("Desktop")
$lnk = Join-Path $desktop "NoggitRedAssistant.lnk"

$shell = New-Object -ComObject WScript.Shell
$sc = $shell.CreateShortcut($lnk)
$sc.TargetPath = $bat
$sc.WorkingDirectory = $project
if (Test-Path $ico) { $sc.IconLocation = "$ico,0" }
$sc.Description = "Noggit Red Assistant"
$sc.Save()

Write-Host "Shortcut created: $lnk" -ForegroundColor Green
