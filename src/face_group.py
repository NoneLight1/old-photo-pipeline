# -*- coding: utf-8 -*-
"""人物分组：人脸检测 -> 对齐 -> 特征 -> 聚类 -> 人工复核

依赖：numpy / opencv-python-headless / onnxruntime
模型（默认 models/buffalo_l/，可用环境变量 FACE_MODEL_DIR 覆盖）：
    det_10g.onnx      SCRFD-10G 检测
    w600k_r50.onnx    ArcFace R50 特征

只读 output/03_分享版，所有产物写到 output/05_人物，不动母版 / manifest。
用法：
    python src/face_group.py
    python src/face_group.py --threshold 0.42 --linkage average
    python src/face_group.py --review 人物命名.json      # 应用人工命名/合并后重出结果
"""
import argparse
import base64
import csv
import glob
import html
import json
import math
import os
import shutil
import sys
import time

BASE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(BASE)

import cv2  # noqa: E402
import numpy as np  # noqa: E402
import onnxruntime as ort  # noqa: E402

DEFAULT_IN = os.path.join(ROOT, "output", "03_分享版")
DEFAULT_OUT = os.path.join(ROOT, "output", "05_人物")
MODEL_DIR = os.environ.get("FACE_MODEL_DIR") or os.path.join(ROOT, "models", "buffalo_l")

# ArcFace 112x112 五点模板
ARC_TEMPLATE = np.array(
    [
        [38.2946, 51.6963],
        [73.5318, 51.5014],
        [56.0252, 71.7366],
        [41.5493, 92.3655],
        [70.7299, 92.2041],
    ],
    dtype=np.float32,
)


def imread(path):
    data = np.fromfile(path, dtype=np.uint8)
    img = cv2.imdecode(data, cv2.IMREAD_COLOR)
    return img


def imwrite(path, img, quality=92):
    ok, buf = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), quality])
    if not ok:
        raise RuntimeError("imencode 失败: " + path)
    buf.tofile(path)


def nms(boxes, scores, thresh=0.4):
    if len(boxes) == 0:
        return []
    x1, y1, x2, y2 = boxes[:, 0], boxes[:, 1], boxes[:, 2], boxes[:, 3]
    areas = (x2 - x1 + 1) * (y2 - y1 + 1)
    order = scores.argsort()[::-1]
    keep = []
    while order.size > 0:
        i = order[0]
        keep.append(int(i))
        xx1 = np.maximum(x1[i], x1[order[1:]])
        yy1 = np.maximum(y1[i], y1[order[1:]])
        xx2 = np.minimum(x2[i], x2[order[1:]])
        yy2 = np.minimum(y2[i], y2[order[1:]])
        w = np.maximum(0.0, xx2 - xx1 + 1)
        h = np.maximum(0.0, yy2 - yy1 + 1)
        inter = w * h
        iou = inter / (areas[i] + areas[order[1:]] - inter + 1e-9)
        order = order[np.where(iou <= thresh)[0] + 1]
    return keep


class SCRFD:
    """SCRFD-10G ONNX 检测器（与 InsightFace buffalo_l 一致）。"""

    STRIDES = (8, 16, 32)

    def __init__(self, path):
        so = ort.SessionOptions()
        so.log_severity_level = 3
        so.intra_op_num_threads = 0
        self.sess = ort.InferenceSession(path, sess_options=so, providers=["CPUExecutionProvider"])
        self.input_name = self.sess.get_inputs()[0].name

    def detect(self, img, max_sides=(640, 960, 1920), score_thresh=0.5, nms_thresh=0.4):
        """多尺度检测后合并：大脸在 640 尺度最稳，小脸靠 1920 尺度补。"""
        if isinstance(max_sides, (int, float)):
            max_sides = [max_sides]
        boxes, scores, kpss = [], [], []
        for ms in max_sides:
            for d in self._detect_at(img, max_side=int(ms), score_thresh=score_thresh, nms_thresh=nms_thresh):
                boxes.append(d["bbox"])
                scores.append(d["score"])
                kpss.append(d["kps"])
        if not boxes:
            return []
        boxes = np.asarray(boxes, dtype=np.float32)
        scores = np.asarray(scores, dtype=np.float32)
        keep = nms(boxes, scores, 0.4)
        return [{"bbox": boxes[i].tolist(), "score": float(scores[i]), "kps": kpss[i]} for i in keep]

    def _detect_at(self, img, max_side=1920, score_thresh=0.5, nms_thresh=0.4):
        h0, w0 = img.shape[:2]
        scale = min(1.0, float(max_side) / max(h0, w0))
        if scale < 1.0:
            im = cv2.resize(
                img,
                (max(1, int(round(w0 * scale))), max(1, int(round(h0 * scale)))),
                interpolation=cv2.INTER_AREA,
            )
        else:
            im = img
        h, w = im.shape[:2]

        # 补到 32 的倍数（SCRFD 全卷积，可接受任意尺寸）
        ph = (32 - h % 32) % 32
        pw = (32 - w % 32) % 32
        if ph or pw:
            im_p = cv2.copyMakeBorder(im, 0, ph, 0, pw, cv2.BORDER_CONSTANT, value=(0, 0, 0))
        else:
            im_p = im
        hh, ww = im_p.shape[:2]

        blob = cv2.dnn.blobFromImage(im_p, 1.0 / 128.0, (ww, hh), (127.5, 127.5, 127.5), swapRB=True)
        outs = self.sess.run(None, {self.input_name: blob})

        # 按最后一维分类：1=score，4=bbox，10=kps；同类按数量降序即 stride 8/16/32
        groups = {1: [], 4: [], 10: []}
        for o in outs:
            arr = np.asarray(o)
            c = arr.shape[-1]
            if c in groups:
                groups[c].append(arr.reshape(-1, c))
        for c in groups:
            groups[c].sort(key=lambda a: a.shape[0], reverse=True)

        # 每个 stride 的 anchor 数 = N / (gh*gw)
        anchors = None
        if groups[1]:
            n0 = groups[1][0].shape[0]
            gh0, gw0 = hh // self.STRIDES[0], ww // self.STRIDES[0]
            if gh0 * gw0 > 0:
                anchors = int(round(n0 / float(gh0 * gw0)))
        if not anchors or anchors < 1:
            anchors = 2

        all_boxes, all_scores, all_kps = [], [], []
        for si, stride in enumerate(self.STRIDES):
            if si >= len(groups[1]):
                continue
            sc = groups[1][si].reshape(-1)
            bb = groups[4][si].reshape(-1, 4) * stride
            kp = groups[10][si].reshape(-1, 10) * stride
            gh, gw = hh // stride, ww // stride
            centers = np.stack(np.mgrid[:gh, :gw][::-1], axis=-1).astype(np.float32)
            centers = (centers * stride).reshape(-1, 2)
            if anchors > 1:
                centers = np.stack([centers] * anchors, axis=1).reshape(-1, 2)
            n = min(len(sc), len(centers), len(bb), len(kp))
            if n == 0:
                continue
            idx = np.where(sc[:n] >= score_thresh)[0]
            if len(idx) == 0:
                continue
            c = centers[idx]
            b = bb[idx]
            k = kp[idx].reshape(-1, 5, 2)
            boxes = np.stack(
                [c[:, 0] - b[:, 0], c[:, 1] - b[:, 1], c[:, 0] + b[:, 2], c[:, 1] + b[:, 3]],
                axis=1,
            )
            kps = c[:, None, :] + k
            all_boxes.append(boxes)
            all_scores.append(sc[idx])
            all_kps.append(kps)

        if not all_boxes:
            return []
        boxes = np.concatenate(all_boxes)
        scores = np.concatenate(all_scores)
        kps = np.concatenate(all_kps)

        keep = nms(boxes, scores, nms_thresh)
        sx, sy = w / float(w0), h / float(h0)
        dets = []
        for i in keep:
            x1, y1, x2, y2 = boxes[i]
            x1 = max(0.0, min(w0 - 1.0, x1 / sx))
            y1 = max(0.0, min(h0 - 1.0, y1 / sy))
            x2 = max(0.0, min(w0 - 1.0, x2 / sx))
            y2 = max(0.0, min(h0 - 1.0, y2 / sy))
            if x2 - x1 < 8 or y2 - y1 < 8:
                continue
            kp = kps[i].copy()
            kp[:, 0] /= sx
            kp[:, 1] /= sy
            dets.append(
                {
                    "bbox": [float(x1), float(y1), float(x2), float(y2)],
                    "score": float(scores[i]),
                    "kps": kp.tolist(),
                }
            )
        return dets


