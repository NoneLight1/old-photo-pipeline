# 人脸模型

`face_group.py` 需要 InsightFace 的 `buffalo_l` 里的两个 ONNX 文件：

```text
models/
└─ buffalo_l/
   ├─ det_10g.onnx     # SCRFD-10G 人脸检测
   └─ w600k_r50.onnx   # ArcFace R50 特征提取
```

模型权重不进仓库（体积约 200 MB）。

## 方式一：用脚本下载

```powershell
.\scripts\download_models.ps1
```

脚本会下载 `buffalo_l.zip` 并放到 `models/buffalo_l/`。若网络访问 GitHub 较慢，可以用方式二手动放。

## 方式二：手动下载

1. 下载 InsightFace 官方发布包（`buffalo_l.zip`）：
   <https://github.com/deepinsight/insightface/releases/download/v0.7/buffalo_l.zip>
2. 解压后，把 `det_10g.onnx` 和 `w600k_r50.onnx` 放到 `models/buffalo_l/`。
3. 其余文件（如 `2d106det.onnx`、`genderage.onnx`）本项目的核心流程用不到，可以保留也可以删除。

## 方式三：从 insightface 包缓存里复制

如果本机装过 `insightface` 并下载过 `buffalo_l`，文件通常在：

```text
%USERPROFILE%\.insightface\models\buffalo_l\
```

把其中的 `det_10g.onnx` 和 `w600k_r50.onnx` 复制到本项目的 `models/buffalo_l/` 即可。

## 校验

```powershell
python src\face_group.py --help
# 确认两个 onnx 文件存在后，再跑：
python src\face_group.py --in-dir output\03_分享版 --out-dir output\05_人物
```

## 许可说明

本仓库不包含模型权重。使用前请阅读 InsightFace 及其模型发布的许可条款；商业使用请自行确认授权。
