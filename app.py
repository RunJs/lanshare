# -*- coding: utf-8 -*-
"""
轻享 LanShare —— 零依赖局域网文件共享
仅用 Python 标准库：共享 + 用户管理 + 访问日志
"""
import base64
import datetime
import hashlib
import hmac
import io
import json
import mimetypes
import os
import re
import secrets
import shutil
import socket
import sqlite3
import struct
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.parse
import webbrowser
import zipfile
from email.utils import formatdate
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from xml.sax.saxutils import escape as xml_escape

# 源码与 PyInstaller 打包共用同一套目录约定：
# 程序目录放 exe / 启动脚本，data 放配置、库、共享文件；
# 模板只从打包内嵌资源读取（源码运行时即项目 templates/），不释放到程序目录。
if getattr(sys, "frozen", False):
    APP_DIR = os.path.dirname(os.path.abspath(sys.executable))
    BUNDLE_DIR = getattr(sys, "_MEIPASS", APP_DIR)
else:
    APP_DIR = os.path.dirname(os.path.abspath(__file__))
    BUNDLE_DIR = APP_DIR

BASE = APP_DIR
DATA_DIR = os.path.join(BASE, "data")
TPL_DIR = os.path.join(BUNDLE_DIR, "templates")
DB_PATH = os.path.join(DATA_DIR, "lanshare.db")
CONFIG_PATH = os.path.join(DATA_DIR, "config.json")
PID_PATH = os.path.join(DATA_DIR, "lanshare.pid")
LOG_PATH = os.path.join(DATA_DIR, "server.log")
LOG_MAX_BYTES = 2 * 1024 * 1024          # 超过即轮转为 server.log.1，避免无限增长
INITIAL_PW_PATH = os.path.join(DATA_DIR, "初始密码.txt")
PRODUCT = "轻享"
VERSION = "1.2.0"

IS_WINDOWS = (os.name == "nt")
ctypes = None
wintypes = None
if IS_WINDOWS:
    try:
        import ctypes
        from ctypes import wintypes
    except Exception:
        ctypes = None
        wintypes = None

# 上传/打包的硬上限（PRD FR-22 / NFR-2）
MAX_UPLOAD_BYTES = 8 * 1024 ** 3          # 单次请求体上限
MAX_BATCH_BYTES = 2 * 1024 ** 3           # 批量打包上限：解压后总大小
MAX_BATCH_ITEMS = 2000                    # 批量打包上限：条目数
TMP_PREFIX = ".qs~tmp_"                   # 上传临时文件前缀（列表与 WebDAV 不显示）
CHUNK_SIZE = 4 * 1024 ** 2                # 分块大小（4MB，兼顾吞吐与续传粒度）
UPLOAD_DIR = os.path.join(DATA_DIR, ".uploads")   # 分块临时目录（在 data 下，不进共享）
CHUNK_TTL = 24 * 3600                     # 未完成分块会话保留时长
SESSION_TTL = 24 * 3600                   # 登录会话闲置失效时长（FR-08）

DEFAULT_CONFIG = {
    "title": "轻享 · 局域网文件共享",
    "port": 8765,
    "share_dir": "data/share",
    "log_retention": 5000,
    # 防火墙规则的签名（程序路径），变了才需要重加规则；见 fw_ensure()
    "fw_sig": "",
    # 已提示过"当前放在临时/下载目录"的路径，避免每次启动都弹
    "path_warned": "",
    # 首启引导卡片是否已点过"知道了"
    "welcome_done": False,
    # 本机（127.0.0.1）免密以管理员身份进入；关掉后本机也要登录
    "local_login": True,
}

# 单实例互斥量名：内核保证同一时刻只有一个主实例，不再靠心跳/时间戳/端口重试兜底
MUTEX_NAME = "Local\\QingXiangLanShare"
MUTEX_HANDLE = None

# 防火墙规则唯一名。按"程序路径"放行，端口改了也不用重加规则
FW_RULE_NAME = "轻享 LanShare"
FW_STATE = {"ok": None, "msg": "", "port": 0}   # ok=None 未知 / True 已放行 / False 未放行

# 访问器一次性登录令牌的有效期（接入脚本里的浏览器免密入口）
LOGIN_TOKEN_TTL = 600

LOCK = threading.RLock()
DB = None
CONFIG = {}
RUNNING_SERVER = None # 正在跑的 HTTP 服务，供托盘/网页优雅退出
EXIT_HOOKS = []       # 退出前要做的事（删托盘图标等）

# WebDAV 最小写锁：路径 -> {token, expire, owner}，重启即失效
DAV_LOCKS = {}
DAV_LOCK_GUARD = threading.Lock()
DAV_LOCK_TTL = 600

DAV_REALM = "LanShare"
DAV_METHODS = ("OPTIONS", "PROPFIND", "MKCOL", "PUT", "DELETE", "MOVE", "COPY", "LOCK", "UNLOCK")

# ---- 访问日志过滤：日志只记「操作行为」，不记刷新页面/状态轮询等噪声 --------
# 页面壳与静态资源：无论状态码都不记（/favicon.ico 404 也不记）
LOG_ALWAYS_SKIP_ROUTES = frozenset({"/", "/style.css", "/app.js", "/favicon.ico"})
# 只读查询 / 状态接口：仅 GET 成功时跳过；越权/失败（>=400）仍留痕
LOG_QUIET_GET_ROUTES = frozenset({
    "/api/session", "/api/list", "/api/users", "/api/logs", "/api/config",
    "/api/firewall", "/api/autostart", "/api/context-menu", "/api/share-preview",
    "/api/share-intent",
})
# 流程细节 / 界面状态动作：成功时不记（失败仍留痕）
LOG_QUIET_ACTIONS = frozenset({
    "关闭首启引导", "收到本机共享请求", "检查同名文件",
    "准备分块上传", "上传分块", "取消分块上传", "确认删除",
})
# WebDAV 探测 / 目录浏览 / 锁：资源管理器每次刷新都会发，属于协议噪声
LOG_QUIET_DAV_METHODS = frozenset({"OPTIONS", "PROPFIND", "LOCK", "UNLOCK"})

# ---- 共享内容变更版本：复用现有 15 秒心跳通知各在线页面，不新增任何轮询 ----
# 文件列表相关的写操作成功后 rev+1，并记下最后一次变更；/api/ping 与 /api/list 带回。
SHARE_CHANGE = {"rev": 0, "action": "", "detail": "", "by": "", "ts": 0}
SHARE_CHANGE_LOCK = threading.Lock()
SHARE_CHANGE_ACTIONS = frozenset({
    "上传文件", "分块上传完成", "新建文件夹", "重命名", "删除", "永久删除",
    "WebDAV 上传", "WebDAV 删除", "WebDAV 新建文件夹", "WebDAV 重命名", "WebDAV 复制",
})


def note_share_change(action, detail="", by="-"):
    with SHARE_CHANGE_LOCK:
        SHARE_CHANGE["rev"] += 1
        SHARE_CHANGE["action"] = action
        SHARE_CHANGE["detail"] = (detail or "").strip()[:120]
        SHARE_CHANGE["by"] = by or "-"
        SHARE_CHANGE["ts"] = int(time.time())


def share_change_state():
    with SHARE_CHANGE_LOCK:
        return dict(SHARE_CHANGE)

# 登录限流：同一 IP 60 秒内失败 5 次即锁 60 秒
LOGIN_GUARD = threading.Lock()
LOGIN_FAILS = {}
LOGIN_WINDOW = 60
LOGIN_MAX_FAIL = 5


def login_locked(ip):
    now = time.time()
    with LOGIN_GUARD:
        rec = LOGIN_FAILS.get(ip)
        if not rec:
            return 0
        if now >= rec["reset"]:
            LOGIN_FAILS.pop(ip, None)
            return 0
        return max(0, int(rec["reset"] - now)) if rec["count"] >= LOGIN_MAX_FAIL else 0


def login_fail(ip):
    now = time.time()
    with LOGIN_GUARD:
        rec = LOGIN_FAILS.get(ip)
        if not rec or now >= rec["reset"]:
            LOGIN_FAILS[ip] = {"count": 1, "reset": now + LOGIN_WINDOW}
        else:
            rec["count"] += 1


def login_success(ip):
    with LOGIN_GUARD:
        LOGIN_FAILS.pop(ip, None)


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------
class HTTPError(Exception):
    def __init__(self, code, reason):
        self.code = code
        self.reason = reason
        super().__init__(reason)


def now_str():
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


_LOG_BYTES = {"n": 0}


def log_line(msg):
    """无窗口运行时，启动信息写入 data/server.log 便于排错。

    超过 2 MB 就轮转为 server.log.1（只留一份旧的）：长期开机当主机时
    这个文件原本会无限增长，磁盘慢慢被日志吃掉。
    """
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        text = "[%s] %s\n" % (now_str(), msg)
        raw = text.encode("utf-8")
        _LOG_BYTES["n"] += len(raw)
        if _LOG_BYTES["n"] > 200000:      # 每 200KB 才查一次文件大小，避免每条日志都 stat
            _LOG_BYTES["n"] = 0
            try:
                if os.path.getsize(LOG_PATH) > LOG_MAX_BYTES:
                    old = LOG_PATH + ".1"
                    if os.path.exists(old):
                        os.remove(old)
                    os.replace(LOG_PATH, old)
            except OSError:
                pass
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(text)
    except Exception:
        pass


def emit(msg):
    try:
        if sys.stdout:
            print(msg)
    except Exception:
        pass
    log_line(msg)


def ensure_runtime_files():
    """首次运行 exe 时把配套脚本释放到程序目录；模板已内嵌在 exe 内，不释放。"""
    os.makedirs(DATA_DIR, exist_ok=True)
    os.makedirs(os.path.join(DATA_DIR, "share"), exist_ok=True)
    # 只释放仍需用户手动用到的两个脚本：退出（托盘卡住时的兜底）与本机桌面入口。
    # 防火墙已由程序自己完成，"放行防火墙.bat" 不再有存在意义。
    for name in ("停止共享.bat", "本机-创建入口.bat"):
        dst, src = os.path.join(BASE, name), os.path.join(BUNDLE_DIR, name)
        if not os.path.exists(dst) and os.path.isfile(src):
            try:
                shutil.copy2(src, dst)
            except Exception:
                pass
    _drop_legacy_firewall_bat()


def _drop_legacy_firewall_bat():
    """清掉旧版本释放的「服务器-放行防火墙.bat」。

    只删确认是我们生成的那一份（内容含固定标题），用户自己写的同名文件不动。
    """
    p = os.path.join(BASE, "服务器-放行防火墙.bat")
    try:
        if not os.path.isfile(p):
            return
        with open(p, "rb") as f:
            head = f.read(4096).decode("gbk", "replace")
        if "轻享 - 放行防火墙" in head:
            os.remove(p)
            log_line("已移除旧版防火墙脚本：" + p)
    except OSError:
        pass


def write_pid():
    try:
        with open(PID_PATH, "w", encoding="utf-8") as f:
            f.write(str(os.getpid()))
    except Exception:
        pass


def remove_pid():
    try:
        if os.path.exists(PID_PATH):
            os.remove(PID_PATH)
    except Exception:
        pass


def load_config():
    global CONFIG
    os.makedirs(DATA_DIR, exist_ok=True)
    before = dict(CONFIG)
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                CONFIG.update(json.load(f))
        except Exception:
            pass
    for k, v in DEFAULT_CONFIG.items():
        CONFIG.setdefault(k, v)
    # 已移除的旧配置项：共享位置历史、ZIP 上传自动解压
    CONFIG.pop("share_history", None)
    CONFIG.pop("auto_extract_zip", None)
    # 只在真有变化时落盘：连点图标会有多个进程同时启动，没必要每个都写一次
    if CONFIG != before:
        save_config()
    return CONFIG


def save_config():
    """写配置。临时文件名带 PID，并失败重试。

    连点程序图标时多个进程会同时启动、同时写 config；如果都用 `config.json.tmp`
    会撞出 PermissionError（Windows 上替换正在被打开的文件会失败）。
    """
    tmp = "%s.%d.tmp" % (CONFIG_PATH, os.getpid())
    last = None
    for _ in range(5):
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(CONFIG, f, ensure_ascii=False, indent=2)
            os.replace(tmp, CONFIG_PATH)   # 原子替换；并发下后写覆盖先写
            return
        except OSError as e:
            last = e
            time.sleep(0.1)
    if last:
        raise last


def share_root():
    p = CONFIG.get("share_dir", "data/share")
    if not os.path.isabs(p):
        p = os.path.join(BASE, p)
    p = os.path.realpath(p)
    os.makedirs(p, exist_ok=True)
    return p


# ---- 开机自启（写入当前用户「启动」文件夹，无需管理员权限）-----------------
STARTUP_LNK_NAME = "轻享.lnk"
CREATE_NO_WINDOW = 0x08000000


def startup_dir():
    appdata = os.environ.get("APPDATA") or ""
    if not appdata:
        return ""
    return os.path.join(appdata, "Microsoft", "Windows", "Start Menu", "Programs", "Startup")


def startup_lnk():
    d = startup_dir()
    return os.path.join(d, STARTUP_LNK_NAME) if d else ""


def startup_launch():
    """返回 (程序, 参数, 工作目录)。打包指向 exe，源码指向 pythonw + app.py。"""
    if getattr(sys, "frozen", False):
        return os.path.abspath(sys.executable), "--silent", APP_DIR
    py = sys.executable or "python"
    pyw = os.path.join(os.path.dirname(py), "pythonw.exe")
    if os.path.isfile(pyw):
        py = pyw
    return py, '"%s" --silent' % os.path.join(APP_DIR, "app.py"), APP_DIR


def autostart_state():
    target = startup_launch()[0]
    lnk = startup_lnk()
    if not IS_WINDOWS or not lnk:
        return {"ok": True, "supported": False, "enabled": False, "path": "", "target": target}
    return {"ok": True, "supported": True, "enabled": os.path.exists(lnk), "path": lnk, "target": target}


def _ps_lit(v):
    """转成 PowerShell 单引号字面量，避开中文路径与引号转义。"""
    return "'" + str(v).replace("'", "''") + "'"


def set_autostart(enable):
    if not IS_WINDOWS:
        raise HTTPError(400, "开机自启仅支持 Windows")
    lnk = startup_lnk()
    if not lnk:
        raise HTTPError(500, "找不到当前用户的「启动」文件夹")
    if not enable:
        try:
            if os.path.exists(lnk):
                os.remove(lnk)
        except OSError as e:
            raise HTTPError(500, "关闭失败：%s" % (e.strerror or e))
        return autostart_state()
    os.makedirs(os.path.dirname(lnk), exist_ok=True)
    target, args, workdir = startup_launch()
    script = (
        "$ErrorActionPreference='Stop';"
        "$s=(New-Object -ComObject WScript.Shell).CreateShortcut(%s);"
        "$s.TargetPath=%s;$s.Arguments=%s;$s.WorkingDirectory=%s;"
        "$s.Description='轻享 · 局域网文件共享';$s.Save()"
    ) % (_ps_lit(lnk), _ps_lit(target), _ps_lit(args), _ps_lit(workdir))
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand",
             base64.b64encode(script.encode("utf-16-le")).decode("ascii")],
            capture_output=True, timeout=30, creationflags=CREATE_NO_WINDOW,
        )
    except Exception as e:
        raise HTTPError(500, "创建快捷方式失败：%s" % e)
    if proc.returncode != 0 or not os.path.exists(lnk):
        msg = (proc.stderr or proc.stdout or b"").decode("mbcs", "replace").strip().splitlines()
        raise HTTPError(500, "创建快捷方式失败" + ("：" + msg[0][:180] if msg else ""))
    return autostart_state()


# ---------------------------------------------------------------------------
# 密码：随机初始口令 + 本机重置（v1.2）
#
# 设计取舍（与 PRD 一致的"减法"）：
#   1. 不再固定 admin/admin123，首启随机 8 位，页面直接显示一次；
#   2. 不做"首次登录强制改密"——那只会把忘记密码的概率放大；
#      改为本机回环地址免密（见 current_user）+ --reset-password 兜底。
#   3. data\初始密码.txt 存在的含义是"密码还是初始值"，改密即删。
# ---------------------------------------------------------------------------
PW_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"   # 去掉 i l o 0 1：念得清、抄不错


def gen_password(n=8):
    return "".join(secrets.choice(PW_ALPHABET) for _ in range(n))


def write_initial_password(pw):
    try:
        with open(INITIAL_PW_PATH, "w", encoding="utf-8") as f:
            f.write(pw)
    except OSError:
        pass


def initial_password():
    """初始口令明文；改过密码就是空字符串。"""
    try:
        with open(INITIAL_PW_PATH, "r", encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


def clear_initial_password():
    try:
        os.remove(INITIAL_PW_PATH)
    except OSError:
        pass


def set_admin_password(password):
    """改 admin 密码并同步 WebDAV 凭据（HA1 必须跟着密码走，否则映射盘登不上）。"""
    salt, hashed = hash_password(password)
    with LOCK:
        DB.execute("UPDATE users SET pass_hash=?, dav_ha1=? WHERE username='admin'",
                   ("%s$%s" % (salt, hashed), dav_ha1("admin", password)))
        # 重置密码 = 作废所有远程会话（本机免密不受影响，无需登录）
        DB.execute("DELETE FROM sessions")
        DB.commit()
    clear_initial_password()


# ---------------------------------------------------------------------------
# 防火墙：程序自己完成，不再要求用户去找一个 .bat（v1.2）
#
# 规则按"程序路径"放行而不是按端口放行：端口自动回退或用户改端口后不必重加规则，
# 这也是把 README 里"改端口要重跑脚本"整段说明删掉的前提。
# ---------------------------------------------------------------------------
SEE_MASK_NOCLOSEPROCESS = 0x00000040
ERROR_CANCELLED = 1223


def _self_cmd(extra):
    """提权重入自己时用的 (可执行文件, 参数)。打包走 exe，源码走 python + app.py。"""
    args = " ".join(extra).strip()
    if getattr(sys, "frozen", False):
        return os.path.abspath(sys.executable), args
    return sys.executable or "python", ('"%s" %s' % (os.path.join(APP_DIR, "app.py"), args)).strip()


def run_elevated(extra, wait_ms=90000):
    """以管理员身份重入自己并等它跑完。返回子进程退出码（0=成功），-1=用户拒绝或启动失败。"""
    if not IS_WINDOWS or not ctypes:
        return -1

    class SHELLEXECUTEINFOW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD), ("fMask", ctypes.c_ulong), ("hwnd", wintypes.HWND),
            ("lpVerb", wintypes.LPCWSTR), ("lpFile", wintypes.LPCWSTR),
            ("lpParameters", wintypes.LPCWSTR), ("lpDirectory", wintypes.LPCWSTR),
            ("nShow", ctypes.c_int), ("hInstApp", wintypes.HINSTANCE),
            ("lpIDList", ctypes.c_void_p), ("lpClass", wintypes.LPCWSTR),
            ("hkeyClass", wintypes.HKEY), ("dwHotKey", wintypes.DWORD),
            ("hIcon", wintypes.HANDLE), ("hProcess", wintypes.HANDLE),
        ]

    exe, args = _self_cmd(extra)
    info = SHELLEXECUTEINFOW()
    info.cbSize = ctypes.sizeof(info)
    info.fMask = SEE_MASK_NOCLOSEPROCESS
    info.lpVerb = "runas"
    info.lpFile = exe
    info.lpParameters = args
    info.lpDirectory = BASE
    info.nShow = 0
    try:
        if not ctypes.windll.shell32.ShellExecuteExW(ctypes.byref(info)):
            return -1             # 用户在 UAC 上点了"否"
    except Exception:
        return -1
    h = info.hProcess
    if not h:
        return 0
    code = 0
    try:
        k32 = ctypes.windll.kernel32
        k32.WaitForSingleObject(h, wait_ms)
        buf = ctypes.c_ulong(0)
        if k32.GetExitCodeProcess(h, ctypes.byref(buf)):
            code = int(buf.value)
        k32.CloseHandle(h)
    except Exception:
        code = -1
    return code


def _netsh(args):
    """调 netsh。注意：**不能**用 CREATE_NO_WINDOW——窗口程序里这样起 netsh，
    advfirewall 会返回 5（拒绝访问）。改成 STARTF_USESHOWWINDOW + SW_HIDE，
    既不弹黑窗，又能正常查规则。"""
    try:
        si = None
        if IS_WINDOWS:
            si = subprocess.STARTUPINFO()
            si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            si.wShowWindow = 0          # SW_HIDE
        p = subprocess.run(["netsh", "advfirewall", "firewall"] + args,
                           capture_output=True, timeout=25,
                           stdin=subprocess.DEVNULL, startupinfo=si)
        if p.returncode not in (0, 1):
            log_line("netsh %s 返回 %d：%s | %s" % (
                " ".join(args), p.returncode,
                (p.stdout or b"")[:240].decode("mbcs", "replace").replace("\r\n", " "),
                (p.stderr or b"")[:240].decode("mbcs", "replace").replace("\r\n", " ")))
        return p.returncode
    except Exception as e:
        log_line("netsh 执行失败：%s" % e)
        return -1


