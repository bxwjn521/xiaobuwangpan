"""本地目录写权限探测：把「路径不合法」和「ACL 未授权」分开。

探测本身不动系统权限；确实写不进去时返回 denied，交给前端走飞牛官方
共享授权 API 重新申请目录授权，授权成功后重试。
"""
import os
import tempfile


def _try_mkstemp(cur):
    fd, tmp = tempfile.mkstemp(prefix=".pan_perm_", dir=cur)
    os.close(fd)
    return tmp


def probe_writable(path: str) -> tuple[bool, str, str]:
    """探测路径（或最近已存在的祖先目录）是否可写。

    返回 (ok, auth_path, reason)：
      ok=True  → auth_path 为空
      ok=False → auth_path 是建议申请授权的目录（最近的已存在祖先）
                 reason: not_dir / denied / oserror
    """
    if not path:
        return True, "", ""
    try:
        p = os.path.realpath(str(path))
    except Exception:
        return False, "", "bad_path"

    if os.path.exists(p) and not os.path.isdir(p):
        return False, p, "not_dir"

    cur = p
    while not os.path.exists(cur):
        nxt = os.path.dirname(cur)
        if nxt == cur:
            return False, cur, "not_dir"
        cur = nxt

    if not os.path.isdir(cur):
        return False, cur, "not_dir"

    tmp = ""
    try:
        tmp = _try_mkstemp(cur)
        return True, "", ""
    except PermissionError:
        return False, cur, "denied"
    except OSError:
        return False, cur, "oserror"
    finally:
        if tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass
