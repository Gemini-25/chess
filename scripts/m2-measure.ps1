# scripts\m2-measure.ps1: see docs\run-guide.md. Options: scripts\m2-measure.cmd --help
# scripts\m2-measure.cmd starts this file without changing the execution policy;
# from a PowerShell prompt this works as well:
#   powershell -NoProfile -ExecutionPolicy Bypass -File scripts\m2-measure.ps1 --help
. (Join-Path $PSScriptRoot 'common.ps1')
Invoke-CecScript -Tag 'm2-measure' -Script 'cec_measure.py' -Arguments $args