def fw_rule_state():
    """True=规则在 / False=明确没有 / None=读不到（权限不足或 netsh 异常）。

    注意：**这个函数只能在启动主线程或提权子进程里调**。实测发现托盘消息循环
    一跑起来，请求线程里 spawn 的 netsh advfirewall 会稳定返回 5（拒绝访问），
    禁用托盘则同一台机器一切正常。所以对外一律用 fw_detect() 的结果缓存。
    """
    if not IS_WINDOWS:
        return True
    rc = _netsh(["show", "rule", "name=" + FW_RULE_NAME])
    if rc == 0:
        return True
    if rc == 1:
        return False
    return None


FW_CACHE = {"rule": None, "ts": 0.0}      # None=还没探测过


def fw_detect():
    """探一次并缓存。启动时调用，请求线程里只读缓存。"""
    st = fw_rule_state()
    FW_CACHE["rule"] = st
    FW_CACHE["ts"] = time.time()
    if st is not None:
        log_line("防火墙检测：%s" % ("规则存在" if st else "规则不存在"))
    else:
        log_line("防火墙检测：读不到规则（按上次记录判断）")
    return st


def _fw_mark():
    """放行记录：程序路径 + 计算机名。换电脑后自动失效，会重新问一次。"""
    return "%s|%s" % (_fw_sig(), (os.environ.get("COMPUTERNAME") or "").upper())


def fw_present():
    """对外用：先看缓存，没探测过/读不到就看配置里的放行记录。"""
    st = FW_CACHE["rule"]
    if st is None:
        return CONFIG.get("fw_sig") == _fw_mark()
    return st


def fw_apply(port):
    """（需管理员）重建一条同名规则。打包按程序路径放行，源码按端口放行。"""
    if not IS_WINDOWS:
        return True
    _netsh(["delete", "rule", "name=" + FW_RULE_NAME])
    if getattr(sys, "frozen", False):
        rc = _netsh(["add", "rule", "name=" + FW_RULE_NAME, "dir=in", "action=allow",
                     "program=" + os.path.abspath(sys.executable), "enable=yes"])
    else:
        rc = _netsh(["add", "rule", "name=" + FW_RULE_NAME, "dir=in", "action=allow",
                     "protocol=TCP", "localport=%d" % port, "enable=yes"])
    ok = (rc == 0)
    if ok:
        CONFIG["fw_sig"] = _fw_mark()
        save_config()
    log_line("防火墙规则 %s（端口 %d）" % ("已写入" if ok else "写入失败", port))
    return ok


def fw_remove():
    """（需管理员）删掉本产品的规则，让"删文件夹"真的干净。"""
    if not IS_WINDOWS:
        return True
    ok = (run_elevated(["--firewall-remove"]) == 0)
    if ok:
        FW_CACHE["rule"] = False
        CONFIG["fw_sig"] = ""
        save_config()
    return ok


def _prompt_firewall(port):
    """问一次，得到授权后自动放行。取消也不静默：状态记在 FW_STATE，网页上有重试按钮。"""
    if not IS_WINDOWS or not ctypes:
        return False
    text = ("为了让手机和同事能连上，%s 需要放行一次防火墙。\n\n"
            "点「确定」后会弹出 Windows 管理员授权——只需这一次，以后不再问。\n"
            "点「取消」则同事暂时连不上，之后可在网页「设置 → 防火墙」里重试。") % PRODUCT
    try:
        ans = ctypes.windll.user32.MessageBoxW(None, text, PRODUCT, 0x41)   # OKCANCEL | ICONINFO
    except Exception:
        return False
    if ans != 1:
        log_line("用户取消防火墙授权")
        return False
    ok = (run_elevated(["--firewall-apply", str(port)]) == 0)
    if ok:
        FW_CACHE["rule"] = True
        load_config()          # 子进程把"已放行"记录写进了配置，这里重新读一遍
    log_line("防火墙授权结果：%s" % ("已放行" if ok else "未生效"))
    return ok


def fw_ensure(port, interactive=True):
    """启动时调用。已放行就什么都不做；未放行才问一次。"""
    if not IS_WINDOWS:
        FW_STATE.update({"ok": True, "msg": "非 Windows，无需放行", "port": port, "exact": True})
        return True
    st = fw_detect()
    if st is True:
        if CONFIG.get("fw_sig") != _fw_mark():
            CONFIG["fw_sig"] = _fw_mark()
            save_config()
        FW_STATE.update({"ok": True, "msg": "已放行", "port": port, "exact": True})
        return True
    if st is None and fw_present():
        FW_STATE.update({"ok": True, "msg": "已放行（本次读不到规则，按上次记录）",
                         "port": port, "exact": False})
        return True
    ok = _prompt_firewall(port) if interactive else False
    FW_STATE.update({"ok": bool(ok), "msg": "已放行" if ok else "尚未放行",
                     "port": port, "exact": True})
    return bool(ok)


def _fw_sig():
    if getattr(sys, "frozen", False):
        return os.path.abspath(sys.executable).lower()
    return os.path.abspath(os.path.join(APP_DIR, "app.py")).lower()


# ---------------------------------------------------------------------------
# 单实例：命名互斥量（v1.2 替换掉心跳/时间戳/端口重试三套兜底）
#
# 之前用"页面心跳 45s + 8s 时间戳文件 + 抢端口重试 8 次 + 失败后 sleep 判活"
# 绕过"没有互斥量"，代价是 100 多行状态机和"8 秒内再双击静默无反应"的边角。
# 内核互斥量一行语义就够：先到的建它，后到的看到 ERROR_ALREADY_EXISTS。
# ---------------------------------------------------------------------------
def acquire_single_instance():
    """True=本进程是主实例；False=已经有实例在跑。"""
    global MUTEX_HANDLE
    if not IS_WINDOWS or not ctypes:
        return True
    try:
        k32 = ctypes.windll.kernel32
        MUTEX_HANDLE = k32.CreateMutexW(None, False, MUTEX_NAME)
        if not MUTEX_HANDLE:
            return True                      # 创建失败就别妨碍启动
        return k32.GetLastError() != 183     # ERROR_ALREADY_EXISTS
    except Exception:
        return True


def release_single_instance():
    global MUTEX_HANDLE
    if MUTEX_HANDLE and ctypes:
        try:
            ctypes.windll.kernel32.CloseHandle(MUTEX_HANDLE)
        except Exception:
            pass
    MUTEX_HANDLE = None


# ---------------------------------------------------------------------------
# 端口自动回退：配置端口被占用就顺延，并写回配置（不再让用户去改端口）
# ---------------------------------------------------------------------------
def bind_server(preferred):
    """返回 (server, port)；全都被占用时返回 (None, None)。"""
    order = [preferred] + [p for p in range(8765, 8796) if p != preferred]
    for port in order:
        try:
            return ShareServer(("0.0.0.0", port), Handler), port
        except OSError:
            continue
    return None, None


# ---------------------------------------------------------------------------
# 安装位置体检：放在"下载/桌面/临时目录/Program Files/盘根"时提醒一次
# ---------------------------------------------------------------------------
def risky_install_path():
    try:
        p = os.path.realpath(BASE).lower()
    except Exception:
        return False
    home = os.path.expanduser("~").lower()
    for name in ("downloads", "desktop", "桌面", "下载", "documents", "我的文档"):
        c = os.path.join(home, name).lower()
        if p == c or p.startswith(c + os.sep):
            return True
    for env in ("TEMP", "TMP"):
        tmp = (os.environ.get(env) or "").lower().rstrip("\\/")
        if tmp and (p == tmp or p.startswith(tmp + os.sep)):
            return True
    if "program files" in p:
        return True
    _drive, rest = os.path.splitdrive(p)
    return rest in ("\\", "")


def path_warn_once():
    if not IS_WINDOWS or not risky_install_path():
        return
    if CONFIG.get("path_warned") == BASE:
        return
    msgbox("%s 现在放在一个容易被清理的位置：\n%s\n\n"
           "清空「下载」、系统清理或重装系统都会连共享文件一起删掉。\n"
           "建议把整个程序文件夹（连 data）挪到固定位置，例如 D:\\轻享，再双击运行。"
           % (PRODUCT, BASE), icon=0x30)
    CONFIG["path_warned"] = BASE
    save_config()


# ---------------------------------------------------------------------------
# 共享目录切换（v1.1）：预览 → 确认 → 生效
#
# 设计约束（务必保持）：
#   1. 共享根始终只有**一个**。"右键 / 拖放 / 浏览"只是更快地换根，不是多根挂载。
#   2. 换根必须经过人确认：先给"会影响多少账号、目标目录有多少文件"的预览，
#      再由管理员在网页上点确定。任何路径都不能绕过这一步静默生效。
#   3. 唯一写入点是 switch_share_root()；设置页、右键请求、拖放都走它。
# ---------------------------------------------------------------------------
INTENT_TTL = 600               # 本机共享请求的有效期（秒）
INTENTS = {}                   # id -> {path, created, source}
INTENT_LOCK = threading.Lock()
LOCAL_TOKEN_PATH = os.path.join(DATA_DIR, "local.token")


def dir_summary(root, max_files=5000, budget=1.5):
    """数目标目录里有多少文件；大目录只看前 5000 个 / 1.5 秒，避免请求卡死。"""
    files, started = 0, time.time()
    try:
        for _dirpath, _dirnames, filenames in os.walk(root):
            files += len(filenames)
            if files >= max_files or time.time() - started > budget:
                return files, True
    except OSError:
        pass
    return files, False


def read_accounts_count():
    """有多少个启用中的账号能看到共享目录（停用账号与无读取权限的不算）。"""
    with LOCK:
        row = DB.execute(
            "SELECT COUNT(*) FROM users WHERE disabled=0 AND (is_admin=1 OR perm_read=1)"
        ).fetchone()
    return row[0] if row else 0


def normalize_share_dir(raw):
    """规范化用户给的目录：去引号、展开环境变量、相对路径按程序目录解析。"""
    raw = (raw or "").strip().strip('"').strip()
    if not raw:
        raise HTTPError(400, "请填写共享目录路径")
    p = os.path.expandvars(os.path.expanduser(raw))
    if not os.path.isabs(p):
        p = os.path.join(BASE, p)
    p = os.path.abspath(p)
    if os.path.dirname(p) == p or re.match(r"^[A-Za-z]:\\?$", p):
        raise HTTPError(400, "不能共享整个盘符，请选具体文件夹")
    return p


def share_target_info(raw):
    """换根前的预览：能不能共享、会影响多少账号、目标目录里有多少文件。"""
    target = normalize_share_dir(raw)
    if os.path.exists(target) and not os.path.isdir(target):
        raise HTTPError(400, "这个路径是文件，不是文件夹")
    exists = os.path.isdir(target)
    writable = None
    if exists:
        probe = os.path.join(target, TMP_PREFIX + "probe")
        try:
            with open(probe, "wb") as f:
                f.write(b"ok")
            os.remove(probe)
            writable = True
        except OSError:
            writable = False
    files, truncated = dir_summary(target) if exists else (0, False)
    return {
        "path": target,
        "exists": exists,
        "writable": writable,
        "files": files,
        "truncated": truncated,
        "accounts": read_accounts_count(),
        "current": share_root(),
    }


def switch_share_root(raw, by="-"):
    """切换共享根的**唯一写入点**：校验 → 落盘 → 清旧 WebDAV 锁。"""
    target = ensure_writable_dir(normalize_share_dir(raw))
    old = share_root()
    if target != old:
        CONFIG["share_dir"] = target
        save_config()
        DAV_LOCKS.clear()   # 旧根的 WebDAV 写锁已无意义
        note_share_change("切换共享目录", target, by)
    return {"ok": True, "share_dir": target, "previous": old}


# ---- 本机共享请求（右键 / 拖放）------------------------------------------
def new_intent(raw, source=""):
    """登记一条"要共享这个目录"的请求，返回 id；由网页确认后才生效。"""
    info = share_target_info(raw)
    if info["writable"] is False:
        raise HTTPError(400, "该目录不可写，请换一个位置")
    iid = secrets.token_urlsafe(9)
    now = time.time()
    with INTENT_LOCK:
        stale = [k for k, v in INTENTS.items() if now - v["created"] > INTENT_TTL]
        for k in stale:
            INTENTS.pop(k, None)
        INTENTS[iid] = {"path": info["path"], "created": now, "source": source}
    return iid


def get_intent(iid):
    with INTENT_LOCK:
        rec = INTENTS.get(iid)
        expired = bool(rec) and time.time() - rec["created"] > INTENT_TTL
        if not rec or expired:
            INTENTS.pop(iid, None)
            raise HTTPError(404, "请求已过期，请重新右键共享一次")
        return dict(rec)


def drop_intent(iid):
    with INTENT_LOCK:
        INTENTS.pop(iid, None)


def write_local_token():
    """每个进程一个本机令牌，供 --share 把请求交给已运行的实例。"""
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        token = secrets.token_urlsafe(32)
        with open(LOCAL_TOKEN_PATH, "w", encoding="utf-8") as f:
            f.write(token)
        return token
    except OSError:
        return ""


def read_local_token():
    try:
        with open(LOCAL_TOKEN_PATH, "r", encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


def post_local_intent(port, path):
    """把共享请求发给已运行的实例：只走 127.0.0.1 + 本机令牌。

    注意：目标目录的校验（是否存在、是否可写、会影响几个账号）必须由运行中的
    实例在服务端做——请求方是刚启动的第二个进程，还没有初始化数据库和配置，
    不能在这里调用 share_target_info()，否则会因 DB 为 None 而报错。
    """
    import urllib.error as _er
    import urllib.request as _rq
    token = read_local_token()
    if not token:
        raise RuntimeError("没有找到本机令牌，请重启轻享后重试")
    req = _rq.Request(
        "http://127.0.0.1:%d/api/share-intent" % port,
        data=json.dumps({"path": path}).encode("utf-8"),
        headers={"Content-Type": "application/json", "X-Local-Token": token},
        method="POST",
    )
    try:
        with _rq.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read().decode("utf-8"))["id"]
    except _er.HTTPError as e:
        # 服务端报错格式为 {"ok": false, "error": "中文原因"}：把原因原样交给弹窗，
        # 不要只显示 "HTTP Error 400: Bad Request"。
        try:
            msg = json.loads(e.read().decode("utf-8", "replace")).get("error") or ""
        except Exception:
            msg = ""
        raise RuntimeError(msg or ("服务端返回 HTTP %s" % e.code))


# ---- Windows 右键菜单（只写 HKCU，不装 DLL、不需要管理员）-----------------
CM_DIR_KEY = r"Software\Classes\Directory\shell\LanShare"
CM_BG_KEY = r"Software\Classes\Directory\Background\shell\LanShare"
CM_LABEL = "用轻享共享此文件夹"


def cm_command(placeholder):
    """右键命令：打包后用 exe；源码运行用 pythonw + app.py。"""
    if getattr(sys, "frozen", False):
        return '"%s" --share "%s"' % (os.path.abspath(sys.executable), placeholder)
    pyw = os.path.join(os.path.dirname(os.path.abspath(sys.executable)), "pythonw.exe")
    exe = pyw if os.path.isfile(pyw) else os.path.abspath(sys.executable)
    return '"%s" "%s" --share "%s"' % (exe, os.path.join(APP_DIR, "app.py"), placeholder)


def context_menu_state():
    if not IS_WINDOWS:
        return {"supported": False, "installed": False}
    import winreg
    try:
        winreg.OpenKey(winreg.HKEY_CURRENT_USER, CM_DIR_KEY).Close()
        installed = True
    except OSError:
        installed = False
    return {"supported": True, "installed": installed, "command": cm_command("%1")}


def _reg_delete_tree(hive, path):
    import winreg
    try:
        with winreg.OpenKey(hive, path, 0, winreg.KEY_ALL_ACCESS) as key:
            while True:
                try:
                    sub = winreg.EnumKey(key, 0)
                except OSError:
                    break
                _reg_delete_tree(hive, path + "\\" + sub)
    except OSError:
        return
    try:
        winreg.DeleteKey(hive, path)
    except OSError:
        pass


def set_context_menu(enable):
    """安装 / 移除右键菜单。只写当前用户注册表，卸载后不留痕。"""
    if not IS_WINDOWS:
        raise HTTPError(400, "仅 Windows 支持右键菜单")
    import winreg
    if not enable:
        _reg_delete_tree(winreg.HKEY_CURRENT_USER, CM_DIR_KEY)
        _reg_delete_tree(winreg.HKEY_CURRENT_USER, CM_BG_KEY)
        return context_menu_state()
    icon = os.path.abspath(sys.executable)
    for key_path, placeholder in ((CM_DIR_KEY, "%1"), (CM_BG_KEY, "%V")):
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_WRITE) as key:
            winreg.SetValueEx(key, "", 0, winreg.REG_SZ, CM_LABEL)
            winreg.SetValueEx(key, "Icon", 0, winreg.REG_SZ, icon)
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, key_path + r"\command", 0,
                                winreg.KEY_WRITE) as key:
            winreg.SetValueEx(key, "", 0, winreg.REG_SZ, cm_command(placeholder))
    return context_menu_state()


# ---- 本机目录选择框 ------------------------------------------------------
# 一次只允许一个选择框：兜底防"连点浏览弹出好几个窗口"（前端也会禁用按钮，
# 但用户刷新页面 / 关页面时前端状态会丢，服务端必须自己挡住）。
PICK_LOCK = threading.Lock()


def pick_directory(description="选择要共享的文件夹"):
    """在本机桌面弹出系统目录选择框。

    三个关键点（都是踩过的坑）：
      1. 服务端没有控制台（exe 是窗口程序），所以用独立 PowerShell 进程弹窗，
         窗口归 powershell 自己所有，不拖住服务进程的消息循环。
      2. 必须给选择框一个 **TopMost 的 owner 窗口**，否则它抢不到前台：
         浏览器全屏（F11）时会盖住它，用户以为没反应。
      3. 同一时刻只允许一个，重复请求直接返回 429，避免叠出多个窗口。
    """
    if not IS_WINDOWS:
        raise HTTPError(400, "仅 Windows 支持本机选目录，请直接填写路径")
    if not PICK_LOCK.acquire(blocking=False):
        raise HTTPError(429, "已经有一个选择窗口在等待，请先选完或关掉它")
    try:
        ps = (
            "$ErrorActionPreference='Stop';"
            "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8;"
            "Add-Type -AssemblyName System.Windows.Forms;"
            # 隐藏的置顶 owner：把选择框"顶"到浏览器全屏之上。
            # 注意用 CenterScreen 而不是挪到屏幕外——系统选择框会以 owner 为中心弹出，
            # owner 放到 -4000 会把对话框也带出屏幕。
            "$o=New-Object System.Windows.Forms.Form;"
            "$o.Text='轻享';$o.TopMost=$true;$o.ShowInTaskbar=$false;"
            "$o.FormBorderStyle='None';$o.StartPosition='CenterScreen';"
            "$o.Width=200;$o.Height=100;$o.Opacity=0;"
            "$o.Show();$o.Activate();"
            "$d=New-Object System.Windows.Forms.FolderBrowserDialog;"
            "$d.Description=%s;$d.ShowNewFolderButton=$true;"
            "$r=$d.ShowDialog($o);"
            "$o.Close();"
            "if($r -eq [System.Windows.Forms.DialogResult]::OK){[Console]::Out.Write($d.SelectedPath)}"
        ) % _ps_lit(description)
        try:
            proc = subprocess.run(
                ["powershell", "-STA", "-NoProfile", "-NonInteractive", "-EncodedCommand",
                 base64.b64encode(ps.encode("utf-16-le")).decode("ascii")],
                capture_output=True, timeout=300, creationflags=CREATE_NO_WINDOW,
            )
        except subprocess.TimeoutExpired:
            raise HTTPError(408, "等待选择目录超时，请重试或直接填写路径")
        except Exception as e:
            raise HTTPError(500, "无法打开目录选择框：%s" % e)
        out = (proc.stdout or b"").decode("utf-8", "replace").strip()
        if not out:
            out = (proc.stdout or b"").decode("mbcs", "replace").strip()
        if proc.returncode != 0:
            err = (proc.stderr or b"").decode("mbcs", "replace").strip().splitlines()
            raise HTTPError(500, "打开选择框失败" + ("：" + err[0][:160] if err else ""))
        if not out:
            return {"ok": True, "path": "", "canceled": True}
    finally:
        PICK_LOCK.release()
    return {"ok": True, "path": out, "canceled": False}


def msgbox(text, title=PRODUCT, icon=0x40):
    """窗口程序没有控制台，命令行报错必须弹窗，否则用户只看到"什么都没发生"。"""
    emit(text)
    if not IS_WINDOWS:
        return
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, text, title, icon)
    except Exception:
        pass


