"""网盘资源搜索：聚合上游 PanSou 兼容 API + 链接测活"""
import hashlib
import html as html_lib
import ipaddress
import json
import os
import re
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

import httpx
from fastapi import APIRouter

from .. import config, db, relay, flowus
from .. import dyyj, panres, panzi

router = APIRouter()


def _host_public(host: str) -> bool:
    """拒绝回环/私网/链路本地/保留地址，避免测活接口被当成 SSRF。"""
    h = str(host or "").strip().strip("[]").split(":")[0]
    if not h:
        return False
    try:
        infos = socket.getaddrinfo(h, None)
    except Exception:
        return False
    for info in infos:
        try:
            ip = ipaddress.ip_address(info[4][0])
        except Exception:
            return False
        if (ip.is_private or ip.is_loopback or ip.is_link_local
                or ip.is_reserved or ip.is_multicast or ip.is_unspecified):
            return False
    return True

SETTINGS_FILE = str(config.DATA_DIR / "search.json")
HISTORY_FILE = str(config.DATA_DIR / "search_history.json")
HISTORY_MAX = 500
_HISTORY_LOCK = threading.RLock()
_LOCK = threading.RLock()

DEFAULT_UPSTREAMS = []
CLOUD_TYPES = [
    "baidu", "aliyun", "quark", "guangya", "tianyi", "uc", "mobile",
    "115", "pikpak", "xunlei", "123", "magnet", "ed2k", "others",
]
BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)


def _defaults() -> dict:
    return {"upstreams": list(DEFAULT_UPSTREAMS), "timeout": 60,
            "relay1_url": relay.DEFAULT_URL}


def _load() -> dict:
    with _LOCK:
        d = _defaults()
        if os.path.exists(SETTINGS_FILE):
            try:
                with open(SETTINGS_FILE, "r", encoding="utf-8") as f:
                    raw = json.load(f)
                if isinstance(raw, dict):
                    d.update(raw)
            except Exception:
                pass
        if not isinstance(d.get("upstreams"), list):
            d["upstreams"] = list(DEFAULT_UPSTREAMS)
        d.pop("channels", None)
        try:
            d["timeout"] = max(5, min(120, int(d.get("timeout") or 20)))
        except Exception:
            d["timeout"] = 20
        return d


def _save(d: dict) -> None:
    with _LOCK:
        os.makedirs(os.path.dirname(SETTINGS_FILE), exist_ok=True)
        tmp = SETTINGS_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=2)
        os.replace(tmp, SETTINGS_FILE)


def _clean_upstreams(values) -> list:
    out = []
    if not isinstance(values, list):
        return out
    for v in values:
        s = str(v or "").strip().rstrip("/")
        if not re.match(r"^https?://", s, re.I):
            continue
        if s not in out:
            out.append(s)
        if len(out) >= 10:
            break
    return out


@router.get("/settings")
def get_settings():
    d = _load()
    return {
        "upstreams": d["upstreams"],
        "timeout": d["timeout"],
        "relay1_url": str(d.get("relay1_url") or relay.DEFAULT_URL),
        "relay1_default": relay.DEFAULT_URL,
        "cloud_types": CLOUD_TYPES,
        "default_upstreams": DEFAULT_UPSTREAMS,
    }


@router.put("/settings")
def put_settings(body: dict):
    d = _load()
    if isinstance(body, dict):
        if "upstreams" in body:
            d["upstreams"] = _clean_upstreams(body.get("upstreams"))
        if "timeout" in body:
            try:
                d["timeout"] = max(5, min(120, int(body.get("timeout"))))
            except Exception:
                pass
        if "relay1_url" in body:
            old_url = str(d.get("relay1_url") or relay.DEFAULT_URL)
            u = str(body.get("relay1_url") or "").strip()
            if u and not re.match(r"^https?://", u, re.I):
                return {"ok": False, "error": "资源站 地址需要以 http:// 或 https:// 开头"}
            d["relay1_url"] = u or relay.DEFAULT_URL
            if d["relay1_url"] != old_url:
                relay.reset_failures()   # 换地址后重新给自动抓取机会
    _save(d)
    return {"ok": True, "settings": {
        "upstreams": d["upstreams"], "timeout": d["timeout"],
        "relay1_url": str(d.get("relay1_url") or relay.DEFAULT_URL),
    }}


def _extract_merged(data) -> dict:
    if not isinstance(data, dict):
        return {}
    if isinstance(data.get("merged_by_type"), dict):
        return data["merged_by_type"]
    inner = data.get("data")
    if isinstance(inner, dict) and isinstance(inner.get("merged_by_type"), dict):
        return inner["merged_by_type"]
    return {}


def _call_upstream(base: str, body: dict, timeout: int) -> dict:
    started = time.time()
    url = base.rstrip("/") + "/api/search"
    last = None
    # PanSou 的 /api/search 用 GET + query 参数；POST 在当前版本会被断开
    params = dict(body or {})
    if isinstance(params.get("refresh"), bool):
        params["refresh"] = "true" if params["refresh"] else "false"
    for attempt in range(2):
        try:
            with httpx.Client(timeout=timeout, follow_redirects=True,
                              headers={"User-Agent": BROWSER_UA}) as c:
                r = c.get(url, params=params)
                r.raise_for_status()
                data = r.json()
            return {
                "ok": True,
                "base": base,
                "merged": _extract_merged(data),
                "ms": int((time.time() - started) * 1000),
            }
        except httpx.ReadTimeout as e:
            last = e
            break
        except Exception as e:
            last = e
            if attempt == 0:
                time.sleep(0.6)
                continue
            break
    raise last if last else RuntimeError("upstream failed")


def _sort_items(items: list) -> list:
    def key(it):
        dt = str(it.get("datetime") or "")
        return dt
    return sorted(items, key=key, reverse=True)




def _load_history() -> list:
    with _HISTORY_LOCK:
        try:
            with open(HISTORY_FILE, "r", encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, list):
                out = []
                for v in raw:
                    kw = str(v or "").strip()
                    if kw and kw not in out:
                        out.append(kw)
                    if len(out) >= HISTORY_MAX:
                        break
                return out
        except Exception:
            pass
        return []


def _save_history(items: list) -> None:
    with _HISTORY_LOCK:
        os.makedirs(os.path.dirname(HISTORY_FILE), exist_ok=True)
        tmp = HISTORY_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(items[:HISTORY_MAX], f, ensure_ascii=False, indent=2)
        os.replace(tmp, HISTORY_FILE)


@router.get("/history")
def get_history():
    return {"ok": True, "items": _load_history()}


