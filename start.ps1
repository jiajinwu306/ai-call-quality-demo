#requires -Version 7.0
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$pythonPath = Join-Path $PSScriptRoot '.venv/Scripts/python.exe'
if (!(Test-Path -LiteralPath $pythonPath)) { throw '请先按照 README.md 创建虚拟环境并安装依赖。' }
$env:PYTHONPYCACHEPREFIX = Join-Path $PSScriptRoot '.cache/pycache'
& $pythonPath -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8000
exit $LASTEXITCODE
