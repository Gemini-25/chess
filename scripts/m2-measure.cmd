@echo off
rem scripts\m2-measure.cmd: see docs\run-guide.md. Options: scripts\m2-measure.cmd --help
rem Runs scripts\m2-measure.ps1 without changing the PowerShell execution policy.
rem Works from cmd, from PowerShell and by double-click; started without
rem options (a double-click) it waits for a key at the end.
setlocal
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0m2-measure.ps1" %*
set CEC_EXIT=%ERRORLEVEL%
if "%~1"=="" pause
exit /b %CEC_EXIT%
