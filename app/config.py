"""配置读写：/data/config.json（权限 600）"""
import json
import os
import stat
import threading
import time

from .paths import DATA_DIR

CONFIG_PATH = DATA_DIR / "config.json"

# 已接入的网盘类型（账号 id 默认沿用类型名，保证旧任务零迁移）
ACCOUNT_TYPES = ["quark", "pan123", "115", "guangya", "baidu", "cloud189", "alipan"]
TYPE_NAMES = {
    "quark": "夸克网盘", "pan123": "123 网盘", "115": "115 网盘",
    "guangya": "光鸭云盘", "baidu": "百度网盘",
    "cloud189": "天翼云盘", "alipan": "阿里云盘",
}

# NAS 根：仅用于开发/调试显式指定（PAN_NAS_ROOT）；
# 安装版不再写死默认路径，可访问目录全部由飞牛授权目录决定
DEFAULT_NAS_ROOT = os.environ.get("PAN_NAS_ROOT", "")

# 用可重入锁：set_drive 持有锁时会调用 save()，普通 Lock 会死锁
_LOCK = threading.RLock()
_cache = None


def _defaults() -> dict:
    return {
        # NAS 本地根路径：宿主机开发时直接写绝对路径；容器里是 /NAS
        "nas_root": DEFAULT_NAS_ROOT,
        # 多挂载点：compose 里用 NAS_ROOTS=/vol2/1000:/mnt/ssd/media 配置（冒号分隔）
        # 留空则自动发现（只取 nas_root）
        "nas_roots": os.environ.get("NAS_ROOTS", ""),
        "aria2c_path": os.environ.get("PAN_ARIA2C", "/usr/bin/aria2c"),
        "timezone": "Asia/Shanghai",
        "drives": {},
        "settings": {
            "download_default_dir": "",
            "parallel_download": 4,
            "parallel_upload": 2,
            "download_limit_mbps": 70,
            "upload_limit_mbps": 20,
        },
    }


def load() -> dict:
    global _cache
    with _LOCK:
        if _cache is not None:
            return _cache
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        if CONFIG_PATH.exists():
            try:
                _cache = json.loads(CONFIG_PATH.read_text("utf-8"))
                if not isinstance(_cache, dict):
                    raise ValueError("config.json 顶层不是对象")
            except Exception as e:
                # 坏配置不要直接覆盖：先留一份带时间戳的副本，便于人工恢复
                try:
                    import time as _t
                    bak = CONFIG_PATH.with_name(
                        CONFIG_PATH.name + ".corrupt-%d" % int(_t.time()))
                    CONFIG_PATH.replace(bak)
                    print("[config] 配置损坏，已备份到 %s：%s" % (bak, e),
                          flush=True)
                except Exception:
                    pass
                _cache = _defaults()
        else:
            _cache = _defaults()
        for k, v in _defaults().items():
            _cache.setdefault(k, v)
        if "accounts" not in _cache:
            _migrate_accounts(_cache)
            save()          # RLock 可重入
        return _cache


def _default_alias(type_: str, data: dict | None = None) -> str:
    """账号显示名：优先登录返回的昵称/账号，回退类型名。"""
    d = data or {}
    for k in ("nickname", "account", "login_name", "phone"):
        v = str(d.get(k) or "").strip()
        if v:
            return v
    return TYPE_NAMES.get(type_, type_ or "")


def _migrate_accounts(cfg: dict) -> None:
    """把旧的单账号 drives 迁移成账号列表。

    只为旧配置里真实存在数据的类型建账号；全新安装没有 drives 时不预置
    空账号，网盘管理里只显示「+ 添加网盘」。
    """
    drives = cfg.get("drives") or {}
    accounts = []
    for t in ACCOUNT_TYPES:
        data = dict(drives.get(t) or {})
        if not data:
            continue
        accounts.append({
            "id": t, "type": t, "alias": "",
            "created_at": time.time(), "data": data,
        })
    cfg["accounts"] = accounts


def list_accounts() -> list:
    return [dict(a) for a in (load().get("accounts") or [])]


def account_type(aid: str) -> str:
    """账号 id → 网盘类型（找不到时按 id 本身当类型）。"""
    a = get_account(aid)
    return str((a or {}).get("type") or aid or "")


def get_account(aid: str) -> dict | None:
    if not aid:
        return None
    for a in load().get("accounts") or []:
        if a.get("id") == aid:
            return a
    return None


def find_aid(key: str) -> str | None:
    """key 可以是账号 id，也可以是类型名（返回该类型第一个账号）。"""
    if not key:
        return None
    accounts = load().get("accounts") or []
    for a in accounts:
        if a.get("id") == key:
            return key
    for a in accounts:
        if a.get("type") == key:
            return a.get("id")
    return None


