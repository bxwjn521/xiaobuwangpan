"""刮削中心：TMDB 搜索 / 详情 / 季集 / 图片下载。

复用 movie_meta 的 API Key、代理与鉴权（v3 Key 或 v4 Token）。
"""
from __future__ import annotations

import copy
import os
import re
import time
import unicodedata

import httpx

from . import movie_meta as _mm
from .tmdb_client import _tmdb_get

IMAGE_BASE = "https://image.tmdb.org/t/p/"
POSTER_SIZE = "w500"
FANART_SIZE = "w1280"
STILL_SIZE = "w300"
PROFILE_SIZE = "w185"


def image_url(path: str, size: str = POSTER_SIZE) -> str:
    p = str(path or "").strip()
    if not p:
        return ""
    if p.startswith("http://") or p.startswith("https://"):
        return p
    return IMAGE_BASE + size + "/" + p.lstrip("/")


def _year(date_str: str) -> str:
    s = str(date_str or "")
    return s[:4] if len(s) >= 4 and s[:4].isdigit() else ""


def _names(items, key="name") -> list:
    return [str(x.get(key) or "").strip() for x in (items or [])
            if str(x.get(key) or "").strip()]


def _norm_title(text) -> str:
    s = unicodedata.normalize("NFKC", str(text or "")).lower()
    return re.sub(r"[\s\W_]+", "", s, flags=re.UNICODE)


def _is_sequel_tail(rest: str) -> bool:
    """搜索词后面的剩余部分是否是续集编号（2 / 二 / 第二部 / II / Part 2）。"""
    r = str(rest or "").strip()
    if not r:
        return False
    if re.fullmatch(r"\d{1,3}", r):
        return True
    if re.fullmatch(r"[一二三四五六七八九十百]+", r):
        return True
    if re.fullmatch(r"第[一二三四五六七八九十百0-9]+[部季集]", r):
        return True
    if re.fullmatch(r"[ivx]+", r, re.I):
        return True
    if re.fullmatch(r"part\s*\d{1,3}", r, re.I):
        return True
    return False


def _title_rank(title: str, original: str, query: str) -> int:
    """0 完全匹配；1 搜索词+副标题；2 搜索词+续集号；3 包含；4 其他。"""
    q = _norm_title(query)
    if not q:
        return 4
    best = 4
    for name in (title, original):
        n = _norm_title(name)
        if not n:
            continue
        if n == q:
            return 0
        if n.startswith(q):
            rest = n[len(q):]
            best = min(best, 2 if _is_sequel_tail(rest) else 1)
        elif q in n:
            best = min(best, 3)
    return best


def _rank_results(query: str, rows: list) -> list:
    """完全匹配/正片排到续集和模糊结果前，同档保持 TMDB 原顺序。"""
    if not query or len(rows) < 2:
        return rows
    return sorted(rows, key=lambda r: _title_rank(
        r.get("title"), r.get("original_title"), query))


def search(kind: str, query: str, year: str = "") -> list:
    """搜索电影/剧集，返回人工确认用的候选列表。"""
    q = str(query or "").strip()
    if not q:
        raise ValueError("请输入搜索关键词")
    if kind == "tv":
        params = {"query": q, "language": "zh-CN",
                  "include_adult": "false", "page": 1}
        y = str(year or "").strip()
        if y:
            params["first_air_date_year"] = y
        data = _tmdb_get("/search/tv", params)
        rows = data.get("results") or []
        out = []
        for m in rows:
            out.append({
                "id": int(m.get("id") or 0),
                "kind": "tv",
                "title": m.get("name") or m.get("original_name") or "",
                "original_title": m.get("original_name") or "",
                "year": _year(m.get("first_air_date")),
                "poster": image_url(m.get("poster_path"), "w342"),
                "overview": m.get("overview") or "",
                "rating": m.get("vote_average") or 0,
            })
        return _rank_results(q, out)
    params = {"query": q, "language": "zh-CN",
              "include_adult": "false", "page": 1}
    y = str(year or "").strip()
    if y:
        params["year"] = y
    data = _tmdb_get("/search/movie", params)
    rows = data.get("results") or []
    out = []
    for m in rows:
        out.append({
            "id": int(m.get("id") or 0),
            "kind": "movie",
            "title": m.get("title") or m.get("original_title") or "",
            "original_title": m.get("original_title") or "",
            "year": _year(m.get("release_date")),
            "poster": image_url(m.get("poster_path"), "w342"),
            "overview": m.get("overview") or "",
            "rating": m.get("vote_average") or 0,
        })
    return _rank_results(q, out)


