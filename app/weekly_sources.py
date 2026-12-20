"""「最近更新」周表数据来源（v1168 重做）。

来源（只取每周更新的作品，统一成周表需要的结构）：
- 爱奇艺追番表   mesh.if.iqiyi.com/portal/lw/v7/channel/cartoon
- 腾讯视频动漫    pbaccess .../PageService/getPage（page_params.week=YYYYMMDD）
- 优酷动漫        youku.com/ku/webcomic（SSR window.__INITIAL_DATA__）
- 芒果TV追番表    dc.bz.mgtv.com/dynamic/v1/channel/index（moduleTitle 含「追番表」）
- B站国创时间表   api.bilibili.com/pgc/web/timeline?types=4

约定：
- 只做动漫/国创这一类（kind="anime"），其余分类返回空。
- 爱奇艺 / 优酷 / B站 只提供「本周」；腾讯按日期可取任意周；芒果是固定排播，
  任意周都能映射。
- 抓取结果按周缓存 10 分钟，失败不写缓存，不影响其他来源。
"""
from __future__ import annotations

import json
import re
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, timedelta

import httpx

from .netutil import ipv4_transport

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

_TTL = 600
_CACHE: dict[str, tuple[float, dict]] = {}
_LOCK = threading.RLock()

_WD_CN = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "日": 7, "天": 7}
_WD_NAME = "一二三四五六日"


# ---------- 通用 ----------
def _client(timeout=20):
    return httpx.Client(timeout=timeout, follow_redirects=True,
                        transport=ipv4_transport(),
                        headers={"User-Agent": UA,
                                 "Accept": "application/json,*/*"})


def _get_json(url, params=None, headers=None, timeout=20):
    h = {}
    if headers:
        h.update(headers)
    with _client(timeout) as c:
        r = c.get(url, params=params, headers=h)
    if r.status_code >= 400:
        raise ValueError("HTTP %d" % r.status_code)
    return r.json()


def _get_text(url, headers=None, timeout=25):
    h = {}
    if headers:
        h.update(headers)
    with _client(timeout) as c:
        r = c.get(url, headers=h)
    if r.status_code >= 400:
        raise ValueError("HTTP %d" % r.status_code)
    return r.text


def _post_json(url, body, headers=None, timeout=20):
    h = {"Content-Type": "application/json"}
    if headers:
        h.update(headers)
    with _client(timeout) as c:
        r = c.post(url, content=json.dumps(body), headers=h)
    if r.status_code >= 400:
        raise ValueError("HTTP %d" % r.status_code)
    return r.json()


def _clean(s):
    return re.sub(r"\s+", " ", str(s or "")).strip()


def _norm_title(title):
    s = str(title or "").strip().replace("：", ":").replace("（", "(").replace("）", ")")
    s = re.sub(r"\s+", "", s)
    s = re.sub(r"[《》<>「」『』\"'·,，.。!！?？:;；、/\\|_\-—]", "", s)
    return s.lower()


def _this_monday():
    t = date.today()
    return t - timedelta(days=t.weekday())


def _resolve_monday(week):
    if week and week not in ("current", ""):
        try:
            d = date.fromisoformat(week)
            return d - timedelta(days=d.weekday())
        except Exception:
            pass
    return _this_monday()


def _parse_weekly(text):
    """「每周一、三 10:00」「每天」→ [1, 3] / [1..7]。"""
    s = str(text or "")
    if "每天" in s or "每日" in s:
        return list(range(1, 8))
    m = re.search(r"每周([一二三四五六日天、,，\s]+)", s)
    if not m:
        return []
    return sorted({_WD_CN[ch] for ch in m.group(1) if ch in _WD_CN})


def _item(source, source_name, ext_id, title, poster, remarks="",
          sub="", weekday=None, year=None, url=""):
    title = _clean(title)
    if not title or not weekday:
        return None
    return {
        "id": "%s:%s" % (source, ext_id or title),
        "source": source, "source_name": source_name,
        "title": title, "poster": str(poster or ""),
        "remarks": _clean(remarks), "sub": _clean(sub),
        "weekday": int(weekday), "year": year, "url": str(url or ""),
        "kind": "anime", "playable": False,
    }