@router.post("/history")
def add_history(body: dict):
    body = body if isinstance(body, dict) else {}
    kw = str(body.get("kw") or "").strip()
    if not kw:
        return {"ok": False, "error": "关键词不能为空"}
    items = [x for x in _load_history() if x != kw]
    items.insert(0, kw)
    _save_history(items)
    return {"ok": True, "items": items[:HISTORY_MAX]}


@router.delete("/history")
def clear_history(kw: str = ""):
    kw = (kw or "").strip()
    if kw:
        items = [x for x in _load_history() if x != kw]
    else:
        items = []
    _save_history(items)
    return {"ok": True, "items": items}


@router.post("/search")
def search(body: dict):
    body = body if isinstance(body, dict) else {}
    kw = str(body.get("kw") or "").strip()
    if not kw:
        return {"ok": False, "error": "关键词不能为空"}

    # mode: all=本地+盘搜（兼容旧调用）；local=只查本地资源站；pansou=只查盘搜
    mode = str(body.get("mode") or "all").strip().lower()
    if mode not in ("all", "local", "pansou"):
        mode = "all"

    started = time.time()
    d = _load()
    timeout = d["timeout"]
    upstreams = d["upstreams"]

    # 首次搜索默认强制刷新；续查（持续搜索）传 refresh=false 只读盘搜缓存
    refresh = body.get("refresh", True)
    if isinstance(refresh, str):
        refresh = refresh.strip().lower() not in ("", "0", "false", "no", "off")
    payload = {"kw": kw, "res": "merge", "src": "all", "refresh": bool(refresh)}

    results = []
    if upstreams and mode != "local":
        with ThreadPoolExecutor(max_workers=max(1, len(upstreams))) as ex:
            futs = {ex.submit(_call_upstream, u, payload, timeout): u for u in upstreams}
            for fut in as_completed(futs):
                base = futs[fut]
                try:
                    results.append(fut.result())
                except Exception as e:
                    results.append({"ok": False, "base": base, "error": str(e), "ms": 0})

    merged = {}
    # pansou 模式只取上游结果，但本地条目仍要参与去重（relay_keys / seen）
    local_merged = merged if mode != "pansou" else {}
    seen = set()
    invalid = db.search_invalid_urls()
    relay_keys = set()

    # 资源站：先按标题匹配本地库，命中条目在前端置顶展示
    relay_words = [w for w in re.split(r"\s+", kw) if w]
    for it in db.relay_search(relay_words, 300):
        u = str(it.get("url") or "").strip()
        key = _norm_url(u)
        ptype = str(it.get("platform") or "")
        if not u or not key or not ptype or key in invalid or key in relay_keys:
            continue
        relay_keys.add(key)
        seen.add(u)
        local_merged.setdefault(ptype, []).append({
            "url": u,
            "password": str(it.get("password") or ""),
            "note": str(it.get("title") or ""),
            "datetime": (str(it.get("batch_date") or "") + " 00:00:00").strip(),
            "source": relay.SOURCE_NAME,
            "relay": True,
            "images": [],
        })

    # FlowUs 资源站：新短链的 FlowUs 分享页/子页，与旧资源站并存，来源同名
    for it in db.flowus_search(relay_words, 300):
        u = str(it.get("url") or "").strip()
        key = _norm_url(u)
        ptype = str(it.get("platform") or "")
        if not u or not key or not ptype or key in invalid or key in relay_keys:
            continue
        relay_keys.add(key)
        seen.add(u)
        local_merged.setdefault(ptype, []).append({
            "url": u,
            "password": str(it.get("password") or ""),
            "note": str(it.get("title") or ""),
            "datetime": (str(it.get("batch_date") or "") + " 00:00:00").strip(),
            "source": flowus.SOURCE_NAME,
            "relay": True,
            "flowus": True,
            "images": [],
        })

    # 电影云集：本地缓存的腾讯文档资源表，命中的也置顶展示
    for it in db.dyyj_search(relay_words, 300):
        u = str(it.get("url") or "").strip()
        key = _norm_url(u)
        ptype = str(it.get("platform") or "")
        if not u or not key or not ptype or key in invalid or key in relay_keys:
            continue
        relay_keys.add(key)
        seen.add(u)
        local_merged.setdefault(ptype, []).append({
            "url": u,
            "password": str(it.get("password") or ""),
            "note": str(it.get("title") or ""),
            "datetime": (str(it.get("batch_date") or "") + " 00:00:00").strip(),
            "source": dyyj.SOURCE_NAME,
            "relay": True,
            "dyyj": True,
            "category": str(it.get("category") or ""),
            "images": [],
        })

    # Github 资源导航：仓库里的 Markdown 分类文档，命中的同样置顶
    for it in db.panres_search(relay_words, 300):
        u = str(it.get("url") or "").strip()
        key = _norm_url(u)
        ptype = str(it.get("platform") or "")
        if not u or not key or not ptype or key in invalid or key in relay_keys:
            continue
        relay_keys.add(key)
        seen.add(u)
        when = str(it.get("item_time") or "").strip()
        if not when:
            when = (str(it.get("batch_date") or "") + " 00:00:00").strip()
        local_merged.setdefault(ptype, []).append({
            "url": u,
            "password": str(it.get("password") or ""),
            "note": str(it.get("title") or ""),
            "datetime": when,
            "source": panres.SOURCE_NAME,
            "relay": True,
            "panres": True,
            "category": str(it.get("category") or ""),
            "images": [],
        })

    # 盘子影视：公开 Telegram 频道（与「盘子🎦影视库」同源），命中的同样置顶
    for it in db.panzi_search(relay_words, 300):
        u = str(it.get("url") or "").strip()
        key = _norm_url(u)
        ptype = str(it.get("platform") or "")
        if not u or not key or not ptype or key in invalid or key in relay_keys:
            continue
        relay_keys.add(key)
        seen.add(u)
        when = str(it.get("item_time") or "").strip()
        if not when:
            when = (str(it.get("batch_date") or "") + " 00:00:00").strip()
        local_merged.setdefault(ptype, []).append({
            "url": u,
            "password": str(it.get("password") or ""),
            "note": str(it.get("title") or ""),
            "datetime": when,
            "source": panzi.SOURCE_NAME,
            "relay": True,
            "panzi": True,
            "category": str(it.get("category") or ""),
            "images": [],
        })

    def _add(t, it):
        u = str(it.get("url") or "").strip()
        if not u or u in seen:
            return
        key = _norm_url(u)
        if key in invalid or key in relay_keys:
            return
        seen.add(u)
        merged.setdefault(str(t), []).append({
            "url": u,
            "password": str(it.get("password") or ""),
            "note": str(it.get("note") or it.get("work_title") or ""),
            "datetime": str(it.get("datetime") or ""),
            "source": str(it.get("source") or ""),
            "images": it.get("images") if isinstance(it.get("images"), list) else [],
        })

    for res in results:
        if not res.get("ok"):
            continue
        for t, items in (res.get("merged") or {}).items():
            if not isinstance(items, list):
                continue
            for it in items:
                if isinstance(it, dict):
                    _add(t, it)

    counts = {}
    total = 0
    for t in list(merged.keys()):
        items = _sort_items(merged[t])
        merged[t] = items
        if items:
            counts[t] = len(items)
            total += len(items)
        else:
            merged.pop(t, None)

    sources = [{
        "base": r.get("base"),
        "ok": bool(r.get("ok")),
        "count": sum(len(v) for v in (r.get("merged") or {}).values() if isinstance(v, list)) if r.get("ok") else 0,
        "ms": r.get("ms", 0),
        "error": r.get("error") or "",
    } for r in results]

    # local 模式只查本地库，本地查询成功即算成功（未配置盘搜地址也不影响）
    if mode == "local":
        ok = True
        err = ""
        elapsed = int((time.time() - started) * 1000)
    else:
        # 没有配置盘搜地址时只少了盘搜结果，内置资源站照常可用，不算失败
        ok = any(r.get("ok") for r in results) or total > 0 or not upstreams
        elapsed = max([r.get("ms", 0) for r in results] or [0])
        if ok:
            err = ""
        else:
            err = "PanSou 未返回结果，请检查地址和容器状态"
    return {
        "ok": ok,
        "kw": kw,
        "mode": mode,
        "total": total,
        "counts": counts,
        "merged_by_type": merged,
        "sources": sources,
        "elapsed_ms": elapsed,
        "error": err,
    }