def search_by_id(kind: str, tmdb_id: int) -> list:
    """按 TMDB 编号直查单条结果，供手动填写编号搜索。"""
    tid = int(tmdb_id or 0)
    if not tid:
        raise ValueError("请输入 TMDB 编号")
    k = "tv" if str(kind or "").lower() == "tv" else "movie"
    m = _tmdb_get(
        "/%s/%d" % (k, tid),
        {"language": "zh-CN"},
        not_found="TMDB 编号 %d 不存在" % tid,
    )
    name_key = "name" if k == "tv" else "title"
    orig_key = "original_name" if k == "tv" else "original_title"
    date_key = "first_air_date" if k == "tv" else "release_date"
    return [{
        "id": int(m.get("id") or tid),
        "kind": k,
        "title": m.get(name_key) or m.get(orig_key) or "",
        "original_title": m.get(orig_key) or "",
        "year": _year(m.get(date_key)),
        "poster": image_url(m.get("poster_path"), "w342"),
        "overview": m.get("overview") or "",
        "rating": m.get("vote_average") or 0,
    }]


def item_detail(kind: str, tmdb_id: int) -> dict:
    """按 TMDB ID 取单条详情（主演/简介/评分/类型/时长）。"""
    tid = int(tmdb_id or 0)
    if not tid:
        raise ValueError("缺少 TMDB ID")
    k = "tv" if str(kind or "").lower() == "tv" else "movie"
    meta = tv_meta(tid) if k == "tv" else movie_meta(tid)
    return {
        "id": tid,
        "kind": k,
        "title": meta.get("title") or "",
        "original_title": meta.get("original_title") or "",
        "year": str(meta.get("year") or ""),
        "poster": image_url(meta.get("poster_path"), "w342"),
        "fanart": image_url(meta.get("fanart_path"), "w780"),
        "overview": meta.get("plot") or "",
        "tagline": meta.get("tagline") or "",
        "rating": meta.get("rating") or 0,
        "votes": meta.get("votes") or 0,
        "genres": meta.get("genres") or [],
        "runtime": meta.get("runtime") or 0,
        "premiered": meta.get("premiered") or "",
        "directors": meta.get("directors") or [],
        "writers": meta.get("writers") or [],
        "actors": [a.get("name") for a in (meta.get("actors") or [])
                   if a.get("name")][:6],
        "seasons": meta.get("seasons") or [] if k == "tv" else [],
    }


def search_detailed(kind: str, query: str, year: str = "",
                    limit: int = 5) -> list:
    """搜索并补齐前 N 条详情（主演/简介/评分/类型）。"""
    from concurrent.futures import ThreadPoolExecutor
    rows = search(kind, query, year)[:max(1, min(int(limit or 5), 10))]

    def enrich(r):
        r = dict(r)
        try:
            meta = movie_meta(r["id"]) if r.get("kind") == "movie" else tv_meta(r["id"])
            r["title"] = meta.get("title") or r.get("title")
            r["year"] = str(meta.get("year") or r.get("year") or "")
            r["poster"] = image_url(meta.get("poster_path"), "w342") or r.get("poster")
            r["overview"] = meta.get("plot") or r.get("overview") or ""
            r["rating"] = meta.get("rating") or r.get("rating") or 0
            r["genres"] = meta.get("genres") or []
            r["runtime"] = meta.get("runtime") or 0
            r["premiered"] = meta.get("premiered") or ""
            r["actors"] = [a.get("name") for a in (meta.get("actors") or [])
                           if a.get("name")][:6]
        except Exception:
            r.setdefault("actors", [])
        return r

    with ThreadPoolExecutor(max_workers=3) as pool:
        return list(pool.map(enrich, rows))


