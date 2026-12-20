"""盘子影视：抓取公开 Telegram 频道 t.me/s/Panzi88com，作为搜索结果补充来源。

背景（为什么不用金山文档）：
    link3.cc/alishare -> 「✨盘子📋总文档（新）」是金山文档（WPS 多维表格）
    「✨盘子🎦影视库（新）」。该页面的记录全部由前端通过 WebSocket（WPS OT
    协议）下发，HTTP 的 POST /api/v3/office/file/{share}/open/db 只返回表结构
    骨架（不含片名与网盘链接），官方 openapi 需要授权 token，因此无法纯 HTTP
    解析文档本身。

    同一资源库的每条更新都会发到公开频道 t.me/s/Panzi88com（每条帖子底部都
    链回 panzi.short.gy/doc）。该页面是普通 HTML，无需登录，字段齐全：
        [类型] 片名 (年份) [画质][国家 题材][演员] 更新N集
        📅 更新N集   ⭐️ 豆瓣评分: x.x   📝 简介：...
        🔗 夸克: ...  🔗 百度: ...?pwd=xxxx  🔗 光鸭: ...  🔗 移动盘: ...

抓取方式：
    首次全量回填（频道约 1 万条、500 页），按消息 ID 往前翻，带限速与退避，
    进度写入 panzi_state（min_id）可断点续抓；之后每次只翻首页到已见 ID 为止。
    每天 12:00、23:00 各跑一次。

注意：t.me 连续翻页会被断开连接，翻页间隔不能太小，失败要退避重试。
"""
from __future__ import annotations

import html as _html
import re
import threading
import time
import urllib.parse
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import httpx

from . import db

TZ = ZoneInfo("Asia/Shanghai")
SOURCE_NAME = "盘子影视"
CHANNEL = "Panzi88com"
CHANNEL_URL = "https://t.me/s/" + CHANNEL
LINK3_URL = "https://link3.cc/alishare"
RUN_TIMES = ((12, 0), (23, 0))

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/144.0.0.0 Safari/537.36")
TIMEOUT = 30
PAGE_DELAY = 2.0            # 翻页间隔（秒），太快会被 t.me 断开
MAX_AUTO_FAILS = 3
FAIL_COOLDOWN = 3600
FORWARD_MAX_PAGES = 10      # 单次向前补抓的最大页数（日常 1~2 页）
BACKFILL_SECONDS = 1200     # 定时/手动一次回填的时间预算（秒）
INIT_BACKFILL_SECONDS = 120 # 启动时首次回填的预算，别拖太久

_started = False
_stop = threading.Event()
_fetch_lock = threading.Lock()
_state = {"at": 0.0, "ok": False, "error": "", "count": 0}

_PLATFORM = {
    "夸克": "quark",
    "百度": "baidu",
    "迅雷": "xunlei",
    "阿里": "aliyun",
    "阿里云盘": "aliyun",
    "阿里云": "aliyun",
    "光鸭": "guangya",
    "光鸭云盘": "guangya",
    "UC": "uc",
    "115": "115",
    "天翼": "tianyi",
    "天翼云盘": "tianyi",
    "移动": "mobile",
    "移动盘": "mobile",
    "移动云盘": "mobile",
    "123": "123",
}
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
    ("mobile", re.compile(r"yun\.139\.com/", re.I)),
)

_INVIS = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060\ufeff]")
_LINK_RX = re.compile(r"^\s*(?:🔗|🔗️)?\s*([^\s:：]{1,10})\s*[:：]\s*(https?://\S+)")
_HEAD_CAT_RX = re.compile(r"^\[([^\]]+)\]")
_YEAR_RX = re.compile(r"^(.*?[(（]20\d{2}[)）])")


def _norm_url(url: str) -> str:
    u = str(url or "").strip()
    if not u:
        return ""
    u = re.sub(r"[?#].*$", "", u)
    return u.rstrip("/").lower()


def _platform_by_url(url: str) -> str:
    for name, rx in _PLATFORM_RX:
        if rx.search(url):
            return name
    return ""


