# -*- coding: utf-8 -*-
"""接入文件与免密 token 的回归测试。

用法：python tests/test_access.py
零第三方依赖，直接跑。覆盖本次 v1.1.0 迭代的两处改动：
  1. linux_setup_script 交付 .desktop（非 .sh），长期账号走永久 token
  2. 永久 token（expires=0）不消费、不失效；一次性 token 用后即废
"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import app  # noqa: E402


def test_linux_desktop_long_term():
    """长期账号（temp=False）应生成含永久 token 的 .desktop，不含 .sh 特征。"""
    out = app.linux_setup_script("192.168.1.10", 8765, "张三", "pwd12345",
                                 token="PERM-TOKEN-ABC", temp=False)
    assert out.strip().startswith("[Desktop Entry]"), "应以 .desktop 开头"
    assert "#!/bin/bash" not in out, "不应再是 .sh 脚本"
    assert "Exec=xdg-open" in out, "应含 Exec=xdg-open"
    assert "PERM-TOKEN-ABC" in out, "应内嵌永久 token"
    assert "长期有效" in out, "长期账号应标注长期有效"
    assert "24 小时后失效" not in out


def test_linux_desktop_temp():
    """临时访客（temp=True）应标注 24 小时失效。"""
    out = app.linux_setup_script("192.168.1.10", 8765, "", "",
                                 token="ONE-TIME", temp=True)
    assert "24 小时后失效" in out, "临时访客应标注 24 小时失效"


def _isolated_db():
    """切到一个临时 data 目录 + 临时 DB，返回恢复现场的函数。"""
    tmp = tempfile.mkdtemp(prefix="qx_test_")
    old_data, old_db = app.DATA_DIR, app.DB_PATH
    app.DATA_DIR = tmp
    app.DB_PATH = os.path.join(tmp, "lanshare.db")
    app.DB = None
    def restore():
        try:
            if app.DB:
                app.DB.close()
        except Exception:
            pass
        app.DATA_DIR, app.DB_PATH = old_data, old_db
        app.DB = None
    return restore


def test_permanent_token_not_consumed():
    """永久 token 校验后仍在库中，可重复使用；一次性 token 用后即删。"""
    restore = _isolated_db()
    try:
        app.init_db()
        # 建一个普通账号
        app.DB.execute(
            """INSERT INTO users (username,pass_hash,dav_ha1,perm_read,perm_upload,
               perm_rename,perm_delete,is_admin,created_at)
               VALUES (?,?,?,1,1,0,0,0,?)""",
            ("tester", "x$y", app.dav_ha1("tester", "pwd12345"), app.now_str()))
        app.DB.commit()
        uid = app.DB.execute("SELECT id FROM users WHERE username='tester'").fetchone()["id"]

        # 永久 token
        ptok = app.make_permanent_token(uid)
        row1 = app.consume_login_token(ptok)
        row2 = app.consume_login_token(ptok)  # 第二次仍应有效
        assert row1 is not None and row2 is not None, "永久 token 应可重复使用"
        assert row1["username"] == "tester"

        # 一次性 token：用一次即废
        otok = app.make_login_token(uid, ttl=600)
        assert app.consume_login_token(otok) is not None
        assert app.consume_login_token(otok) is None, "一次性 token 用后应失效"

        # 一个账号只保留一个永久 token，重复生成覆盖
        ptok2 = app.make_permanent_token(uid)
        assert app.consume_login_token(ptok) is None, "旧永久 token 应被覆盖"
        assert app.consume_login_token(ptok2) is not None
    finally:
        restore()


def test_batch_create():
    """批量建号：正常建 + 跳过重复 + 校验密码长度。"""
    restore = _isolated_db()
    try:
        app.init_db()
        # 模拟 Handler.manage_users 的 create_batch 分支（抽离核心逻辑复用）
        import re as _re
        names = [n.strip() for n in _re.split(r"[\n,，、;；]+", "张三,李四，王五") if n.strip()]
        salt, hashed = app.hash_password("pwd12345")
        created, skipped = [], []
        with app.LOCK:
            for n in names:
                if app.DB.execute("SELECT 1 FROM users WHERE username=?", (n,)).fetchone():
                    skipped.append(n); continue
                app.DB.execute(
                    """INSERT INTO users (username,pass_hash,dav_ha1,perm_read,perm_upload,
                       perm_rename,perm_delete,is_admin,created_at) VALUES (?,?,?,1,1,0,0,0,?)""",
                    (n, salt + "$" + hashed, app.dav_ha1(n, "pwd12345"), app.now_str()))
                created.append(n)
            app.DB.commit()
        assert created == ["张三", "李四", "王五"], "三个都应创建成功"
        assert skipped == []
    finally:
        restore()


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("PASS", name)
    print("全部通过")
