@echo off
setlocal

if not defined COMPUTER_CONTROLLER_PORT set "COMPUTER_CONTROLLER_PORT=8890"
if not defined COMPUTER_CONTROLLER_HEALTH_RETRIES set "COMPUTER_CONTROLLER_HEALTH_RETRIES=5"
if not defined COMPUTER_CONTROLLER_HEALTH_WAIT set "COMPUTER_CONTROLLER_HEALTH_WAIT=2"

set "RETRIES=%COMPUTER_CONTROLLER_HEALTH_RETRIES%"
set "WAIT=%COMPUTER_CONTROLLER_HEALTH_WAIT%"
set "HEALTH_FILE=%TEMP%\computer_controller_health.json"

:retry
%SystemRoot%\System32\PING.EXE -n %WAIT% 127.0.0.1 >nul
%SystemRoot%\System32\curl.exe -s http://127.0.0.1:%COMPUTER_CONTROLLER_PORT%/health > "%HEALTH_FILE%" 2>nul
if errorlevel 1 goto fail

%SystemRoot%\System32\findstr.exe /C:"\"service\":\"computer-controller\"" "%HEALTH_FILE%" >nul 2>nul
if errorlevel 1 goto fail

echo COMPUTER_CONTROLLER_HEALTH_OK
type "%HEALTH_FILE%"
exit /b 0

:fail
set /a RETRIES=%RETRIES%-1
if %RETRIES% GTR 0 goto retry

echo COMPUTER_CONTROLLER_HEALTH_FAILED
exit /b 1