def _password_of(url: str) -> str:
    try:
        q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
    except Exception:
        return ""
    for k in ("pwd", "password", "code"):
        v = q.get(k)
        if v and str(v[0]).strip():
            return str(v[0]).strip()
    return ""


def _clean(s: str) -> str:
    return _INVIS.sub("", str(s or "")).strip()


def _get(url: str) -> str:
    """抓一页，失败退避重试；全部失败抛异常（调用方保存进度后退出本轮）。"""
    headers = {"User-Agent": UA, "Accept-Language": "zh-CN,zh;q=0.9",
               "Accept": "text/html,application/xhtml+xml"}
    delays = (4, 12, 30)
    last = None
    for i in range(len(delays) + 1):
        try:
            with httpx.Client(timeout=TIMEOUT, follow_redirects=True,
                              headers=headers) as cli:
                r = cli.get(url)
                r.raise_for_status()
                return r.text
        except Exception as e:
            last = e
            print(f"[panzi] 请求失败（第 {i + 1} 次）：{url} {e}", flush=True)
            if i < len(delays):
                if _stop.wait(delays[i]):
                    raise RuntimeError("已停止")
    raise RuntimeError(f"频道页面抓取失败：{last}")


# ---------------------------------------------------------------------------
# 页面解析
# ---------------------------------------------------------------------------

def parse_page(page_html: str) -> list:
    """把 t.me/s 预览页拆成 [{id, time, text}]，按页面顺序（旧 -> 新）。"""
    out = []
    for part in re.split(r'<div class="tgme_widget_message_wrap', page_html)[1:]:
        m = re.search(r'data-post="' + CHANNEL + r'/(\d+)"', part)
        if not m:
            continue
        mid = int(m.group(1))
        tm = re.search(r'<time datetime="([^"]+)"', part)
        when = tm.group(1) if tm else ""
        tm2 = re.search(
            r'<div class="tgme_widget_message_text js-message_text"[^>]*>(.*?)</div>',
            part, re.S)
        text = ""
        if tm2:
            s = re.sub(r"<br\s*/?>", "\n", tm2.group(1))
            s = re.sub(r"<[^>]+>", "", s)
            text = _html.unescape(s)
        out.append({"id": mid, "time": when, "text": text})
    out.sort(key=lambda x: x["id"])
    return out


def _local_time(iso: str) -> str:
    if not iso:
        return ""
    try:
        dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
        return dt.astimezone(TZ).strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return ""


def parse_post(text: str) -> dict:
    """一条频道消息 -> {category,title,update,rate,links:[(name,url)]}"""
    text = str(text or "").replace("\r", "")
    lines = [ln.strip() for ln in text.split("\n")]
    lines = [ln for ln in lines if ln]
    if not lines:
        return {}
    head = lines[0]
    cat = ""
    m = _HEAD_CAT_RX.match(head)
    if m:
        cat = _clean(m.group(1))
        head = head[m.end():]
    head = _clean(head)

    # 片名：优先截到“年份括号”，否则去掉后缀标签与“更新N集”
    m = _YEAR_RX.match(head)
    if m:
        title = m.group(1).strip()
    else:
        title = re.sub(r"\[[^\]]*\]", " ", head)
        title = re.sub(r"\s*更新\s*\S+$", "", title)
        title = re.sub(r"\s*全\s*\d+\s*集.*$", "", title)
        title = re.sub(r"\s+", " ", title).strip()
    title = _clean(title)
    if not title:
        return {}

    upd = ""
    mu = re.search(r"^📅\s*(.+)$", text, re.M)
    if mu:
        upd = _clean(mu.group(1))
    if not upd:
        mu = re.search(r"(更新\s*\d+\s*[集期话]|全\s*\d+\s*集|完结)", head)
        if mu:
            upd = _clean(mu.group(1))

    rate = ""
    mr = re.search(r"豆瓣评分\s*[:：]\s*([\d.]+)", text)
    if mr:
        rate = mr.group(1)

    links = []
    for ln in lines:
        ml = _LINK_RX.match(ln)
        if not ml:
            continue
        name = _clean(ml.group(1))
        url = ml.group(2).strip().rstrip("，。；、）)]】")
        platform = _PLATFORM.get(name) or _platform_by_url(url)
        if not platform or not url.startswith("http"):
            continue
        links.append({"name": name, "platform": platform, "url": url})
    if not links:
        return {}
    return {"category": cat, "title": title, "update": upd,
            "rate": rate, "links": links}


