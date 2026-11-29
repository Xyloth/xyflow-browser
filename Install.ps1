[CmdletBinding()]
param([string]$PythonExe = 'python', [string]$Pipe = '\\.\pipe\xyflow-browser-public', [switch]$CheckOnly)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'scripts\Public-Common.ps1')
Assert-XyFlowWindows
Assert-XyFlowPipe $Pipe
$pythonCommand = Get-Command $PythonExe -ErrorAction SilentlyContinue
if (-not $pythonCommand) { throw 'Install Python 3.12+ on PATH, or pass -PythonExe with its executable path.' }
$bootstrapPython = $pythonCommand.Source
& $bootstrapPython -c 'import sys; print(sys.version.split()[0]); sys.exit(0 if sys.version_info >= (3,12) else 1)'
if ($LASTEXITCODE -ne 0) { throw 'Python prerequisite check failed.' }
$nodeCommand = Get-Command 'node.exe' -ErrorAction SilentlyContinue
$npmCommand = Get-Command 'npm.cmd' -ErrorAction SilentlyContinue
if (-not $nodeCommand -or -not $npmCommand) { throw 'Install Node.js with npm: supported versions are 20.19+, 22.12+, or 23+. Node 21 is not supported.' }
$nodeVersionText = & $nodeCommand.Source -p 'process.versions.node'
if ($LASTEXITCODE -ne 0 -or $nodeVersionText -notmatch '^\d+\.\d+\.\d+$') { throw 'Node.js version could not be read.' }
$nodeVersion = [version]$nodeVersionText
if (-not (($nodeVersion.Major -eq 20 -and $nodeVersion.Minor -ge 19) -or ($nodeVersion.Major -eq 22 -and $nodeVersion.Minor -ge 12) -or $nodeVersion.Major -ge 23)) { throw 'Node.js is outside the pinned backend range: ^20.19.0 || ^22.12.0 || >=23.' }
Write-Output ('Node prerequisite: ' + $nodeVersionText)
if ($CheckOnly) {
    Write-Output 'Prerequisites found. No files, browser connections, registration, or startup tasks changed.'
    exit 0
}
if (Test-XyFlowPipePresent $Pipe) { throw 'This controller is running. Finish its work and stop that controller before changing dependencies; no application was stopped.' }
$venv = Join-Path $PSScriptRoot '.venv'
if (Test-Path -LiteralPath $venv) {
    if ((Get-Item -LiteralPath $venv -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'The existing .venv is a link. Refusing to modify a shared environment.' }
    $python = Get-XyFlowPython $PSScriptRoot
    & $python -c 'import sys; sys.exit(0 if sys.version_info >= (3,12) else 1)'
    if ($LASTEXITCODE -ne 0) { throw 'Existing virtual environment is unusable. Preserve it and prepare a fresh extracted release.' }
} else {
    Invoke-XyFlowChecked $bootstrapPython @('-m','venv',$venv) 'Virtual environment creation failed'
    $python = Get-XyFlowPython $PSScriptRoot
}
$modules = Join-Path $PSScriptRoot 'node_modules'
if ((Test-Path -LiteralPath $modules) -and ((Get-Item -LiteralPath $modules -Force).Attributes -band [IO.FileAttributes]::ReparsePoint)) { throw 'node_modules is a link. Refusing to change a shared installation.' }
Push-Location $PSScriptRoot
try {
    Invoke-XyFlowChecked $python @('-m','pip','install','--disable-pip-version-check','-r','requirements.lock.txt') 'Python dependency installation failed'
    Invoke-XyFlowChecked $npmCommand.Source @('ci','--ignore-scripts','--no-fund','--no-audit') 'Node dependency installation failed'
    Invoke-XyFlowChecked $python @('-m','pip','check') 'Python dependency check failed'
    $installState = Join-Path $PSScriptRoot 'state\install'
    New-Item -ItemType Directory -Path $installState -Force | Out-Null
    $mcp = @{ mcpServers = @{ 'xyflow-browser-public' = @{ command = $python; args = @((Join-Path $PSScriptRoot 'run_mcp.py'),'--pipe',$Pipe) } } }
    [IO.File]::WriteAllText((Join-Path $installState 'mcp.json'), ($mcp | ConvertTo-Json -Depth 5), (New-Object Text.UTF8Encoding($false)))
    Invoke-XyFlowChecked $python @('scripts\diagnose_installation.py','--json') 'Installation diagnostics failed'
} finally { Pop-Location }
Write-Output 'Dependencies installed. Chrome has not been connected; no registration or startup task changed.'
Write-Output 'Next: docs/INSTALL.md explains site scope, enrollment, Chrome consent, and client registration.'
Write-Output ('Resolved MCP configuration: ' + (Join-Path $installState 'mcp.json'))