# ---------------------------------------------------------------------------
# 链接测活（移植自 pansou-edge 的判定逻辑，宁缺毋滥）
# ---------------------------------------------------------------------------
_CHECK_CACHE = {}
_CHECK_TTL = 600
PROBE_TIMEOUT = 7

# 已确认失效的链接存 SQLite（tasks.db 的 search_invalid 表），搜索结果里不再返回
# 只记录「明确失效」；需要提取码/格式错误/域名不对等可能误判的情况不记录
_INVALID_RECORD_RX = re.compile(r"屏蔽|删除|封禁|违规|失效|不存在|为空|取消|过期|受限")
_INVALID_SKIP_RX = re.compile(r"提取码|密码|格式|域名|无法检测|磁力")


def _norm_url(url: str) -> str:
    """归一化链接：去掉 query/fragment、末尾斜杠，统一小写。"""
    u = str(url or "").strip()
    if not u:
        return ""
    u = re.sub(r"[?#].*$", "", u)
    return u.rstrip("/").lower()


def _maybe_mark_invalid(url, out):
    """把明确失效的测活结果写入本地屏蔽名单。"""
    if (out or {}).get("status") != "invalid":
        return
    msg = str((out or {}).get("message") or "")
    if _INVALID_RECORD_RX.search(msg) and not _INVALID_SKIP_RX.search(msg):
        _mark_invalid(url)


def _mark_invalid(url: str):
    key = _norm_url(url)
    if key:
        db.mark_search_invalid(key)


INVALID_MARKERS = [
    "分享已失效", "分享的文件已经被取消", "分享文件已失效", "分享链接已失效",
    "该分享已失效", "链接已失效", "已过期或被删除", "分享不存在", "分享已被取消",
    "该分享已被取消", "文件已删除", "你访问的页面不存在", "你访问的分享不存在",
    "你所访问的页面不存在", "分享者已删除", "链接不存在", "资源已失效",
    "分享已被删除", "内容已被删除",
]
VALID_MARKERS = [
    "提取文件", "分享的文件", "输入提取码", "请输入访问密码", "file_list",
    "分享者", "文件列表", "请输入访问码",
]


def _mk(status, label, message, method, started):
    return {
        "status": status,
        "valid": True if status == "valid" else (False if status == "invalid" else None),
        "label": label,
        "message": message,
        "method": method,
        "latency_ms": int((time.time() - started) * 1000),
    }


def _identify_type(url: str) -> str:
    u = (url or "").lower()
    if "pan.baidu.com" in u or "yun.baidu.com" in u:
        return "baidu"
    if "aliyundrive.com" in u or "alipan.com" in u or "alishare" in u:
        return "aliyun"
    if "quark.cn" in u:
        return "quark"
    if "115.com" in u or "115cdn.com" in u:
        return "115"
    if re.search(r"123(?:pan|684|685|865|912|951|957)\.", u):
        return "123"
    if "cloud.189.cn" in u or "h5.cloud.189.cn" in u:
        return "tianyi"
    if "drive.uc.cn" in u:
        return "uc"
    if "caiyun.139.com" in u or "yun.139.com" in u:
        return "mobile"
    if "pan.xunlei.com" in u:
        return "xunlei"
    if "guangyapan" in u or "guangya" in u:
        return "guangya"
    if "pikpak" in u:
        return "pikpak"
    if u.startswith("magnet:"):
        return "magnet"
    if u.startswith("ed2k:"):
        return "ed2k"
    return "others"


def _extract_id(url, pattern):
    m = re.search(pattern, url or "", re.I)
    return m.group(1) if m else ""


# 各网盘官方域名：用于识别仿冒/拼写错误的链接
_OFFICIAL_HOSTS = {
    "aliyun": ("aliyundrive.com", "alipan.com"),
    "quark": ("quark.cn",),
    "baidu": ("baidu.com",),
    "123": ("123pan.com", "123684.com", "123685.com", "123865.com",
            "123912.com", "123951.com", "123957.com"),
    "115": ("115.com", "115cdn.com"),
    "tianyi": ("189.cn",),
    "uc": ("uc.cn",),
    "xunlei": ("xunlei.com",),
    "guangya": ("guangyapan.com", "guangya.com"),
}


def _quark_list_has_content(items) -> bool:
    """根目录/某层列表里是否有真实内容。

    夸克分享根目录经常只放一个空文件夹（新建文件夹），此时分享状态正常、
    但转存不出任何文件，应判为失效。文件夹的 include_items 是直接子项数。
    """
    for x in items or []:
        if int(x.get("size") or 0) > 0:
            return True
        inc = x.get("include_items")
        if inc is None:
            return True          # 没有子项计数，保守视为有内容
        if int(inc) > 0:
            return True
    return False


def _host_of(url: str) -> str:
    try:
        from urllib.parse import urlparse
        return (urlparse(url).hostname or "").lower()
    except Exception:
        return ""


