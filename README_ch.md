# 老照片数字化流水线

> 用 Windows 电脑 + Android 手机，把一摞实体老照片自动拍下来、裁剪修复、按人脸分组，全程在本机完成。

An end-to-end, privacy-first pipeline for digitizing old family photos: auto-capture via ADB, perspective correction and enhancement with OpenCV/Pillow, and local face grouping with InsightFace. Everything runs on your own machine.

> English README: [README.md](README.md)

---

## 这个项目解决什么问题

- 家里有一大摞实体老照片，不想买扫描仪，也不想花钱外包。
- 手机翻拍有反光、偏色、透视，手工裁剪、拉正、校色太慢。
- 修完之后，还想按人分组、按时间整理，最后按人分享给家人。

这个项目把这几件事串成了一条流水线：

```text
手机相机 ──ADB──> data/inbox ──enhance──> output/01_母版、02_修复版、03_分享版、04_报告
                                                   │
                                                   └──face_group──> output/05_人物（聚类 + 复核页）
```

## 功能

- **自动拍摄**：电脑通过 ADB 控制手机，定时抓取取景画面做差分；检测到换照片后自动按快门，并语音提示“下一张”。
- **裁剪与修复**：自动找相纸四角、透视校正、裁掉垫布边、白平衡、色阶、降噪、局部对比、USM 锐化、饱和度收敛。
- **三档输出**：母版（逐字节副本 + SHA-256）、修复版、分享版；另有对比图和 `manifest.csv`。
- **本地人脸分组**：SCRFD-10G 检测 + ArcFace R50 特征 + 层次聚类，生成 HTML 复核页，人工命名/合并/移出。
- **隐私优先**：照片、人脸特征、模型权重都不进仓库；人脸推理在本机 CPU 上完成，不上传。

## 仓库不包含什么

- 任何个人照片、输出结果、模型权重。
- 强个人化的“照片总表 / 抖音相册”脚本：它们和具体家庭名单、日期、相册分配规则绑得太深，公开版先不放；需要的话可以做成配置化后再加。
- 自动上色、去尘、去划痕：这些不属于自动修复的默认范围。

## 目录结构

```text
old-photo-pipeline/
├─ src/
│  ├─ enhance.py          # 裁剪、透视、校色、降噪、锐化；输出三档 + manifest
│  ├─ preview_daemon.py   # 常驻取景差分进程（ADB 截屏）
│  ├─ contact_sheet.py    # 批量总览拼图
│  └─ face_group.py       # 人脸检测 → 特征 → 聚类 → 复核页
├─ scripts/
│  ├─ connect_phone.ps1   # 检查 ADB 连接与授权
│  ├─ shoot_one.ps1       # 拍一张并取回电脑
│  ├─ auto_capture.ps1    # 自动循环：换图检测 + 语音提示
│  ├─ process_photos.ps1  # 批量调用 enhance.py + 总览拼图
│  ├─ pull_photos.ps1     # 只读拉取手机里的最新照片
│  ├─ fix_adb_driver.ps1  # Windows 下补 ADB 接口 GUID（管理员）
│  └─ download_models.ps1 # 下载 buffalo_l 人脸模型
├─ models/
│  └─ README.md           # 模型下载与放置说明（权重不进仓库）
├─ docs/
│  ├─ setup.md            # 硬件、相机、ADB、Python 环境
│  ├─ capture.md          # 自动拍摄与换图检测
│  ├─ enhance.md          # 裁剪与修复细节
│  ├─ face-grouping.md    # 人脸分组与人工复核
│  ├─ architecture.md     # 数据流与设计取舍
│  └─ privacy.md          # 隐私与数据边界
├─ tests/
│  ├─ assets/             # 合成测试图（不含个人照片）
│  └─ test_smoke.py       # 最小冒烟测试
├─ data/                  # 输入照片（gitignore）
└─ output/                # 输出结果（gitignore）
```

## 环境要求

- **系统**：Windows 10/11（拍摄脚本依赖 PowerShell、ADB、Windows 语音合成）。
- **手机**：Android，已打开 USB 调试；默认按华为相机的界面坐标适配，其他机型需要调整坐标/控件 ID。
- **Python**：3.10 及以上。
- **ADB**：Android platform-tools。
- **模型**：`buffalo_l` 里的 `det_10g.onnx`、`w600k_r50.onnx`（见 `models/README.md`）。

## 快速开始

