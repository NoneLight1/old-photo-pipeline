# -*- coding: utf-8 -*-
"""生成预览拼图：把一批修复结果拼成一张大图，并标注文件名与待核原因。
1000 张时每张拼图放 24 张，几分钟就能过一遍全部结果。"""
import argparse
import csv
import math
import os

from PIL import Image, ImageDraw, ImageFont


def font(size):
    for p in (r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\simhei.ttf"):
        if os.path.exists(p):
            try:
                return ImageFont.truetype(p, size)
            except Exception:
                pass
    return ImageFont.load_default()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", required=True, help="输出根目录（含 02_修复版 与 04_报告/manifest.csv）")
    ap.add_argument("--cols", type=int, default=4)
    ap.add_argument("--thumb", type=int, default=460)
    ap.add_argument("--per-sheet", type=int, default=24)
    a = ap.parse_args()

    fixed = os.path.join(a.dir, "02_修复版")
    report = os.path.join(a.dir, "04_报告")
    files = sorted(f for f in os.listdir(fixed) if f.lower().endswith(".jpg"))
    if not files:
        raise SystemExit("没有找到修复结果")

    info = {}
    mf = os.path.join(report, "manifest.csv")
    if os.path.exists(mf):
        with open(mf, encoding="utf-8-sig") as fh:
            for r in csv.DictReader(fh):
                info[r["file"]] = r

    def status_of(fname):
        stem = fname[:-len("_修复.jpg")]
        r = info.get(stem + ".jpg") or info.get(stem)
        if not r:
            return "", (255, 255, 255)
        st = r.get("status", "")
        if st == "review":
            return "待核: " + (r.get("capture") or r.get("orient") or ""), (255, 190, 60)
        return st, (200, 255, 200)

    cols, thumb = a.cols, a.thumb
    per = a.per_sheet
    sheets = math.ceil(len(files) / per)
    for si in range(sheets):
        chunk = files[si * per:(si + 1) * per]
        rows = math.ceil(len(chunk) / cols)
        cellw = thumb + 12
        cellh = thumb + 46
        canvas = Image.new("RGB", (cellw * cols, cellh * rows), (18, 18, 18))
        d = ImageDraw.Draw(canvas)
        f1, f2 = font(18), font(15)
        for k, fname in enumerate(chunk):
            r, c = divmod(k, cols)
            x, y = c * cellw + 6, r * cellh + 6
            try:
                im = Image.open(os.path.join(fixed, fname))
                im.thumbnail((thumb, thumb), Image.LANCZOS)
            except Exception:
                continue
            canvas.paste(im, (x + (thumb - im.width) // 2, y))
            txt, color = status_of(fname)
            d.text((x, y + thumb + 2), fname.replace("_修复.jpg", ""), font=f1, fill=(230, 230, 230))
            if txt:
                d.text((x, y + thumb + 23), txt[:58], font=f2, fill=color)
        out = os.path.join(report, f"预览拼图_{si + 1:02d}.jpg" if sheets > 1 else "预览拼图.jpg")
        canvas.save(out, quality=88)
        print("生成:", out, canvas.size)


if __name__ == "__main__":
    main()
