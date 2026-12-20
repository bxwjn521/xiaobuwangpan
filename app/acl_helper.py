"""授权目录权限修复：调用 root 助手给目标路径补应用用户的 Trim-ACL。

只对 auth_dirs 里的授权目录生效；正常情况不会调用（先做 os.access 判断），
只有真的读写不了时才走 sudo 助手，开销可以忽略。
"""
import os
import shutil
import subprocess
import threading
import time

HELPER = "/usr/local/sbin/xiaobu-acl-sync"
SUDO = shutil.which("sudo") or "/usr/bin/sudo"
_LOCK = threading.RLock()
_CACHE = {}          # path -> (ok, ts)
_MIN_INTERVAL = 60   # 同一路径 60 秒内不重复尝试


def _norm(p):
    try:
        if isinstance(p, int):
            return ""
        if isinstance(p, bytes):
            p = p.decode("utf-8", "ignore")
        return os.path.realpath(os.fspath(p))
    except Exception:
        return ""


def _roots():
    try:
        from . import auth_dirs
        return [os.path.realpath(r) for r in auth_dirs.get() if r]
    except Exception:
        return []


def _authorized(p):
    p = _norm(p)
    if not p:
        return False
    for r in _roots():
        try:
            if os.path.commonpath([p, r]) == r:
                return True
        except (ValueError, OSError):
            continue
    return False


def available() -> bool:
    return os.path.isfile(HELPER) and os.path.isfile(SUDO)


def repair(path) -> bool:
    """让 root 助手给 path 补一条应用 ACE；只修授权目录内的路径。"""
    p = _norm(path)
    if not p or not _authorized(p):
        return False
    now = time.time()
    with _LOCK:
        prev = _CACHE.get(p)
        if prev and now - prev[1] < _MIN_INTERVAL:
            return prev[0]
    ok = False
    if available():
        try:
            r = subprocess.run([SUDO, "-n", HELPER, "--path", p],
                               capture_output=True, text=True, timeout=20)
            ok = r.returncode == 0
        except Exception:
            ok = False
    with _LOCK:
        _CACHE[p] = (ok, now)
    print("[acl-helper] %s %s" % ("已修复" if ok else "修复失败", p), flush=True)
    return ok


def ensure_dir(path) -> bool:
    """确保目录可读/可写/可进入；目录不存在时修最近存在的祖先。"""
    p = _norm(path)
    if not p:
        return False
    need = os.R_OK | os.W_OK | os.X_OK
    if os.path.isdir(p) and os.access(p, need):
        return True
    if os.path.lexists(p):
        repair(p)
    else:
        cur = p
        while cur and cur != "/" and not os.path.lexists(cur):
            cur = os.path.dirname(cur)
        if cur and cur != p:
            repair(cur)
    return os.path.isdir(p) and os.access(p, need)


def ensure_readable(path) -> bool:
    """确保文件可读；顺便修父目录，避免父目录缺 x 导致 stat 失败。"""
    p = _norm(path)
    if not p:
        return False
    if os.access(p, os.R_OK):
        return True
    repair(os.path.dirname(p) or ".")
    repair(p)
    return os.access(p, os.R_OK)


def ensure_roots(paths=None) -> int:
    """检查授权根是否可读写（不遍历子目录），返回可用的根数量。"""
    roots = paths if paths is not None else _roots()
    ok = 0
    for r in roots:
        try:
            if ensure_dir(r):
                ok += 1
        except Exception:
            pass
    return ok