class ArcFace:
    def __init__(self, path):
        so = ort.SessionOptions()
        so.log_severity_level = 3
        so.intra_op_num_threads = 0
        self.sess = ort.InferenceSession(path, sess_options=so, providers=["CPUExecutionProvider"])
        self.input_name = self.sess.get_inputs()[0].name
        self.output_name = self.sess.get_outputs()[0].name

    def embed(self, aligned_bgr):
        """返回 (单位化特征, 原始向量模长)。模长越小越不像一张可用的脸。"""
        rgb = cv2.cvtColor(aligned_bgr, cv2.COLOR_BGR2RGB)
        x = (rgb.astype(np.float32) - 127.5) / 127.5
        x = np.transpose(x, (2, 0, 1))[None]
        out = self.sess.run([self.output_name], {self.input_name: x})[0].reshape(-1)
        n = float(np.linalg.norm(out))
        return (out / max(n, 1e-9)).astype(np.float32), n


def align_face(img, kps):
    src = np.asarray(kps, dtype=np.float32)
    M, _ = cv2.estimateAffinePartial2D(src, ARC_TEMPLATE, method=cv2.LMEDS)
    if M is None or not np.isfinite(M).all():
        M = cv2.getAffineTransform(src[:3], ARC_TEMPLATE[:3])
    return cv2.warpAffine(img, M, (112, 112), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)


def crop_pad(img, x1, y1, x2, y2, out_w, out_h):
    """按浮点框裁切，越界部分补黑，再缩放到 out_w x out_h。"""
    xi1, yi1, xi2, yi2 = [int(round(v)) for v in (x1, y1, x2, y2)]
    if xi2 <= xi1:
        xi2 = xi1 + 1
    if yi2 <= yi1:
        yi2 = yi1 + 1
    w, h = xi2 - xi1, yi2 - yi1
    canvas = np.zeros((h, w, 3), dtype=np.uint8)
    H, W = img.shape[:2]
    sx1, sy1 = max(0, -xi1), max(0, -yi1)
    ex2, ey2 = min(w, W - xi1), min(h, H - yi1)
    if ex2 > sx1 and ey2 > sy1:
        canvas[sy1:ey2, sx1:ex2] = img[yi1 + sy1 : yi1 + ey2, xi1 + sx1 : xi1 + ex2]
    return cv2.resize(canvas, (out_w, out_h), interpolation=cv2.INTER_AREA)


def face_crop(img, bbox, out_w=240, out_h=320):
    x1, y1, x2, y2 = bbox
    bw, bh = x2 - x1, y2 - y1
    cx = (x1 + x2) / 2.0
    cy = (y1 + y2) / 2.0 + bh * 0.15
    # 3:4 竖图，头肩范围
    ch = max(bh * 2.6, bw * 2.0 * out_h / float(out_w))
    cw = ch * out_w / float(out_h)
    if cw < bw * 1.9:
        cw = bw * 1.9
        ch = cw * out_h / float(out_w)
    return crop_pad(img, cx - cw / 2, cy - ch / 2, cx + cw / 2, cy + ch / 2, out_w, out_h)


def yaw_proxy(kps):
    """鼻尖相对两眼连线中点的水平偏移 / 眼距，粗略衡量侧脸程度。"""
    k = np.asarray(kps, dtype=np.float32)
    eye_mid = (k[0] + k[1]) / 2.0
    eye_dist = float(np.linalg.norm(k[1] - k[0]))
    if eye_dist < 1e-6:
        return 0.0
    return float((k[2, 0] - eye_mid[0]) / eye_dist)


def agglomerative_cluster(features, threshold, linkage="average"):
    n = len(features)
    sim = features @ features.T
    clusters = [[i] for i in range(n)]
    while len(clusters) > 1:
        best_pair, best_s = None, -2.0
        for a in range(len(clusters)):
            for b in range(a + 1, len(clusters)):
                sub = sim[np.ix_(clusters[a], clusters[b])]
                if linkage == "complete":
                    s = float(sub.min())
                elif linkage == "single":
                    s = float(sub.max())
                else:
                    s = float(sub.mean())
                if s > best_s:
                    best_s, best_pair = s, (a, b)
        if best_s < threshold:
            break
        a, b = best_pair
        clusters[a] = clusters[a] + clusters[b]
        del clusters[b]
    return clusters, sim


