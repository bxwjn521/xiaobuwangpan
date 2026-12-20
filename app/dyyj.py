"""电影云集：抓取 link3 短链指向的腾讯文档资源表，作为搜索结果补充来源。

流程（全部纯 HTTP，无需浏览器）：
    link3.cc/dyyj --v5.api.link3.cc/api/no_auth/user--> 腾讯文档地址
    --dop-api/opendoc--> globalPadId + 工作表清单（电影/剧集/动漫/综艺）
    --dop-api/get/sheet（zlib+protobuf）--> 每行「片名/类型/地区/年代/状态 + 各网盘链接」

短链固定，文档地址每次实时解析，文档 ID 变化不影响。
每天 12:00、23:00 各抓取一次，成功后整天替换 dyyj_links 表；失败保留上次数据。
"""
from __future__ import annotations

import base64
import json
import re
import threading
import time
import urllib.parse
import zlib
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import httpx

from . import db

TZ = ZoneInfo("Asia/Shanghai")
SOURCE_NAME = "电影云集"
LINK3_URL = "https://link3.cc/dyyj"
LINK3_USER = "dyyj"
TARGET_TITLE_KEY = "电影、剧集"
CATEGORIES = ("电影", "剧集", "动漫", "综艺")
BLOCK_ROWS = 256
MAX_ROWS = 30000
RUN_TIMES = ((12, 0), (23, 0))

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/144.0.0.0 Safari/537.36")
TIMEOUT = 30
MAX_AUTO_FAILS = 3
FAIL_COOLDOWN = 3600

_started = False
_stop = threading.Event()
_fetch_lock = threading.Lock()
_state = {"at": 0.0, "ok": False, "error": "", "count": 0}

# 链接域名 -> 平台标识（与 relay.py 保持一致）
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


def _platform_of(url: str) -> str:
    for name, rx in _PLATFORM_RX:
        if rx.search(url):
            return name
    return ""


def _norm_url(url: str) -> str:
    u = str(url or "").strip()
    if not u:
        return ""
    u = re.sub(r"[?#].*$", "", u)
    return u.rstrip("/").lower()


# ---------------------------------------------------------------------------
# protobuf 解析（腾讯文档 get/sheet 的 related_sheet 字段）
# ---------------------------------------------------------------------------

def _rv(b: bytes, i: int):
    v = 0
    s = 0
    while True:
        c = b[i]
        i += 1
        v |= (c & 0x7F) << s
        if not c & 0x80:
            break
        s += 7
    return v, i


def _fields(b: bytes, start: int, end: int):
    i = start
    out = []
    while i < end:
        key, i = _rv(b, i)
        f, wt = key >> 3, key & 7
        if wt == 0:
            v, i = _rv(b, i)
            out.append((f, 0, v, i, i))
        elif wt == 2:
            ln, i = _rv(b, i)
            out.append((f, 2, None, i, i + ln))
            i += ln
        elif wt == 5:
            i += 4
        elif wt == 1:
            i += 8
        else:
            break
    return out


def _text(b: bytes, s0: int, s1: int):
    try:
        return b[s0:s1].decode("utf-8")
    except Exception:
        return None


