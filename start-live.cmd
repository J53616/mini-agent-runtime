@echo off
setlocal
cd /d "%~dp0"
set "UV=uv"
if exist ".bootstrap\bin\uv.exe" set "UV=.bootstrap\bin\uv.exe"
if not exist ".env" (
  echo Copy .env.example to .env and fill in LLM_API_KEY.
  pause
  exit /b 1
)
echo Open http://127.0.0.1:8001/ in your browser. Press Ctrl+C to stop.
"%UV%" run --frozen --env-file .env python -m miniagent.main --live --port 8001 --db miniagent-live.db
if errorlevel 1 pause