def assign_cluster_ids(clusters, faces):
    """按 (人数降序, 最小人脸号) 排序并编号 C01..."""
    ordered = sorted(clusters, key=lambda idxs: (-len(idxs), min(faces[i]["face_id"] for i in idxs)))
    out = []
    for k, idxs in enumerate(ordered, 1):
        cid = "C%02d" % k
        for i in idxs:
            faces[i]["cluster"] = cid
        out.append(
            {
                "cid": cid,
                "idx": sorted(idxs, key=lambda i: faces[i]["face_id"]),
                "faces": [faces[i] for i in sorted(idxs, key=lambda i: faces[i]["face_id"])],
            }
        )
    return out


def palette(k):
    h = int((k * 0.61803398875) % 1.0 * 179)
    c = cv2.cvtColor(np.uint8([[[h, 220, 255]]]), cv2.COLOR_HSV2BGR)[0][0]
    return int(c[0]), int(c[1]), int(c[2])


def draw_text(img, text, org, scale, color, thickness=1):
    (tw, th), _ = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, scale, thickness)
    x, y = int(org[0]), int(org[1])
    cv2.rectangle(img, (x - 2, y - th - 4), (x + tw + 2, y + 4), (20, 20, 20), -1)
    cv2.putText(img, text, (x, y), cv2.FONT_HERSHEY_SIMPLEX, scale, color, thickness, cv2.LINE_AA)


def build_overview(out_dir, clusters, lowq, faces):
    """按组分页输出拼图（每页约 2600px 高），避免一张图过长没法看。"""
    per_row = 5
    cw, ch = 120, 160
    cell_w, cell_h = 130, 190
    head_w = 110
    max_w = head_w + per_row * cell_w + 10

    blocks = []
    for c in clusters:
        nrows = int(math.ceil(len(c["faces"]) / float(per_row)))
        blocks.append((c["cid"], c["faces"], nrows))
    if lowq:
        blocks.append(("PENDING", [faces[i] for i in lowq], int(math.ceil(len(lowq) / float(per_row)))))

    pages, page, page_h = [], [], 20
    for b in blocks:
        bh = 34 + b[2] * cell_h + 14
        if page and page_h + bh > 2600:
            pages.append(page)
            page, page_h = [], 20
        page.append(b)
        page_h += bh
    if page:
        pages.append(page)

    for pi, page in enumerate(pages, 1):
        total_h = 20 + sum(34 + nrows * cell_h + 14 for _, _, nrows in page)
        img = np.full((total_h, max_w, 3), 28, dtype=np.uint8)
        y = 12
        for label, flist, nrows in page:
            col = (230, 230, 230)
            cv2.putText(img, "%s  (%d)" % (label, len(flist)), (12, y + 22), cv2.FONT_HERSHEY_SIMPLEX, 0.7, col, 2, cv2.LINE_AA)
            y += 34
            for k, f in enumerate(flist):
                r, c = divmod(k, per_row)
                x = head_w + c * cell_w
                yy = y + r * cell_h
                crop = imread(os.path.join(out_dir, "人脸", f["face_id"] + ".jpg"))
                if crop is not None:
                    crop = cv2.resize(crop, (cw, ch), interpolation=cv2.INTER_AREA)
                    img[yy : yy + ch, x : x + cw] = crop
                cv2.putText(img, f["face_id"], (x + 2, yy + ch + 20), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (210, 210, 210), 1, cv2.LINE_AA)
            y += nrows * cell_h + 14
        imwrite(os.path.join(out_dir, "聚类总览_%02d.jpg" % pi), img, 90)
    return len(pages)


def build_html(out_dir, clusters, lowq, faces, n_files, threshold, linkage, existing_review=None, near_pairs=None):
    cids = [c["cid"] for c in clusters]
    size_of = {c["cid"]: len(c["faces"]) for c in clusters}

    # 缩略图内嵌成 data URI：单个 HTML 拷到任何地方都能看；点击仍打开原始裁图
    uri_cache = {}

    def face_uri(fid):
        if fid not in uri_cache:
            p = os.path.join(out_dir, "人脸", fid + ".jpg")
            with open(p, "rb") as fh:
                uri_cache[fid] = "data:image/jpeg;base64," + base64.b64encode(fh.read()).decode("ascii")
        return uri_cache[fid]

    def face_card(f, with_move=False):
        body = (
            '<figure class="face"><a href="人脸/%s.jpg" target="_blank"><img loading="lazy" src="%s" alt="%s"></a>'
            "<figcaption><b>%s</b><span>%s</span></figcaption>"
            % (f["face_id"], face_uri(f["face_id"]), f["face_id"], f["face_id"], html.escape(f["file"]))
        )
        if with_move:
            opts = ['<option value="">留在本组</option>', '<option value="new">移出，另立一组</option>',
                    '<option value="drop">不是人脸 / 忽略</option>']
            for other in cids:
                if other != f.get("cluster", ""):
                    opts.append('<option value="%s">移到 %s</option>' % (other, other))
            body += (
                '<select class="face-move" data-face="%s" data-cluster="%s" title="这组里混了别人就选它">%s</select>'
                % (f["face_id"], f.get("cluster", ""), "".join(opts))
            )
        return body + "</figure>"

    sections = []
    for c in clusters:
        options = ['<option value="">不并入其他组</option>']
        for other in cids:
            if other != c["cid"]:
                options.append('<option value="%s">并入 %s</option>' % (other, other))
        cards = [face_card(f, with_move=True) for f in c["faces"]]
        stats = ""
        if len(c["faces"]) > 1 and c.get("min_sim") is not None:
            stats = '<span class="cnt">组内最低 %.2f</span>' % c["min_sim"]
            if c["min_sim"] < 0.45:
                stats += '<span class="warn">建议核对</span>'
        sections.append(
            '<section class="cluster" data-cluster="%s" data-size="%d">'
            '<div class="chead"><span class="cid">%s</span><span class="cnt">%d 张脸</span>%s'
            '<input class="cluster-name" data-cluster="%s" placeholder="填姓名，如：爷爷">'
            '<select class="cluster-merge" data-cluster="%s">%s</select></div>'
            '<div class="faces">%s</div></section>'
            % (c["cid"], len(c["faces"]), c["cid"], len(c["faces"]), stats, c["cid"], c["cid"],
               "".join(options), "".join(cards))
        )

    sug_html = ""
    if near_pairs:
        items = []
        for simv, ca, cb, fa, fb in near_pairs:
            if size_of.get(ca, 0) >= size_of.get(cb, 0):
                keep, frm = ca, cb
            else:
                keep, frm = cb, ca
            items.append(
                '<div class="sug">'
                '<figure class="face mini"><a href="人脸/%s.jpg" target="_blank"><img loading="lazy" src="%s" alt="%s"></a>'
                "<figcaption>%s · %s</figcaption></figure>"
                '<div class="sugmid"><div class="sim">相似度 %.3f</div>'
                '<button class="sug-merge" data-from="%s" data-to="%s">合并：%s → %s</button></div>'
                '<figure class="face mini"><a href="人脸/%s.jpg" target="_blank"><img loading="lazy" src="%s" alt="%s"></a>'
                "<figcaption>%s · %s</figcaption></figure></div>"
                % (fa["face_id"], face_uri(fa["face_id"]), fa["face_id"], fa["face_id"], ca, simv,
                   frm, keep, frm, keep,
                   fb["face_id"], face_uri(fb["face_id"]), fb["face_id"], fb["face_id"], cb)
            )
        sug_html = (
            '<section class="suggest"><h2>可能是同一个人（供合并参考）</h2>'
            '<p>下面是不同组之间相似度最高的几对，点按钮会按箭头方向合并；如果人不同，不要点。</p>'
            + "".join(items) + "</section>"
        )

    low_html = ""
    if lowq:
        cards = [face_card(faces[i]) for i in lowq]
        low_html = (
            '<section class="cluster low"><div class="chead"><span class="cid">待定</span>'
            '<span class="cnt">%d 张脸 · 尺寸偏小或不像人脸，未参与聚类</span></div><div class="faces">%s</div></section>'
            % (len(lowq), "".join(cards))
        )

    tpl = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>人物分组复核</title>
