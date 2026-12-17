@echo off
setlocal

if not defined COMPUTER_CONTROLLER_HOST set "COMPUTER_CONTROLLER_HOST=127.0.0.1"
if not defined CONTROLLERS_WINDOW set "CONTROLLERS_WINDOW=controllers"
set "PORT=8890"
for /f "usebackq delims=" %%P in (`%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe -NoProfile -Command "try { $config = Get-Content -Raw -ErrorAction Stop '%~dp0computer-controller.json' | ConvertFrom-Json; if ($config.port) { $config.port } else { 8890 } } catch { 8890 }"`) do set "PORT=%%P"

set "HEALTH_FILE=%TEMP%\computer_controller_start_health.json"

%SystemRoot%\System32\curl.exe -s -m 3 http://127.0.0.1:%PORT%/health > "%HEALTH_FILE%" 2>nul
if errorlevel 1 goto check_listener
%SystemRoot%\System32\findstr.exe /C:"\"service\":\"computer-controller\"" "%HEALTH_FILE%" >nul 2>nul
if errorlevel 1 goto foreign
echo COMPUTER_CONTROLLER_ALREADY_RUNNING
exit /b 0

:check_listener
%SystemRoot%\System32\netstat.exe -ano -p TCP | %SystemRoot%\System32\findstr.exe /R /C:":%PORT% .*LISTENING" >nul 2>nul
if not errorlevel 1 goto foreign

where wt.exe >nul 2>nul
if errorlevel 1 goto console

wt.exe -w %CONTROLLERS_WINDOW% new-tab --title "CCTRL" -d "%~dp0." cmd /k ".venv\Scripts\python.exe -m computer_controller"
exit /b 0

:console
start "CCTRL" cmd /k "cd /d %~dp0 && .venv\Scripts\python.exe -m computer_controller"
exit /b 0

:foreign
set "HOLDER_PID="
set "HOLDER_NAME="
for /f "tokens=5" %%A in ('%SystemRoot%\System32\netstat.exe -ano -p TCP ^| %SystemRoot%\System32\findstr.exe /R /C:":%PORT% .*LISTENING"') do set "HOLDER_PID=%%A"
if defined HOLDER_PID for /f "tokens=1 delims=," %%N in ('%SystemRoot%\System32\tasklist.exe /FI "PID eq %HOLDER_PID%" /FO CSV /NH') do set "HOLDER_NAME=%%~N"
if defined HOLDER_NAME (
    echo Port %PORT% is in use by %HOLDER_NAME% ^(PID %HOLDER_PID%^). Free the port, or set another port in computer-controller.json, then start again.
) else (
    echo Port %PORT% is in use by another program. Free the port, or set another port in computer-controller.json, then start again.
)
echo PORT_%PORT%_HELD_BY_ANOTHER_SERVICE_NOT_STARTED
exit /b 1
