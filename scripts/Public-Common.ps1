Set-StrictMode -Version Latest

function Assert-XyFlowWindows {
    if ([Environment]::OSVersion.Platform -ne [PlatformID]::Win32NT) {
        throw 'XyFlow Browser requires Windows for its current-user named-pipe transport.'
    }
}

function Assert-XyFlowPipe([string]$Pipe) {
    if ($Pipe -notmatch '^\\\\\.\\pipe\\xyflow-browser-[A-Za-z0-9_.-]{1,100}$') {
        throw 'Use a local named pipe beginning \\.\pipe\xyflow-browser-.'
    }
    if ($Pipe -eq '\\.\pipe\xyflow-browser-enrolled') {
        throw 'The historical private installation pipe is reserved. Use the public default or another unique pipe.'
    }
}

function Get-XyFlowPython([string]$Root, [switch]$Windowless) {
    $exe = if ($Windowless) { 'pythonw.exe' } else { 'python.exe' }
    $python = Join-Path $Root ('.venv\Scripts\' + $exe)
    if (-not (Test-Path -LiteralPath $python -PathType Leaf)) { throw 'The project virtual environment is missing. Run Install.ps1 first.' }
    return $python
}

function Quote-XyFlowArgument([string]$Value) {
    # Windows CommandLineToArgvW quoting, including trailing backslashes.
    if ($Value.IndexOf([char]0) -ge 0) { throw 'NUL is not allowed in process arguments.' }
    return '"' + [regex]::Replace([regex]::Replace($Value, '(\\*)"', '$1$1\"'), '(\\+)$', '$1$1') + '"'
}

function Join-XyFlowArguments([string[]]$Values) {
    return (($Values | ForEach-Object { Quote-XyFlowArgument $_ }) -join ' ')
}

function Invoke-XyFlowChecked([string]$Executable, [string[]]$Arguments, [string]$Failure) {
    & $Executable @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Failure (exit $LASTEXITCODE). Existing settings and state are preserved." }
}

function Test-XyFlowPipePresent([string]$Pipe) {
    Assert-XyFlowPipe $Pipe
    try {
        # Names only: no connection or browser input.
        return @([System.IO.Directory]::GetFiles('\\.\pipe\')) -contains $Pipe
    } catch { throw 'Cannot establish whether this pipe is occupied; no duplicate controller will be started.' }
}
