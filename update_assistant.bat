@echo off
setlocal
cd /d "%~dp0"
title Noggit Red Assistant - Update

echo Updating Noggit Red Assistant...
echo.

for /f "delims=" %%b in ('git rev-parse --abbrev-ref HEAD 2^>nul') do set "BRANCH=%%b"
if not defined BRANCH (
  echo [!] This is not a git repository - cannot update. Re-download the project folder.
  goto done
)

if /i not "%BRANCH%"=="main" (
  echo Note: repo is on branch "%BRANCH%", switching to "main" for the update...
  git checkout main
  if errorlevel 1 (
    echo.
    echo [!] Could not switch to "main" - local changes on "%BRANCH%" are in the way.
    echo     Keep them with:  git stash
    echo     Then run this update again.
    goto done
  )
)

git pull
if errorlevel 1 (
  echo.
  echo [!] git pull failed. Run "git pull" manually from the project folder to see the
  echo     exact reason - network problems or local edits conflicting with the update.
)

:done
echo.
echo Update finished. Restart the assistant if it was running.
pause
