# -*- coding: utf-8 -*-
"""
老照片批量修复 —— 试点版 v1

流程：母版逐字节归档 → 去偏色 → 提对比(褪色补救) → 降噪 → 局部自适应对比 → 锐化 → 可选放大
产出：
  01_母版/      原始扫描件逐字节副本（永不改动，作为事实基准）
  02_修复版/    全分辨率修复结果 JPEG q95
  03_分享版/    长边 2000px，发微信/相册用
  04_报告/      前后对比图 + manifest.csv 清单（含 SHA-256）

依赖：Pillow + numpy（必需），OpenCV（可选，装了质量更好，没装自动降级）
用法：见 scripts/process_photos.ps1
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import os
import shutil
import sys
import tempfile
import time
import traceback
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageOps, ImageFilter

try:
    import cv2
    HAS_CV2 = True
except Exception:
    HAS_CV2 = False

EXTS = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".bmp", ".webp"}

# 是否把四边吸附到梯度峰值：能收掉多余垫布，但在低对比边的照片上可能切进画面
SNAP_EDGES = False

# iPhone 直出 HEIC 时自动支持（装了 pillow-heif 才生效，没装不影响）
try:
    import pillow_heif
    pillow_heif.register_heif_opener()
    EXTS |= {".heic", ".heif"}
except Exception:
    pass

# ---------------------------------------------------------------- 基础工具


def sha256(path, chunk=1 << 20):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(chunk), b""):
            h.update(b)
    return h.hexdigest()


def _font(size):
    for p in (r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\msyhbd.ttc",
              r"C:\Windows\Fonts\simhei.ttf", r"C:\Windows\Fonts\arial.ttf"):
        if os.path.exists(p):
            try:
                return ImageFont.truetype(p, size)
            except Exception:
                pass
    return ImageFont.load_default()


def load_rgb(path):
    """读图 -> (RGB uint8 array, 是否灰度, 原始尺寸)"""
    with Image.open(path) as im:
        im = ImageOps.exif_transpose(im)
        gray = im.mode in ("L", "LA", "1", "I;16", "I")
        arr = np.asarray(im.convert("RGB"), dtype=np.uint8)
    return arr, gray


# ---------------------------------------------------------------- 算法环节


def autocrop_white(img, thresh=244, frac=0.985, max_frac=0.10):
    """裁掉扫描带入的白纸边（保守：每侧最多裁 10%，防止误伤亮背景照片）"""
    h, w = img.shape[:2]
    g = img.mean(axis=2)
    white = g > thresh

    def run(seq, limit):
        cut = 0
        for m in seq:
            if cut >= limit or not m:
                break
            cut += 1
        return cut

    top = run((white[y].mean() >= frac for y in range(h)), int(h * max_frac))
    bottom = run((white[h - 1 - y].mean() >= frac for y in range(h)), int(h * max_frac))
    left = run((white[:, x].mean() >= frac for x in range(w)), int(w * max_frac))
    right = run((white[:, w - 1 - x].mean() >= frac for x in range(w)), int(w * max_frac))

    y0, y1, x0, x1 = top, h - bottom, left, w - right
    if (y1 - y0) < h * 0.5 or (x1 - x0) < w * 0.5:
        return img, (0, 0, 0, 0)
    return img[y0:y1, x0:x1], (left, top, right, bottom)


def white_balance(img, strength=1.0):
    """白块法校色：取最亮的 0.5% 像素当“纸白”，拉平各通道增益。专治发黄/发青。"""
    f = img.astype(np.float32)
    lum = 0.299 * f[..., 0] + 0.587 * f[..., 1] + 0.114 * f[..., 2]
    thr = max(float(np.percentile(lum, 99.5)), 1.0)
    sel = lum >= thr
    if sel.sum() < 100:
        return img
    ref = np.array([f[..., c][sel].mean() for c in range(3)], dtype=np.float32)
    if ref.min() < 20:
        return img
    gains = np.clip(ref.mean() / np.maximum(ref, 1e-3), 0.55, 1.9)
    gains = 1.0 + strength * (gains - 1.0)
    return np.clip(f * gains, 0, 255).astype(np.uint8)


def auto_levels(img, low=0.5, high=99.5, strength=1.0):
    """亮度域黑白场拉伸：补救褪色、灰雾。三通道同一变换，不破坏色相。"""
    f = img.astype(np.float32)
    y = 0.299 * f[..., 0] + 0.587 * f[..., 1] + 0.114 * f[..., 2]
    lo, hi = np.percentile(y, [low, high])
    if hi - lo < 8:
        return img
    lo = float(max(lo, 0.0))
    hi = float(min(hi, 255.0))
    out = (f - lo) * (255.0 / (hi - lo))
    out = f + strength * (out - f)
    return np.clip(out, 0, 255).astype(np.uint8)


def denoise(img, h=5.0):
    if HAS_CV2:
        bgr = cv2.cvtColor(img, cv2.COLOR_RGB2BGR)
        out = cv2.fastNlMeansDenoisingColored(bgr, None, float(h), float(h), 7, 21)
        return cv2.cvtColor(out, cv2.COLOR_BGR2RGB)
    return np.asarray(Image.fromarray(img).filter(ImageFilter.MedianFilter(3)))


def local_contrast(img, clip=1.2, tile=8):
    if not HAS_CV2:
        return np.asarray(ImageOps.autocontrast(Image.fromarray(img), cutoff=0))
    lab = cv2.cvtColor(img, cv2.COLOR_RGB2LAB)
    l, a, b = cv2.split(lab)
    l = cv2.createCLAHE(clipLimit=clip, tileGridSize=(tile, tile)).apply(l)
    return cv2.cvtColor(cv2.merge([l, a, b]), cv2.COLOR_LAB2RGB)


def unsharp(img, sigma=1.2, amount=0.75, thresh=2.0):
    """带阈值的 USM：只锐化真实边缘，不去放大噪点"""
    f = img.astype(np.float32)
    if HAS_CV2:
        blur = cv2.GaussianBlur(f, (0, 0), sigma)
    else:
        blur = np.asarray(Image.fromarray(img).filter(ImageFilter.GaussianBlur(sigma))).astype(np.float32)
    diff = f - blur
    if thresh > 0:
        w = np.clip((np.abs(diff) - thresh) / max(thresh, 1e-3), 0, 1)
        diff *= w
    return np.clip(f + amount * diff, 0, 255).astype(np.uint8)


def adjust_saturation(img, factor=1.0):
    """饱和度收敛：老照片修复后常见“颜色发艳”，低于 1.0 往回压一点更耐看"""
    if abs(factor - 1.0) < 1e-3:
        return img
    if not HAS_CV2:
        from PIL import ImageEnhance
        return np.asarray(ImageEnhance.Color(Image.fromarray(img)).enhance(factor))
    hsv = cv2.cvtColor(img, cv2.COLOR_RGB2HSV).astype(np.float32)
    hsv[..., 1] = np.clip(hsv[..., 1] * factor, 0, 255)
    return cv2.cvtColor(hsv.astype(np.uint8), cv2.COLOR_HSV2RGB)


def upscale(img, factor):
    """传统 LANCZOS 放大 + 补偿锐化。不是 AI 补细节，只用于打印尺寸。"""
    h, w = img.shape[:2]
    im = Image.fromarray(img).resize((int(w * factor), int(h * factor)), Image.LANCZOS)
    return unsharp(np.asarray(im), sigma=1.0, amount=0.45, thresh=2.5)


# ---------------------------------------------------------------- 手机翻拍专用


def gains_from_ref(path):
    """用灰卡/白纸的标定帧算出色偏增益，整批套用，保证同批次色调一致。"""
    arr, _ = load_rgb(path)
    h, w = arr.shape[:2]
    patch = arr[int(h * .3):int(h * .7), int(w * .3):int(w * .7)]
    ref = patch.reshape(-1, 3).astype(np.float32).mean(axis=0)
    if ref.min() < 5:
        return None
    return np.clip(ref.mean() / np.maximum(ref, 1e-3), 0.5, 2.0)


def _bg_color(img, k_frac=0.04):
    """用四角小块颜色的中位数估计垫布颜色（支持灰度/彩色输入）"""
    h, w = img.shape[:2]
    k = max(4, int(min(h, w) * k_frac))
    patches = [img[:k, :k], img[:k, -k:], img[-k:, :k], img[-k:, -k:]]
    parts = [p.reshape(-1, p.shape[-1]) if p.ndim == 3 else p.reshape(-1, 1) for p in patches]
    return np.median(np.concatenate(parts), axis=0)


def _order_quad(pts):
    """排序为 左上、右上、右下、左下"""
    pts = np.asarray(pts, dtype=np.float32).reshape(4, 2)
    s = pts.sum(axis=1)
    d = pts[:, 1] - pts[:, 0]
    return np.array([pts[np.argmin(s)], pts[np.argmin(d)],
                     pts[np.argmax(s)], pts[np.argmax(d)]], dtype=np.float32)


def _quad_ok(q, h, w, min_frac=0.08, max_frac=0.96):
    """几何校验：内角 55~125 度、最长边/最短边 < 4、面积占比合理"""
    for i in range(4):
        p0, p1, p2 = q[(i - 1) % 4], q[i], q[(i + 1) % 4]
        v1, v2 = p1 - p0, p2 - p1
        denom = np.linalg.norm(v1) * np.linalg.norm(v2)
        if denom < 1e-6:
            return False
        ang = np.degrees(np.arccos(np.clip(float(np.dot(v1, v2) / denom), -1, 1)))
        if not (55 <= ang <= 125):
            return False
    sides = [float(np.linalg.norm(q[(i + 1) % 4] - q[i])) for i in range(4)]
    if max(sides) / max(1e-6, min(sides)) > 4.0:
        return False
    frac = abs(cv2.contourArea(q.reshape(-1, 1, 2))) / float(h * w)
    return min_frac <= frac <= max_frac


def _edge_score(gray, quad, n=160):
    """沿四边形四条边采样梯度幅值：真照片边界的梯度远强于误检轮廓"""
    gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
    mag = np.sqrt(gx * gx + gy * gy)
    h, w = gray.shape[:2]
    scores = []
    for i in range(4):
        a, b = quad[i], quad[(i + 1) % 4]
        t = np.linspace(0.05, 0.95, n)[:, None]
        pts = a[None, :] * (1 - t) + b[None, :] * t
        xs = np.clip(pts[:, 0].round().astype(int), 0, w - 1)
        ys = np.clip(pts[:, 1].round().astype(int), 0, h - 1)
        vals = []
        for dx in (-2, 0, 2):
            for dy in (-2, 0, 2):
                xx = np.clip(xs + dx, 0, w - 1)
                yy = np.clip(ys + dy, 0, h - 1)
                vals.append(mag[yy, xx])
        scores.append(np.stack(vals).max(axis=0).mean())
    return float(np.mean(scores))


def _illum_quad(small):
    """光照归一化分割：除以大尺度模糊，把"相纸 vs 垫布"的亮度差从光照渐变里剥离出来，
    再取最大连通域的凸包最小外接矩形。对"照片几乎占满画面"的拍法最稳。"""
    sh, sw = small.shape[:2]
    f = small.astype(np.float32)
    blur = cv2.GaussianBlur(f, (0, 0), min(sh, sw) / 9.0)
    lum = np.zeros((sh, sw), np.float32)
    for c, wgt in ((0, .299), (1, .587), (2, .114)):
        lum += wgt * (f[..., c] / (blur[..., c] + 1e-3))
    mask = (lum > 1.08).astype(np.uint8) * 255
    k = max(5, int(min(sh, sw) * 0.012)) | 1
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((k, k), np.uint8), 3)
    n, lab, stats, _ = cv2.connectedComponentsWithStats(mask, 8)
    if n < 2:
        return None
    idx = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
    blob = ((lab == idx) * 255).astype(np.uint8)
    cnts, _ = cv2.findContours(blob, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not cnts:
        return None
    c = max(cnts, key=cv2.contourArea)
    if cv2.contourArea(c) < sh * sw * 0.05:
        return None
    hull = cv2.convexHull(c)
    q = _order_quad(cv2.boxPoints(cv2.minAreaRect(hull)))
    return q if _quad_ok(q, sh, sw) else None


def _closed_quad(small):
    """相纸被垫布围住、且四周留边时的可靠做法：
    阈值 = max(Otsu, 外圈垫布亮度的 95 分位 + 余量)，保证垫布最亮的纹理点也不被误判；
    取"不与画框相连的最大亮连通块"= 相纸（贴画框的是垫布），再取凸包最小外接矩形。"""
    sh, sw = small.shape[:2]
    g = cv2.cvtColor(small, cv2.COLOR_RGB2GRAY)
    gb = cv2.GaussianBlur(g, (0, 0), max(2.0, min(sh, sw) * 0.004))
    ke, me = max(3, int(sh * 0.03)), max(3, int(sw * 0.03))
    ring = np.concatenate([gb[:ke, :].ravel(), gb[-ke:, :].ravel(),
                           gb[:, :me].ravel(), gb[:, -me:].ravel()])
    t_otsu, _ = cv2.threshold(gb, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    th = max(float(t_otsu), float(np.percentile(ring, 95)) + 8.0)
    m = (gb > th).astype(np.uint8) * 255
    k = max(5, int(min(sh, sw) * 0.05)) | 1
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((k, k), np.uint8), 4)
    n, lab, stats, _ = cv2.connectedComponentsWithStats(m, 8)
    best, ba = None, 0
    for i in range(1, n):
        x, y, bw, bh, a = stats[i]
        if x <= 2 or y <= 2 or x + bw >= sw - 2 or y + bh >= sh - 2:
            continue                      # 与画框相连 = 垫布
        if a > ba:
            best, ba = i, a
    if best is None:
        return None
    cnts, _ = cv2.findContours((lab == best).astype(np.uint8) * 255,
                               cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not cnts:
        return None
    c = max(cnts, key=cv2.contourArea)
    if cv2.contourArea(c) < sh * sw * 0.10:
        return None
    hull = cv2.convexHull(c)
    q = _order_quad(cv2.boxPoints(cv2.minAreaRect(hull)))
    return q if _quad_ok(q, sh, sw) else None


def _enclosed_quad(small, lo=40, hi=100):
    """封闭边缘包围区：从画框四边向内泛洪，进不去的大块封闭区域 = 相纸。
    专治相纸内容偏暗、与垫布亮度接近的照片（亮区法会失效）。"""
    if not HAS_CV2:
        return None
    sh, sw = small.shape[:2]
    g = cv2.cvtColor(small, cv2.COLOR_RGB2GRAY)
    gb = cv2.GaussianBlur(g, (5, 5), 0)
    edges = cv2.dilate(cv2.Canny(gb, lo, hi), np.ones((5, 5), np.uint8), 2)
    free = (edges == 0).astype(np.uint8)
    h, w = free.shape
    mask = np.zeros((h + 2, w + 2), np.uint8)
    seeds = [(0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1),
             (w // 2, 0), (w // 2, h - 1), (0, h // 2), (w - 1, h // 2)]
    for sx, sy in seeds:
        if free[sy, sx] == 1:
            cv2.floodFill(free, mask, (sx, sy), 2)
    enclosed = (free == 1).astype(np.uint8) * 255
    n, lab, stats, _ = cv2.connectedComponentsWithStats(enclosed, 8)
    if n < 2:
        return None
    best, ba = None, 0
    for i in range(1, n):
        if stats[i, cv2.CC_STAT_AREA] > ba:
            best, ba = i, stats[i, cv2.CC_STAT_AREA]
    if best is None:
        return None
    cnts, _ = cv2.findContours((lab == best).astype(np.uint8) * 255,
                               cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not cnts:
        return None
    c = max(cnts, key=cv2.contourArea)
    if cv2.contourArea(c) < sh * sw * 0.08:
        return None
    hull = cv2.convexHull(c)
    q = _order_quad(cv2.boxPoints(cv2.minAreaRect(hull)))
    return q if _quad_ok(q, sh, sw) else None


def _mask_quads(small):
    """三种互补的候选掩膜，各自给出一个四边形"""
    sh, sw = small.shape[:2]
    gray = cv2.cvtColor(small, cv2.COLOR_RGB2GRAY)
    blur = cv2.GaussianBlur(gray, (0, 0), 3)
    k = max(5, int(min(sh, sw) * 0.012)) | 1
    kernel = np.ones((k, k), np.uint8)

    masks = []
    # 1) Otsu 亮度分割（白边/亮照片最有效）
    _, m1 = cv2.threshold(blur, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    masks.append(("otsu", cv2.morphologyEx(m1, cv2.MORPH_CLOSE, kernel, iterations=3)))

    # 2) 垫布色差分 + 模糊（压掉织物纹理与光照渐变）
    bg = float(np.median(_bg_color(blur)))
    diff = np.abs(blur.astype(np.int16) - np.int16(bg))
    m2 = (diff > 20).astype(np.uint8) * 255
    masks.append(("bgdiff", cv2.morphologyEx(m2, cv2.MORPH_CLOSE, kernel, iterations=2)))

    # 3) 亮度相对中位数的偏离（对灰底/深色照片兜底）
    med = float(np.median(blur))
    m3 = (np.abs(blur.astype(np.int16) - med) > 28).astype(np.uint8) * 255
    masks.append(("median", cv2.morphologyEx(m3, cv2.MORPH_CLOSE, kernel, iterations=2)))

    out = []
    cq = _closed_quad(small)
    if cq is not None:
        out.append(("closed", cq))
    eq = _enclosed_quad(small)
    if eq is not None:
        out.append(("enclosed", eq))
    iq = _illum_quad(small)
    if iq is not None:
        area = abs(cv2.contourArea(iq.reshape(-1, 1, 2)))
        maybe_full = area > 0.85 * sh * sw
        if not (maybe_full and (cq is not None or eq is not None)):
            out.append(("illum", iq))

    for tag, m in masks:
        cnts, _ = cv2.findContours(m, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        if not cnts:
            continue
        c = max(cnts, key=cv2.contourArea)
        peri = cv2.arcLength(c, True)
        for eps in (0.01, 0.02, 0.03, 0.05):
            ap = cv2.approxPolyDP(c, eps * peri, True)
            if len(ap) == 4:
                q = _order_quad(ap)
                if _quad_ok(q, sh, sw):
                    out.append((tag, q))
                break
        else:
            q = _order_quad(cv2.boxPoints(cv2.minAreaRect(c)))
            if _quad_ok(q, sh, sw):
                out.append((tag + "+rect", q))
    return out


def _line_color(img, quad, n=120):
    """沿四边形四条边采样像素的平均颜色（不建掩膜，省内存）"""
    pts = []
    for i in range(4):
        a, b = quad[i], quad[(i + 1) % 4]
        t = np.linspace(0.05, 0.95, n)[:, None]
        pts.append(a[None, :] * (1 - t) + b[None, :] * t)
    pts = np.concatenate(pts)
    h, w = img.shape[:2]
    xs = np.clip(pts[:, 0].round().astype(int), 0, w - 1)
    ys = np.clip(pts[:, 1].round().astype(int), 0, h - 1)
    return img[ys, xs].astype(np.float32).mean(axis=0)


def _refine_quad_to_mat(img, quad, bg, max_frac=0.22, step=0.008):
    """四边形比照片小时，向外扩张到垫布边缘为止（修正“切进画面里”的误检）"""
    h, w = img.shape[:2]
    bg = np.asarray(bg, np.float32).ravel()
    if bg.size == 1:
        bg = np.repeat(bg, 3)
    cur = quad
    f = 0.0
    while f < max_frac:
        nxt = _expand_quad(quad, f + step)
        if (nxt[:, 0].min() < 2 or nxt[:, 0].max() > w - 3 or
                nxt[:, 1].min() < 2 or nxt[:, 1].max() > h - 3):
            return _expand_quad(quad, f)          # 已顶到画框：相纸出画了
        if float(np.abs(_line_color(img, nxt) - bg).sum()) < 45:
            return cur                            # 这一圈已是垫布
        cur, f = nxt, f + step
    return quad                                   # 一路没找到垫布：保持原判，不冒险外扩


def _line_color_pts(img, p0, p1, n=100):
    t = np.linspace(0.05, 0.95, n)[:, None]
    pts = p0[None, :] * (1 - t) + p1[None, :] * t
    h, w = img.shape[:2]
    xs = np.clip(pts[:, 0].round().astype(int), 0, w - 1)
    ys = np.clip(pts[:, 1].round().astype(int), 0, h - 1)
    return img[ys, xs].astype(np.float32).mean(axis=0)


def boundary_check(img, quad, band=0.014):
    """判据：真照片的四条边，外侧应是同一块垫布（四色接近），且内外有明显突变。
    返回 (对比度, 四条外侧边之间的最大色差)。"""
    h, w = img.shape[:2]
    c = quad.mean(axis=0)
    outs, ins = [], []
    for i in range(4):
        a, b = quad[i], quad[(i + 1) % 4]
        L = float(np.linalg.norm(b - a))
        d = (b - a) / max(L, 1e-6)
        nvec = np.array([-d[1], d[0]], dtype=np.float32)   # 垂直方向
        mid = (a + b) / 2
        if np.dot(nvec, mid - c) < 0:
            nvec = -nvec
        off = max(5.0, L * band)
        pa, pb = a + nvec * off, b + nvec * off
        qa, qb = a - nvec * off, b - nvec * off
        pa[0] = np.clip(pa[0], 0, w - 1); pb[0] = np.clip(pb[0], 0, w - 1)
        pa[1] = np.clip(pa[1], 0, h - 1); pb[1] = np.clip(pb[1], 0, h - 1)
        outs.append(_line_color_pts(img, pa, pb))
        ins.append(_line_color_pts(img, qa, qb))
    outs = np.asarray(outs, np.float32)
    ins = np.asarray(ins, np.float32)
    spread = max(float(np.abs(outs[i] - outs[j]).sum())
                 for i in range(4) for j in range(i + 1, 4))
    contrast = float(np.abs(outs.mean(axis=0) - ins.mean(axis=0)).sum())
    return contrast, spread


def _intersect(l1, l2):
    (p1, p2), (p3, p4) = l1, l2
    d1, d2 = p2 - p1, p4 - p3
    den = d1[0] * d2[1] - d1[1] * d2[0]
    if abs(den) < 1e-6:
        return None
    t = ((p3[0] - p1[0]) * d2[1] - (p3[1] - p1[1]) * d2[0]) / den
    return p1 + d1 * t


def snap_quad(img, quad, search_in=0.09, search_out=0.006, iterations=3):
    """把四条边各自沿法线吸附到梯度最强的位置（中位数偏移，抗离群），再求交点。
    凸包外接矩形天生偏大，所以只向内搜索（-6% ~ +0.6%），迭代两次收敛。"""
    if not HAS_CV2:
        return quad
    h, w = img.shape[:2]
    gray = cv2.cvtColor(img, cv2.COLOR_RGB2GRAY).astype(np.float32)
    mag = np.abs(cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)) + \
          np.abs(cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3))
    mag = cv2.GaussianBlur(mag, (5, 5), 0)

    cur = quad
    for _ in range(iterations):
        c = cur.mean(axis=0)
        lines = []
        for i in range(4):
            a, b = cur[i], cur[(i + 1) % 4]
            L = float(np.linalg.norm(b - a))
            if L < 30:
                return cur
            d = (b - a) / L
            nvec = np.array([-d[1], d[0]], np.float32)
            if np.dot(nvec, (a + b) / 2 - c) < 0:
                nvec = -nvec
            offs = np.arange(-search_in, search_out + 1e-9, 0.004) * L
            picked = []
            for t in np.linspace(0.10, 0.90, 36):
                p = a + (b - a) * t
                vals = []
                for o in offs:
                    q = p + nvec * o
                    x, y = int(round(q[0])), int(round(q[1]))
                    vals.append(mag[y, x] if (0 <= x < w and 0 <= y < h) else 0.0)
                picked.append(offs[int(np.argmax(vals))])
            shift = float(np.median(picked))
            lines.append((a + nvec * shift, b + nvec * shift))

        corners = []
        for i in range(4):
            p = _intersect(lines[i - 1], lines[i])
            if p is None:
                return cur
            corners.append(p)
        new = _order_quad(np.array(corners, np.float32))
        if not _quad_ok(new, h, w):
            return cur
        old_a = abs(cv2.contourArea(cur.reshape(-1, 1, 2)))
        new_a = abs(cv2.contourArea(new.reshape(-1, 1, 2)))
        if old_a <= 0 or not (0.55 < new_a / old_a < 1.05):
            return cur
        cur = new
    return cur


def find_photo_quad(img, min_area_frac=0.08, snap_edges=None):
    """在垫布上找照片四角：多策略候选 + 梯度打分，取边界最锐利的那个。
    找不到可靠结果时返回 None（宁可不切，也不乱切）。"""
    if snap_edges is None:
        snap_edges = SNAP_EDGES
    if not HAS_CV2:
        return None
    h, w = img.shape[:2]
    scale = 1000.0 / max(h, w)
    small = cv2.resize(img, (int(w * scale), int(h * scale)),
                       interpolation=cv2.INTER_AREA) if scale < 1 else img
    gray = cv2.cvtColor(small, cv2.COLOR_RGB2GRAY)

    cands = _mask_quads(small)
    if not cands:
        return None

    closed = [q for tag, q in cands if tag == "closed"]
    if closed:
        # 与画框不连通的封闭亮块 = 相纸，边界最贴；默认不吸附，宁可偏松不切进画面
        q = closed[0] / scale if scale < 1 else closed[0]
        return snap_quad(img, q) if snap_edges else q

    enclosed = [q for tag, q in cands if tag == "enclosed"]
    if enclosed:
        # 封闭边缘包围区（暗照片兜底）
        q = enclosed[0] / scale if scale < 1 else enclosed[0]
        return snap_quad(img, q) if snap_edges else q

    illum = [q for tag, q in cands if tag == "illum"]
    if illum:
        # 光照归一化 + 凸包给出接近正确的矩形；默认不吸附，宁可留 1~2% 垫布也不切进照片
        q = illum[0] / scale if scale < 1 else illum[0]
        return snap_quad(img, q) if snap_edges else q

    best, best_score = None, -1.0
    for tag, q in cands:
        s = _edge_score(gray, q)
        if s > best_score:
            best, best_score = q, s
    if best is None:
        return None

    full_q = best / scale if scale < 1 else best
    bg = _bg_color(img, 0.05)
    refined = _refine_quad_to_mat(img, full_q, bg, max_frac=0.30)
    return snap_quad(img, refined) if snap_edges else refined


def warp_quad(img, quad, snap=True):
    """透视校正成矩形；snap=True 时向常见相纸比例（3:2/4:3/10:7/5:4/1:1）微调，避免细长边。"""
    tl, tr, br, bl = quad
    W = int(round(max(np.linalg.norm(br - bl), np.linalg.norm(tr - tl))))
    H = int(round(max(np.linalg.norm(tr - br), np.linalg.norm(tl - bl))))
    if W < 80 or H < 80:
        return None
    if snap:
        ar = W / H
        for std in (3 / 2, 4 / 3, 10 / 7, 5 / 4, 7 / 5, 5 / 3, 1.0):
            if abs(ar - std) / std < 0.06:
                if ar < std:
                    W = int(round(H * std))
                else:
                    H = int(round(W / std))
                break
    dst = np.array([[0, 0], [W - 1, 0], [W - 1, H - 1], [0, H - 1]], dtype=np.float32)
    M = cv2.getPerspectiveTransform(quad.astype(np.float32), dst)
    return cv2.warpPerspective(img, M, (W, H), flags=cv2.INTER_CUBIC,
                               borderMode=cv2.BORDER_REPLICATE)


def dark_crop(img, thresh=35, frac=0.99, max_frac=0.12):
    """兜底：裁掉深色垫布边（找不到四角时用）"""
    h, w = img.shape[:2]
    g = img.mean(axis=2)

    def run(seq, limit):
        cut = 0
        for m in seq:
            if cut >= limit or not m:
                break
            cut += 1
        return cut

    top = run((g[y].mean() < thresh for y in range(h)), int(h * max_frac))
    bottom = run((g[h - 1 - y].mean() < thresh for y in range(h)), int(h * max_frac))
    left = run((g[:, x].mean() < thresh for x in range(w)), int(w * max_frac))
    right = run((g[:, w - 1 - x].mean() < thresh for x in range(w)), int(w * max_frac))
    y0, y1, x0, x1 = top, h - bottom, left, w - right
    if (y1 - y0) < h * .5 or (x1 - x0) < w * .5:
        return img
    return img[y0:y1, x0:x1]


# ---------------------------------------------------------------- 对比图


def make_compare(before, after, dst, maxw=1100):
    panels = []
    for img, label in ((before, "BEFORE  原片/扫描件"),
                       (after, "AFTER  修复结果")):
        im = Image.fromarray(img)
        r = maxw / im.width
        if r < 1:
            im = im.resize((maxw, max(1, int(im.height * r))), Image.LANCZOS)
        panels.append((im, label))
    pad, head = 8, 40
    H = max(p[0].height for p in panels) + head + pad
    W = sum(p[0].width for p in panels) + pad * (len(panels) + 1)
    canvas = Image.new("RGB", (W, H), (22, 22, 22))
    d = ImageDraw.Draw(canvas)
    f = _font(21)
    x = pad
    for im, label in panels:
        canvas.paste(im, (x, head))
        d.text((x + 4, 10), label, font=f, fill=(235, 235, 235))
        x += im.width + pad
    canvas.save(dst, quality=88, subsampling=1)


# ---------------------------------------------------------------- 方向与拍摄自检

_FACE = None


def _face_cascade():
    global _FACE
    if _FACE is None:
        src = os.path.join(cv2.data.haarcascades, "haarcascade_frontalface_default.xml")
        # OpenCV 的 C++ 层不认非 ASCII 路径，先复制到纯英文临时目录
        try:
            tmp = os.path.join(tempfile.gettempdir(), "dsh_haar_face.xml")
            if not os.path.exists(tmp):
                shutil.copyfile(src, tmp)
        except Exception:
            tmp = src
        c = cv2.CascadeClassifier(tmp)
        _FACE = c if not c.empty() else False
    return _FACE or None


def detect_orientation(img, max_side=900, candidates=(0, 90, 180, 270)):
    """用 Haar 人脸检测判断照片方向：在给定候选角度里选检出人脸最多的那个。
    返回 (顺时针旋转角度, 检出人脸数)。nfaces==0 表示无法判断（调用方据此标记待核）。
    手机固定摆放时可用 candidates=(90, 180)：竖版正放、横版左转 90°，只需在这两个里选。"""
    if not HAS_CV2:
        return 0, 0
    candidates = tuple(int(c) for c in candidates)
    h, w = img.shape[:2]
    s = max_side / max(h, w)
    small = cv2.resize(img, (int(w * s), int(h * s)), interpolation=cv2.INTER_AREA) if s < 1 else img
    gray = cv2.cvtColor(small, cv2.COLOR_RGB2GRAY)
    cas = _face_cascade()
    if cas is None:
        return 0, 0

    scores = {}
    for ang in candidates:
        rot = small if ang == 0 else np.asarray(
            Image.fromarray(small).rotate(-ang, expand=True))
        g = gray if ang == 0 else cv2.cvtColor(rot, cv2.COLOR_RGB2GRAY)
        faces = cas.detectMultiScale(g, scaleFactor=1.08, minNeighbors=8,
                                     minSize=(30, 30))
        n = len(faces)
        weight = float(sum(f[2] for f in faces)) if n else 0.0
        scores[ang] = (n, weight)

    best_ang, best = None, (0, 0.0)
    for ang in candidates:
        n, wgt = scores[ang]
        if n == 0:
            continue
        if n > best[0] or (n == best[0] and wgt > best[1]):
            best_ang, best = ang, (n, wgt)
    if best_ang is None:
        return 0, 0
    return best_ang, best[0]


def _expand_quad(q, frac):
    c = q.mean(axis=0)
    return (q - c) * (1.0 + frac) + c


def check_capture(img, quad, bg=None):
    """拍摄自检：只有四角贴到画框（几乎没留边距）时才提示，因为这意味着相纸可能没拍全。"""
    if quad is None:
        return False, ""
    h, w = img.shape[:2]
    d = np.minimum.reduce([quad[:, 0], quad[:, 1],
                           (w - 1) - quad[:, 0], (h - 1) - quad[:, 1]])
    if float(d.min()) < 0.004 * min(h, w):
        return True, "边距过窄（<0.4%），裁切精度受限，建议重拍时留边"
    return False, ""


# ---------------------------------------------------------------- 单张处理


def process_one(job):
    src = Path(job["src"])
    dirs = {k: Path(v) for k, v in job["dirs"].items()}
    opt = job["opt"]
    stem = src.stem
    t0 = time.time()
    row = {"file": src.name, "stem": stem, "status": "ok", "error": "", "seconds": 0}

    master = dirs["master"] / src.name
    if not master.exists() or opt["force"]:
        shutil.copy2(src, master)

    fixed_path = dirs["fixed"] / f"{stem}_修复.jpg"
    share_path = dirs["share"] / f"{stem}_分享.jpg"
    cmp_path = dirs["report"] / f"对比_{stem}.jpg"

    if fixed_path.exists() and not opt["force"]:
        row["status"] = "skipped"
        return row

    arr, is_gray = load_rgb(src)
    h0, w0 = arr.shape[:2]
    row.update(src_w=w0, src_h=h0, gray=is_gray)

    # 手机横架时相机会跟随方向传感器，把整帧存成横版（4096x3072）；先统一转成竖版再处理，
    # 这样无论相机这次翻成哪个方向，后面的四角检测/方向逻辑都按同一套约定走。
    if opt.get("normalize_landscape") and arr.shape[1] > arr.shape[0]:
        arr = np.asarray(Image.fromarray(arr).rotate(-90, expand=True))
        row["frame_norm"] = "rot90cw"
        h0, w0 = arr.shape[:2]
        row.update(src_w=w0, src_h=h0)

    x = arr
    crop = (0, 0, 0, 0)
    had_quad = False
    quad = None
    mode = opt.get("source", "auto")
    if mode in ("auto", "phone"):
        quad = find_photo_quad(x, snap_edges=opt.get("snap_edges"))
        if quad is not None:
            warped = warp_quad(x, quad, snap=opt.get("snap", True))
            if warped is not None:
                cut, why = check_capture(x, quad)
                row["capture"] = why if cut else ""
                if cut:
                    row["status"] = "review"
                x = warped
                had_quad = True
                row["geom"] = "perspective"
                if opt.get("trim_dark", True):
                    before = x.shape[:2]
                    x = dark_crop(x, thresh=48, max_frac=0.05)
                    if x.shape[:2] != before:
                        row["geom"] = "perspective+trim"
                ins = float(opt.get("inset", 0) or 0)
                if ins > 0:                      # 最后再按比例内收，去掉残留的垫布边
                    hh, ww = x.shape[:2]
                    dy, dx = int(hh * ins / 100.0), int(ww * ins / 100.0)
                    if dy * 2 < hh and dx * 2 < ww:
                        x = x[dy:hh - dy, dx:ww - dx]
                        row["geom"] += f"+inset{ins:g}"
        elif mode == "phone":
            before = x.shape[:2]
            x = dark_crop(x)
            row["geom"] = "darkcrop" if x.shape[:2] != before else "none"
        elif opt["autocrop"]:
            x, crop = autocrop_white(x)
            row["geom"] = "whitecrop" if sum(crop) else "none"
    elif opt["autocrop"]:
        x, crop = autocrop_white(x)
        row["geom"] = "whitecrop" if sum(crop) else "none"

    gains = opt.get("wb_ref_gains")
    if gains is not None:
        x = np.clip(x.astype(np.float32) * np.asarray(gains, dtype=np.float32), 0, 255).astype(np.uint8)
    if opt["wb"]:
        x = white_balance(x, strength=opt["wb_strength"])
    x = auto_levels(x, strength=opt["levels"])
    if opt["denoise"] > 0:
        x = denoise(x, h=opt["denoise"])
    x = local_contrast(x, clip=opt["clahe"])
    x = unsharp(x, sigma=1.1, amount=opt["sharpen"], thresh=2.0)
    if opt.get("saturation", 1.0) != 1.0:
        x = adjust_saturation(x, opt["saturation"])
    if opt.get("trim_inner") and had_quad:
        x, _ = autocrop_white(x, max_frac=0.08)

    full = x
    if opt.get("auto_orient"):
        cands = opt.get("orient_candidates") or (0, 90, 180, 270)
        try:
            ang, nfaces = detect_orientation(full, candidates=cands)
        except Exception:
            ang, nfaces = 0, 0
        row["faces"] = nfaces
        if ang or nfaces > 0:
            if ang:
                full = np.asarray(Image.fromarray(full).rotate(-ang, expand=True,
                                                              resample=Image.BICUBIC))
            row["orient"] = ang
        else:
            row["orient"] = "unknown"
            if row["status"] == "ok":
                row["status"] = "review"
                row["capture"] = (row.get("capture") or "") + "未检出人脸，方向未定；"
    elif opt.get("rotate", 0):
        full = np.asarray(Image.fromarray(full).rotate(-int(opt["rotate"]), expand=True,
                                                    resample=Image.BICUBIC))
        row["orient"] = opt["rotate"]
    h1, w1 = full.shape[:2]
    Image.fromarray(full).save(fixed_path, quality=95, subsampling=1, optimize=True)

    share = Image.fromarray(full)
    r = opt["share_long"] / max(share.width, share.height)
    if r < 1:
        share = share.resize((max(1, int(share.width * r)),
                              max(1, int(share.height * r))), Image.LANCZOS)
    share.save(share_path, quality=88, subsampling=1, optimize=True)

    if opt["compare"]:
        try:
            make_compare(arr, full, cmp_path)
        except Exception:
            pass

    if opt["upscale"] > 1:
        up = upscale(full, opt["upscale"])
        Image.fromarray(up).save(dirs["fixed"] / f"{stem}_修复_{opt['upscale']}x.jpg",
                                 quality=94, subsampling=1, optimize=True)
        row["upscaled"] = f"{up.shape[1]}x{up.shape[0]}"

    row.update(out_w=w1, out_h=h1, crop=f"{crop[0]},{crop[1]},{crop[2]},{crop[3]}",
               master_sha256=sha256(master), fixed_bytes=fixed_path.stat().st_size,
               seconds=round(time.time() - t0, 2))
    return row


# ---------------------------------------------------------------- 入口


def collect(inbox, out_root, force):
    files = []
    for p in sorted(inbox.rglob("*")):
        if p.is_file() and p.suffix.lower() in EXTS:
            files.append(p)
    return files


def main():
    ap = argparse.ArgumentParser(description="老照片批量修复（试点版）")
    ap.add_argument("--inbox", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--workers", type=int, default=min(6, max(1, (os.cpu_count() or 4) // 2)))
    ap.add_argument("--strength", choices=["light", "standard", "strong"], default="standard")
    ap.add_argument("--upscale", type=float, default=1.0, help="2/3/4 倍 LANCZOS 放大（非 AI）")
    ap.add_argument("--share-long", type=int, default=2000)
    ap.add_argument("--source", choices=["auto", "flat", "phone"], default="auto",
                    help="auto=自动判断; flat=平板扫描件; phone=手机翻拍(自动找四角+透视校正)")
    ap.add_argument("--wb-ref", default="", help="灰卡/白纸标定帧路径，用于整批统一白平衡")
    ap.add_argument("--snap", action="store_true", help="把输出吸附到常见相纸比例（默认关闭）")
    ap.add_argument("--auto-orient", action="store_true",
                    help="用人脸检测自动判断每张照片的方向（批次方向不统一时用）")
    ap.add_argument("--orient-candidates", default="0,90,180,270",
                    help="自动判断方向的候选角度，逗号分隔；手机固定摆放且横版左转90时用 90,180")
    ap.add_argument("--normalize-landscape", action="store_true",
                    help="手机原片是横版时先顺时针转 90° 统一成竖版再处理（消除相机方向翻转）")
    ap.add_argument("--saturation", type=float, default=1.0,
                    help="饱和度系数，彩色照片修复后发艳可设 0.85~0.95")
    ap.add_argument("--snap-edges", action="store_true",
                    help="把四边吸附到梯度峰值以收紧裁切（边距够的照片用，能去掉多余垫布）")
    ap.add_argument("--trim-inner", action="store_true", help="纠偏后再裁掉相纸内白边")
    ap.add_argument("--inset", type=float, default=0.0,
                    help="校正后四边再内收百分比（去掉残留垫布，常用 1.5~2.5）")
    ap.add_argument("--rotate", type=int, choices=[0, 90, 180, 270], default=0,
                    help="整批顺时针旋转（照片拍横了用）")
    ap.add_argument("--rotate-map", default="",
                    help="逐张旋转表（CSV/TSV，两列：文件名或去后缀名，角度 0/90/180/270）")
    ap.add_argument("--no-autocrop", action="store_true")
    ap.add_argument("--no-wb", action="store_true")
    ap.add_argument("--no-compare", action="store_true")
    ap.add_argument("--force", action="store_true", help="覆盖已处理结果")
    ap.add_argument("--limit", type=int, default=0, help="只处理前 N 张，试点用")
    a = ap.parse_args()

    inbox = Path(a.inbox)
    out = Path(a.out)
    if not inbox.exists():
        sys.exit(f"[错误] 输入目录不存在: {inbox}")

    global SNAP_EDGES
    SNAP_EDGES = bool(a.snap_edges)

    dirs = {k: out / v for k, v in {
        "master": "01_母版", "fixed": "02_修复版",
        "share": "03_分享版", "report": "04_报告"}.items()}
    for d in dirs.values():
        d.mkdir(parents=True, exist_ok=True)

    presets = {"light": dict(denoise=3.0, sharpen=0.55, clahe=1.0, wb_strength=0.8, levels=0.85),
               "standard": dict(denoise=5.0, sharpen=0.75, clahe=1.2, wb_strength=1.0, levels=1.0),
               "strong": dict(denoise=8.0, sharpen=0.95, clahe=1.5, wb_strength=1.0, levels=1.0)}[a.strength]
    orient_candidates = []
    for x in str(a.orient_candidates or "").split(","):
        x = x.strip()
        if x:
            try:
                v = int(x)
            except ValueError:
                continue
            if v in (0, 90, 180, 270):
                orient_candidates.append(v)
    orient_candidates = tuple(orient_candidates) or (0, 90, 180, 270)

    opt = dict(presets, autocrop=not a.no_autocrop, wb=not a.no_wb,
               compare=not a.no_compare, upscale=a.upscale,
               share_long=a.share_long, force=a.force,
               source=a.source, snap=a.snap,
               auto_orient=a.auto_orient,
               normalize_landscape=a.normalize_landscape,
               orient_candidates=orient_candidates,
               saturation=a.saturation, trim_inner=a.trim_inner, rotate=a.rotate,
               snap_edges=a.snap_edges, inset=a.inset)

    if a.wb_ref:
        if not Path(a.wb_ref).exists():
            sys.exit(f"[错误] 标定帧不存在: {a.wb_ref}")
        g = gains_from_ref(a.wb_ref)
        if g is None:
            sys.exit("[错误] 标定帧太暗，无法取白点")
        opt["wb_ref_gains"] = [float(v) for v in g]
        print(f"标定帧白平衡增益: R={g[0]:.3f} G={g[1]:.3f} B={g[2]:.3f}")

    rot_map = {}
    if a.rotate_map:
        rp = Path(a.rotate_map)
        if not rp.exists():
            sys.exit(f"[错误] 旋转表不存在: {rp}")
        for line in rp.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = [x.strip() for x in line.replace("\t", ",").split(",")]
            if len(parts) < 2:
                continue
            try:
                rot_map[parts[0]] = int(parts[1])
            except ValueError:
                continue

    files = collect(inbox, out, a.force)
    if a.limit:
        files = files[:a.limit]
    if not files:
        sys.exit(f"[提示] {inbox} 里没有可处理的图片（支持 jpg/png/tif/bmp/webp）")

    def rot_for(path):
        return rot_map.get(path.name, rot_map.get(path.stem, a.rotate))

    print(f"引擎: {'OpenCV ' + cv2.__version__ if HAS_CV2 else 'Pillow 降级模式'}")
    print(f"待处理: {len(files)} 张 | 并发: {a.workers} | 强度: {a.strength} | 放大: {a.upscale}x")
    print("-" * 72)

    rows, t0, done = [], time.time(), 0
    job_dirs = {k: str(v) for k, v in dirs.items()}
    jobs = []
    for p in files:
        job_opt = dict(opt)
        job_opt["rotate"] = rot_for(p)
        # 旋转表里显式指定的优先于自动判断
        if p.name in rot_map or p.stem in rot_map:
            job_opt["auto_orient"] = False
        jobs.append({"src": str(p), "dirs": job_dirs, "opt": job_opt})

    with ProcessPoolExecutor(max_workers=max(1, a.workers)) as ex:
        futs = {ex.submit(process_one, j): j for j in jobs}
        for fut in as_completed(futs):
            done += 1
            try:
                row = fut.result()
            except Exception:
                row = {"file": Path(futs[fut]["src"]).name, "status": "failed",
                       "error": traceback.format_exc(limit=2).replace("\n", " | ")}
            rows.append(row)
            tag = {"ok": "OK  ", "skipped": "SKIP", "review": "待核",
                   "failed": "FAIL"}.get(row["status"], "?   ")
            print(f"[{done}/{len(files)}] {tag} {row['file']}  {row.get('seconds', '')}s")

    manifest = dirs["report"] / "manifest.csv"
    fields = ["file", "stem", "status", "geom", "frame_norm", "orient", "faces", "capture",
              "src_w", "src_h", "out_w", "out_h", "gray",
              "crop", "seconds", "master_sha256", "fixed_bytes", "upscaled", "error"]
    with open(manifest, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        rows.sort(key=lambda r: r["file"])
        w.writerows(rows)

    ok = sum(1 for r in rows if r["status"] == "ok")
    fail = sum(1 for r in rows if r["status"] == "failed")
    skip = sum(1 for r in rows if r["status"] == "skipped")
    review = [r for r in rows if r["status"] == "review"]
    dt = time.time() - t0
    n_all = max(1, ok + skip + len(review))
    total_mb = sum(p.stat().st_size for p in dirs["fixed"].glob("*.jpg")) / 1e6
    print("-" * 72)
    print(f"完成 {ok} 张 | 待人工核 {len(review)} | 跳过 {skip} | 失败 {fail} "
          f"| 用时 {dt:.1f}s | 平均 {dt / n_all:.2f}s/张")
    print(f"修复版输出体积: {total_mb:.1f} MB")
    if review:
        print("\n需要人工看一眼的（多半要重拍）：")
        for r in review:
            print(f"  - {r['file']}: {r.get('capture') or '方向未定'}")
    print(f"清单: {manifest}")
    if ok:
        print(f"\n按此速度，1000 张约需 {dt / n_all * 1000 / 60:.1f} 分钟")


if __name__ == "__main__":
    import multiprocessing
    multiprocessing.freeze_support()
    main()
