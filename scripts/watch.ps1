# scripts\watch.ps1: see docs\run-guide.md. Options: scripts\watch.cmd --help
# scripts\watch.cmd starts this file without changing the execution policy;
# from a PowerShell prompt this works as well:
#   powershell -NoProfile -ExecutionPolicy Bypass -File scripts\watch.ps1 --help
. (Join-Path $PSScriptRoot 'common.ps1')
Invoke-CecScript -Tag 'watch' -Script 'cec_watch.py' -Arguments $args