def resolve_type(key: str) -> str | None:
    """账号 id 或类型名 → 网盘类型（quark / pan123 / ...）。"""
    t = account_type(key)
    if t in TYPE_NAMES:
        return t
    if key in TYPE_NAMES:
        return key
    return None


def account_name(aid: str) -> str:
    a = get_account(aid)
    if not a:
        return TYPE_NAMES.get(aid, aid or "")
    return (str(a.get("alias") or "").strip()
            or _default_alias(a.get("type") or aid, a.get("data") or {}))


def type_accounts(type_: str) -> list:
    return [dict(a) for a in (load().get("accounts") or [])
            if a.get("type") == type_]


def save_account(account: dict) -> dict:
    with _LOCK:
        cfg = load()
        accounts = cfg.setdefault("accounts", [])
        aid = account.get("id")
        for i, a in enumerate(accounts):
            if a.get("id") == aid:
                accounts[i] = account
                save()
                return dict(account)
        accounts.append(account)
        save()
        return dict(account)


def new_account(type_: str, alias: str = "", data: dict | None = None) -> dict:
    with _LOCK:
        cfg = load()
        accounts = cfg.setdefault("accounts", [])
        used = {a.get("id") for a in accounts}
        aid = type_
        if aid in used:
            i = 2
            while ("%s_%d" % (type_, i)) in used:
                i += 1
            aid = "%s_%d" % (type_, i)
        acc = {"id": aid, "type": type_, "alias": str(alias or "").strip(),
               "created_at": time.time(), "data": dict(data or {})}
        accounts.append(acc)
        save()
        return dict(acc)


def update_account(aid: str, **fields) -> dict | None:
    with _LOCK:
        cfg = load()
        for a in cfg.get("accounts") or []:
            if a.get("id") == aid:
                for k in ("alias",):
                    if k in fields:
                        a[k] = fields[k]
                save()
                return dict(a)
    return None


def update_account_data(aid: str, data: dict) -> dict | None:
    with _LOCK:
        cfg = load()
        for a in cfg.get("accounts") or []:
            if a.get("id") == aid:
                a["data"] = dict(data or {})
                save()
                return dict(a)
        # 扫码/填 Cookie 成功后才走到这里：账号不存在则此时创建，
        # 只打开登录弹窗但没完成登录时不会留下空账号。
        if aid and data:
            base = aid
            for t in ACCOUNT_TYPES:
                if aid == t or str(aid).startswith(t + "_"):
                    base = t
                    break
            if base in ACCOUNT_TYPES:
                acc = {"id": aid, "type": base, "alias": "",
                       "created_at": time.time(), "data": dict(data or {})}
                cfg.setdefault("accounts", []).append(acc)
                save()
                return dict(acc)
    return None


def delete_account(aid: str) -> bool:
    with _LOCK:
        cfg = load()
        accounts = cfg.get("accounts") or []
        left = [a for a in accounts if a.get("id") != aid]
        if len(left) == len(accounts):
            return False
        cfg["accounts"] = left
        save()
        return True


def get(key: str, default=None):
    return load().get(key, default)


def save() -> None:
    """落盘。调用方可以已持有 _LOCK（RLock 可重入）。"""
    with _LOCK:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        tmp = CONFIG_PATH.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(_cache, ensure_ascii=False, indent=2), "utf-8")
        os.replace(tmp, CONFIG_PATH)
        try:
            os.chmod(CONFIG_PATH, stat.S_IRUSR | stat.S_IWUSR)  # 600
        except Exception:
            pass


def set_value(key: str, value) -> None:
    with _LOCK:
        cfg = load()
        cfg[key] = value
        save()


def set_drive(key: str, data: dict) -> None:
    """兼容旧接口：key 可以是账号 id 或类型名。"""
    with _LOCK:
        aid = find_aid(key)
        if aid is None:
            new_account(key, data=data or {})
        else:
            update_account_data(aid, data or {})


def get_drive(key: str) -> dict:
    """兼容旧接口：返回账号的凭据数据。"""
    aid = find_aid(key)
    a = get_account(aid) if aid else None
    return dict((a or {}).get("data") or {})


def del_drive(key: str) -> None:
    """兼容旧接口：退出登录时清空该账号凭据，保留账号记录。"""
    aid = find_aid(key)
    if aid:
        update_account_data(aid, {})


def get_settings() -> dict:
    return dict(load().get("settings") or {})


def update_settings(patch: dict) -> dict:
    with _LOCK:
        cfg = load()
        settings = cfg.setdefault("settings", {})
        for k, v in (patch or {}).items():
            if isinstance(v, dict) and isinstance(settings.get(k), dict):
                merged = dict(settings.get(k) or {})
                merged.update(v)
                settings[k] = merged
            else:
                settings[k] = v
        save()
        return dict(settings)
