param([int]$Port = 8890)

$listener = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
if (-not $listener) {
    'not running'
    exit
}
$target = $listener.OwningProcess
$process = Get-CimInstance Win32_Process -Filter "ProcessId=$target"
for ($step = 0; $step -lt 3 -and $process; $step++) {
    $parent = Get-CimInstance Win32_Process -Filter "ProcessId=$($process.ParentProcessId)"
    if (-not $parent) { break }
    if ($parent.Name -eq 'cmd.exe') {
        $target = $parent.ProcessId
        break
    }
    if ($parent.Name -notmatch '^python') { break }
    $process = $parent
}
taskkill /PID $target /T /F | Out-Null
'stopped'
