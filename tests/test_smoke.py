# -*- coding: utf-8 -*-
"""最小冒烟测试：用合成图跑一遍 enhance.py，确认三档输出和 manifest 生成。

运行：
    python tests/test_smoke.py
"""
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = ROOT / "tests" / "assets" / "sample_a.jpg"


def main():
    if not SAMPLE.exists():
        raise SystemExit("缺少测试图：%s" % SAMPLE)

    with tempfile.TemporaryDirectory(prefix="old-photo-test-") as td:
        td = Path(td)
        inbox = td / "inbox"
        out = td / "out"
        inbox.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(SAMPLE, inbox / SAMPLE.name)

        env = os.environ.copy()
        env["PYTHONIOENCODING"] = "utf-8"
        cmd = [
            sys.executable,
            str(ROOT / "src" / "enhance.py"),
            "--inbox", str(inbox),
            "--out", str(out),
            "--source", "phone",
            "--limit", "1",
            "--workers", "1",
        ]
        p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env)
        print(p.stdout)
        if p.returncode != 0:
            print(p.stderr, file=sys.stderr)
            raise SystemExit("enhance.py 退出码 %s" % p.returncode)

        manifest = out / "04_报告" / "manifest.csv"
        if not manifest.exists():
            raise SystemExit("没有生成 manifest.csv")
        repaired = list((out / "02_修复版").glob("*_修复.jpg"))
        if not repaired:
            raise SystemExit("没有生成修复版")
        shared = list((out / "03_分享版").glob("*_分享.jpg"))
        if not shared:
            raise SystemExit("没有生成分享版")

        print("OK:", manifest)
        print("修复版:", repaired[0].name)
        print("分享版:", shared[0].name)


if __name__ == "__main__":
    main()