def _actors(credits: dict) -> list:
    out = []
    for a in (credits or {}).get("cast") or []:
        name = str(a.get("name") or "").strip()
        if not name:
            continue
        out.append({
            "name": name,
            "role": str(a.get("character") or "").strip(),
            "tmdb_id": int(a.get("id") or 0),
            "profile": image_url(a.get("profile_path"), PROFILE_SIZE),
            "order": int(a.get("order") or 0),
        })
        if len(out) >= 15:
            break
    return out


def _crew_items(credits: dict) -> list:
    out = []
    for c in (credits or {}).get("crew") or []:
        name = str(c.get("name") or "").strip()
        if not name:
            continue
        out.append({
            "name": name,
            "job": str(c.get("job") or "").strip(),
            "tmdb_id": int(c.get("id") or 0),
            "profile": image_url(c.get("profile_path"), PROFILE_SIZE),
        })
    return out


def _people(crew: list, jobs) -> list:
    names = []
    for c in crew or []:
        if c.get("job") in jobs and c.get("name") not in names:
            names.append(c["name"])
    return names


def _certification(release_dates: dict) -> str:
    for want in ("CN", "US"):
        for row in (release_dates or {}).get("results") or []:
            if row.get("iso_3166_1") != want:
                continue
            for rd in row.get("release_dates") or []:
                if rd.get("certification"):
                    return rd["certification"]
    return ""


def _tv_certification(data: dict) -> str:
    for want in ("CN", "US"):
        for row in (data or {}).get("results") or []:
            if row.get("iso_3166_1") == want and row.get("rating"):
                return row["rating"]
    return ""


def _trailer(videos: dict) -> str:
    for v in (videos or {}).get("results") or []:
        if (v.get("site") == "YouTube"
                and v.get("type") in ("Trailer", "Teaser")
                and v.get("key")):
            return "plugin://plugin.video.youtube/play/?video_id=" + v["key"]
    return ""


def _tags(keywords: dict) -> list:
    rows = ((keywords or {}).get("keywords")
            or (keywords or {}).get("results") or [])
    return [x.get("name") for x in rows if x.get("name")][:20]


def _english_title(alt: dict, fallback: str = "") -> str:
    titles = (alt or {}).get("titles") or []
    for iso in ("US", "GB", "AU"):
        for x in titles:
            if x.get("iso_3166_1") == iso and x.get("title"):
                return x["title"]
    return fallback


def _logo(kind: str, tmdb_id: int) -> str:
    try:
        data = _tmdb_get(
            "/%s/%d/images" % (kind, int(tmdb_id)),
            {"include_image_language": "zh,en,null"})
        for x in data.get("logos") or []:
            if x.get("file_path"):
                return image_url(x["file_path"], "original")
    except Exception:
        pass
    return ""


