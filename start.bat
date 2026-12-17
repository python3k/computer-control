@echo off
setlocal

if not defined COMPUTER_CONTROLLER_HOST set "COMPUTER_CONTROLLER_HOST=127.0.0.1"
if not defined COMPUTER_CONTROLLER_PORT set "COMPUTER_CONTROLLER_PORT=8890"
if not defined CONTROLLERS_WINDOW set "CONTROLLERS_WINDOW=controllers"

where wt.exe >nul 2>nul
if errorlevel 1 goto console

wt.exe -w %CONTROLLERS_WINDOW% new-tab --title "CCTRL" -d "%~dp0." cmd /k ".venv\Scripts\python.exe -m computer_controller"
exit /b 0

:console
start "CCTRL" cmd /k "cd /d %~dp0 && .venv\Scripts\python.exe -m computer_controller"
