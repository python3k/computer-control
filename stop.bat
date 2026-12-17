@echo off
setlocal

set "PORT=8890"
for /f "usebackq delims=" %%P in (`%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe -NoProfile -Command "try { $config = Get-Content -Raw -ErrorAction Stop '%~dp0computer-controller.json' | ConvertFrom-Json; if ($config.port) { $config.port } else { 8890 } } catch { 8890 }"`) do set "PORT=%%P"
set "BASE_URL=http://127.0.0.1:%PORT%"
set "HEALTH_FILE=%TEMP%\computer_controller_stop_health.json"

%SystemRoot%\System32\curl.exe -s -m 3 %BASE_URL%/health > "%HEALTH_FILE%" 2>nul
if errorlevel 1 goto not_running
%SystemRoot%\System32\findstr.exe /C:"\"service\":\"computer-controller\"" "%HEALTH_FILE%" >nul 2>nul
if errorlevel 1 goto foreign

%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0stop.ps1" -Port %PORT% >nul

set "REMAINING=10"
:wait
%SystemRoot%\System32\curl.exe -s -m 2 %BASE_URL%/health >nul 2>nul
if errorlevel 1 goto stopped
set /a REMAINING=%REMAINING%-1
if %REMAINING% LEQ 0 goto still_running
%SystemRoot%\System32\PING.EXE -n 2 127.0.0.1 >nul
goto wait

:stopped
echo COMPUTER_CONTROLLER_STOPPED
exit /b 0

:still_running
echo COMPUTER_CONTROLLER_STILL_RUNNING
exit /b 1

:not_running
echo COMPUTER_CONTROLLER_NOT_RUNNING
exit /b 0

:foreign
echo PORT_%PORT%_HELD_BY_ANOTHER_SERVICE_NOT_STOPPED
exit /b 1
