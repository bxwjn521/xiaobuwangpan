"""适配器注册表：新增网盘只需实现类 + 在此加一行

一个网盘类型可以有多个账号：get_adapter() 的 key 可以是账号 id（quark_2）
或类型名（quark，自动取该类型第一个账号），每个账号一个独立实例。
"""
import threading

from . import config
from .adapters.base import DriveAdapter
from .adapters.quark import QuarkAdapter
from .adapters.pan123 import Pan123Adapter
from .adapters.pan115 import Pan115Adapter
from .adapters.guangya import GuangYaAdapter
from .adapters.baidu import BaiduAdapter
from .adapters.cloud189 import Cloud189Adapter
from .adapters.alipan import AlipanAdapter

ADAPTERS = {
    "quark": QuarkAdapter,
    "pan123": Pan123Adapter,
    "115": Pan115Adapter,
    "guangya": GuangYaAdapter,
    "baidu": BaiduAdapter,
    "cloud189": Cloud189Adapter,
    "alipan": AlipanAdapter,
}

_instance_cache = {}
_cache_lock = threading.Lock()


def _resolve(key: str):
    """把账号 id 或类型名解析成 (aid, account)。"""
    aid = config.find_aid(key)
    if aid:
        return aid, config.get_account(aid)
    if key in ADAPTERS:
        # 不自动创建持久账号；用临时空账号兼容旧任务/类型查询
        return key, {"id": key, "type": key, "alias": "", "data": {}}
    import re as _re
    m = _re.match(r"^(.+)_(\d+)$", str(key or ""))
    if m and m.group(1) in ADAPTERS:
        # 新增同类型第二个账号时，登录完成前只使用临时 id（quark_2 等）
        return key, {"id": key, "type": m.group(1), "alias": "", "data": {}}
    raise KeyError(f"未知网盘: {key}")


def get_adapter(key: str) -> DriveAdapter:
    aid, acct = _resolve(key)
    type_ = (acct or {}).get("type") or key
    if type_ not in ADAPTERS:
        raise KeyError(f"未知网盘: {type_}")
    with _cache_lock:
        inst = _instance_cache.get(aid)
        if inst is None:
            inst = ADAPTERS[type_](aid)
            _instance_cache[aid] = inst
    return inst


def drop_adapter(aid: str) -> None:
    """删除账号后清掉对应实例，避免旧登录态残留在内存里。"""
    with _cache_lock:
        _instance_cache.pop(aid, None)


def _drive_row(key, cls) -> dict:
    try:
        a = get_adapter(key)
        st = a.login_status()
    except Exception as e:
        st = {"ok": False, "account": None, "error": str(e)}
    return {
        "key": key,
        "name": cls.display_name,
        "capabilities": cls.capabilities,
        "status": st,
    }


def list_account_drives() -> list:
    """按账号列出能力/登录状态（多账号用）。"""
    from concurrent.futures import ThreadPoolExecutor
    accounts = config.list_accounts()
    if not accounts:
        return []

    def row(a):
        aid = a.get("id")
        type_ = a.get("type")
        try:
            ad = get_adapter(aid)
            st = ad.login_status()
            caps = ad.capabilities
        except Exception as e:
            st = {"ok": False, "account": None, "error": str(e)}
            caps = ADAPTERS.get(type_, type).capabilities if type_ in ADAPTERS else {}
        return {"id": aid, "type": type_, "name": config.account_name(aid),
                "capabilities": caps, "status": st}

    with ThreadPoolExecutor(max_workers=min(8, len(accounts))) as ex:
        return list(ex.map(row, accounts))


def list_drives() -> list:
    """按类型列出（取每个类型的第一个账号），供旧接口兼容使用。"""
    # 只返回已经添加过账号的类型，避免为未添加类型创建空账号
    items = [(k, c) for k, c in ADAPTERS.items() if config.find_aid(k)]
    if not items:
        return []
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=min(8, len(items))) as ex:
        return list(ex.map(lambda kv: _drive_row(kv[0], kv[1]), items))
