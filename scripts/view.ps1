# scripts\view.ps1: see docs\run-guide.md. Options: scripts\view.cmd --help
# scripts\view.cmd starts this file without changing the execution policy;
# from a PowerShell prompt this works as well:
#   powershell -NoProfile -ExecutionPolicy Bypass -File scripts\view.ps1 --help
. (Join-Path $PSScriptRoot 'common.ps1')
Invoke-CecScript -Tag 'view' -Script 'cec_viewer.py' -Arguments $args
