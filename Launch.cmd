@echo off
cd /d "%~dp0"
if exist "release\0.5.19\win-unpacked\Controller Mapping.exe" (
  start "" "%~dp0release\0.5.19\win-unpacked\Controller Mapping.exe"
  exit /b 0
)
if exist "release\0.5.18\win-unpacked\Controller Mapping.exe" (
  start "" "%~dp0release\0.5.18\win-unpacked\Controller Mapping.exe"
  exit /b 0
)
if exist "release\0.5.17\win-unpacked\Controller Mapping.exe" (
  start "" "%~dp0release\0.5.17\win-unpacked\Controller Mapping.exe"
  exit /b 0
)
if exist "release\0.5.16\win-unpacked\Controller Mapping.exe" (
  start "" "%~dp0release\0.5.16\win-unpacked\Controller Mapping.exe"
  exit /b 0
)
if exist "release\0.5.15\win-unpacked\Controller Mapping.exe" (
  start "" "%~dp0release\0.5.15\win-unpacked\Controller Mapping.exe"
  exit /b 0
)
if exist "release\0.5.14\win-unpacked\Controller Mapping.exe" (
  start "" "%~dp0release\0.5.14\win-unpacked\Controller Mapping.exe"
  exit /b 0
)
if exist "release\0.5.13\win-unpacked\Controller Mapping.exe" (
  start "" "%~dp0release\0.5.13\win-unpacked\Controller Mapping.exe"
  exit /b 0
)
if exist "release\0.5.12\win-unpacked\Controller Mapping.exe" (
  start "" "%~dp0release\0.5.12\win-unpacked\Controller Mapping.exe"
  exit /b 0
)
if exist "release\0.5.10\win-unpacked\Controller Mapping.exe" (
  start "" "%~dp0release\0.5.10\win-unpacked\Controller Mapping.exe"
  exit /b 0
)
if exist "release\0.5.9\win-unpacked\Controller Mapping.exe" (
  start "" "%~dp0release\0.5.9\win-unpacked\Controller Mapping.exe"
  exit /b 0
)
if exist "release\0.5.8\win-unpacked\Controller Mapping.exe" (
  start "" "%~dp0release\0.5.8\win-unpacked\Controller Mapping.exe"
  exit /b 0
)
if exist "node_modules\electron\dist\electron.exe" if exist "dist\index.html" if exist ".venv\Scripts\python.exe" (
  start "" "%~dp0node_modules\electron\dist\electron.exe" "%~dp0."
  exit /b 0
)
echo Install release\0.5.19\Controller-Mapping-0.5.19-Setup.exe to use the desktop app.
echo For source development, run setup.cmd, npm ci, and npm run build first.
echo Launch-Tk.cmd opens the legacy Python panel.
pause
exit /b 1
