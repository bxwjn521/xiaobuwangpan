"""应用共享授权目录：缓存飞牛管理员授权给本应用的目录。"""
import json
import threading
import time

from . import trim_api
from .paths import DATA_DIR

_FILE = DATA_DIR / "shared_dirs.json"
_LOCK = threading.RLock()
_dirs: list[str] = []
_loaded = False
_last = 0.0


def _save():
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        tmp = str(_FILE) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"paths": _dirs}, f, ensure_ascii=False)
        import os
        os.replace(tmp, _FILE)
    except Exception:
        pass


def _load():
    global _dirs, _loaded
    with _LOCK:
        if _loaded:
            return
        _loaded = True
        try:
            with open(_FILE, encoding="utf-8") as f:
                d = json.load(f)
            paths = d.get("paths") if isinstance(d, dict) else None
            if isinstance(paths, list):
                _dirs = [str(p) for p in paths if str(p).strip()]
        except Exception:
            _dirs = []


def get() -> list[str]:
    _load()
    with _LOCK:
        return list(_dirs)


def set_paths(paths) -> list[str]:
    global _dirs, _last
    _load()
    clean = []
    seen = set()
    for p in paths or []:
        p = str(p).strip()
        if p and p not in seen:
            seen.add(p)
            clean.append(p)
    with _LOCK:
        _dirs = clean
        _last = time.time()
        _save()
    return list(_dirs)


def refresh(force: bool = False) -> list[str]:
    """从飞牛开放 API 同步共享授权目录；失败时保留缓存。"""
    global _last
    _load()
    with _LOCK:
        if not force and (time.time() - _last) < 5:
            return list(_dirs)
    if not trim_api.available():
        return get()
    try:
        r = trim_api.call("trim.file.getSharedAccessibleFolders")
        if int(r.get("code") or 0) == 0:
            paths = (r.get("data") or {}).get("paths") or []
            if isinstance(paths, list):
                return set_paths(paths)
    except Exception:
        pass
    return get()


def remove(path: str) -> list[str]:
    path = str(path or "").strip()
    if not path:
        raise RuntimeError("缺少目录路径")
    if not trim_api.available():
        raise RuntimeError("当前不在飞牛应用环境中，无法删除授权")
    r = trim_api.call("trim.file.delSharedAccessibleFolder", {"path": path})
    if int(r.get("code") or 0) != 0:
        raise RuntimeError(str(r.get("msg") or "删除授权失败"))
    with _LOCK:
        global _dirs
        _dirs = [p for p in _dirs if p != path]
        _save()
    return list(_dirs)
