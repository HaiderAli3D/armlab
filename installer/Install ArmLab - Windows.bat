@echo off
setlocal
title ArmLab installer
REM ArmLab one-click installer for Windows.
REM Double-click this file AFTER extracting the zip. It installs ArmLab for this
REM user only (no admin rights), adds an "ArmLab" shortcut to the Desktop and
REM Start menu, then starts ArmLab in your browser.
REM All the work happens in setup\install-windows.ps1.

cd /d "%~dp0"
if not exist "%~dp0app\server\app.py" goto notextracted
if not exist "%~dp0setup\install-windows.ps1" goto notextracted

if not defined ARMLAB_INSTALL_DIR set "ARMLAB_INSTALL_DIR=%LOCALAPPDATA%\ArmLab"

REM Remove the "downloaded from the internet" mark from the setup script, and spot
REM laptops where Group Policy only allows signed scripts (Bypass cannot override it).
set "ARMLAB_PS1=%~dp0setup\install-windows.ps1"
powershell.exe -NoProfile -Command "Get-ChildItem -LiteralPath $env:ARMLAB_PS1 | Unblock-File" >nul 2>&1
powershell.exe -NoProfile -Command "if ((Get-ExecutionPolicy) -eq 'AllSigned') { exit 3 }"
if errorlevel 3 goto lockeddown

powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup\install-windows.ps1"
if errorlevel 1 goto failed

if defined ARMLAB_NO_LAUNCH goto done
echo.
echo  Starting ArmLab. Your browser will open in a moment.
echo  Keep this window open while you use ArmLab. Close it to stop ArmLab.
echo  Next time, just double-click "ArmLab" on your Desktop.
echo.
REM Started by "Update now" in ArmLab: that browser page is still open and reloads itself.
if defined ARMLAB_UPDATE (
  call "%ARMLAB_INSTALL_DIR%\Start ArmLab.bat" --no-browser
) else (
  call "%ARMLAB_INSTALL_DIR%\Start ArmLab.bat"
)
goto done

:notextracted
echo.
echo  ============================================================
echo   Please EXTRACT the zip first.
echo.
echo   Right-click the ArmLab-Installer zip, choose "Extract All...",
echo   open the extracted folder, then double-click
echo   "Install ArmLab - Windows" again.
echo  ============================================================
echo.
if not defined ARMLAB_NO_PAUSE pause
exit /b 2

:lockeddown
echo.
echo  ============================================================
echo   This laptop is locked down by its school or company, so it
echo   only runs signed scripts and ArmLab cannot be installed.
echo   Please ask a workshop helper (or use another laptop).
echo  ============================================================
echo.
if not defined ARMLAB_NO_PAUSE pause
exit /b 3

:failed
echo.
echo  ============================================================
echo   The ArmLab install did not finish. Read the message above,
echo   check the wifi, then double-click the installer again.
echo   If it still fails, ask a workshop helper.
echo  ============================================================
echo.
if not defined ARMLAB_NO_PAUSE pause
exit /b 1

:done
endlocal
exit /b 0
