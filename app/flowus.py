"""FlowUs 资源站：抓取短链指向的 FlowUs 分享页及其子页，作为搜索结果补充来源。

流程：
    短链（kurl05.cn） --meta refresh--> FlowUs 分享页（flowus.cn/share/{id}）
    --/api/docs/{id}--> 主页面 blocks，提取指向其他 FlowUs 子页的链接
    --逐个 /api/docs/{子页id}--> 按文档顺序解析「标题 + 各网盘链接」

每天 12:00、23:00（Asia/Shanghai）各抓取一次，成功后整天替换 flowus_links 表；
失败则保留上次数据。与旧的印象笔记「资源站」并存，显示来源同样叫「资源站」。
"""
from __future__ import annotations

import html as html_lib
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import httpx

from . import db

TZ = ZoneInfo("Asia/Shanghai")
SOURCE_NAME = "资源站"
DEFAULT_URL = "https://kurl05.cn/t9wIwY"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")
TIMEOUT = 30
RUN_TIMES = ((12, 0), (23, 0))

MAX_AUTO_FAILS = 3
FAIL_COOLDOWN = 3600

_started = False
_stop = threading.Event()
_fetch_lock = threading.Lock()
_state = {"at": 0.0, "ok": False, "error": "", "count": 0}

_META_RX = re.compile(
    r"<meta[^>]+http-equiv=[\"']?refresh[\"']?[^>]*"
    r"content=[\"'][^\"']*url\s*=\s*([^\"'>]+)", re.I)
_FLOWUS_RX = re.compile(
    r"https?://(?:www\.)?flowus\.cn/share/([0-9a-fA-F-]{32,36})"
    r"[^\"'<>\\\s]*", re.I)
_URL_RX = re.compile(r"https?://[^\s\"'<>\\]+", re.I)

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
    if "cloud.189.cn" in low:
        m = re.search(r"[?&]code=([^&]+)", u, re.I)
        base = re.sub(r"[?].*$", "", u).rstrip("/").lower()
        return (base + "?code=" + m.group(1).lower()) if m else base
    u = re.sub(r"[?].*$", "", u)
    return u.rstrip("/").lower()


def _pwd_of(url: str, line: str) -> str:
    m = re.search(r"[?&](?:pwd|password|passcode|code)=([A-Za-z0-9]{4})",
                  url, re.I)
    if m:
        return m.group(1)
    m = re.search(r"(?:提取码|访问码|密码|password|passcode|pwd|code)"
                  r"\s*[:：=]?\s*([A-Za-z0-9]{4})", line or "", re.I)
    return m.group(1) if m else ""


def _resolve_short(url: str) -> tuple[str, str]:
    """跟随短链/meta refresh，返回 (FlowUs 文档 id, code)。"""
    cur = str(url or "").strip()
    for _ in range(6):
        with httpx.Client(timeout=TIMEOUT, follow_redirects=True,
                          headers={"User-Agent": UA}) as c:
            r = c.get(cur)
        final = str(r.url)
        m = _FLOWUS_RX.search(final)
        if m:
            code = ""
            cm = re.search(r"[?&]code=([^&]+)", final)
            if cm:
                code = cm.group(1)
            return m.group(1), code
        mm = _META_RX.search(r.text or "")
        if not mm:
            break
        target = html_lib.unescape(mm.group(1).strip().strip("'\""))
        if target.startswith("//"):
            target = "https:" + target
        if not re.match(r"^https?://", target, re.I):
            break
        cur = target
    raise RuntimeError("短链未指向有效的 FlowUs 分享页")


def _fetch_doc(doc_id: str, code: str = "") -> dict:
    params = {"code": code} if code else None
    with httpx.Client(timeout=TIMEOUT, follow_redirects=True,
                      headers={"User-Agent": UA,
                               "Accept": "application/json"}) as c:
        r = c.get("https://flowus.cn/api/docs/" + doc_id, params=params)
        r.raise_for_status()
        j = r.json()
    if not isinstance(j, dict) or int(j.get("code") or 0) != 200:
        raise RuntimeError("FlowUs 接口返回异常：%s" % (str(j)[:120],))
    data = j.get("data")
    if not isinstance(data, dict) or not isinstance(data.get("blocks"), dict):
        raise RuntimeError("FlowUs 页面数据格式异常")
    return data


def _segments_text(block: dict) -> str:
    data = block.get("data") or {}
    segs = data.get("segments") if isinstance(data, dict) else None
    if not isinstance(segs, list):
        return str(block.get("title") or "").strip()
    parts = []
    for seg in segs:
        if not isinstance(seg, dict):
            continue
        if seg.get("type") == 3 and seg.get("url"):
            parts.append(str(seg.get("url") or ""))
        elif seg.get("text"):
            parts.append(str(seg.get("text") or ""))
    txt = "".join(parts).strip()
    return txt or str(block.get("title") or "").strip()


def _block_segments(block: dict) -> tuple[str, list]:
    """返回 (完整文本, 链接 URL 列表)。"""
    data = block.get("data") or {}
    segs = data.get("segments") if isinstance(data, dict) else None
    parts = []
    urls = []
    if isinstance(segs, list):
        for seg in segs:
            if not isinstance(seg, dict):
                continue
            if seg.get("type") == 3 and seg.get("url"):
                urls.append(str(seg.get("url") or ""))
            if seg.get("text"):
                parts.append(str(seg.get("text") or ""))
            elif seg.get("url"):
                parts.append(str(seg.get("url") or ""))
    title = str(block.get("title") or "").strip()
    text = "".join(parts).strip() or title
    for u in _URL_RX.findall(title + " " + text):
        urls.append(u)
    out = []
    seen = set()
    for u in urls:
        u = u.strip().rstrip(".,;，。；、)）]】}>")
        if u and u not in seen:
            seen.add(u)
            out.append(u)
    return text, out