def _bad_share_link(url, drive, label, started):
    """提取不到分享 ID 时统一判失效。

    官方域名但 ID 不对 = 链接格式错误；非官方域名 = 仿冒域名/已换绑，
    两种都无法解析出真实内容，继续显示「未知」会让失效链接看起来还有希望。
    """
    host = _host_of(url)
    for d in _OFFICIAL_HOSTS.get(drive, ()):
        if host and (host == d or host.endswith("." + d)):
            return _mk("invalid", "已失效",
                       f"{label}分享链接格式不正确", "api", started)
    if host:
        return _mk("invalid", "已失效",
                   f"链接域名不是{label}官方地址（{host}）", "api", started)
    return _mk("invalid", "已失效", f"{label}分享链接格式不正确", "api", started)


def _pwd_from_url(url):
    q = (url or "").split("?", 1)[1] if "?" in (url or "") else ""
    if not q:
        return ""
    m = re.search(r"(?:提取码|访问码|密码|password|passcode|pwd|code)\s*[:：=]?\s*([A-Za-z0-9]{4})", q, re.I)
    if not m:
        m = re.match(r"^([A-Za-z0-9]{4})(?:$|[&#])", q)
    return m.group(1) if m else ""


def _probe_page(url, started, referer=None):
    headers = {
        "User-Agent": BROWSER_UA,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9",
    }
    if referer:
        headers["Referer"] = referer
    try:
        from urllib.parse import urlparse
        _h = urlparse(url).hostname or ""
        if not _host_public(_h):
            return _mk("unknown", "未知", "链接地址不允许访问", "page", started)
        from urllib.parse import urljoin
        with httpx.Client(timeout=PROBE_TIMEOUT, follow_redirects=False) as c:
            r = c.get(url, headers=headers)
            if r.status_code in (301, 302, 303, 307, 308):
                loc = urljoin(url, r.headers.get("location") or "")
                _lh = urlparse(loc).hostname or ""
                if not _host_public(_lh):
                    return _mk("unknown", "未知", "跳转地址不允许访问",
                               "page", started)
                r = c.get(loc, headers=headers)
    except Exception:
        return _mk("unknown", "未知", "页面请求失败或超时", "page", started)

    if r.status_code in (404, 410):
        return _mk("invalid", "已失效", f"HTTP {r.status_code} 页面不存在", "page", started)
    if r.status_code >= 500:
        return _mk("unknown", "未知", f"HTTP {r.status_code} 站点异常", "page", started)

    html = r.text or ""
    if len(html) < 64:
        return _mk("unknown", "未知", "页面内容过短", "page", started)
    if len(html) < 30000 and re.search(
        r'wpk-bid|__NUXT__|content="clouddrive"|<meta name="data-fact"|'
        r'<div id="app"></div>|<div id="root"></div>', html, re.I
    ):
        return _mk("unknown", "未知", "该网盘页面为前端渲染，暂无法自动判定", "page", started)

    for m in INVALID_MARKERS:
        if m in html:
            return _mk("invalid", "已失效", f"命中失效特征「{m}」", "page", started)
    for m in VALID_MARKERS:
        if m in html:
            return _mk("valid", "有效", f"命中有效特征「{m}」", "page", started)
    return _mk("unknown", "未知", "页面可访问但无法判定状态", "page", started)


def _post_json(url, payload, headers):
    with httpx.Client(timeout=PROBE_TIMEOUT, follow_redirects=True) as c:
        return c.post(url, json=payload, headers=headers)


def _post_form(url, body, headers):
    with httpx.Client(timeout=PROBE_TIMEOUT, follow_redirects=True) as c:
        return c.post(url, content=body, headers=headers)


def _get_json(url, headers):
    with httpx.Client(timeout=PROBE_TIMEOUT, follow_redirects=True) as c:
        return c.get(url, headers=headers)


def _check_aliyun(url, pwd, started):
    share_id = _extract_id(url, r"(?:aliyundrive|alipan|alishare)\.com/(?:s|share)/([A-Za-z0-9_-]+)")
    if not share_id:
        return _bad_share_link(url, "aliyun", "阿里云盘", started)
    try:
        r = _post_json(
            "https://api.aliyundrive.com/adrive/v3/share_link/get_share_by_anonymous?share_id=" + share_id,
            {"share_id": share_id},
            {"Content-Type": "application/json", "User-Agent": BROWSER_UA,
             "Origin": "https://www.alipan.com", "Referer": "https://www.alipan.com/",
             "X-Canary": "client=web,app=share,version=v2.3.1"},
        )
    except Exception:
        return _mk("unknown", "未知", "接口请求超时", "api", started)
    try:
        j = r.json()
    except Exception:
        return _mk("unknown", "未知", "接口返回非 JSON", "api", started)

    code = str(j.get("code") or "")
    if code:
        low = code.lower()
        if any(k in low for k in ("cancelled", "canceled", "notfound", "expired", "forbidden", "disabled", "illegal", "invalid")):
            return _mk("invalid", "已失效", str(j.get("message") or code), "api", started)
        if any(k in low for k in ("exceed", "frequency", "limit")):
            return _mk("unknown", "未知", str(j.get("message") or "请求过于频繁"), "api", started)
        return _mk("unknown", "未知", str(j.get("message") or code), "api", started)

    if r.status_code in (404, 410):
        return _mk("invalid", "已失效", f"分享不存在（接口 HTTP {r.status_code}）", "api", started)
    if r.status_code != 200:
        return _mk("unknown", "未知", f"接口返回 HTTP {r.status_code}", "api", started)

    if j.get("share_name") or j.get("display_name") or isinstance(j.get("file_count"), int):
        need = bool(j.get("share_pwd") or j.get("has_pwd"))
        if need:
            if not pwd:
                return _mk("invalid", "已失效", "需要提取码，链接未提供", "api", started)
            # 阿里匿名接口无法校验提取码，提供后按有效处理，避免误杀
            return _mk("valid", "有效", "分享在线（已提供提取码，未校验）", "api", started)
        return _mk("valid", "有效", "分享在线", "api", started)
    return _mk("unknown", "未知", f"接口未返回有效信息：{j.get('message') or ''}", "api", started)


def _quark_detail_json(pwd_id, stoken, pdir_fid="0"):
    q = httpx.QueryParams({
        "pr": "ucpro", "fr": "pc", "pwd_id": pwd_id,
        "stoken": stoken, "pdir_fid": pdir_fid, "force": "0",
        "_page": "1", "_size": "50", "_fetch_banner": "0",
        "_fetch_share": "1", "_fetch_total": "1",
        "_sort": "file_type:asc,updated_at:desc",
    })
    r = _get_json(
        "https://drive-pc.quark.cn/1/clouddrive/share/sharepage/detail?"
        + str(q),
        {"User-Agent": BROWSER_UA,
         "Origin": "https://pan.quark.cn",
         "Referer": "https://pan.quark.cn/"})
    return r.json()


_QUARK_VERIFY_MAX_DEPTH = 3
_QUARK_VERIFY_MAX_PROBES = 6


