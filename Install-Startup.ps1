[CmdletBinding()]
param([switch]$ApproveStartup, [string]$Pipe = '\\.\pipe\xyflow-browser-public', [string]$ConfigPath = '', [ValidatePattern('^[A-Za-z0-9 _.-]{1,100}$')][string]$TaskName = 'XyFlow Browser Public Controller')
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'scripts\Public-Common.ps1')
Assert-XyFlowWindows
Assert-XyFlowPipe $Pipe
if (-not $ConfigPath) { $ConfigPath = Join-Path $PSScriptRoot 'state\enrollment\broker.json' }
if ($TaskName -eq 'XyFlow Browser Controller') { throw 'The historical private startup task is reserved and will not be changed.' }
if (-not $ApproveStartup) { Write-Output "Prepared only. -ApproveStartup adds '$TaskName', a limited current-user logon task with up to three one-minute failure restarts. It does not launch Chrome/Codex, run the task now, or alter Windows sign-in."; exit 0 }
$python = Get-XyFlowPython $PSScriptRoot -Windowless
$config = (Resolve-Path -LiteralPath $ConfigPath).Path
if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) { throw 'An existing task has this name. It was preserved; choose a unique name after reviewing it.' }
$user = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$arguments = Join-XyFlowArguments @((Join-Path $PSScriptRoot 'run_broker.py'),'--config',$config,'--pipe',$Pipe)
$action = New-ScheduledTaskAction -Execute $python -Argument $arguments -WorkingDirectory $PSScriptRoot
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit ([TimeSpan]::Zero) -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
$definition = New-ScheduledTask -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Description 'Public XyFlow browser broker. No model calls, Chrome/Codex launches or Windows sign-in changes.'
Register-ScheduledTask -TaskName $TaskName -InputObject $definition | Select-Object TaskName,State
Write-Output 'Startup task registered, but not started. Existing applications and tasks preserved.'
