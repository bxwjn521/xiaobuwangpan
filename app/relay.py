"""资源站：每日抓取短链指向的公开分享页，作为搜索结果补充来源。

流程：
    短链（kurl05.cn） --meta refresh--> 印象笔记中转页
    --/fx/guid--> 印象笔记公开笔记接口 third/share/note/detailForPublic
    --HTML--> 解析「标题 + 网盘链接」

每天 12:00、23:00（Asia/Shanghai）各抓取一次，成功后整天替换 relay_links 表；
失败则保留昨日数据。
"""
from __future__ import annotations

import html as html_lib
import json
import re
import threading
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import httpx

from . import config, db

TZ = ZoneInfo("Asia/Shanghai")
SOURCE_NAME = "资源站"
DEFAULT_URL = "https://kurl05.cn/t9wI08"
SETTINGS_FILE = str(config.DATA_DIR / "search.json")
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")
TIMEOUT = 30

# 自动抓取失败保护：连续失败 3 次后暂停，失败后 1 小时内不再自动重试
MAX_AUTO_FAILS = 3
FAIL_COOLDOWN = 3600

_started = False
_stop = threading.Event()
_fetch_lock = threading.Lock()
_state = {"at": 0.0, "ok": False, "error": "", "count": 0}


# ---------------------------------------------------------------------------
# 平台识别
# ---------------------------------------------------------------------------

_PLATFORM_RX = (
    ("quark", re.compile(r"(?:^|\.)quark\.cn/s/", re.I)),
    ("baidu", re.compile(r"pan\.baidu\.com/s/", re.I)),
    ("xunlei", re.compile(r"pan\.xunlei\.com/s/", re.I)),
    ("aliyun", re.compile(r"(?:aliyundrive|alipan)\.com/s/", re.I)),
    ("115", re.compile(r"(?:^|\.)115(?:cdn)?\.com/s/", re.I)),
    ("123", re.compile(r"123(?:pan|684|685|865|912|951|957)\.(?:com|cn)/s/", re.I)),
    ("tianyi", re.compile(r"cloud\.189\.cn/", re.I)),
    ("uc", re.compile(r"drive\.uc\.cn/s/", re.I)),
    ("guangya", re.compile(r"guangyapan\.com/s/", re.I)),
)

_URL_RX = re.compile(r"https?://[^\s\"'<>]+", re.I)
_GUID_RX = re.compile(r"/fx/([0-9a-fA-F-]{16,64})")
_META_RX = re.compile(
    r"<meta[^>]+http-equiv=[\"']?refresh[\"']?[^>]*"
    r"content=[\"'][^\"']*url\s*=\s*([^\"'>]+)", re.I)


def _platform_of(url: str) -> str:
    for name, rx in _PLATFORM_RX:
        if rx.search(url or ""):
            return name
    return ""


def _norm_url(url: str) -> str:
    u = str(url or "").strip()
    if not u:
        return ""
    u = u.split("#", 1)[0]
    low = u.lower()
    # 天翼分享的 ?code= 是唯一标识，去掉会让所有天翼链接归一成同一条
    if "cloud.189.cn" in low:
        m = re.search(r"[?&]code=([^&]+)", u, re.I)
        base = re.sub(r"[?].*$", "", u).rstrip("/").lower()
        return (base + "?code=" + m.group(1).lower()) if m else base
    u = re.sub(r"[?].*$", "", u)
    return u.rstrip("/").lower()


def _pwd_of(url: str, line: str) -> str:
    m = re.search(r"[?&](?:pwd|password|passcode|code)=([A-Za-z0-9]{4})", url, re.I)
    if m:
        return m.group(1)
    m = re.search(r"(?:提取码|密码|访问码)\s*[:：]?\s*([A-Za-z0-9]{4})", line)
    return m.group(1) if m else ""


# ---------------------------------------------------------------------------
# 网络
# ---------------------------------------------------------------------------

def _fail_state() -> tuple:
    try:
        st = db.relay_state_get()
        return int(st.get("fail_count") or 0), float(st.get("last_fail_at") or 0)
    except Exception:
        return 0, 0.0


def _can_auto_fetch() -> bool:
    n, at = _fail_state()
    if n >= MAX_AUTO_FAILS:
        return False
    if n > 0 and at and time.time() - at < FAIL_COOLDOWN:
        return False
    return True


