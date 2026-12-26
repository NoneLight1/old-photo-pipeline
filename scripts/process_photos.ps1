# 一键处理：把 data\inbox 里的照片跑成 母版/修复版/分享版 + 对比图 + 清单
# 用法示例：
#   .\process_photos.ps1                                  # 默认处理 data\inbox
#   .\process_photos.ps1 -Limit 5                         # 先试 5 张
#   .\process_photos.ps1 -WbRef .\灰卡.jpg -TrimInner     # 用灰卡统一白平衡，并裁掉内白边

param(
    [string]$Inbox = (Join-Path $PSScriptRoot "..\data\inbox"),
    [string]$Out = (Join-Path $PSScriptRoot "..\output"),
    [ValidateSet('auto', 'flat', 'phone')][string]$Source = 'phone',
    [ValidateSet('light', 'standard', 'strong')][string]$Strength = 'standard',
    [double]$Saturation = 0.92,
    [int]$Workers = 6,
    [string]$WbRef = "",
    [switch]$TrimInner,
    [switch]$AutoOrient,
    [switch]$NormalizeLandscape,
    [switch]$Snap,
    [switch]$SnapEdges,
    [double]$Inset = 2,
    [switch]$NoSheet,
    [switch]$Force,
    [int]$Limit = 0,
    [int]$Rotate = 0,
    [string]$RotateMap = "",
    [string]$Python = $(if ($env:PHOTO_PYTHON) { $env:PHOTO_PYTHON } else { "python" })
)

[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$py = $Python
if (-not (Get-Command $py -ErrorAction SilentlyContinue) -and -not (Test-Path $py)) {
    Write-Host "找不到 Python，请安装 Python 3.10+，或用 -Python / 环境变量 PHOTO_PYTHON 指定。" -ForegroundColor Red
    exit 1
}

$env:PYTHONIOENCODING = "utf-8"

$script = Join-Path $PSScriptRoot "..\src\enhance.py"
$argv = @($script, "--inbox", $Inbox, "--out", $Out,
    "--source", $Source, "--strength", $Strength,
    "--saturation", $Saturation, "--workers", $Workers)

if ($WbRef) { $argv += @("--wb-ref", $WbRef) }
if ($TrimInner) { $argv += "--trim-inner" }
if ($AutoOrient) { $argv += "--auto-orient" }
if ($NormalizeLandscape) { $argv += "--normalize-landscape" }
if ($Snap) { $argv += "--snap" }
if ($SnapEdges) { $argv += "--snap-edges" }
if ($Inset -gt 0) { $argv += @("--inset", $Inset) }
if ($Rotate -ne 0) { $argv += @("--rotate", $Rotate) }
if ($RotateMap) { $argv += @("--rotate-map", $RotateMap) }
if ($Force) { $argv += "--force" }
if ($Limit -gt 0) { $argv += @("--limit", $Limit) }

Write-Host "输入: $Inbox" -ForegroundColor Cyan
Write-Host "输出: $Out" -ForegroundColor Cyan
& $py @argv
$code = $LASTEXITCODE

if (-not $NoSheet -and $code -eq 0) {
    Write-Host "`n生成预览拼图..." -ForegroundColor Cyan
    & $py (Join-Path $PSScriptRoot "..\src\contact_sheet.py") --dir $Out
}
exit $code
