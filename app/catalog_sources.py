"""八个内容来源的目录适配器。

每个来源直接调用该平台自己的列表接口，统一成同一结构返回：
    {id, title, poster, update, year, score, url, kind, playable}

来源：
    iqiyi / tencent / youku / mango / migu / bilibili / douban / tmdb

设计约束（与用户确认）：
- 只按来源切换，不做跨站合并，因此不存在跨站重复
- 每个来源默认只取第一页，下拉再取下一页
- 站内按 id 去重
- 不缓存全量，低频请求，避免触发风控
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import threading
import time

import httpx

from .netutil import ipv4_transport

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")

KINDS = ("series", "bangumi", "anime", "movie", "variety")
BASE_KINDS = ("series", "anime", "movie", "variety")
KIND_CN = {"series": "剧集", "bangumi": "番剧", "anime": "动漫",
           "movie": "电影", "variety": "综艺"}

# 来源元数据：顺序即前端标签顺序
# filters 表示该来源支持哪些筛选：area / language / year / genre
SOURCES = [
    {"id": "iqiyi", "name": "爱奇艺", "kinds": list(BASE_KINDS), "ready": True,
     "filters": []},
    {"id": "tencent", "name": "腾讯视频", "kinds": list(BASE_KINDS), "ready": True,
     "filters": ["area", "year"]},
    {"id": "youku", "name": "优酷", "kinds": list(BASE_KINDS), "ready": True,
     "filters": ["area", "genre", "year"]},
    {"id": "mango", "name": "芒果TV", "kinds": list(BASE_KINDS), "ready": True,
     "filters": ["year"]},
    {"id": "migu", "name": "咪咕视频", "kinds": list(BASE_KINDS), "ready": True,
     "filters": []},
    {"id": "bilibili", "name": "哔哩哔哩", "kinds": ["series", "bangumi", "anime", "movie", "variety"], "ready": True,
     "filters": []},
    {"id": "douban", "name": "豆瓣", "kinds": list(BASE_KINDS), "ready": True,
     "filters": ["genre"]},
    {"id": "tmdb", "name": "TMDB", "kinds": list(BASE_KINDS), "ready": True,
     "filters": ["area", "language", "year", "genre"]},
]

_CACHE: dict[str, tuple[float, dict]] = {}
_INFLIGHT: dict[str, dict] = {}
_LOCK = threading.RLock()
CACHE_TTL = 600          # 10 分钟
PAGE_SIZE = 30


def _cache_get(key):
    with _LOCK:
        v = _CACHE.get(key)
        if v and time.time() - v[0] < CACHE_TTL:
            return v[1]
        if v:
            _CACHE.pop(key, None)
    return None


def _cache_put(key, value):
    with _LOCK:
        _CACHE[key] = (time.time(), value)
        if len(_CACHE) > 120:
            for k in sorted(_CACHE, key=lambda x: _CACHE[x][0])[:30]:
                _CACHE.pop(k, None)


def _http_json(url, params=None, headers=None, method="GET", body=None,
               timeout=20):
    h = {"User-Agent": UA, "Accept": "application/json,*/*"}
    if headers:
        h.update(headers)
    kwargs = {"timeout": timeout, "follow_redirects": True,
              "transport": ipv4_transport(), "headers": h}
    with httpx.Client(**kwargs) as c:
        r = c.request(method, url, params=params,
                      content=body if method == "POST" else None)
    if r.status_code >= 400:
        raise ValueError("HTTP %d" % r.status_code)
    try:
        return r.json()
    except Exception:
        raise ValueError("返回不是 JSON")


def _clean(s):
    return re.sub(r"\s+", " ", str(s or "")).strip()


def _item(sid, ext_id, title, poster, update="", year=None, score="",
          url="", kind="", playable=False, overview=""):
    sc = str(score or "").strip()
    if sc in ("0", "0.0", "0.00", "-"):
        sc = ""
    return {
        "id": "%s:%s" % (sid, ext_id or title), "title": _clean(title),
        "poster": str(poster or ""), "update": _clean(update),
        "year": year, "score": sc,
        "url": str(url or ""), "kind": kind, "playable": bool(playable),
        "overview": _clean(overview)[:600],
    }


def _thumb(url, source):
    """把海报转成平台的小尺寸版本，减少首屏流量。"""
    u = str(url or "")
    if not u:
        return ""
    if source == "bilibili" and "@" not in u:
        return u + "@320w_400h_1c.webp"
    if source == "mango":
        return u + ("&" if "?" in u else "?") + "x-oss-process=image/resize,w_320"
    if source == "youku":
        return u
    if source == "migu":
        return u
    if source == "iqiyi" and ".avif" in u and "_260_360" not in u:
        return u.replace(".avif", "_260_360.avif")
    if source == "iqiyi" and ".jpg" in u and "_260_360" not in u:
        return u.replace(".jpg", "_260_360.jpg")
    return u


def _dedup(items):
    seen = set()
    out = []
    for it in items:
        key = it["id"]
        if key in seen:
            continue
        seen.add(key)
        out.append(it)
    return out


def _pick_update(x):
    """从平台列表字段里挑出真正有用的更新文案，丢掉限免/VIP 这类提示。"""
    for key in ("dq_updatestatus", "subTitle", "updateInfo", "episode_updated"):
        v = str(x.get(key) or "").strip()
        if not v:
            continue
        if any(bad in v for bad in ("限免", "VIP", "独播", "会员", "预告", "花絮")):
            continue
        if "集全" in v or "全" == v[:1]:
            return v
        if "更新" in v or "集" in v or "话" in v:
            return v
    return ""


# ---------- 爱奇艺 ----------
# 片库页 iqiyi.com/list/{tv,movie,variety,dongman}.html 抓包得到的 channel_id
_IQIYI_CID = {"series": "2", "movie": "1", "variety": "6", "anime": "4"}
_IQIYI_HEADERS = {"Referer": "https://www.iqiyi.com/"}
# 片库筛选值直接是中文标签，提交到 recent_selected_tag（分号分隔）
_IQIYI_KEYS = {
    "series": ["icat", "area", "iyear", "ipay", "irecom"],
    "anime": ["icat", "area", "iyear", "ipay", "istatus", "iver"],
    "movie": ["icat", "area", "iyear", "ipay", "iaward", "irecom"],
    "variety": ["icat", "area", "iyear", "ipay", "istyle", "istar"],
}
_IQIYI_TIME = ["即将上线", "2026", "2025", "2024", "2023", "2022", "2021",
               "2020", "10年代", "00年代", "90年代", "80年代"]
_IQIYI_FILTERS = {
    "series": [
        ("icat", "类型", ["古装", "战争", "谍战", "爱情", "罪案", "悬疑",
                          "家庭", "军旅", "喜剧", "都市", "武侠", "言情",
                          "偶像", "青春", "农村", "穿越", "奇幻", "历史",
                          "年代", "科幻", "生活", "剧情", "励志", "婚姻",
                          "警匪", "犯罪", "推理", "商战", "宫廷", "仙侠",
                          "神话", "动作", "复仇", "惊悚", "其他"]),
        ("area", "地区", ["内地", "中国香港", "中国台湾", "美国", "韩国",
                          "泰国", "日本", "英国", "其他"]),
        ("iyear", "时间", _IQIYI_TIME),
        ("ipay", "资费", ["近期转免", "免费", "限免", "VIP"]),
        ("irecom", "推荐", ["豆瓣高分", "热度破10000", "评论破1000万",
                            "弹幕破1000万"]),
    ],
    "movie": [
        ("icat", "类型", ["喜剧", "动画", "动作", "爱情", "恐怖", "战争",
                          "惊悚", "枪战", "科幻", "犯罪", "悬疑", "奇幻",
                          "剧情", "青春", "冒险", "家庭", "少儿", "警匪",
                          "历史", "武侠", "伦理", "灾难", "传记", "运动",
                          "音乐", "魔幻", "歌舞", "戏曲", "玄幻", "悲剧",
                          "史诗", "西部", "其他"]),
        ("area", "地区", ["内地", "中国香港", "中国台湾", "美国", "韩国",
                          "日本", "欧洲", "印度", "泰国", "丹麦", "英国",
                          "其他"]),
        ("iyear", "时间", ["即将上线", "2026", "2025", "2024", "2023", "2022",
                           "2021", "2020", "10年代", "00年代", "90年代",
                           "80年代", "70年代", "60年代", "50年代", "更早"]),
        ("ipay", "资费", ["近期转免", "免费", "云影院", "VIP"]),
        ("iaward", "奖项", ["奥斯卡", "金像奖", "金鸡奖", "戛纳电影节",
                            "威尼斯电影节", "柏林电影节", "金球奖", "华表奖"]),
        ("irecom", "推荐", ["高分战争片", "冷门佳作", "高票房", "高分喜剧片",
                            "高分悬疑片", "豆瓣高分"]),
    ],
    "variety": [
        ("icat", "类型", ["喜剧", "真人秀", "音乐", "脱口秀", "观察", "访谈",
                          "游戏", "晚会", "曲艺", "竞技", "竞演", "文化",
                          "其他"]),
        ("area", "地区", ["内地", "港台", "海外"]),
        ("iyear", "时间", ["即将上线", "2026", "2025", "2024", "2023", "2022",
                           "2021", "2020", "10年代", "00年代"]),
        ("ipay", "资费", ["近期转免", "免费", "VIP"]),
        ("istyle", "风格", ["搞笑", "烧脑", "合家欢", "治愈", "慢生活"]),
        ("istar", "明星", ["黄子韬", "郑恺", "沈腾", "白鹿", "范丞丞", "李晨",
                           "沙溢", "黄晓明", "陈赫", "邓超", "黄渤", "郭麒麟",
                           "李荣浩", "李诞", "李宇春", "十个勤天", "薛之谦",
                           "宁静", "万妮达", "大张伟"]),
    ],
    "anime": [
        ("icat", "类型", ["玄幻", "奇幻", "武侠", "恋爱", "搞笑", "冒险",
                          "热血", "治愈", "科幻", "推理", "竞技", "励志",
                          "机战", "偶像", "其他"]),
        ("area", "地区", ["内地", "日本", "欧美", "其他"]),
        ("iyear", "时间", ["即将上线", "2026", "2025", "2024", "2023", "2022",
                           "2021", "2020", "10年代", "00年代", "更早"]),
        ("ipay", "资费", ["近期转免", "免费", "VIP"]),
        ("istatus", "连载", ["连载中", "已完结"]),
        ("iver", "版本", ["动画", "动画电影", "动态漫画"]),
    ],
}


def _iqiyi_filter_schema(kind):
    rows = _IQIYI_FILTERS.get(kind) or _IQIYI_FILTERS["series"]
    return [{"key": key, "label": label,
             "options": [{"label": v, "value": v} for v in opts]}
            for key, label, opts in rows if opts]


_IQIYI_GROUP = {"icat": "类型", "area": "地区", "iyear": "时间",
                "ipay": "付费", "istatus": "连载", "iver": "版本",
                "irecom": "推荐", "iaward": "奖项", "istyle": "风格",
                "istar": "明星"}


def _iqiyi_tag_map(kind):
    """从片库 tag 接口取「中文标签 → (参数名, 参数值)」映射。"""
    cid = _IQIYI_CID.get(kind, "2")
    key = "iqiyi|tags|%s" % cid
    hit = _cache_get(key)
    if hit is not None:
        return hit
    data = _http_json(
        "https://mesh.if.iqiyi.com/portal/lw/videolib/tag",
        params={"channel_id": cid, "tagAdd": "", "selected_tag_name": "",
                "version": "17.113.27034",
                "device": "8f0bfcfc8adc1f8be9e3f4612018f1a0",
                "uid": "", "vip": "0"},
        headers=_IQIYI_HEADERS, timeout=20)
    mapping = {}
    for g in data or []:
        grp = g.get("group")
        for t in g.get("tags") or []:
            text = t.get("text")
            qp = t.get("query_param")
            qv = t.get("query_value")
            if text and qp and qv:
                mapping[(grp, text)] = (qp, qv)
    _cache_put(key, mapping)
    return mapping


def _iqiyi_list(kind, page, sort, filters):
    cid = _IQIYI_CID.get(kind, "2")
    mapping = _iqiyi_tag_map(kind)
    cond = {"mode": "4" if sort == "new" else "11"}
    cat_ids = []
    for key, group in _IQIYI_GROUP.items():
        val = str((filters or {}).get(key) or "").strip()
        if not val:
            continue
        qp, qv = mapping.get((group, val)) or ("", "")
        if not qp:
            continue
        if qp == "three_category_id_v2":
            cat_ids.append(qv)
        else:
            cond[qp] = qv
    if cat_ids:
        cond["three_category_id_v2"] = ",".join(cat_ids)
    params = {
        "uid": "", "passport_id": "", "ret_num": "60", "pcv": "17.113.27034",
        "version": "17.113.27034",
        "device_id": "8f0bfcfc8adc1f8be9e3f4612018f1a0",
        "channel_id": cid, "page_id": page, "session": os.urandom(16).hex(),
        "os": "10.0", "conduit_id": "", "vip": "0", "auth": "",
        "recent_selected_tag": "",
        "ad": "", "adExt": '{"r":"3.1.4-ares6-pure"}',
        "dfp": "a149b6389f6a0b45ee80fef7c563e0561a15a94fe94cbe286e19a80a1ac1d88613",
        "filter": json.dumps(cond, ensure_ascii=False, separators=(",", ":")),
    }
    data = _http_json(
        "https://mesh.if.iqiyi.com/portal/lw/videolib/data",
        params=params, headers=_IQIYI_HEADERS, timeout=25)
    rows = (data or {}).get("data") or []
    if isinstance(rows, dict):
        rows = rows.get("data") or []
    items = []
    for x in rows:
        if not isinstance(x, dict):
            continue
        title = x.get("title") or x.get("display_name")
        if not title:
            continue
        if x.get("is_episode") or re.search(r"第\s*\d+\s*集\s*$", title):
            continue
        items.append(_item(
            "iqiyi", x.get("album_id") or x.get("entity_id") or x.get("tv_id") or title,
            title,
            _thumb(x.get("image_url_1x") or x.get("image_url_2x") or
                   x.get("image_url") or x.get("image_url_normal") or "", "iqiyi"),
            _pick_update({"updateInfo": x.get("dq_updatestatus") or ""}),
            str(x.get("date", {}).get("year") or "") or None
            if isinstance(x.get("date"), dict) else None,
            x.get("sns_score") or "",
            ("https://www.iqiyi.com/a_%s.html" % x.get("album_id"))
            if x.get("album_id") else "",
            kind, overview=x.get("description") or ""))
    items = _dedup(items)
    risk = int((((data or {}).get("extData") or {}).get("dataExtRisk") or {})
               .get("risk_level") or 0)
    if not items and risk >= 2:
        # 只有明确的 risk_level>=2（风控）才回退旧版推荐接口；
        # 筛选结果为空时老老实实返回空，不能拿默认榜单冒充筛选结果。
        return _iqiyi_list_pcw(kind, page, sort, filters)
    ext = (data or {}).get("extension") or {}
    return {"items": items, "has_more": bool((data or {}).get("has_next")),
            "total": int(ext.get("max_result_num") or 0)}


def _iqiyi_list_pcw(kind, page, sort, filters):
    """爱奇艺备用列表接口：mesh 片库接口被风控时使用。

    支持排序、分页和年份筛选；类型/地区等筛选 pcw 旧接口的 ID 体系与片库
    接口不同，暂不映射（忽略后返回对应排序的默认榜单）。
    """
    cid = _IQIYI_CID.get(kind, "2")
    params = {
        "channel_id": cid, "data_type": "1",
        "mode": "4" if sort == "new" else "11",
        "page_id": max(1, int(page or 1)), "ret_num": "60",
    }
    year_filter = str((filters or {}).get("iyear") or "").strip()
    if re.fullmatch(r"(19|20)\d{2}", year_filter):
        params["market_release_date_level"] = year_filter
    data = _http_json("https://pcw-api.iqiyi.com/search/recommend/list",
                      params=params, headers=_IQIYI_HEADERS, timeout=25)
    body = (data or {}).get("data") or {}
    rows = body.get("list") or []
    items = []
    for x in rows:
        if not isinstance(x, dict):
            continue
        title = x.get("name") or x.get("albumName") or x.get("title")
        if not title:
            continue
        poster = (x.get("imageUrl") or x.get("albumImageUrl") or
                  x.get("imageUrl_1x") or "")
        total_eps = int(x.get("videoCount") or 0)
        latest = int(x.get("latestOrder") or 0)
        if kind == "movie":
            update = ""
        elif total_eps and latest:
            update = ("更新至%d集" % latest) if latest < total_eps else ("全%d集" % total_eps)
        elif total_eps:
            update = "全%d集" % total_eps
        else:
            update = ""
        m = re.search(r"(19|20)\d{2}", str(x.get("period") or ""))
        year = m.group(0) if m else None
        aid = x.get("albumId")
        items.append(_item(
            "iqiyi", aid or x.get("tvId") or title, title, _thumb(poster, "iqiyi"),
            update, year, x.get("score") or "",
            ("https://www.iqiyi.com/a_%s.html" % aid) if aid else "",
            kind, overview=x.get("description") or ""))
    items = _dedup(items)
    total = 0
    try:
        total = int(str(body.get("result_num") or "0").replace("+", ""))
    except (TypeError, ValueError):
        total = 0
    return {"items": items, "has_more": bool(body.get("has_next")), "total": total}


# ---------- 芒果TV ----------
_MANGO_CHANNEL = {"series": "2", "movie": "3", "variety": "1", "anime": "50"}
_MANGO_HEADERS = {"Referer": "https://www.mgtv.com/"}


_MANGO_AREA = {"内地": "10", "大陆": "10", "港台": "12", "香港": "12",
               "台湾": "12", "泰国": "193", "日本": "193", "韩国": "193"}

_MANGO_YEARS = [("2026", "2026"), ("2025", "2025"), ("2024", "2024"),
                ("2023", "2023"), ("2022", "2022"), ("2021", "2021"),
                ("2020", "2020"), ("2019", "2019"), ("2018", "2018"),
                ("2017", "2017"), ("2016", "2016"), ("2015", "2015"),
                ("2010-2014", "2014t2010"), ("2000-2009", "2009t2000"),
                ("90年代", "1990s"), ("更早", "1989e")]

# 四分类各自的真实筛选维度（抓自 mgtv.com/lib/{2,3,1,50}）
_MANGO_FILTERS = {
    "series": [
        ("mkind", "类型", [("全部", "a1"), ("爱情", "3094"), ("都市", "3093"),
                          ("青春", "3003"), ("奇幻", "3092"), ("军旅", "3091"),
                          ("武侠", "3090"), ("古装", "148"), ("科幻", "3088"),
                          ("竞技", "3087"), ("传奇", "3086"), ("家庭", "3007"),
                          ("历史", "3085"), ("仙侠", "3084"), ("喜剧", "3005"),
                          ("革命", "3083"), ("悬疑", "3002"), ("民国", "3153"),
                          ("现实", "3082"), ("乡村", "3010"), ("权谋", "3080"),
                          ("商战", "3078"), ("逆袭", "3077"), ("年代剧", "3116"),
                          ("神话", "3076")]),
        ("area", "地区", [("全部", "a1"), ("内地", "10"), ("港台", "12"),
                          ("泰国", "193")]),
        ("year", "年份", [("全部", "all")] + _MANGO_YEARS),
        ("feature", "状态", [("全部", "all"), ("已完结", "0")]),
        ("chargeInfo", "资费", [("全部", "a1"), ("免费", "b1"), ("VIP", "b2")]),
    ],
    "movie": [
        ("mkind", "类型", [("全部", "a1"), ("爱情", "175"), ("喜剧", "176"),
                          ("青春", "39"), ("奇幻", "3027"), ("剧情", "3028"),
                          ("国漫", "3096"), ("科幻", "178"), ("动作", "177"),
                          ("励志", "34"), ("历史", "46"), ("古装", "35"),
                          ("家庭", "36"), ("战争", "44"), ("犯罪", "3097"),
                          ("悬疑", "3029"), ("经典", "3098"), ("冒险", "3099"),
                          ("灾难", "3100")]),
        ("edition", "片种", [("全部", "a1"), ("院线大片", "182"),
                              ("独播影院", "183")]),
        ("area", "地区", [("全部", "a1"), ("内地", "27"),
                          ("中国香港", "3036"), ("欧美", "3073"),
                          ("其他", "other")]),
        ("year", "年份", [("全部", "all")] + _MANGO_YEARS),
        ("chargeInfo", "资费", [("全部", "a1"), ("免费", "b1"), ("VIP", "b2"),
                                 ("VIP用券", "b3"), ("付费点播", "b4")]),
    ],
    "variety": [
        ("mkind", "类型", [("全部", "a1"), ("音乐", "8"), ("推理", "3075"),
                          ("生活", "9"), ("情感", "7"), ("旅游", "170"),
                          ("播客", "3157"), ("文化", "3143"), ("美食", "3011"),
                          ("语言", "3152"), ("亲子", "179"), ("游戏", "3144"),
                          ("演唱会", "4"), ("竞技", "174"), ("表演", "180")]),
        ("chargeInfo", "资费", [("全部", "a1"), ("免费", "b1"), ("VIP", "b2")]),
    ],
    "anime": [
        ("mkind", "类型", [("全部", "a1"), ("恋爱", "84"), ("冒险", "87"),
                          ("魔法", "64"), ("青春", "63"), ("搞笑", "62"),
                          ("玄幻", "3150"), ("武侠", "195"), ("科幻", "90"),
                          ("经典", "71"), ("特摄", "66"), ("悬疑", "3112")]),
        ("area", "地区", [("全部", "a1"), ("内地", "52"), ("欧美", "53"),
                          ("其他", "55")]),
    ],
}


def _mango_filter_schema(kind):
    rows = _MANGO_FILTERS.get(kind) or _MANGO_FILTERS["series"]
    out = []
    for key, label, opts in rows:
        # 前端会自动加「全部」按钮，这里去掉数据里的「全部」
        options = [{"label": n, "value": v} for n, v in opts if n != "全部"]
        if options:
            out.append({"key": key, "label": label, "options": options})
    return out


def _mango_list(kind, page, sort, filters):
    cid = _MANGO_CHANNEL.get(kind, "2")
    # 芒果 sort：c2=最热、c1=最新
    sort_p = "c1" if sort == "new" else "c2"

    def pick(key, default):
        v = str(filters.get(key) or "").strip()
        return v or default

    year = pick("year", "all")
    if year.isdigit() or re.fullmatch(r"\d{4}t\d{4}|\d{4}s|\d{4}e", year):
        pass
    else:
        year = "all"
    area = pick("area", "a1")
    area = _MANGO_AREA.get(area, area)
    data = _http_json(
        "https://pianku.api.mgtv.com/rider/list/pcweb/v3",
        params={"allowedRC": "1", "platform": "pcweb", "channelId": cid,
                "pn": page, "pc": PAGE_SIZE, "hudong": "1",
                "_support": "10000000", "kind": pick("mkind", "a1"),
                "edition": pick("edition", "a1"), "pla": "a1",
                "area": area, "year": year,
                "feature": pick("feature", "all"),
                "chargeInfo": pick("chargeInfo", "a1"),
                "sort": sort_p},
        headers=_MANGO_HEADERS)
    docs = ((data.get("data") or {}).get("hitDocs") or [])
    items = []
    for d in docs:
        title = d.get("title") or d.get("subtitle")
        if not title:
            continue
        items.append(_item(
            "mango", d.get("clipId") or d.get("partId") or d.get("playPartId") or title,
            title,
            _thumb(d.get("img") or d.get("imgUrlH") or "", "mango"),
            _pick_update(d), d.get("year"),
            d.get("zhihuScore") or "", "", kind,
            overview=d.get("story") or ""))
    items = _dedup(items)
    total = int(((data.get("data") or {}).get("total") or 0))
    return {"items": items, "has_more": bool(docs) and len(docs) >= PAGE_SIZE,
            "total": total}


# ---------- 哔哩哔哩 ----------
_BILI_TYPE = {"bangumi": "1", "anime": "4", "movie": "2", "series": "5", "variety": "7"}
_BILI_HEADERS = {"Referer": "https://www.bilibili.com/"}


_BILI_STYLE = [("原创", "10010"), ("漫画改", "10011"), ("小说改", "10012"),
               ("游戏改", "10013"), ("特摄", "10102"), ("布袋戏", "10015"),
               ("热血", "10016"), ("穿越", "10017"), ("奇幻", "10018"),
               ("战斗", "10020"), ("搞笑", "10021"), ("日常", "10022"),
               ("科幻", "10023"), ("萌系", "10024"), ("治愈", "10025"),
               ("校园", "10026"), ("少儿", "10027"), ("泡面", "10028"),
               ("恋爱", "10029"), ("少女", "10030"), ("魔法", "10031"),
               ("冒险", "10032"), ("历史", "10033"), ("架空", "10034"),
               ("机战", "10035"), ("神魔", "10036"), ("声控", "10037"),
               ("运动", "10038"), ("励志", "10039"), ("音乐", "10040"),
               ("推理", "10041"), ("社团", "10042"), ("智斗", "10043"),
               ("催泪", "10044"), ("美食", "10045"), ("偶像", "10046"),
               ("乙女", "10047"), ("职场", "10048")]

_BILI_MOVIE_STYLE = [("短片", "10104"), ("剧情", "10050"), ("喜剧", "10051"),
                     ("爱情", "10052"), ("动作", "10053"), ("恐怖", "10054"),
                     ("科幻", "10023"), ("犯罪", "10055"), ("惊悚", "10056"),
                     ("悬疑", "10057"), ("奇幻", "10018"), ("战争", "10058"),
                     ("动画", "10059"), ("传记", "10060"), ("家庭", "10061"),
                     ("歌舞", "10062"), ("历史", "10033"), ("冒险", "10032"),
                     ("纪实", "10063"), ("灾难", "10064"), ("漫画改", "10011"),
                     ("小说改", "10012")]

_BILI_TV_STYLE = [("剧情", "10050"), ("情感", "10084"), ("搞笑", "10021"),
                  ("悬疑", "10057"), ("都市", "10080"), ("家庭", "10061"),
                  ("古装", "10081"), ("历史", "10033"), ("奇幻", "10018"),
                  ("青春", "10079"), ("战争", "10058"), ("武侠", "10078"),
                  ("励志", "10039"), ("短剧", "10103"), ("科幻", "10023"),
                  ("其他", "10086,10088,10089,10017,10083,10082,10087,10085")]

_BILI_VARIETY_STYLE = [("音乐", "10040"), ("访谈", "10090"), ("脱口秀", "10091"),
                       ("真人秀", "10092"), ("选秀", "10094"), ("美食", "10045"),
                       ("旅游", "10095"), ("晚会", "10098"), ("演唱会", "10096"),
                       ("情感", "10084"), ("喜剧", "10051"), ("亲子", "10097"),
                       ("文化", "10100"), ("职场", "10048"), ("萌宠", "10069"),
                       ("养成", "10099")]

_BILI_ANIME_AREA_OTHER = ",".join(str(i) for i in range(1, 71) if i not in (2, 3))
_BILI_MOVIE_AREA_OTHER = ",".join(str(i) for i in range(1, 71)
                                  if i not in (1, 6, 7, 3, 2, 8, 9, 4, 15, 10, 35, 13))
_BILI_TV_AREA_OTHER = ",".join(str(i) for i in range(1, 71)
                               if i not in (1, 6, 7, 2, 3, 4))

_BILI_ANIME_YEARS = [("2027", "[2027,2028)"), ("2026", "[2026,2027)"),
                     ("2025", "[2025,2026)"), ("2024", "[2024,2025)"),
                     ("2023", "[2023,2024)"), ("2022", "[2022,2023)"),
                     ("2021", "[2021,2022)"), ("2020", "[2020,2021)"),
                     ("2019", "[2019,2020)"), ("2018", "[2018,2019)"),
                     ("2017", "[2017,2018)"), ("2016", "[2016,2017)"),
                     ("2015", "[2015,2016)"), ("2014-2010", "[2010,2015)"),
                     ("2009-2005", "[2005,2010)"), ("2004-2000", "[2000,2005)"),
                     ("90年代", "[1990,2000)"), ("80年代", "[1980,1990)"),
                     ("更早", "[,1980)")]
_BILI_RELEASE_YEARS = [("2026", "[2026-01-01 00:00:00,2027-01-01 00:00:00)"),
                       ("2025", "[2025-01-01 00:00:00,2026-01-01 00:00:00)"),
                       ("2024", "[2024-01-01 00:00:00,2025-01-01 00:00:00)"),
                       ("2023", "[2023-01-01 00:00:00,2024-01-01 00:00:00)"),
                       ("2022", "[2022-01-01 00:00:00,2023-01-01 00:00:00)"),
                       ("2021", "[2021-01-01 00:00:00,2022-01-01 00:00:00)"),
                       ("2020", "[2020-01-01 00:00:00,2021-01-01 00:00:00)"),
                       ("2019", "[2019-01-01 00:00:00,2020-01-01 00:00:00)"),
                       ("2018", "[2018-01-01 00:00:00,2019-01-01 00:00:00)"),
                       ("2017", "[2017-01-01 00:00:00,2018-01-01 00:00:00)"),
                       ("2016", "[2016-01-01 00:00:00,2017-01-01 00:00:00)"),
                       ("2015-2010", "[2010-01-01 00:00:00,2016-01-01 00:00:00)"),
                       ("2009-2005", "[2005-01-01 00:00:00,2010-01-01 00:00:00)"),
                       ("2004-2000", "[2000-01-01 00:00:00,2005-01-01 00:00:00)"),
                       ("90年代", "[1990-01-01 00:00:00,2000-01-01 00:00:00)"),
                       ("80年代", "[1980-01-01 00:00:00,1990-01-01 00:00:00)"),
                       ("更早", "[,1980-01-01 00:00:00)")]

_BILI_GUOCHUANG_STYLE = [("原创", "10010"), ("漫画改", "10011"),
                          ("小说改", "10012"), ("游戏改", "10013"),
                          ("动态漫", "10014"), ("布袋戏", "10015"),
                          ("热血", "10016"), ("奇幻", "10018"),
                          ("玄幻", "10019"), ("战斗", "10020"),
                          ("搞笑", "10021"), ("武侠", "10078"),
                          ("日常", "10022"), ("科幻", "10023"),
                          ("萌系", "10024"), ("治愈", "10025"),
                          ("悬疑", "10057"), ("校园", "10026"),
                          ("少儿", "10027"), ("泡面", "10028"),
                          ("恋爱", "10029"), ("少女", "10030"),
                          ("魔法", "10031"), ("历史", "10033"),
                          ("机战", "10035"), ("神魔", "10036"),
                          ("声控", "10037"), ("运动", "10038"),
                          ("励志", "10039"), ("音乐", "10040"),
                          ("推理", "10041"), ("社团", "10042"),
                          ("智斗", "10043"), ("催泪", "10044"),
                          ("美食", "10045"), ("偶像", "10046"),
                          ("乙女", "10047"), ("职场", "10048"),
                          ("古风", "10049"), ("漫剧", "50112")]

_BILI_FILTERS = {
    "bangumi": [
        ("season_version", "类型", [("全部", "-1"), ("正片", "1"),
                                     ("电影", "2"), ("其他", "3")]),
        ("area", "地区", [("全部", "-1"), ("日本", "2"), ("美国", "3"),
                          ("其他", _BILI_ANIME_AREA_OTHER)]),
        ("year", "年份", [("全部", "-1")] + _BILI_ANIME_YEARS),
        ("is_finish", "状态", [("全部", "-1"), ("完结", "1"), ("连载", "0")]),
        ("copyright", "版权", [("全部", "-1"), ("独家", "3"),
                                ("其他", "1,2,4")]),
        ("style_id", "风格", [("全部", "-1")] + _BILI_STYLE),
        ("spoken_language_type", "配音", [("全部", "-1"), ("原声", "1"),
                                           ("中文配音", "2")]),
    ],
    "anime": [
        ("season_version", "类型", [("全部", "-1"), ("正片", "1"),
                                     ("电影", "2"), ("其他", "3")]),
        ("is_finish", "状态", [("全部", "-1"), ("完结", "1"), ("连载", "0")]),
        ("copyright", "版权", [("全部", "-1"), ("独家", "3"),
                                ("其他", "1,2,4")]),
        ("season_status", "付费", [("全部", "-1"), ("免费", "1"),
                                    ("付费", "2,6"), ("大会员", "4,6")]),
        ("year", "年份", [("全部", "-1")] + _BILI_ANIME_YEARS),
        ("style_id", "风格", [("全部", "-1")] + _BILI_GUOCHUANG_STYLE),
    ],
    "movie": [
        ("area", "地区", [("全部", "-1"), ("中国大陆", "1"),
                          ("中国港台", "6,7"), ("美国", "3"), ("日本", "2"),
                          ("韩国", "8"), ("法国", "9"), ("英国", "4"),
                          ("德国", "15"), ("泰国", "10"), ("意大利", "35"),
                          ("西班牙", "13"), ("其他", _BILI_MOVIE_AREA_OTHER)]),
        ("style_id", "风格", [("全部", "-1")] + _BILI_MOVIE_STYLE),
        ("release_date", "年份", [("全部", "-1")] + _BILI_RELEASE_YEARS),
        ("season_status", "付费", [("全部", "-1"), ("免费", "1"),
                                    ("付费", "2,6"), ("大会员", "4,6")]),
    ],
    "series": [
        ("area", "地区", [("全部", "-1"), ("中国", "1,6,7"), ("日本", "2"),
                          ("美国", "3"), ("英国", "4"),
                          ("其他", _BILI_TV_AREA_OTHER)]),
        ("style_id", "风格", [("全部", "-1")] + _BILI_TV_STYLE),
        ("release_date", "年份", [("全部", "-1")] + _BILI_RELEASE_YEARS),
        ("season_status", "付费", [("全部", "-1"), ("免费", "1"),
                                    ("大会员", "4,6")]),
    ],
    "variety": [
        ("season_status", "付费", [("全部", "-1"), ("免费", "1"),
                                    ("大会员", "4,6")]),
        ("style_id", "风格", [("全部", "-1")] + _BILI_VARIETY_STYLE),
    ],
}


def _bili_filter_schema(kind):
    rows = _BILI_FILTERS.get(kind) or _BILI_FILTERS["anime"]
    out = []
    for key, label, opts in rows:
        options = [{"label": n, "value": v} for n, v in opts if n != "全部"]
        if options:
            out.append({"key": key, "label": label, "options": options})
    return out


def _bili_list(kind, page, sort, filters):
    stype = _BILI_TYPE.get(kind, "1")
    # 番剧/国创统一按追番人数：官网「更新时间」排序会混入大量少儿动画
    if kind in ("bangumi", "anime"):
        order = "3"
    else:
        order = "0" if sort == "new" else "2"
    params = {"st": stype, "season_type": stype, "order": order,
              "page": page, "pagesize": PAGE_SIZE, "type": "1", "sort": "0",
              "style_id": "-1", "season_version": "-1",
              "spoken_language_type": "-1", "area": "-1", "is_finish": "-1",
              "copyright": "-1", "season_status": "-1",
              "season_month": "-1", "year": "-1"}
    allowed = {row[0] for row in
               (_BILI_FILTERS.get(kind) or _BILI_FILTERS["anime"])}
    for k, v in (filters or {}).items():
        ks = str(k or "").strip()
        vs = str(v or "").strip()
        # 只接受本来源自己声明的筛选字段，禁止覆盖 page/pagesize/st 等分页参数
        if vs and vs != "-1" and ks in allowed:
            params[ks] = vs
    data = _http_json(
        "https://api.bilibili.com/pgc/season/index/result",
        params=params, headers=_BILI_HEADERS)
    d = data.get("data") or {}
    items = []
    for x in (d.get("list") or []):
        title = x.get("title")
        if not title:
            continue
        idx = str(x.get("index_show") or "")
        if not re.search(r"(全\s*\d+|更新至|连载|完结|已完结)", idx):
            idx = ""
        items.append(_item(
            "bilibili", x.get("season_id") or title,
            title, _thumb(x.get("cover") or "", "bilibili"),
            _pick_update(x) or idx,
            None, x.get("order") or "", x.get("link") or "", kind,
            overview=x.get("evaluate") or ""))
    items = _dedup(items)
    return {"items": items, "has_more": bool(d.get("has_next")),
            "total": int(d.get("total") or 0)}


# ---------- TMDB ----------
_TMDB_GENRES = {
    "movie": [(28, "动作"), (12, "冒险"), (16, "动画"), (35, "喜剧"),
              (80, "犯罪"), (99, "纪录"), (18, "剧情"), (10751, "家庭"),
              (14, "奇幻"), (36, "历史"), (27, "恐怖"), (10402, "音乐"),
              (9648, "悬疑"), (10749, "爱情"), (878, "科幻"),
              (10770, "电视电影"), (53, "惊悚"), (10752, "战争"),
              (37, "西部")],
    "series": [(10759, "动作冒险"), (16, "动画"), (35, "喜剧"),
               (80, "犯罪"), (99, "纪录"), (18, "剧情"), (10751, "家庭"),
               (10762, "儿童"), (9648, "悬疑"), (10763, "新闻"),
               (10764, "真人秀"), (10765, "科幻奇幻"), (10766, "肥皂剧"),
               (10767, "脱口秀"), (10768, "战争政治")],
    "anime": [(16, "动画"), (10759, "动作冒险"), (35, "喜剧"), (18, "剧情"),
              (14, "奇幻"), (10765, "科幻奇幻")],
    "variety": [(10764, "真人秀"), (10767, "脱口秀"), (10763, "新闻"),
                (10766, "肥皂剧"), (35, "喜剧"), (10751, "家庭")],
}
_TMDB_AREAS = [("中国", "CN"), ("美国", "US"), ("日本", "JP"), ("韩国", "KR"),
               ("英国", "GB"), ("法国", "FR"), ("德国", "DE"),
               ("印度", "IN"), ("泰国", "TH"), ("中国香港", "HK"),
               ("中国台湾", "TW"), ("加拿大", "CA"), ("澳大利亚", "AU"),
               ("西班牙", "ES"), ("意大利", "IT")]
_TMDB_LANGS = [("中文", "zh"), ("英语", "en"), ("日语", "ja"), ("韩语", "ko"),
               ("法语", "fr"), ("德语", "de"), ("西班牙语", "es"),
               ("意大利语", "it"), ("俄语", "ru"), ("泰语", "th"),
               ("印地语", "hi")]
_TMDB_RATES = [("9分以上", "9"), ("8分以上", "8"), ("7分以上", "7")]


def _tmdb_filter_schema(kind):
    return [
        {"key": "genres", "label": "类型",
         "options": [{"label": n, "value": str(g)}
                     for g, n in (_TMDB_GENRES.get(kind) or
                                  _TMDB_GENRES["movie"])]},
        {"key": "area", "label": "地区",
         "options": [{"label": n, "value": v} for n, v in _TMDB_AREAS]},
        {"key": "language", "label": "语言",
         "options": [{"label": n, "value": v} for n, v in _TMDB_LANGS]},
        {"key": "year", "label": "年份",
         "options": [{"label": str(y), "value": str(y)}
                     for y in range(2026, 1999, -1)]},
        {"key": "rating", "label": "评分",
         "options": [{"label": n, "value": v} for n, v in _TMDB_RATES]},
    ]


def _tmdb_list(kind, page, sort, filters):
    from . import tmdb_client as cl
    if not cl.tmdb_ready():
        return {"items": [], "has_more": False, "total": 0,
                "need_tmdb": True}
    f = filters or {}
    media = "movie" if kind == "movie" else "tv"
    params = {"language": "zh-CN", "page": page, "include_adult": "false"}
    if sort == "new":
        params["sort_by"] = ("primary_release_date.desc" if media == "movie"
                             else "first_air_date.desc")
    else:
        params["sort_by"] = "popularity.desc"
    base_g = {"anime": "16", "variety": "10764|10767"}.get(kind, "")
    g = str(f.get("genres") or "").strip()
    if base_g and g:
        params["with_genres"] = "%s,%s" % (base_g, g)
    elif base_g:
        params["with_genres"] = base_g
    elif g:
        params["with_genres"] = g
    if kind == "series":
        _wg = "16,10764,10767,10762,10763"
        # 用户明确选「动画」时不能再排除 16，否则 with/without 互斥恒为空
        if "16" in [x.strip() for x in str(g or "").split(",")]:
            _wg = "10764,10767,10762,10763"
        params["without_genres"] = _wg
    area = str(f.get("area") or "").strip()
    if area:
        params["with_origin_country"] = area
    lang = str(f.get("language") or "").strip()
    if lang:
        params["with_original_language"] = lang
    year = str(f.get("year") or "").strip()
    if year:
        if media == "movie":
            params["primary_release_year"] = year
        else:
            params["first_air_date_year"] = year
    rating = str(f.get("rating") or "").strip()
    if rating:
        params["vote_average.gte"] = rating
        params["vote_count.gte"] = "50"
    data = cl._tmdb_get("/discover/%s" % media, params)
    rows = (data or {}).get("results") or []
    total = int((data or {}).get("total_results") or 0)
    total_pages = int((data or {}).get("total_pages") or 0)
    items = []
    for m in rows:
        c = cl._tmdb_card(media, m, kind)
        if not c:
            continue
        score = m.get("vote_average")
        items.append(_item(
            "tmdb", c.get("tmdb_id") or c["id"], c["title"], c.get("poster") or "",
            "", c.get("year"), ("%.1f" % score) if score else "",
            "", kind, overview=c.get("description") or ""))
    return {"items": _dedup(items), "has_more": page < total_pages,
            "total": total}


# ---------- 腾讯视频（MVL 分类列表） ----------
_TENCENT_PAGE = {"series": "100113", "movie": "100173",
                 "variety": "100109", "anime": "100119"}
_TENCENT_MVL = ("https://pbaccess.video.qq.com/trpc.multi_vector_layout."
                "mvl_controller.MVLPageHTTPService/getMVLPage")
_TENCENT_AREA = {"大陆": "1", "中国大陆": "1", "内地": "1", "香港": "1",
                 "台湾": "1", "日本": "2", "欧美": "3", "美国": "3",
                 "英国": "3", "韩国": "4", "泰国": "4", "其它": "4"}
_TENCENT_CTX_PAGE: dict = {}
_TENCENT_SIG: dict = {}
_TENCENT_ENDED = set()


def _tencent_mvl_fetch(pid, ctx=None, filter_params=""):
    body = {"page_params": {"channel_id": pid, "filter_params": filter_params,
                            "page_id": "channel_list", "page_type": "operation"}}
    if ctx:
        body["page_context"] = ctx
    return _http_json(
        _TENCENT_MVL, params={"vversion_platform": "2"},
        headers={"Content-Type": "application/json", "Origin": "https://v.qq.com",
                 "Referer": "https://v.qq.com/"},
        method="POST", body=json.dumps(body), timeout=25)


def _tencent_nodes(data):
    out = []
    seen = set()

    def walk(o):
        if isinstance(o, dict):
            cid = o.get("cid")
            title = o.get("title") or o.get("title_pc")
            if cid and title and cid not in seen:
                seen.add(cid)
                out.append(o)
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)

    walk(data)
    return out


def _tencent_label(node):
    t = str(node.get("timelong") or "").strip()
    if t and any(x in t for x in ("更新", "集", "话", "全")):
        return t
    return ""


def _tencent_score(node):
    for key in ("third_title", "second_title"):
        m = re.search(r"评分\s*([0-9.]+)", str(node.get(key) or ""))
        if m:
            return m.group(1)
    labels = node.get("chnlist_search_label") or []
    if not isinstance(labels, list):
        labels = []
    for l in labels:
        if not isinstance(l, dict):
            continue
        m = re.search(r"评分\s*([0-9.]+)", str(l.get("label") or ""))
        if m:
            return m.group(1)
    return ""


def _tencent_getpage(pid):
    body = {"page_params": {"page_type": "channel", "page_id": pid,
                            "scene": "channel", "new_mark_label_enabled": "1"},
            "page_bypass_params": {"params": {
                "platform_id": "2", "caller_id": "3000010",
                "data_mode": "default", "user_mode": "default",
                "specified_strategy": "", "page_type": "channel",
                "page_id": pid, "scene": "channel",
                "new_mark_label_enabled": "1"},
                "scene": "channel", "app_version": "", "abtest_bypass_id": ""},
            "page_context": None}
    return _http_json(
        "https://pbaccess.video.qq.com/trpc.vector_layout.page_view.PageService/getPage",
        params={"video_appid": "3000010", "vversion_platform": "2"},
        headers={"Content-Type": "application/json", "Origin": "https://v.qq.com",
                 "Referer": "https://v.qq.com/"},
        method="POST", body=json.dumps(body), timeout=25)


def _tencent_filter_schema(kind):
    pid = _TENCENT_PAGE.get(kind, "100113")
    key = "tencent|%s" % pid
    hit = _cache_get(key)
    if hit is not None:
        return hit
    try:
        data = _tencent_mvl_fetch(pid)
    except Exception:
        return []
    groups = {}
    order = []

    def walk(o):
        if isinstance(o, dict):
            p = o.get("params") or {}
            if o.get("type") == "searchlist_filter_card" and p.get("index_name"):
                name = p["index_name"]
                if name not in groups:
                    groups[name] = {"key": p.get("filter_key") or "",
                                    "label": name, "options": []}
                    order.append(name)
                val = p.get("option_value")
                lab = p.get("option_name")
                if lab and val is not None:
                    groups[name]["options"].append({"label": lab, "value": val})
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)

    walk((data or {}).get("data") or data)
    out = []
    for name in order:
        if name == "排序":
            continue          # 排序用全局「最热/最新」按钮
        g = groups[name]
        seen = set()
        opts = []
        for o in g["options"]:
            if o["value"] in seen:
                continue
            seen.add(o["value"])
            opts.append(o)
        if len(opts) > 1:
            out.append({"key": g["key"], "label": name, "options": opts})
    _cache_put(key, out)
    return out


def _tencent_list(kind, page, sort, filters):
    pid = _TENCENT_PAGE.get(kind, "100113")
    parts = ["sort=%s" % ("23" if sort == "new" else "75")]
    for k, v in (filters or {}).items():
        ks = str(k)
        if ks in ("area", "year", "year_gte", "year_lte", "language", "genre"):
            continue
        if not re.fullmatch(r"[a-z_]{2,24}", ks):
            continue
        vs = str(v or "").strip()
        if vs and vs != "-1":
            parts.append("%s=%s" % (ks, vs))
    fp = "&".join(parts)
    ck = (pid, fp)
    if page == 1:
        _TENCENT_ENDED.discard(ck)
        if len(_TENCENT_ENDED) > 300:
            _TENCENT_ENDED.clear()
        if len(_TENCENT_CTX_PAGE) > 2000:
            _TENCENT_CTX_PAGE.clear()
    if ck in _TENCENT_ENDED:
        return {"items": [], "has_more": False, "total": 0}

    def _build_ctx_chain():
        for p in range(1, page):
            d0 = _tencent_mvl_fetch(pid, _TENCENT_CTX_PAGE.get((ck, p - 1)), fp)
            _TENCENT_CTX_PAGE[(ck, p)] = ((d0.get("data") or {}).get("page_context"))
        return _TENCENT_CTX_PAGE.get((ck, page - 1))

    def _items_of(dd):
        out = []
        for n in _tencent_nodes(dd):
            title = str(n.get("title") or n.get("title_pc") or "").strip()
            if not title:
                continue
            out.append(_item(
                "tencent", n.get("cid"), title,
                n.get("new_pic_vt") or n.get("new_pic_hz") or "",
                _tencent_label(n), n.get("year"), _tencent_score(n),
                "", kind, overview=n.get("second_title") or ""))
        return _dedup(out)

    ctx = _TENCENT_CTX_PAGE.get((ck, page - 1)) if page > 1 else None
    if page > 1 and ctx is None:
        ctx = _build_ctx_chain()
    data = _tencent_mvl_fetch(pid, ctx, fp)
    d = data.get("data") or {}
    _TENCENT_CTX_PAGE[(ck, page)] = d.get("page_context")
    items = _items_of(d)
    if not items and page > 1:
        # page_context 是一次性的：重复请求同一页会返回空。重建上下文重试一次，
        # 仍为空才认定到底，避免「加载更多」永久失效。
        _TENCENT_CTX_PAGE.pop((ck, page - 1), None)
        ctx = _build_ctx_chain()
        data = _tencent_mvl_fetch(pid, ctx, fp)
        d = data.get("data") or {}
        _TENCENT_CTX_PAGE[(ck, page)] = d.get("page_context")
        items = _items_of(d)
    if not items:
        # 空页说明这个筛选组合已经到底；记住它，避免反复消耗一次性 page_context
        _TENCENT_ENDED.add(ck)
        return {"items": [], "has_more": False, "total": 0}
    sig = tuple(x["id"] for x in items[:6])
    if page > 1 and items and _TENCENT_SIG.get(ck) == sig:
        _TENCENT_ENDED.add(ck)
        return {"items": [], "has_more": False, "total": 0}
    _TENCENT_SIG[ck] = sig
    return {"items": items, "has_more": bool(d.get("has_next_page")),
            "total": 0}


# ---------- 豆瓣 ----------
_DOUBAN_TAG = {"series": "电视剧", "movie": "电影", "variety": "综艺",
               "anime": "动画"}
_DOUBAN_HEADERS = {"Referer": "https://movie.douban.com/"}
_DOUBAN_GENRES = {
    "movie": ["剧情", "喜剧", "动作", "爱情", "科幻", "动画", "悬疑", "惊悚",
              "恐怖", "犯罪", "同性", "音乐", "歌舞", "传记", "历史", "战争",
              "西部", "奇幻", "冒险", "灾难", "武侠", "情色", "纪录片", "短片"],
    "series": ["剧情", "喜剧", "动作", "爱情", "科幻", "动画", "悬疑", "惊悚",
               "恐怖", "犯罪", "同性", "音乐", "歌舞", "传记", "历史", "战争",
               "奇幻", "冒险", "古装", "武侠", "家庭", "儿童", "纪录片", "真人秀"],
    "variety": ["真人秀", "脱口秀", "喜剧", "访谈", "音乐", "歌舞", "旅行",
                "美食", "游戏", "亲子", "生活", "文化"],
    "anime": ["剧情", "喜剧", "动作", "爱情", "科幻", "动画", "悬疑", "奇幻",
              "冒险", "儿童", "历史", "音乐"],
}
_DOUBAN_REGIONS = ["中国大陆", "中国香港", "中国台湾", "美国", "日本", "韩国",
                   "英国", "法国", "德国", "意大利", "西班牙", "印度", "泰国",
                   "俄罗斯", "加拿大", "澳大利亚", "爱尔兰", "瑞典", "巴西",
                   "丹麦"]
_DOUBAN_YEARS = ([("2026", "2026,2026")] +
                 [("%d" % y, "%d,%d" % (y, y)) for y in range(2025, 1999, -1)] +
                 [("90年代", "1990,1999"), ("80年代", "1980,1989"),
                  ("更早", "0,1979")])
_DOUBAN_RATES = [("全部", ""), ("9分以上", "9,10"), ("8分以上", "8,10"),
                 ("7分以上", "7,10")]


def _douban_filter_schema(kind):
    return [
        {"key": "genres", "label": "类型",
         "options": [{"label": g, "value": g}
                     for g in (_DOUBAN_GENRES.get(kind) or
                               _DOUBAN_GENRES["movie"])]},
        {"key": "countries", "label": "地区",
         "options": [{"label": r, "value": r} for r in _DOUBAN_REGIONS]},
        {"key": "year_range", "label": "年代",
         "options": [{"label": n, "value": v} for n, v in _DOUBAN_YEARS]},
        {"key": "rate", "label": "评分",
         "options": [{"label": n, "value": v} for n, v in _DOUBAN_RATES
                     if v]},
        {"key": "playable", "label": "可播放",
         "options": [{"label": "仅可播放", "value": "1"}]},
    ]


def _douban_list(kind, page, sort, filters):
    tags = _DOUBAN_TAG.get(kind, "电影")
    params = {
        "tags": tags,
        "sort": "R" if sort == "new" else "T",   # T=热度 R=最新 S=评分
        "range": str((filters or {}).get("rate") or "0,10"),
        "start": (page - 1) * 20,
    }
    for key in ("genres", "countries", "year_range"):
        v = str((filters or {}).get(key) or "").strip()
        if v:
            params[key] = v
    if str((filters or {}).get("playable") or "") == "1":
        params["playable"] = "1"
    data = _http_json(
        "https://movie.douban.com/j/new_search_subjects",
        params=params, headers=_DOUBAN_HEADERS, timeout=20)
    if isinstance(data, dict) and (data.get("r") or data.get("msg")):
        msg = str(data.get("msg") or "")
        if "异常请求" in msg or "登录" in msg:
            raise ValueError("豆瓣请求过于频繁，请稍后再试")
    rows = (data or {}).get("data") or []
    items = []
    for x in rows:
        if not isinstance(x, dict):
            continue
        title = x.get("title")
        if not title:
            continue
        items.append(_item(
            "douban", x.get("id"), title,
            _thumb(x.get("cover") or "", "douban"),
            _pick_update({"updateInfo": x.get("episodes_info") or ""}),
            str(x.get("year") or "") or None,
            x.get("rate") or "",
            x.get("url") or ("https://movie.douban.com/subject/%s/" % x.get("id")
                             if x.get("id") else ""),
            kind))
    items = _dedup(items)
    return {"items": items, "has_more": len(rows) >= 20,
            "total": int((data or {}).get("total") or 0)}


# ---------- 咪咕视频 ----------
_MIGU_KIND_HINT = {"series": ("电视剧", "剧", "TV"), "movie": ("电影",),
                   "variety": ("综艺",), "anime": ("动漫", "动画")}


# 咪咕片库（https://www.miguvideo.com/p/library）抓包：
# packId + contDisplayType + mediaShape 三者共同决定分类
_MIGU_CHANNEL = {
    "series": ("1002581,1003861,1003863,1003866,1002601,1004761,1004121,1004641,"
               "1005521,1005261,1015768", "1001", ""),
    "movie": ("1002581,1002601,1003862,1003864,1003866,1004121,1003861,1004761,"
              "1004641", "1000", "全片"),
    "variety": ("1002581,1002601", "1005", "连载"),
    "anime": ("1002581,1003861,1003863,1003866,1002601,1004761,1004121,"
              "1004641", "1007", "连载"),
}
_MIGU_AREA = {"中国香港": "香港地区", "中国台湾": "台湾地区"}

_MIGU_YEARS = {
    "series": ["2025", "2024", "2023", "2022", "2021", "2020", "2019", "2018",
               "2017", "2016", "2015", "2014", "2013", "2012", "2011", "2010",
               "2009", "2008", "2007", "2006", "2005", "2004", "2003", "2002",
               "2001", "2000", "90年代", "80年代"],
    "movie": ["2024", "2023", "2022", "2021", "2020", "2019", "2018", "2017",
              "2016", "2015", "2014", "2013", "2012", "2011", "2010", "2009",
              "2008", "2007", "2006", "2005", "2004", "2003", "更早"],
    "variety": ["2023", "2022", "2021", "2020", "2019", "2018", "2017", "2016",
                "2015", "2014", "2013", "2012"],
    "anime": ["2023", "2022", "2021", "2020", "2019", "2018", "2017", "2016",
              "2015", "2014", "2013", "2012", "更早"],
}

_MIGU_FILTERS = {
    "series": [
        ("mediaType", "类型", ["爱情", "古装", "战争", "悬疑", "青春", "都市",
                               "言情", "玄幻", "警匪", "谍战", "喜剧", "家庭",
                               "军旅", "武侠", "职场", "奇幻", "科幻", "偶像",
                               "历史", "年代", "农村", "剧情", "微短剧"]),
        ("mediaArea", "地区", ["内地", "中国香港", "日本", "美国", "英国",
                               "韩国", "泰国", "中国台湾"]),
        ("mediaYear", "年代", _MIGU_YEARS["series"]),
        ("payType", "付费", [("免费", "1"), ("会员", "2"), ("限免", "4")]),
    ],
    "movie": [
        ("mediaType", "类型", ["动作", "喜剧", "惊悚", "谍战", "悬疑", "犯罪",
                               "战争", "爱情", "历史", "动画", "科幻", "奇幻",
                               "冒险", "灾难", "恐怖", "剧情", "西部", "传记"]),
        ("mediaArea", "地区", ["内地", "中国香港", "中国台湾", "美国", "英国",
                               "日本", "韩国", "泰国", "印度", "德国", "巴西",
                               "埃及", "意大利", "俄罗斯", "捷克", "西班牙",
                               "法国", "澳大利亚", "新加坡", "新西兰", "瑞典",
                               "爱尔兰", "丹麦", "土耳其", "其他"]),
        ("mediaYear", "年代", _MIGU_YEARS["movie"]),
        ("payType", "付费", [("免费", "1"), ("会员", "2"), ("用券", "3"),
                             ("限免", "4"), ("单点付费", "5")]),
    ],
    "variety": [
        ("mediaType", "类型", ["真人秀", "搞笑", "情感", "音乐", "游戏", "晚会",
                               "生活", "职场", "美食", "文化", "旅行", "益智",
                               "亲子"]),
        ("mediaArea", "地区", ["内地"]),
        ("mediaYear", "年代", _MIGU_YEARS["variety"]),
        ("payType", "付费", [("免费", "1"), ("会员", "2")]),
    ],
    "anime": [
        ("mediaType", "类型", ["热血", "奇幻", "青春", "爱情", "搞笑", "悬疑",
                               "竞技"]),
        ("mediaArea", "地区", ["内地", "日本"]),
        ("mediaYear", "年代", _MIGU_YEARS["anime"]),
        ("payType", "付费", [("免费", "1"), ("会员", "2"), ("用券", "3"),
                             ("限免", "4")]),
    ],
}


def _migu_filter_schema(kind):
    rows = _MIGU_FILTERS.get(kind) or _MIGU_FILTERS["series"]
    out = []
    for key, label, opts in rows:
        options = []
        for o in opts:
            if isinstance(o, tuple):
                options.append({"label": o[0], "value": o[1]})
            else:
                options.append({"label": o, "value": o})
        if options:
            out.append({"key": key, "label": label, "options": options})
    return out


def _migu_list(kind, page, sort, filters):
    pack, cdt, shape = _MIGU_CHANNEL.get(kind) or _MIGU_CHANNEL["series"]
    params = {
        "packId": pack, "pageStart": page, "pageNum": 21,
        "contDisplayType": cdt, "mediaShape": shape, "order": "",
        "mediaType": "", "mediaArea": "", "mediaYear": "",
        "rankingType": "1" if sort == "new" else "0",
        "payType": "", "mediaChu": "", "copyrightTerminal": "3",
    }
    for key in ("mediaType", "mediaArea", "mediaYear", "payType"):
        v = str((filters or {}).get(key) or "").strip()
        if not v:
            continue
        if key == "mediaArea":
            v = _MIGU_AREA.get(v, v)
        params[key] = v
    data = _http_json(
        "https://jadeite.migu.cn/search/v3/category",
        params=params,
        headers={"Referer": "https://www.miguvideo.com/"}, timeout=20)
    body = (data or {}).get("body") or {}
    rows = body.get("data") or []
    if isinstance(rows, dict):
        rows = rows.get("data") or []
    items = []
    for x in rows:
        if not isinstance(x, dict):
            continue
        name = x.get("name")
        if not name:
            continue
        pics = x.get("pics") or {}
        items.append(_item(
            "migu", x.get("pID") or name, name,
            _thumb(pics.get("lowResolutionV") or pics.get("highResolutionV") or
                   pics.get("lowResolutionH") or "", "migu"),
            _pick_update({"updateInfo": x.get("updateEP") or ""}),
            (x.get("year") or "").strip() or None,
            (x.get("score") or "").strip(), "", kind,
            overview=x.get("subTitle") or ""))
    items = _dedup(items)
    total = int(body.get("totalCount") or body.get("total") or 0)
    return {"items": items, "has_more": len(rows) >= 21, "total": total}


# ---------- 优酷 ----------
_YOUKU_CAT = {"series": "电视剧", "movie": "电影", "variety": "综艺",
              "anime": "动漫"}
_YOUKU_HEADERS = {"Referer": "https://www.youku.com/"}
_YOUKU_APPKEY = "24679788"
_YOUKU_API = ("https://acs.youku.com/h5/mtop.youku.columbus.home.query/1.0/")
_YOUKU_TOKEN = {"tk": "", "ts": 0.0}
_YOUKU_TLOCK = threading.Lock()

_YOUKU_AREAS = {
    "series": ["中国内地", "中国香港", "中国台湾", "韩国", "美国", "英国",
               "日本", "泰国"],
    "movie": ["中国内地", "中国香港", "中国台湾", "美国", "印度", "英国",
              "法国", "日本", "韩国", "泰国", "欧洲"],
    "variety": [],
    "anime": ["中国内地", "日本", "美国", "中国台湾", "其他"],
}
_YOUKU_TAGS = {
    "series": ["青春", "古装", "爱情", "都市", "喜剧,搞笑", "战争", "军旅",
               "谍战", "偶像", "警匪", "冒险", "穿越", "仙侠", "武侠", "悬疑",
               "罪案", "家庭", "历史", "年代", "农村"],
    "movie": ["喜剧,搞笑", "动作", "怪兽", "战争", "爱情", "悬疑", "武侠",
              "奇幻", "科幻", "冒险", "警匪", "动画", "惊悚", "犯罪", "恐怖",
              "剧情", "历史", "纪录片", "传记", "歌舞", "短片", "运动", "其他"],
    "variety": ["搞笑", "偶像", "舞蹈", "音乐", "情感", "喜剧,搞笑", "体育",
                "游戏", "相声", "婚恋", "时尚", "晚会", "明星访谈", "亲子",
                "生活", "文化", "美食", "旅游", "益智"],
    "anime": ["热血,战斗", "励志", "玄幻", "历史,古风", "动态漫画", "恋爱",
              "青春", "校园", "社团,运动", "科幻", "冒险", "魔法", "日常",
              "治愈", "机战", "推理", "都市", "小说改编", "游戏改编",
              "漫画改编", "特摄", "布袋戏"],
}
_YOUKU_YEARS = ["2026", "2025", "2024", "2023", "2022", "2021", "2020",
                "2019", "2018", "2017", "2016", "2015", "2011-2014", "-2010"]


def _youku_filter_schema(kind):
    groups = []
    areas = _YOUKU_AREAS.get(kind) or []
    if areas:
        groups.append({"key": "main_area", "label": "地区",
                       "options": [{"label": a, "value": a} for a in areas]})
    tags = _YOUKU_TAGS.get(kind) or []
    if tags:
        groups.append({"key": "tags", "label": "题材",
                       "options": [{"label": t.replace(",", "·"), "value": t}
                                   for t in tags]})
    if kind in ("series", "variety"):
        groups.append({"key": "year", "label": "年份",
                       "options": [{"label": y, "value": y}
                                   for y in _YOUKU_YEARS]})
    return groups


def _http_text(url, headers=None, timeout=25):
    h = {"User-Agent": UA, "Accept": "text/html,*/*"}
    if headers:
        h.update(headers)
    with httpx.Client(timeout=timeout, follow_redirects=True,
                      transport=ipv4_transport(), headers=h) as c:
        r = c.get(url)
    if r.status_code >= 400:
        raise ValueError("HTTP %d" % r.status_code)
    return r.text or ""


def _youku_initial(html):
    i = html.find("window.__INITIAL_DATA__")
    if i < 0:
        return {}
    j = html.find("{", i)
    if j < 0:
        return {}
    txt = re.sub(r"(?<=[:,\[])\s*undefined\s*(?=[,}\]])", "null", html[j:])
    try:
        obj, _ = json.JSONDecoder().raw_decode(txt)
        return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}


def _youku_update(it):
    raw = str(it.get("lbTexts") or "")
    part = raw.split("・")[-1] if "・" in raw else raw
    return _pick_update({"updateInfo": part or raw})


def _youku_columbus(page, category, filter_param):
    """调用优酷 columbus 片库接口（mtop 签名）。"""
    system_info = {
        "device": "pcweb", "os": "pcweb", "ver": "1.0.0.0", "userAgent": UA,
        "guid": "1590141704165YXe", "appPackageKey": "com.youku.pcweb",
        "young": 0, "brand": "", "network": "", "ouid": "", "idfa": "",
        "scale": "", "operator": "", "resolution": "",
        "pid": "36370125020498", "appkey": _YOUKU_APPKEY, "childGender": 0,
        "disableUserRec": "0",
    }
    session = {
        "subIndex": 0, "trackInfo": {}, "spmA": "a2hkl", "level": 2,
        "spmC": "drawer2", "spmB": "12701310", "experimentBucketId": 7524,
        "index": 1, "pageId": 8733, "pageName": "page_tnavigate",
        "scene": "search_component_paging", "xPcCaller": "cms_mobile_new",
        "scmB": "manual", "path": "", "scmA": "20140719", "scmC": "51118",
        "tab": "", "experimentId": 2893, "from": "ALL", "id": 303015,
        "category": category,
    }
    params = {
        "gray": "0", "pageNo": page, "utdid": "empty_cna", "debug": 0,
        "bizKey": "kuflix_pc_home", "appPackageKey": "com.youku.pcweb",
        "showNodeList": 1, "reqSubNode": 1, "nodeKey": "ALL",
        "ip": "127.0.0.1",
        "bizContext": json.dumps({"filterParam": filter_param,
                                  "category": category, "optionRefresh": 1},
                                 ensure_ascii=False, separators=(",", ":")),
        "session": json.dumps(session, ensure_ascii=False,
                              separators=(",", ":")),
    }
    data = json.dumps({
        "ms_codes": "2019061000",
        "params": json.dumps(params, ensure_ascii=False, separators=(",", ":")),
        "system_info": json.dumps(system_info, ensure_ascii=False,
                                  separators=(",", ":")),
    }, ensure_ascii=False, separators=(",", ":"))

    base = {"jsv": "2.6.1", "appKey": _YOUKU_APPKEY,
            "api": "mtop.youku.columbus.home.query", "v": "1.0",
            "dataType": "json", "type": "originaljson"}
    with httpx.Client(timeout=25, follow_redirects=True,
                      transport=ipv4_transport(),
                      headers={"User-Agent": UA,
                               "Referer": "https://www.youku.com/"}) as c:
        with _YOUKU_TLOCK:
            tk = _YOUKU_TOKEN["tk"]
            fresh = tk and time.time() - _YOUKU_TOKEN["ts"] < 1200
        if not fresh:
            try:
                c.get(_YOUKU_API, params=dict(base, data="{}"))
            except Exception:
                pass
            tk = (c.cookies.get("_m_h5_tk") or "").split("_")[0]
            with _YOUKU_TLOCK:
                _YOUKU_TOKEN["tk"] = tk
                _YOUKU_TOKEN["ts"] = time.time()
        for _ in range(2):
            t = str(int(time.time() * 1000))
            sign = hashlib.md5(("%s&%s&%s&%s" % (tk, t, _YOUKU_APPKEY, data))
                               .encode()).hexdigest()
            r = c.get(_YOUKU_API, params=dict(base, t=t, sign=sign, data=data))
            try:
                j = r.json()
            except Exception:
                j = {}
            ret = " ".join(j.get("ret") or [])
            if "SUCCESS" in ret:
                return j
            # token 失效：换一个再试
            try:
                c.get(_YOUKU_API, params=dict(base, data="{}"))
            except Exception:
                pass
            tk = (c.cookies.get("_m_h5_tk") or "").split("_")[0]
            with _YOUKU_TLOCK:
                _YOUKU_TOKEN["tk"] = tk
                _YOUKU_TOKEN["ts"] = time.time()
            if not tk:
                break
    return {}


def _youku_badge(tags):
    for t in tags or []:
        s = str((t.get("text") or {}).get("title") or "").strip()
        if not s or "限免" in s or "VIP" in s:
            continue
        if re.search(r"(全\s*\d+\s*[集话期]|更新至|连载|完结)", s):
            return s
    return ""


def _youku_list(kind, page, sort, filters):
    category = _YOUKU_CAT.get(kind, "电视剧")
    parts = ["type:%s" % category]
    f = filters or {}
    year = str(f.get("year") or "").strip()
    area = str(f.get("main_area") or "").strip()
    tags = str(f.get("tags") or "").strip()
    # 优酷排序：7=热度最高、1=最新上线
    parts.append("sort:%s" % ("1" if sort == "new" else "7"))
    if year:
        parts.append("year:%s" % year)
    if area:
        parts.append("main_area:%s" % area)
    if tags:
        parts.append("tags:%s" % tags)
    j = _youku_columbus(page, category, "|".join(parts))
    items = []
    seen = set()

    def walk(o):
        if isinstance(o, list):
            for x in o:
                walk(x)
            return
        if not isinstance(o, dict):
            return
        title = str(o.get("title") or "").strip()
        img = o.get("img")
        if title and img and (o.get("preview") or o.get("desc")) and title not in seen:
            seen.add(title)
            preview = o.get("preview") or {}
            action = o.get("action") or {}
            show_id = str(action.get("value") or "") if action.get("type") == "JUMP_TO_SHOW" else ""
            vid = preview.get("vid") or preview.get("videoId") or show_id or ""
            items.append(_item(
                "youku", show_id or vid or title, title, img,
                _youku_badge(o.get("tags")), None, "", 
                ("https://v.youku.com/video?s=%s" % show_id) if show_id else "",
                kind, overview=o.get("desc") or ""))
        for v in o.values():
            walk(v)

    walk(j)
    items = _dedup(items)
    return {"items": items, "has_more": len(items) >= 30, "total": 0}


def _curl_text(url, headers=None, timeout=25):
    """用系统 curl 取页面：优酷会按 TLS 指纹拦 httpx，curl 可稳定通过。"""
    cmd = ["curl", "-sL", "--max-time", str(timeout), "-A", UA,
           "-H", "Accept-Language: zh-CN,zh;q=0.9"]
    for k, v in (headers or {}).items():
        cmd += ["-H", "%s: %s" % (k, v)]
    cmd.append(url)
    try:
        out = subprocess.run(cmd, capture_output=True, timeout=timeout + 5)
    except Exception:
        return ""
    return out.stdout.decode("utf-8", "ignore")


def _youku_search_detail(show, title, kind):
    """优酷详情页被风控拦截时，用搜索页 SSR 补完整简介（搜索页不需要 cookie）。"""
    import urllib.parse as _up
    q = _up.quote(str(title or ""))
    html = _http_text("https://so.youku.com/search/q_%s" % q,
                      headers=_YOUKU_HEADERS, timeout=25)
    overview = ""
    update = ""
    if html and "x5secdata" not in html:
        idx = html.find("show_%s" % show)
        seg = html[max(0, idx - 4000):idx + 12000] if idx >= 0 else html
        m = re.search(r"简介[：:]\s*(.*?)(?:<a|</div>)", seg, re.S)
        if not m:
            # 局部片段被截断时退回全页，取第一个简介
            m = re.search(r"简介[：:]\s*(.*?)(?:<a|</div>)", html, re.S)
        if m:
            overview = re.sub(r"<[^>]+>", "", m.group(1)).strip()
        for t in re.findall(
                r'<div class="tag_1-ruI[^"]*"><span class="">([^<]+)</span></div>',
                seg):
            if re.search(r"(全\s*\d+\s*集|更新至)", t):
                update = t
                break
    return {"title": title, "update": update, "latest": 0, "total": 0,
            "air_info": "", "overview": overview, "score": "", "episodes": [],
            "url": "https://v.youku.com/video?s=%s" % show}


def _youku_detail(ext, title, kind):
    """优酷详情：解析播放页 window.__INITIAL_DATA__。"""
    show = str(ext or "").strip()
    if not show:
        return {"title": title, "update": "", "latest": 0, "total": 0,
                "air_info": "", "overview": "", "score": "", "episodes": [],
                "url": ""}
    html = _curl_text("https://v.youku.com/video?s=%s" % show,
                      headers={"Referer": "https://www.youku.com/"}, timeout=25)
    data = _youku_initial(html)
    if not (data.get("pageMap") or {}).get("extra"):
        # 详情页被 x5secdata 风控：退回搜索页拿完整简介
        return _youku_search_detail(show, title, kind)
    extra = (data.get("pageMap") or {}).get("extra") or {}
    comps = (data.get("moduleList") or [{}])[0].get("components") or []
    eps = []
    subtitle = ""
    more = ""
    overview = ""
    for c in comps:
        name = str(c.get("typeName") or "")
        if name == "Web播放页选集组件":
            subtitle = str(c.get("subtitle") or "").strip()
            more = str(c.get("moreText") or "").strip()
            for it in c.get("itemList") or []:
                t = str(it.get("title") or "").strip()
                a = it.get("action") or {}
                vid = str(a.get("value") or "") if a.get("type") == "JUMP_TO_VIDEO" else ""
                if t and vid:
                    eps.append({"name": t,
                                "url": "https://v.youku.com/v_show/id_%s.html" % vid})
        elif name == "PC播放页kuflix简介组件" and not overview:
            for it in c.get("itemList") or []:
                desc = str(it.get("desc") or "").strip()
                if len(desc) > 20:
                    overview = desc
                    break
    total = int(extra.get("episodeTotal") or 0)
    latest = int(extra.get("episodeLast") or 0)
    completed = bool(extra.get("completed"))
    if re.search(r"(集全|全\s*\d+\s*集|完结)", more):
        update = more
    elif total and (completed or latest >= total):
        update = "全%d集" % total
    elif latest:
        update = "更新至%d集" % latest
    elif total:
        update = "全%d集" % total
    else:
        update = ""
    return {"title": extra.get("showName") or title, "update": update,
            "latest": latest, "total": total, "air_info": subtitle,
            "overview": overview, "score": "", "episodes": eps,
            "url": "https://v.youku.com/video?s=%s" % show}


# ---------- 统一入口 ----------
_ADAPTERS = {
    "iqiyi": _iqiyi_list,
    "tencent": _tencent_list,
    "youku": _youku_list,
    "mango": _mango_list,
    "migu": _migu_list,
    "bilibili": _bili_list,
    "douban": _douban_list,
    "tmdb": _tmdb_list,
}


# ---------- 详情 ----------
def _strip_title(name, title):
    """去掉分集名前面的剧名，例如「两京十五日第1集」→「第1集」。"""
    n = str(name or "").strip()
    t = str(title or "").strip()
    if t and n.startswith(t):
        rest = n[len(t):].strip(" 　-—_·:：")
        if rest:
            return rest
    return n


def _iqiyi_detail(ext, title, kind, lite=False):
    if not str(ext).isdigit():
        return {"title": title, "update": "", "latest": 0, "total": 0,
                "air_info": "", "overview": "", "episodes": [], "url": ""}
    try:
        data = _http_json(
            "https://pcw-api.iqiyi.com/albums/album/avlistinfo",
            params={"aid": ext, "page": 1, "size": 1 if lite else 80},
            headers={"Referer": "https://www.iqiyi.com/"})
    except Exception:
        data = {}
    d = (data or {}).get("data") if isinstance(data, dict) else {}
    if not isinstance(d, dict):
        d = {}
    eps = []
    for e in (d.get("epsodelist") or []):
        eps.append({"name": _strip_title(e.get("name"), title),
                    "url": e.get("playUrl") or ""})
    latest = int(d.get("latestOrder") or 0)
    total = int(d.get("videoCount") or 0)
    update = ("更新至%d集" % latest) if latest else ""
    if latest and total:
        update += " / 共%d集" % total
    return {"title": title, "update": update, "latest": latest,
            "total": total, "air_info": "", "overview": "",
            "episodes": eps, "url": "https://www.iqiyi.com/a_%s.html" % ext}


def _bili_detail(ext, title, kind):
    data = _http_json("https://api.bilibili.com/pgc/view/web/season",
                      params={"season_id": ext},
                      headers={"Referer": "https://www.bilibili.com/"})
    r = (data or {}).get("result") or {}
    eps = []
    for e in (r.get("episodes") or []):
        eps.append({"name": _clean(e.get("title") or e.get("long_title")),
                    "url": e.get("link") or ""})
    total = int(r.get("total") or r.get("total_episode_count") or 0)
    latest = len(eps)
    update = ("更新至%d话" % latest) if latest else ""
    if total and latest >= total:
        update = "全%d话" % total
    pub = r.get("publish")
    if isinstance(pub, dict):
        air_info = _clean(pub.get("pub_time_show") or pub.get("pub_time") or "")
    else:
        air_info = _clean(pub or "")
    return {"title": r.get("title") or title, "update": update,
            "latest": latest, "total": total,
            "air_info": air_info,
            "overview": _clean(r.get("evaluate") or r.get("subtitle") or ""),
            "episodes": eps,
            "url": "https://www.bilibili.com/bangumi/play/ss%s" % ext}


def _tmdb_detail(ext, title, kind):
    from . import tmdb_client as cl
    media = "movie" if kind == "movie" else "tv"
    d = cl._tmdb_get("/%s/%s" % (media, ext), {"language": "zh-CN"})
    eps = []
    latest = 0
    total = int(d.get("number_of_episodes") or 0)
    if media == "tv":
        last = d.get("last_episode_to_air") or {}
        if last:
            latest = int(last.get("episode_number") or 0)
        air = d.get("next_episode_to_air") or {}
        air_info = ""
        if air.get("air_date"):
            air_info = "下次更新 %s" % air["air_date"]
    else:
        air_info = _clean(d.get("release_date") or "")
    return {"title": d.get("name") or d.get("title") or title,
            "update": ("更新至%d集" % latest) if latest else "",
            "latest": latest, "total": total, "air_info": air_info,
            "overview": _clean(d.get("overview") or ""),
            "episodes": eps, "url": ""}


def _mango_detail(ext, title, kind):
    """芒果详情：解析 mgtv.com/h/{id}.html 的 SSR HTML。"""
    html = _http_text("https://www.mgtv.com/h/%s.html" % ext,
                      headers=_MANGO_HEADERS, timeout=25)
    total = latest = 0
    m = re.search(r"共\s*(\d+)\s*集[，,]\s*更新至\s*(\d+)\s*集", html)
    if m:
        total, latest = int(m.group(1)), int(m.group(2))
    else:
        m = re.search(r'<span class="tag">(?:全|共)\s*(\d+)\s*集[^<]*</span>', html)
        if m:
            total = latest = int(m.group(1))
    if total and latest >= total:
        update = "全%d集" % total
    elif latest and total:
        update = "更新至%d集 / 全%d集" % (latest, total)
    elif latest:
        update = "更新至%d集" % latest
    elif total:
        update = "全%d集" % total
    else:
        update = ""
    overview = ""
    m = re.search(r'<p class="e-txthide2">简介[：:]\s*(.*?)</p>', html, re.S)
    if m:
        overview = re.sub(r"<[^>]+>", "", m.group(1)).strip()
    air = ""
    m = re.search(r'播出[：:]\s*<a[^>]*>(.*?)</a>', html, re.S)
    if m:
        air = re.sub(r"<[^>]+>", "", m.group(1)).strip()
    if air in ("未知", "无", "-"):
        air = ""
    return {"title": title, "update": update, "latest": latest,
            "total": total, "air_info": air, "overview": overview,
            "score": "", "episodes": [],
            "url": "https://www.mgtv.com/h/%s.html" % ext}


def _migu_detail(ext, title, kind):
    """咪咕详情：解析 p/detail/{id} 页面里的 window.__CONTENT_INFO__。"""
    html = _http_text("https://www.miguvideo.com/p/detail/%s" % ext,
                      headers={"Referer": "https://www.miguvideo.com/"},
                      timeout=25)
    i = html.find("window.__CONTENT_INFO__")
    if i < 0:
        return {"title": title, "update": "", "latest": 0, "total": 0,
                "air_info": "", "overview": "", "score": "", "episodes": [],
                "url": ""}
    j = html.find("{", i)
    txt = re.sub(r'(?<=[:,\[])\s*undefined\s*(?=[,}\]])', "null", html[j:])
    try:
        obj, _ = json.JSONDecoder().raw_decode(txt)
    except Exception:
        obj = {}
    data = {}
    node = obj.get(str(ext)) if isinstance(obj, dict) else None
    if isinstance(node, dict):
        data = (((node.get("1") or {}).get("body") or {}).get("data")) or {}
    if not data and isinstance(obj, dict):
        def find_data(o):
            nonlocal data
            if data:
                return
            if isinstance(o, dict):
                b = o.get("body")
                if isinstance(b, dict) and isinstance(b.get("data"), dict) \
                        and b["data"].get("name"):
                    data = b["data"]
                    return
                for v in o.values():
                    find_data(v)
            elif isinstance(o, list):
                for v in o:
                    find_data(v)
        find_data(obj)
    if not data:
        return {"title": title, "update": "", "latest": 0, "total": 0,
                "air_info": "", "overview": "", "score": "", "episodes": [],
                "url": "https://www.miguvideo.com/p/detail/%s" % ext}
    eps_count = int(data.get("epsCount") or 0)
    raw = str(data.get("updateEP") or "").strip()
    m = re.search(r"(\d+)", raw)
    latest = int(m.group(1)) if m else 0
    if eps_count and latest >= eps_count:
        update = "全%d集" % eps_count
    elif latest and eps_count:
        update = "更新至%d集 / 全%d集" % (latest, eps_count)
    elif latest:
        update = "更新至%d集" % latest
    else:
        update = raw
    return {"title": data.get("name") or title, "update": update,
            "latest": latest, "total": eps_count,
            "air_info": str(data.get("stateTime") or "").strip(),
            "overview": str(data.get("detail") or "").strip(),
            "score": str(data.get("score") or "").strip(),
            "episodes": [],
            "url": "https://www.miguvideo.com/p/detail/%s" % ext}


_DETAIL = {
    "iqiyi": _iqiyi_detail,
    "bilibili": _bili_detail,
    "tmdb": _tmdb_detail,
    "mango": _mango_detail,
}


def _douban_detail(ext, title, kind):
    url = "https://movie.douban.com/subject/%s/" % ext
    info = {}
    for path in ("tv", "movie"):
        try:
            info = _http_json(
                "https://m.douban.com/rexxar/api/v2/%s/%s" % (path, ext),
                headers={"Referer": "https://m.douban.com/tv/",
                         "Accept": "application/json",
                         "User-Agent": ("Mozilla/5.0 (iPhone; CPU iPhone OS 16_0 "
                                        "like Mac OS X) AppleWebKit/605.1.15 "
                                        "Mobile/15E148")},
                timeout=15)
            if info and info.get("title"):
                break
        except Exception:
            info = {}
    rating = (info.get("rating") or {}).get("value") if isinstance(info, dict) else 0
    return {
        "title": info.get("title") or title,
        "update": info.get("episodes_info") or "",
        "latest": 0,
        "total": int(info.get("episodes_count") or 0),
        "air_info": "",
        "overview": info.get("intro") or "",
        "score": str(rating) if rating else "",
        "episodes": [],
        "url": url,
    }


_TENCENT_EP_SIZE = 60
_TENCENT_EP_CTX = ("chapter_name=%s&cid=%s&detail_page_type=1&episode_begin=%d"
                   "&episode_end=%d&episode_step=%d&filter_rule_id="
                   "&from_collection_cid_detail_page=false"
                   "&from_collection_vid_detail_page=false&id_type=1"
                   "&is_nocopyright=false&lid=&list_page_context="
                   "&mvl_strategy_id=&need_tab=1&order=&page_num=%d&page_size=%d"
                   "&req_from=web_vsite&req_from_second_type=&req_type=0"
                   "&siteName=&sub_chapter_name=&tab_type=1"
                   "&ui_type=chaoranxu_test&year=")


def _tencent_episode_page(cid, vid, begin, page_num, chapter_name=""):
    size = _TENCENT_EP_SIZE
    import urllib.parse as _up
    cname = _up.quote(str(chapter_name or ""))
    ctx = _TENCENT_EP_CTX % (cname, cid, begin, begin + size - 1, size, page_num, size)
    body = {
        "page_params": {
            "cid": cid, "vid": vid, "page_id": "web_episode_list",
            "page_context": ctx, "page_type": "detail_operation",
            "is_pc_new_detail_page": "0", "is_from_web_flyflow": "1",
            "new_mark_label_enabled": "1",
        },
        "page_bypass_params": {
            "params": {"caller_id": "3000010", "platform_id": "2",
                       "page_type": "detail_operation",
                       "page_id": "web_episode_list",
                       "data_mode": "default", "user_mode": "default",
                       "new_mark_label_enabled": "1"},
            "scene": "operation", "app_version": "", "abtest_bypass_id": "",
        },
        "page_context": {"latestPageContext": ctx},
    }
    return _http_json(
        "https://pbaccess.video.qq.com/trpc.vector_layout.page_view.PageService/getPage",
        params={"video_appid": "3000010", "vversion_platform": "2"},
        headers={"Content-Type": "application/json", "Origin": "https://v.qq.com",
                 "Referer": "https://v.qq.com/"},
        method="POST", body=json.dumps(body), timeout=25)


def _tencent_parse_mod(mod, title, cid, lenient=False):
    eps = []
    if not mod:
        return eps
    ch = mod.get("children_list") or {}
    keys = sorted([k for k in ch.keys() if str(k).isdigit()], key=int)
    for k in keys:
        arr = ch.get(k) or {}
        cs_ = arr.get("cards") or []
        if not cs_:
            continue
        p = cs_[0].get("params") or {}
        t = str(p.get("title") or "").strip()
        pt = str(p.get("play_title") or "").strip()
        if not t and not pt:
            continue
        vid = p.get("vid")
        if not vid:
            continue
        pcid = str(p.get("cid") or "")
        if pcid and pcid != cid:
            continue
        # 说明：title 是数字时用 title（年番原站就是这样显示），否则优先 play_title
        if str(p.get("is_trailer") or "0") == "1":
            continue
        low = (t + " " + pt).lower()
        if "预告" in low or "pv" in low:
            continue
        if not t.isdigit() and not lenient:
            if len(t) > 24 or "《" in t or "》" in t or "定档" in t:
                continue
        name = t or pt
        url = ("https://v.qq.com/x/cover/%s/%s.html" % (cid, vid)) if vid else ""
        eps.append({"name": name, "url": url})
    return eps


def _tencent_chapters(data):
    """返回层级结构：季/合集(list) → 二级小标签(parts: 正片/纯享/特辑…)。

    纯分集区间标签（1-30、31-60）不保留，直接合并展示。
    """
    items = []
    seen = set()

    def walk(o):
        if isinstance(o, dict):
            pid = str(o.get("page_id") or "")
            if ("episode_list" in pid
                    and o.get("page_type") == "detail_operation"
                    and o.get("title")):
                ctx = str(o.get("page_context") or "")
                m = re.search(r"cid(?:%3D|=)([A-Za-z0-9]+)", ctx)
                cid2 = m.group(1) if m else ""
                cm = re.search(r"(?:^|[&?])chapter_name=([^&]*)", ctx)
                cname = cm.group(1) if cm else ""
                if cname:
                    import urllib.parse as _up2
                    cname = _up2.unquote(cname)
                name = str(o.get("title") or "").strip()
                key = (name, cid2, cname)
                if cid2 and key not in seen:
                    seen.add(key)
                    items.append((name, cid2, cname))
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)

    walk(data)

    seasons = []
    for name, cid2, cname in items:
        # 纯分集区间标签（1-30 / 31-60 / 1-30_0）忽略
        if re.match(r"^\d+\s*-\s*\d+", name) or re.match(r"^\d+-\d+_", cname or ""):
            continue
        is_part = bool(cname)
        if is_part and seasons:
            seasons[-1]["parts"].append({"name": name, "chapter": cname})
        else:
            seasons.append({"name": name, "cid": cid2, "chapter": "", "parts": []})
    for s in seasons:
        if not s["parts"]:
            s["parts"] = [{"name": "正片", "chapter": ""}]
    return seasons


def _tencent_all_episodes(cid, title, chapter_name=""):
    eps = []
    seen = set()
    begin = 1
    page_num = 1
    while page_num <= 30:
        try:
            d = _tencent_episode_page(cid, "", begin, page_num, chapter_name)
        except Exception:
            break
        mod = None
        for c in ((d or {}).get("data") or {}).get("CardList") or []:
            if isinstance(c, dict) and c.get("type") == "pc_web_episode_list":
                mod = c
                break
        more = _tencent_parse_mod(mod, title, cid)
        if not more:
            break
        added = 0
        for e in more:
            if e["url"] in seen:
                continue
            seen.add(e["url"])
            eps.append(e)
            added += 1
        if not added:
            break
        begin += _TENCENT_EP_SIZE
        page_num += 1

    def _epnum(e):
        mm = re.search(r"(\d+)", str(e.get("name") or ""))
        return int(mm.group(1)) if mm else 0
    eps = [e for e in eps if _epnum(e) > 0]
    eps.sort(key=_epnum)
    return eps


def _tencent_intro(data):
    """解析腾讯 getPage 首屏 pc_introduction 模块：总集数、更新进度、排播文案、简介、评分。"""
    out = {}
    found = {}

    def walk(v):
        nonlocal found
        if found:
            return
        if isinstance(v, dict):
            if v.get("detail_info") or v.get("episode_all"):
                found = v
                return
            for x in v.values():
                walk(x)
        elif isinstance(v, list):
            for x in v:
                walk(x)

    for c in (data or {}).get("CardList") or []:
        if isinstance(c, dict) and c.get("type") == "pc_introduction":
            walk(c)
            if found:
                break
    if not found:
        return out
    info = str(found.get("detail_info") or "")
    try:
        total = int(found.get("episode_all") or 0)
    except Exception:
        total = 0
    latest = 0
    m = re.search(r"更新至\s*(\d+)", info)
    if m:
        latest = int(m.group(1))
    elif total:
        m2 = re.search(r"全\s*(\d+)", info)
        if m2:
            latest = int(m2.group(1))
    if total:
        out["total"] = total
    if latest:
        out["latest"] = latest
    air = str(found.get("holly_online_time") or found.get("update_notify_desc") or "").strip()
    if air:
        out["air_info"] = air
    ov = re.sub(r"<[^>]+>", "", str(found.get("cover_description") or "")).strip()
    if ov:
        out["overview"] = ov
    try:
        sc = json.loads(str(found.get("score_info") or "{}"))
        score = str(sc.get("video_score") or "").replace("分", "").strip()
        if score:
            out["score"] = score
    except Exception:
        pass
    return out


def _intro_update(info):
    latest = int(info.get("latest") or 0)
    total = int(info.get("total") or 0)
    if total and latest >= total:
        return "全%d集" % total
    if latest and total:
        return "更新至%d集 / 全%d集" % (latest, total)
    if latest:
        return "更新至%d集" % latest
    if total:
        return "全%d集" % total
    return ""


def _tencent_detail(ext, title, kind, chapter="", lite=False):
    cid, _, chname = (chapter or "").partition("|")
    if not cid:
        cid = ext
    chapters = []
    data = {}
    intro = {}
    if not chapter:
        body = {
            "page_params": {
                "new_mark_label_enabled": "1", "cid": cid, "vid": "",
                "req_from": "web_vsite", "is_pc_new_detail_page": "1",
                "is_from_web_flyflow": "1", "lid": "",
            },
            "page_bypass_params": {
                "params": {"caller_id": "3000010", "platform_id": "2"},
                "scene": "desk_detail", "app_version": "", "abtest_bypass_id": "",
            },
            "page_context": {},
        }
        try:
            data = _http_json(
                "https://pbaccess.video.qq.com/trpc.vector_layout.page_view.PageService/getPage",
                params={"video_appid": "3000010", "vversion_platform": "2"},
                headers={"Content-Type": "application/json",
                         "Origin": "https://v.qq.com", "Referer": "https://v.qq.com/"},
                method="POST", body=json.dumps(body), timeout=25)
            chapters = _tencent_chapters((data or {}).get("data") or {})
            intro = _tencent_intro((data or {}).get("data") or {})
        except Exception:
            chapters = []
    if lite and intro:
        return {"title": title, "update": _intro_update(intro),
                "latest": int(intro.get("latest") or 0),
                "total": int(intro.get("total") or 0),
                "air_info": intro.get("air_info") or "",
                "overview": intro.get("overview") or "",
                "score": intro.get("score") or "",
                "episodes": [], "chapters": chapters,
                "chapter": (chapter or cid),
                "url": "https://v.qq.com/x/cover/%s.html" % cid}
    first_mod = None
    try:
        for c in ((data or {}).get("data") or {}).get("CardList") or []:
            if isinstance(c, dict) and c.get("type") == "pc_web_episode_list":
                first_mod = c
                break
    except Exception:
        first_mod = None
    eps = _tencent_parse_mod(first_mod, title, cid, lenient=True)
    seen0 = {e["url"] for e in eps}
    more_eps = _tencent_all_episodes(cid, title, chname)
    if not more_eps and chname:
        more_eps = _tencent_all_episodes(cid, title, "")
    for e in more_eps:
        if e["url"] in seen0:
            continue
        seen0.add(e["url"])
        eps.append(e)
    if not eps:
        try:
            fb = {
                "page_params": {"new_mark_label_enabled": "1", "cid": cid,
                                "vid": "", "req_from": "web_vsite",
                                "is_pc_new_detail_page": "1",
                                "is_from_web_flyflow": "1", "lid": ""},
                "page_bypass_params": {"params": {"caller_id": "3000010",
                                                  "platform_id": "2"},
                                       "scene": "desk_detail",
                                       "app_version": "",
                                       "abtest_bypass_id": ""},
                "page_context": {},
            }
            fd = _http_json(
                "https://pbaccess.video.qq.com/trpc.vector_layout.page_view.PageService/getPage",
                params={"video_appid": "3000010", "vversion_platform": "2"},
                headers={"Content-Type": "application/json",
                         "Origin": "https://v.qq.com", "Referer": "https://v.qq.com/"},
                method="POST", body=json.dumps(fb), timeout=25)
            fmod = None
            for c in ((fd or {}).get("data") or {}).get("CardList") or []:
                if isinstance(c, dict) and c.get("type") == "pc_web_episode_list":
                    fmod = c
                    break
            eps = _tencent_parse_mod(fmod, title, cid, lenient=True)
        except Exception:
            eps = []
    # 集数型章节（名称大多是数字）过滤掉混入的特别篇，并按名称去重
    nums = [e for e in eps if str(e.get("name") or "").isdigit()]
    specials = [e for e in eps
                if re.search(r"(?i)特别|番外|花絮|\bSP\b|OVA", str(e.get("name") or ""))]
    if eps and len(nums) >= len(eps) * 0.9:
        eps = nums + specials
    uniq = []
    seen_name = set()
    for e in eps:
        if e["name"] in seen_name:
            continue
        seen_name.add(e["name"])
        uniq.append(e)
    eps = uniq

    def _epnum2(e):
        mm = re.search(r"(\d+)", str(e.get("name") or ""))
        return int(mm.group(1)) if mm else 0
    eps.sort(key=_epnum2)
    eps_total = len(eps)
    total = int(intro.get("total") or eps_total)
    latest = int(intro.get("latest") or eps_total)
    return {"title": title,
            "update": _intro_update({"latest": latest, "total": total}) or
                      (("共%d集" % total) if total else ""),
            "latest": latest, "total": total,
            "air_info": intro.get("air_info") or "",
            "overview": intro.get("overview") or "",
            "score": intro.get("score") or "",
            "episodes": eps,
            "chapters": chapters,
            "chapter": (chapter or cid),
            "url": "https://v.qq.com/x/cover/%s.html" % cid}


def _plain_detail(ext, title, kind):
    """腾讯/咪咕/优酷：详情接口暂未接入，用列表信息兜底。"""
    return {"title": title, "update": "", "latest": 0, "total": 0,
            "air_info": "", "overview": "", "score": "", "episodes": [], "url": ""}


_DETAIL["douban"] = _douban_detail
_DETAIL["tencent"] = _tencent_detail
_DETAIL["youku"] = _youku_detail
_DETAIL["migu"] = _migu_detail


def detail(source, item_id, title="", kind="", lite=False, chapter=""):
    sid = str(source or "")
    fn = _DETAIL.get(sid)
    if not fn:
        raise ValueError("该来源暂不支持详情")
    dkey = "detail|%s|%s|%s|%s|%s|%s" % (
        sid, item_id, title or "", kind or "", 1 if lite else 0, chapter or "")
    hit = _cache_get(dkey)
    if hit is not None:
        return hit
    ext = item_id.split(":", 1)[1] if ":" in item_id else item_id
    try:
        if sid == "iqiyi":
            res = fn(ext, title, kind, lite)
        elif sid == "tencent":
            res = fn(ext, title, kind, chapter, lite)
        else:
            res = fn(ext, title, kind)
    except Exception as e:
        return {"ok": False, "source": sid, "id": item_id,
                "message": ("读取详情失败：%s" % str(e)[:100])}
    out = {"ok": True, "source": sid, "id": item_id,
           "title": res.get("title") or title,
           "update": res.get("update") or "",
           "latest": res.get("latest") or 0,
           "total": res.get("total") or 0,
           "air_info": res.get("air_info") or "",
           "overview": res.get("overview") or "",
           "score": res.get("score") or "",
           "episodes": res.get("episodes") or [],
           "chapters": res.get("chapters") or [],
           "chapter": res.get("chapter") or "",
           "url": res.get("url") or ""}
    _cache_put(dkey, out)
    return out


def filters_schema(source, kind="series"):
    sid = str(source or "")
    if sid == "tencent":
        return _tencent_filter_schema(kind)
    if sid == "bilibili":
        return _bili_filter_schema(kind)
    if sid == "mango":
        return _mango_filter_schema(kind)
    if sid == "migu":
        return _migu_filter_schema(kind)
    if sid == "youku":
        return _youku_filter_schema(kind)
    if sid == "iqiyi":
        return _iqiyi_filter_schema(kind)
    if sid == "tmdb":
        return _tmdb_filter_schema(kind)
    if sid == "douban":
        return _douban_filter_schema(kind)
    return []


def source_status():
    return {"ok": True, "sources": SOURCES,
            "kinds": [{"key": k, "label": KIND_CN[k]} for k in KINDS]}


def list_source(source, kind="series", page=1, sort="hot", filters=None):
    sid = str(source or "iqiyi")
    fn = _ADAPTERS.get(sid)
    if not fn:
        raise ValueError("该来源还未接入")
    if kind not in KINDS:
        kind = "series"
    page = max(1, int(page or 1))
    fkey = json.dumps(filters or {}, sort_keys=True, ensure_ascii=False)
    key = "%s|%s|%s|%s|%s" % (sid, kind, page, sort, fkey)
    hit = _cache_get(key)
    if hit is not None:
        return hit

    # 同一页并发只允许一个上游请求：腾讯等来源的 page_context 是一次性的，
    # 两个并发请求用同一上下文时一个会成功、另一个返回空，空结果会把它误判成
    # 「没有更多数据」。后到者直接复用先到者的结果。
    with _LOCK:
        slot = _INFLIGHT.get(key)
        if slot is None:
            slot = {"ev": threading.Event(), "res": None}
            _INFLIGHT[key] = slot
            leader = True
        else:
            leader = False

    def _build(res):
        items = res["items"]
        # 空页一律视为到底：某些来源会返回空 items 但 has_more=true，前端会卡在
        # 「上滑加载更多…」反复请求同一页，这里统一兜底。
        return {"ok": True, "source": sid, "kind": kind, "page": page,
                "page_size": PAGE_SIZE, "items": items,
                "has_more": bool(res["has_more"]) and bool(items),
                "total": res.get("total") or 0}

    if not leader:
        slot["ev"].wait(45)
        if slot["res"] is not None:
            return slot["res"]
        # 先到者异常/超时：自己补一次（仍可能拿到空，但不至于卡住）
        out = _build(fn(kind, page, sort, filters or {}))
        if out["items"]:
            _cache_put(key, out)
        return out

    out = None
    try:
        out = _build(fn(kind, page, sort, filters or {}))
        # 空页不写缓存：避免一次瞬时失败把“没有更多数据”固化 10 分钟
        if out["items"]:
            _cache_put(key, out)
        return out
    finally:
        slot["res"] = out
        with _LOCK:
            _INFLIGHT.pop(key, None)
        slot["ev"].set()


def warmup():
    """启动后后台预热各来源第一页，避免用户首次点击时等待。"""
    def _run():
        time.sleep(5)
        for sid in ("iqiyi", "mango", "bilibili"):
            for kind in KINDS:
                try:
                    list_source(sid, kind, 1, "hot")
                except Exception:
                    pass
                time.sleep(0.3)
    t = threading.Thread(target=_run, daemon=True, name="catalog-warmup")
    t.start()