def reset_failures():
    """修改短链或手动成功后重置失败计数。"""
    try:
        db.relay_state_set(fail_count=0, last_fail_at=0, last_error="")
    except Exception:
        pass


def relay_url() -> str:
    """当前配置的短链（可在盘搜设置里修改），默认使用内置地址。"""
    try:
        with open(SETTINGS_FILE, encoding="utf-8") as f:
            d = json.load(f) or {}
        u = str(d.get("relay1_url") or "").strip()
        if u:
            return u
    except Exception:
        pass
    return DEFAULT_URL


def _resolve_short(url: str) -> str:
    """短链可能是 302，也可能是 meta refresh，统一解析出下一跳。"""
    with httpx.Client(timeout=TIMEOUT, follow_redirects=True,
                      headers={"User-Agent": UA}) as c:
        r = c.get(url)
    final = str(r.url)
    if "/fx/" in final:
        return final
    m = _META_RX.search(r.text or "")
    if m:
        target = html_lib.unescape(m.group(1).strip().strip("'\""))
        if target.startswith("//"):
            target = "https:" + target
        return target
    return final


def _fetch_note(guid: str) -> str:
    """调用印象笔记公开分享接口，返回笔记 HTML。"""
    api = ("https://app.yinxiang.com/third/share/note/detailForPublic"
           "?guid=" + guid)
    with httpx.Client(timeout=TIMEOUT, follow_redirects=True,
                      headers={"User-Agent": UA,
                               "Referer": "https://app.yinxiang.com/"}) as c:
        r = c.get(api)
    r.raise_for_status()
    j = r.json()
    if not isinstance(j, dict) or j.get("code") != 200:
        raise RuntimeError("印象笔记接口返回异常：%s" % (str(j)[:120],))
    return str(((j.get("content") or {}).get("html")) or "")


# ---------------------------------------------------------------------------
# 解析
# ---------------------------------------------------------------------------

def _html_lines(h: str) -> list:
    h = re.sub(r"<(script|style)[^>]*>[\s\S]*?</\1>", " ", h or "", flags=re.I)
    h = re.sub(r"<br\s*/?>", "\n", h, flags=re.I)
    h = re.sub(r"</(?:p|div|h[1-6]|li|tr|td|section|article)>", "\n", h, flags=re.I)
    h = re.sub(r"<[^>]+>", "", h)
    h = html_lib.unescape(h)
    return [x.strip() for x in h.split("\n")]


def _title_before(lines: list, idx: int) -> str:
    for j in range(idx, max(-1, idx - 5), -1):
        s = (lines[j] or "").strip()
        if not s or _URL_RX.search(s):
            continue
        if re.match(r"^(?:链接|提取码|密码|访问码|复制|点击|👉|🔗)", s):
            continue
        if len(s) < 2:
            continue
        return s
    return ""


def parse_items(h: str) -> list:
    """从笔记 HTML 里提取「标题 + 网盘链接」。标题按原文保留。"""
    lines = _html_lines(h)
    out = []
    seen = set()
    for i, line in enumerate(lines):
        if not line or "http" not in line.lower():
            continue
        title = ""
        urls = _URL_RX.findall(line)
        for raw in urls:
            url = raw.rstrip(".,;，。；、)）]】}>")
            platform = _platform_of(url)
            if not platform:
                continue
            key = _norm_url(url)
            if not key or key in seen:
                continue
            if not title:
                title = _title_before(lines, i)
            seen.add(key)
            out.append({
                "url_key": key,
                "url": url,
                "title": title,
                "platform": platform,
                "password": _pwd_of(url, line),
            })
    return out


# ---------------------------------------------------------------------------
# 抓取 / 入库
# ---------------------------------------------------------------------------

def fetch_items() -> tuple[list, str]:
    """短链 -> 中转页 -> 资源笔记，返回 (条目, 最终 guid)。"""
    url = relay_url()
    visited = set()
    for _depth in range(6):
        if not _GUID_RX.search(url):
            url = _resolve_short(url)
        m = _GUID_RX.search(url)
        if not m:
            raise RuntimeError("中转站短链未指向有效的分享笔记")
        guid = m.group(1)
        if guid in visited:
            raise RuntimeError("中转站链接出现循环")
        visited.add(guid)
        h = _fetch_note(guid)
        items = parse_items(h)
        if items:
            return items, guid
        nxt = [g for g in _GUID_RX.findall(h) if g != guid]
        if not nxt:
            break
        url = "https://app.yinxiang.com/fx/" + nxt[0]
    raise RuntimeError("中转站笔记里没有找到网盘链接")