<style>
*{box-sizing:border-box}
body{margin:0;background:#15171a;color:#e8e8e8;font-family:"Microsoft YaHei","Segoe UI",sans-serif}
header{position:sticky;top:0;z-index:9;background:#1e2228;border-bottom:1px solid #333;padding:14px 18px}
h1{font-size:20px;margin:0 0 6px}
header p{margin:4px 0;color:#b9c0c9;font-size:13px;line-height:1.6}
button{background:#2f6feb;color:#fff;border:0;border-radius:6px;padding:8px 14px;font-size:14px;cursor:pointer;margin-top:6px}
button:hover{background:#3d7ff5}
#status{margin-left:10px;color:#8fd18f;font-size:13px}
main{padding:14px 18px 60px}
.cluster{border:1px solid #333;border-radius:8px;margin:14px 0;padding:10px 12px;background:#1b1e23}
.cluster.low{border-style:dashed}
.chead{display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:10px}
.cid{font-weight:700;font-size:18px;color:#ffd166}
.cnt{color:#9aa4af;font-size:13px}
.warn{color:#ff9b76;font-size:12px;border:1px solid #9a4a33;border-radius:4px;padding:1px 5px}
.cluster-name{background:#0f1114;border:1px solid #444;border-radius:5px;color:#fff;padding:5px 8px;font-size:14px;width:180px}
.cluster-merge{background:#0f1114;border:1px solid #444;border-radius:5px;color:#ddd;padding:5px;font-size:13px}
select option{background:#2a2a2a;color:#fff}
.faces{display:flex;flex-wrap:wrap;gap:10px}
.face{margin:0;width:132px}
.face img{width:120px;height:160px;object-fit:cover;border-radius:5px;display:block;border:1px solid #333}
.face figcaption{font-size:11px;color:#aaa;margin-top:3px;line-height:1.35;word-break:break-all}
.face figcaption b{color:#ffd166}
.face-move{width:120px;margin-top:4px;background:#0f1114;border:1px solid #444;border-radius:4px;color:#bbb;font-size:11px;padding:2px}
.face.mini{width:132px}
.suggest{border:1px dashed #4a5a6a;border-radius:8px;padding:10px 14px;margin:14px 0;background:#181c21}
.suggest h2{font-size:16px;margin:0 0 4px;color:#9fc7ff}
.suggest p{margin:0 0 10px;color:#98a4b0;font-size:12px}
.sug{display:flex;align-items:center;gap:10px;margin:8px 0}
.sugmid{min-width:170px;text-align:center}
.sim{font-size:12px;color:#ffd166;margin-bottom:4px}
.sug-merge{padding:5px 8px;font-size:12px;margin:0;background:#35506e}
.sug-merge:hover{background:#46678c}
</style>
</head>
<body>
<header>
<h1>人物分组复核</h1>
<p>__NFILES__ 张照片，检出 __NFACES__ 张人脸（__NVALID__ 张参与聚类，__NLOW__ 张待定），聚成 __NCLUSTERS__ 组。阈值 __THRESHOLD__，连接方式 __LINKAGE__。</p>
<p>① 在每组后面填姓名；同一人分到两组时，用“并入”指向其中一组。<br>
② 某组里混了别人：在该人脸下面的下拉框选“移出，另立一组”，或选“不是人脸 / 忽略”。<br>
③ 点“导出命名 JSON”，把下载的 <code>人物命名.json</code> 放回 <code>05_人物</code> 目录，再告诉我。</p>
<button id="export">导出命名 JSON</button><span id="status"></span>
</header>
<main>__SUGGEST____SECTIONS____LOW__</main>
<script>
function exportReview() {
  var names = {}, merges = [], moves = [];
  document.querySelectorAll('.cluster-name').forEach(function (el) {
    var v = el.value.trim();
    if (v) names[el.dataset.cluster] = v;
  });
  document.querySelectorAll('.cluster-merge').forEach(function (el) {
    if (el.value) merges.push([el.dataset.cluster, el.value]);
  });
  document.querySelectorAll('.face-move').forEach(function (el) {
    if (el.value) moves.push({ face: el.dataset.face, to: el.value });
  });
  var payload = { names: names, merges: merges, moves: moves, generated: new Date().toISOString() };
  var text = JSON.stringify(payload, null, 2);
  var blob = new Blob([text], { type: 'application/json' });
  var a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = '人物命名.json';
  document.body.appendChild(a);
  a.click();
  a.remove();
  document.getElementById('status').textContent = '已导出 人物命名.json（命名 ' + Object.keys(names).length + ' 组，合并 ' + merges.length + ' 条，移动 ' + moves.length + ' 张）';
  window.__lastReview = payload;
}
document.getElementById('export').addEventListener('click', exportReview);
document.querySelectorAll('.sug-merge').forEach(function (btn) {
  btn.addEventListener('click', function () {
    var frm = btn.dataset.from, to = btn.dataset.to;
    var sel = document.querySelector('.cluster-merge[data-cluster="' + frm + '"]');
    if (sel) {
      sel.value = to;
      btn.textContent = '已设置：' + frm + ' → ' + to;
      btn.disabled = true;
    }
  });
});
function applyExisting(r) {
  var n = r.names || {};
  Object.keys(n).forEach(function (cid) {
    var el = document.querySelector('.cluster-name[data-cluster="' + cid + '"]');
    if (el) el.value = n[cid];
  });
  (r.merges || []).forEach(function (p) {
    var el = document.querySelector('.cluster-merge[data-cluster="' + p[0] + '"]');
    if (el) el.value = p[1];
  });
  (r.moves || []).forEach(function (m) {
    var el = document.querySelector('.face-move[data-face="' + m.face + '"]');
    if (el) el.value = m.to;
  });
}
window.addEventListener('DOMContentLoaded', function () {
  if (window.__applyExisting) applyExisting(window.__applyExisting);
});
</script>
</body>
</html>
"""
    tpl = tpl.replace("__NFILES__", str(n_files))
    tpl = tpl.replace("__NFACES__", str(len(faces)))
    tpl = tpl.replace("__NVALID__", str(sum(len(c["faces"]) for c in clusters)))
    tpl = tpl.replace("__NLOW__", str(len(lowq)))
    tpl = tpl.replace("__NCLUSTERS__", str(len(clusters)))
    tpl = tpl.replace("__THRESHOLD__", str(threshold))
    tpl = tpl.replace("__LINKAGE__", linkage)
    tpl = tpl.replace("__SUGGEST__", sug_html)
    tpl = tpl.replace("__SECTIONS__", "".join(sections))
    tpl = tpl.replace("__LOW__", low_html)

    # 已有命名时回填输入框
    if existing_review:
        tpl = tpl.replace("</script>", "\nwindow.__applyExisting = " + json.dumps(existing_review, ensure_ascii=False) + ";\n</script>")
    with open(os.path.join(out_dir, "复核.html"), "w", encoding="utf-8") as fh:
        fh.write(tpl)


def build_final_html(out_dir, faces, group_list):
    """按最终人物输出一页只读总览（缩略图内嵌，便于核对）。"""
    uri_cache = {}

    def face_uri(fid):
        if fid not in uri_cache:
            p = os.path.join(out_dir, "人脸", fid + ".jpg")
            with open(p, "rb") as fh:
                uri_cache[fid] = "data:image/jpeg;base64," + base64.b64encode(fh.read()).decode("ascii")
        return uri_cache[fid]

    def section(g):
        cards = [
            '<figure class="face"><a href="人脸/%s.jpg" target="_blank"><img loading="lazy" src="%s" alt="%s"></a>'
            "<figcaption><b>%s</b><span>%s</span></figcaption></figure>"
            % (f["face_id"], face_uri(f["face_id"]), f["face_id"], f["face_id"], html.escape(f["file"]))
            for f in g["faces"]
        ]
        photos = sorted(set(f["file"] for f in g["faces"]))
        plist = "".join("<li>%s</li>" % html.escape(p) for p in photos)
        return (
            '<section class="cluster"><div class="chead"><span class="cid">%s</span>'
            '<span class="cnt">%d 张脸 · %d 张照片</span></div>'
            '<details><summary>出现过的照片</summary><ul class="plist">%s</ul></details>'
            '<div class="faces">%s</div></section>'
            % (html.escape(g["label"]), len(g["faces"]), len(photos), plist, "".join(cards))
        )

    named = [g for g in group_list if not g["label"].startswith("未命名")]
    unnamed = [g for g in group_list if g["label"].startswith("未命名")]
    pending = [f for f in faces if not f.get("person") and not f.get("dropped")]
    dropped = [f for f in faces if f.get("dropped")]

    pending_html = ""
    if pending or dropped:
        cards = []
        for f in pending:
            cards.append(
                '<figure class="face"><a href="人脸/%s.jpg" target="_blank"><img loading="lazy" src="%s" alt="%s"></a>'
                "<figcaption><b>%s</b><span>%s</span></figcaption></figure>"
                % (f["face_id"], face_uri(f["face_id"]), f["face_id"], f["face_id"], html.escape(f["file"]))
            )
        pending_html = (
            '<section class="cluster low"><div class="chead"><span class="cid">待定</span>'
            '<span class="cnt">%d 张脸 · 质量不足或未参与聚类%s</span></div><div class="faces">%s</div></section>'
            % (len(pending), ("；另有 %d 张被标为忽略" % len(dropped)) if dropped else "", "".join(cards))
        )

    tpl = """<!DOCTYPE html>
<html lang="zh-CN">
<head><meta charset="utf-8"><title>人物分组结果</title>
<style>
*{box-sizing:border-box}
body{margin:0;background:#15171a;color:#e8e8e8;font-family:"Microsoft YaHei","Segoe UI",sans-serif}
header{padding:18px 20px;background:#1e2228;border-bottom:1px solid #333}
h1{font-size:22px;margin:0 0 8px}
h2{font-size:17px;margin:22px 20px 6px;color:#9fc7ff}
header p{margin:4px 0;color:#b9c0c9;font-size:13px;line-height:1.6}
main{padding:10px 20px 60px}
.cluster{border:1px solid #333;border-radius:8px;margin:14px 0;padding:10px 12px;background:#1b1e23}
.cluster.low{border-style:dashed}
.chead{display:flex;align-items:center;gap:10px;margin-bottom:8px}
.cid{font-weight:700;font-size:18px;color:#ffd166}
.cnt{color:#9aa4af;font-size:13px}
details{margin:4px 0 10px;color:#9aa4af;font-size:12px}
summary{cursor:pointer}
.plist{margin:6px 0;padding-left:20px;columns:2;line-height:1.6}
.faces{display:flex;flex-wrap:wrap;gap:10px}
.face{margin:0;width:132px}
.face img{width:120px;height:160px;object-fit:cover;border-radius:5px;display:block;border:1px solid #333}
.face figcaption{font-size:11px;color:#aaa;margin-top:3px;line-height:1.35;word-break:break-all}
.face figcaption b{color:#ffd166}
</style></head>
<body>
<header>
<h1>人物分组结果</h1>
<p>__SUMMARY__</p>
<p>已命名 __NAMED__ 组，未命名 __UNNAMED__ 组，待定 __PENDING__ 张。名字与合并以 人物命名.json 为准。</p>
</header>
<main>
<h2>已命名</h2>
__NAMED_HTML__
<h2>未命名</h2>
__UNNAMED_HTML__
<h2>待定</h2>
__PENDING_HTML__
</main>
</body></html>
"""
    summary = "共 %d 张含人脸的照片；聚类得到 %d 个人物组（含未命名），另有 %d 张待定。" % (
        len(set(f["file"] for f in faces)), len(group_list), len(pending))
    tpl = tpl.replace("__SUMMARY__", summary)
    tpl = tpl.replace("__NAMED__", str(len(named)))
    tpl = tpl.replace("__UNNAMED__", str(len(unnamed)))
    tpl = tpl.replace("__PENDING__", str(len(pending)))
    tpl = tpl.replace("__NAMED_HTML__", "".join(section(g) for g in named) or "<p>无</p>")
    tpl = tpl.replace("__UNNAMED_HTML__", "".join(section(g) for g in unnamed) or "<p>无</p>")
    tpl = tpl.replace("__PENDING_HTML__", pending_html or "<p>无</p>")
    with open(os.path.join(out_dir, "人物总览.html"), "w", encoding="utf-8") as fh:
        fh.write(tpl)


def finalize_review(out_dir, faces, clusters):
    """按 人物命名.json 的 names / merges / moves 产出最终人物目录和清单。

    moves: [{"face":"F011","to":"new"|"drop"|"C07"}]；new = 单独另立一组。
    """
    review_path = os.path.join(out_dir, "人物命名.json")
    if not os.path.exists(review_path):
        return None
    with open(review_path, "r", encoding="utf-8") as fh:
        review = json.load(fh)
    names = review.get("names", {}) or {}
    merges = review.get("merges", []) or []
    moves = review.get("moves", []) or []

    face_by_id = {f["face_id"]: f for f in faces}
    for f in faces:
        f["person"] = ""
        f["person_id"] = ""
        f.pop("dropped", None)

    parent = {}

    def find(x):
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    for c in clusters:
        find(c["cid"])
    for pair in merges:
        if len(pair) == 2 and pair[0] in parent and pair[1] in parent:
            union(pair[0], pair[1])

    groups = {}
    for c in clusters:
        root = find(c["cid"])
        g = groups.setdefault(root, {"cids": [], "faces": set()})
        g["cids"].append(c["cid"])
        g["faces"].update(f["face_id"] for f in c["faces"])

    # 逐张移动 / 忽略
    for mv in moves:
        fid = mv.get("face")
        to = str(mv.get("to", ""))
        if fid not in face_by_id:
            continue
        cur_key = None
        for k, g in groups.items():
            if fid in g["faces"]:
                cur_key = k
                break
        if to == "drop":
            if cur_key is not None:
                groups[cur_key]["faces"].discard(fid)
            face_by_id[fid]["dropped"] = True
        elif to == "new":
            if cur_key is not None:
                groups[cur_key]["faces"].discard(fid)
            groups["N_" + fid] = {"cids": [], "faces": {fid}}
        elif to in parent:
            tr = find(to)
            if cur_key == tr:
                continue
            if cur_key is not None:
                groups[cur_key]["faces"].discard(fid)
            groups.setdefault(tr, {"cids": [], "faces": set()})["faces"].add(fid)

    # 组名：合并组里任意一个原组填了姓名就用它
    group_list = []
    for root, g in groups.items():
        if not g["faces"]:
            continue
        name = None
        for cid in sorted(g["cids"]):
            if names.get(cid):
                name = names[cid]
                break
        group_list.append({
            "root": root,
            "cids": sorted(g["cids"]),
            "faces": [face_by_id[x] for x in sorted(g["faces"])],
            "name": name,
        })
    group_list.sort(key=lambda g: (-len(g["faces"]), min(f["face_id"] for f in g["faces"])))

    used = {}
    for k, g in enumerate(group_list, 1):
        if g["name"]:
            base = g["name"]
        elif g["cids"]:
            base = "未命名_" + "_".join(g["cids"])
        else:
            base = "未命名_" + "_".join(f["face_id"] for f in g["faces"][:2])
        base = "".join(ch for ch in str(base) if ch not in '<>:"/\\|?*').strip() or ("未命名_%02d" % k)
        used[base] = used.get(base, 0) + 1
        g["label"] = base if used[base] == 1 else "%s_%d" % (base, used[base])
        g["pid"] = "P%02d" % k

    face_group = {}
    for g in group_list:
        for f in g["faces"]:
            f["person"] = g["label"]
            f["person_id"] = g["pid"]
            face_group[f["face_id"]] = g

    # 按人物导出
    person_root = os.path.join(out_dir, "按人物")
    if os.path.isdir(person_root):
        shutil.rmtree(person_root)
    os.makedirs(person_root, exist_ok=True)
    for g in group_list:
        d = os.path.join(person_root, g["label"])
        os.makedirs(d, exist_ok=True)
        for f in g["faces"]:
            src = os.path.join(out_dir, "人脸", f["face_id"] + ".jpg")
            if os.path.exists(src):
                shutil.copyfile(src, os.path.join(d, f["face_id"] + "_" + f["file"]))

    # CSV
    with open(os.path.join(out_dir, "人物命名索引.csv"), "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["face_id", "file", "person_id", "person", "cluster_ids", "in_cluster",
                    "x1", "y1", "x2", "y2", "det_score", "dropped"])
        for f in faces:
            g = face_group.get(f["face_id"])
            w.writerow([
                f["face_id"], f["file"], f.get("person_id", ""), f.get("person", ""),
                ",".join(g["cids"]) if g else "", int(f["in_cluster"]),
                round(f["bbox"][0], 1), round(f["bbox"][1], 1), round(f["bbox"][2], 1),
                round(f["bbox"][3], 1), round(f["det_score"], 3),
                int(bool(f.get("dropped"))),
            ])

    # 照片 -> 人物
    by_file = {}
    for f in faces:
        if f.get("person"):
            by_file.setdefault(f["file"], []).append(f)
    with open(os.path.join(out_dir, "照片人物清单.csv"), "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["file", "persons", "faces"])
        for fn in sorted(by_file):
            fs = by_file[fn]
            w.writerow([fn, ";".join(sorted(set(x["person"] for x in fs))),
                        ";".join("%s:%s" % (x["face_id"], x["person"]) for x in fs)])

    # 人物一览
    with open(os.path.join(out_dir, "人物一览.csv"), "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["person_id", "person", "face_count", "photo_count", "cluster_ids"])
        for g in group_list:
            w.writerow([g["pid"], g["label"], len(g["faces"]),
                        len(set(f["file"] for f in g["faces"])), ",".join(g["cids"])])
    build_final_html(out_dir, faces, group_list)
    return review


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--in-dir", default=DEFAULT_IN)
    ap.add_argument("--out-dir", default=DEFAULT_OUT)
    ap.add_argument("--threshold", type=float, default=0.40)
    ap.add_argument("--linkage", choices=["average", "complete", "single"], default="average")
    ap.add_argument("--min-face", type=int, default=40)
    ap.add_argument("--min-norm", type=float, default=18.0, help="ArcFace 原始特征模长下限，低于此值视为假人脸")
    ap.add_argument("--score", type=float, default=0.5)
    ap.add_argument("--scales", default="640,960,1920", help="检测尺度（图像长边），逗号分隔")
    ap.add_argument("--review", default=None, help="人物命名.json 路径")
    args = ap.parse_args()

    os.makedirs(args.out_dir, exist_ok=True)
    for sub in ("人脸", "对齐", "分组", "标注", "按人物"):
        d = os.path.join(args.out_dir, sub)
        if os.path.isdir(d):
            shutil.rmtree(d)
    for old in glob.glob(os.path.join(args.out_dir, "聚类总览*.jpg")):
        os.remove(old)
    os.makedirs(os.path.join(args.out_dir, "人脸"), exist_ok=True)
    os.makedirs(os.path.join(args.out_dir, "对齐"), exist_ok=True)
    os.makedirs(os.path.join(args.out_dir, "分组"), exist_ok=True)
    os.makedirs(os.path.join(args.out_dir, "标注"), exist_ok=True)

    t0 = time.time()
    det = SCRFD(os.path.join(MODEL_DIR, "det_10g.onnx"))
    rec = ArcFace(os.path.join(MODEL_DIR, "w600k_r50.onnx"))

    files = sorted(glob.glob(os.path.join(args.in_dir, "*.jpg")) + glob.glob(os.path.join(args.in_dir, "*.jpeg")))
    log = []

    def say(msg):
        print(msg, flush=True)
        log.append(msg)

    say("输入: %s" % args.in_dir)
    say("输出: %s" % args.out_dir)
    say("照片: %d 张；阈值 %.2f，链接 %s，最小脸宽 %dpx，特征模长下限 %.1f" %
        (len(files), args.threshold, args.linkage, args.min_face, args.min_norm))

    faces = []
    feats = []
    for fi, path in enumerate(files, 1):
        t = time.time()
        img = imread(path)
        if img is None:
            say("读图失败: " + path)
            continue
        scales = [int(x) for x in args.scales.split(",") if x.strip()]
        dets = det.detect(img, max_sides=scales, score_thresh=args.score)
        dets = sorted(dets, key=lambda d: (round(d["bbox"][0]), round(d["bbox"][1])))
        fn = os.path.basename(path)
        for d in dets:
            x1, y1, x2, y2 = d["bbox"]
            aligned = align_face(img, d["kps"])
            feat, feat_norm = rec.embed(aligned)
            kps = np.asarray(d["kps"], dtype=np.float32)
            eye_ratio = float(np.linalg.norm(kps[1] - kps[0]) / max(x2 - x1, 1.0))
            gray = cv2.cvtColor(aligned, cv2.COLOR_BGR2GRAY)
            blur = float(cv2.Laplacian(gray, cv2.CV_64F).var())
            fid = "F%03d" % (len(faces) + 1)
            # 三类无效/低质：太小、特征向量模长过低（多是假人脸/后脑勺/墙）、关键点退化
            in_cluster = (
                (x2 - x1) >= args.min_face
                and feat_norm >= args.min_norm
                and eye_ratio >= 0.08
            )
            f = {
                "face_id": fid,
                "file": fn,
                "bbox": [float(x1), float(y1), float(x2), float(y2)],
                "kps": d["kps"],
                "det_score": float(d["score"]),
                "feat_norm": float(feat_norm),
                "eye_ratio": eye_ratio,
                "width": float(x2 - x1),
                "height": float(y2 - y1),
                "blur": blur,
                "yaw_proxy": yaw_proxy(d["kps"]),
                "in_cluster": bool(in_cluster),
                "cluster": "",
                "person": "",
                "person_id": "",
            }
            faces.append(f)
            feats.append(feat)
            # 复核图 + 对齐图
            imwrite(os.path.join(args.out_dir, "人脸", fid + ".jpg"), face_crop(img, d["bbox"]))
            imwrite(os.path.join(args.out_dir, "对齐", fid + ".jpg"), aligned)
        say("[%2d/%d] %-34s 人脸 %2d  (%.1fs)" % (fi, len(files), fn, len(dets), time.time() - t))

    feats = np.stack(feats).astype(np.float32) if feats else np.zeros((0, 512), np.float32)

    # 仅用有效人脸聚类；太小 / 特征模长过低 / 关键点退化的先标记待定
    valid_idx = [i for i, f in enumerate(faces) if f["in_cluster"]]
    lowq = [i for i, f in enumerate(faces) if not f["in_cluster"]]
    if valid_idx:
        sub_feats = feats[valid_idx]
        sub_clusters, sim = agglomerative_cluster(sub_feats, args.threshold, args.linkage)
        clusters = assign_cluster_ids(sub_clusters, [faces[i] for i in valid_idx])
        # 把 cluster 的 idx 映射回 faces 全局索引
        for c in clusters:
            c["global_idx"] = []
            for f in c["faces"]:
                c["global_idx"].append(faces.index(f))
    else:
        clusters, sim = [], np.zeros((0, 0), np.float32)

    # 对未入组人脸不分配 cluster
    for i in lowq:
        faces[i]["cluster"] = ""

    # 聚类诊断
    say("检出人脸 %d 张；参与聚类 %d，过小未入组 %d；聚类 %d 组（含单张组）" % (len(faces), len(valid_idx), len(lowq), len(clusters)))
    for c in clusters:
        ss = sim[np.ix_(c["idx"], c["idx"])]
        if len(c["idx"]) > 1:
            tri = ss[np.triu_indices(len(c["idx"]), 1)]
            c["min_sim"] = float(tri.min())
            c["avg_sim"] = float(tri.mean())
            say("  %s  %2d 张  组内相似度 min=%.3f avg=%.3f" % (c["cid"], len(c["idx"]), c["min_sim"], c["avg_sim"]))
        else:
            c["min_sim"] = None
            c["avg_sim"] = None
            say("  %s   1 张  %s" % (c["cid"], c["faces"][0]["file"]))

    # 近邻提示：不同组之间相似度最高的几对（人工合并参考）
    gid_map = {}
    for c in clusters:
        for i in c["idx"]:
            gid_map[i] = c["cid"]
    near = []
    nv = len(valid_idx)
    for a in range(nv):
        for b in range(a + 1, nv):
            ca, cb = gid_map.get(a), gid_map.get(b)
            if ca and cb and ca != cb:
                near.append((float(sim[a, b]), ca, cb, valid_idx[a], valid_idx[b]))
    near.sort(reverse=True)
    say("—— 跨组最高相似对（前 15，仅供人工合并参考）——")
    for s, ca, cb, ia, ib in near[:15]:
        say("  %.3f  %s(%s) ~ %s(%s)" % (s, ca, faces[ia]["face_id"], cb, faces[ib]["face_id"]))
    near_html = [(s, ca, cb, faces[ia], faces[ib]) for s, ca, cb, ia, ib in near if s >= 0.40][:20]

    # 分组目录（每簇人脸复制）
    for c in clusters:
        d = os.path.join(args.out_dir, "分组", c["cid"])
        os.makedirs(d, exist_ok=True)
        for f in c["faces"]:
            shutil.copyfile(os.path.join(args.out_dir, "人脸", f["face_id"] + ".jpg"), os.path.join(d, f["face_id"] + ".jpg"))

    # 标注图
    colors = {c["cid"]: palette(i + 1) for i, c in enumerate(clusters)}
    by_file = {}
    for f in faces:
        by_file.setdefault(f["file"], []).append(f)
    for fn, fl in by_file.items():
        img = imread(os.path.join(args.in_dir, fn))
        if img is None:
            continue
        H, W = img.shape[:2]
        scale = max(0.6, min(1.2, max(W, H) / 1800.0))
        thick = max(2, int(round(min(W, H) / 700.0)))
        for f in fl:
            x1, y1, x2, y2 = f["bbox"]
            color = colors.get(f["cluster"], (150, 150, 150)) if f["cluster"] else (110, 110, 110)
            cv2.rectangle(img, (int(x1), int(y1)), (int(x2), int(y2)), color, thick)
            label = f["face_id"] + (" " + f["cluster"] if f["cluster"] else " PENDING")
            draw_text(img, label, (int(x1), max(18, int(y1) - 6)), scale * 0.7, color, max(1, thick - 1))
        imwrite(os.path.join(args.out_dir, "标注", fn), img, 90)

    build_overview(args.out_dir, clusters, lowq, faces)
    existing = None
    if args.review and os.path.exists(args.review):
        dst_review = os.path.join(args.out_dir, "人物命名.json")
        if os.path.abspath(args.review) != os.path.abspath(dst_review):
            shutil.copyfile(args.review, dst_review)
    if os.path.exists(os.path.join(args.out_dir, "人物命名.json")):
        with open(os.path.join(args.out_dir, "人物命名.json"), "r", encoding="utf-8") as fh:
            existing = json.load(fh)
    build_html(args.out_dir, clusters, lowq, faces, len(files), args.threshold, args.linkage,
               existing, near_html)

    # CSV 索引
    with open(os.path.join(args.out_dir, "人物索引.csv"), "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["face_id", "file", "cluster", "in_cluster", "x1", "y1", "x2", "y2",
                    "face_w", "det_score", "feat_norm", "eye_ratio", "blur", "yaw_proxy",
                    "aligned", "context"])
        for f in faces:
            w.writerow([f["face_id"], f["file"], f["cluster"], int(f["in_cluster"]),
                        round(f["bbox"][0], 1), round(f["bbox"][1], 1), round(f["bbox"][2], 1),
                        round(f["bbox"][3], 1), round(f["width"], 1), round(f["det_score"], 3),
                        round(f["feat_norm"], 2), round(f["eye_ratio"], 3),
                        round(f["blur"], 1), round(f["yaw_proxy"], 3),
                        "对齐/%s.jpg" % f["face_id"], "人脸/%s.jpg" % f["face_id"]])

    # 原始数据（含特征，供后续调阈值/合并，不对外）
    with open(os.path.join(args.out_dir, "faces.json"), "w", encoding="utf-8") as fh:
        json.dump(
            {
                "input": args.in_dir,
                "threshold": args.threshold,
                "linkage": args.linkage,
                "faces": faces,
                "features": feats.round(6).tolist() if len(feats) else [],
            },
            fh,
            ensure_ascii=False,
        )

    if existing:
        finalize_review(args.out_dir, faces, clusters)
        say("已按 人物命名.json 输出：人物命名索引.csv / 照片人物清单.csv / 人物一览.csv / 按人物/")

    say("完成，用时 %.1fs" % (time.time() - t0))
    with open(os.path.join(args.out_dir, "人物分组日志.txt"), "w", encoding="utf-8") as fh:
        fh.write("\n".join(log) + "\n")


if __name__ == "__main__":
    main()