def movie_meta(tmdb_id) -> dict:
    m = _tmdb_get("/movie/%d" % int(tmdb_id), {
        "language": "zh-CN",
        "append_to_response":
            "credits,external_ids,videos,release_dates,keywords,alternative_titles",
    })
    crew = _crew_items(m.get("credits") or {})
    ext = m.get("external_ids") or {}
    return {
        "kind": "movie",
        "tmdb_id": int(m.get("id") or tmdb_id),
        "title": m.get("title") or m.get("original_title") or "",
        "original_title": m.get("original_title") or "",
        "year": _year(m.get("release_date")),
        "premiered": m.get("release_date") or "",
        "plot": m.get("overview") or "",
        "tagline": m.get("tagline") or "",
        "runtime": int(m.get("runtime") or 0),
        "rating": float(m.get("vote_average") or 0),
        "votes": int(m.get("vote_count") or 0),
        "genres": _names(m.get("genres")),
        "countries": _names(m.get("production_countries"), "name"),
        "languages": _names(m.get("spoken_languages"), "name"),
        "studios": _names(m.get("production_companies")),
        "poster_path": m.get("poster_path") or "",
        "fanart_path": m.get("backdrop_path") or "",
        "actors": _actors(m.get("credits") or {}),
        "crew": crew,
        "directors": _people(crew, ("Director",)),
        "writers": _people(crew, ("Writer", "Screenplay", "Story")),
        "producers": _people(crew, ("Producer",)),
        "imdb_id": ext.get("imdb_id") or "",
        "wikidata_id": ext.get("wikidata_id") or "",
        "trailer": _trailer(m.get("videos") or {}),
        "certification": _certification(m.get("release_dates") or {}),
        "tags": _tags(m.get("keywords") or {}),
        "collection": (m.get("belongs_to_collection") or {}).get("name") or "",
        "logo": _logo("movie", tmdb_id),
        "english_title": _english_title(
            m.get("alternative_titles") or {}, m.get("title") or ""),
    }


def tv_meta(tmdb_id) -> dict:
    m = _tmdb_get("/tv/%d" % int(tmdb_id), {
        "language": "zh-CN",
        "append_to_response":
            "credits,external_ids,videos,content_ratings,keywords,alternative_titles",
    })
    crew = _crew_items(m.get("credits") or {})
    ext = m.get("external_ids") or {}
    return {
        "kind": "tv",
        "tmdb_id": int(m.get("id") or tmdb_id),
        "title": m.get("name") or m.get("original_name") or "",
        "original_title": m.get("original_name") or "",
        "year": _year(m.get("first_air_date")),
        "premiered": m.get("first_air_date") or "",
        "plot": m.get("overview") or "",
        "tagline": m.get("tagline") or "",
        "runtime": int((m.get("episode_run_time") or [0])[0] or 0),
        "rating": float(m.get("vote_average") or 0),
        "votes": int(m.get("vote_count") or 0),
        "genres": _names(m.get("genres")),
        "countries": m.get("origin_country") or [],
        "languages": _names(m.get("spoken_languages"), "name"),
        "studios": _names(m.get("production_companies")),
        "poster_path": m.get("poster_path") or "",
        "fanart_path": m.get("backdrop_path") or "",
        "actors": _actors(m.get("credits") or {}),
        "crew": crew,
        "directors": _people(crew, ("Director",)),
        "writers": _people(crew, ("Writer", "Screenplay", "Story")),
        "producers": _people(crew, ("Producer",)),
        "imdb_id": ext.get("imdb_id") or "",
        "wikidata_id": ext.get("wikidata_id") or "",
        "trailer": _trailer(m.get("videos") or {}),
        "certification": _tv_certification(m.get("content_ratings") or {}),
        "tags": _tags(m.get("keywords") or {}),
        "collection": "",
        "logo": _logo("tv", tmdb_id),
        "english_title": _english_title(
            m.get("alternative_titles") or {}, m.get("name") or ""),
        "seasons": [{
            "season": int(s.get("season_number") or 0),
            "name": s.get("name") or "",
            "plot": s.get("overview") or "",
            "poster_path": s.get("poster_path") or "",
            "air_date": s.get("air_date") or "",
            "episode_count": int(s.get("episode_count") or 0),
        } for s in (m.get("seasons") or [])],
    }


def meta_with_seasons(meta: dict, allow_fetch: bool = True) -> dict:
    """预览/预演时 meta 只有精简信息，补一次剧集详情拿季名列表。

    allow_fetch=False 用于第 4 步纯本地预览：缺季列表时按原季号走，不联网。
    """
    if not isinstance(meta, dict) or meta.get("seasons"):
        return meta or {}
    tmdb_id = int(meta.get("tmdb_id") or 0)
    if not tmdb_id or not allow_fetch:
        return meta
    try:
        full = tv_meta(tmdb_id)
    except Exception:
        return meta
    if not full.get("seasons"):
        return meta
    out = dict(meta)
    out["seasons"] = full.get("seasons")
    return out