def parse_block(buf: bytes) -> dict:
    """解析一个 256 行分块，返回 {text_pool, link_pool, cells:[{row,col,val}]}"""
    out = {"text_pool": [], "link_pool": [], "cells": []}
    top = _fields(buf, 0, len(buf))
    if not top:
        return out
    lvl1 = _fields(buf, top[0][3], top[0][4])
    p19 = None
    for blk in [x for x in lvl1 if x[0] == 5]:
        lvl5 = _fields(buf, blk[3], blk[4])
        found = [x for x in lvl5 if x[0] == 19]
        if found:
            p19 = found[0]
            break
    if not p19:
        return out
    c19 = _fields(buf, p19[3], p19[4])

    for f, wt, v, s0, s1 in c19:
        if f != 5:
            continue
        for f2, wt2, v2, a0, a1 in _fields(buf, s0, s1):
            if wt2 != 2:
                continue
            if f2 == 1:
                txt = None
                for ff, ww, vv, b0, b1 in _fields(buf, a0, a1):
                    if ff == 1 and ww == 2:
                        txt = _text(buf, b0, b1)
                out["text_pool"].append(txt)
            elif f2 == 2:
                url = None
                for ff, ww, vv, b0, b1 in _fields(buf, a0, a1):
                    if ww != 2:
                        continue
                    for f3, w3, v3, c0, c1 in _fields(buf, b0, b1):
                        if f3 == 3 and w3 == 2:
                            s = _text(buf, c0, c1)
                            if not s:
                                continue
                            s = s.strip().lstrip("#")
                            if s.startswith("http"):
                                url = s
                out["link_pool"].append(url)

    cur_row = 0
    for f, wt, v, s0, s1 in c19:
        if f != 6:
            continue
        sub = _fields(buf, s0, s1)
        r = next((x[2] for x in sub if x[0] == 1), None)
        c = next((x[2] for x in sub if x[0] == 2), None)
        if r is not None:
            cur_row = r
        if c is None:
            continue
        f3 = next((x for x in sub if x[0] == 3), None)
        if not f3:
            continue
        kind = None
        idx = None
        rich = None
        for k, w, vv, a0, a1 in _fields(buf, f3[3], f3[4]):
            if k == 1 and w == 0:
                kind = vv
            elif k == 2 and w == 2:
                inner = _fields(buf, a0, a1)
                idx = next((x[2] for x in inner if x[0] == 1), 0)
            elif k == 17 and w == 2:
                rich = _text(buf, a0, a1)
        val = None
        if kind == 4:
            if idx is not None and idx < len(out["text_pool"]):
                val = out["text_pool"][idx]
        elif kind == 6:
            if idx is not None and idx < len(out["link_pool"]):
                val = out["link_pool"][idx]
            if not val and out["link_pool"]:
                val = out["link_pool"][0]
        elif kind == 2 and rich:
            try:
                arr = json.loads(rich.strip().lstrip("-"))
                if arr and isinstance(arr, list) and arr[0]:
                    val = arr[0][1]
            except Exception:
                val = rich
        if val is not None and str(val).strip():
            out["cells"].append({"row": cur_row, "col": c, "val": str(val).strip()})
    return out


# ---------------------------------------------------------------------------
# 网络
# ---------------------------------------------------------------------------

def _get(url: str, referer: str = "https://docs.qq.com/", timeout: int = TIMEOUT) -> str:
    headers = {"User-Agent": UA, "Referer": referer,
               "Accept-Language": "zh-CN,zh;q=0.9"}
    with httpx.Client(timeout=timeout, follow_redirects=True) as cli:
        r = cli.get(url, headers=headers)
        r.raise_for_status()
        return r.text


def _post_json(url: str, payload: dict, referer: str) -> dict:
    headers = {"User-Agent": UA, "Content-Type": "application/json",
               "Referer": referer, "Origin": "https://link3.cc"}
    with httpx.Client(timeout=TIMEOUT, follow_redirects=True) as cli:
        r = cli.post(url, json=payload, headers=headers)
        r.raise_for_status()
        return r.json()


def resolve_doc() -> dict:
    """短链 -> 目标腾讯文档 {pad_id, tab, url}"""
    j = _post_json("https://v5.api.link3.cc:5678/api/no_auth/user",
                   {"username": LINK3_USER}, "https://link3.cc/")
    links = (j.get("data") or {}).get("links") or []
    if isinstance(links, str):
        links = json.loads(links)
    if not isinstance(links, list):
        raise RuntimeError("短链返回数据格式异常")
    cand = None
    for it in links:
        tv = (it or {}).get("typeValue") or {}
        title = str(tv.get("title") or "")
        nav = str(tv.get("nav_url") or "")
        if nav and TARGET_TITLE_KEY in title:
            cand = nav
            break
    if not cand:
        for it in links:
            tv = (it or {}).get("typeValue") or {}
            nav = str(tv.get("nav_url") or "")
            if "docs.qq.com/sheet/" in nav:
                cand = nav
                break
    if not cand:
        raise RuntimeError("短链里没有找到腾讯文档入口")
    u = urllib.parse.urlparse(cand)
    parts = [p for p in u.path.split("/") if p]
    pad_id = parts[-1] if parts else ""
    tab = urllib.parse.parse_qs(u.query).get("tab", [""])[0]
    if not pad_id:
        raise RuntimeError("腾讯文档地址无法解析")
    return {"pad_id": pad_id, "tab": tab, "url": cand}


