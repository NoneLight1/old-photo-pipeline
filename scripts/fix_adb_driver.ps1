# 修复华为手机 ADB 识别问题（Windows 把 ADB 接口绑到通用 WINUSB 驱动，但没注册 adb 的接口 GUID）
#
# 症状：设备管理器里 "ADB Interface" 状态正常，但 adb devices 是空的
# 原理：给该设备的 Device Parameters 写入 adb 需要的接口 GUID，然后重启设备节点
#
# 需要管理员权限。只改注册表里这一个设备的一个值，可逆。

param(
    [string]$Adb = $(if ($env:ADB_PATH) { $env:ADB_PATH } else { "adb" }),
    [string]$Vid = "12D1"          # 华为 = 12D1；其他厂商可改
)

[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$principal = New-Object System.Security.Principal.WindowsPrincipal(
    [System.Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([System.Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Host "需要管理员权限：请右键 PowerShell → 以管理员身份运行，再执行本脚本。" -ForegroundColor Red
    exit 1
}

$adb = $Adb
if (-not (Get-Command $adb -ErrorAction SilentlyContinue) -and -not (Test-Path $adb)) {
    Write-Host "找不到 adb，请安装 Android platform-tools，或用 -Adb / 环境变量 ADB_PATH 指定。" -ForegroundColor Red
    exit 1
}

# adb 需要的接口 GUID（Android ADB Interface Class）
$guid = "{f72fe0d4-cbcb-407d-8814-9ed673d0dd6b}"

# 找出所有状态正常的 ADB Interface
$devices = Get-PnpDevice -PresentOnly -ErrorAction SilentlyContinue |
    Where-Object { $_.FriendlyName -match 'ADB Interface' -and $_.Status -eq 'OK' }

if (-not $devices) {
    Write-Host "没找到 ADB Interface。" -ForegroundColor Yellow
    Write-Host "请确认：手机已插线、USB 调试已打开、手机已解锁。" -ForegroundColor Yellow
    exit 2
}

foreach ($d in $devices) {
    Write-Host "处理设备: $($d.FriendlyName)" -ForegroundColor Cyan
    Write-Host "  InstanceId: $($d.InstanceId)"

    $svc = (Get-PnpDeviceProperty -InstanceId $d.InstanceId -KeyName 'DEVPKEY_Device_Service' -ErrorAction SilentlyContinue).Data
    Write-Host "  驱动服务: $svc"
    if ($svc -ne 'WINUSB') {
        Write-Host "  该接口没有绑定 WINUSB（当前: $svc），本脚本不适用，可能需要安装华为官方驱动。" -ForegroundColor Yellow
        continue
    }

    # 注册表路径：把 InstanceId 转成 Enum 下的路径
    $reg = "HKLM:\SYSTEM\CurrentControlSet\Enum\$($d.InstanceId)\Device Parameters"
    if (-not (Test-Path $reg)) {
        Write-Host "  注册表项不存在: $reg" -ForegroundColor Yellow
        continue
    }

    $cur = (Get-ItemProperty -Path $reg -Name 'DeviceInterfaceGUIDs' -ErrorAction SilentlyContinue).DeviceInterfaceGUIDs
    if ($cur -contains $guid) {
        Write-Host "  GUID 已存在，跳过写入。" -ForegroundColor DarkGray
    } else {
        New-ItemProperty -Path $reg -Name 'DeviceInterfaceGUIDs' -PropertyType MultiString `
            -Value $guid, "{A5DCBF10-6530-11D2-901F-00C04FB951ED}" -Force | Out-Null
        Write-Host "  已写入接口 GUID。" -ForegroundColor Green
    }

    Write-Host "  重启设备节点使其生效..."
    pnputil /restart-device "$($d.InstanceId)" 2>&1 | Out-Null
    Start-Sleep -Seconds 2
}

Write-Host ""
Write-Host "重启 adb 并检查..." -ForegroundColor Cyan
& $adb kill-server 2>&1 | Out-Null
Start-Sleep -Milliseconds 500
& $adb start-server 2>&1 | Out-Null
Start-Sleep -Seconds 1
& $adb devices -l

$state = ((& $adb get-state 2>$null) -join "").Trim()
switch ($state) {
    'device'       { Write-Host "`n成功：设备已连接。" -ForegroundColor Green }
    'unauthorized' { Write-Host "`n驱动已通，但手机还没授权：请在手机上点「允许 USB 调试」。" -ForegroundColor Yellow }
    default        { Write-Host "`n仍无法识别（状态: $state）。可能需要在手机上关闭再打开 USB 调试，或重插数据线。" -ForegroundColor Red }
}
