# 环境与拍摄准备

## 1. 硬件

- 一台能拍照的 Android 手机；
- 一个俯拍支架（或翻拍架），手机镜头垂直朝下；
- 一根能传数据的 USB 线；
- 一块黑色/深灰色垫布（吸光、背景干净）；
- 一台 Windows 电脑；
- 可选：两盏可调色温柔光灯、柔光纸、18% 灰卡。
- 不要用环形补光灯：它会在光面照片上留下一圈高光。

镜头离照片约 35~45 cm；照片占画面 55%~70%，四周留 2~3 cm 垫布。拍得太满，自动找角会把照片内部当成边界，裁切就会切进画面。

## 2. 相机设置

用系统相机的“专业模式”（有的手机叫“专家模式”），不要用扫描类 App——扫描 App 会自动压缩、锐化、加滤镜，母版就不干净了。

- 主摄 1x；不要超广角，不要数码变焦；
- ISO 100~200；白平衡锁 5000~5500K；
- 关闭 HDR、美颜、AI 场景识别、人像模式；
- 对焦锁定在照片平面，支架固定后不要再动；
- 最高画质 JPEG；
- 如果有“每 20~40 张拍一张灰卡”的习惯更好，没有也能用逐张自动白平衡。

## 3. 手机端

1. 打开开发者模式（设置 → 关于手机 → 连续点版本号）。
2. 打开 **USB 调试**。
3. 华为/部分 HarmonyOS 机型还需要打开 **“仅充电模式下允许 ADB 调试”**。
4. 插线后，手机上勾选“始终允许”并点允许。
5. USB 连接方式选“传输文件”更稳定。

手机重启后 USB 调试可能自动关闭，需要重新打开。

## 4. 电脑端

要求：

- Windows 10/11；
- PowerShell 7（或 Windows PowerShell 5.1）；
- Python 3.10+；
- Android platform-tools（`adb`）；
- `git`（可选，用于克隆仓库）。

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

如果 `adb` 不在 PATH 里，用环境变量 `ADB_PATH` 或脚本参数 `-Adb` 指定：

```powershell
$env:ADB_PATH = "C:\platform-tools\adb.exe"
$env:PHOTO_PYTHON = "C:\Python312\python.exe"
```

`fix_adb_driver.ps1` 需要管理员权限，只修改 ADB 接口的 `DeviceInterfaceGUIDs`，可逆；只在 `adb devices` 为空、设备管理器里 ADB Interface 状态正常时尝试。

## 5. 模型

人脸分组需要 `models/buffalo_l/det_10g.onnx` 和 `w600k_r50.onnx`。下载方式见 [models/README.md](../models/README.md) 或运行：

```powershell
.\scripts\download_models.ps1
```

## 6. 第一次跑通

```powershell
.\scripts\connect_phone.ps1
.\scripts\shoot_one.ps1 -Mode 专业
.\scripts\process_photos.ps1 -Limit 1
python tests\test_smoke.py
```

确认单张能拍、能裁、能修，再跑自动循环：

```powershell
.\scripts\auto_capture.ps1
```

自动循环默认按 1088×2400 的华为相机界面适配。换机型时，先用 `shoot_one.ps1` 验证快门/模式坐标，再调整 `auto_capture.ps1` 的 `-CameraPackage`、`-ShutterId`、`-PhotoTabX`、`-ProTabX`、`-TabY` 等参数。

## 7. 目录约定

```text
data/inbox/       # 放进来的原始拍摄文件
output/01_母版/   # 原始文件逐字节副本 + SHA-256
output/02_修复版/
output/03_分享版/
output/04_报告/
output/05_人物/
```

`data/`、`output/`、`models/` 都在 `.gitignore` 里，不会把个人照片或模型提交到 Git。
