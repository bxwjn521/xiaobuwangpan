"""首页方块数据"""
from fastapi import APIRouter

from .. import config, signin
from ..registry import get_adapter, list_drives

router = APIRouter()


ORDER_FILE = str(config.DATA_DIR / "block_order.json")
ACCOUNT_ORDER_FILE = str(config.DATA_DIR / "account_order.json")
HIDDEN_FILE = str(config.DATA_DIR / "hidden_blocks.json")


def _read_order():
    import json, os
    try:
        if os.path.exists(ORDER_FILE):
            with open(ORDER_FILE, "r", encoding="utf-8") as f:
                d = json.load(f)
            o = d.get("order") or []
            if isinstance(o, list):
                return [str(x) for x in o]
    except Exception:
        pass
    return []


def _read_account_order():
    import json, os
    try:
        if os.path.exists(ACCOUNT_ORDER_FILE):
            with open(ACCOUNT_ORDER_FILE, "r", encoding="utf-8") as f:
                d = json.load(f)
            o = d.get("order") or []
            if isinstance(o, list):
                return [str(x) for x in o]
    except Exception:
        pass
    return []


@router.get("/account_order")
def get_account_order():
    """设置弹窗里账号卡片的顺序（与主页卡片顺序无关）。"""
    return {"order": _read_account_order()}


@router.post("/account_order")
def set_account_order(body: dict):
    import json, os
    order = body.get("order") if isinstance(body, dict) else None
    if not isinstance(order, list):
        order = []
    order = [str(x) for x in order][:200]
    try:
        os.makedirs(os.path.dirname(ACCOUNT_ORDER_FILE), exist_ok=True)
        tmp = ACCOUNT_ORDER_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"order": order}, f, ensure_ascii=False)
        os.replace(tmp, ACCOUNT_ORDER_FILE)
    except Exception as e:
        return {"ok": False, "error": str(e)}
    return {"ok": True, "count": len(order)}


@router.get("/block_order")
def get_block_order():
    """读取用户自定义的卡片顺序"""
    return {"order": _read_order()}


@router.post("/block_order")
def set_block_order(body: dict):
    """保存卡片顺序"""
    import json, os
    order = body.get("order") if isinstance(body, dict) else None
    if not isinstance(order, list):
        order = []
    order = [str(x) for x in order][:200]
    try:
        os.makedirs(os.path.dirname(ORDER_FILE), exist_ok=True)
        tmp = ORDER_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"order": order}, f, ensure_ascii=False)
        os.replace(tmp, ORDER_FILE)
    except Exception as e:
        return {"ok": False, "error": str(e)}
    return {"ok": True, "count": len(order)}


def _read_hidden():
    import json, os
    try:
        if os.path.exists(HIDDEN_FILE):
            with open(HIDDEN_FILE, "r", encoding="utf-8") as f:
                d = json.load(f)
            h = d.get("hidden") or []
            if isinstance(h, list):
                return [str(x) for x in h]
    except Exception:
        pass
    return []


@router.get("/hidden_blocks")
def get_hidden_blocks():
    return {"hidden": _read_hidden()}


@router.post("/hidden_blocks")
def set_hidden_blocks(body: dict):
    import json, os
    hidden = body.get("hidden") if isinstance(body, dict) else None
    if not isinstance(hidden, list):
        hidden = []
    hidden = [str(x) for x in hidden][:50]
    try:
        os.makedirs(os.path.dirname(HIDDEN_FILE), exist_ok=True)
        tmp = HIDDEN_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"hidden": hidden}, f, ensure_ascii=False)
        os.replace(tmp, HIDDEN_FILE)
    except Exception as e:
        return {"ok": False, "error": str(e)}
    return {"ok": True, "hidden": hidden}


def _account_state(a: dict) -> dict:
    aid = a.get("id")
    try:
        st = get_adapter(aid).login_status()
    except Exception as e:
        st = {"ok": False, "account": None, "error": str(e)[:200]}
    q = {"used": None, "total": None}
    if st.get("ok"):
        try:
            q = get_adapter(aid).quota()
        except Exception:
            pass
    return {"status": st, "quota": q}


@router.get("/summary")
def summary():
    accounts = config.list_accounts()
    if accounts:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=min(8, len(accounts))) as ex:
            states = list(ex.map(_account_state, accounts))
    else:
        states = []
    blocks = []
    for a, s in zip(accounts, states):
        aid, type_ = a.get("id"), a.get("type")
        st = s.get("status") or {}
        # 主页只显示登录成功的账号，未登录的不占位
        if not st.get("ok"):
            continue
        alias = config.account_name(aid)
        # 没设置自定义别名时，优先用登录状态返回的昵称（避免显示手机号）
        if not (a.get("alias") or "").strip():
            _nick = str((st or {}).get("account") or "").strip()
            if _nick:
                alias = _nick
        block = {
            "id": aid,
            "type": "drive",
            "drive_type": type_,
            "name": config.TYPE_NAMES.get(type_, type_),
            "alias": alias,
            "status": "ok" if st.get("ok") else "need_login",
            "account": st.get("account"),
            "vip": st.get("vip"),
            "phone": (a.get("data") or {}).get("phone") or "",
            "quota": s.get("quota"),
        }
        if type_ == "quark":
            block["sign"] = signin.badge()
        blocks.append(block)
    # 「资源搜索」固定入口：由前沿的 PanSou 服务提供
    blocks.append({
        "id": "search",
        "type": "search",
        "name": "资源搜索",
        "status": "ok",
        "account": "PanSou 聚合搜索",
        "quota": None,
    })

    # 按用户保存的顺序排序；没有保存过就按默认顺序
    DEFAULT_ORDER = ["quark", "pan123", "guangya", "115", "baidu", "cloud189", "alipan"]
    order = _read_order()
    if order:
        pos = {k: i for i, k in enumerate(order)}
        blocks.sort(key=lambda b: (pos.get(b["id"], len(order)), b["id"]))
    else:
        pos = {k: i for i, k in enumerate(DEFAULT_ORDER)}
        blocks.sort(key=lambda b: (pos.get(b["id"], len(DEFAULT_ORDER)), b["id"]))


    # 「转存下载」不再作为卡片，改由首页左下角大圆按钮进入
    from .. import title as site_title
    return {"title": site_title.get_title(), "blocks": blocks, "fab": {
        "id": "share_tasks",
        "name": "转存下载",
        "status": "planned",
    }}