def open_doc(pad_id: str, tab: str) -> tuple[str, list]:
    """返回 (globalPadId, 工作表清单)"""
    url = ("https://docs.qq.com/dop-api/opendoc?id=" + pad_id
           + "&tab=" + (tab or "")
           + "&normal=1&outformat=1&startrow=0&endrow=60"
           + "&block_start_row=0&block_end_row=255&block_start_col=0"
           + "&block_end_col=31&needSheetState=1&wb=1&nowb=0&noEscape=1")
    j = json.loads(_get(url, "https://docs.qq.com/sheet/" + pad_id))
    cv = j.get("clientVars") or {}
    gpad = str(cv.get("globalPadId") or "")
    sheets = []
    try:
        header = cv["collab_client_vars"]["header"]
        for blk in header:
            for it in (blk.get("d") or []):
                if it.get("id") and it.get("name"):
                    sheets.append({"id": str(it["id"]), "name": str(it["name"]),
                                   "hidden": bool(it.get("hidden"))})
    except Exception:
        pass
    if not gpad:
        raise RuntimeError("腾讯文档没有返回 globalPadId")
    return gpad, sheets


def fetch_block(gpad: str, sub_id: str, start: int, end: int, referer: str):
    url = ("https://docs.qq.com/dop-api/get/sheet?padId="
           + urllib.parse.quote(gpad, safe="")
           + "&subId=" + sub_id
           + "&startrow=%d&endrow=%d&outformat=1&normal=1&nowb=1" % (start, end))
    j = json.loads(_get(url, referer))
    item = ((j.get("data") or {}).get("initialAttributedText") or {}).get("text") or []
    if not item:
        return None
    b64 = item[0].get("related_sheet")
    if not b64:
        return None
    return zlib.decompress(base64.b64decode(b64))


def fetch_sheet_rows(gpad: str, sub_id: str, referer: str) -> dict:
    """按 256 行分块抓完整张表，返回 {row: {col: val}}"""
    rows = {}
    start = 0
    empty_rounds = 0
    while start < MAX_ROWS:
        end = min(start + BLOCK_ROWS, start + BLOCK_ROWS)
        try:
            buf = fetch_block(gpad, sub_id, start, end, referer)
        except Exception as e:
            print(f"[dyyj] 分块 {start}-{end} 失败：{e}", flush=True)
            start += BLOCK_ROWS
            continue
        if not buf:
            break
        blk = parse_block(buf)
        added = 0
        for c in blk["cells"]:
            if start > 0 and c["row"] == start:
                continue
            rows.setdefault(c["row"], {})[c["col"]] = c["val"]
            added += 1
        if added == 0:
            empty_rounds += 1
            if empty_rounds >= 2:
                break
        else:
            empty_rounds = 0
        start += BLOCK_ROWS
    return rows


def _pick_cols(header: dict) -> dict:
    """按表头文字定位列号。"""
    cols = {}
    for c, v in header.items():
        s = str(v or "").strip()
        if not s:
            continue
        if "片名" in s or s == "名称":
            cols.setdefault("title", c)
        elif "类型" in s:
            cols.setdefault("genre", c)
        elif "地区" in s or "国家" in s:
            cols.setdefault("region", c)
        elif "年代" in s or "年份" in s:
            cols.setdefault("year", c)
        elif "状态" in s:
            cols.setdefault("status", c)
    return cols