# ---- 管理页是否已经开着（心跳）-------------------------------------------
# 单实例已由互斥量保证，这里只剩一个用途：页面还开着就别再开新标签页。
# 旧的"8 秒时间戳文件"兜底已删除——它存在的前提是"同时有多个进程在启动"。
PAGE_OPEN_TTL = 180           # 秒；心跳超过这个时间没来就认为页面已关闭
                              # 放宽到 3 分钟：浏览器后台标签会节流 setInterval，
                              # 45 秒太紧会误判"页面还开着"为"已关闭"，导致双击新开标签
PAGE_SEEN = {"ts": 0.0}
PAGE_SEEN_LOCK = threading.Lock()


def mark_page_seen():
    with PAGE_SEEN_LOCK:
        PAGE_SEEN["ts"] = time.time()


def mark_page_left():
    """页面关闭时由前端通知：立即清零，双击/托盘就能立刻再开新页。"""
    with PAGE_SEEN_LOCK:
        PAGE_SEEN["ts"] = 0.0


def page_is_open():
    """浏览器里是否还有管理页开着（依据前端心跳）。"""
    with PAGE_SEEN_LOCK:
        ts = PAGE_SEEN["ts"]
    return ts > 0 and (time.time() - ts) <= PAGE_OPEN_TTL


def _focus_page_window(keyword="轻享"):
    """把标题含 keyword 的浏览器窗口带到前台（聚焦已有标签页，而不是新开）。

    用 EnumWindows 遍历顶层窗口，命中后：还原最小化 + 置前 + 聚焦。
    返回是否命中并成功置前。
    """
    if not IS_WINDOWS or not ctypes:
        return False
    try:
        u32 = ctypes.windll.user32
        k32 = ctypes.windll.kernel32
        EnumWindowsProc = ctypes.WINFUNCTYPE(
            ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

        found = []

        def _cb(hwnd, lparam):
            if not u32.IsWindowVisible(hwnd):
                return True
            length = u32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            u32.GetWindowTextW(hwnd, buf, length + 1)
            if keyword in buf.value:
                found.append(hwnd)
                return False          # 命中即停
            return True

        u32.EnumWindows(EnumWindowsProc(_cb), 0)
        if not found:
            return False
        hwnd = found[0]
        # 还原最小化（SW_RESTORE=9），再置前
        u32.ShowWindow(hwnd, 9)
        # 允许前台切换（规避前台锁）
        u32.keybd_event(0x12, 0, 0, 0)      # 模拟 Alt 键，解除前台限制
        u32.keybd_event(0x12, 0, 2, 0)
        u32.SetForegroundWindow(hwnd)
        return True
    except Exception:
        return False


def open_admin_page(port, query="", known_open=None):
    """打开管理页；页面已经开着就把浏览器窗口带到前台，不再开新标签。

    判定依据：优先用 known_open（外部实例通过 /api/session 报告的 page_open，
    供"第二个实例双击"使用）；为 None 时用本进程的 page_is_open()（托盘/首次启动）。
    """
    already_open = known_open if known_open is not None else page_is_open()
    if not query and already_open:
        if _focus_page_window():
            log_line("管理页已开，聚焦浏览器窗口")
            return True
        # 聚焦失败（如浏览器窗口标题不含关键词）则退回正常打开，避免"没反应"
        log_line("管理页已开但聚焦失败，退回 webbrowser.open")
    try:
        time.sleep(0.2)
        return bool(webbrowser.open("http://127.0.0.1:%d/%s" % (port, query)))
    except Exception:
        return False


# ---- 托盘图标：ctypes 直调 Shell_NotifyIcon，零第三方依赖 -----------------
# 绿色软件没有开始菜单，托盘就是它的入口：打开管理页 / 复制地址 / 重置密码 /
# 移除防火墙规则 / 退出。有了它，停止共享.bat 只留作兜底。
WM_TRAY_CALLBACK = 0x0400 + 128
ID_TRAY = 1
MENU_OPEN, MENU_COPY, MENU_RESET, MENU_FW, MENU_EXIT = 2001, 2002, 2003, 2004, 2005
NIM_ADD, NIM_DELETE = 0, 2
NIF_MESSAGE, NIF_ICON, NIF_TIP = 0x1, 0x2, 0x4
MF_SEPARATOR = 0x0800
TPM_RIGHTBUTTON, TPM_RETURNCMD = 0x0002, 0x0100
TRAY = {"hwnd": None, "icon": None, "alive": False, "port": 0, "url": ""}


def _icon_dib(size=32):
    """画一个图标：圆角方块 + 三个点的"分享"符号。纯像素计算，无外部资源。

    返回 BITMAPINFOHEADER + BGRA 像素 + AND 掩码，即 .ico 里图像本体。
    """
    bg = (40, 108, 232)
    s = float(size)
    margin, radius = s * 0.045, s * 0.22

    def in_square(x, y):
        x0, y0, x1, y1 = margin, margin, s - margin, s - margin
        cx = min(max(x, x0 + radius), x1 - radius)
        cy = min(max(y, y0 + radius), y1 - radius)
        return (x - cx) ** 2 + (y - cy) ** 2 <= radius * radius

    dots = ((s * 0.33, s * 0.31), (s * 0.67, s * 0.31), (s * 0.50, s * 0.69))
    dr = s * 0.105
    lw = s * 0.062

    def seg_dist(x, y, ax, ay, bx, by):
        vx, vy = bx - ax, by - ay
        t = ((x - ax) * vx + (y - ay) * vy) / (vx * vx + vy * vy)
        t = 0.0 if t < 0 else (1.0 if t > 1 else t)
        dx, dy = x - (ax + t * vx), y - (ay + t * vy)
        return (dx * dx + dy * dy) ** 0.5

    def in_glyph(x, y):
        for cx, cy in dots:
            if (x - cx) ** 2 + (y - cy) ** 2 <= dr * dr:
                return True
        return (seg_dist(x, y, dots[0][0], dots[0][1], dots[2][0], dots[2][1]) <= lw
                or seg_dist(x, y, dots[1][0], dots[1][1], dots[2][0], dots[2][1]) <= lw)

    ss = 3
    rows = []
    for py in range(size - 1, -1, -1):        # .ico 是自下而上存的
        row = bytearray()
        for px in range(size):
            hit = glyph = 0
            for sy in range(ss):
                for sx in range(ss):
                    x = px + (sx + 0.5) / ss
                    y = py + (sy + 0.5) / ss
                    if in_square(x, y):
                        hit += 1
                        if in_glyph(x, y):
                            glyph += 1
            if hit:
                cov = hit / float(ss * ss)
                g = glyph / float(hit)
                r = int(bg[0] + (255 - bg[0]) * g)
                gg = int(bg[1] + (255 - bg[1]) * g)
                b = int(bg[2] + (255 - bg[2]) * g)
                row += bytes((b, gg, r, int(255 * cov)))
            else:
                row += b"\x00\x00\x00\x00"
        rows.append(bytes(row))
    pixels = b"".join(rows)
    mask = bytes((size + 7) // 8) * size
    header = struct.pack("<IiiHHIIiiII", 40, size, size * 2, 1, 32, 0,
                         len(pixels), 0, 0, 0, 0)
    return header + pixels + mask


def make_icon_ico():
    """打包用的 .ico：ICONDIR + 一张 32×32 图像。构建脚本会把它写成 轻享.ico。"""
    dib = _icon_dib(32)
    entry = struct.pack("<BBBBHHII", 32, 32, 0, 0, 1, 32, len(dib), 22)
    return struct.pack("<HHH", 0, 1, 1) + entry + dib


def _tray_icon_handle():
    if not (IS_WINDOWS and ctypes):
        return 0
    u32 = ctypes.windll.user32
    try:
        u32.CreateIconFromResourceEx.restype = wintypes.HICON
        u32.CreateIconFromResourceEx.argtypes = [ctypes.c_char_p, wintypes.DWORD, wintypes.BOOL,
                                                 wintypes.DWORD, ctypes.c_int, ctypes.c_int,
                                                 wintypes.UINT]
        dib = _icon_dib(32)
        h = u32.CreateIconFromResourceEx(dib, len(dib), True, 0x00030000, 0, 0, 0)
        if h:
            return h
    except Exception:
        pass
    try:
        u32.LoadIconW.restype = wintypes.HICON
        return u32.LoadIconW(None, ctypes.cast(32512, wintypes.LPCWSTR))   # IDI_APPLICATION
    except Exception:
        return 0


_WIN32_READY = {"ok": False}


def _init_win32():
    """显式声明原型：x64 上不声明参数类型，句柄会被当成 32 位整数截断。"""
    if _WIN32_READY["ok"] or not (IS_WINDOWS and ctypes):
        return
    u32 = ctypes.windll.user32
    u32.DefWindowProcW.restype = ctypes.c_ssize_t
    u32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    u32.CreateWindowExW.restype = wintypes.HWND
    u32.CreateWindowExW.argtypes = [
        wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID]
    u32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND,
                                wintypes.UINT, wintypes.UINT]
    u32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
    u32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
    u32.DestroyWindow.argtypes = [wintypes.HWND]
    u32.DestroyIcon.argtypes = [wintypes.HICON]
    u32.PostQuitMessage.argtypes = [ctypes.c_int]
    u32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    u32.CreatePopupMenu.restype = wintypes.HMENU
    u32.AppendMenuW.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR]
    u32.TrackPopupMenu.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_int, ctypes.c_int,
                                   ctypes.c_int, wintypes.HWND, wintypes.LPVOID]
    u32.TrackPopupMenu.restype = ctypes.c_int
    u32.SetForegroundWindow.argtypes = [wintypes.HWND]
    u32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
    u32.DestroyMenu.argtypes = [wintypes.HMENU]
    u32.FindWindowW.restype = wintypes.HWND
    u32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
    _WIN32_READY["ok"] = True


def copy_text(text):
    """复制到剪贴板（托盘菜单用，不依赖任何第三方库）。"""
    if not (IS_WINDOWS and ctypes):
        return False
    try:
        k32, u32 = ctypes.windll.kernel32, ctypes.windll.user32
        if not u32.OpenClipboard(None):
            return False
        try:
            u32.EmptyClipboard()
            buf = ctypes.create_unicode_buffer(text)
            h = k32.GlobalAlloc(0x0042, ctypes.sizeof(buf))
            if not h:
                return False
            p = k32.GlobalLock(h)
            ctypes.memmove(p, buf, ctypes.sizeof(buf))
            k32.GlobalUnlock(h)
            u32.SetClipboardData(13, h)      # CF_UNICODETEXT
            return True
        finally:
            u32.CloseClipboard()
    except Exception:
        return False


def _tray_menu(hwnd):
    """右键菜单。TrackPopupMenu 直接返回被点的 id，省掉 WM_COMMAND 分支。"""
    _init_win32()
    u32 = ctypes.windll.user32
    menu = u32.CreatePopupMenu()
    if not menu:
        return
    try:
        u32.AppendMenuW(menu, 0, MENU_OPEN, "打开管理页")
        u32.AppendMenuW(menu, 0, MENU_COPY, "复制局域网地址")
        u32.AppendMenuW(menu, 0, MENU_RESET, "重置管理员密码")
        u32.AppendMenuW(menu, MF_SEPARATOR, 0, "")
        u32.AppendMenuW(menu, 0, MENU_FW, "移除防火墙规则")
        u32.AppendMenuW(menu, MF_SEPARATOR, 0, "")
        u32.AppendMenuW(menu, 0, MENU_EXIT, "退出轻享")
        pt = wintypes.POINT()
        u32.GetCursorPos(ctypes.byref(pt))
        u32.SetForegroundWindow(hwnd)
        u32.PostMessageW(hwnd, 0, 0, 0)      # 让菜单在点击别处时能正常消失
        cmd = u32.TrackPopupMenu(menu, TPM_RIGHTBUTTON | TPM_RETURNCMD,
                                 pt.x, pt.y, 0, hwnd, None)
    finally:
        u32.DestroyMenu(menu)
    if cmd == MENU_OPEN:
        open_admin_page(TRAY["port"], "")
    elif cmd == MENU_COPY:
        copy_text(TRAY["url"])
    elif cmd == MENU_RESET:
        threading.Thread(target=_tray_reset_password, daemon=True).start()
    elif cmd == MENU_FW:
        threading.Thread(target=_tray_remove_firewall, daemon=True).start()
    elif cmd == MENU_EXIT:
        log_line("托盘菜单：退出轻享")
        request_shutdown("托盘退出")


def _tray_reset_password():
    pw = gen_password()
    try:
        set_admin_password(pw)
    except Exception as e:
        msgbox("重置密码失败：%s" % e, icon=0x10)
        return
    write_initial_password(pw)
    msgbox("管理员密码已重置为：\n\n    %s\n\n"
           "手机 / 远程访问用它登录；本机打开管理页不用密码。\n"
           "这个密码也写在了 data\\初始密码.txt。" % pw)


def _tray_remove_firewall():
    if not fw_present():
        msgbox("当前没有需要移除的防火墙规则。")
        return
    if fw_remove():
        FW_STATE.update({"ok": False, "msg": "已移除规则", "port": FW_STATE.get("port", 0)})
        msgbox("防火墙规则已移除。\n同事将无法再访问；下次启动会重新询问是否放行。")
    else:
        msgbox("没能移除规则（可能取消了管理员授权）。", icon=0x30)


def tray_start(port, url):
    """起一个后台线程跑托盘消息循环。失败不影响主服务。"""
    if not (IS_WINDOWS and ctypes and wintypes):
        return False
    TRAY["port"], TRAY["url"] = port, url
    t = threading.Thread(target=_tray_run, name="tray", daemon=True)
    t.start()
    for _ in range(20):                      # 等它建好窗口，最多 2 秒
        if TRAY["alive"]:
            return True
        time.sleep(0.1)
    return bool(TRAY["alive"])


def tray_stop():
    hwnd = TRAY.get("hwnd")
    if not (IS_WINDOWS and ctypes and hwnd):
        return
    u32 = ctypes.windll.user32
    try:
        nid = _tray_nid(hwnd)
        ctypes.windll.shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nid))
        # 窗口必须在创建它的线程里销毁：这里只投递 WM_CLOSE，让托盘线程自己收尾
        u32.PostMessageW(hwnd, 0x0010, 0, 0)
    except Exception:
        pass
    TRAY.update({"hwnd": None, "alive": False})


def _tray_nid(hwnd):
    class NOTIFYICONDATAW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD), ("hWnd", wintypes.HWND), ("uID", wintypes.UINT),
            ("uFlags", wintypes.UINT), ("uCallbackMessage", wintypes.UINT),
            ("hIcon", wintypes.HICON), ("szTip", wintypes.WCHAR * 128),
            ("dwState", wintypes.DWORD), ("dwStateMask", wintypes.DWORD),
            ("szInfo", wintypes.WCHAR * 256), ("uVersion", wintypes.UINT),
            ("szInfoTitle", wintypes.WCHAR * 64), ("dwInfoFlags", wintypes.DWORD),
            ("guidItem", ctypes.c_byte * 16), ("hBalloonIcon", wintypes.HICON),
        ]

    nid = NOTIFYICONDATAW()
    nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
    nid.hWnd = hwnd
    nid.uID = ID_TRAY
    nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
    nid.uCallbackMessage = WM_TRAY_CALLBACK
    nid.hIcon = TRAY.get("icon") or 0
    tip = "%s v%s  %s" % (PRODUCT, VERSION, TRAY.get("url", ""))
    nid.szTip = tip[:127]
    return nid


def _tray_run():
    if not (IS_WINDOWS and ctypes and wintypes):
        return
    _init_win32()
    u32 = ctypes.windll.user32
    k32 = ctypes.windll.kernel32
    WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT,
                                 wintypes.WPARAM, wintypes.LPARAM)

    def on_message(hwnd, msg, wp, lp):
        try:
            if msg == WM_TRAY_CALLBACK:
                if lp == 0x0202:                 # 左键：打开管理页
                    open_admin_page(TRAY["port"], "")
                elif lp == 0x0205:               # 右键：菜单
                    _tray_menu(hwnd)
                return 0
            if msg == 0x0002:                    # WM_DESTROY
                u32.PostQuitMessage(0)
                return 0
        except Exception:
            log_line("托盘回调异常：%s" % traceback.format_exc(limit=2))
        return u32.DefWindowProcW(hwnd, msg, wp, lp)

    class WNDCLASSW(ctypes.Structure):
        _fields_ = [("style", wintypes.UINT), ("lpfnWndProc", WNDPROC),
                    ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
                    ("hInstance", wintypes.HINSTANCE), ("hIcon", wintypes.HICON),
                    ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HBRUSH),
                    ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR)]

    proc = WNDPROC(on_message)
    hinst = k32.GetModuleHandleW(None)
    cls = "QingXiangTrayWnd"
    wc = WNDCLASSW()
    wc.lpfnWndProc = proc
    wc.hInstance = hinst
    wc.lpszClassName = cls
    hwnd = 0
    try:
        u32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
        u32.RegisterClassW(ctypes.byref(wc))
    except Exception:
        pass
    try:
        # 防重复：本进程已有托盘窗口就不要再建一个（多出来的图标只能等鼠标划过才消失）
        if u32.FindWindowW(cls, None):
            log_line("托盘窗口已存在，跳过重复创建")
            return
    except Exception:
        pass
    try:
        hwnd = u32.CreateWindowExW(0, cls, PRODUCT, 0, 0, 0, 0, 0,
                                   None, None, hinst, None)
    except Exception:
        hwnd = 0
    if not hwnd:
        log_line("托盘窗口创建失败，跳过托盘")
        return
    TRAY["hwnd"] = hwnd
    TRAY["icon"] = _tray_icon_handle()
    try:
        if not ctypes.windll.shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(_tray_nid(hwnd))):
            log_line("托盘图标添加失败（可能被系统策略禁用）")
            TRAY["alive"] = False
            return
    except Exception:
        TRAY["alive"] = False
        return
    TRAY["alive"] = True
    log_line("托盘图标已就绪")
    msg = wintypes.MSG()
    while u32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
        u32.TranslateMessage(ctypes.byref(msg))
        u32.DispatchMessageW(ctypes.byref(msg))


def request_shutdown(reason=""):
    """优雅退出：关服务 → 清托盘 → 清 PID → 释放互斥量（顺序不能乱）。"""
    global RUNNING_SERVER
    try:
        srv, RUNNING_SERVER = RUNNING_SERVER, None
        if srv:
            srv.shutdown()
        else:
            os._exit(0)
    except Exception:
        pass




# ---- 命令行入口：--share / 拖文件夹到 exe --------------------------------
def parse_share_arg(argv):
    """返回 None（没带参数）/ ""（带了但没给路径）/ 路径字符串。"""
    for i, a in enumerate(argv):
        if a == "--share":
            return argv[i + 1] if i + 1 < len(argv) else ""
        if a.startswith("--share="):
            return a.split("=", 1)[1]
    for a in argv:
        if a.startswith("-"):
            continue
        try:
            if os.path.isdir(a) or os.path.isfile(a):
                return a
        except OSError:
            pass
    return None


def init_db(retries=5):
    """建表 / 补列 / 建默认账号。

    连点程序图标时会有多个进程同时初始化：journal_mode 切换这类操作可能瞬时
    拿不到锁，所以失败要重试，不能一次 OperationalError 就判定"启动失败"。
    """
    global DB
    last = None
    for attempt in range(retries):
        try:
            DB = sqlite3.connect(DB_PATH, check_same_thread=False, timeout=10)
            DB.row_factory = sqlite3.Row
            DB.execute("PRAGMA busy_timeout=10000")
            DB.execute("PRAGMA journal_mode=WAL")
            DB.execute("PRAGMA synchronous=NORMAL")
            _init_db_schema()
            return
        except sqlite3.OperationalError as e:
            last = e
            try:
                if DB:
                    DB.close()
            except Exception:
                pass
            DB = None
            time.sleep(0.3 * (attempt + 1))
    raise last


