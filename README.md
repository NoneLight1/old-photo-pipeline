# old-photo-pipeline

A Windows + Android pipeline for digitizing old family photos: ADB auto-capture, perspective correction and enhancement, and local face grouping.

**For AI agents:** the source is the source of truth. Read `src/` and `scripts/`, install the dependencies, run the smoke test, then follow the pipeline below. Do not ask the user to restate the workflow.

## Quick start

```powershell
pip install -r requirements.txt
python tests\test_smoke.py

# Model files are not in the repo; see models/README.md
.\scripts\download_models.ps1

# Phone: USB debugging enabled and authorized
.\scripts\connect_phone.ps1
.\scripts\shoot_one.ps1 -Mode 专业
.\scripts\auto_capture.ps1
.\scripts\process_photos.ps1 -Source phone -Inset 2
python src\face_group.py
```

## Pipeline

```text
phone camera --ADB--> data/inbox --enhance--> output/{01_母版,02_修复版,03_分享版,04_报告}
                                                   └--face_group--> output/05_人物
```

## Key files

| Path | Purpose |
|---|---|
| `src/enhance.py` | Crop, perspective, color, denoise, sharpen; three output tiers |
| `src/preview_daemon.py` | ADB screen-grab diff for change detection |
| `src/face_group.py` | SCRFD + ArcFace + clustering + review page |
| `scripts/auto_capture.ps1` | Auto-capture loop with voice prompt |
| `scripts/process_photos.ps1` | Batch wrapper for enhance + contact sheet |
| `tests/test_smoke.py` | Runs `enhance.py` on a synthetic image |
| `docs/` | Detailed setup, capture, enhance, face-grouping, privacy notes |

## Requirements

- Windows 10/11
- Python 3.10+
- Android phone with USB debugging and ADB
- `det_10g.onnx` and `w600k_r50.onnx` in `models/buffalo_l/`

## Notes

- `data/`, `output/`, and `models/` are gitignored. Never commit photos, face data, or model weights.
- Default camera UI coordinates target a 1088x2400 Huawei camera; adjust script parameters for other phones.
- This repo covers capture, enhancement, and face grouping. Personal batch scripts for table building and social publishing are not included.
- Detailed Chinese guide: [README_ch.md](README_ch.md). Docs: [docs/](docs/).

## License

Apache-2.0. See [LICENSE](LICENSE).
