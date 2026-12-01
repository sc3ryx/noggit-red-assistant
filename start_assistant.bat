@echo off
setlocal
cd /d "%~dp0"
title Noggit Red Assistant

rem Keep the model loaded in RAM so replies stay fast
if not defined OLLAMA_KEEP_ALIVE (
  setx OLLAMA_KEEP_ALIVE 2h >nul
  set "OLLAMA_KEEP_ALIVE=2h"
)

rem Speed settings for Ollama: flash attention + compact KV cache + sane context
if not defined OLLAMA_FLASH_ATTENTION (
  setx OLLAMA_FLASH_ATTENTION 1 >nul
  set "OLLAMA_FLASH_ATTENTION=1"
)
if not defined OLLAMA_KV_CACHE_TYPE (
  setx OLLAMA_KV_CACHE_TYPE q8_0 >nul
  set "OLLAMA_KV_CACHE_TYPE=q8_0"
)
if not defined OLLAMA_CONTEXT_LENGTH (
  setx OLLAMA_CONTEXT_LENGTH 16384 >nul
  set "OLLAMA_CONTEXT_LENGTH=16384"
)
if not defined OLLAMA_NUM_PARALLEL (
  setx OLLAMA_NUM_PARALLEL 1 >nul
  set "OLLAMA_NUM_PARALLEL=1"
)
if not defined OLLAMA_MAX_LOADED_MODELS (
  setx OLLAMA_MAX_LOADED_MODELS 1 >nul
  set "OLLAMA_MAX_LOADED_MODELS=1"
)

where uv >nul 2>nul
if errorlevel 1 (
  echo [!] uv is not installed. Run setup.ps1 first ^(see README.md^).
  pause
  exit /b 1
)

echo Syncing dependencies, please wait...
uv sync
if errorlevel 1 (
  echo [!] Failed to install dependencies. Check your internet connection.
  pause
  exit /b 1
)

if not exist ".env" (
  echo.
  echo === First launch: choose the AI model ===
  echo   1. qwen3-coder:30b - best for tool-based map file editing ^(recommended^), needs ~20 GB
  echo   2. qwen3:30b-a3b   - smart general model, needs ~20 GB
  echo   3. qwen2.5:14b     - faster, needs ~10 GB
  echo   4. qwen2.5:7b      - fastest, needs ~5 GB
  echo.
  choice /c 1234 /n /m "Type 1, 2, 3 or 4 and press Enter: "
  if errorlevel 4 (set "MODEL=qwen2.5:7b-instruct") else if errorlevel 3 (set "MODEL=qwen2.5:14b-instruct") else if errorlevel 2 (set "MODEL=qwen3:30b-a3b") else (set "MODEL=qwen3-coder:30b")
  > .env echo NOGGIT_BACKEND=ollama
  >> .env echo NOGGIT_MODEL=%MODEL%
  echo.
  echo Model %MODEL% saved to .env - you can change it there anytime.
  echo.
)

for /f "usebackq tokens=1,2 delims==" %%a in (".env") do (
  if /i "%%a"=="NOGGIT_MODEL" set "MODEL=%%b"
)

where ollama >nul 2>nul
if errorlevel 1 goto :skip_ollama
if "%MODEL%"=="" goto :skip_ollama
ollama list 2>nul | findstr /c:"%MODEL%" >nul
if errorlevel 1 (
  echo.
  echo [!] Model "%MODEL%" is not downloaded yet.
  choice /c yn /n /m "Download it now with ollama pull? [Y/N]: "
  if not errorlevel 2 (
    ollama pull %MODEL%
  ) else (
    echo Skipping. You can download later: ollama pull %MODEL%
    pause
  )
)
:skip_ollama

uv run --env-file .env python desktop_app.py
pause
