# 下载 InsightFace buffalo_l 模型，放到 models\buffalo_l\
# 用法：.\scripts\download_models.ps1
param(
    [string]$Url = "https://github.com/deepinsight/insightface/releases/download/v0.7/buffalo_l.zip"
)

$ErrorActionPreference = 'Stop'
$root = Join-Path $PSScriptRoot ".."
$models = Join-Path $root "models"
$dst = Join-Path $models "buffalo_l"
$need = @("det_10g.onnx", "w600k_r50.onnx")

if (-not (Test-Path $models)) { New-Item -ItemType Directory -Force -Path $models | Out-Null }
if (-not (Test-Path $dst)) { New-Item -ItemType Directory -Force -Path $dst | Out-Null }

$missing = $need | Where-Object { -not (Test-Path (Join-Path $dst $_)) }
if (-not $missing) {
    Write-Host "模型已存在：$dst"
    exit 0
}

$tmp = Join-Path $models "_buffalo_tmp"
$zip = Join-Path $models "buffalo_l.zip"
if (Test-Path $tmp) { Remove-Item -Recurse -Force $tmp }
if (Test-Path $zip) { Remove-Item -Force $zip }

Write-Host "下载 $Url ..."
Invoke-WebRequest -Uri $Url -OutFile $zip -UseBasicParsing
Write-Host "解压..."
Expand-Archive -Path $zip -DestinationPath $tmp -Force

$src = if (Test-Path (Join-Path $tmp "buffalo_l")) { Join-Path $tmp "buffalo_l" } else { $tmp }
Get-ChildItem -Path $src -Filter "*.onnx" | ForEach-Object {
    Copy-Item -LiteralPath $_.FullName -Destination (Join-Path $dst $_.Name) -Force
}

Remove-Item -Recurse -Force $tmp
Remove-Item -Force $zip

$missing = $need | Where-Object { -not (Test-Path (Join-Path $dst $_)) }
if ($missing) {
    Write-Host ("缺少模型文件：" + ($missing -join ", ")) -ForegroundColor Red
    exit 1
}
Write-Host "完成：$dst" -ForegroundColor Green
