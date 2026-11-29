# scripts\setup.ps1: see docs\run-guide.md. Options: scripts\setup.cmd --help
# scripts\setup.cmd starts this file without changing the execution policy;
# from a PowerShell prompt this works as well:
#   powershell -NoProfile -ExecutionPolicy Bypass -File scripts\setup.ps1 --help
. (Join-Path $PSScriptRoot 'common.ps1')
Invoke-CecScript -Tag 'setup' -Script 'cec_setup.py' -Arguments $args