# ---------- 爱奇艺 ----------
def fetch_iqiyi():
    j = _get_json("https://mesh.if.iqiyi.com/portal/lw/v7/channel/cartoon",
                  {"mode": "page", "page": 1, "channelName": "cartoon"})
    items = (j.get("data") or j).get("items") or []
    block = next((x for x in items if str(x.get("title") or "") == "追番表"), None)
    if not block:
        return []
    out = []
    for day in block.get("video") or []:
        wd = _WD_CN.get(str(day.get("title") or "").replace("周", "").strip())
        if not wd:
            continue
        for v in day.get("data") or []:
            it = _item(
                "iqiyi", "爱奇艺", v.get("album_id"),
                v.get("display_name") or v.get("short_display_name") or v.get("title"),
                v.get("album_image_url_hover") or v.get("image_url_normal") or v.get("back_image"),
                remarks=v.get("dq_updatestatus") or "",
                sub=v.get("desc") or "",
                weekday=wd,
                url=v.get("page_url") or "",
            )
            if it:
                out.append(it)
    return out


# ---------- 腾讯视频 ----------
_QQ_URL = ("https://pbaccess.video.qq.com/trpc.vector_layout.page_view."
           "PageService/getPage?video_appid=3000010&vversion_platform=2")


def _qq_day(d):
    body = {
        "page_params": {
            "page_type": "channel", "page_id": "100119", "scene": "channel",
            "new_mark_label_enabled": "1", "week": d.strftime("%Y%m%d"),
        },
        "page_bypass_params": {
            "params": {
                "platform_id": "2", "caller_id": "3000010",
                "data_mode": "default", "user_mode": "default",
                "page_type": "channel", "page_id": "100119", "scene": "channel",
            },
            "scene": "channel",
        },
        "page_context": None,
    }
    j = _post_json(_QQ_URL, body, headers={
        "Origin": "https://v.qq.com",
        "Referer": "https://v.qq.com/channel/cartoon",
    })
    cards = ((j.get("data") or {}).get("CardList")) or []
    card = next((c for c in cards if c.get("type") == "channel_play_schedule"), None)
    if not card:
        return []
    out = []
    wd = d.isoweekday()
    for x in ((card.get("children_list") or {}).get("list") or {}).get("cards") or []:
        if x.get("type") != "poster":
            continue
        p = x.get("params") or {}
        it = _item(
            "tencent", "腾讯视频", p.get("cid"),
            p.get("title"), p.get("image_url"),
            remarks=p.get("episode_updated") or "",
            sub=p.get("sub_title") or p.get("update_notify_desc") or "",
            weekday=wd,
            url="https://v.qq.com/x/cover/%s.html" % p.get("cid") if p.get("cid") else "",
        )
        if it:
            out.append(it)
    return out


def fetch_tencent(dates):
    out = []
    with ThreadPoolExecutor(max_workers=4) as ex:
        futs = [ex.submit(_qq_day, d) for d in dates]
        for f in as_completed(futs):
            try:
                out.extend(f.result())
            except Exception:
                pass
    return out


# ---------- 优酷 ----------
def fetch_youku():
    html = _get_text("https://www.youku.com/ku/webcomic")
    m = re.search(r"window\.__INITIAL_DATA__\s*=\s*", html)
    if not m:
        return []
    end = html.find("</script>", m.end())
    if end < 0:
        return []
    raw = html[m.end():end].strip().rstrip(";")
    raw = re.sub(r":\s*undefined", ":null", raw)
    d = json.loads(raw)
    out = []
    for mod in d.get("moduleList") or []:
        for comp in mod.get("components") or []:
            if comp.get("title") != "每日更新":
                continue
            tabs = comp.get("tabList") or []
            lists = comp.get("itemList") or []
            for i, _tab in enumerate(tabs[:7]):
                wd = i + 1
                rows = lists[i] if i < len(lists) else []
                for v in rows or []:
                    it = _item(
                        "youku", "优酷", v.get("action_value"),
                        v.get("title"), v.get("img"),
                        remarks=v.get("lbTexts") or "",
                        sub=v.get("desc") or "",
                        weekday=wd,
                        url=("https://v.youku.com/v_show/id_%s.html" % v.get("action_value")
                             if v.get("action_value") else ""),
                    )
                    if it:
                        out.append(it)
    return out