def _quark_verify_detail(pwd_id, stoken, j2, depth=0, counter=None):
    """递归确认夸克分享里存在真实文件（非空文件、非空文件夹）。

    返回 (status, message)：valid / invalid / unknown。
    - 列表为空且 _total>0：内容不可查看（例如分享者账号被封禁），判失效；
    - 列表为空且 _total=0：分享内容为空，判失效；
    - 只有空文件夹或 0 字节文件：判失效；
    - 超过下钻深度/探测次数仍未能确认：返回 unknown（由调用方保守按有效处理）。
    """
    if counter is None:
        counter = {"n": 0}
    d2 = (j2 or {}).get("data") or {}
    items = d2.get("list") or []
    meta_total = int(((j2 or {}).get("metadata") or {}).get("_total") or 0)
    if not items:
        if meta_total > 0:
            return "invalid", "分享内容为空或无法查看"
        return "invalid", "分享内容为空或已被删除"
    pending = []
    for it in items:
        if not isinstance(it, dict):
            continue
        if not it.get("dir"):
            size = it.get("size")
            if size is None or int(size or 0) > 0:
                return "valid", "分享内含文件"
            continue   # 0 字节空文件不算有效内容
        inc = it.get("include_items")
        if inc is not None and int(inc) <= 0:
            continue   # 空文件夹
        fid = it.get("fid") or ""
        if not fid or depth >= _QUARK_VERIFY_MAX_DEPTH or counter["n"] >= _QUARK_VERIFY_MAX_PROBES:
            return "unknown", "无法继续确认文件夹内容"
        pending.append(fid)
    if not pending:
        return "invalid", "分享内容为空（只有空文件夹或空文件）"
    any_unknown = False
    for fid in pending:
        counter["n"] += 1
        try:
            j3 = _quark_detail_json(pwd_id, stoken, fid)
        except Exception:
            any_unknown = True
            continue
        if j3.get("code") not in (None, 0):
            any_unknown = True
            continue
        st, msg = _quark_verify_detail(pwd_id, stoken, j3, depth + 1, counter)
        if st in ("valid", "invalid"):
            return st, msg
        any_unknown = True
    if any_unknown:
        return "unknown", "无法确认文件夹内容"
    return "invalid", "分享内容为空（只有空文件夹或空文件）"


def _check_quark(url, pwd, started):
    pwd_id = _extract_id(url, r"quark\.cn/s/([A-Za-z0-9_-]+)")
    if not pwd_id:
        return _bad_share_link(url, "quark", "夸克", started)
    try:
        r = _post_json(
            "https://drive-pc.quark.cn/1/clouddrive/share/sharepage/token?pr=ucpro&fr=pc&uc_param_str=",
            {"pwd_id": pwd_id, "passcode": pwd or ""},
            {"Content-Type": "application/json", "User-Agent": BROWSER_UA,
             "Origin": "https://pan.quark.cn", "Referer": "https://pan.quark.cn/"},
        )
    except Exception:
        return _probe_page(url, started, "https://pan.quark.cn/")
    try:
        j = r.json()
    except Exception:
        return _probe_page(url, started, "https://pan.quark.cn/")
    if isinstance(j, dict) and j.get("code") is not None:
        code = int(j.get("code"))
        msg = str(j.get("message") or "")
        if code == 0 and j.get("data"):
            stoken = ((j.get("data") or {}).get("stoken") or "")
            if stoken:
                # token 只能证明分享 ID 还存在；内容被屏蔽/和谐时依然会返回 token，
                # 所以继续查 detail 里的 share.status 与违规标记，避免误报「有效」
                try:
                    j2 = _quark_detail_json(pwd_id, stoken, "0")
                    d2 = (j2 or {}).get("data") or {}
                    share = d2.get("share") or {}
                    status = share.get("status")
                    if status not in (None, 1):
                        return _mk("invalid", "已失效",
                                   "分享已被屏蔽或删除", "api", started)
                    vst, vmsg = _quark_verify_detail(pwd_id, stoken, j2)
                    if vst == "invalid":
                        return _mk("invalid", "已失效", vmsg, "api", started)
                except Exception:
                    pass
            return _mk("valid", "有效", "分享 token 获取成功", "api", started)
        if code in (41004, 41006, 41010, 41011, 41012, 41013, 41027, 31001,
                    41031):
            return _mk("invalid", "已失效", msg or "分享已失效或被删除", "api", started)
        if code in (41008, 41001, 41002):
            if not pwd:
                return _mk("invalid", "已失效", "需要提取码，链接未提供", "api", started)
            return _mk("invalid", "已失效", "提取码不正确或分享已失效", "api", started)
        # 未列出的 code 里，消息明确提到封禁/失效也按失效处理（如 41031 分享者封禁）
        if re.search(r"封禁|失效|不存在|删除|取消|过期|违规|受限", msg):
            return _mk("invalid", "已失效", msg or "分享已失效或被删除", "api", started)
    return _probe_page(url, started, "https://pan.quark.cn/")


def _check_baidu(url, pwd, started):
    surl = _extract_id(url, r"baidu\.com/(?:s/1|s/|share/init\?surl=)([A-Za-z0-9_-]+)")
    if not surl:
        return _bad_share_link(url, "baidu", "百度网盘", started)

    # 百度 wxlist 的正确调用方式：UA 必须是 netdisk，必须 POST body，shorturl 必须带 1 前缀
    # errno 0=可访问；-130+mispwd-9=密码错误/需要密码；-130+1=链接失效；2=链接不存在
    shorturl = surl if surl.startswith("1") else "1" + surl
    api = "https://pan.baidu.com/share/wxlist?channel=weixin&version=2.2.2&clienttype=25&web=1"
    body = (f"shorturl={shorturl}&dir=&root=1&pwd={pwd or ''}"
            f"&page=1&num=1000&order=time")
    try:
        r = _post_form(api, body, {
            "User-Agent": "netdisk",
            "Content-Type": "application/x-www-form-urlencoded",
        })
        j = r.json()
    except Exception:
        return _mk("unknown", "未知", "接口请求失败或超时", "api", started)

    if not isinstance(j, dict):
        return _mk("unknown", "未知", "接口返回非 JSON", "api", started)

    errno = j.get("errno")
    if errno == 0:
        d = j.get("data") or {}
        n = d.get("fileNums")
        msg = f"分享可访问，共 {n} 个文件" if isinstance(n, int) and n > 0 else "分享可访问"
        return _mk("valid", "有效", msg, "api", started)
    if errno == -130:
        et = str(j.get("errtype") or "")
        if et == "mispwd-9":
            if not pwd:
                return _mk("invalid", "已失效", "需要提取码，链接未提供", "api", started)
            return _mk("invalid", "已失效", "提取码不正确", "api", started)
        return _mk("invalid", "已失效", "链接已失效或内容不可访问", "api", started)
    if errno == 2:
        return _mk("invalid", "已失效", "链接不存在或格式错误", "api", started)
    if errno == 9019:
        return _mk("unknown", "未知", "接口要求安全验证，暂时无法判定", "api", started)
    return _mk("unknown", "未知", f"接口返回 errno {errno}", "api", started)


