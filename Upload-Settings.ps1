[CmdletBinding()]
param([string]$Config = (Join-Path $PSScriptRoot 'state\enrollment\broker.json'))
$ErrorActionPreference = 'Stop'
$resolvedConfig = (Resolve-Path -LiteralPath $Config).ProviderPath
if (-not (Test-Path -LiteralPath $resolvedConfig -PathType Leaf)) {
    throw 'Choose the controller configuration file, not a directory.'
}
$python = Join-Path $PSScriptRoot '.venv\Scripts\pythonw.exe'
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    throw 'The XyFlow Python environment is missing. Run the normal installation first.'
}
$arguments = '-m browser_workstation.upload_access gui --config "{0}"' -f $resolvedConfig
Start-Process -FilePath $python -ArgumentList $arguments -WorkingDirectory $PSScriptRoot -WindowStyle Hidden
