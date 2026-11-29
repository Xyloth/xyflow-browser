param([string]$ConfigPath = (Join-Path $PSScriptRoot 'state\enrollment\broker.json'))
$ErrorActionPreference = 'Stop'
$taskConfig = (Resolve-Path -LiteralPath $ConfigPath).Path
$taskPython = Join-Path $PSScriptRoot '.venv\Scripts\pythonw.exe'
$taskBroker = Join-Path $PSScriptRoot 'run_broker.py'
if (-not (Test-Path -LiteralPath $taskPython)) { throw 'Project environment is missing' }
# Native argument quoting, no shell is invoked. No administrator elevation.
$taskArgs = '"' + $taskBroker + '" --config "' + $taskConfig + '" --pipe "\\.\pipe\xyflow-browser-enrolled"'
Start-Process -FilePath $taskPython -ArgumentList $taskArgs -WorkingDirectory $PSScriptRoot -WindowStyle Hidden
& (Join-Path $PSScriptRoot 'Open-Controller.ps1') -Enrolled