def rows_to_items(rows: dict, category: str) -> list:
    """把表格行转成链接条目（每行可能有多条网盘链接）。"""
    if not rows:
        return []
    header = rows.get(0) or {}
    cols = _pick_cols(header)
    title_col = cols.get("title", 3)
    out = []
    seen = set()
    for r in sorted(rows):
        if r == 0:
            continue
        cells = rows[r]
        title = str(cells.get(title_col) or "").strip()
        if not title:
            continue
        meta = {
            "category": category,
            "genre": str(cells.get(cols["genre"]) or "").strip() if "genre" in cols else "",
            "region": str(cells.get(cols["region"]) or "").strip() if "region" in cols else "",
            "year": str(cells.get(cols["year"]) or "").strip() if "year" in cols else "",
            "status": str(cells.get(cols["status"]) or "").strip() if "status" in cols else "",
        }
        for c, v in cells.items():
            url = str(v or "").strip()
            if not url.startswith("http"):
                continue
            platform = _platform_of(url)
            if not platform:
                continue
            key = _norm_url(url)
            if not key or key in seen:
                continue
            seen.add(key)
            out.append({
                "url_key": key,
                "url": url,
                "title": title,
                "platform": platform,
                "password": "",
                **meta,
            })
    return out


def fetch_items() -> tuple[list, dict]:
    """完整抓取 4 个分类，返回 (条目, 诊断信息)。"""
    doc = resolve_doc()
    gpad, sheets = open_doc(doc["pad_id"], doc["tab"])
    by_name = {s["name"]: s["id"] for s in sheets}
    info = {"doc": doc["url"], "sheets": {}, "missing": []}
    items = []
    for cat in CATEGORIES:
        sub = by_name.get(cat)
        if not sub:
            info["missing"].append(cat)
            continue
        try:
            rows = fetch_sheet_rows(gpad, sub, doc["url"])
            got = rows_to_items(rows, cat)
            info["sheets"][cat] = {"rows": len(rows), "items": len(got)}
            items.extend(got)
        except Exception as e:
            info["sheets"][cat] = {"error": str(e)}
            print(f"[dyyj] {cat} 抓取失败：{e}", flush=True)
    if not items:
        raise RuntimeError("没有抓到任何资源条目")
    return items, info


# ---------------------------------------------------------------------------
# 抓取 / 入库
# ---------------------------------------------------------------------------

def _fail_state():
    try:
        st = db.dyyj_state_get()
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
        db.dyyj_state_set(fail_count=0, last_error="")
    except Exception:
        pass


def run_fetch(manual: bool = False) -> dict:
    """抓取并整天替换入库。manual=True 不受失败暂停限制。"""
    global _state
    with _fetch_lock:
        if not manual and not _can_auto_fetch():
            n, at = _fail_state()
            return {"ok": False, "skipped": True,
                    "error": f"自动抓取已暂停（连续失败 {n} 次），请手动重试"}
        started = time.time()
        try:
            items, info = fetch_items()
            today = datetime.now(TZ).strftime("%Y-%m-%d")
            n = db.dyyj_replace(items, today)
            _reset_failures()
            _state = {"at": time.time(), "ok": True, "error": "", "count": n}
            print(f"[dyyj] 抓取完成：{n} 条 用时 {time.time() - started:.1f}s "
                  f"{info.get('sheets')}", flush=True)
            return {"ok": True, "count": n, "batch_date": today,
                    "elapsed": round(time.time() - started, 1),
                    "sheets": info.get("sheets"), "missing": info.get("missing")}
        except Exception as e:
            fails, _at = _fail_state()
            try:
                db.dyyj_state_set(fail_count=fails + 1,
                                  last_fail_at=time.time(),
                                  last_error=str(e))
            except Exception:
                pass
            _state = {"at": time.time(), "ok": False, "error": str(e),
                      "count": db.dyyj_count()}
            print(f"[dyyj] 抓取失败（第 {fails + 1} 次）：{e}", flush=True)
            return {"ok": False, "error": str(e)}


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
        last_error = db.dyyj_state_get().get("last_error") or ""
    except Exception:
        pass
    return {
        "ok": True,
        "name": SOURCE_NAME,
        "url": LINK3_URL,
        "count": db.dyyj_count(),
        "batch_date": db.dyyj_batch_date(),
        "last_at": db.dyyj_last_time(),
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
        print(f"[dyyj] 初次抓取失败：{e}", flush=True)


def start():
    global _started
    if _started:
        return
    _started = True
    threading.Thread(target=_scheduler, daemon=True, name="dyyj").start()
    try:
        empty = db.dyyj_count() == 0
    except Exception:
        empty = False
    if empty and _can_auto_fetch():
        threading.Thread(target=_initial_fetch, daemon=True,
                         name="dyyj-init").start()