def season_map_for(item_name, meta: dict, local_nos,
                   allow_fetch: bool = True) -> dict:
    """篇章（「XX篇」）才做季对应，其他作品按原季号走。"""
    if digital_group_id(meta):
        return {}          # Digital 分组：季号已按分组顺序对齐，不做篇章映射
    name = str(item_name or "").strip()
    if not name.endswith("篇"):
        return {}
    return season_map(name, meta_with_seasons(meta, allow_fetch), local_nos)


def season_source(meta: dict, local_no) -> dict | None:
    """读取分季来源（仅开关打开时生效；第 0 季和第一季跟随主剧集）。"""
    meta = meta or {}
    try:
        no = int(local_no)
    except (TypeError, ValueError):
        return None
    if no <= 1:
        return None
    if not int(meta.get("season_split") or 0):
        return None
    src = (meta.get("season_sources") or {}).get(str(no))
    if isinstance(src, dict) and int(src.get("tmdb_id") or 0):
        return src
    return None


def file_season_no(local_no, smap: dict, meta: dict) -> int:
    """写文件/命名用的季号：分季来源固定用本地季号，否则按篇章映射。

    本地 S02 绑定到别的剧第 3 季时，季目录和文件名仍必须是 S02
    （飞牛按本地季号识别成同一部剧的第二季），不能变成 S03。
    """
    no = int(local_no)
    if season_source(meta, no):
        return no
    return int((smap or {}).get(no, no))


_SEASON_ORD_RE = re.compile(r"第\s*[0-9零〇一二两三四五六七八九十百]+\s*[季部]")
_SEASON_NOISE_RE = re.compile(r"[\s·・.\-_()（）\[\]【】,，、:：!！?？]")


def _norm_season(text) -> str:
    t = _SEASON_ORD_RE.sub("", str(text or ""))
    t = _SEASON_NOISE_RE.sub("", t)
    return t.lower()


def season_map(item_name, meta: dict, local_nos) -> dict:
    """本地季号 → TMDB 季号（篇章类作品按季名对应）。

    例如作品「天路篇」在 TMDB 上是「奔跑吧·特别篇」第 6 季，
    本地只有 1 季时取第 6 季的集标题；输出文件名仍用本地季号。
    对不上任何季名时返回空字典（按原季号走）。
    """
    target = _norm_season(item_name)
    seasons = [s for s in (meta or {}).get("seasons") or []
               if int(s.get("season") or 0) > 0]
    if not target or not seasons:
        return {}
    matched = []
    for s in sorted(seasons, key=lambda x: int(x.get("season") or 0)):
        n = _norm_season(s.get("name"))
        if not n:
            continue
        if n == target or target in n or n in target:
            matched.append(int(s.get("season") or 0))
    if not matched:
        return {}
    local = sorted({int(x) for x in (local_nos or [])})
    if not local:
        return {}
    out = {}
    if len(matched) == 1:
        base_no, base_local = matched[0], local[0]
        for no in local:
            out[no] = base_no + (no - base_local)
        return out
    # 多个同名季（如「黄河篇 第一/二季」）：按本地季号顺序对齐
    for idx, no in enumerate(local):
        if 1 <= no <= len(matched):
            out[no] = matched[no - 1]
        elif idx < len(matched):
            out[no] = matched[idx]
        else:
            out[no] = matched[0] + (no - local[0])
    return out


_SEASON_CACHE: dict = {}
_SEASON_TTL = 1800.0