def _check_123(url, pwd, started):
    share_key = _extract_id(
        url, r"123(?:pan|684|685|865|912|951|957)\.(?:com|cn|net)/s/([A-Za-z0-9_-]+)")
    if not share_key:
        return _bad_share_link(url, "123", "123网盘", started)
    m = re.match(r"^https?://([^/]+)", url or "", re.I)
    host = m.group(1) if m else "www.123684.com"
    if not re.fullmatch(r"(?:www\.)?123(?:pan|684|685|865|912|951|957)\.(?:com|cn|net)",
                        host.lower()):
        return _bad_share_link(url, "123", "123网盘", started)
    pass_pwd = pwd or _pwd_from_url(url)
    api = (f"https://{host}/b/api/share/get?limit=100&next=1&orderBy=share_id&orderDirection=desc"
           f"&shareKey={share_key}&SharePwd={pass_pwd}&ParentFileId=0&Page=1")
    try:
        r = _get_json(api, {"User-Agent": BROWSER_UA,
                            "Accept": "application/json, text/plain, */*",
                            "Referer": f"https://{host}/s/{share_key}"})
    except Exception:
        return _mk("unknown", "未知", f"分享域名 {host} 不可达（可能已停用），无法判定", "api", started)
    if r.status_code == 200:
        try:
            j = r.json()
        except Exception:
            j = None
        if isinstance(j, dict) and j.get("code") is not None:
            code = int(j.get("code"))
            msg = str(j.get("message") or "")
            if code == 0:
                need = bool((j.get("data") or {}).get("SharePwd"))
                return _mk("valid", "有效·需提取码" if need else "有效", "分享信息获取成功", "api", started)
            if code == 5103 and re.search(r"提取码|密码|访问码", msg):
                if not pass_pwd:
                    return _mk("invalid", "已失效", "需要提取码，链接未提供", "api", started)
                return _mk("invalid", "已失效", "提取码不正确或分享已失效", "api", started)
            if code in (5103, 5104, 5105, 400, 50001, 404, 1001, 5113):
                return _mk("invalid", "已失效", msg or "分享不存在或已失效", "api", started)
            if re.search(r"过期|失效|不存在|删除|取消|违规", msg):
                return _mk("invalid", "已失效", msg, "api", started)
    return _probe_page(url, started, f"https://{host}/")


def _check_115(url, pwd, started):
    code = _extract_id(url, r"115(?:cdn)?\.com/s/([A-Za-z0-9_-]+)")
    if not code:
        return _bad_share_link(url, "115", "115网盘", started)
    pass_pwd = pwd or _pwd_from_url(url)
    api = f"https://webapi.115.com/share/snap?share_code={code}&offset=0&limit=20"
    if pass_pwd:
        api += "&receive_code=" + pass_pwd
    try:
        r = _get_json(api, {"User-Agent": BROWSER_UA,
                            "Accept": "application/json, text/plain, */*",
                            "Referer": "https://115.com/"})
    except Exception:
        return _probe_page(url, started, "https://115.com/")
    if r.status_code == 200:
        try:
            j = r.json()
        except Exception:
            j = None
        if isinstance(j, dict) and j.get("errno") is not None:
            errno = int(j.get("errno"))
            msg = str(j.get("error") or "")
            if errno in (4100033, 4100034, 4100004, 4100009, 4100010, 990002):
                return _mk("invalid", "已失效", msg or "分享已失效或被删除", "api", started)
            if errno in (4100012, 4100008):
                if not pass_pwd:
                    return _mk("invalid", "已失效", "需要提取码，链接未提供", "api", started)
                return _mk("invalid", "已失效", "提取码不正确或分享已失效", "api", started)
            if j.get("state") is True or isinstance((j.get("data") or {}).get("list"), list):
                return _mk("valid", "有效", "分享信息获取成功", "api", started)
            if errno == 990001:
                return _mk("unknown", "未知", "接口要求登录，无法自动判定", "api", started)
    return _probe_page(url, started, "https://115.com/")


def _check_tianyi(url, pwd, started):
    code = _extract_id(url, r"cloud\.189\.cn/(?:t/|web/share\?code=|share\?code=)([A-Za-z0-9]+)")
    if not code:
        return _bad_share_link(url, "tianyi", "天翼云盘", started)
    share_code = code + (f"（访问码：{pwd}）" if pwd else "")
    try:
        r = httpx.get(
            "https://cloud.189.cn/api/open/share/getShareInfoByCodeV2.action",
            params={"noCache": f"{time.time():.6f}", "shareCode": share_code},
            headers={"User-Agent": BROWSER_UA, "Referer": url, "sign-type": "1"},
            timeout=PROBE_TIMEOUT, follow_redirects=True,
        )
    except Exception:
        return _mk("unknown", "未知", "接口请求失败或超时", "api", started)

    body = r.text or ""
    if "<shareVO>" in body:
        need = "<needAccessCode>1</needAccessCode>" in body
        if need and not pwd:
            return _mk("invalid", "已失效", "需要提取码，链接未提供", "api", started)
        return _mk("valid", "有效", "分享可访问", "api", started)

    if "<error>" in body:
        m = re.search(r"<message>([^<]*)</message>", body)
        msg = m.group(1) if m else ""
        low = (msg + body).lower()
        if "accesscode" in low or "访问码" in msg or "提取码" in msg:
            if not pwd:
                return _mk("invalid", "已失效", "需要提取码，链接未提供", "api", started)
            return _mk("invalid", "已失效", "提取码不正确", "api", started)
        if "notfound" in low or "不存在" in msg or "失效" in msg:
            return _mk("invalid", "已失效", msg or "链接不存在", "api", started)
        return _mk("invalid", "已失效", msg or "链接已失效", "api", started)

    return _mk("unknown", "未知", "接口返回无法识别的内容", "api", started)


_UC_SHARE_API = "https://pc-api.uc.cn/1/clouddrive/share/sharepage/token?pr=UCBrowser&fr=pc"


