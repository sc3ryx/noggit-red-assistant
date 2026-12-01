# Creates desktop shortcuts with the app icon:
#   NoggitRedAssistant          - starts the assistant (start_assistant.bat)
#   NoggitRedAssistant Update   - updates via git pull (update_assistant.bat)
# Run from the project folder:  powershell -ExecutionPolicy Bypass -File make_shortcut.ps1
# Or just double-click make_shortcut.bat - it runs this script without policy issues.
$ErrorActionPreference = "Stop"
$project = Split-Path -Parent $MyInvocation.MyCommand.Path
$ico = Join-Path $project "assets\assistant.ico"

function New-Shortcut([string]$Name, [string]$Target, [string]$Description) {
    if (-not (Test-Path $Target)) {
        Write-Warning ("{0}: target not found: {1} - skipped" -f $Name, $Target)
        return
    }
    $desktop = [Environment]::GetFolderPath("Desktop")
    $lnk = Join-Path $desktop "$Name.lnk"
    $shell = New-Object -ComObject WScript.Shell
    $sc = $shell.CreateShortcut($lnk)
    $sc.TargetPath = $Target
    $sc.WorkingDirectory = $project
    if (Test-Path $ico) { $sc.IconLocation = "$ico,0" }
    $sc.Description = $Description
    $sc.Save()
    Write-Host ("Shortcut created: {0}" -f $lnk) -ForegroundColor Green
}

try {
    Unblock-File $MyInvocation.MyCommand.Path -ErrorAction SilentlyContinue
    New-Shortcut "NoggitRedAssistant" (Join-Path $project "start_assistant.bat") "Noggit Red Assistant"
    New-Shortcut "NoggitRedAssistant Update" (Join-Path $project "update_assistant.bat") "Update Noggit Red Assistant (git pull)"
} catch {
    Write-Host ""
    Write-Host ("[!] ERROR: {0}" -f $_.Exception.Message) -ForegroundColor Red
} finally {
    Write-Host ""
    Read-Host "Done. Press Enter to close this window"
}