# ---------- 芒果TV ----------
def fetch_mango():
    uid = str(uuid.uuid4())
    url = ("https://dc.bz.mgtv.com/dynamic/v1/channel/index/%s/9.1.0/"
           "10.0/10000000/space/0/4/8" % uid)
    j = _get_json(url, {"osType": "window", "seqId": uid,
                        "device": "pc", "playList": ""},
                  headers={"Referer": "https://www.mgtv.com/cartoon/"})
    out = []
    for mod in j.get("data") or []:
        if "追番" not in str(mod.get("moduleTitle") or ""):
            continue
        for dsl in mod.get("DSLList") or []:
            for v in ((dsl.get("data") or {}).get("items") or []):
                wds = _parse_weekly(v.get("timeLineDateTime"))
                for wd in wds:
                    it = _item(
                        "mango", "芒果TV", v.get("jumpId"),
                        v.get("name"), v.get("imageV") or v.get("imageH") or v.get("thumbImg"),
                        remarks="", sub=v.get("timeLineDateTime") or "",
                        weekday=wd,
                        url=v.get("videoUrl") or "",
                    )
                    if it:
                        out.append(it)
    return out


# ---------- B站 ----------
def fetch_bilibili(monday):
    j = _get_json("https://api.bilibili.com/pgc/web/timeline",
                  {"types": 4, "before": 6, "after": 6},
                  headers={"Referer": "https://www.bilibili.com/guochuang/timeline/"})
    if j.get("code") not in (0, None):
        return []
    out = []
    for day in j.get("result") or []:
        ds = str(day.get("date") or "")
        m = re.match(r"^(\d{1,2})-(\d{1,2})$", ds)
        if not m:
            continue
        try:
            mm, dd = int(m.group(1)), int(m.group(2))
            d = date(monday.year, mm, dd)
            if mm == 12 and monday.month == 1:
                d = date(monday.year - 1, mm, dd)
            elif mm == 1 and monday.month == 12:
                d = date(monday.year + 1, mm, dd)
        except Exception:
            continue
        if not (monday <= d <= monday + timedelta(days=6)):
            continue
        wd = d.isoweekday()
        for e in day.get("episodes") or []:
            it = _item(
                "bilibili", "哔哩哔哩", e.get("season_id"),
                e.get("title"), e.get("cover"),
                remarks=e.get("pub_index") or "",
                sub=("%s 更新" % e.get("pub_time")) if e.get("pub_time") else "",
                weekday=wd,
                url=("https://www.bilibili.com/bangumi/play/ss%s" % e.get("season_id")
                     if e.get("season_id") else ""),
            )
            if it:
                out.append(it)
    return out


