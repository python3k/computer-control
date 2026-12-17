@echo off
setlocal

if not defined COMPUTER_CONTROLLER_PORT set "COMPUTER_CONTROLLER_PORT=8890"
if not defined COMPUTER_CONTROLLER_STOP_WAIT set "COMPUTER_CONTROLLER_STOP_WAIT=15"

set "BASE_URL=http://127.0.0.1:%COMPUTER_CONTROLLER_PORT%"
set "HEALTH_FILE=%TEMP%\computer_controller_stop_health.json"

%SystemRoot%\System32\curl.exe -s %BASE_URL%/health > "%HEALTH_FILE%" 2>nul
if errorlevel 1 goto not_running
%SystemRoot%\System32\findstr.exe /C:"\"service\":\"computer-controller\"" "%HEALTH_FILE%" >nul 2>nul
if errorlevel 1 goto foreign

if defined COMPUTER_CONTROLLER_TOKEN (
  %SystemRoot%\System32\curl.exe -s -X POST -H "Authorization: Bearer %COMPUTER_CONTROLLER_TOKEN%" %BASE_URL%/shutdown >nul 2>nul
) else (
  %SystemRoot%\System32\curl.exe -s -X POST %BASE_URL%/shutdown >nul 2>nul
)

set "REMAINING=%COMPUTER_CONTROLLER_STOP_WAIT%"
:wait
%SystemRoot%\System32\curl.exe -s %BASE_URL%/health >nul 2>nul
if errorlevel 1 goto stopped
set /a REMAINING=%REMAINING%-1
if %REMAINING% LEQ 0 goto force
%SystemRoot%\System32\PING.EXE -n 2 127.0.0.1 >nul
goto wait

:force
%SystemRoot%\System32\curl.exe -s %BASE_URL%/health > "%HEALTH_FILE%" 2>nul
if errorlevel 1 goto stopped
%SystemRoot%\System32\findstr.exe /C:"\"service\":\"computer-controller\"" "%HEALTH_FILE%" >nul 2>nul
if errorlevel 1 goto foreign
for /f "tokens=5" %%p in ('%SystemRoot%\System32\netstat.exe -ano ^| %SystemRoot%\System32\findstr.exe LISTENING ^| %SystemRoot%\System32\findstr.exe :%COMPUTER_CONTROLLER_PORT%') do (
  %SystemRoot%\System32\taskkill.exe /PID %%p /F >nul 2>nul
)
echo COMPUTER_CONTROLLER_FORCE_STOPPED
exit /b 0

:stopped
echo COMPUTER_CONTROLLER_STOPPED
exit /b 0

:not_running
echo COMPUTER_CONTROLLER_NOT_RUNNING
exit /b 0

:foreign
echo PORT_%COMPUTER_CONTROLLER_PORT%_HELD_BY_ANOTHER_SERVICE_NOT_STOPPED
exit /b 1
