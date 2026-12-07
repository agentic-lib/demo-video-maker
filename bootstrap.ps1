param([switch]$WorkflowOnly, [string]$DataDir, [ValidateSet('auto','codex','copilot','manual')][string]$Client='auto', [ValidateSet('web','mcp-apps')][string]$Ui='web')
$ErrorActionPreference = 'Stop'
$repoRoot = $PSScriptRoot
$pythonCommand = Get-Command python -ErrorAction Stop
& $pythonCommand.Source -c "import sys; assert sys.version_info >= (3, 11), 'Python 3.11+ is required'"
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
$environmentPython = Join-Path $repoRoot '.venv/Scripts/python.exe'
if (-not (Test-Path -LiteralPath $environmentPython)) {
    & $pythonCommand.Source -m venv (Join-Path $repoRoot '.venv')
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}
& $environmentPython -m pip install -e $repoRoot
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
if ($DataDir) {
    $initializeArgs = @('--data-dir', $DataDir, 'init', '--client', $Client, '--ui', $Ui)
} else {
    $initializeArgs = @('init', '--client', $Client, '--ui', $Ui)
}
if (-not $WorkflowOnly) { $initializeArgs += @('--install', 'capture', 'media', 'tts') }
& $environmentPython -m demovideo_maker @initializeArgs
exit $LASTEXITCODE