def page_to_items(page: list, batch_date: str) -> list:
    """一页消息 -> 可入库的扁平条目（每条链接一行）。"""
    out = []
    for p in page:
        rec = parse_post(p.get("text") or "")
        if not rec:
            continue
        when = _local_time(p.get("time") or "")
        for lk in rec["links"]:
            out.append({
                "url_key": _norm_url(lk["url"]),
                "url": lk["url"],
                "title": rec["title"],
                "platform": lk["platform"],
                "password": _password_of(lk["url"]),
                "category": rec["category"],
                "update_text": rec["update"],
                "rate": rec["rate"],
                "item_time": when,
                "msg_id": p["id"],
                "batch_date": batch_date,
            })
    return out


# ---------------------------------------------------------------------------
# 抓取 / 入库
# ---------------------------------------------------------------------------

def _url_before(before: int | None) -> str:
    if not before:
        return CHANNEL_URL
    return CHANNEL_URL + "?before=%d" % int(before)


def _progress() -> tuple[int, int, int]:
    st = {}
    try:
        st = db.panzi_state_get()
    except Exception:
        pass
    return (int(st.get("max_id") or 0),
            int(st.get("min_id") or 0),
            int(st.get("done_full") or 0))


def _save_progress(**kw):
    try:
        db.panzi_state_set(**kw)
    except Exception as e:
        print(f"[panzi] 保存进度失败：{e}", flush=True)


def sync(seconds: int = BACKFILL_SECONDS) -> dict:
    """向前补最新 + 按时间预算往前回填。返回本轮统计。"""
    started = time.time()
    today = datetime.now(TZ).strftime("%Y-%m-%d")
    max_id, min_id, done_full = _progress()
    inserted = 0
    pages = 0
    new_max = max_id
    new_min = min_id

    # 1) 最新：从首页往前，直到命中已见过的 ID
    before = None
    for _ in range(FORWARD_MAX_PAGES):
        page = parse_page(_get(_url_before(before)))
        pages += 1
        if not page:
            break
        ids = [p["id"] for p in page]
        batch = page_to_items(page, today)
        if batch:
            inserted += db.panzi_upsert(batch)
        hi, lo = max(ids), min(ids)
        new_max = max(new_max, hi)
        if min_id and lo >= min_id:
            # 已接上历史区间，向前停止
            new_min = min(new_min or lo, lo) if new_min else min_id
            break
        if max_id and max(ids) <= max_id:
            break
        before = lo
        new_min = min(new_min, lo) if new_min else lo
        if time.time() - started > seconds:
            break
        if _stop.wait(PAGE_DELAY):
            break
    if new_max:
        _save_progress(max_id=str(new_max), min_id=str(new_min or new_max))

    # 2) 历史回填：从当前最小 ID 继续往前
    if not done_full:
        before = new_min if new_min else None
        empty_rounds = 0
        while time.time() - started < seconds and not _stop.is_set():
            try:
                page = parse_page(_get(_url_before(before)))
            except Exception as e:
                print(f"[panzi] 回填中断（保留进度）：{e}", flush=True)
                break
            pages += 1
            if not page:
                empty_rounds += 1
                if empty_rounds >= 2:
                    _save_progress(done_full="1")
                    done_full = 1
                    break
                if _stop.wait(PAGE_DELAY):
                    break
                continue
            empty_rounds = 0
            batch = page_to_items(page, today)
            if batch:
                inserted += db.panzi_upsert(batch)
            lo = min(p["id"] for p in page)
            new_min = lo
            _save_progress(min_id=str(lo))
            before = lo
            if lo <= 1:
                _save_progress(done_full="1")
                done_full = 1
                break
            if _stop.wait(PAGE_DELAY):
                break

    _save_progress(last_sync_at=str(int(time.time())))
    return {"pages": pages, "inserted": inserted,
            "max_id": new_max, "min_id": new_min,
            "done_full": bool(done_full),
            "elapsed": round(time.time() - started, 1)}


