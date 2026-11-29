@echo off
rem scripts\check.cmd: see docs\run-guide.md. Options: scripts\check.cmd --help
rem Runs scripts\check.ps1 without changing the PowerShell execution policy.
rem Works from cmd, from PowerShell and by double-click; started without
rem options (a double-click) it waits for a key at the end.
setlocal
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0check.ps1" %*
set CEC_EXIT=%ERRORLEVEL%
if "%~1"=="" pause
exit /b %CEC_EXIT%
