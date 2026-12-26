# 连接手机：启动 adb、检查授权、显示机型
# 手机端前置条件见 docs/capture.md

param(
    [string]$Adb = $(if ($env:ADB_PATH) { $env:ADB_PATH } else { "adb" })
)

[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$adb = $Adb
if (-not (Get-Command $adb -ErrorAction SilentlyContinue) -and -not (Test-Path $adb)) {
    Write-Host "找不到 adb，请安装 Android platform-tools，或用 -Adb / 环境变量 ADB_PATH 指定。" -ForegroundColor Red
    exit 1
}

Write-Host "启动 adb 服务..." -ForegroundColor Cyan
& $adb start-server | Out-Null

$out = & $adb devices
Write-Host $out

$state = ((& $adb get-state 2>$null) -join "").Trim()
if ($state -eq "unauthorized" -or $out -match "unauthorized") {
    Write-Host "[!] 手机未授权：请解锁手机，在弹出的「允许 USB 调试吗」里点「允许」。" -ForegroundColor Yellow
    Write-Host "    如果没弹窗：拔插数据线一次，或在 开发者选项 里点「撤销 USB 调试授权」再重连。" -ForegroundColor Yellow
    exit 2
}
if ($state -ne "device") {
    Write-Host "[!] 没检测到设备，按顺序排查：" -ForegroundColor Yellow
    Write-Host "    1. 数据线要能传数据（很多线只能充电），换一根试"
    Write-Host "    2. 开发者选项 → USB 调试 已打开"
    Write-Host "    3. 开发者选项 → 「仅充电模式下允许 ADB 调试」已打开（华为必开）"
    Write-Host "    4. 手机解锁状态，且 USB 连接方式不是「仅充电」时也可能连不上"
    exit 3
}

$model = (& $adb shell getprop ro.product.model) -replace "`r", ""
$ver = (& $adb shell getprop ro.build.version.release) -replace "`r", ""
Write-Host ""
Write-Host "已连接：$model  (Android $ver)" -ForegroundColor Green
Write-Host "下一步：运行 .\shoot_one.ps1 拍一张，或 .\auto_capture.ps1 进入自动循环。" -ForegroundColor Cyan
