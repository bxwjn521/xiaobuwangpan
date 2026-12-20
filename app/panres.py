"""Github 资源导航：抓取 scenlinx/pan-resources 的 Markdown 分类文档。

仓库结构（每天由作者自动更新）：
    README.md           分类目录
    01_综合.md ... 09_海外剧场.md   9 个分类，每个条目：

        ## 多喜一家人
        [2026-12-02 06:42]
        名称：...
        描述：...
        夸克网盘：https://pan.quark.cn/s/xxxx
        百度网盘：https://pan.baidu.com/s/xxxx 名称：...

国内直连 raw.githubusercontent.com 很慢，优先用 jsDelivr 镜像，失败再回退 raw。
每天 12:00、23:00 各抓一次，成功后整天替换 panres_links 表；失败保留上次数据。
"""
from __future__ import annotations

import re
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
import time
import urllib.parse
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import httpx

from . import db

TZ = ZoneInfo("Asia/Shanghai")
SOURCE_NAME = "Github"
REPO = "scenlinx/pan-resources"
BRANCH = "main"
# 直连 GitHub 官方源优先（数据最新），直连不通或超时再回退 jsDelivr 镜像。
# 每项是 (地址前缀, 单文件超时秒数)：官方源卡住时不要拖住整轮抓取。
BASES = (
    ("https://raw.githubusercontent.com/%s/%s/" % (REPO, BRANCH), 15),
    ("https://cdn.jsdelivr.net/gh/%s@%s/" % (REPO, BRANCH), 30),
)
FILES = (
    ("01_综合.md", "综合"),
    ("02_综艺.md", "综艺"),
    ("03_动漫.md", "动漫"),
    ("04_软件游戏.md", "软件游戏"),
    ("05_纪录片.md", "纪录片"),
    ("06_音乐.md", "音乐"),
    ("07_教程学习.md", "教程学习"),
    ("08_怀旧剧场.md", "怀旧剧场"),
    ("09_海外剧场.md", "海外剧场"),
)
RUN_TIMES = ((12, 0), (23, 0))

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/144.0.0.0 Safari/537.36")
TIMEOUT = 60
MAX_AUTO_FAILS = 3
FAIL_COOLDOWN = 3600

_started = False
_stop = threading.Event()
_fetch_lock = threading.Lock()
_state = {"at": 0.0, "ok": False, "error": "", "count": 0}

_TITLE_RX = re.compile(r"^##\s+(.+?)\s*$")
_TIME_RX = re.compile(r"^\[(\d{4}-\d{2}-\d{2}[^\]]*)\]$")
_LINK_RX = re.compile(
    r"^(夸克|百度|迅雷|阿里云盘|阿里|光鸭云盘|光鸭|UC|115|天翼|移动)"
    r"(?:网盘|云盘)?\s*[：:]\s*(\S+)")
_URL_RX = re.compile(r"https?://[^\s）)\]】]+")

_PLATFORM = {
    "夸克": "quark",
    "百度": "baidu",
    "迅雷": "xunlei",
    "阿里云盘": "aliyun",
    "阿里": "aliyun",
    "光鸭云盘": "guangya",
    "光鸭": "guangya",
    "UC": "uc",
    "115": "115",
    "天翼": "tianyi",
    "移动": "mobile",
}


def _norm_url(url: str) -> str:
    u = str(url or "").strip()
    if not u:
        return ""
    u = re.sub(r"[?#].*$", "", u)
    return u.rstrip("/").lower()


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


def _get(url: str, timeout: int = TIMEOUT) -> str:
    headers = {"User-Agent": UA, "Accept": "text/plain,*/*"}
    with httpx.Client(timeout=timeout, follow_redirects=True) as cli:
        r = cli.get(url, headers=headers)
        r.raise_for_status()
        return r.text


def _fetch_text(name: str) -> str:
    last = None
    for i, (base, tmo) in enumerate(BASES):
        host = base.split("/")[2]
        # 官方源只试一次：超时就立刻回退镜像，别在不可用时白等
        for _try in range(1 if i == 0 else 2):
            try:
                return _get(base + urllib.parse.quote(name), timeout=tmo)
            except Exception as e:
                last = e
                print(f"[panres] {name} 从 {host} 下载失败（第 {_try + 1} 次）：{e}",
                      flush=True)
    raise RuntimeError(f"分档 {name} 下载失败：{last}")


