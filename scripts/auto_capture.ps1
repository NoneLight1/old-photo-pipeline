# 自动翻拍流水线：盯着手机取景画面，检测到换片 -> 自动拍 -> 语音“下一张” -> 取回处理
# 用法：
#   .\auto_capture.ps1                              # 默认专业模式，旋转 180（按当前摆位标定）
#   .\auto_capture.ps1 -Rotate 0 -Mode 拍照
#   .\auto_capture.ps1 -CaptureNow                  # 启动后立刻先拍一张当前画面
# 停止：Ctrl+C

param(
    [string]$Inbox = (Join-Path $PSScriptRoot "..\data\inbox"),
    [string]$Out = (Join-Path $PSScriptRoot "..\output"),
    [ValidateSet('拍照', '专业')][string]$Mode = '专业',
    [int]$Rotate = 0,
    [double]$Inset = 2.0,
    [double]$Saturation = 0.92,
    [ValidateSet('light', 'standard', 'strong')][string]$Strength = 'standard',
    [double]$Threshold = 8.0,
    [double]$StableDiff = 2.5,
    [int]$PollMs = 0,
    [int]$MaxShots = 0,
    [switch]$AutoOrient,
    [string]$OrientCandidates = "0,90,180,270",
    [switch]$NormalizeLandscape,
    [switch]$CaptureNow,
    [string]$RotateMap = "",
    [string]$Adb = $(if ($env:ADB_PATH) { $env:ADB_PATH } else { "adb" }),
    [string]$Python = $(if ($env:PHOTO_PYTHON) { $env:PHOTO_PYTHON } else { "python" }),
    [string]$TmpDir = $(if ($env:PHOTO_TMP) { $env:PHOTO_TMP } else { Join-Path ([IO.Path]::GetTempPath()) "old-photo-pipeline" }),
    [string]$CameraPackage = "com.huawei.camera",
    [string]$ShutterId = "",
    [int]$PhotoTabX = 222,
    [int]$ProTabX = 544,
    [int]$TabY = 1769,
    [int]$DefaultShutterX = 544,
    [int]$DefaultShutterY = 2024
)

$ErrorActionPreference = 'Continue'
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch {}

if (-not $ShutterId) { $ShutterId = "$CameraPackage:id/shutter_button" }
$adb = $Adb
$py = $Python
if (-not (Get-Command $adb -ErrorAction SilentlyContinue) -and -not (Test-Path $adb)) {
    Write-Host "找不到 adb，请安装 Android platform-tools，或用 -Adb / 环境变量 ADB_PATH 指定。"
    exit 1
}
if (-not (Get-Command $py -ErrorAction SilentlyContinue) -and -not (Test-Path $py)) {
    Write-Host "找不到 Python，请安装 Python 3.10+，或用 -Python / 环境变量 PHOTO_PYTHON 指定。"
    exit 1
}

$env:ADB_PATH = $adb
$env:PYTHONIOENCODING = "utf-8"
$tmp = $TmpDir
New-Item -ItemType Directory -Force -Path $tmp, $Inbox, $Out | Out-Null
$daemonPy = Join-Path $PSScriptRoot "..\src\preview_daemon.py"
$enhance = Join-Path $PSScriptRoot "..\src\enhance.py"
$sheet = Join-Path $PSScriptRoot "..\src\contact_sheet.py"
$log = Join-Path $Out "04_报告\自动日志.txt"
New-Item -ItemType Directory -Force -Path (Split-Path $log) | Out-Null

function Log([string]$s) {
    $line = "[{0}] {1}" -f (Get-Date -Format 'HH:mm:ss'), $s
    Write-Host $line
    Add-Content -Path $log -Value $line -Encoding UTF8
}

function Get-LatestPhonePhoto {
    return (& $adb shell "ls -t /sdcard/DCIM/Camera/*.jpg 2>/dev/null | head -1" 2>$null | Out-String).Trim()
}

$shutterX, $shutterY = $DefaultShutterX, $DefaultShutterY

function Find-Shutter {
    & $adb shell uiautomator dump /sdcard/_dsh_ui.xml 2>$null | Out-Null
    $xml = & $adb shell cat /sdcard/_dsh_ui.xml 2>$null | Out-String
    & $adb shell rm /sdcard/_dsh_ui.xml 2>$null
    $m = [regex]::Match($xml, 'resource-id="' + [regex]::Escape($ShutterId) + '"[^>]*bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"')
    if ($m.Success) {
        $script:shutterX = [int](([int]$m.Groups[1].Value + [int]$m.Groups[3].Value) / 2)
        $script:shutterY = [int](([int]$m.Groups[2].Value + [int]$m.Groups[4].Value) / 2)
    }
}

function Invoke-Shoot {
    $before = Get-LatestPhonePhoto
    & $adb shell input tap $shutterX $shutterY 2>$null | Out-Null
    for ($i = 0; $i -lt 6; $i++) {
        Start-Sleep -Milliseconds 500
        $cur = Get-LatestPhonePhoto
        if ($cur -and $cur -ne $before) { return $cur }
    }
    # 兜底：重新定位快门按钮再点一次
    Find-Shutter
    & $adb shell input tap $shutterX $shutterY 2>$null | Out-Null
    for ($i = 0; $i -lt 10; $i++) {
        Start-Sleep -Milliseconds 500
        $cur = Get-LatestPhonePhoto
        if ($cur -and $cur -ne $before) { return $cur }
    }
    return $null
}