# ---------- 组装 ----------
def _collect_week(monday):
    current = monday == _this_monday()
    dates = [monday + timedelta(days=i) for i in range(7)]
    jobs = {}

    def run(fn, *args):
        return fn(*args)

    with ThreadPoolExecutor(max_workers=5) as ex:
        if current:
            jobs[ex.submit(run, fetch_iqiyi)] = "iqiyi"
        jobs[ex.submit(run, fetch_tencent, dates)] = "tencent"
        if current:
            jobs[ex.submit(run, fetch_youku)] = "youku"
        jobs[ex.submit(run, fetch_mango)] = "mango"
        if current:
            jobs[ex.submit(run, fetch_bilibili, monday)] = "bilibili"

        items, errors = [], []
        for f in as_completed(jobs):
            name = jobs[f]
            try:
                got = f.result() or []
                if name == "mango":
                    for it in got:
                        it["_date"] = monday + timedelta(days=it["weekday"] - 1)
                elif name in ("iqiyi", "youku"):
                    for it in got:
                        it["_date"] = monday + timedelta(days=it["weekday"] - 1)
                elif name in ("tencent", "bilibili"):
                    for it in got:
                        it["_date"] = monday + timedelta(days=it["weekday"] - 1)
                items.extend(got)
            except Exception as e:
                errors.append("%s: %s" % (name, str(e)[:80]))

    # 只保留本周窗口
    items = [x for x in items if x.get("_date") and monday <= x["_date"] <= dates[-1]]
    # 同一天同一部作品跨来源合并
    merged = {}
    for it in items:
        key = (it["_date"], _norm_title(it["title"]))
        hit = merged.get(key)
        if hit:
            if it["source_name"] not in hit["source_name"]:
                hit["source_name"] += " / " + it["source_name"]
            if not hit["remarks"] and it["remarks"]:
                hit["remarks"] = it["remarks"]
            if not hit["poster"] and it["poster"]:
                hit["poster"] = it["poster"]
            if not hit["url"] and it["url"]:
                hit["url"] = it["url"]
            continue
        it = dict(it)
        it["forecast"] = it["source_name"]
        merged[key] = it
    return {"items": list(merged.values()), "errors": errors, "monday": monday}


def week_data(monday):
    key = monday.isoformat()
    now = time.time()
    with _LOCK:
        hit = _CACHE.get(key)
        if hit and now - hit[0] < _TTL:
            return hit[1]
    data = _collect_week(monday)
    # 全源失败（无条目且有 errors）不写 10 分钟缓存，避免整周空白被固定
    if data.get("items") or not data.get("errors"):
        with _LOCK:
            _CACHE[key] = (time.time(), data)
    return data


def calendar(week="current", kind="series", weekday=1, limit=20, cursor="", mode="day"):
    monday = _resolve_monday(week)
    dates = [monday + timedelta(days=i) for i in range(7)]
    data = week_data(monday)
    week_items = data.get("items") or []
    # 目前五个来源都属动漫/国创；周表计数按动漫统计，避免前端 summary
    # 不带 kind 时整周显示 0。
    items = week_items if kind == "anime" else []

    zero = {"all": 0, "movie": 0, "series": 0, "anime": 0, "variety": 0}
    day_counts = []
    for i, d in enumerate(dates):
        counts = dict(zero)
        n = sum(1 for x in week_items if x.get("_date") == d)
        counts["all"] = n
        counts["anime"] = n
        day_counts.append({
            "date": d.isoformat(), "weekday": i + 1,
            "label": "周" + _WD_NAME[i], "totals": counts,
        })

    if mode == "summary":
        return {"ok": True, "week": dates[0].isoformat(), "days": day_counts,
                "errors": data.get("errors") or []}

    weekday = max(1, min(int(weekday or 1), 7))
    target = dates[weekday - 1]
    day_items = [x for x in items if x.get("_date") == target]
    day_items.sort(key=lambda x: (x.get("source_name") or "", x.get("title") or ""))
    total = len(day_items)
    limit = max(1, min(100, int(limit or 20)))
    off = int(cursor or 0) if str(cursor).isdigit() else 0
    off = max(0, min(off, total))
    chunk = day_items[off:off + limit]
    cards = []
    for x in chunk:
        cards.append({
            "id": x.get("id"), "title": x.get("title"),
            "year": x.get("year"), "poster": x.get("poster") or "",
            "kind": x.get("kind") or "anime", "remarks": x.get("remarks") or "",
            "sub": x.get("sub") or "",
            "forecast": x.get("forecast") or "", "playable": False,
            "heat": 0, "source": x.get("source"),
            "source_name": x.get("source_name"),
        })
    return {"ok": True, "week": dates[0].isoformat(), "weekday": weekday,
            "date": target.isoformat(), "total": total, "items": cards,
            "has_more": off + limit < total,
            "next_cursor": str(off + limit) if off + limit < total else "",
            "errors": data.get("errors") or []}