def _check_uc(url, pwd, started):
    pwd_id = _extract_id(url, r"drive\.uc\.cn/s/([A-Za-z0-9_-]+)")
    if not pwd_id:
        return _bad_share_link(url, "uc", "UC网盘", started)
    try:
        r = _post_json(
            _UC_SHARE_API,
            {"pwd_id": pwd_id, "passcode": pwd or "", "support_visit_limit_private_share": True},
            {"Content-Type": "application/json", "User-Agent": BROWSER_UA,
             "Origin": "https://drive.uc.cn", "Referer": "https://drive.uc.cn/"},
        )
        j = r.json()
    except Exception:
        return _probe_page(url, started, "https://drive.uc.cn/")

    if not isinstance(j, dict) or j.get("code") is None:
        return _probe_page(url, started, "https://drive.uc.cn/")
    code = int(j.get("code"))
    msg = str(j.get("message") or "")
    if code == 0 and j.get("data"):
        return _mk("valid", "有效", "分享 token 获取成功", "api", started)
    if code in (41004, 41006, 41010, 41011, 41012, 41013, 41027, 31001):
        return _mk("invalid", "已失效", msg or "分享已失效或被删除", "api", started)
    if code in (41008, 41001, 41002):
        if not pwd:
            return _mk("invalid", "已失效", "需要提取码，链接未提供", "api", started)
        return _mk("invalid", "已失效", "提取码不正确或分享已失效", "api", started)
    if re.search(r"失效|不存在|删除|取消|过期", msg):
        return _mk("invalid", "已失效", msg, "api", started)
    return _mk("unknown", "未知", msg or f"接口返回 code {code}", "api", started)


# 迅雷分享检测需要 captcha_token：由 xluser 的 shield/captcha/init 按固定盐值迭代 MD5 生成
_XUNLEI_SIGN_PARTS = [
    "uWRwO7gPfdPB/0NfPtfQO+71",
    "F93x+qPluYy6jdgNpq+lwdH1ap6WOM+nfz8/V",
    "0HbpxvpXFsBK5CoTKam",
    "dQhzbhzFRcawnsZqRETT9AuPAJ+wTQso82mRv",
    "SAH98AmLZLRa6DB2u68sGhyiDh15guJpXhBzI",
    "unqfo7Z64Rie9RNHMOB",
    "7yxUdFADp3DOBvXdz0DPuKNVT35wqa5z0DEyEvf",
    "RBG",
    "ThTWPG5eC0UBqlbQ+04nZAptqGCdpv9o55A",
]
_XUNLEI_CLIENT_ID = "ZUBzD9J_XPXfn7f7"
_XUNLEI_DEVICE_ID = "5505bd0cab8c9469b98e5891d9fb3e0d"
_XUNLEI_CLIENT_VERSION = "1.10.0.2633"
_XUNLEI_PACKAGE = "com.xunlei.browser"
_XUNLEI_TOKEN = {"value": "", "exp": 0.0}
_XUNLEI_LOCK = threading.Lock()


def _xunlei_captcha_token():
    with _XUNLEI_LOCK:
        if _XUNLEI_TOKEN["value"] and time.time() < _XUNLEI_TOKEN["exp"]:
            return _XUNLEI_TOKEN["value"]
        ts = str(int(time.time() * 1000))
        content = _XUNLEI_CLIENT_ID + _XUNLEI_CLIENT_VERSION + _XUNLEI_PACKAGE + _XUNLEI_DEVICE_ID + ts
        for part in _XUNLEI_SIGN_PARTS:
            content = hashlib.md5((content + part).encode()).hexdigest()
        payload = {
            "action": "get:/drive/v1/share",
            "captcha_token": "",
            "client_id": _XUNLEI_CLIENT_ID,
            "device_id": _XUNLEI_DEVICE_ID,
            "meta": {
                "timestamp": ts,
                "captcha_sign": "1." + content,
                "client_version": _XUNLEI_CLIENT_VERSION,
                "package_name": _XUNLEI_PACKAGE,
            },
            "redirect_uri": "xlaccsdk01://xunlei.com/callback?state=harbor",
        }
        headers = {
            "Accept": "application/json;charset=UTF-8",
            "Content-Type": "application/json",
            "x-device-id": _XUNLEI_DEVICE_ID,
            "x-client-id": _XUNLEI_CLIENT_ID,
            "x-client-version": _XUNLEI_CLIENT_VERSION,
            "User-Agent": BROWSER_UA,
        }
        body = _post_json("https://xluser-ssl.xunlei.com/v1/shield/captcha/init", payload, headers).json()
        token = (body or {}).get("captcha_token") or ""
        if token:
            _XUNLEI_TOKEN["value"] = token
            _XUNLEI_TOKEN["exp"] = time.time() + 240
        return token


def _check_xunlei(url, pwd, started):
    share_id = _extract_id(url, r"pan\.xunlei\.com/s/([A-Za-z0-9_-]+)")
    if not share_id:
        return _bad_share_link(url, "xunlei", "迅雷云盘", started)
    try:
        token = _xunlei_captcha_token()
        headers = {
            "Accept": "*/*",
            "Content-Type": "application/json",
            "Origin": "https://pan.xunlei.com",
            "Referer": "https://pan.xunlei.com/",
            "User-Agent": BROWSER_UA,
            "x-client-id": _XUNLEI_CLIENT_ID,
            "x-device-id": _XUNLEI_DEVICE_ID,
        }
        if token:
            headers["x-captcha-token"] = token
        r = httpx.get(
            "https://api-pan.xunlei.com/drive/v1/share",
            params={"share_id": share_id, "pass_code": pwd or "", "limit": 100,
                    "pass_code_token": "", "page_token": "", "thumbnail_size": "SIZE_SMALL"},
            headers=headers, timeout=PROBE_TIMEOUT, follow_redirects=True,
        )
    except Exception:
        return _mk("unknown", "未知", "接口请求失败或超时", "api", started)

    if r.status_code in (403, 404):
        return _mk("invalid", "已失效", "分享不存在或已失效", "api", started)
    try:
        j = r.json()
    except Exception:
        return _mk("unknown", "未知", "接口返回非 JSON", "api", started)

    status = str(j.get("share_status") or "")
    st_text = str(j.get("share_status_text") or "")
    if status == "OK":
        return _mk("valid", "有效", "分享可访问", "api", started)
    if status == "PASS_CODE_EMPTY":
        return _mk("invalid", "已失效", "需要提取码，链接未提供", "api", started)
    if status == "PASS_CODE_ERROR":
        return _mk("invalid", "已失效", "提取码不正确", "api", started)
    if status:
        return _mk("invalid", "已失效", st_text or f"分享状态：{status}", "api", started)
    if r.status_code == 400 or j.get("error"):
        return _mk("invalid", "已失效", str(j.get("error_description") or j.get("error") or "链接不存在"), "api", started)
    try:
        if int(j.get("file_num") or 0) > 0 or j.get("share_id") or j.get("share_name"):
            return _mk("valid", "有效", "分享可访问", "api", started)
    except Exception:
        pass
    return _mk("unknown", "未知", "接口返回无法识别的状态", "api", started)