def _fail_state():
    try:
        st = db.panzi_state_get()
        return int(st.get("fail_count") or 0), float(st.get("last_fail_at") or 0)
    except Exception:
        return 0, 0.0


def _can_auto_fetch() -> bool:
    fails, at = _fail_state()
    if fails < MAX_AUTO_FAILS:
        return True
    return (time.time() - at) >= FAIL_COOLDOWN


def _reset_failures():
    try:
        db.panzi_state_set(fail_count=0, last_error="")
    except Exception:
        pass


def run_fetch(manual: bool = False, seconds: int = BACKFILL_SECONDS) -> dict:
    """抓取入库。manual=True 不受失败暂停限制。"""
    global _state
    with _fetch_lock:
        if not manual and not _can_auto_fetch():
            n, _at = _fail_state()
            return {"ok": False, "skipped": True,
                    "error": f"自动抓取已暂停（连续失败 {n} 次），请手动重试"}
        try:
            info = sync(seconds=seconds)
            _reset_failures()
            _state = {"at": time.time(), "ok": True, "error": "",
                      "count": db.panzi_count()}
            print(f"[panzi] 抓取完成：新增 {info['inserted']} 条，"
                  f"{info['pages']} 页，ID {info['min_id']}~{info['max_id']}，"
                  f"用时 {info['elapsed']}s，总计 {_state['count']} 条", flush=True)
            return {"ok": True, "count": _state["count"],
                    "inserted": info["inserted"], "pages": info["pages"],
                    "min_id": info["min_id"], "max_id": info["max_id"],
                    "done_full": info["done_full"], "elapsed": info["elapsed"]}
        except Exception as e:
            fails, _at = _fail_state()
            try:
                db.panzi_state_set(fail_count=str(fails + 1),
                                   last_fail_at=str(int(time.time())),
                                   last_error=str(e))
            except Exception:
                pass
            _state = {"at": time.time(), "ok": False, "error": str(e),
                      "count": db.panzi_count()}
            print(f"[panzi] 抓取失败（第 {fails + 1} 次）：{e}", flush=True)
            return {"ok": False, "error": str(e)}


def _next_run(now):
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
    st = {}
    try:
        st = db.panzi_state_get()
    except Exception:
        pass
    max_id, min_id, done_full = _progress()
    return {
        "ok": True,
        "name": SOURCE_NAME,
        "url": CHANNEL_URL,
        "count": db.panzi_count(),
        "batch_date": db.panzi_batch_date(),
        "last_at": db.panzi_last_time(),
        "next_at": nxt.timestamp(),
        "last_fetch_ok": _state["ok"],
        "last_fetch_error": _state["error"] or (st.get("last_error") or ""),
        "last_fetch_at": _state["at"],
        "fail_count": fails,
        "last_fail_at": fail_at,
        "auto_paused": fails >= MAX_AUTO_FAILS,
        "max_id": max_id,
        "min_id": min_id,
        "done_full": bool(done_full),
    }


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
        run_fetch(seconds=INIT_BACKFILL_SECONDS)
    except Exception as e:
        print(f"[panzi] 初次抓取失败：{e}", flush=True)


def start():
    global _started
    if _started:
        return
    _started = True
    threading.Thread(target=_scheduler, daemon=True, name="panzi").start()
    try:
        empty = db.panzi_count() == 0
    except Exception:
        empty = False
    if empty and _can_auto_fetch():
        threading.Thread(target=_initial_fetch, daemon=True,
                         name="panzi-init").start()
