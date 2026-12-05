@echo off
REM ArmLab launcher: double-click to start (opens the browser).
REM Extra arguments are passed through, e.g.  start.bat --sim   or   start.bat --port COM15
cd /d "%~dp0"
python -m server.app %*
if errorlevel 1 (
  echo.
  echo ArmLab stopped with an error. Read the message above.
  pause
)
