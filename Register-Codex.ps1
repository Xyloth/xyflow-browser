param([switch]$ApproveRegistration)
$ErrorActionPreference = 'Stop'
if (-not $ApproveRegistration) {
    Write-Output 'Prepared only. This registers XyFlow browser MCP for future Codex sessions. It does not enable Chrome access, enter credentials, or restart Codex.'
    Write-Output 'After approving that exact change, rerun with -ApproveRegistration.'
    exit 0
}
$taskPython = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
$taskAdapter = Join-Path $PSScriptRoot 'run_mcp.py'
if (-not (Test-Path -LiteralPath $taskPython)) { throw 'Project environment is missing' }
& codex mcp add xyflow-browser -- $taskPython $taskAdapter --pipe '\\.\pipe\xyflow-browser-enrolled'
if ($LASTEXITCODE -ne 0) { throw 'Codex registration failed; no success is claimed' }
Write-Output 'Registered. Use a fresh Codex session to discover the tools. Chrome enrollment remains separate.'
