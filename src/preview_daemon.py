# -*- coding: utf-8 -*-
"""常驻的取景差异检测进程：自己调用 adb exec-out 抓 raw 截屏（比 PNG 快约一倍），
在内存里解码，只比较取景画面中部。避免每轮写盘和启动新进程。
协议（stdin 逐行 -> stdout 一行）：
  REF     抓当前画面设为参考和上一帧，回 OK
  POLL    抓当前画面，回 "<与参考的差> <与上一帧的差>"，并更新上一帧
  SETREF  把上一帧设为参考（拍完一张后调用），回 OK
  QUIT    退出
"""
import os
import shutil
import struct
import subprocess
import sys

import numpy as np
from PIL import Image

ADB = os.environ.get("ADB_PATH") or shutil.which("adb") or "adb"


def grab():
    r = subprocess.run([ADB, "exec-out", "screencap"], capture_output=True, timeout=20)
    buf = r.stdout
    if len(buf) < 16:
        raise RuntimeError("no frame")
    w, h, fmt, cs = struct.unpack("<IIII", buf[:16])
    need = w * h * 4
    if fmt != 1 or len(buf) < 16 + need:
        raise RuntimeError("unsupported frame")
    px = np.frombuffer(buf, dtype=np.uint8, offset=16, count=need).reshape(h, w, 4)
    rgb = px[..., :3].astype(np.float32)
    gray = 0.299 * rgb[..., 0] + 0.587 * rgb[..., 1] + 0.114 * rgb[..., 2]
    im = Image.fromarray(gray.astype(np.uint8)).resize((64, 48), Image.BILINEAR)
    a = np.asarray(im, dtype=np.float32)
    return a[8:40, 4:60]


def main():
    ref = None
    prev = None
    for line in sys.stdin:
        cmd = line.strip().upper()
        try:
            if cmd == "REF":
                ref = grab()
                prev = ref
                print("OK", flush=True)
            elif cmd == "SETREF":
                ref = prev
                print("OK", flush=True)
            elif cmd == "POLL":
                cur = grab()
                d_ref = float(np.abs(ref - cur).mean()) if ref is not None else 0.0
                d_step = float(np.abs(prev - cur).mean()) if prev is not None else 0.0
                prev = cur
                print(f"{d_ref:.3f} {d_step:.3f}", flush=True)
            elif cmd == "QUIT":
                break
            else:
                print("ERR", flush=True)
        except Exception:
            print("ERR", flush=True)


if __name__ == "__main__":
    main()
