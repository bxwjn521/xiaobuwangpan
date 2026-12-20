"""授权目录权限兜底：遇到 PermissionError 时补应用用户 ACE 并重试一次。

只对「已授权目录」内的路径生效；不解除子目录的阻断继承，也不改动其他
用户/应用的权限，只额外追加一条当前应用用户的 ACE。

应用自己可授权的文件直接调 trimacl；不属于应用自己的文件（例如被其他应用
改写过 ACL 或带独立 ACL 移入的文件）在 trimacl 失败后调用受控 root 助手
xiaobu-acl-sync 补应用用户 ACE，再重试。
"""
import builtins
import os
import subprocess
import threading
import time

TRIMACL = "/usr/trim/bin/trimacl"
_LOCK = threading.RLock()
_FIXED = {}          # path -> (ok, ts)
_MIN_INTERVAL = 30   # 同一路径 30 秒内不重复尝试


def _norm(p):
    try:
        if isinstance(p, int):
            return ""
        if isinstance(p, bytes):
            p = p.decode("utf-8", "ignore")
        return os.path.realpath(os.fspath(p))
    except Exception:
        return ""


def _authorized(path):
    p = _norm(path)
    if not p:
        return False
    try:
        from . import auth_dirs
        roots = auth_dirs.get()
    except Exception:
        roots = []
    for r in roots:
        try:
            rr = os.path.realpath(r)
            if os.path.commonpath([p, rr]) == rr:
                return True
        except (ValueError, OSError):
            continue
    return False


def _grant(path):
    p = _norm(path)
    if not p:
        return False
    now = time.time()
    with _LOCK:
        prev = _FIXED.get(p)
        if prev and now - prev[1] < _MIN_INTERVAL:
            return prev[0]
    ok = False
    try:
        is_dir = os.path.isdir(p)
        perms = "rwxpdDaAeEcCo"
        inherit = "sfd" if is_dir else "sf"
        r = subprocess.run(
            [TRIMACL, "-m", f"a:u:{os.getuid()}:{perms}:{inherit}", p],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
        ok = r.returncode == 0
    except Exception:
        ok = False
    if not ok:
        # 不是自己的文件（常见于被其他应用改写 ACL 或带独立 ACL 移入），请 root 助手补
        try:
            from . import acl_helper
            ok = acl_helper.repair(p)
        except Exception:
            ok = False
    with _LOCK:
        _FIXED[p] = (ok, now)
    if ok:
        print(f"[acl-fix] 已补权限: {p}", flush=True)
    return ok


def _retry(fn, path, *args, **kwargs):
    try:
        return fn(path, *args, **kwargs)
    except PermissionError:
        if _authorized(path) and _grant(path):
            return fn(path, *args, **kwargs)
        raise


def _parent(path):
    try:
        p = os.fspath(path)
        if isinstance(p, bytes):
            p = p.decode("utf-8", "ignore")
        return os.path.dirname(p) or "."
    except Exception:
        return ""


_installed = False


def _wrap(name, where="self"):
    """包装 os.xxx：PermissionError 时修 path 自身或父目录，再重试一次。"""
    orig = getattr(os, name)

    def fn(path, *args, **kwargs):
        try:
            return orig(path, *args, **kwargs)
        except PermissionError:
            if isinstance(path, int):
                raise
            target = path if where == "self" else _parent(path)
            if target and _authorized(target) and _grant(target):
                return orig(path, *args, **kwargs)
            raise

    fn.__name__ = name
    setattr(os, name, fn)


def _wrap_rename(name):
    orig = getattr(os, name)

    def fn(src, dst, *args, **kwargs):
        try:
            return orig(src, dst, *args, **kwargs)
        except PermissionError:
            fixed = False
            for t in (_parent(src), _parent(dst)):
                if t and _authorized(t) and _grant(t):
                    fixed = True
            if fixed:
                return orig(src, dst, *args, **kwargs)
            raise

    fn.__name__ = name
    setattr(os, name, fn)


def install():
    """安装文件操作的兜底包装（幂等）。"""
    global _installed
    with _LOCK:
        if _installed:
            return
        _installed = True

    orig_open = builtins.open

    def open_file(file, *args, **kwargs):
        try:
            return orig_open(file, *args, **kwargs)
        except PermissionError:
            if isinstance(file, int):
                raise
            if _authorized(file) and _grant(file):
                return orig_open(file, *args, **kwargs)
            raise

    builtins.open = open_file

    # 读/进入目标本身
    for name in ("scandir", "listdir"):
        _wrap(name, "self")
    # 写目录：需要父目录可写/可进入
    for name in ("mkdir", "makedirs", "unlink", "remove", "rmdir", "stat",
                 "lstat"):
        if hasattr(os, name):
            _wrap(name, "parent")
    # 改名/移动：源和目标父目录都可能缺权限
    for name in ("rename", "replace"):
        if hasattr(os, name):
            _wrap_rename(name)
