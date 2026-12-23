# -*- coding: utf-8 -*-
"""临时集成验证：网页/WebDAV 删除 → 进回收站（用完删除本脚本）。"""
import base64
import ctypes
import json
import os
import shutil
import sys
import tempfile
import threading
import urllib.error
import urllib.request
from ctypes import wintypes

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import app  # noqa: E402

OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
TAG = "_qxdel_probe_%d" % os.getpid()


class SHQUERYRBINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("i64Size", ctypes.c_longlong), ("i64NumItems", ctypes.c_longlong)]


def rb_state(drive):
    i = SHQUERYRBINFO()
    i.cbSize = ctypes.sizeof(SHQUERYRBINFO)
    hr = ctypes.windll.shell32.SHQueryRecycleBinW(drive + "\\", ctypes.byref(i))
    return hr, i.i64Size, i.i64NumItems


def find_in_recycle(tag, drive):
    drive = drive.rstrip("\\/") + "\\"
    rbdir = os.path.join(drive, "$Recycle.Bin")
    hits = []
    for sid in os.listdir(rbdir):
        sd = os.path.join(rbdir, sid)
        try:
            names = os.listdir(sd)
        except OSError:
            continue
        for n in names:
            if not n.startswith("$I"):
                continue
            try:
                raw = open(os.path.join(sd, n), "rb").read()
            except OSError:
                continue
            txt = raw.decode("utf-16-le", "ignore")
            if tag in txt:
                hits.append((sd, n, os.path.join(sd, "$R" + n[2:])))
    return hits


def clean_recycle(tag, drive):
    for sd, n, r in find_in_recycle(tag, drive):
        for p in (r, os.path.join(sd, n)):
            try:
                if os.path.isdir(p):
                    shutil.rmtree(p)
                elif os.path.exists(p):
                    os.remove(p)
                print("  cleaned", p)
            except OSError as e:
                print("  clean fail", p, e)


