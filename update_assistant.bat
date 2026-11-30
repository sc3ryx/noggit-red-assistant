@echo off
setlocal
cd /d "%~dp0"
title Noggit Red Assistant - Update

echo Updating Noggit Red Assistant...
echo.
git pull
if errorlevel 1 (
  echo.
  echo [!] git pull failed. Check your internet connection or run it manually from the project folder.
)
echo.
echo Update finished. Restart the assistant if it was running.
pause