```powershell
git clone <your-repo-url> old-photo-pipeline
cd old-photo-pipeline

python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt

# 下载人脸模型（也可以按 models/README.md 手动放置）
.\scripts\download_models.ps1

# 1. 连接手机（手机先打开 USB 调试并授权）
.\scripts\connect_phone.ps1

# 2. 拍一张测试
.\scripts\shoot_one.ps1 -Mode 专业

# 3. 自动循环：放一张、换一张
.\scripts\auto_capture.ps1

# 4. 批量裁剪/修复
.\scripts\process_photos.ps1 -Source phone -Inset 2

# 5. 人脸分组
python src\face_group.py
```

跑完人脸分组后，打开 `output\05_人物\复核.html`：给每组填名字，合并同一个人，移出混进来的脸，导出 `人物命名.json`。下一次运行 `python src\face_group.py --review 人物命名.json` 应用复核结果。

## 配置

脚本默认使用项目内的相对路径，可以用参数或环境变量覆盖：

| 变量 | 作用 | 默认 |
|---|---|---|
| `ADB_PATH` | adb 可执行文件路径 | PATH 里的 `adb` |
| `PHOTO_PYTHON` | Python 可执行文件路径 | `python` |
| `PHOTO_TMP` | ADB 临时拉取目录 | 系统临时目录 |
| `FACE_MODEL_DIR` | buffalo_l 模型目录 | `models/buffalo_l` |

拍摄相关参数（不同手机需要调整）：

- `-CameraPackage`：相机包名，默认 `com.huawei.camera`
- `-ShutterId`：快门按钮 resource-id，默认 `<CameraPackage>:id/shutter_button`
- `-PhotoTabX`、`-ProTabX`、`-TabY`：相机模式标签坐标
- `-DefaultShutterX`、`-DefaultShutterY`：找不到快门控件时的兜底坐标

项目默认按 **1088×2400** 的华为相机界面调试；换机型时先用 `shoot_one.ps1` 验证，再跑 `auto_capture.ps1`。

## 输出结构

```text
output/
├─ 01_母版/        # 原始拍摄文件逐字节副本 + SHA-256
├─ 02_修复版/      # 全分辨率修复结果
├─ 03_分享版/      # 长边 2000
├─ 04_报告/        # 对比图、manifest.csv、总览拼图
└─ 05_人物/        # 人脸检测、聚类、复核页、命名结果
```

## 测试

```powershell
python tests\test_smoke.py
```

测试只用 `tests/assets/` 里的合成图，不会碰 `data/` 或 `output/`。

## 设计取舍

- **母版只读**：原始文件单独存一份，用一个字节都不改；修复版另存，随时可以重跑。
- **拿不准就标“待核”**：找角不可靠、边距太窄、手入镜、空垫布，都会交给人工复核，不硬裁。
- **方向不靠猜**：人脸判向不可靠；方向用人工旋转表逐张确认。
- **清晰化不是 AI 脑补**：手机翻拍的分辨率已经够高；不做 AI 放大，避免“猜”出原图没有的细节。
- **人脸只做候选**：模型负责找脸、聚类，命名和合并由人完成。

## 常见问题

- **`adb devices` 为空**：检查数据线、USB 调试、手机授权；华为手机还需要打开“仅充电模式下允许 ADB 调试”。Windows 驱动问题见 `scripts/fix_adb_driver.ps1` 和 `docs/capture.md`。
- **拍出来的照片是横的/倒的**：不同批次手机存图方向会变，用 `-Rotate` 或人工旋转表；不要依赖人脸自动判向。
- **照片裁进去了**：拍摄时四周留 2~3 cm 垫布，让照片占画面 55%~70%。
- **人脸分组不准**：跨年龄、黑白、侧脸、小脸都会出错，复核页必须人工确认。

## 隐私

- 仓库里没有照片、人名、设备序列号和模型权重。
- 人脸检测和特征提取全程本机 CPU 运行，不上传；模型权重也不在仓库里。
- 分享到任何公开平台前，先征得家人同意；孩子的脸优先打码。

详见 [docs/privacy.md](docs/privacy.md)。

## 致谢

- [InsightFace](https://github.com/deepinsight/insightface) 的 SCRFD-10G 与 ArcFace R50 模型
- OpenCV、Pillow、ONNX Runtime
- ADB / Android platform-tools

## License

[Apache-2.0](LICENSE)
