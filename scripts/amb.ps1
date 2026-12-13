# Windows PowerShell launcher for the AI Media Buyer Pro engine.
# Usage: & "$env:CLAUDE_PLUGIN_ROOT\scripts\amb.ps1" status
$ErrorActionPreference = "Stop"
$script = Join-Path $PSScriptRoot "amb.py"
$candidates = @(@("py", "-3"), @("python"), @("python3"))
foreach ($c in $candidates) {
    $exe = $c[0]
    if (Get-Command $exe -ErrorAction SilentlyContinue) {
        $pre = @(); if ($c.Length -gt 1) { $pre = $c[1..($c.Length - 1)] }
        & $exe @pre -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" 2>$null
        if ($LASTEXITCODE -eq 0) {
            & $exe @pre $script @args
            exit $LASTEXITCODE
        }
    }
}
Write-Error "ai-media-buyer-pro: Python 3.10+ not found (tried py -3, python, python3)"
exit 127