def _init_db_schema():
    with LOCK:
        DB.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL UNIQUE,
                pass_hash TEXT NOT NULL,
                perm_read INTEGER NOT NULL DEFAULT 1,
                perm_upload INTEGER NOT NULL DEFAULT 0,
                perm_rename INTEGER NOT NULL DEFAULT 0,
                perm_delete INTEGER NOT NULL DEFAULT 0,
                is_admin INTEGER NOT NULL DEFAULT 0,
                disabled INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS sessions (
                token TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL,
                created_at INTEGER NOT NULL,
                last_seen INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts TEXT NOT NULL,
                ip TEXT NOT NULL,
                username TEXT NOT NULL,
                method TEXT NOT NULL,
                path TEXT NOT NULL,
                status INTEGER NOT NULL,
                action TEXT NOT NULL,
                detail TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_logs_ts ON logs(ts DESC);
            CREATE TABLE IF NOT EXISTS login_tokens (
                token TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL,
                expires INTEGER NOT NULL
            );
            """
        )
        cols = [r["name"] for r in DB.execute("PRAGMA table_info(users)").fetchall()]
        if "dav_ha1" not in cols:
            DB.execute("ALTER TABLE users ADD COLUMN dav_ha1 TEXT")
        if "expires_at" not in cols:
            # 接入脚本生成的临时访客账号：到点自动消失，不在用户管理里长期堆着
            DB.execute("ALTER TABLE users ADD COLUMN expires_at INTEGER")
        count = DB.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        if count == 0:
            # 初始口令随机，不再固定 admin/admin123；明文写一份到 data\初始密码.txt，
            # 改密即删。本机免密后，这个密码只用于手机/远程登录与 WebDAV 映射。
            pw = gen_password()
            salt, hashed = hash_password(pw)
            cur = DB.execute(
                """INSERT OR IGNORE INTO users
                   (username, pass_hash, dav_ha1, perm_read, perm_upload, perm_rename, perm_delete, is_admin, created_at)
                   VALUES (?,?,?,1,1,1,1,1,?)""",
                ("admin", "%s$%s" % (salt, hashed), dav_ha1("admin", pw), now_str()),
            )
            if cur.rowcount:
                write_initial_password(pw)
                log_line("已生成随机管理员口令（见 data\\初始密码.txt）")
        else:
            # 旧库升级：只在"没有 WebDAV 凭据且密码仍是 admin123"时补 HA1。
            # 之前无条件写 admin123 的 HA1，会把改过密码的用户映射盘弄坏。
            row = DB.execute("SELECT pass_hash, dav_ha1 FROM users WHERE username='admin'").fetchone()
            if row and not row["dav_ha1"] and verify_password("admin123", row["pass_hash"]):
                DB.execute("UPDATE users SET dav_ha1=? WHERE username='admin'",
                           (dav_ha1("admin", "admin123"),))
        DB.execute("DELETE FROM users WHERE expires_at IS NOT NULL AND expires_at < ?",
                   (int(time.time()),))
        DB.execute("DELETE FROM login_tokens WHERE expires < ?", (int(time.time()),))
        DB.commit()


def hash_password(password, salt=None):
    salt = salt or secrets.token_hex(16)
    hashed = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), 120000).hex()
    return salt, hashed


def verify_password(password, stored):
    try:
        salt, hashed = stored.split("$", 1)
    except ValueError:
        return False
    _, calc = hash_password(password, salt)
    return hmac.compare_digest(calc, hashed)


def md5_hex(text):
    return hashlib.md5(text.encode("utf-8")).hexdigest()


def dav_ha1(username, password):
    """Digest 认证所需的 HA1：MD5(username:realm:password)"""
    return md5_hex("%s:%s:%s" % (username, DAV_REALM, password))


# ---- 会话与一次性令牌 ------------------------------------------------------
def create_session(user_id):
    token = secrets.token_urlsafe(32)
    now = int(time.time())
    with LOCK:
        DB.execute("DELETE FROM sessions WHERE last_seen < ?", (now - SESSION_TTL,))
        DB.execute("INSERT INTO sessions (token,user_id,created_at,last_seen) VALUES (?,?,?,?)",
                   (token, user_id, now, now))
        DB.commit()
    return token


def make_login_token(user_id, ttl=LOGIN_TOKEN_TTL):
    """接入脚本里的免密入口：一次性，默认 10 分钟有效。"""
    tok = secrets.token_urlsafe(18)
    with LOCK:
        DB.execute("INSERT INTO login_tokens (token,user_id,expires) VALUES (?,?,?)",
                   (tok, user_id, int(time.time()) + ttl))
        DB.commit()
    return tok


def make_permanent_token(user_id):
    """长期免密入口：expires=0 表示永久有效，不消费、不失效。

    供同事桌面的 .desktop 图标长期免密登录用。token 明文写进接入文件里，
    因此只允许绑定普通账号（调用方已校验非 admin）。撤销方式：删除/停用
    该账号，或下次生成时换新 token 覆盖。
    """
    tok = secrets.token_urlsafe(24)
    with LOCK:
        # 一个账号只保留一个永久 token，重复生成即覆盖旧值
        DB.execute("DELETE FROM login_tokens WHERE user_id=? AND expires=0", (user_id,))
        DB.execute("INSERT INTO login_tokens (token,user_id,expires) VALUES (?,?,0)",
                   (tok, user_id))
        DB.commit()
    return tok


def consume_login_token(tok):
    """校验免密 token。永久 token（expires=0）不删除、不失效；
    一次性 token 取到就删（无论是否过期）。返回用户行或 None。"""
    if not tok:
        return None
    with LOCK:
        row = DB.execute("SELECT user_id, expires FROM login_tokens WHERE token=?", (tok,)).fetchone()
        # 永久 token：留在库里继续可用
        if row and row["expires"] == 0:
            return DB.execute("SELECT * FROM users WHERE id=? AND disabled=0", (row["user_id"],)).fetchone()
        # 一次性 token：用后即删
        DB.execute("DELETE FROM login_tokens WHERE token=?", (tok,))
        DB.commit()
    if not row or row["expires"] < int(time.time()):
        return None
    with LOCK:
        return DB.execute("SELECT * FROM users WHERE id=? AND disabled=0", (row["user_id"],)).fetchone()


def create_access_account(ttl=24 * 3600):
    """给"同事接入脚本"用的临时账号：读 + 上传，到点自动消失。

    这样脚本里可以直接写死账号密码，同事双击后一个字都不用输；
    也不会把管理员密码发到别人电脑上。
    """
    name = "share-" + secrets.token_hex(2)
    pw = gen_password(8)
    salt, hashed = hash_password(pw)
    now = int(time.time())
    with LOCK:
        DB.execute("DELETE FROM users WHERE expires_at IS NOT NULL AND expires_at < ?", (now,))
        DB.execute(
            """INSERT INTO users (username,pass_hash,dav_ha1,perm_read,perm_upload,
               perm_rename,perm_delete,is_admin,disabled,created_at,expires_at)
               VALUES (?,?,?,1,1,0,0,0,0,?,?)""",
            (name, "%s$%s" % (salt, hashed), dav_ha1(name, pw), now_str(), now + ttl),
        )
        DB.commit()
    return name, pw


def prepare_access_user(user_id):
    """把接入脚本绑到一个**已有账号**上。

    为什么必须重置密码：Windows 映射盘走 WebDAV Basic/Digest，脚本里必须有明文
    凭据才能 `net use` 成功。账号密码存的是 hash，取不回来，所以这里给它换一个新的
    一次性密码（旧密码随即失效，但已经登录的会话不受影响）。

    admin 不允许拿来发脚本——那是把管理员权限打包送人。
    """
    with LOCK:
        row = DB.execute("SELECT * FROM users WHERE id=? AND disabled=0", (int(user_id),)).fetchone()
    if not row:
        raise HTTPError(404, "账号不存在或已停用")
    if row["is_admin"]:
        raise HTTPError(400, "管理员账号不要发给同事，请用普通账号")
    pw = gen_password(8)
    salt, hashed = hash_password(pw)
    with LOCK:
        DB.execute("UPDATE users SET pass_hash=?, dav_ha1=? WHERE id=?",
                   ("%s$%s" % (salt, hashed), dav_ha1(row["username"], pw), row["id"]))
        DB.commit()
    return row["username"], pw, row["id"]


def public_user(row):
    d = {
        "id": row["id"],
        "username": row["username"],
        "perm_read": bool(row["perm_read"]),
        "perm_upload": bool(row["perm_upload"]),
        "perm_rename": bool(row["perm_rename"]),
        "perm_delete": bool(row["perm_delete"]),
        "is_admin": bool(row["is_admin"]),
        "disabled": bool(row["disabled"]),
        "created_at": row["created_at"],
    }
    try:
        d["expires_at"] = row["expires_at"]
    except (IndexError, KeyError):
        d["expires_at"] = None
    return d


def local_admin_row():
    """本机免密用：回环地址直接视作管理员（本机 = 信任边界）。

    坐在电脑前的人本来就能打开 data\\share 读写、也能直接删库，所以回环免密
    不降低实际安全性；换来的是"管理员永远不会遇到忘记密码"。
    """
    if not CONFIG.get("local_login", True) or DB is None:
        return None
    try:
        with LOCK:
            return DB.execute(
                "SELECT * FROM users WHERE username='admin' AND disabled=0").fetchone()
    except sqlite3.Error:
        return None


def format_size(n):
    for unit in ["B", "KB", "MB", "GB", "TB"]:
        if n < 1024:
            return "%.1f %s" % (n, unit) if unit != "B" else "%d B" % n
        n /= 1024.0
    return "%.1f TB" % n


def safe_rel(rel):
    """把 URL 相对路径转成共享根内的绝对路径，阻止穿越。"""
    rel = (rel or "").replace("\\", "/")
    parts = [p for p in rel.split("/") if p and p not in (".", "..") and "\x00" not in p]
    root = share_root()
    target = os.path.realpath(os.path.join(root, *parts))
    if target != root and not target.startswith(root + os.sep):
        raise HTTPError(403, "禁止访问该路径")
    return target, parts


def split_name_ext(name):
    """拆分文件主名与后缀（后缀含点）。以点开头或末尾带点的名字视为无后缀。"""
    i = name.rfind(".")
    if i <= 0 or i == len(name) - 1:
        return name, ""
    return name[:i], name[i:]


def file_etag(path, st=None):
    """稳定 ETag：mtime + size，目录 size 记 0。"""
    try:
        st = st or os.stat(path)
    except OSError:
        return None
    size = 0 if os.path.isdir(path) else st.st_size
    return '"%x-%x"' % (int(st.st_mtime), int(size))


def parse_range(header, size):
    """解析单区间 Range，返回 (start, end)；None 表示按全量。"""
    if not header or not header.startswith("bytes="):
        return None
    spec = header[6:].strip()
    if "," in spec:  # 多区间不做 multipart，退化为全量
        return None
    spec = spec.strip()
    if spec.startswith("-"):
        try:
            n = int(spec[1:])
        except ValueError:
            return None
        if n <= 0:
            return "invalid"
        start, end = max(0, size - n), size - 1
    else:
        parts = spec.split("-", 1)
        try:
            start = int(parts[0]) if parts[0] else 0
            end = int(parts[1]) if len(parts) > 1 and parts[1] else size - 1
        except ValueError:
            return None
    if start >= size:
        return "invalid"
    end = min(end, size - 1)
    if end < start:
        return None
    return (start, end)


def unique_path(path):
    if not os.path.exists(path):
        return path
    base, ext = os.path.splitext(path)
    i = 1
    while True:
        cand = "%s_%d%s" % (base, i, ext)
        if not os.path.exists(cand):
            return cand
        i += 1


def is_tmp_name(name):
    """上传中的临时文件对用户透明：列表、WebDAV、下载都看不到。"""
    return name.startswith(TMP_PREFIX)


# ---------------------------------------------------------------------------
# 删除保护：共享文件一律移入本机 Windows 回收站（2026-12-23 误删事故后新增）
#
# 约定：
#   - 无论谁删（本机管理员、同事、WebDAV），网页/WebDAV 删除共享内容都调用
#     recycle_one()：SHFileOperationW + FOF_ALLOWUNDO 把文件/文件夹移入主机回收站，
#     可在资源管理器回收站里「还原」；不再直接 os.remove / shutil.rmtree。
#   - 只有确认已经进了回收站才算删除成功；非固定磁盘、回收站被关闭、内容超过该盘
#     回收站容量上限、文件被占用等情况一律返回失败原因，绝不静默改为永久删除。
#   - 程序自己的临时文件（.qs~tmp_* 上传中间文件、分块目录、打包 zip）仍走
#     _drop / rmtree 直接清理，不污染回收站。
# ---------------------------------------------------------------------------
FO_DELETE = 3
FOF_SILENT = 0x0004
FOF_NOCONFIRMATION = 0x0010
FOF_ALLOWUNDO = 0x0040
FOF_NOERRORUI = 0x0400
DRIVE_FIXED = 3
RECYCLE_MARGIN = 1024 * 1024   # 容量判断留 1 MB 余量：宁可拒绝，也不让系统静默永久删除

if IS_WINDOWS and ctypes is not None and wintypes is not None:
    class _SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [
            ("hwnd", wintypes.HWND),
            ("wFunc", wintypes.UINT),
            ("pFrom", wintypes.LPCWSTR),
            ("pTo", wintypes.LPCWSTR),
            ("fFlags", ctypes.c_ushort),
            ("fAnyOperationsAborted", wintypes.BOOL),
            ("hNameMappings", ctypes.c_void_p),
            ("lpszProgressTitle", wintypes.LPCWSTR),
        ]


def _recycle_drive_root(path):
    """本机盘符根（如 E:\\）；UNC/相对盘符返回空串。"""
    drive = os.path.splitdrive(os.path.abspath(path))[0]
    if re.match(r"^[A-Za-z]:$", drive or ""):
        return drive.upper() + "\\"
    return ""


def _recycle_tree_size(path):
    """估算进回收站占用的空间：按 4KB 簇向上取整，忽略上传临时文件。"""
    def one(p):
        try:
            return ((os.path.getsize(p) + 4095) // 4096) * 4096
        except OSError:
            return 0
    if os.path.isdir(path):
        total = 4096
        for folder, dirs, files in os.walk(path):
            total += 4096 * len(dirs)
            for fn in files:
                if not is_tmp_name(fn):
                    total += one(os.path.join(folder, fn))
        return total
    return one(path)


def _recycle_policy(path):
    """查当前用户该磁盘的回收站设置，返回 (容量上限字节, 拒绝原因)。

    上限 <=0 表示注册表未配置上限（跳过容量判断）；原因非空表示回收站不可用。
    读不到注册表/非 Windows 不在这里报错，由 recycle_one 兜底。
    """
    try:
        import winreg
    except Exception:
        return 0, ""
    # 组策略「不将文件移到回收站」
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, r"Software\Microsoft\Windows\CurrentVersion\Policies\Explorer") as k:
                v, _ = winreg.QueryValueEx(k, "NoRecycleFiles")
                if int(v):
                    return 0, "系统策略已关闭回收站（不将文件移到回收站），已取消删除"
        except (OSError, ValueError):
            pass
    root = _recycle_drive_root(path)
    if not root:
        return 0, ""
    # 卷 GUID → HKCU\...\BitBucket\Volume\{GUID} 下的 MaxCapacity(MB) / NukeOnDelete
    guid = ""
    try:
        buf = ctypes.create_unicode_buffer(128)
        if ctypes.windll.kernel32.GetVolumeNameForVolumeMountPointW(root, buf, 128):
            m = re.search(r"\{([0-9a-fA-F-]+)\}", buf.value)
            if m:
                guid = m.group(0).lower()   # 保留花括号，注册表键名是 {GUID}
    except Exception:
        pass
    if not guid:
        return 0, ""
    max_mb, nuke = 0, 0
    try:
        sub = r"Software\Microsoft\Windows\CurrentVersion\Explorer\BitBucket\Volume" + "\\" + guid
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, sub) as k:
            try:
                max_mb = int(winreg.QueryValueEx(k, "MaxCapacity")[0])
            except (OSError, ValueError):
                max_mb = 0
            try:
                nuke = int(winreg.QueryValueEx(k, "NukeOnDelete")[0])
            except (OSError, ValueError):
                nuke = 0
    except OSError:
        pass
    if nuke:
        return 0, "本机回收站已关闭（勾选了「不将文件移到回收站」），已取消删除"
    if max_mb > 0:
        return max_mb * 1024 * 1024, ""
    # 该卷没有 MaxCapacity 记录（新用户配置可能还没写过）：按约 5% 盘容量保守估算，
    # 宁可多拦一次，也不让超过回收站上限的文件被系统静默永久删除。
    try:
        total = shutil.disk_usage(root).total
    except OSError:
        total = 0
    return (int(total * 0.05) if total > 0 else 0), ""


def recycle_one(path):
    """把单个文件/文件夹移入本机回收站。返回 (是否成功, 失败原因)。

    失败时原文件保持不动；绝不退化为 os.remove / rmtree 永久删除。
    """
    if not IS_WINDOWS or ctypes is None or wintypes is None:
        return False, "仅 Windows 支持回收站，已取消删除"
    if not os.path.lexists(path):
        return False, "文件不存在或已被移走"
    root = _recycle_drive_root(path)
    if not root:
        return False, "该位置不是本机磁盘目录，无法移入回收站，已取消删除"
    try:
        dtype = ctypes.windll.kernel32.GetDriveTypeW(root)
    except Exception:
        dtype = 0
    if dtype != DRIVE_FIXED:
        return False, "共享位置不在本机固定磁盘（U 盘/移动硬盘/网络位置），无法移入回收站，已取消删除"
    max_bytes, reason = _recycle_policy(path)
    if reason:
        return False, reason
    need = _recycle_tree_size(path)
    if max_bytes and need + RECYCLE_MARGIN > max_bytes:
        return False, ("内容大小约 %s，超过本机回收站容量上限 %s，未删除；"
                       "请在回收站属性里调大该磁盘的容量上限后再删"
                       % (format_size(need), format_size(max_bytes)))
    shell32 = ctypes.windll.shell32
    ole32 = ctypes.windll.ole32
    shell32.SHFileOperationW.argtypes = [ctypes.POINTER(_SHFILEOPSTRUCTW)]
    shell32.SHFileOperationW.restype = ctypes.c_int
    inited = False
    try:
        # SHFileOperation 在 STA 线程里最稳；请求线程默认未初始化 COM
        hr = ole32.CoInitializeEx(None, 0x2)   # COINIT_APARTMENTTHREADED
        if hr in (0, 1):
            inited = True
    except Exception:
        pass
    try:
        # pFrom 必须以双 NUL 结尾
        buf = ctypes.create_unicode_buffer(path + "\x00")
        op = _SHFILEOPSTRUCTW()
        op.hwnd = None
        op.wFunc = FO_DELETE
        op.pFrom = ctypes.cast(buf, wintypes.LPCWSTR)
        op.pTo = None
        op.fFlags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_NOERRORUI | FOF_SILENT
        res = shell32.SHFileOperationW(ctypes.byref(op))
        aborted = bool(op.fAnyOperationsAborted)
    except Exception as e:
        return False, "移入回收站失败：%s" % e
    finally:
        if inited:
            try:
                ole32.CoUninitialize()
            except Exception:
                pass
    if res == 0 and not aborted and not os.path.lexists(path):
        return True, ""
    if not os.path.lexists(path):
        # 路径已不在但 API 返回异常：不能断定已进回收站，让用户去确认
        return False, "移入回收站状态异常（错误码 %#x），请到本机回收站确认" % res
    if res in (32, 33):
        return False, "文件正被其他程序使用，请关闭后重试"
    if res == 5:
        return False, "没有删除权限"
    if res == 0x78 or aborted:
        return False, "移入回收站被取消，文件未删除"
    if res == 0:
        return False, "文件未能移入回收站，未删除"
    return False, "移入回收站失败（错误码 %#x），文件未删除" % res


def normalize_upload_rel(name):
    """把浏览器文件名规范成共享目录内的相对路径（支持文件夹上传）。"""
    parts = []
    for p in (name or "").replace("\\", "/").split("/"):
        p = p.strip()
        if not p or p in (".", "..") or "\x00" in p:
            continue
        if re.match(r"^[A-Za-z]:$", p):
            continue
        parts.append(p)
    return "/".join(parts[:16])


def ensure_writable_dir(path):
    """校验目录存在且可写，返回规范化绝对路径。"""
    path = os.path.abspath(path)
    if os.path.dirname(path) == path or re.match(r"^[A-Za-z]:\\?$", path):
        raise HTTPError(400, "不能共享整个盘符，请选具体文件夹")
    try:
        os.makedirs(path, exist_ok=True)
    except OSError as e:
        raise HTTPError(400, "目录无法创建：%s" % e)
    if not os.path.isdir(path):
        raise HTTPError(400, "该路径不是文件夹")
    probe = os.path.join(path, TMP_PREFIX + "probe")
    try:
        with open(probe, "wb") as f:
            f.write(b"ok")
        os.remove(probe)
    except OSError:
        raise HTTPError(400, "该目录不可写，请换一个位置")
    return os.path.realpath(path)


class BoundedReader:
    """按 Content-Length 限流读请求体，支持回推，用于流式解析 multipart。"""

    def __init__(self, rfile, limit):
        self.rfile = rfile
        self.left = limit
        self.push = b""

    def _raw(self, n):
        if self.left <= 0:
            return b""
        data = self.rfile.read(min(n, self.left))
        self.left -= len(data)
        return data

    def read(self, n):
        if self.push:
            out, self.push = self.push[:n], self.push[n:]
            return out
        return self._raw(n)

    def peek(self, n):
        while len(self.push) < n:
            data = self._raw(65536)
            if not data:
                break
            self.push += data
        return self.push[:n]

    def readline(self, limit=8192):
        out = b""
        while len(out) < limit:
            if not self.push:
                self.push = self._raw(65536)
                if not self.push:
                    break
            idx = self.push.find(b"\n")
            if idx >= 0:
                out += self.push[:idx + 1]
                self.push = self.push[idx + 1:]
                return out
            out += self.push
            self.push = b""
        return out


def lan_ips():
    found = set()
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(0.3)
        s.connect(("223.5.5.5", 53))
        found.add(s.getsockname()[0])
        s.close()
    except Exception:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if not ip.startswith("127."):
                found.add(ip)
    except Exception:
        pass
    return sorted(found)


def windows_setup_script(ip, port, user, password, token, temp=True):
    """生成已填好地址**和账号**的 Windows 接入脚本。

    v1.2 起不再让同事手输账号密码：脚本里直接 cmdkey 写进去，双击 → 一次 UAC → 完成。
    temp=True 用 24 小时临时访客；temp=False 绑的是管理员建好的长期账号。
    浏览器侧还有一次性免密链接，连"账号是什么"都不用知道。
    """
    web = f"http://{ip}:{port}/"
    login = f"http://{ip}:{port}/api/token-login?k={token}"
    exp = "临时账号，24 小时后自动失效" if temp else "长期有效"
    return f"""@echo off
chcp 936 >nul 2>&1
title 轻享共享文件夹 - 入口文件
cd /d "%~dp0"

echo.
echo   ==========================================================
echo    轻享共享文件夹 - 入口文件（只需运行一次）
echo    服务器：{ip}   端口：{port}
echo    账号：{user}（{exp}，脚本已内置，不用记）
echo   ==========================================================
echo.

net session >nul 2>&1
if errorlevel 1 (
  echo   正在请求管理员权限，请点“是”...
  powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
  exit /b 0
)

echo   [1/4] 放行 WebDAV 访问 ...
reg add "HKLM\\SYSTEM\\CurrentControlSet\\Services\\WebClient\\Parameters" /v BasicAuthLevel /t REG_DWORD /d 2 /f >nul 2>&1
reg add "HKLM\\SYSTEM\\CurrentControlSet\\Services\\WebClient\\Parameters" /v FileSizeLimitInBytes /t REG_DWORD /d 4294967295 /f >nul 2>&1
sc config WebClient start= auto >nul 2>&1
net stop WebClient >nul 2>&1
net start WebClient >nul 2>&1

echo   [2/4] 写入访问凭据（已内置，无需手输）...
cmdkey /add:{ip}@{port} /user:{user} /pass:{password} >nul 2>&1
cmdkey /add:{ip}:{port} /user:{user} /pass:{password} >nul 2>&1
cmdkey /add:{ip} /user:{user} /pass:{password} >nul 2>&1

echo   [3/4] 映射为网络位置并生成桌面图标 ...
net use Z: {web} {password} /user:{user} /persistent:yes >nul 2>&1
if errorlevel 1 net use Y: {web} {password} /user:{user} /persistent:yes >nul 2>&1
powershell -NoProfile -ExecutionPolicy Bypass -Command "$N=-join ([char]0x8F7B,[char]0x4EAB,[char]0x5171,[char]0x4EAB,[char]0x6587,[char]0x4EF6,[char]0x5939); $t='{web}'; if(Test-Path 'Z:\\'){{$t='Z:\\'}} elseif(Test-Path 'Y:\\'){{$t='Y:\\'}}; $ws=New-Object -ComObject WScript.Shell; $s=$ws.CreateShortcut([Environment]::GetFolderPath('Desktop')+'\\'+$N+'.lnk'); $s.TargetPath=$t; $s.Description=$N; $s.Save()"

echo   [4/4] 打开 ...
echo.
echo   完成！以后双击桌面上的「轻享共享文件夹」即可。
echo   拖进去 = 上传给同事，拖出来 = 下载到本机。
echo.
if exist Z:\\ (
  explorer "Z:\\"
  goto :openweb
)
if exist Y:\\ (
  explorer "Y:\\"
  goto :openweb
)
:openweb
start "" "{login}"
timeout /t 5 >nul
exit /b 0
"""


def linux_setup_script(ip, port, user="", password="", token="", temp=True):
    """统信 UOS / 银河麒麟等 Linux 桌面的接入文件。

    教训：不能交付 .sh。UOS/麒麟的文件管理器把 .sh 默认关联到文本编辑器，
    双击只编辑不执行；且经浏览器/微信下载后可执行位必丢，直接 ./脚本 报
    Permission denied。所以这里直接交付一个 .desktop 文件——Linux 桌面原生
    快捷方式，用户把它放进桌面后，文件管理器识别它、双击即执行 Exec 命令，
    不涉及可执行位、不被当脚本打开。

    优先走浏览器免密入口（xdg-open http），不依赖 dav:// 挂载（UOS 常缺
    davfs2/gvfs，挂载失败报 Permission denied）。
    """
    web = f"http://{ip}:{port}/"
    login = f"{web}api/token-login?k={token}" if token else web
    exp = "24 小时后失效" if temp else "长期有效"
    return f"""[Desktop Entry]
Type=Application
Version=1.0
Name=轻享共享文件夹
Name[zh_CN]=轻享共享文件夹
Comment=双击打开轻享共享文件夹（{exp}）
Comment[zh_CN]=双击打开轻享共享文件夹（{exp}）
Exec=xdg-open "{login}"
Icon=folder
Terminal=false
Categories=Network;FileTransfer;
StartupNotify=false
"""


# ---------------------------------------------------------------------------
# HTTP 服务
# ---------------------------------------------------------------------------
class ShareServer(ThreadingHTTPServer):
    """单实例：Windows 上 SO_REUSEADDR 会让多进程抢同一端口，必须关掉。"""
    daemon_threads = True
    allow_reuse_address = False
    allow_reuse_port = False


class Handler(BaseHTTPRequestHandler):
    # HTTP Server 头必须是 ASCII，否则 http.server 写头时会抛 UnicodeEncodeError
    server_version = "Qingxiang/%s" % VERSION
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass  # 访问日志自己写进数据库

    # ---- 统一入口 ----------------------------------------------------------
    def _handle(self, method):
        self._status = 200
        self.action = "-"
        self.detail = ""
        self._user_cache = None
        self._head = (method == "HEAD")
        u = urllib.parse.urlsplit(self.path)
        self.route = urllib.parse.unquote(u.path)
        self.query = {k: v[0] for k, v in urllib.parse.parse_qs(u.query, keep_blank_values=True).items()}
        try:
            if method in DAV_METHODS:
                self._dav_handle(method)
            elif method in ("GET", "HEAD"):
                self._get()
            elif method == "POST":
                self._post()
            else:
                # 未知方法交 WebDAV 统一响应，避免 501 影响资源管理器
                self._dav_handle(method)
        except HTTPError as e:
            self._status = e.code
            if method in DAV_METHODS:
                self.send_dav_status(e.code)
            else:
                self.send_json({"ok": False, "error": e.reason}, e.code)
        except (BrokenPipeError, ConnectionResetError):
            self._status = 499
        except Exception as e:
            self._status = 500
            log_line("请求处理异常 %s %s: %s\n%s" % (self.command, self.route, e, traceback.format_exc()))
            try:
                if method in DAV_METHODS:
                    self.send_dav_status(500)
                else:
                    self.send_json({"ok": False, "error": "服务器内部错误：%s" % e}, 500)
            except Exception:
                pass
        finally:
            self.write_log()

    def do_GET(self):
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")

    def do_HEAD(self):
        self._handle("HEAD")

    def do_OPTIONS(self):
        self._handle("OPTIONS")

    def do_PROPFIND(self):
        self._handle("PROPFIND")

    def do_MKCOL(self):
        self._handle("MKCOL")

    def do_PUT(self):
        self._handle("PUT")

    def do_DELETE(self):
        self._handle("DELETE")

    def do_MOVE(self):
        self._handle("MOVE")

    def do_COPY(self):
        self._handle("COPY")

    def do_LOCK(self):
        self._handle("LOCK")

    def do_UNLOCK(self):
        self._handle("UNLOCK")

    # ---- 响应辅助 ----------------------------------------------------------
    def send_bytes(self, data, ctype="application/octet-stream", status=200, headers=None):
        if isinstance(data, str):
            data = data.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if data:
            self.wfile.write(data)

    def send_json(self, obj, status=200, headers=None):
        self.send_bytes(json.dumps(obj, ensure_ascii=False), "application/json; charset=utf-8", status, headers)

    def send_file(self, path, download_name=None, ctype=None, headers=None):
        ctype = ctype or mimetypes.guess_type(path)[0] or "application/octet-stream"
        st = os.stat(path)
        size = st.st_size
        etag = file_etag(path, st)
        lastmod = formatdate(st.st_mtime, usegmt=True)

        # 条件请求：缓存仍有效
        inm = self.headers.get("If-None-Match")
        if inm and etag and etag in [t.strip() for t in inm.split(",")]:
            self._status = 304
            self.send_response(304)
            self.send_header("ETag", etag)
            self.send_header("Last-Modified", lastmod)
            self.send_header("Accept-Ranges", "bytes")
            self.end_headers()
            return

        # 区间请求（If-Range 不匹配则退回全量，避免拼出错数据）
        rng = None
        range_header = self.headers.get("Range")
        if range_header:
            if_range = self.headers.get("If-Range")
            if if_range:
                if if_range.strip() in (etag, lastmod):
                    rng = parse_range(range_header, size)
            else:
                rng = parse_range(range_header, size)
        if rng == "invalid":
            self._status = 416
            self.send_response(416)
            self.send_header("Content-Range", "bytes */%d" % size)
            self.send_header("Content-Length", "0")
            self.send_header("ETag", etag)
            self.end_headers()
            return

        if rng:
            start, end = rng
            status = 206
        else:
            start, end, status = 0, size - 1, 200
        length = max(0, end - start + 1) if size else 0

        self._status = status
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(length))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("ETag", etag)
        self.send_header("Last-Modified", lastmod)
        if status == 206:
            self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
        if download_name:
            name = urllib.parse.quote(download_name)
            self.send_header("Content-Disposition", "attachment; filename*=UTF-8''%s" % name)
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self._head or length <= 0:
            return
        with open(path, "rb") as f:
            if start:
                f.seek(start)
            remaining = length
            while remaining > 0:
                chunk = f.read(min(256 * 1024, remaining))
                if not chunk:
                    break
                self.wfile.write(chunk)
                remaining -= len(chunk)

    def read_body(self, max_size=1024 * 1024 * 1024):
        try:
            length = int(self.headers.get("Content-Length", 0))
        except ValueError:
            raise HTTPError(400, "非法的 Content-Length")
        if length > max_size:
            raise HTTPError(413, "请求体过大")
        return self.rfile.read(length) if length else b""

    def read_json(self):
        raw = self.read_body(8 * 1024 * 1024)
        try:
            return json.loads(raw.decode("utf-8") or "{}")
        except Exception:
            raise HTTPError(400, "JSON 格式错误")

    # ---- 鉴权 --------------------------------------------------------------
    def is_loopback(self):
        ip = (self.client_address[0] if self.client_address else "") or ""
        return ip in ("127.0.0.1", "::1", "::ffff:127.0.0.1")

    def current_user(self):
        if self._user_cache is not None:
            return self._user_cache
        if self.is_loopback():
            row = local_admin_row()
            if row:
                self._user_cache = dict(row)
                return self._user_cache
        token = None
        for item in self.headers.get("Cookie", "").split(";"):
            k, _, v = item.strip().partition("=")
            if k == "ls_token":
                token = v
        user = None
        if token:
            with LOCK:
                row = DB.execute(
                    """SELECT u.*, s.last_seen AS session_seen
                       FROM sessions s JOIN users u ON u.id=s.user_id
                       WHERE s.token=? AND u.disabled=0""",
                    (token,),
                ).fetchone()
            if row:
                last = row["session_seen"] or 0
                if time.time() - last > SESSION_TTL:
                    # 闲置超时：销毁会话，要求重新登录（FR-08）
                    with LOCK:
                        DB.execute("DELETE FROM sessions WHERE token=?", (token,))
                        DB.commit()
                else:
                    user = dict(row)
                    with LOCK:
                        DB.execute("UPDATE sessions SET last_seen=? WHERE token=?", (int(time.time()), token))
                        DB.commit()
        self._user_cache = user
        return user

    def require(self, perm=None, admin=False):
        user = self.current_user()
        if not user:
            raise HTTPError(401, "请先登录")
        if admin and not user["is_admin"]:
            raise HTTPError(403, "需要管理员权限")
        if perm and not (user["is_admin"] or user.get("perm_" + perm)):
            raise HTTPError(403, "没有%s权限" % {"read": "读取", "upload": "上传", "rename": "重命名", "delete": "删除"}[perm])
        return user

    # ---- 日志 --------------------------------------------------------------
    def write_log(self):
        try:
            if self.route == "/api/ping":
                return      # 心跳太频繁，不进访问日志
            if self.route in LOG_ALWAYS_SKIP_ROUTES or self.command == "HEAD":
                return      # 页面壳 / 静态资源 / HEAD 探测
            if self.command in LOG_QUIET_DAV_METHODS:
                return      # WebDAV 探测、浏览、加解锁：资源管理器刷新也会发
            # 刷新页面、状态轮询、只读列表等成功请求不记；失败/越权(>=400)仍留痕
            if self._status < 400 and (
                    (self.command == "GET" and self.route in LOG_QUIET_GET_ROUTES)
                    or self.action in LOG_QUIET_ACTIONS):
                return
            user = self.current_user() or {}
            detail = self.detail
            if len(detail) > 500:
                detail = detail[:500] + "…"
            if self._status < 400 and self.action in SHARE_CHANGE_ACTIONS:
                note_share_change(self.action, detail, user.get("username", "-"))
            with LOCK:
                DB.execute(
                    "INSERT INTO logs (ts, ip, username, method, path, status, action, detail) VALUES (?,?,?,?,?,?,?,?)",
                    (
                        now_str(),
                        self.client_address[0] if self.client_address else "-",
                        user.get("username", "-"),
                        self.command,
                        self.route[:300],
                        self._status,
                        self.action,
                        detail,
                    ),
                )
                try:
                    keep = int(CONFIG.get("log_retention", 5000))
                except Exception:
                    keep = 5000
                if keep > 0:
                    DB.execute(
                        "DELETE FROM logs WHERE id <= (SELECT MAX(id)-? FROM logs)",
                        (keep,),
                    )
                DB.commit()
        except Exception:
            pass

    # ---- WebDAV -----------------------------------------------------------
    def is_dav_get(self):
        r = self.route
        if r in ("/", "/style.css", "/app.js", "/favicon.ico") or r.startswith("/api/"):
            return False
        return True

    def send_dav_status(self, code, extra=None):
        headers = {"DAV": "1,2", "MS-Author-Via": "DAV"}
        if extra:
            headers.update(extra)
        self.send_bytes(b"", "text/plain; charset=utf-8", code, headers)

    def send_dav_challenge(self):
        nonce = secrets.token_hex(16)
        opaque = secrets.token_hex(8)
        digest = ('Digest realm="%s", qop="auth", nonce="%s", opaque="%s", algorithm=MD5'
                  % (DAV_REALM, nonce, opaque))
        # Windows WebClient 映射网络驱动器时只认 Basic 质询；
        # 同时给出 Digest，兼顾其他客户端。两种都支持。
        self._status = 401
        self.send_response(401)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", "0")
        self.send_header("WWW-Authenticate", 'Basic realm="%s"' % DAV_REALM)
        self.send_header("X-Digest-Challenge", digest)
        self.send_header("DAV", "1,2")
        self.send_header("MS-Author-Via", "DAV")
        self.end_headers()

    def dav_user(self):
        auth = self.headers.get("Authorization", "")
        if auth.startswith("Digest "):
            params = {}
            for part in auth[7:].split(","):
                k, _, v = part.strip().partition("=")
                params[k.strip().lower()] = v.strip().strip('"')
            if params.get("realm") != DAV_REALM:
                return None
            username = params.get("username", "")
            with LOCK:
                row = DB.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
            if not row or row["disabled"] or not row["dav_ha1"]:
                return None
            qop = params.get("qop", "auth").split(",")[0].strip()
            nc = params.get("nc", "00000001")
            cnonce = params.get("cnonce", "")
            uri = params.get("uri", self.route)
            ha2 = md5_hex("%s:%s" % (self.command, uri))
            expected = md5_hex("%s:%s:%s:%s:%s:%s" % (
                row["dav_ha1"], params.get("nonce", ""), nc, cnonce, qop, ha2))
            if not hmac.compare_digest(expected, params.get("response", "")):
                return None
            return dict(row)
        if auth.startswith("Basic "):
            try:
                raw = base64.b64decode(auth[6:].strip()).decode("utf-8")
                username, password = raw.split(":", 1)
            except Exception:
                return None
            with LOCK:
                row = DB.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
            if not row or row["disabled"] or not verify_password(password, row["pass_hash"]):
                return None
            if not row["dav_ha1"]:
                with LOCK:
                    DB.execute("UPDATE users SET dav_ha1=? WHERE id=?",
                               (dav_ha1(username, password), row["id"]))
                    DB.commit()
                row = DB.execute("SELECT * FROM users WHERE id=?", (row["id"],)).fetchone()
            return dict(row)
        return None

    def dav_require(self, perm):
        user = self.dav_user()
        if not user:
            self.send_dav_challenge()
            return None
        if not (user["is_admin"] or user.get("perm_" + perm)):
            self.send_dav_status(403)
            return None
        self._user_cache = user
        return user

    def dav_rel(self, raw=None):
        return (self.route if raw is None else raw).lstrip("/")

    def dav_target(self, perm):
        """鉴权 + 路径解析：成功返回 (user, 绝对路径)，失败已发响应并返回 None。"""
        user = self.dav_require(perm)
        if not user:
            return None
        try:
            path, _ = safe_rel(self.dav_rel())
        except HTTPError:
            self.send_dav_status(403)
            return None
        self.detail = self.dav_rel()
        return user, path

    def _dav_handle(self, method):
        if method == "OPTIONS":
            self.dav_options()
        elif method in ("LOCK", "UNLOCK"):
            self.dav_lock(method)
        elif method == "PROPFIND":
            self.dav_propfind()
        elif method == "PUT":
            self.dav_put()
        elif method == "DELETE":
            self.dav_delete()
        elif method == "MKCOL":
            self.dav_mkcol()
        elif method == "MOVE":
            self.dav_move()
        elif method == "COPY":
            self.dav_copy()
        else:
            self.send_dav_status(405)

    def dav_options(self):
        self.action = "WebDAV 探测"
        self._status = 200
        self.send_bytes(b"", "text/plain; charset=utf-8", 200, {
            "DAV": "1,2",
            "MS-Author-Via": "DAV",
            "Allow": "OPTIONS, PROPFIND, GET, HEAD, PUT, DELETE, MKCOL, MOVE, COPY, LOCK, UNLOCK",
            "Public": "OPTIONS, PROPFIND, GET, HEAD, PUT, DELETE, MKCOL, MOVE, COPY, LOCK, UNLOCK",
        })

    def dav_lock(self, method):
        """最小写锁：返回 opaquelocktoken，UNLOCK 校验，超时失效。"""
        got = self.dav_target("read")
        if not got:
            return
        user, path = got
        self._status = 200
        self.action = "WebDAV 锁定" if method == "LOCK" else "WebDAV 解锁"
        now = time.time()

        if method == "UNLOCK":
            token = (self.headers.get("Lock-Token") or "").strip().strip("<>")
            with DAV_LOCK_GUARD:
                rec = DAV_LOCKS.get(path)
                if rec and rec["expire"] > now and rec["token"] != token:
                    self.send_dav_status(409)
                    return
                DAV_LOCKS.pop(path, None)
            self.send_dav_status(204)
            return

        timeout = DAV_LOCK_TTL
        m = re.search(r"Second-(\d+)", self.headers.get("Timeout") or "")
        if m:
            try:
                timeout = max(60, min(int(m.group(1)), 3600))
            except ValueError:
                timeout = DAV_LOCK_TTL
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n:
                self.rfile.read(min(n, 65536))
        except Exception:
            pass

        if_match = self.headers.get("If") or ""
        with DAV_LOCK_GUARD:
            for p in [k for k, v in DAV_LOCKS.items() if v["expire"] <= now]:
                DAV_LOCKS.pop(p, None)
            rec = DAV_LOCKS.get(path)
            if rec:
                if rec["token"] not in if_match:
                    self.send_dav_status(423)
                    return
                rec["expire"] = now + timeout
                token = rec["token"]
            else:
                token = "opaquelocktoken:" + secrets.token_hex(16)
                DAV_LOCKS[path] = {"token": token, "expire": now + timeout,
                                   "owner": user.get("username", "")}

        body = (
            '<?xml version="1.0" encoding="utf-8"?><D:prop xmlns:D="DAV:"><D:lockdiscovery>'
            "<D:activelock><D:locktype><D:write/></D:locktype>"
            "<D:lockscope><D:exclusive/></D:lockscope><D:depth>infinity</D:depth>"
            "<D:timeout>Second-%d</D:timeout>"
            "<D:locktoken><D:href>%s</D:href></D:locktoken>"
            "<D:lockroot><D:href>%s</D:href></D:lockroot>"
            "</D:activelock></D:lockdiscovery></D:prop>" % (timeout, token, xml_escape(self.route or "/"))
        )
        self.send_bytes(body, "application/xml; charset=utf-8", 200, {
            "Lock-Token": "<%s>" % token,
            "Timeout": "Second-%d" % timeout,
            "DAV": "1,2",
        })

    def dav_propfind(self):
        got = self.dav_target("read")
        if not got:
            return
        _, path = got
        self.action = "WebDAV 浏览"
        if not os.path.exists(path):
            self.send_dav_status(404)
            return
        depth = self.headers.get("Depth", "1")
        entries = [(self.route, path)]
        if os.path.isdir(path) and depth != "0":
            for name in sorted(os.listdir(path)):
                if is_tmp_name(name):
                    continue
                full = os.path.join(path, name)
                href = self.route.rstrip("/") + "/" + urllib.parse.quote(name)
                entries.append((href, full))
        chunks = ['<?xml version="1.0" encoding="utf-8"?><D:multistatus xmlns:D="DAV:">']
        for href, full in entries:
            is_dir = os.path.isdir(full)
            st = os.stat(full)
            href = href or "/"
            if is_dir and not href.endswith("/"):
                href += "/"
            ctype = "httpd/unix-directory" if is_dir else (mimetypes.guess_type(full)[0] or "application/octet-stream")
            resourcetype = "<D:resourcetype><D:collection/></D:resourcetype>" if is_dir else "<D:resourcetype/>"
            shown = "共享文件夹" if full == share_root() else os.path.basename(full.rstrip(os.sep))
            etag = file_etag(full, st) or ""
            chunks.append(
                "<D:response><D:href>%s</D:href><D:propstat><D:prop>"
                "<D:displayname>%s</D:displayname>"
                "<D:getcontentlength>%d</D:getcontentlength>"
                "<D:getlastmodified>%s</D:getlastmodified>"
                "<D:getcontenttype>%s</D:getcontenttype>"
                "<D:getetag>%s</D:getetag>"
                "%s"
                "<D:supportedlock><D:lockentry>"
                "<D:lockscope><D:exclusive/></D:lockscope>"
                "<D:locktype><D:write/></D:locktype>"
                "</D:lockentry></D:supportedlock>"
                "<D:creationdate>%s</D:creationdate>"
                "</D:prop><D:status>HTTP/1.1 200 OK</D:status></D:propstat></D:response>"
                % (
                    xml_escape(href), xml_escape(shown), 0 if is_dir else st.st_size,
                    formatdate(st.st_mtime, usegmt=True), xml_escape(ctype), xml_escape(etag), resourcetype,
                    datetime.datetime.utcfromtimestamp(st.st_ctime).strftime("%Y-%m-%dT%H:%M:%SZ"),
                )
            )
        chunks.append("</D:multistatus>")
        self._status = 207
        self.send_bytes("".join(chunks), "application/xml; charset=utf-8", 207,
                        headers={"DAV": "1,2", "MS-Author-Via": "DAV"})

    def dav_get(self, head=False):
        got = self.dav_target("read")
        if not got:
            return
        _, path = got
        self.action = "WebDAV 下载"
        if not os.path.isfile(path):
            self.send_dav_status(404)
            return
        if head:
            st = os.stat(path)
            self._status = 200
            self.send_response(200)
            self.send_header("Content-Type", mimetypes.guess_type(path)[0] or "application/octet-stream")
            self.send_header("Content-Length", str(st.st_size))
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("ETag", file_etag(path, st))
            self.send_header("Last-Modified", formatdate(st.st_mtime, usegmt=True))
            self.send_header("DAV", "1,2")
            self.end_headers()
            return
        self.send_file(path, headers={"DAV": "1,2", "MS-Author-Via": "DAV"})

    def dav_put(self):
        got = self.dav_target("upload")
        if not got:
            return
        _, path = got
        root = share_root()
        if path == root or not os.path.isdir(os.path.dirname(path)):
            self.send_dav_status(409)
            return
        try:
            length = int(self.headers.get("Content-Length", 0))
        except ValueError:
            self.send_dav_status(400)
            return
        if length > MAX_UPLOAD_BYTES:
            self.send_dav_status(413)
            return
        existed = os.path.exists(path)
        fd, tmp = tempfile.mkstemp(prefix=TMP_PREFIX, dir=os.path.dirname(path))
        try:
            with os.fdopen(fd, "wb") as f:
                left = length
                while left > 0:
                    chunk = self.rfile.read(min(262144, left))
                    if not chunk:
                        raise HTTPError(400, "上传中断")
                    f.write(chunk)
                    left -= len(chunk)
            os.replace(tmp, path)   # 临时文件 + 原子替换（FR-18）
            tmp = None
        finally:
            if tmp:
                self._drop(tmp)
        self.action = "WebDAV 上传"
        self.detail = "%s | %d 字节" % (self.dav_rel(), length)
        self.send_dav_status(204 if existed else 201)

    def dav_delete(self):
        got = self.dav_target("delete")
        if not got:
            return
        _, path = got
        if path == share_root() or not os.path.exists(path):
            self.send_dav_status(404)
            return
        # 与网页删除一致：移入本机回收站；无法回收则拒绝（不永久删除）
        ok, reason = recycle_one(path)
        if not ok:
            self.action = "WebDAV 删除"
            self.detail = "%s | %s" % (self.dav_rel(), reason)
            raise HTTPError(403, reason)
        self.action = "WebDAV 删除"
        self.send_dav_status(204)

    def dav_mkcol(self):
        got = self.dav_target("upload")
        if not got:
            return
        _, path = got
        if os.path.exists(path):
            self.send_dav_status(405)
            return
        try:
            os.makedirs(path)
        except OSError:
            self.send_dav_status(409)
            return
        self.action = "WebDAV 新建文件夹"
        self.send_dav_status(201)

    def _dav_destination(self):
        dest = self.headers.get("Destination", "")
        if not dest:
            return None
        parsed = urllib.parse.urlsplit(dest)
        rel = urllib.parse.unquote(parsed.path).lstrip("/")
        try:
            path, _ = safe_rel(rel)
        except HTTPError:
            return None
        return path, rel

    def dav_move(self):
        got = self.dav_target("rename")
        if not got:
            return
        _, src = got
        info = self._dav_destination()
        if not info or src == share_root():
            self.send_dav_status(400)
            return
        dst, rel = info
        if dst == share_root() or not os.path.exists(src) or os.path.exists(dst):
            self.send_dav_status(412 if os.path.exists(dst) else 404)
            return
        os.rename(src, dst)
        self.action = "WebDAV 重命名"
        self.detail = "%s → %s" % (self.dav_rel(), rel)
        self.send_dav_status(201)

    def dav_copy(self):
        got = self.dav_target("upload")
        if not got:
            return
        _, src = got
        info = self._dav_destination()
        if not info or src == share_root():
            self.send_dav_status(400)
            return
        dst, rel = info
        if dst == share_root() or not os.path.exists(src) or os.path.exists(dst):
            self.send_dav_status(412 if os.path.exists(dst) else 404)
            return
        if os.path.isdir(src):
            shutil.copytree(src, dst)
        else:
            shutil.copy2(src, dst)
        self.action = "WebDAV 复制"
        self.detail = "%s → %s" % (self.dav_rel(), rel)
        self.send_dav_status(201)

    # ---- GET 路由 ----------------------------------------------------------
    def access_credentials(self, uid):
        """接入脚本用哪套凭据。

        给了 uid 就绑定那个**已有账号**（永久，权限按账号设置走）；
        没给才开一个 24 小时临时访客。前者才是长期同事该走的路。
        """
        uid = str(uid or "").strip()
        if uid and uid != "temp":
            if not uid.isdigit():
                raise HTTPError(400, "账号参数不合法")
            user, pw, real_id = prepare_access_user(uid)
            return user, pw, real_id, False
        user, pw = create_access_account()
        with LOCK:
            row = DB.execute("SELECT id FROM users WHERE username=?", (user,)).fetchone()
        return user, pw, (row["id"] if row else 0), True

    def _get(self):
        r = self.route
        if self.is_dav_get():
            self.dav_get(self._head)
            return
        if r == "/":
            self.action = "访问页面"
            self.send_static("index.html", self._head)
            return
        if r == "/api/client-setup/windows":
            self.require(admin=True)
            ip = self.query.get("ip") or (lan_ips() or ["127.0.0.1"])[0]
            port = int(CONFIG.get("port", 8765))
            user, pw, uid, temp = self.access_credentials(self.query.get("uid"))
            token = make_login_token(uid)
            self.action = "生成Windows入口文件"
            self.detail = "%s | %s%s" % (ip, user, "（临时 24h）" if temp else "")
            data = windows_setup_script(ip, port, user, pw, token, temp).replace("\n", "\r\n").encode("gbk", errors="replace")
            self.send_bytes(data, "application/octet-stream", headers={
                "Content-Disposition": "attachment; filename*=UTF-8''" + urllib.parse.quote("轻享-入口文件-Windows.bat")
            })
            return
        if r == "/api/client-setup/linux":
            self.require(admin=True)
            ip = self.query.get("ip") or (lan_ips() or ["127.0.0.1"])[0]
            port = int(CONFIG.get("port", 8765))
            user, pw, uid, temp = self.access_credentials(self.query.get("uid"))
            # 长期账号 → 永久免密 token（双击图标直进，永不失效）；
            # 临时访客 → 一次性 token（10 分钟，用后即废）
            token = make_login_token(uid) if temp else make_permanent_token(uid)
            self.action = "生成Linux入口文件"
            self.detail = "%s | %s%s" % (ip, user, "（临时 24h）" if temp else "（长期免密）")
            data = linux_setup_script(ip, port, user, pw, token, temp).encode("utf-8")
            self.send_bytes(data, "application/x-desktop", headers={
                "Content-Disposition": "attachment; filename*=UTF-8''" + urllib.parse.quote("轻享共享文件夹.desktop")
            })
            return
        if r in ("/style.css", "/app.js", "/favicon.ico"):
            self.send_static(r.lstrip("/"), self._head)
            return
        if r == "/api/session":
            user = self.current_user()
            self.action = "查询会话"
            local_admin = bool(user and user["is_admin"] and self.is_loopback())
            pw0 = initial_password() if local_admin else ""
            self.send_json({
                "ok": True, "product": PRODUCT, "version": VERSION,
                "user": public_user(user) if user else None,
                "lan_ips": lan_ips(), "port": int(CONFIG.get("port", 8765)),
                "title": CONFIG.get("title"),
                # 文件页共享根标识：只给文件夹名，管理员另从 /api/config 取完整路径
                "share_root_name": os.path.basename(share_root()) if user else "",
                # 本机免密：前端据此跳过登录页、隐藏"退出"
                "local_admin": local_admin,
                # 首启引导卡片：只在"密码还是初始值"且用户没点过"知道了"时出现
                "first_run": bool(pw0) and not CONFIG.get("welcome_done"),
                "initial_password": pw0,
                "firewall": dict(FW_STATE),
                # 供启动器判断：浏览器里是不是已经有管理页开着
                "page_open": page_is_open()})
            return
        if r == "/api/token-login":
            # 接入脚本里的免密入口：一次性令牌换会话，直接进文件页
            row = consume_login_token(self.query.get("k", ""))
            if not row:
                self.action = "免密登录"
                self.detail = "令牌无效或已过期"
                self.send_bytes("<meta charset=utf-8><p>这个接入链接已失效，"
                                "<a href='/'>点这里用账号密码登录</a>。</p>".encode("utf-8"),
                                "text/html; charset=utf-8")
                return
            token = create_session(row["id"])
            self.action = "入口文件免密登录"
            self.detail = row["username"]
            self.send_response(302)
            self.send_header("Location", "/")
            self.send_header("Set-Cookie", "ls_token=%s; Path=/; HttpOnly; SameSite=Lax" % token)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if r == "/api/firewall":
            self.require(admin=True)
            self.action = "查看防火墙状态"
            exact = FW_CACHE["rule"] is not None
            self.send_json({"ok": True, "rule": FW_RULE_NAME, "exact": exact,
                            "present": fw_present(), "state": dict(FW_STATE)})
            return
        if r == "/api/list":
            self.require("read")
            self.action = "浏览目录"
            self.detail = self.query.get("p", "")
            self.send_json({"ok": True, "items": self.list_dir(self.query.get("p", "")),
                            "path": self.query.get("p", ""),
                            "rev": share_change_state()["rev"]})
            return
        if r == "/api/download":
            self.require("read")
            self.action = "下载"
            self.detail = self.query.get("p", "") + " | " + self.query.get("items", "")
            self.download(self.query.get("p", ""), self.query.get("items"))
            return
        if r == "/api/users":
            self.require(admin=True)
            self.action = "查看用户列表"
            with LOCK:
                # 接入脚本生成的 share-xxxx 临时账号不在这里露脸，到点自己消失
                rows = DB.execute(
                    "SELECT * FROM users WHERE username NOT LIKE 'share-%' ORDER BY id").fetchall()
            self.send_json({"ok": True, "items": [public_user(x) for x in rows]})
            return
        if r == "/api/logs":
            self.require(admin=True)
            self.action = "查看访问日志"
            limit = min(max(int(self.query.get("limit", 100)), 1), 1000)
            offset = max(int(self.query.get("offset", 0)), 0)
            kw = self.query.get("q", "").strip()
            where, args = "", []
            if kw:
                where = "WHERE username LIKE ? OR path LIKE ? OR action LIKE ? OR detail LIKE ? OR ip LIKE ?"
                args = ["%" + kw + "%"] * 5
            with LOCK:
                total = DB.execute("SELECT COUNT(*) FROM logs " + where, args).fetchone()[0]
                rows = DB.execute(
                    "SELECT * FROM logs " + where + " ORDER BY id DESC LIMIT ? OFFSET ?",
                    args + [limit, offset],
                ).fetchall()
            self.send_json({"ok": True, "total": total, "items": [dict(x) for x in rows]})
            return
        if r == "/api/autostart":
            self.require(admin=True)
            self.action = "查看开机自启"
            self.send_json(autostart_state())
            return
        if r == "/api/config":
            self.require(admin=True)
            self.action = "查看设置"
            info = dict(CONFIG)
            info["share_dir"] = share_root()
            self.send_json({"ok": True, "config": info, "lan_ips": lan_ips(), "port": CONFIG.get("port")})
            return
        if r == "/api/share-preview":
            # 换根前的预览：只读，不创建目录、不写配置
            self.require(admin=True)
            self.action = "预览共享目录"
            self.detail = self.query.get("p", "")
            self.send_json(share_target_info(self.query.get("p", "")))
            return
        if r == "/api/share-intent":
            self.require(admin=True)
            self.action = "查看共享请求"
            rec = get_intent(self.query.get("id", ""))
            info = share_target_info(rec["path"])
            info.update({"id": self.query.get("id", ""), "source": rec.get("source", "")})
            self.send_json(info)
            return
        if r == "/api/context-menu":
            self.require(admin=True)
            self.action = "查看右键菜单状态"
            self.send_json(context_menu_state())
            return
        raise HTTPError(404, "页面不存在")

    def send_static(self, name, head=False):
        path = os.path.join(TPL_DIR, name)
        if not os.path.isfile(path):
            raise HTTPError(404, "模板文件缺失：" + name)
        ctype = {
            "index.html": "text/html; charset=utf-8",
            "style.css": "text/css; charset=utf-8",
            "app.js": "application/javascript; charset=utf-8",
        }.get(name, "application/octet-stream")
        with open(path, "rb") as f:
            data = f.read()
        if name == "index.html":
            # 版本号单一来源：模板写 {{VERSION}}，渲染时替换
            data = data.replace(b"{{VERSION}}", ("v" + VERSION).encode("utf-8"))
        if head:
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            return
        self.send_bytes(data, ctype)

    # ---- POST 路由 ---------------------------------------------------------
    def check_csrf(self):
        """同源校验：Cookie 已 SameSite=Strict，这里再挡一层伪造请求。"""
        host = (self.headers.get("Host") or "").strip().lower()
        src = self.headers.get("Origin") or self.headers.get("Referer")
        if not src or not host:
            return
        netloc = urllib.parse.urlsplit(src).netloc.lower()
        if netloc and netloc != host:
            raise HTTPError(403, "跨站请求已被拒绝")

    def require_local(self):
        """本机接口：只允许 127.0.0.1 调用，且必须带 data/local.token 里的令牌。

        右键 / 拖放 是同一台电脑上的进程发起的，没有浏览器会话，所以用
        "回环地址 + 只有本用户可读的令牌文件" 作为信任依据；不接受外网调用。
        """
        ip = (self.client_address[0] if self.client_address else "") or ""
        if ip not in ("127.0.0.1", "::1", "::ffff:127.0.0.1"):
            raise HTTPError(403, "该接口只允许本机调用")
        token = self.headers.get("X-Local-Token", "")
        expect = read_local_token()
        if not expect or not hmac.compare_digest(token, expect):
            raise HTTPError(403, "本机令牌无效，请重启轻享后再试")

    def _post(self):
        r = self.route
        self.check_csrf()
        if r == "/api/ping":
            # 页面心跳：告诉服务端"浏览器里这个页面还开着"，再双击图标就不开新标签页。
            # 只认本机（127.0.0.1）的心跳：同事手机开着页面不该影响本机双击的行为。
            # 不需要登录（登录页也算"页面开着"），不写访问日志（否则每 15 秒一条）。
            ip = (self.client_address[0] if self.client_address else "") or ""
            if ip in ("127.0.0.1", "::1", "::ffff:127.0.0.1"):
                # 页面关闭时前端会发 leave=1，立即清零，避免 45 秒误判窗口
                if self.query.get("leave"):
                    mark_page_left()
                else:
                    mark_page_seen()
            change = share_change_state()
            # 变更详情只给已登录会话（含本机免密管理员），未登录的局域网设备只拿版本号
            logged = bool(self.current_user())
            self.send_json({"ok": True, "page_open": page_is_open(),
                            "rev": change["rev"],
                            "change": change if (change["rev"] and logged) else None})
            return
        if r == "/api/login":
            self.action = "登录"
            ip = self.client_address[0] if self.client_address else "-"
            wait = login_locked(ip)
            if wait:
                raise HTTPError(429, "尝试过多，请 %d 秒后再试" % wait)
            body = self.read_json()
            username = str(body.get("username", "")).strip()
            password = str(body.get("password", ""))
            with LOCK:
                row = DB.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
            if not row or row["disabled"] or not verify_password(password, row["pass_hash"]):
                login_fail(ip)
                raise HTTPError(401, "用户名或密码错误")
            login_success(ip)
            token = create_session(row["id"])
            self.detail = username
            self._user_cache = dict(row)
            self.send_json({"ok": True, "user": public_user(row)}, headers={
                "Set-Cookie": "ls_token=%s; Path=/; HttpOnly; SameSite=Strict" % token
            })
            return
        if r == "/api/logout":
            user = self.require()
            self.action = "退出登录"
            token = self.cookie_token()
            with LOCK:
                DB.execute("DELETE FROM sessions WHERE token=?", (token,))
                DB.commit()
            self.send_json({"ok": True}, headers={"Set-Cookie": "ls_token=; Path=/; Max-Age=0; HttpOnly; SameSite=Strict"})
            return
        if r == "/api/shutdown":
            self.require(admin=True)
            self.action = "退出程序"
            self.detail = "管理员关闭服务"
            self.send_json({"ok": True})

            def _stop():
                time.sleep(0.4)
                request_shutdown("网页退出")
            threading.Thread(target=_stop, daemon=True).start()
            return
        if r == "/api/firewall":
            self.require(admin=True)
            act = str(self.read_json().get("action", "apply"))
            if act == "remove":
                self.action = "移除防火墙规则"
                ok = fw_remove()
                FW_STATE.update({"ok": False, "msg": "已移除规则" if ok else "移除失败",
                                 "exact": True})
                self.send_json({"ok": True, "removed": ok, "present": fw_present(),
                                "state": dict(FW_STATE)})
                return
            self.action = "放行防火墙"
            # 已在请求线程里等提权子进程跑完：前端此时显示"等待管理员授权"
            # 成败只看子进程退出码（0=写成功），不再在请求线程里调 netsh
            ok = (run_elevated(["--firewall-apply", str(int(CONFIG.get("port", 8765)))]) == 0)
            if ok:
                FW_CACHE["rule"] = True
                load_config()
            FW_STATE.update({"ok": ok, "msg": "已放行" if ok else "未生效（可能取消了授权）",
                             "exact": True})
            self.send_json({"ok": True, "applied": ok, "present": ok, "state": dict(FW_STATE)})
            return
        if r == "/api/welcome/dismiss":
            self.require(admin=True)
            self.action = "关闭首启引导"
            CONFIG["welcome_done"] = True
            save_config()
            self.send_json({"ok": True})
            return
        if r == "/api/password/reset":
            # 网页按钮触发"重设管理员密码"：本机免密时无需旧密码
            self.require(admin=True)
            self.action = "重置管理员密码"
            pw = gen_password()
            set_admin_password(pw)
            write_initial_password(pw)
            self.detail = "由本机管理员重置"
            self.send_json({"ok": True, "password": pw, "file": INITIAL_PW_PATH})
            return
        if r == "/api/upload/init":
            self.require("upload")
            self.upload_init(self.read_json())
            return
        if r == "/api/upload/chunk":
            self.require("upload")
            self.upload_chunk(self.query.get("uid", ""), self.query.get("i", ""))
            return
        if r == "/api/upload/finish":
            self.require("upload")
            self.upload_finish(self.read_json())
            return
        if r == "/api/upload/abort":
            self.require("upload")
            self.upload_abort(self.read_json())
            return
        if r == "/api/upload/check":
            self.require("upload")
            self.action = "检查同名文件"
            body = self.read_json()
            self.send_json({"ok": True, "conflicts": self.find_conflicts(body.get("p", ""), body.get("names", []))})
            return
        if r == "/api/upload":
            user = self.require("upload")
            self.action = "上传文件"
            self.upload(self.query.get("p", ""), self.query.get("conflict", "rename"))
            return
        if r == "/api/mkdir":
            user = self.require("upload")
            self.action = "新建文件夹"
            body = self.read_json()
            self.mkdir(body.get("p", ""), body.get("name", ""))
            return
        if r == "/api/rename":
            user = self.require("rename")
            self.action = "重命名"
            body = self.read_json()
            self.rename(body.get("p", ""), body.get("from", ""), body.get("to", ""))
            return
        if r == "/api/delete":
            user = self.require("delete")
            self.action = "删除"
            body = self.read_json()
            self.delete(body.get("p", ""), body.get("items", []),
                        bool(body.get("dry_run")), bool(body.get("force")))
            return
        if r == "/api/users":
            self.require(admin=True)
            self.action = "修改用户"
            self.manage_users(self.read_json())
            return
        if r == "/api/autostart":
            self.require(admin=True)
            body = self.read_json()
            enable = bool(body.get("enable"))
            self.action = "开启开机自启" if enable else "关闭开机自启"
            self.send_json(set_autostart(enable))
            return
        if r == "/api/share-intent":
            # 本机进程（右键 / 拖文件夹到 exe）投递的共享请求：只登记，等管理员确认
            self.action = "收到本机共享请求"
            self.require_local()
            body = self.read_json()
            iid = new_intent(str(body.get("path", "")), str(body.get("source", "local")))
            self.detail = get_intent(iid)["path"]
            self.send_json({"ok": True, "id": iid})
            return
        if r == "/api/share-intent/apply":
            self.action = "切换共享目录"     # 先置动作，异常时日志也能读懂
            user = self.require(admin=True)
            body = self.read_json()
            rec = get_intent(str(body.get("id", "")))
            res = switch_share_root(rec["path"], user.get("username", "-"))
            drop_intent(body.get("id"))
            self.detail = "%s → %s（来源：%s）" % (res["previous"], res["share_dir"],
                                                rec.get("source") or "local")
            self.send_json(res)
            return
        if r == "/api/share-intent/cancel":
            self.action = "放弃共享请求"
            self.require(admin=True)
            drop_intent(str(self.read_json().get("id", "")))
            self.send_json({"ok": True})
            return
        if r == "/api/pick-dir":
            self.action = "选择共享目录"
            self.require(admin=True)
            res = pick_directory()
            self.detail = res.get("path", "")
            self.send_json(res)
            return
        if r == "/api/context-menu":
            self.action = "修改右键菜单"
            self.require(admin=True)
            enable = bool(self.read_json().get("enable"))
            self.action = "安装右键菜单" if enable else "移除右键菜单"
            self.send_json(set_context_menu(enable))
            return
        if r == "/api/config":
            self.require(admin=True)
            self.action = "修改设置"
            self.update_config(self.read_json())
            return
        if r == "/api/logs/clear":
            self.require(admin=True)
            self.action = "清空日志"
            with LOCK:
                DB.execute("DELETE FROM logs")
                DB.commit()
            self.send_json({"ok": True})
            return
        raise HTTPError(404, "接口不存在")

    def cookie_token(self):
        for item in self.headers.get("Cookie", "").split(";"):
            k, _, v = item.strip().partition("=")
            if k == "ls_token":
                return v
        return ""

    # ---- 文件操作 ----------------------------------------------------------
    def list_dir(self, rel):
        path, parts = safe_rel(rel)
        if not os.path.isdir(path):
            raise HTTPError(404, "目录不存在")
        items = []
        for name in os.listdir(path):
            if is_tmp_name(name):
                continue
            full = os.path.join(path, name)
            try:
                st = os.stat(full)
                is_dir = os.path.isdir(full)
                items.append({
                    "name": name,
                    "is_dir": is_dir,
                    "size": 0 if is_dir else st.st_size,
                    "size_text": "—" if is_dir else format_size(st.st_size),
                    "mtime": datetime.datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M"),
                })
            except OSError:
                continue
        items.sort(key=lambda x: (not x["is_dir"], x["name"].lower()))
        return items

    def find_conflicts(self, rel, names):
        """上传前探测同名冲突，免得大文件白传一趟。"""
        try:
            target_dir, _ = safe_rel(rel)
        except HTTPError:
            return []
        if not os.path.isdir(target_dir):
            return []
        out = []
        for raw in names or []:
            name = normalize_upload_rel(str(raw))
            if not name:
                continue
            try:
                dest = self._safe_dest(target_dir, name)
            except HTTPError:
                continue
            if os.path.exists(dest):
                out.append(name)
        return out

    # ---- 流式 multipart ----------------------------------------------------
    def stream_multipart(self, target_dir):
        """边收边写临时文件，避免大文件整包驻留内存（NFR-2）。

        返回 [{"filename": str, "path": 临时文件路径, "size": int}]，
        调用方负责把临时文件 os.replace 到最终位置或删除。
        """
        ctype = self.headers.get("Content-Type", "")
        m = re.search(r'boundary=(?:"([^"]+)"|([^;]+))', ctype)
        if not m:
            raise HTTPError(400, "不是 multipart 请求")
        boundary = (m.group(1) or m.group(2)).strip()
        delim = b"--" + boundary.encode("utf-8")
        try:
            total = int(self.headers.get("Content-Length", 0))
        except ValueError:
            raise HTTPError(400, "非法的 Content-Length")
        if total <= 0:
            raise HTTPError(400, "缺少 Content-Length")
        if total > MAX_UPLOAD_BYTES:
            raise HTTPError(413, "单次上传不能超过 %s" % format_size(MAX_UPLOAD_BYTES))

        reader = BoundedReader(self.rfile, total)
        # 定位首个分隔行
        guard = 0
        while True:
            if reader.peek(len(delim)) == delim:
                reader.push = reader.push[len(delim):]
                break
            if not reader.push:
                raise HTTPError(400, "表单格式错误")
            reader.push = reader.push[1:]
            guard += 1
            if guard > 1 << 20:
                raise HTTPError(400, "表单格式错误")

        parts = []
        try:
            while True:
                if reader.peek(2) == b"--":
                    break
                if reader.peek(2) == b"\r\n":
                    reader.push = reader.push[2:]
                elif reader.peek(1) == b"\n":
                    reader.push = reader.push[1:]
                headers = {}
                while True:
                    line = reader.readline()
                    if not line:
                        raise HTTPError(400, "表单格式错误")
                    if line in (b"\r\n", b"\n"):
                        break
                    key, _, val = line.partition(b":")
                    headers[key.strip().lower()] = val.strip()
                disp = headers.get(b"content-disposition", b"")
                fm = re.search(rb'filename="([^"]*)"', disp)
                if fm:
                    name = fm.group(1).decode("utf-8", "replace").replace("\\", "/")
                    name = normalize_upload_rel(name)
                else:
                    name = ""
                rec = self._recv_part(reader, delim, target_dir)
                rec["filename"] = name
                if name:
                    parts.append(rec)
                else:
                    self._drop(rec["path"])
            if not parts:
                raise HTTPError(400, "没有收到文件")
            return parts
        except Exception:
            for rec in parts:
                self._drop(rec["path"])
            raise

    def _recv_part(self, reader, delim, target_dir):
        fd, tmp = tempfile.mkstemp(prefix=TMP_PREFIX, dir=target_dir)
        keep = len(delim) + 4
        tail = b""
        size = 0
        try:
            with os.fdopen(fd, "wb") as f:
                while True:
                    chunk = reader.read(262144)
                    if not chunk:
                        raise HTTPError(400, "上传中断或数据不完整")
                    data = tail + chunk
                    idx = data.find(delim)
                    if idx < 0:
                        if len(data) > keep:
                            f.write(data[:-keep])
                            size += len(data) - keep
                            tail = data[-keep:]
                        else:
                            tail = data
                        continue
                    body = data[:idx]
                    if body.endswith(b"\r\n"):
                        body = body[:-2]
                    elif body.endswith(b"\n"):
                        body = body[:-1]
                    f.write(body)
                    size += len(body)
                    reader.push = data[idx + len(delim):]
                    return {"filename": "", "path": tmp, "size": size}
        except Exception:
            self._drop(tmp)
            raise

    @staticmethod
    def _drop(path):
        try:
            if path and os.path.exists(path):
                os.remove(path)
        except OSError:
            pass

    # ---- 上传 --------------------------------------------------------------
    @staticmethod
    def _safe_dest(target_dir, relname):
        dest = os.path.realpath(os.path.join(target_dir, *relname.split("/")))
        root = os.path.realpath(target_dir)
        if dest != root and not dest.startswith(root + os.sep):
            raise HTTPError(403, "禁止写入该路径")
        return dest

    def _place_upload(self, tmp, target_dir, name, policy, saved, skipped):
        """按冲突策略把临时文件放到目标位置；返回 True 表示已被消费。"""
        base = name.rsplit("/", 1)[-1]
        dest = self._safe_dest(target_dir, name)
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        if os.path.exists(dest):
            if policy == "skip":
                skipped.append(name)
                return False
            if policy == "rename":
                dest = unique_path(dest)
            elif os.path.isdir(dest):
                raise HTTPError(409, "同名文件夹已存在，无法覆盖：%s" % base)
        os.replace(tmp, dest)   # 同目录替换：原子（FR-18）
        saved.append(os.path.relpath(dest, target_dir).replace(os.sep, "/"))
        return True

    def upload(self, rel, policy="rename"):
        target_dir, _ = safe_rel(rel)
        if not os.path.isdir(target_dir):
            raise HTTPError(404, "目标目录不存在")
        if policy not in ("overwrite", "rename", "skip"):
            policy = "rename"
        parts = self.stream_multipart(target_dir)
        saved, skipped = [], []
        try:
            for part in parts:
                name, tmp = part["filename"], part["path"]
                try:
                    if self._place_upload(tmp, target_dir, name, policy, saved, skipped):
                        tmp = None
                finally:
                    if tmp:
                        self._drop(tmp)
        finally:
            for part in parts:
                self._drop(part["path"])
        self.detail = rel + " | " + ", ".join(saved + ["跳过：" + s for s in skipped])
        self.send_json({"ok": True, "saved": saved, "skipped": skipped})

    # ---- 分块上传（FR-20 断点续传）-----------------------------------------
    def recv_to_file(self, dest, expect=None, limit=None):
        """按 Content-Length 把请求体流式写入文件，返回字节数。"""
        try:
            length = int(self.headers.get("Content-Length", 0))
        except ValueError:
            raise HTTPError(400, "非法的 Content-Length")
        if length <= 0:
            raise HTTPError(400, "缺少请求体")
        if limit and length > limit:
            raise HTTPError(413, "分块体积超限")
        if expect is not None and length != expect:
            raise HTTPError(400, "分块大小不匹配（应为 %d 字节）" % expect)
        fd, tmp = tempfile.mkstemp(prefix=TMP_PREFIX, dir=os.path.dirname(dest))
        try:
            with os.fdopen(fd, "wb") as f:
                left = length
                while left > 0:
                    data = self.rfile.read(min(262144, left))
                    if not data:
                        raise HTTPError(400, "上传中断")
                    f.write(data)
                    left -= len(data)
            os.replace(tmp, dest)
        except Exception:
            self._drop(tmp)
            raise
        return length

    @staticmethod
    def _chunk_size_at(meta, index):
        if index < meta["total"] - 1:
            return meta["chunk_size"]
        return meta["size"] - meta["chunk_size"] * (meta["total"] - 1)

    def _upload_session(self, uid):
        if not re.match(r"^[0-9a-f]{32}$", str(uid or "")):
            raise HTTPError(400, "上传标识不合法")
        d = os.path.join(UPLOAD_DIR, uid)
        meta_path = os.path.join(d, "meta.json")
        if not os.path.isfile(meta_path):
            raise HTTPError(404, "上传会话不存在或已过期，请重新上传")
        try:
            with open(meta_path, "r", encoding="utf-8") as f:
                meta = json.load(f)
        except (OSError, ValueError):
            raise HTTPError(404, "上传会话已损坏，请重新上传")
        return d, meta

    def _session_received(self, d, meta):
        out = []
        for i in range(meta["total"]):
            part = os.path.join(d, "%d.part" % i)
            try:
                if os.path.getsize(part) == self._chunk_size_at(meta, i):
                    out.append(i)
            except OSError:
                pass
        return out

    def upload_init(self, body):
        rel = body.get("p", "")
        target_dir, _ = safe_rel(rel)
        if not os.path.isdir(target_dir):
            raise HTTPError(404, "目标目录不存在")
        name = normalize_upload_rel(str(body.get("name", "")))
        if not name:
            raise HTTPError(400, "文件名不合法")
        try:
            size, mtime = int(body.get("size", 0)), int(body.get("mtime", 0))
        except (TypeError, ValueError):
            raise HTTPError(400, "文件信息不合法")
        if size <= 0:
            raise HTTPError(400, "空文件无需分块上传")
        if size > MAX_UPLOAD_BYTES:
            raise HTTPError(413, "单个文件不能超过 %s" % format_size(MAX_UPLOAD_BYTES))
        fp = str(body.get("fingerprint", ""))[:64]
        uid = hashlib.sha1(("%s|%d|%d|%s|%s" % (name, size, mtime, fp, rel)).encode("utf-8")).hexdigest()[:32]
        d = os.path.join(UPLOAD_DIR, uid)
        os.makedirs(d, exist_ok=True)
        meta = {"uid": uid, "name": name, "p": rel, "size": size, "chunk_size": CHUNK_SIZE,
                "total": (size + CHUNK_SIZE - 1) // CHUNK_SIZE, "created": int(time.time())}
        with open(os.path.join(d, "meta.json"), "w", encoding="utf-8") as f:
            json.dump(meta, f, ensure_ascii=False)
        self.action = "准备分块上传"
        self.detail = "%s | %s" % (name, format_size(size))
        self.send_json({"ok": True, "upload_id": uid, "chunk_size": CHUNK_SIZE,
                        "total": meta["total"], "received": self._session_received(d, meta)})

    def upload_chunk(self, uid, index):
        d, meta = self._upload_session(uid)
        try:
            i = int(index)
        except (TypeError, ValueError):
            raise HTTPError(400, "分块序号不合法")
        if not (0 <= i < meta["total"]):
            raise HTTPError(400, "分块序号越界")
        want = self._chunk_size_at(meta, i)
        self.recv_to_file(os.path.join(d, "%d.part" % i), expect=want, limit=CHUNK_SIZE)
        meta["updated"] = int(time.time())
        with open(os.path.join(d, "meta.json"), "w", encoding="utf-8") as f:
            json.dump(meta, f, ensure_ascii=False)
        self.action = "上传分块"
        self.detail = "%s | %d/%d" % (meta["name"], i + 1, meta["total"])
        self.send_json({"ok": True, "received": len(self._session_received(d, meta)), "total": meta["total"]})

    def upload_finish(self, body):
        uid = str(body.get("uid", ""))
        d, meta = self._upload_session(uid)
        got = set(self._session_received(d, meta))
        if len(got) != meta["total"]:
            missing = [i for i in range(meta["total"]) if i not in got]
            self.action = "分块上传未完成"
            self.send_json({"ok": False, "error": "还有 %d 个分块没传完" % len(missing),
                            "missing": missing[:50]}, status=409)
            return
        target_dir, _ = safe_rel(meta.get("p", ""))
        if not os.path.isdir(target_dir):
            raise HTTPError(404, "目标目录不存在")
        policy = body.get("conflict", "rename")
        if policy not in ("overwrite", "rename", "skip"):
            policy = "rename"
        fd, tmp = tempfile.mkstemp(prefix=TMP_PREFIX, dir=target_dir)
        saved, skipped = [], []
        try:
            with os.fdopen(fd, "wb") as out:
                for i in range(meta["total"]):
                    with open(os.path.join(d, "%d.part" % i), "rb") as src:
                        shutil.copyfileobj(src, out, 262144)
            if os.path.getsize(tmp) != meta["size"]:
                raise HTTPError(400, "合并后大小与原文件不符，请重新上传")
            if self._place_upload(tmp, target_dir, meta["name"], policy, saved, skipped):
                tmp = None
        finally:
            if tmp:
                self._drop(tmp)
        shutil.rmtree(d, ignore_errors=True)
        self.action = "分块上传完成"
        self.detail = "%s | %s" % (meta["name"], format_size(meta["size"]))
        self.send_json({"ok": True, "saved": saved, "skipped": skipped})

    def upload_abort(self, body):
        uid = str(body.get("uid", ""))
        d, meta = self._upload_session(uid)
        shutil.rmtree(d, ignore_errors=True)
        self.action = "取消分块上传"
        self.detail = meta.get("name", "")
        self.send_json({"ok": True})

    def mkdir(self, rel, name):
        parent, _ = safe_rel(rel)
        name = str(name).strip().replace("\\", "/")
        if not name or "/" in name or name in (".", ".."):
            raise HTTPError(400, "文件夹名称不合法")
        target = os.path.join(parent, name)
        if os.path.exists(target):
            raise HTTPError(409, "同名文件夹已存在")
        os.makedirs(target)
        self.detail = os.path.join(rel, name)
        self.send_json({"ok": True, "name": name})

    def rename(self, rel, old, new):
        parent, _ = safe_rel(rel)
        old, new = str(old).strip(), str(new).strip()
        if not old or not new or "/" in old or "/" in new or "\\" in old or "\\" in new or new in (".", ".."):
            raise HTTPError(400, "名称不合法")
        src = os.path.realpath(os.path.join(parent, old))
        dst = os.path.realpath(os.path.join(parent, new))
        root = share_root()
        if not src.startswith(root + os.sep) or not dst.startswith(root + os.sep):
            raise HTTPError(403, "禁止访问该路径")
        if not os.path.exists(src):
            raise HTTPError(404, "文件不存在")
        # 重命名只改主名，不允许改后缀：避免把 .docx 改成无后缀等导致文件打不开
        if not os.path.isdir(src) and split_name_ext(old)[1] != split_name_ext(new)[1]:
            raise HTTPError(400, "重命名不能修改文件后缀名")
        # Windows 下允许仅改大小写（如 a.txt → A.txt），此时 normcase 相同不算冲突
        if os.path.normcase(src) != os.path.normcase(dst) and os.path.exists(dst):
            raise HTTPError(409, "同名文件或文件夹已存在")
        os.rename(src, dst)
        self.detail = "%s → %s" % (old, new)
        self.send_json({"ok": True})

    def delete(self, rel, items, dry_run=False, force=False):
        parent, _ = safe_rel(rel)
        root = share_root()
        if not isinstance(items, list) or not items:
            raise HTTPError(400, "未选择要删除的项目")
        if dry_run:
            # 只统计不删除，让确认框写清"含 N 个文件"（FR-26）
            detail = []
            for item in items:
                name = str(item).replace("\\", "/")
                if "/" in name or name in ("", ".", ".."):
                    continue
                target = os.path.realpath(os.path.join(parent, name))
                if target == root or not target.startswith(root + os.sep) or not os.path.exists(target):
                    detail.append({"name": name, "is_dir": False, "files": 0, "dirs": 0, "missing": True})
                    continue
                if os.path.isdir(target):
                    files = dirs = 0
                    for _folder, subdirs, names in os.walk(target):
                        dirs += len(subdirs)
                        files += len([n for n in names if not is_tmp_name(n)])
                    detail.append({"name": name, "is_dir": True, "files": files, "dirs": dirs, "missing": False})
                else:
                    detail.append({"name": name, "is_dir": False, "files": 1, "dirs": 0, "missing": False})
            self.action = "确认删除"
            self.send_json({"ok": True, "items": detail})
            return
        deleted, recycled, permanent, failed = [], [], [], []
        for item in items:
            name = str(item).replace("\\", "/")
            if "/" in name or name in ("", ".", ".."):
                continue
            target = os.path.realpath(os.path.join(parent, name))
            if target == root or not target.startswith(root + os.sep) or not os.path.exists(target):
                failed.append({"name": name, "reason": "文件不存在或已被移走", "can_force": False})
                continue
            try:
                # 默认一律移入本机回收站；不能回收时先失败并交回前端说明原因，
                # 由用户明确二次确认（force=True）后才允许永久删除（仅防误删，不夺删除权）。
                ok, reason = recycle_one(target)
            except Exception as e:
                ok, reason = False, "移入回收站失败：%s" % e
            if ok:
                deleted.append(name)
                recycled.append(name)
                continue
            if not force:
                failed.append({"name": name, "reason": reason,
                               "can_force": reason != "文件不存在或已被移走"})
                continue
            # 用户已知晓原因并明确确认「仍要永久删除」
            try:
                if os.path.isdir(target):
                    shutil.rmtree(target)
                else:
                    os.remove(target)
                deleted.append(name)
                permanent.append(name)
            except PermissionError:
                failed.append({"name": name, "reason": "文件被占用或无权限，请关闭相关程序重试", "can_force": False})
            except OSError as e:
                if getattr(e, "winerror", None) in (32, 33):
                    why = "文件正被其他程序使用，请关闭后重试"
                elif getattr(e, "errno", None) in (13, 1):
                    why = "没有删除权限"
                else:
                    why = "永久删除失败：文件被占用或路径不可写"
                failed.append({"name": name, "reason": why, "can_force": False})
        if permanent:
            self.action = "永久删除"
        self.detail = (rel + " | 成功：" + ", ".join(deleted)
                       + ("（其中永久删除：" + ", ".join(permanent) + "）" if permanent else "")
                       + ("；失败：" + ", ".join(f["name"] for f in failed) if failed else ""))
        self.send_json({"ok": True, "deleted": deleted, "recycled": recycled,
                        "permanent": permanent, "failed": failed})

    def download(self, rel, items_raw):
        parent, _ = safe_rel(rel)
        items = None
        if items_raw:
            try:
                items = json.loads(items_raw)
            except Exception:
                items = None
        if not items:
            if not os.path.isfile(parent):
                raise HTTPError(404, "文件不存在")
            self.send_file(parent, os.path.basename(parent))
            return
        if not isinstance(items, list) or not items:
            raise HTTPError(400, "未选择要下载的项目")
        root = share_root()
        # 先算清单与体积，超限直接拒绝，避免传到一半才失败（FR-22）
        plan, total_bytes = [], 0
        for item in items:
            name = str(item).replace("\\", "/")
            if "/" in name or name in ("", ".", ".."):
                continue
            target = os.path.realpath(os.path.join(parent, name))
            if target != root and not target.startswith(root + os.sep) or not os.path.exists(target):
                continue
            if os.path.isfile(target):
                plan.append((target, name))
                total_bytes += os.path.getsize(target)
            else:
                for folder, dirs, files in os.walk(target):
                    dirs[:] = [d for d in dirs if d.lower() != "__pycache__"]
                    for fn in files:
                        if is_tmp_name(fn):
                            continue
                        full = os.path.join(folder, fn)
                        plan.append((full, os.path.join(name, os.path.relpath(full, target))))
                        total_bytes += os.path.getsize(full)
            if len(plan) > MAX_BATCH_ITEMS or total_bytes > MAX_BATCH_BYTES:
                raise HTTPError(413, "内容过大（超过 %d 个文件或 %s），请分批下载"
                                % (MAX_BATCH_ITEMS, format_size(MAX_BATCH_BYTES)))
        if not plan:
            raise HTTPError(404, "所选内容不存在")
        tmp = tempfile.NamedTemporaryFile(prefix="lanshare_", suffix=".zip", dir=DATA_DIR, delete=False)
        tmp.close()
        try:
            with zipfile.ZipFile(tmp.name, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as zf:
                for full, arc in plan:
                    zf.write(full, arc)
            self.send_file(tmp.name, "批量下载.zip")
        finally:
            try:
                os.unlink(tmp.name)
            except OSError:
                pass

    # ---- 用户与设置 --------------------------------------------------------
    def manage_users(self, body):
        action = body.get("action")
        if action == "create":
            username = str(body.get("username", "")).strip()
            password = str(body.get("password", ""))
            if not username or len(username) > 32:
                raise HTTPError(400, "用户名不合法")
            if len(password) < 6:
                raise HTTPError(400, "密码至少 6 位")
            salt, hashed = hash_password(password)
            try:
                with LOCK:
                    DB.execute(
                        """INSERT INTO users (username,pass_hash,dav_ha1,perm_read,perm_upload,perm_rename,perm_delete,is_admin,created_at)
                           VALUES (?,?,?,?,?,?,?,?,?)""",
                        (username, salt + "$" + hashed, dav_ha1(username, password),
                         int(bool(body.get("perm_read"))), int(bool(body.get("perm_upload"))),
                         int(bool(body.get("perm_rename"))), int(bool(body.get("perm_delete"))),
                         int(bool(body.get("is_admin"))), now_str()),
                    )
                    DB.commit()
            except sqlite3.IntegrityError:
                raise HTTPError(409, "用户名已存在")
            self.detail = "创建用户 " + username
        elif action == "update":
            uid = int(body.get("id", 0))
            with LOCK:
                row = DB.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
                if not row:
                    raise HTTPError(404, "用户不存在")
                if row["is_admin"] and (body.get("is_admin") is False or body.get("disabled") is True):
                    admins = DB.execute("SELECT COUNT(*) FROM users WHERE is_admin=1 AND disabled=0").fetchone()[0]
                    if admins <= 1:
                        raise HTTPError(400, "至少保留一个启用的管理员")
                password = str(body.get("password", ""))
                if password:
                    if len(password) < 6:
                        raise HTTPError(400, "密码至少 6 位")
                    salt, hashed = hash_password(password)
                    stored_user = row["username"]
                    DB.execute(
                        """UPDATE users SET pass_hash=?, dav_ha1=?, perm_read=?, perm_upload=?, perm_rename=?, perm_delete=?,
                           is_admin=?, disabled=? WHERE id=?""",
                        (salt + "$" + hashed, dav_ha1(stored_user, password),
                         int(bool(body.get("perm_read"))), int(bool(body.get("perm_upload"))),
                         int(bool(body.get("perm_rename"))), int(bool(body.get("perm_delete"))),
                         int(bool(body.get("is_admin"))), int(bool(body.get("disabled"))), uid),
                    )
                    if stored_user == "admin":
                        clear_initial_password()   # 改过密码，data\初始密码.txt 该消失了
                else:
                    DB.execute(
                        """UPDATE users SET perm_read=?, perm_upload=?, perm_rename=?, perm_delete=?,
                           is_admin=?, disabled=? WHERE id=?""",
                        (int(bool(body.get("perm_read"))), int(bool(body.get("perm_upload"))),
                         int(bool(body.get("perm_rename"))), int(bool(body.get("perm_delete"))),
                         int(bool(body.get("is_admin"))), int(bool(body.get("disabled"))), uid),
                    )
                DB.commit()
            self.detail = "更新用户 #%d" % uid
        elif action == "delete":
            uid = int(body.get("id", 0))
            me = self.current_user()
            if uid == me["id"]:
                raise HTTPError(400, "不能删除当前登录用户")
            with LOCK:
                row = DB.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
                if not row:
                    raise HTTPError(404, "用户不存在")
                if row["is_admin"]:
                    raise HTTPError(400, "管理员账号不可删除（可在编辑里停用或降级）")
                DB.execute("DELETE FROM sessions WHERE user_id=?", (uid,))
                DB.execute("DELETE FROM users WHERE id=?", (uid,))
                DB.commit()
            self.detail = "删除用户 #%d" % uid
        elif action == "create_batch":
            # 批量建号：names 为换行/逗号分隔的用户名，统一一个密码 + 一组权限。
            # 用于办公室多人协作"每人一个账号"的场景，省去逐个建号的繁琐。
            names_raw = str(body.get("names", ""))
            password = str(body.get("password", ""))
            if len(password) < 6:
                raise HTTPError(400, "密码至少 6 位")
            names = [n.strip() for n in re.split(r"[\n,，、;；]+", names_raw) if n.strip()]
            if not names:
                raise HTTPError(400, "请至少填一个用户名")
            if len(names) > 100:
                raise HTTPError(400, "一次最多建 100 个账号")
            for n in names:
                if len(n) > 32:
                    raise HTTPError(400, "用户名「%s」过长（限 32 字符）" % n)
            salt, hashed = hash_password(password)
            perm_read = int(bool(body.get("perm_read")))
            perm_upload = int(bool(body.get("perm_upload")))
            perm_rename = int(bool(body.get("perm_rename")))
            perm_delete = int(bool(body.get("perm_delete")))
            is_admin = int(bool(body.get("is_admin")))
            created, skipped = [], []
            with LOCK:
                for n in names:
                    exists = DB.execute("SELECT 1 FROM users WHERE username=?", (n,)).fetchone()
                    if exists:
                        skipped.append(n)
                        continue
                    DB.execute(
                        """INSERT INTO users (username,pass_hash,dav_ha1,perm_read,perm_upload,perm_rename,perm_delete,is_admin,created_at)
                           VALUES (?,?,?,?,?,?,?,?,?)""",
                        (n, salt + "$" + hashed, dav_ha1(n, password),
                         perm_read, perm_upload, perm_rename, perm_delete, is_admin, now_str()),
                    )
                    created.append(n)
                DB.commit()
            self.detail = "批量建号 %d 个%s" % (len(created), ("，跳过已存在 %d 个" % len(skipped)) if skipped else "")
            self.send_json({"ok": True, "created": created, "skipped": skipped})
            return
        else:
            raise HTTPError(400, "未知操作")
        self.send_json({"ok": True})

    def update_config(self, body):
        me = self.current_user()
        if not me["is_admin"]:
            raise HTTPError(403, "需要管理员权限")
        if "title" in body:
            CONFIG["title"] = str(body["title"])[:60] or DEFAULT_CONFIG["title"]
        if "local_login" in body:
            CONFIG["local_login"] = bool(body["local_login"])
        if "log_retention" in body:
            try:
                CONFIG["log_retention"] = max(0, min(int(body["log_retention"]), 1000000))
            except Exception:
                pass
        if "share_dir" in body:
            raw = str(body.get("share_dir", "")).strip()
            if raw:
                # 统一走唯一写入点：校验 → 写配置 → 清 WebDAV 旧锁
                switch_share_root(raw, me.get("username", "-"))
        save_config()
        self.detail = json.dumps({k: body.get(k) for k in ("title", "log_retention", "share_dir") if k in body}, ensure_ascii=False)
        self.send_json({"ok": True, "share_dir": share_root(),
                        "port": int(CONFIG.get("port", 8765))})


def instance_state(port):
    """端口上跑着的本程序实例信息；没在跑或不是本产品返回 None。"""
    import socket as _socket
    import urllib.request as _rq
    s = _socket.socket()
    s.settimeout(0.5)
    busy = s.connect_ex(("127.0.0.1", port)) == 0
    s.close()
    if not busy:
        return None
    try:
        with _rq.urlopen("http://127.0.0.1:%d/api/session" % port, timeout=2) as f:
            data = json.loads(f.read().decode("utf-8", "replace"))
        return data if data.get("product") == PRODUCT else None
    except Exception:
        return None


def running_instance(port):
    """端口上是否已跑着本程序。"""
    return instance_state(port) is not None


def cleanup_uploads():
    """清理超时未完成的分块会话与异常退出遗留的临时文件。"""
    try:
        os.makedirs(UPLOAD_DIR, exist_ok=True)
        now = time.time()
        for name in os.listdir(UPLOAD_DIR):
            path = os.path.join(UPLOAD_DIR, name)
            if not os.path.isdir(path):
                continue
            meta = os.path.join(path, "meta.json")
            try:
                ts = os.path.getmtime(meta if os.path.isfile(meta) else path)
            except OSError:
                continue
            if now - ts > CHUNK_TTL:
                shutil.rmtree(path, ignore_errors=True)
    except OSError:
        pass
    try:
        root = share_root()
        cutoff = time.time() - 6 * 3600
        for folder, _dirs, files in os.walk(root):
            for fn in files:
                if not is_tmp_name(fn):
                    continue
                p = os.path.join(folder, fn)
                try:
                    if os.path.getmtime(p) < cutoff:
                        os.remove(p)
                except OSError:
                    pass
    except Exception:
        pass


def cleanup_sessions():
    """启动时清掉闲置超时的会话。"""
    try:
        with LOCK:
            DB.execute("DELETE FROM sessions WHERE last_seen < ?", (int(time.time()) - SESSION_TTL,))
            DB.commit()
    except sqlite3.Error:
        pass


def _peek_port(default=8765):
    """不初始化数据库，只读配置里的端口（供第二个实例找正在跑的那个）。"""
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            return int(json.load(f).get("port") or default)
    except Exception:
        return default


def wait_instance(preferred, timeout=12.0):
    """等已运行的实例把 HTTP 服务起起来，拿到它的状态（含 page_open）。"""
    end = time.time() + timeout
    while time.time() < end:
        for p in {preferred, _peek_port()}:
            st = instance_state(p)
            if st:
                st["port"] = p
                return st
        time.sleep(0.25)
    return None


def reset_admin_password_cli():
    """--reset-password：本机重设管理员口令，不需要旧密码。"""
    try:
        ensure_runtime_files()
        load_config()
        init_db()
    except Exception as e:
        msgbox("重置密码失败：%s\n\n请确认程序放在可写目录，且没有被其他程序占用。" % e, icon=0x10)
        return 1
    pw = gen_password()
    set_admin_password(pw)
    write_initial_password(pw)
    log_line("管理员口令已由本机重置")
    msgbox("管理员密码已重置为：\n\n    %s\n\n"
           "本机打开管理页不用密码；手机、远程访问用这个密码。\n"
           "也写在了 data\\初始密码.txt。" % pw)
    return 0


def main():
    global RUNNING_SERVER
    argv = sys.argv[1:]

    # 提权子进程入口：只干一件事，干完就退（UAC 授权后由它执行 netsh）
    if "--firewall-apply" in argv:
        i = argv.index("--firewall-apply")
        p = int(argv[i + 1]) if i + 1 < len(argv) and argv[i + 1].isdigit() else 8765
        # 必须先读配置：fw_apply() 成功后要落盘"已放行"记录，
        # 否则从空 CONFIG 写回去会把用户设置清空。
        try:
            load_config()
        except Exception:
            pass
        return 0 if fw_apply(p) else 1
    if "--firewall-remove" in argv:
        _netsh(["delete", "rule", "name=" + FW_RULE_NAME])
        return 0
    if "--reset-password" in argv:
        return reset_admin_password_cli()

    # --silent 供开机自启：只起服务与托盘，不弹浏览器
    silent = ("--silent" in argv) or bool(os.environ.get("LANSHARE_NO_BROWSER"))

    # ---- 单实例：命名互斥量 ------------------------------------------------
    # 没抢到说明已经有实例在跑：只负责把它的管理页打开，然后立刻退出。
    if not acquire_single_instance():
        port = _peek_port()
        st = wait_instance(port)
        if st is None:
            msgbox("%s 似乎已经在运行，但暂时连不上它的管理页。\n\n"
                   "请稍等几秒再双击一次；仍然不行就双击「停止共享.bat」后重试。" % PRODUCT, icon=0x30)
            return 1
        port = st.get("port") or port
        if silent:
            emit("检测到 %s 已在运行（静默模式，不再开页）。" % PRODUCT)
            return 0
        share_arg = parse_share_arg(argv)
        if share_arg is not None and share_arg.strip():
            try:
                # 只把原始路径交给运行中的实例，由它在服务端校验并登记请求
                # （本进程尚未 init_db，不能在此处做依赖数据库的路径预览）。
                iid = post_local_intent(port, share_arg)
                open_admin_page(port, "?share=" + iid)
                return 0
            except Exception as e:
                msgbox("共享请求没能交给正在运行的%s：%s" % (PRODUCT, e), icon=0x30)
                return 3
        # 页面还开着就不重复开（page_open 来自运行中实例的 /api/session 心跳，是准确的）；
        # 关掉标签页后 leave 通知已清零，这里能立即再开。
        emit("检测到 %s 已在运行，打开管理页。" % PRODUCT)
        open_admin_page(port, "", known_open=st.get("page_open"))
        return 0

    # ---- 初始化 ------------------------------------------------------------
    # 窗口程序没有控制台，异常会静默消失，用户只看到"双击没反应"，所以统一弹窗。
    try:
        ensure_runtime_files()
        load_config()
        init_db()
        cleanup_sessions()
        cleanup_uploads()
        share_root()
    except Exception as e:
        msgbox("启动失败：%s\n\n"
               "请把 %s 放到一个可写的文件夹（例如 D:\\轻享），"
               "不要放在 C:\\Program Files 或系统目录里，然后重新双击。" % (e, PRODUCT),
               icon=0x10)
        release_single_instance()
        return 1

    # --share <路径>，或把文件夹直接拖到程序图标上：都只是"请求共享这个目录"，
    # 真正换根要管理员在网页上确认（FR-46），不接受命令行静默改共享根。
    share_arg = parse_share_arg(argv)
    intent_id = ""
    if share_arg is not None:
        if not share_arg.strip():
            msgbox("请把要共享的文件夹拖到%s图标上，或右键文件夹选「%s」。" % (PRODUCT, CM_LABEL))
            release_single_instance()
            return 2
        try:
            info = share_target_info(share_arg)
        except HTTPError as e:
            msgbox("无法共享「%s」：%s" % (share_arg, e.reason), icon=0x30)
            release_single_instance()
            return 2
        except Exception as e:
            msgbox("无法共享「%s」：%s" % (share_arg, e), icon=0x30)
            release_single_instance()
            return 2
        if info["writable"] is False:
            msgbox("「%s」不可写，请换一个位置。" % info["path"], icon=0x30)
            release_single_instance()
            return 2
        intent_id = new_intent(info["path"], "launch")

    # ---- 监听：端口被占用就自动顺延，不再让用户去改端口 ----------------------
    want = int(CONFIG.get("port", DEFAULT_CONFIG["port"]))
    server, port = bind_server(want)
    if server is None:
        msgbox("端口 %d 以及 8765–8795 都被其他程序占用了，%s 无法启动。\n\n"
               "请关掉占用端口的程序后再双击。" % (want, PRODUCT), icon=0x10)
        release_single_instance()
        return 1
    if port != want:
        CONFIG["port"] = port
        save_config()
        log_line("端口 %d 被占用，已自动改用 %d" % (want, port))

    server.daemon_threads = True
    RUNNING_SERVER = server
    write_pid()
    write_local_token()   # 供 --share / 右键 把请求交给本实例

    # ---- 防火墙与位置体检（都能被取消，取消也不静默）------------------------
    fw_ensure(port, interactive=not silent)
    if not silent:
        path_warn_once()

    # ---- 托盘：绿色软件的"开始菜单" ----------------------------------------
    url = "http://%s:%d/" % ((lan_ips() or ["127.0.0.1"])[0], port)
    if not os.environ.get("LANSHARE_NO_TRAY"):
        tray_start(port, url)

    emit("=" * 58)
    emit("  %s v%s 已启动（后台运行，关浏览器不影响服务）" % (PRODUCT, VERSION))
    emit("  本机管理页：http://127.0.0.1:%d/  ← 打开就不用登录" % port)
    for ip in lan_ips():
        emit("  局域网地址：http://%s:%d/  ← 手机、同事用这个" % (ip, port))
    pw0 = initial_password()
    if pw0:
        emit("  访问密码：%s（见 data\\初始密码.txt，可随时在设置里重置）" % pw0)
    else:
        emit("  访问密码：已自定义（忘记可用 --reset-password 或托盘菜单重置）")
    emit("  共享目录：%s" % share_root())
    if intent_id:
        emit("  待确认：把共享目录切成 %s" % get_intent(intent_id)["path"])
        emit("  确认页：http://127.0.0.1:%d/?share=%s" % (port, intent_id))
        log_line("启动时携带共享请求：%s（id=%s）" % (get_intent(intent_id)["path"], intent_id))
    emit("  退出：托盘图标右键「退出轻享」，或网页「设置 → 退出」")
    emit("=" * 58)

    if not silent:
        threading.Thread(target=open_admin_page, args=(port, "?share=" + intent_id if intent_id else ""),
                         daemon=True).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    except Exception:
        # 主循环异常：窗口程序异常会静默消失，必须写进 server.log，
        # 否则"双击没反应 / 服务莫名退出"时无从排查。
        log_line("服务主循环异常退出：\n%s" % traceback.format_exc())
        if not silent:
            msgbox("服务运行中出现异常，已记录到 data\\server.log。\n\n%s" % traceback.format_exc()[-500:],
                   icon=0x10)
    finally:
        tray_stop()
        try:
            server.server_close()
        except Exception:
            pass
        remove_pid()
        try:
            if DB:                      # 关掉连接让 WAL 归零，退出后不留下 -wal/-shm
                DB.close()
        except Exception:
            pass
        release_single_instance()
        emit("服务已停止")
    return 0


if __name__ == "__main__":
    sys.exit(main())
