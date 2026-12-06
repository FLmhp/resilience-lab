$python = Join-Path $PSScriptRoot '..\.venv\Scripts\python.exe'
$runner = Join-Path $PSScriptRoot 'rl.py'
if (Test-Path -LiteralPath (Join-Path $PSScriptRoot '..\.venv')) {
    if (!(Test-Path -LiteralPath $python -PathType Leaf)) {
        [Console]::Error.WriteLine('BLOCKED: Existing .venv has no Python executable; it was not modified.')
        exit 3
    }
    & $python $runner @args
} else {
    & py -3.12 $runner @args
}
exit $LASTEXITCODE
