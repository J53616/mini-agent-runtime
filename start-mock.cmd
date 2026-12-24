@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  uv sync --frozen
  if errorlevel 1 (
    echo Install uv and Python 3.11+ first. See README.md.
    pause
    exit /b 1
  )
)
echo Open http://127.0.0.1:8000/ in your browser. Press Ctrl+C to stop.
".venv\Scripts\python.exe" -m miniagent.main --mock
if errorlevel 1 pause
