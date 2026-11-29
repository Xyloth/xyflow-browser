param([switch]$Enrolled)
$ErrorActionPreference = 'Stop'
$projectRoot = $PSScriptRoot
$pythonWindowless = Join-Path $projectRoot '.venv\Scripts\pythonw.exe'
$taskArgs = @('-m','browser_workstation.dashboard')
if ($Enrolled) { $taskArgs += @('--pipe','\\.\pipe\xyflow-browser-enrolled') }
Start-Process -FilePath $pythonWindowless -ArgumentList $taskArgs -WorkingDirectory $projectRoot -WindowStyle Hidden
