"""TMDB 客户端（仅保留视频站搜索的 TMDB 来源所需能力）。

「最近更新」周表的本地数据链已在 v1167 整体移除，这里只保留
catalog_sources 用到的 TMDB Key 检查、请求与卡片转换。
"""
from __future__ import annotations

import time

from . import movie_meta

TMDB_IMG = "https://image.tmdb.org/t/p/w342"


def tmdb_ready() -> bool:
    try:
        return bool((movie_meta.get_settings().get("api_key") or "").strip())
    except Exception:
        return False


def _tmdb_get(path: str, params: dict, not_found: str = "TMDB 接口不存在") -> dict:
    cur = movie_meta.get_settings()
    key = (cur.get("api_key") or "").strip()
    if not key:
        raise ValueError("请先配置 TMDB API Key")
    headers, auth = movie_meta._auth(key)
    q = dict(auth)
    q.update(params or {})
    last_err = None
    for attempt in range(3):
        try:
            c = movie_meta.get_client(cur.get("proxy") or "")
            r = c.get(movie_meta.API_BASE + path, headers=headers, params=q)
        except Exception as e:
            last_err = e
            time.sleep(0.8 * (attempt + 1))
            continue
        if r.status_code in (401, 403):
            raise ValueError("TMDB API Key 无效或已停用")
        if r.status_code == 404:
            raise ValueError(not_found)
        if r.status_code == 429:
            last_err = "TMDB 请求过于频繁"
            time.sleep(1.2 * (attempt + 1))
            continue
        if r.status_code >= 400:
            last_err = "TMDB 返回 HTTP %d" % r.status_code
            time.sleep(0.6 * (attempt + 1))
            continue
        try:
            return r.json()
        except Exception:
            raise ValueError("TMDB 返回内容无法解析")
    raise ValueError("连接 TMDB 失败，请检查 API Key 或代理")


def _tmdb_card(kind_media: str, m: dict, kind: str) -> dict | None:
    if kind_media == "tv":
        title = m.get("name") or m.get("original_name") or ""
        date_str = str(m.get("first_air_date") or "")
        genres = []
    else:
        title = m.get("title") or m.get("original_title") or ""
        date_str = str(m.get("release_date") or "")
        genres = []
    if not title:
        return None
    year = int(date_str[:4]) if date_str[:4].isdigit() else None
    poster = TMDB_IMG + m["poster_path"] if m.get("poster_path") else ""
    return {
        "id": "tmdb:%s" % m.get("id"),
        "tmdb_id": int(m.get("id") or 0),
        "title": title,
        "year": year,
        "area": "", "language": "",
        "kind": kind,
        "genres": genres,
        "poster": poster,
        "description": m.get("overview") or "",
        "remarks": "",
        "heat": float(m.get("popularity") or 0),
        "playable": False,
        "intent": "",
    }
