[CmdletBinding()]
param([string]$ConfigPath = '', [string]$Pipe = '\\.\pipe\xyflow-browser-public', [switch]$NoDashboard, [switch]$Foreground)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'scripts\Public-Common.ps1')
Assert-XyFlowWindows
Assert-XyFlowPipe $Pipe
if (-not $ConfigPath) { $ConfigPath = Join-Path $PSScriptRoot 'state\enrollment\broker.json' }
$config = (Resolve-Path -LiteralPath $ConfigPath).Path
$python = Get-XyFlowPython $PSScriptRoot
if (Test-XyFlowPipePresent $Pipe) {
    Write-Output 'A controller already owns this pipe. It was preserved; no duplicate worker started.'
    if (-not $NoDashboard) { & (Join-Path $PSScriptRoot 'Open-Controller.ps1') -Pipe $Pipe }
    exit 0
}
if ($Foreground) {
    Push-Location $PSScriptRoot
    try { Invoke-XyFlowChecked $python @((Join-Path $PSScriptRoot 'run_broker.py'),'--config',$config,'--pipe',$Pipe) 'Controller exited with an error' } finally { Pop-Location }
    exit 0
}
$windowless = Get-XyFlowPython $PSScriptRoot -Windowless
$arguments = Join-XyFlowArguments @((Join-Path $PSScriptRoot 'run_broker.py'),'--config',$config,'--pipe',$Pipe)
$process = Start-Process -FilePath $windowless -ArgumentList $arguments -WorkingDirectory $PSScriptRoot -WindowStyle Hidden -PassThru
$deadline = [DateTime]::UtcNow.AddSeconds(15)
while ([DateTime]::UtcNow -lt $deadline -and -not $process.HasExited -and -not (Test-XyFlowPipePresent $Pipe)) { Start-Sleep -Milliseconds 150; $process.Refresh() }
if ($process.HasExited -or -not (Test-XyFlowPipePresent $Pipe)) { throw 'Controller did not become reachable. No retry or termination attempted. Use -Foreground for startup errors after confirming no controller remains.' }
Write-Output ('Controller pipe is present; PID ' + $process.Id + '. This does not prove Chrome consent or page access.')
if (-not $NoDashboard) { & (Join-Path $PSScriptRoot 'Open-Controller.ps1') -Pipe $Pipe }
