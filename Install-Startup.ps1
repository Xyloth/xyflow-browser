param([switch]$ApproveStartup)
$ErrorActionPreference = 'Stop'
$taskName = 'XyFlow Browser Controller'
$taskConfig = Join-Path $PSScriptRoot 'state\enrollment\broker.json'
$taskPython = Join-Path $PSScriptRoot '.venv\Scripts\pythonw.exe'
$taskBroker = Join-Path $PSScriptRoot 'run_broker.py'
if (-not $ApproveStartup) {
    Write-Output 'Prepared only. This adds one limited, current-user logon task for the browser broker, with at most three one-minute failure restarts. It does not launch Chrome or Codex, change their watchdogs, or alter Windows login.'
    Write-Output 'After approving that exact change, rerun with -ApproveStartup.'
    exit 0
}
if (-not (Test-Path -LiteralPath $taskConfig)) { throw 'Review and create the Chrome connection configuration first' }
if (Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue) { throw 'An existing task with this name is preserved; review it before replacing anything' }
$taskUser = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$taskArgs = '"' + $taskBroker + '" --config "' + $taskConfig + '" --pipe "\\.\pipe\xyflow-browser-enrolled"'
$taskAction = New-ScheduledTaskAction -Execute $taskPython -Argument $taskArgs -WorkingDirectory $PSScriptRoot
$taskTrigger = New-ScheduledTaskTrigger -AtLogOn -User $taskUser
$taskPrincipal = New-ScheduledTaskPrincipal -UserId $taskUser -LogonType Interactive -RunLevel Limited
$taskSettings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit ([TimeSpan]::Zero) -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
$taskDefinition = New-ScheduledTask -Action $taskAction -Trigger $taskTrigger -Principal $taskPrincipal -Settings $taskSettings -Description 'Current-user local browser broker. No model calls; no native authentication or application termination.'
Register-ScheduledTask -TaskName $taskName -InputObject $taskDefinition | Select-Object TaskName,State
Write-Output 'Startup task registered. It has not been started by this script.'