# 语音
Add-Type -AssemblyName System.Speech
$speaker = New-Object System.Speech.Synthesis.SpeechSynthesizer
try { $speaker.SelectVoice('Microsoft Huihui Desktop') } catch {}
$speaker.Volume = 100
$speaker.Rate = 1
function Say([string]$text) { try { $speaker.Speak($text) } catch { } }

function Invoke-Process([string]$name) {
    $argv = @($enhance, "--inbox", $Inbox, "--out", $Out, "--source", "phone",
        "--strength", $Strength, "--inset", $Inset, "--saturation", $Saturation, "--workers", "1")
    if ($Rotate -ne 0) { $argv += @("--rotate", $Rotate) }
    if ($RotateMap) { $argv += @("--rotate-map", $RotateMap) }
    if ($NormalizeLandscape) { $argv += "--normalize-landscape" }
    if ($AutoOrient) {
        $argv += "--auto-orient"
        if ($OrientCandidates) { $argv += @("--orient-candidates", $OrientCandidates) }
    }
    & $py @argv 2>&1 | Out-Null
    $mf = Join-Path $Out "04_报告\manifest.csv"
    if (Test-Path $mf) {
        $row = Import-Csv $mf -Encoding UTF8 | Where-Object { $_.file -eq $name } | Select-Object -First 1
        if ($row) {
            if ($row.status -eq 'ok' -and $row.geom -like 'perspective*') { return "ok" }
            if ($row.geom -like 'perspective*') { return "review" }
        }
    }
    return "fail"
}

# 拍完后的完整一步：取回 -> 语音“下一张” -> 处理 -> 更新拼图
function Do-Shot([string]$name) {
    $remote = "/sdcard/DCIM/Camera/$name"
    $tmpFile = Join-Path $tmp $name
    & $adb pull $remote $tmpFile 2>$null | Out-Null
    $dst = Join-Path $Inbox $name
    Move-Item -Path $tmpFile -Destination $dst -Force
    Say "下一张"
    $st = Invoke-Process $name
    if ($st -eq "ok") {
        Log "处理完成: $name"
    } elseif ($st -eq "review") {
        Log "已处理，待核对（方向/边距）: $name"
        Say "这张方向不确定，请核对"
    } else {
        Log "处理失败（未找到相纸）: $name"
        Say "这张没拍好，请重拍"
    }
    & $py $sheet --dir $Out 2>$null | Out-Null
    return $st
}

# 设备检查
$dev = & $adb devices 2>$null | Select-String -Pattern "\tdevice\b"
if (-not $dev) { Write-Host "手机未连接或未授权"; exit 1 }

# 唤醒、防熄屏、启动相机并切模式
& $adb shell input keyevent KEYCODE_WAKEUP 2>$null | Out-Null
& $adb shell svc power stayon true 2>$null | Out-Null
& $adb shell am start -a android.media.action.STILL_IMAGE_CAMERA 2>$null | Out-Null
Start-Sleep -Seconds 2
$tab = if ($Mode -eq '拍照') { @($PhotoTabX, $TabY) } else { @($ProTabX, $TabY) }
& $adb shell input tap $tab[0] $tab[1] 2>$null | Out-Null
Start-Sleep -Milliseconds 1200
Find-Shutter

# 启动常驻差异检测进程
$psi = New-Object System.Diagnostics.ProcessStartInfo
$psi.FileName = $py
$psi.Arguments = "`"$daemonPy`""
$psi.RedirectStandardInput = $true
$psi.RedirectStandardOutput = $true
$psi.RedirectStandardError = $true
$psi.UseShellExecute = $false
$psi.CreateNoWindow = $true
$daemon = [System.Diagnostics.Process]::Start($psi)

function Send-Daemon([string]$cmd) {
    $daemon.StandardInput.WriteLine($cmd)
    $daemon.StandardInput.Flush()
    return $daemon.StandardOutput.ReadLine()
}

Log "相机就绪（$Mode），旋转=$Rotate，开始监视取景画面。Ctrl+C 停止。"
$null = Send-Daemon "REF"
Log "基线已建立。"

$shots = 0

if ($CaptureNow) {
    $remote = Invoke-Shoot
    if ($remote) {
        $name = Split-Path $remote -Leaf
        $shots++
        Log "先拍一张: $name"
        Do-Shot $name | Out-Null
    } else {
        Log "先拍一张失败"
    }
    $null = Send-Daemon "REF"
}

Log "请放/换照片，检测到换片会自动拍。"

try {
    while ($true) {
        if ($PollMs -gt 0) { Start-Sleep -Milliseconds $PollMs }
        $line = Send-Daemon "POLL"
        if (-not $line -or $line -eq "ERR") { continue }
        $parts = $line -split ' '
        if ($parts.Count -lt 2) { continue }
        $dRef = [double]$parts[0]
        $dStep = [double]$parts[1]
        if ($dRef -lt $Threshold) { continue }
        if ($dStep -ge $StableDiff) { continue }   # 画面还在动（手在放片），继续等

        $remote = Invoke-Shoot
        if (-not $remote) { Log "没拍成，重试"; Say "没拍成，请稍等"; continue }

        $shots++
        $name = Split-Path $remote -Leaf
        Log ("已拍第 {0} 张: {1}" -f $shots, $name)
        # 刚拍下的这一帧作为新基线
        $null = Send-Daemon "SETREF"
        Do-Shot $name | Out-Null

        if ($MaxShots -gt 0 -and $shots -ge $MaxShots) { Log "达到 MaxShots，结束"; break }
    }
} finally {
    try { $null = Send-Daemon "QUIT" } catch {}
    try { if (-not $daemon.HasExited) { $daemon.Kill() } } catch {}
    $speaker.Dispose()
}