def _parse_doc(data: dict, doc_id: str) -> tuple[list, list]:
    """解析一个 FlowUs 文档，返回 (网盘条目, 子页 [(id, code)])。"""
    blocks = data.get("blocks") or {}
    root = blocks.get(doc_id)
    if isinstance(root, dict) and isinstance(root.get("subNodes"), list):
        order = root.get("subNodes") or []
    else:
        order = sorted(blocks.keys(),
                       key=lambda k: (blocks[k].get("createdAt") or 0))
    items = []
    subpages = []
    seen_sub = set()
    seen_url = set()
    cur_title = ""
    for uid in order:
        b = blocks.get(uid)
        if not isinstance(b, dict):
            continue
        text, urls = _block_segments(b)
        # 主页面/子页中指向其他 FlowUs 分享页的链接
        for u in urls:
            m = _FLOWUS_RX.search(u)
            if m and m.group(1) != doc_id and m.group(1) not in seen_sub:
                seen_sub.add(m.group(1))
                cm = re.search(r"[?&]code=([^&]+)", u)
                subpages.append((m.group(1), cm.group(1) if cm else ""))
        mapped = []
        for u in urls:
            ptype = _platform_of(u)
            if ptype:
                mapped.append((u, ptype))
        if mapped:
            if not cur_title:
                continue
            for u, ptype in mapped:
                key = _norm_url(u)
                if not key or key in seen_url:
                    continue
                seen_url.add(key)
                items.append({
                    "url_key": key,
                    "url": u,
                    "title": cur_title,
                    "platform": ptype,
                    "password": _pwd_of(u, text),
                })
            continue
        if urls:
            # 链接行里没有识别到网盘平台（例如 kdocs/导航链接），不覆盖当前标题
            continue
        clean = " ".join(text.split())
        if clean:
            cur_title = clean[:200]
    return items, subpages


def fetch_items() -> tuple[list, dict]:
    """抓主页面 -> 子页 -> 合并全部网盘链接。"""
    main_id, main_code = _resolve_short(DEFAULT_URL)
    main_data = _fetch_doc(main_id, main_code)
    _, subpages = _parse_doc(main_data, main_id)
    # 主页面本身偶尔也会直接放网盘链接
    main_items, _ = _parse_doc(main_data, main_id)
    if not subpages:
        raise RuntimeError("FlowUs 主页面没有找到子页链接")

    all_items = list(main_items)
    seen = {it["url_key"] for it in all_items}
    errors = []
    done = 0

    def _one(sid, code):
        return sid, _fetch_doc(sid, code)

    with ThreadPoolExecutor(max_workers=4) as ex:
        futs = {ex.submit(_one, sid, code): sid for sid, code in subpages}
        for fut in as_completed(futs):
            sid = futs[fut]
            try:
                _, data = fut.result()
                items, _ = _parse_doc(data, sid)
                done += 1
                for it in items:
                    key = it.get("url_key")
                    if key and key not in seen:
                        seen.add(key)
                        all_items.append(it)
            except Exception as e:
                errors.append("%s: %s" % (sid[:8], str(e)[:80]))

    if not all_items:
        raise RuntimeError("FlowUs 子页没有找到网盘链接" +
                           ("（%s）" % "；".join(errors[:3]) if errors else ""))
    return all_items, {
        "main": main_id,
        "subpages": len(subpages),
        "subpages_ok": done,
        "errors": errors[:5],
    }


def _fail_state() -> tuple:
    try:
        st = db.flowus_state_get()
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


def _reset_failures():
    try:
        db.flowus_state_set(fail_count=0, last_fail_at=0, last_error="")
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
            n = db.flowus_replace(items, today)
            _reset_failures()
            _state = {"at": time.time(), "ok": True, "error": "",
                      "count": n}
            print(f"[flowus] 抓取完成：{n} 条，子页 "
                  f"{info.get('subpages_ok')}/{info.get('subpages')}，"
                  f"用时 {time.time() - started:.1f}s", flush=True)
            if info.get("errors"):
                print(f"[flowus] 部分子页失败：{info['errors']}", flush=True)
            return {"ok": True, "count": n, "batch_date": today,
                    "elapsed": round(time.time() - started, 1),
                    "subpages": info.get("subpages"),
                    "subpages_ok": info.get("subpages_ok")}
        except Exception as e:
            fails, _at = _fail_state()
            try:
                db.flowus_state_set(fail_count=fails + 1,
                                    last_fail_at=time.time(),
                                    last_error=str(e))
            except Exception:
                pass
            _state = {"at": time.time(), "ok": False, "error": str(e),
                      "count": db.flowus_count()}
            print(f"[flowus] 抓取失败（第 {fails + 1} 次）：{e}", flush=True)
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
        last_error = db.flowus_state_get().get("last_error") or ""
    except Exception:
        pass
    return {
        "ok": True,
        "name": SOURCE_NAME,
        "url": DEFAULT_URL,
        "count": db.flowus_count(),
        "batch_date": db.flowus_batch_date(),
        "last_at": db.flowus_last_time(),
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
        print(f"[flowus] 初次抓取失败：{e}", flush=True)


def start():
    global _started
    if _started:
        return
    _started = True
    threading.Thread(target=_scheduler, daemon=True, name="flowus").start()
    try:
        empty = db.flowus_count() == 0
    except Exception:
        empty = False
    if empty and _can_auto_fetch():
        threading.Thread(target=_initial_fetch, daemon=True,
                         name="flowus-init").start()
