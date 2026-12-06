# ArmLab installer for Windows (called by "Install ArmLab - Windows.bat").
# Works on Windows PowerShell 5.1. No admin rights needed: everything goes into
# the install folder (default %LOCALAPPDATA%\ArmLab).
#
# Environment overrides (for testing):
#   ARMLAB_INSTALL_DIR        install folder
#   ARMLAB_DESKTOP_DIR        where to put the Desktop shortcut
#   ARMLAB_NO_START_MENU      skip the Start menu shortcut
#   ARMLAB_FORCE_UV_DOWNLOAD  ignore a uv already on PATH
#   ARMLAB_NO_STOP            do not close an ArmLab that is already running

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

$Here = Split-Path -Parent $PSScriptRoot          # the extracted ArmLab-Installer folder
$Src = Join-Path $Here 'app'
$Install = $env:ARMLAB_INSTALL_DIR
if (-not $Install) { $Install = Join-Path $env:LOCALAPPDATA 'ArmLab' }

function Step($n, $text) { Write-Host ""; Write-Host " [$n/5] $text" -ForegroundColor Cyan }
function Fail($text) { Write-Host ""; Write-Host " ERROR: $text" -ForegroundColor Red; exit 1 }

# Run a native program and return its exit code. uv writes progress to stderr,
# which PowerShell 5.1 would otherwise turn into a terminating error.
function Invoke-Native {
    param([string]$Exe, [string[]]$Arguments)
    $old = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try { & $Exe @Arguments 2>&1 | ForEach-Object { Write-Host "   $_" } }
    finally { $ErrorActionPreference = $old }
    return $LASTEXITCODE
}

Write-Host ""
Write-Host " ArmLab installer" -ForegroundColor Green
Write-Host " Installing to: $Install"

if (-not (Test-Path (Join-Path $Src 'server\app.py'))) {
    Fail "The 'app' folder is missing next to the installer. Extract the whole zip first."
}

# ---------------------------------------------------------------- 1. copy files
Step 1 'Copying ArmLab...'
# An ArmLab that is still running would keep serving the old version.
if (-not $env:ARMLAB_NO_STOP) { & (Join-Path $PSScriptRoot 'stop-armlab.ps1') }
New-Item -ItemType Directory -Force -Path $Install | Out-Null
Copy-Item -Force (Join-Path $PSScriptRoot 'stop-armlab.ps1') (Join-Path $Install 'stop-armlab.ps1')
Unblock-File -Path (Join-Path $Install 'stop-armlab.ps1') -ErrorAction SilentlyContinue
Copy-Item -Force (Join-Path $PSScriptRoot 'armlab.ico') (Join-Path $Install 'armlab.ico')
# ArmLab saves the arm roles (Swap arms) in config.json: remember the old one.
$OldConfig = Join-Path $Install 'config.previous.json'
$CurConfig = Join-Path $Install 'config.json'
if (Test-Path $CurConfig) { Copy-Item -Force $CurConfig $OldConfig }
# /E copies everything and never deletes, so the user's own calibration and
# tricks (which are not in the zip) survive a re-install.
& robocopy.exe $Src $Install /E /R:2 /W:1 /NFL /NDL /NJH /NJS /NP /XD __pycache__ | Out-Null
if ($LASTEXITCODE -ge 8) { Fail "Could not copy the ArmLab files to $Install (robocopy code $LASTEXITCODE). Is ArmLab already running? Close it and try again." }
# The program folders hold no user files: mirror them so files removed from ArmLab
# do not linger after an update.
foreach ($d in 'server', 'web') {
    & robocopy.exe (Join-Path $Src $d) (Join-Path $Install $d) /MIR /R:2 /W:1 /NFL /NDL /NJH /NJS /NP /XD __pycache__ | Out-Null
    if ($LASTEXITCODE -ge 8) { Fail "Could not copy the ArmLab files to $Install (robocopy code $LASTEXITCODE)." }
}

# ---------------------------------------------------------------- 2. uv
Step 2 'Getting the uv tool (downloads Python and packages)...'
$Uv = $null
if (-not $env:ARMLAB_FORCE_UV_DOWNLOAD) {
    $cmd = Get-Command uv.exe -ErrorAction SilentlyContinue
    if ($cmd) { $Uv = $cmd.Source; Write-Host "   Using the uv already on this computer: $Uv" }
}
if (-not $Uv) {
    $UvDir = Join-Path $Install 'uv'
    $candidates = @((Join-Path $UvDir 'uv.exe'), (Join-Path $UvDir 'bin\uv.exe'))
    $Uv = $candidates | Where-Object { Test-Path $_ } | Select-Object -First 1
    if (-not $Uv) {
        Write-Host '   Downloading uv...'
        $env:UV_INSTALL_DIR = $UvDir
        $env:UV_NO_MODIFY_PATH = '1'
        $env:INSTALLER_NO_MODIFY_PATH = '1'
        $code = 1
        foreach ($try in 1..2) {
            $code = Invoke-Native 'powershell.exe' @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-Command',
                "[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor 3072; irm https://astral.sh/uv/install.ps1 | iex")
            $Uv = $candidates | Where-Object { Test-Path $_ } | Select-Object -First 1
            if ($Uv) { break }
            Write-Host '   Download failed, trying again...'
            Start-Sleep -Seconds 3
        }
        if (-not $Uv) { Fail 'Could not download uv. Check the internet connection and try again. On a school or work laptop, security software may be blocking the download: ask a helper.' }
    }
    Write-Host "   uv ready: $Uv"
}

