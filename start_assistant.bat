@echo off
rem Noggit Red Assistant launcher
cd /d "%~dp0"
set "UV=%USERPROFILE%\.local\bin\uv.exe"
if not exist "%UV%" set "UV=uv"
if not exist ".env" (
  echo First run: installing dependencies...
  "%UV%" sync
  echo NOGGIT_BACKEND=ollama> .env
)
"%UV%" run --env-file .env python app.py
pause
