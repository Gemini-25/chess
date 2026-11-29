# scripts\cec.ps1: see docs\run-guide.md. Options: scripts\cec.cmd --help
# scripts\cec.cmd starts this file without changing the execution policy;
# from a PowerShell prompt this works as well:
#   powershell -NoProfile -ExecutionPolicy Bypass -File scripts\cec.ps1 --help
. (Join-Path $PSScriptRoot 'common.ps1')
Invoke-CecScript -Tag 'cec' -Script 'cec_runner.py' -Arguments $args