# ---------------------------------------------------------------- 3. python + packages
Step 3 'Setting up Python (first time: downloads about 40 MB)...'
$env:UV_PYTHON_INSTALL_DIR = Join-Path $Install 'python'
# Always use a Python that uv downloads into the install folder, so ArmLab does
# not depend on (or break with) whatever Python the laptop already has.
$env:UV_PYTHON_PREFERENCE = 'only-managed'
# Crowded workshop wifi: be patient and retry. Trust the Windows certificate
# store, so laptops with company or school TLS inspection still work.
$env:UV_HTTP_TIMEOUT = '300'
$env:UV_HTTP_RETRIES = '5'
$env:UV_SYSTEM_CERTS = '1'
$Venv = Join-Path $Install '.venv'
$Py = Join-Path $Venv 'Scripts\python.exe'
if (-not (Test-Path $Py)) {
    $code = Invoke-Native $Uv @('venv', '--python', '3.12', $Venv)
    if ($code -ne 0 -or -not (Test-Path $Py)) {
        Write-Host '   Trying again...'
        $code = Invoke-Native $Uv @('venv', '--python', '3.12', $Venv)
    }
    if (-not (Test-Path $Py)) { Fail 'Could not set up Python. Check the internet connection and try again.' }
} else {
    Write-Host '   Python is already set up.'
}

Step 4 'Installing the packages ArmLab needs...'
$Req = Join-Path $Install 'requirements-runtime.txt'
$code = Invoke-Native $Uv @('pip', 'install', '--python', $Py, '-r', $Req)
if ($code -ne 0) {
    Write-Host '   Trying again...'
    Start-Sleep -Seconds 3
    $code = Invoke-Native $Uv @('pip', 'install', '--python', $Py, '-r', $Req)
}
if ($code -ne 0) { Fail 'Could not install the packages. Check the internet connection and try again.' }
$code = Invoke-Native $Py @('-c', 'import serial, fastapi, uvicorn, websockets')
if ($code -ne 0) { Fail 'The packages were installed but Python cannot load them.' }
if (Test-Path $OldConfig) {
    $null = Invoke-Native $Py @((Join-Path $PSScriptRoot 'keep_arm_roles.py'), $OldConfig, $CurConfig)
    Remove-Item -Force $OldConfig -ErrorAction SilentlyContinue
}

# ---------------------------------------------------------------- 5. launchers
Step 5 'Adding the ArmLab shortcuts (Desktop and Start menu)...'
$Launcher = Join-Path $Install 'Start ArmLab.bat'
# Written here (not copied from the zip) so Windows does not show a
# "downloaded file" security warning every time it is opened.
$bat = @(
    '@echo off',
    'title ArmLab',
    'cd /d "%~dp0"',
    'echo Starting ArmLab... your browser will open in a moment.',
    'echo Keep this window open while you use ArmLab. Close it to stop ArmLab.',
    'echo Extra options: --sim (simulated arm)  --port COM5  --http-port 8001',
    'REM Already running? Close it first and start fresh (like ArmLab.exe does).',
    'if not defined ARMLAB_NO_STOP powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0stop-armlab.ps1"',
    '".venv\Scripts\python.exe" -m server.app %*',
    'if errorlevel 1 (',
    '  echo.',
    '  echo ArmLab stopped with an error. Read the message above.',
    '  pause',
    ')'
)
Set-Content -Path $Launcher -Value $bat -Encoding Ascii

function New-Shortcut($Path) {
    $shell = New-Object -ComObject WScript.Shell
    $lnk = $shell.CreateShortcut($Path)
    $lnk.TargetPath = $Launcher
    $lnk.WorkingDirectory = $Install
    $lnk.Description = 'Start ArmLab (SO-101 robot arm)'
    $ico = Join-Path $Install 'armlab.ico'
    if (Test-Path $ico) { $lnk.IconLocation = "$ico,0" }
    else { $lnk.IconLocation = "$env:SystemRoot\System32\shell32.dll,12" }
    $lnk.Save()
}

$Desktop = $env:ARMLAB_DESKTOP_DIR
if (-not $Desktop) { $Desktop = [Environment]::GetFolderPath('Desktop') }
try {
    New-Shortcut (Join-Path $Desktop 'ArmLab.lnk')
    Write-Host "   Desktop shortcut: $(Join-Path $Desktop 'ArmLab.lnk')"
} catch {
    Write-Host "   Could not add a Desktop shortcut ($($_.Exception.Message))." -ForegroundColor Yellow
    Write-Host "   You can start ArmLab by double-clicking: $Launcher"
}
if (-not $env:ARMLAB_NO_START_MENU) {
    try {
        New-Shortcut (Join-Path ([Environment]::GetFolderPath('Programs')) 'ArmLab.lnk')
        Write-Host '   Start menu shortcut added.'
    } catch { Write-Host '   (Start menu shortcut skipped.)' }
}

Write-Host ""
Write-Host " ArmLab is installed." -ForegroundColor Green
exit 0
