[CmdletBinding()]
param([string]$Pipe = '\\.\pipe\xyflow-browser-public')
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'scripts\Public-Common.ps1')
Assert-XyFlowWindows
Assert-XyFlowPipe $Pipe
$python = Get-XyFlowPython $PSScriptRoot -Windowless
$arguments = Join-XyFlowArguments @('-m','browser_workstation.dashboard','--pipe',$Pipe)
Start-Process -FilePath $python -ArgumentList $arguments -WorkingDirectory $PSScriptRoot -WindowStyle Hidden
