@echo off
cd /d "%~dp0"
where uv >nul 2>nul
if errorlevel 1 (
  echo Install Python 3.11 or newer and uv, then run setup.cmd again.
  pause
  exit /b 1
)
uv venv .venv --python python --allow-existing
if errorlevel 1 exit /b 1
uv pip sync --python ".venv\Scripts\python.exe" requirements.lock
if errorlevel 1 exit /b 1
uv pip install --python ".venv\Scripts\python.exe" --no-deps -e .
if errorlevel 1 exit /b 1
echo Ready. Double-click Launch.cmd.
pause
