# 通过 USB 控制手机拍一张照片并取回电脑
# 前提：手机已 USB 连接、已授权 USB 调试（adb devices 显示 device）
# 用法：
#   .\shoot_one.ps1                      # 自动切"拍照"模式，中心对焦后拍，拉到 data\inbox
#   .\shoot_one.ps1 -Mode 专业 -FocusX 544 -FocusY 1200
#   .\shoot_one.ps1 -OutDir ..\data\inbox

param(
    [string]$OutDir = (Join-Path $PSScriptRoot "..\data\inbox"),
    [ValidateSet('拍照', '专业')][string]$Mode = '拍照',
    [int]$FocusX = 0,
    [int]$FocusY = 0,
    [switch]$NoPull,
    [string]$Adb = $(if ($env:ADB_PATH) { $env:ADB_PATH } else { "adb" }),
    [string]$TmpDir = $(if ($env:PHOTO_TMP) { $env:PHOTO_TMP } else { Join-Path ([IO.Path]::GetTempPath()) "old-photo-pipeline" }),
    [string]$CameraPackage = "com.huawei.camera",
    [string]$ShutterId = "",
    [int]$PhotoTabX = 222,
    [int]$ProTabX = 544,
    [int]$TabY = 1769,
    [int]$DefaultShutterX = 544,
    [int]$DefaultShutterY = 2024
)

[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
if (-not $ShutterId) { $ShutterId = "$CameraPackage:id/shutter_button" }
$adb = $Adb
if (-not (Get-Command $adb -ErrorAction SilentlyContinue) -and -not (Test-Path $adb)) {
    Write-Host "找不到 adb，请安装 Android platform-tools，或用 -Adb / 环境变量 ADB_PATH 指定。" -ForegroundColor Red
    exit 1
}

$dev = & $adb devices 2>$null | Select-String -Pattern "\tdevice\b"
if (-not $dev) { Write-Host "手机未连接或未授权，先在手机上点“允许 USB 调试”" -ForegroundColor Red; exit 1 }

$OutDir = $OutDir.TrimEnd('\')
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null

# 拍前最新文件
$before = (& $adb shell "ls -t /sdcard/DCIM/Camera/*.jpg 2>/dev/null | head -1" 2>$null | Out-String).Trim()

# 唤醒 + 启动相机
& $adb shell input keyevent KEYCODE_WAKEUP 2>$null | Out-Null
& $adb shell am start -a android.media.action.STILL_IMAGE_CAMERA 2>$null | Out-Null
Start-Sleep -Seconds 3

# 切换模式（默认按 1088x2400 屏幕实测；不同机型请用参数覆盖）
$tab = if ($Mode -eq '拍照') { @($PhotoTabX, $TabY) } else { @($ProTabX, $TabY) }
if ($tab) {
    & $adb shell input tap $tab[0] $tab[1] 2>$null | Out-Null
    Start-Sleep -Milliseconds 900
}

# 可选：点画面中心对焦
if ($FocusX -gt 0 -and $FocusY -gt 0) {
    & $adb shell input tap $FocusX $FocusY 2>$null | Out-Null
    Start-Sleep -Milliseconds 1200
}

# 用界面树找快门按钮，找不到就用实测坐标兜底
& $adb shell uiautomator dump /sdcard/_shutter.xml 2>$null | Out-Null
$xml = & $adb shell cat /sdcard/_shutter.xml 2>$null | Out-String
& $adb shell rm /sdcard/_shutter.xml 2>$null
$m = [regex]::Match($xml, 'resource-id="' + [regex]::Escape($ShutterId) + '"[^>]*bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"')
if ($m.Success) {
    $sx = [int](([int]$m.Groups[1].Value + [int]$m.Groups[3].Value) / 2)
    $sy = [int](([int]$m.Groups[2].Value + [int]$m.Groups[4].Value) / 2)
} else {
    $sx, $sy = $DefaultShutterX, $DefaultShutterY
}
Write-Host "按快门 ($sx,$sy) ..." -ForegroundColor Cyan
& $adb shell input tap $sx $sy 2>$null | Out-Null
Start-Sleep -Seconds 3

# 轮询等新文件落盘（相机写文件有延迟，实测 3 秒不够）
$after = $null
for ($i = 0; $i -lt 20; $i++) {
    Start-Sleep -Milliseconds 800
    $cur = (& $adb shell "ls -t /sdcard/DCIM/Camera/*.jpg 2>/dev/null | head -1" 2>$null | Out-String).Trim()
    if ($cur -and $cur -ne $before) { $after = $cur; break }
}
if (-not $after) {
    Write-Host "没有发现新照片，可能没拍成（检查相机是否在前台）" -ForegroundColor Red
    exit 2
}

if ($NoPull) { Write-Host "已拍: $after"; exit 0 }

$name = Split-Path $after -Leaf
# adb 的 Windows 客户端不认中文路径：先拉到英文临时目录，再搬到目标目录
$tmpDir = Join-Path $TmpDir "_pull"
New-Item -ItemType Directory -Force -Path $tmpDir | Out-Null
$tmp = Join-Path $tmpDir $name
& $adb pull $after $tmp 2>&1 | Select-Object -Last 1
$dst = Join-Path $OutDir $name
Move-Item -Path $tmp -Destination $dst -Force
Write-Host "已取回: $dst" -ForegroundColor Green
exit 0