def _check_guangya(url, pwd, started):
    share_id = _extract_id(url, r"guangyapan\.com/s/([A-Za-z0-9_-]+)")
    if not share_id:
        return _bad_share_link(url, "guangya", "光鸭云盘", started)
    headers = {"Content-Type": "application/json", "User-Agent": BROWSER_UA,
               "Origin": "https://www.guangyapan.com", "Referer": url}
    try:
        r = _post_json("https://api.guangyapan.com/userres/v1/get_share_summary",
                       {"shareId": share_id}, headers)
        j = r.json()
    except Exception:
        return _mk("unknown", "未知", "接口请求失败或超时", "api", started)

    if not isinstance(j, dict):
        return _mk("unknown", "未知", "接口返回非 JSON", "api", started)

    if str(j.get("msg") or "") == "success" and isinstance(j.get("data"), dict):
        d = j["data"]
        st = d.get("shareStatus")
        if st not in (None, 1):
            return _mk("invalid", "已失效", f"分享状态异常（{st}）", "api", started)
        if pwd:
            try:
                r2 = _post_json("https://api.guangyapan.com/userres/v1/get_share_access_token",
                                {"shareId": share_id, "code": pwd}, headers)
                j2 = r2.json()
                if not ((j2 or {}).get("data") or {}).get("accessToken"):
                    return _mk("invalid", "已失效", "提取码不正确", "api", started)
            except Exception:
                pass
        return _mk("valid", "有效", "分享可访问", "api", started)

    code = j.get("code")
    msg = str(j.get("msg") or "")
    if code in (200, 201):
        return _mk("invalid", "已失效", msg or "分享链接错误", "api", started)
    if code == 112:
        return _mk("invalid", "已失效", "链接格式错误", "api", started)
    # 未列出的 code 里，消息明确提到失效/封禁也按失效处理
    if re.search(r"失效|不存在|删除|取消|过期|违规|受限|封禁", msg):
        return _mk("invalid", "已失效", msg, "api", started)
    return _mk("unknown", "未知", msg or f"接口返回 code {code}", "api", started)


def check_link(url: str, pwd: str = "", disk_type: str = "") -> dict:
    started = time.time()
    clean = str(url or "").strip()
    if not re.match(r"^https?://", clean, re.I):
        if clean.lower().startswith(("magnet:", "ed2k:")):
            return _mk("unknown", "无法检测", "磁力/电驴链接不做在线测活", "skip", started)
        return _mk("unknown", "无法检测", "非 HTTP 链接，无法在线探测", "skip", started)

    # 搜索结果没给提取码时，再从链接 URL 的 pwd/password/提取码 参数里找一次
    pwd = (pwd or "").strip() or _pwd_from_url(clean)

    cache_key = clean + "|" + (pwd or "")
    hit = _CHECK_CACHE.get(cache_key)
    if hit and time.time() - hit[0] < _CHECK_TTL:
        _maybe_mark_invalid(clean, hit[1])
        return hit[1]

    t = disk_type or _identify_type(clean)
    try:
        if t == "aliyun":
            out = _check_aliyun(clean, pwd, started)
        elif t == "quark":
            out = _check_quark(clean, pwd, started)
        elif t == "baidu":
            out = _check_baidu(clean, pwd, started)
        elif t == "115":
            out = _check_115(clean, pwd, started)
        elif t == "123":
            out = _check_123(clean, pwd, started)
        elif t == "tianyi":
            out = _check_tianyi(clean, pwd, started)
        elif t == "uc":
            out = _check_uc(clean, pwd, started)
        elif t == "xunlei":
            out = _check_xunlei(clean, pwd, started)
        elif t == "guangya":
            out = _check_guangya(clean, pwd, started)
        else:
            out = _probe_page(clean, started)
    except Exception as e:
        out = _mk("unknown", "未知", f"探测异常：{e}", "page", started)

    # 只把「明确失效」记入本地屏蔽名单，避免缺提取码/网络抖动被永久拉黑
    _maybe_mark_invalid(clean, out)

    if len(_CHECK_CACHE) > 500:
        try:
            _CHECK_CACHE.pop(next(iter(_CHECK_CACHE)))
        except Exception:
            pass
    _CHECK_CACHE[cache_key] = (time.time(), out)
    return out


@router.post("/check")
def check_links(body: dict):
    body = body if isinstance(body, dict) else {}
    items = body.get("items")
    if not isinstance(items, list) or not items:
        return {"ok": False, "error": "items 不能为空", "results": []}
    items = [it for it in items if isinstance(it, dict)][:50]

    def run(it):
        url = str(it.get("url") or "")
        return {
            "url": url,
            "disk_type": str(it.get("disk_type") or _identify_type(url)),
            **check_link(url, str(it.get("password") or ""), str(it.get("disk_type") or "")),
        }

    with ThreadPoolExecutor(max_workers=min(4, max(1, len(items)))) as ex:
        results = list(ex.map(run, items))
    return {"ok": True, "results": results}


@router.get("/invalid")
def list_invalid():
    """已屏蔽的失效链接数量（明细不返回，避免列表过大拖慢）。"""
    return {"ok": True, "count": db.search_invalid_count()}


@router.delete("/invalid")
def clear_invalid():
    db.clear_search_invalid()
    return {"ok": True, "count": 0}


@router.get("/relay/status")
def relay_status():
    """资源站 抓取状态。"""
    return relay.status()


@router.post("/relay/fetch")
def relay_fetch():
    """立即抓取资源站（手动触发不受自动暂停限制）。"""
    return relay.run_fetch(manual=True)


@router.get("/flowus/status")
def flowus_status():
    """FlowUs 资源站 抓取状态。"""
    return flowus.status()


@router.post("/flowus/fetch")
def flowus_fetch():
    """立即抓取 FlowUs 资源站（手动触发不受自动暂停限制）。"""
    return flowus.run_fetch(manual=True)


@router.get("/dyyj/status")
def dyyj_status():
    """电影云集 抓取状态。"""
    return dyyj.status()


@router.post("/dyyj/fetch")
def dyyj_fetch():
    """立即抓取电影云集（手动触发不受自动暂停限制）。"""
    return dyyj.run_fetch(manual=True)


@router.get("/panres/status")
def panres_status():
    """Github 资源导航 抓取状态。"""
    return panres.status()


@router.post("/panres/fetch")
def panres_fetch():
    """立即抓取 Github 资源导航（手动触发不受自动暂停限制）。"""
    return panres.run_fetch(manual=True)


@router.get("/panzi/status")
def panzi_status():
    """盘子影视 抓取状态。"""
    return panzi.status()


@router.post("/panzi/fetch")
def panzi_fetch():
    """立即抓取盘子影视（手动触发不受自动暂停限制）。"""
    return panzi.run_fetch(manual=True)