def req(url, method="GET", data=None, headers=None):
    body = None
    hdrs = dict(headers or {})
    if data is not None:
        body = json.dumps(data).encode("utf-8")
        hdrs["Content-Type"] = "application/json"
    r = urllib.request.Request(url, data=body, method=method, headers=hdrs)
    try:
        with OPENER.open(r, timeout=20) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def main():
    tmp = tempfile.mkdtemp(prefix="qx_it_")
    data = os.path.join(tmp, "data")
    os.makedirs(os.path.join(data, "share"))
    # 把运行时全局目录全部指到临时目录，避免碰到正在运行的实例与真实 data
    app.BASE = tmp
    app.DATA_DIR = data
    app.DB_PATH = os.path.join(data, "lanshare.db")
    app.CONFIG_PATH = os.path.join(data, "config.json")
    app.PID_PATH = os.path.join(data, "lanshare.pid")
    app.LOG_PATH = os.path.join(data, "server.log")
    app.INITIAL_PW_PATH = os.path.join(data, "初始密码.txt")
    app.UPLOAD_DIR = os.path.join(data, ".uploads")
    app.LOCAL_TOKEN_PATH = os.path.join(data, "local.token")
    app.CONFIG.clear()
    app.CONFIG.update({"share_dir": os.path.join(data, "share"), "port": 8765})
    app.init_db()
    share = app.share_root()
    print("temp:", tmp, "share:", share)

    server = app.ShareServer(("127.0.0.1", 0), app.Handler)
    port = server.server_address[1]
    th = threading.Thread(target=server.serve_forever, daemon=True)
    th.start()
    base = "http://127.0.0.1:%d" % port
    print("server:", base)
    drive = os.path.splitdrive(share)[0]
    try:
        st, raw = req(base + "/api/session")
        print("session:", st, raw.decode("utf-8")[:200])

        f1 = os.path.join(share, TAG + ".txt")
        d1 = os.path.join(share, TAG + "_dir")
        os.makedirs(os.path.join(d1, "sub"))
        open(f1, "w", encoding="utf-8").write("hello probe " * 50)
        open(os.path.join(d1, "sub", "inner.bin"), "wb").write(b"x" * 5000)
        w1 = os.path.join(share, TAG + "_webdav.txt")
        open(w1, "w", encoding="utf-8").write("webdav probe")

        _, size_before, cnt_before = rb_state(drive)
        print("recycle before:", size_before, cnt_before)

        # dry-run：只统计不删除
        st, raw = req(base + "/api/delete", "POST", {"p": "", "items": [TAG + ".txt", TAG + "_dir"], "dry_run": True})
        print("dry_run:", st, raw.decode("utf-8"))
        assert st == 200 and os.path.exists(f1) and os.path.isdir(d1), "dry-run 不应删除文件"

        # 网页删除：文件 + 文件夹
        st, raw = req(base + "/api/delete", "POST", {"p": "", "items": [TAG + ".txt", TAG + "_dir"]})
        out = json.loads(raw.decode("utf-8"))
        print("delete:", st, out)
        assert st == 200 and out["ok"] and not out["failed"], out
        assert sorted(out["deleted"]) == sorted([TAG + ".txt", TAG + "_dir"]), out
        assert sorted(out["recycled"]) == sorted([TAG + ".txt", TAG + "_dir"]), out
        assert out["permanent"] == [], out
        assert not os.path.exists(f1) and not os.path.exists(d1), "源文件应已移走"
        _, size_after, cnt_after = rb_state(drive)
        print("recycle after web:", size_after, cnt_after)
        hits = find_in_recycle(TAG, drive)
        print("recycle hits after web:", [h[2] for h in hits])
        assert size_after > size_before and cnt_after >= cnt_before + 2, "回收站应增加条目与占用"
        assert len(hits) >= 2, "回收站里应能找到刚删的文件与文件夹"

        # WebDAV DELETE（admin Basic 认证）
        pw = app.initial_password()
        auth = "Basic " + base64.b64encode(("admin:" + pw).encode()).decode() if pw else ""
        st, raw = req(base + "/" + TAG + "_webdav.txt", "DELETE", headers={"Authorization": auth})
        print("webdav delete:", st, raw[:100])
        assert st == 204, "WebDAV 删除应返回 204（检查 admin 权限/认证）"
        assert not os.path.exists(w1), "WebDAV 删除后文件应移走"
        hits = find_in_recycle(TAG + "_webdav", drive)
        print("recycle hits after webdav:", [h[2] for h in hits])
        assert len(hits) == 1, "WebDAV 删除也应进回收站"

        # 回收站不可用（已关闭/超容量/非固定盘等）：默认拒绝且不删；用户看懂原因并 force 确认后才永久删除
        f2 = os.path.join(share, TAG + "_force.txt")
        open(f2, "w", encoding="utf-8").write("force probe")
        orig_recycle = app.recycle_one
        try:
            app.recycle_one = lambda p: (False, "模拟：回收站已关闭，已取消删除")
            st, raw = req(base + "/api/delete", "POST", {"p": "", "items": [TAG + "_force.txt"]})
            out = json.loads(raw.decode("utf-8"))
            print("blocked delete:", st, out)
            assert st == 200 and out["deleted"] == [] and out["failed"], out
            assert out["failed"][0]["can_force"] is True, out
            assert os.path.exists(f2), "未确认前不应删除"
            st, raw = req(base + "/api/delete", "POST", {"p": "", "items": [TAG + "_force.txt"], "force": True})
            out = json.loads(raw.decode("utf-8"))
            print("force delete:", st, out)
            assert st == 200 and out["permanent"] == [TAG + "_force.txt"] and not out["failed"], out
            assert not os.path.exists(f2), "确认 force 后应永久删除"
            assert not find_in_recycle(TAG + "_force", drive), "强制永久删除不应进回收站"
        finally:
            app.recycle_one = orig_recycle

        # 同名文件不存在时删除仍优雅失败
        st, raw = req(base + "/api/delete", "POST", {"p": "", "items": ["不存在的文件.txt"]})
        out = json.loads(raw.decode("utf-8"))
        print("delete missing:", st, out)
        assert st == 200 and out["deleted"] == [] and out["failed"], out

        print("ALL OK")
    finally:
        server.shutdown()
        server.server_close()
        try:
            app.DB.close()
        except Exception:
            pass
        clean_recycle(TAG, drive)
        shutil.rmtree(tmp, ignore_errors=True)
        _, size_end, cnt_end = rb_state(drive)
        print("recycle end:", size_end, cnt_end)


if __name__ == "__main__":
    main()
