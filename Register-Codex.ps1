[CmdletBinding()]
param([switch]$ApproveRegistration, [string]$Pipe = '\\.\pipe\xyflow-browser-public', [ValidatePattern('^[A-Za-z0-9_-]+$')][string]$Name = 'xyflow-browser-public')
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'scripts\Public-Common.ps1')
Assert-XyFlowWindows
Assert-XyFlowPipe $Pipe
if ($Name -eq 'xyflow-browser') { throw 'Use a unique client name; the existing xyflow-browser registration is preserved.' }
if (-not $ApproveRegistration) { Write-Output "Prepared only. -ApproveRegistration adds '$Name' to future Codex sessions. It does not connect Chrome or change existing registrations."; exit 0 }
$python = Get-XyFlowPython $PSScriptRoot
$codex = Get-Command 'codex' -ErrorAction Stop
$existingJson = & $codex.Source mcp list --json
if ($LASTEXITCODE -ne 0) { throw 'Existing Codex registrations could not be checked. No registration was attempted.' }
$jsonText = ($existingJson -join [Environment]::NewLine).Trim()
try {
    if (-not $jsonText.StartsWith('[')) { throw 'Expected an array' }
    $existing = $jsonText | ConvertFrom-Json -ErrorAction Stop
} catch { throw 'Codex returned an unreadable registration list. No registration was attempted.' }
foreach ($entry in $existing) {
    if (-not $entry.PSObject.Properties['name'] -or -not ($entry.name -is [string])) { throw 'Codex returned an unexpected registration list. No registration was attempted.' }
    if ($entry.name -eq $Name) { throw 'This registration name already exists. It was not changed. Review it before choosing a different name.' }
}
Invoke-XyFlowChecked $codex.Source @('mcp','add',$Name,'--',$python,(Join-Path $PSScriptRoot 'run_mcp.py'),'--pipe',$Pipe) 'Codex registration failed'
Write-Output 'Registered. Use a fresh client or supported catalog refresh; do not restart shared apps. Enrollment and startup remain separate.'
