@echo off
rem Double-click to create desktop shortcuts (NoggitRedAssistant + Update).
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0make_shortcut.ps1"
