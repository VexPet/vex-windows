# Run Vex tests. -Fast = unit subset of test_core; default -Full = test_core + vex_selftest.
param(
  [switch]$Fast,
  [switch]$Full
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root
$py = Join-Path $env:LOCALAPPDATA "Programs\Python\Python311\python.exe"
if (-not (Test-Path $py)) {
  $cmd = Get-Command python -ErrorAction SilentlyContinue
  if ($cmd) { $py = $cmd.Source } else { $py = "python" }
}
if ($Fast -and -not $Full) {
  & $py ".\test_core.py" --fast -q
  exit $LASTEXITCODE
}
& $py -m unittest test_core -q
$code = $LASTEXITCODE
if ($code -ne 0) { exit $code }
& $py ".\vex_selftest.py"
exit $LASTEXITCODE
