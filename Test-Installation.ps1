[CmdletBinding()]
param([switch]$Json)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'scripts\Public-Common.ps1')
Assert-XyFlowWindows
$python = Get-XyFlowPython $PSScriptRoot
$arguments = @((Join-Path $PSScriptRoot 'scripts\diagnose_installation.py'))
if ($Json) { $arguments += '--json' }
& $python @arguments
exit $LASTEXITCODE
