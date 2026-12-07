"""二维码正确性校验：把 app.js 的实现在 Node 里跑出来，与 Python qrcode 库逐模块比对。

用法：python tests/qr_check.py
依赖（仅开发机，不进产物）：pip install qrcode
"""
import json
import os
import subprocess
import sys

import qrcode

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CASES = [
    "http://192.168.120.214:8765/",
    "http://10.0.0.5:8765/",
    "http://127.0.0.1:8765/",
    "http://192.168.120.214:8765/?tab=settings",
    "http://" + "a" * 60 + ":8765/",          # 逼近 106 字节上限
]


def js_matrix(url):
    out = subprocess.run(
        ["node", os.path.join(ROOT, "tests", "qr_check.js"), url],
        capture_output=True, text=True, cwd=ROOT,
    )
    if out.returncode != 0:
        raise SystemExit("node 失败：%s %s" % (out.stdout, out.stderr))
    return json.loads(out.stdout)


def py_matrix(url):
    qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_L,
                       border=0, mask_pattern=0)
    # optimize=0：禁止库做"分段模式优化"（它会把 ://192.168 这段改成
    # Alphanumeric 模式），否则拿不到与单段 Byte 实现可比的矩阵。
    qr.add_data(url, optimize=0)
    qr.make(fit=True)
    m = qr.get_matrix()
    bits = "".join("1" if cell else "0" for row in m for cell in row)
    return {"size": len(m), "bits": bits}


def main():
    ok = True
    for url in CASES:
        js = js_matrix(url)
        py = py_matrix(url)
        n = js["size"]
        # 余位：规范要求保持亮且不套掩码，python-qrcode 会给余位也套掩码，
        # 解码不受影响，所以比对时只允许这些位置不同。
        rest = {r * n + c for r, c in js.get("remainder") or []}
        diff = [i for i, (a, b) in enumerate(zip(js["bits"], py["bits"])) if a != b]
        bad = [i for i in diff if i not in rest]
        same = js["size"] == py["size"] and not bad
        print("%-52s js=%d py=%d  差异=%d（其中余位 %d）  %s" % (
            url, js["size"], py["size"], len(diff), len(diff) - len(bad),
            "一致" if same else "不一致"))
        if not same:
            ok = False
            if js["size"] != py["size"]:
                print("   尺寸不同")
            else:
                for i in bad[:5]:
                    r, c = divmod(i, n)
                    print("   行 %d 列 %d：js=%s py=%s" % (
                        r, c, js["bits"][i], py["bits"][i]))
    print("\n结果：" + ("全部一致 ✓（余位差异按规范忽略）" if ok else "存在不一致 ✗"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
