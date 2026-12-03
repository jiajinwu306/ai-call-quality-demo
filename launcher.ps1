#requires -Version 7.0
# AI外呼质检工具 - 一键启动器
# 双击桌面图标即可：服务未运行则后台启动并打开页面；已在运行则直接打开页面。
$ErrorActionPreference = 'SilentlyContinue'
$port = 8000
$root  = $PSScriptRoot
$url   = "http://127.0.0.1:$port"

function Test-ServerUp {
    return [bool](Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue)
}

# 服务已在运行 → 直接打开页面
if (Test-ServerUp) {
    Start-Process $url
    exit 0
}

# 后台启动服务（隐藏窗口，日志写入 .cache）
$log = Join-Path $root '.cache\server.log'
$err = "$log.err"
foreach ($f in @($log, $err)) { if (Test-Path $f) { Remove-Item $f -Force } }
Start-Process pwsh -ArgumentList '-NoProfile','-ExecutionPolicy','Bypass','-File',(Join-Path $root 'start.ps1') `
    -WindowStyle Hidden -RedirectStandardOutput $log -RedirectStandardError $err | Out-Null

# 等待服务就绪（最多 20 秒）
for ($i = 0; $i -lt 20; $i++) {
    Start-Sleep -Seconds 1
    if (Test-ServerUp) {
        Start-Sleep -Seconds 1
        Start-Process $url
        exit 0
    }
}

# 启动失败提示
$msg = "服务启动失败，请检查：`n日志：$log`n错误：$err"
Add-Type -AssemblyName System.Windows.Forms
[System.Windows.Forms.MessageBox]::Show($msg, 'AI外呼质检工具') | Out-Null
exit 1