def season_meta(tmdb_id, season_number) -> dict:
    ck = (int(tmdb_id), int(season_number))
    hit = _SEASON_CACHE.get(ck)
    if hit and (time.time() - hit[0]) < _SEASON_TTL:
        return copy.deepcopy(hit[1])
    m = _tmdb_get("/tv/%d/season/%d" % (int(tmdb_id), int(season_number)), {
        "language": "zh-CN",
    }, not_found="没有这一季")
    episodes = []
    for e in (m.get("episodes") or []):
        episodes.append({
            "episode": int(e.get("episode_number") or 0),
            "title": e.get("name") or "",
            "plot": e.get("overview") or "",
            "aired": e.get("air_date") or "",
            "still_path": e.get("still_path") or "",
            "runtime": int(e.get("runtime") or 0),
            "rating": float(e.get("vote_average") or 0),
        })
    out = {
        "season": int(m.get("season_number") or season_number),
        "title": m.get("name") or "",
        "plot": m.get("overview") or "",
        "poster_path": m.get("poster_path") or "",
        "air_date": m.get("air_date") or "",
        "episodes": episodes,
    }
    if len(_SEASON_CACHE) >= 300:
        oldest = min(_SEASON_CACHE, key=lambda k: _SEASON_CACHE[k][0])
        _SEASON_CACHE.pop(oldest, None)
    _SEASON_CACHE[ck] = (time.time(), out)
    return copy.deepcopy(out)


# ---------------- Digital Order（Episode Groups / type=4） ----------------
# TMDB 分组的 type 是数字：1=播出顺序，2=绝对顺序，3=DVD，4=数字发行，
# 5=剧情篇章，6=制作顺序。Digital 是流媒体平台（Hulu/Netflix 等）的季集切分。
GROUP_DIGITAL = 4
_GROUP_CACHE: dict = {}
_GROUP_TTL = 1800.0


def _cache_get(cache: dict, key):
    hit = cache.get(key)
    if hit and (time.time() - hit[0]) < _GROUP_TTL:
        return copy.deepcopy(hit[1])
    return None


def _cache_put(cache: dict, key, value, limit: int = 200) -> None:
    if len(cache) >= limit:
        oldest = min(cache, key=lambda k: cache[k][0])
        cache.pop(oldest, None)
    cache[key] = (time.time(), value)


def episode_groups(tmdb_id) -> list:
    """剧集全部分组（含非 Digital），供 UI 展示与筛选。"""
    tid = int(tmdb_id or 0)
    if not tid:
        return []
    hit = _cache_get(_GROUP_CACHE, ("list", tid))
    if hit is not None:
        return hit
    data = _tmdb_get("/tv/%d/episode_groups" % tid, {"language": "zh-CN"})
    rows = []
    for g in data.get("results") or []:
        try:
            typ = int(g.get("type") or 0)
        except (TypeError, ValueError):
            typ = 0
        rows.append({
            "id": str(g.get("id") or ""),
            "name": g.get("name") or "",
            "type": typ,
            "episode_count": int(g.get("episode_count") or 0),
            "group_count": int(g.get("group_count") or 0),
        })
    _cache_put(_GROUP_CACHE, ("list", tid), rows)
    return copy.deepcopy(rows)


def digital_groups(tmdb_id) -> list:
    """只保留 type=4（数字发行/Digital）的分组。"""
    return [g for g in episode_groups(tmdb_id)
            if int(g.get("type") or 0) == GROUP_DIGITAL and g.get("id")]