def run_fetch(manual: bool = False) -> dict:
    """抓取并整天替换入库。

    manual=True（用户点「立即抓取」）不受失败暂停限制；
    自动抓取连续失败 3 次后暂停，失败后 1 小时内也不再自动重试。
    """
    global _state
    with _fetch_lock:
        if not manual and not _can_auto_fetch():
            n, at = _fail_state()
            return {"ok": False, "skipped": True,
                    "error": f"自动抓取已暂停（连续失败 {n} 次），请手动重试或检查短链"}
        started = time.time()
        try:
            items, guid = fetch_items()
            today = datetime.now(TZ).strftime("%Y-%m-%d")
            n = db.relay_replace(items, today)
            reset_failures()
            _state = {"at": time.time(), "ok": True, "error": "",
                      "count": n}
            print(f"[relay1] 抓取完成：{n} 条（{guid}）"
                  f" 用时 {time.time() - started:.1f}s", flush=True)
            return {"ok": True, "count": n, "batch_date": today,
                    "guid": guid, "elapsed": round(time.time() - started, 1)}
        except Exception as e:
            fails, _at = _fail_state()
            try:
                db.relay_state_set(fail_count=fails + 1,
                                   last_fail_at=time.time(),
                                   last_error=str(e))
            except Exception:
                pass
            _state = {"at": time.time(), "ok": False, "error": str(e),
                      "count": db.relay_count()}
            print(f"[relay1] 抓取失败（第 {fails + 1} 次）：{e}", flush=True)
            return {"ok": False, "error": str(e)}


RUN_TIMES = ((12, 0), (23, 0))


def _next_run(now):
    """返回下一个自动抓取时间点（11 点前算当天 12:00，之后算 23:00，再之后算次日 12:00）。"""
    for h, m in RUN_TIMES:
        t = now.replace(hour=h, minute=m, second=0, microsecond=0)
        if t > now:
            return t
    h, m = RUN_TIMES[0]
    return (now + timedelta(days=1)).replace(
        hour=h, minute=m, second=0, microsecond=0)


def status() -> dict:
    now = datetime.now(TZ)
    nxt = _next_run(now)
    fails, fail_at = _fail_state()
    last_error = ""
    try:
        last_error = db.relay_state_get().get("last_error") or ""
    except Exception:
        pass
    return {
        "ok": True,
        "name": SOURCE_NAME,
        "url": relay_url(),
        "count": db.relay_count(),
        "batch_date": db.relay_batch_date(),
        "last_at": db.relay_last_time(),
        "next_at": nxt.timestamp(),
        "last_fetch_ok": _state["ok"],
        "last_fetch_error": _state["error"] or last_error,
        "last_fetch_at": _state["at"],
        "fail_count": fails,
        "last_fail_at": fail_at,
        "auto_paused": fails >= MAX_AUTO_FAILS,
    }


# ---------------------------------------------------------------------------
# 定时
# ---------------------------------------------------------------------------

def _scheduler():
    while not _stop.is_set():
        now = datetime.now(TZ)
        nxt = _next_run(now)
        wait = max(1.0, (nxt - now).total_seconds())
        if _stop.wait(wait):
            return
        if _can_auto_fetch():
            run_fetch()


def _initial_fetch():
    try:
        run_fetch()
    except Exception as e:
        print(f"[relay1] 初次抓取失败：{e}", flush=True)


def start():
    global _started
    if _started:
        return
    _started = True
    threading.Thread(target=_scheduler, daemon=True, name="relay1").start()
    # 初次安装（库里还没有任何中转站数据）立即抓一次，失败不影响启动
    try:
        empty = db.relay_count() == 0
    except Exception:
        empty = False
    if empty and _can_auto_fetch():
        threading.Thread(target=_initial_fetch, daemon=True,
                         name="relay1-init").start()
