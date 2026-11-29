# Shared part of the scripts\*.ps1 wrappers (dot-sourced, not run).
# Works with Windows PowerShell 5.1 and PowerShell 7.
# Finds the repository root and a Python 3.11+ interpreter, in this order:
#   $env:CEC_PYTHON, .venv\Scripts\python.exe, the py launcher (3.14 .. 3.11),
#   python, python3.
# The script runs in the caller's folder: relative paths in the options are
# read from there.

$RepoRoot = Split-Path -Parent $PSScriptRoot
$ScriptsDir = Join-Path $RepoRoot 'scripts'

function Resolve-PythonCandidate {
    # Returns the full path of the executable when it runs Python 3.11+, else $null.
    param([string]$Exe, [object[]]$Pre)
    $cmd = Get-Command $Exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $cmd) { return $null }
    $path = $cmd.Path
    $preArgs = @($Pre | Where-Object { $null -ne $_ })
    $code = 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)'
    try {
        & $path @preArgs -c $code *> $null
    } catch {
        return $null
    }
    if ($LASTEXITCODE -ne 0) { return $null }
    return $path
}

function Find-Python {
    if ($env:CEC_PYTHON) {
        # An interpreter chosen on purpose is used or refused, never skipped.
        $path = Resolve-PythonCandidate -Exe $env:CEC_PYTHON -Pre @()
        if ($path) { return @{ Exe = $path; Pre = @() } }
        Write-Host "error: CEC_PYTHON=$($env:CEC_PYTHON) does not run Python 3.11 or newer; fix it or remove it." -ForegroundColor Red
        return $null
    }
    $candidates = @()
    $venv = Join-Path $RepoRoot '.venv\Scripts\python.exe'
    if (Test-Path $venv) { $candidates += @{ Exe = $venv; Pre = @() } }
    foreach ($version in @('-3.14', '-3.13', '-3.12', '-3.11')) {
        $candidates += @{ Exe = 'py'; Pre = @($version) }
    }
    $candidates += @{ Exe = 'python'; Pre = @() }
    $candidates += @{ Exe = 'python3'; Pre = @() }
    foreach ($candidate in $candidates) {
        $path = Resolve-PythonCandidate -Exe $candidate.Exe -Pre $candidate.Pre
        if ($path) { return @{ Exe = $path; Pre = $candidate.Pre } }
    }
    Write-Host 'error: Python 3.11 or newer was not found.' -ForegroundColor Red
    Write-Host '       Install it from https://www.python.org (tick "Add python.exe to PATH")' -ForegroundColor Red
    Write-Host '       or set $env:CEC_PYTHON to the full path of python.exe.' -ForegroundColor Red
    return $null
}

function Invoke-CecScript {
    param([string]$Tag, [string]$Script, [object[]]$Arguments)
    $python = Find-Python
    if (-not $python) { exit 1 }
    $pre = @($python.Pre | Where-Object { $null -ne $_ })
    [Console]::Error.WriteLine("[$Tag] using $($python.Exe) $($pre -join ' ')")
    # Typed at a PowerShell prompt, "--steps repro,stability" arrives as an
    # array; Python wants the comma-separated text back.
    $rest = @(foreach ($a in $Arguments) {
        if ($null -eq $a) { continue }
        if ($a -is [array]) { $a -join ',' } else { "$a" }
    })
    & $python.Exe @pre (Join-Path $ScriptsDir $Script) @rest
    exit $LASTEXITCODE
}