def digital_group(group_id) -> dict:
    """Digital 分组详情：按子分组顺序切成多季。

    子分组内的集按 ``order`` 重新编号 1..N（Hulu 等平台每季从 1 开始），
    季号也按子分组顺序从 1 开始，便于和本地 S01..Sxx 对齐。
    """
    gid = str(group_id or "").strip()
    if not gid:
        raise ValueError("缺少数字版分组")
    hit = _cache_get(_GROUP_CACHE, ("detail", gid))
    if hit is not None:
        return hit
    m = _tmdb_get("/tv/episode_group/%s" % gid, {"language": "zh-CN"},
                  not_found="数字版分组不存在")
    seasons = []
    total = 0
    for idx, grp in enumerate(m.get("groups") or []):
        raw = sorted(grp.get("episodes") or [],
                     key=lambda e: int(e.get("order") or 0))
        eps = []
        for i, e in enumerate(raw):
            try:
                aired_no = int(e.get("season_number") or 0)
            except (TypeError, ValueError):
                aired_no = 0
            eps.append({
                "episode": i + 1,
                "aired_season": aired_no,
                "title": e.get("name") or "",
                "plot": e.get("overview") or "",
                "aired": e.get("air_date") or "",
                "still_path": e.get("still_path") or "",
                "runtime": int(e.get("runtime") or 0),
                "rating": float(e.get("vote_average") or 0),
            })
        total += len(eps)
        seasons.append({
            "season": idx + 1,
            "name": grp.get("name") or ("Season %d" % (idx + 1)),
            "plot": "",
            "poster_path": "",
            "air_date": (eps[0]["aired"] if eps else ""),
            "episodes": eps,
        })
    out = {
        "id": gid,
        "name": m.get("name") or "",
        "description": m.get("description") or "",
        "type": int(m.get("type") or GROUP_DIGITAL),
        "group_count": len(seasons),
        "episode_count": total,
        "seasons": seasons,
    }
    _cache_put(_GROUP_CACHE, ("detail", gid), out)
    return copy.deepcopy(out)


def digital_group_id(meta: dict) -> str:
    """从作品元信息里取 Digital 分组 id（没选 Digital 返回空）。"""
    meta = meta or {}
    gid = str(meta.get("order_group") or "").strip()
    if gid and str(meta.get("order") or "").lower() == "digital":
        return gid
    return ""


def season_meta_for(meta: dict, sno=1, group_id: str = "") -> dict:
    """按作品来源取季集。

    选了 Digital：本地第 n 季取分组第 n 个子分组（集号按组内顺序 1..N）；
    分组里没有这一季（常见本地 S00）时回退到播出顺序的同名季。
    """
    gid = str(group_id or "").strip() or digital_group_id(meta)
    tmdb_id = int((meta or {}).get("tmdb_id") or 0)
    if gid:
        g = digital_group(gid)
        try:
            no = int(sno)
        except (TypeError, ValueError):
            no = 0
        for s in g.get("seasons") or []:
            if int(s.get("season") or 0) == no:
                return copy.deepcopy(s)
        return season_meta(tmdb_id, no)
    return season_meta(tmdb_id, sno)


def download_image(url: str, dest: str, retries: int = 3) -> str:
    """下载 TMDB 图片到 dest（走已配置代理），失败抛异常。"""
    if not url:
        raise ValueError("图片地址为空")
    cur = _mm.get_settings()
    proxy = cur.get("proxy") or ""
    os.makedirs(os.path.dirname(dest) or ".", exist_ok=True)
    tmp = dest + ".part"
    headers = {}
    try:
        from urllib.parse import urlparse as _up
        host = (_up(url).hostname or "").lower()
        if host == "doubanio.com" or host.endswith(".doubanio.com"):
            headers["Referer"] = "https://movie.douban.com/"
        elif host == "media-amazon.com" or host.endswith(".media-amazon.com"):
            headers["Referer"] = "https://www.imdb.com/"
    except Exception:
        pass
    last = None
    for attempt in range(retries):
        try:
            c = _mm.get_client(proxy)
            with c.stream("GET", url, follow_redirects=True,
                          timeout=60.0, headers=headers) as r:
                if r.status_code >= 400:
                    raise ValueError("图片 HTTP %d" % r.status_code)
                with open(tmp, "wb") as f:
                    for chunk in r.iter_bytes(65536):
                        f.write(chunk)
            os.replace(tmp, dest)
            return dest
        except Exception as e:
            last = e
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
            except OSError:
                pass
            time.sleep(0.6 * (attempt + 1))
    raise ValueError("图片下载失败：%s" % last)
