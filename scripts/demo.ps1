# scripts\demo.ps1: see docs\run-guide.md. Options: scripts\demo.cmd --help
# scripts\demo.cmd starts this file without changing the execution policy;
# from a PowerShell prompt this works as well:
#   powershell -NoProfile -ExecutionPolicy Bypass -File scripts\demo.ps1 --help
. (Join-Path $PSScriptRoot 'common.ps1')
Invoke-CecScript -Tag 'demo' -Script 'cec_demo.py' -Arguments $args
