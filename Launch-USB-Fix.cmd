@echo off
cd /d "%~dp0"
if exist "release\0.5.11\win-unpacked\Controller Mapping.exe" (
  start "" "%~dp0release\0.5.11\win-unpacked\Controller Mapping.exe"
  exit /b 0
)
echo USB session fix 0.5.11 has not been packaged in this workspace.
pause
exit /b 1
