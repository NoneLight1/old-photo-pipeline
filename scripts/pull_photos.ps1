# 从手机拉取新照片到电脑（只读拷贝，绝不删除手机上的文件）
#   .\pull_photos.ps1                          # 拉最新 40 张到 data\inbox
#   .\pull_photos.ps1 -Latest 10                # 只拉最新 10 张
#   .\pull_photos.ps1 -Dest .\某批次            # 拉到指定目录
#   .\pull_photos.ps1 -All                      # 拉取全部（手机里有上千张历史照片，慎用）

param(
    [string]$Adb = $(if ($env:ADB_PATH) { $env:ADB_PATH } else { "adb" }),
    [string]$Source = "/sdcard/DCIM/Camera",
    [string]$Dest = (Join-Path $PSScriptRoot "..\data\inbox"),
    [int]$Latest = 40,          # 只取最新的 N 张（手机里可能有几千张历史照片）
    [switch]$All                # 拉取全部照片（慎用）
)

[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$adb = $Adb
if (-not (Get-Command $adb -ErrorAction SilentlyContinue) -and -not (Test-Path $adb)) {
    Write-Host "找不到 adb，请安装 Android platform-tools，或用 -Adb / 环境变量 ADB_PATH 指定。" -ForegroundColor Red
    exit 1
}

$state = ((& $adb get-state 2>$null) -join "").Trim()
if ($state -ne "device") {
    Write-Host "手机未连接或未授权（当前状态: $state），先运行 .\connect_phone.ps1" -ForegroundColor Red
    exit 2
}

New-Item -ItemType Directory -Force -Path $Dest | Out-Null

Write-Host "读取手机目录 $Source ..." -ForegroundColor Cyan
$raw = & $adb shell "ls -1 '$Source'" 2>$null
$remote = $raw -split "`r?`n" | Where-Object {
    $_ -and $_ -match '\.(jpg|jpeg|png|heic)$'
}

if (-not $remote) {
    Write-Host "手机上该目录没有图片。" -ForegroundColor Yellow
    exit 0
}

# 华为文件名是 IMG_yyyyMMdd_HHmmss.jpg，按名字排序即按时间排序
$remote = $remote | Sort-Object
$total = $remote.Count
if (-not $All -and $Latest -gt 0 -and $total -gt $Latest) {
    $remote = $remote | Select-Object -Last $Latest
    Write-Host ("手机共 {0} 张，本次只看最新 {1} 张（要全部拉取加 -All）" -f $total, $Latest) -ForegroundColor Yellow
}

$existing = @{}
Get-ChildItem $Dest -File -ErrorAction SilentlyContinue | ForEach-Object { $existing[$_.Name] = $true }

$new = $remote | Where-Object { -not $existing.ContainsKey($_) }
Write-Host ("候选 {0} 张，本地已有 {1} 张，本次需拉取 {2} 张。" -f $remote.Count, $existing.Count, $new.Count) -ForegroundColor Cyan

$ok = 0; $fail = 0
# adb 对非 ASCII 目标路径偶有失败，先拉到英文临时目录再移动
$staging = Join-Path $env:TEMP "adb_pull_staging"
New-Item -ItemType Directory -Force -Path $staging | Out-Null

foreach ($f in $new) {
    $tmp = Join-Path $staging $f
    $r = & $adb pull "$Source/$f" $tmp 2>&1
    if ($LASTEXITCODE -eq 0 -and (Test-Path $tmp) -and (Get-Item $tmp).Length -gt 0) {
        Move-Item $tmp (Join-Path $Dest $f) -Force
        $ok++
        Write-Host "  已拉取 $f" -ForegroundColor Green
    } else {
        $fail++
        Write-Host "  失败 $f : $r" -ForegroundColor Red
    }
}

Write-Host ""
Write-Host "完成：成功 $ok 张，失败 $fail 张 -> $Dest" -ForegroundColor Cyan
Write-Host "手机上的照片只读不删，原样保留。" -ForegroundColor DarkGray
