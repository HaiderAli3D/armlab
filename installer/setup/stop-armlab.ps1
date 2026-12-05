# Stops any ArmLab that is already running, so a fresh one can start (same
# behaviour as ArmLab.exe). Used by "Start ArmLab.bat" and by the installer.
# The window that called this script is left alone.
$ErrorActionPreference = 'SilentlyContinue'
$caller = (Get-CimInstance Win32_Process -Filter "ProcessId=$PID").ParentProcessId

$found = @(Get-CimInstance Win32_Process | Where-Object {
    $_.ProcessId -ne $PID -and $_.ProcessId -ne $caller -and (
        ($_.Name -ieq 'ArmLab.exe') -or
        (($_.Name -like 'python*') -and ($_.CommandLine -match 'server\.app')) -or
        (($_.Name -ieq 'cmd.exe') -and ($_.CommandLine -match 'Start ArmLab\.bat|Install ArmLab - Windows\.bat'))
    )
})
if ($found.Count -eq 0) { exit 0 }

Write-Host ' Another ArmLab is running: restarting it...'
# Python first (frees the arm's USB port), then the windows that hosted it.
$order = @($found | Where-Object { $_.Name -ine 'cmd.exe' }) + @($found | Where-Object { $_.Name -ieq 'cmd.exe' })
foreach ($p in $order) { & taskkill.exe /PID $p.ProcessId /T /F 2>&1 | Out-Null }

# Wait for the web port (and with it the USB port) to be released.
for ($i = 0; $i -lt 50; $i++) {
    $c = New-Object Net.Sockets.TcpClient
    try { $c.Connect('127.0.0.1', 8000); $busy = $true } catch { $busy = $false } finally { $c.Close() }
    if (-not $busy) { break }
    Start-Sleep -Milliseconds 200
}
Start-Sleep -Milliseconds 800
exit 0
