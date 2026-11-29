# scripts\check.ps1: see docs\run-guide.md. Options: scripts\check.cmd --help
# scripts\check.cmd starts this file without changing the execution policy;
# from a PowerShell prompt this works as well:
#   powershell -NoProfile -ExecutionPolicy Bypass -File scripts\check.ps1 --help
. (Join-Path $PSScriptRoot 'common.ps1')
Invoke-CecScript -Tag 'check' -Script 'cec_check.py' -Arguments $args