def parse_md(text: str, category: str) -> list:
    """解析一个分类 Markdown，返回链接条目。"""
    out = []
    title = ""
    item_time = ""
    for line in text.splitlines():
        s = line.strip()
        if not s:
            continue
        m = _TITLE_RX.match(s)
        if m:
            title = m.group(1).strip()
            item_time = ""
            continue
        mt = _TIME_RX.match(s)
        if mt and title:
            item_time = mt.group(1)
            continue
        m = _LINK_RX.match(s)
        if not m or not title:
            continue
        um = _URL_RX.search(s)
        if not um:
            continue
        url = um.group(0).rstrip("，。；、")
        platform = _PLATFORM.get(m.group(1), "")
        if not platform:
            continue
        out.append({
            "url_key": _norm_url(url),
            "url": url,
            "title": title,
            "platform": platform,
            "password": _password_of(url),
            "category": category,
            "item_time": item_time,
        })
    return out


def fetch_items() -> tuple[list, dict]:
    items = []
    info = {}
    seen = set()

    def one(fname, cat):
        return parse_md(_fetch_text(fname), cat)

    with ThreadPoolExecutor(max_workers=4) as ex:
        futs = {ex.submit(one, f, c): (f, c) for f, c in FILES}
        for fut in as_completed(futs):
            fname, cat = futs[fut]
            try:
                got = fut.result()
                uniq = []
                for it in got:
                    k = it["url_key"]
                    if not k or k in seen:
                        continue
                    seen.add(k)
                    uniq.append(it)
                info[cat] = {"items": len(uniq), "raw": len(got)}
                items.extend(uniq)
            except Exception as e:
                info[cat] = {"error": str(e)}
                print(f"[panres] {cat} 抓取失败：{e}", flush=True)
    if not items:
        raise RuntimeError("没有抓到任何资源条目")
    return items, info


def _fail_state():
    try:
        st = db.panres_state_get()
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
        db.panres_state_set(fail_count=0, last_error="")
    except Exception:
        pass


def run_fetch(manual: bool = False) -> dict:
    """抓取并整天替换入库。manual=True 不受失败暂停限制。"""
    global _state
    with _fetch_lock:
        if not manual and not _can_auto_fetch():
            n, _at = _fail_state()
            return {"ok": False, "skipped": True,
                    "error": f"自动抓取已暂停（连续失败 {n} 次），请手动重试"}
        started = time.time()
        try:
            items, info = fetch_items()
            today = datetime.now(TZ).strftime("%Y-%m-%d")
            n = db.panres_replace(items, today)
            _reset_failures()
            _state = {"at": time.time(), "ok": True, "error": "", "count": n}
            print(f"[panres] 抓取完成：{n} 条 用时 {time.time() - started:.1f}s "
                  f"{info}", flush=True)
            return {"ok": True, "count": n, "batch_date": today,
                    "elapsed": round(time.time() - started, 1), "files": info}
        except Exception as e:
            fails, _at = _fail_state()
            try:
                db.panres_state_set(fail_count=fails + 1,
                                    last_fail_at=time.time(),
                                    last_error=str(e))
            except Exception:
                pass
            _state = {"at": time.time(), "ok": False, "error": str(e),
                      "count": db.panres_count()}
            print(f"[panres] 抓取失败（第 {fails + 1} 次）：{e}", flush=True)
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
    last_error = ""
    try:
        last_error = db.panres_state_get().get("last_error") or ""
    except Exception:
        pass
    return {
        "ok": True,
        "name": SOURCE_NAME,
        "url": "https://github.com/" + REPO,
        "count": db.panres_count(),
        "batch_date": db.panres_batch_date(),
        "last_at": db.panres_last_time(),
        "next_at": nxt.timestamp(),
        "last_fetch_ok": _state["ok"],
        "last_fetch_error": _state["error"] or last_error,
        "last_fetch_at": _state["at"],
        "fail_count": fails,
        "last_fail_at": fail_at,
        "auto_paused": fails >= MAX_AUTO_FAILS,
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
        run_fetch()
    except Exception as e:
        print(f"[panres] 初次抓取失败：{e}", flush=True)


def start():
    global _started
    if _started:
        return
    _started = True
    threading.Thread(target=_scheduler, daemon=True, name="panres").start()
    try:
        empty = db.panres_count() == 0
    except Exception:
        empty = False
    if empty and _can_auto_fetch():
        threading.Thread(target=_initial_fetch, daemon=True,
                         name="panres-init").start()
