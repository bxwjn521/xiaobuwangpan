"""本地榜单 / 追剧周表 API。

原实现代理 zhaoju4.com（找剧AI），现改为本地数据：
- 目录/海报：TMDB（需用户自己配置 API Key）
- 可播/更新进度：已启用视频站
- 今日新增/本周更新：本地快照与观测反推

响应结构与原接口保持一致，前端无需改动。
"""
from fastapi import APIRouter, HTTPException, Request, Response

import time

import httpx

from .. import catalog_sources

router = APIRouter()

_IMG_CACHE = {}
_IMG_TTL = 86400


@router.get("/img")
def image_proxy(url: str = ""):
    """豆瓣图床代理：豆瓣图片要求豆瓣 Referer，前端直连会 403/418。"""
    u = (url or "").strip()
    if not (u.startswith("https://") or u.startswith("http://")):
        raise HTTPException(400, "bad url")
    try:
        host = (httpx.URL(u).host or "").lower()
    except Exception:
        raise HTTPException(400, "bad url")
    # 只允许豆瓣图床：douban.com 是页面域名，代理回来会变成同源 HTML/XSS
    if not (host == "doubanio.com" or host.endswith(".doubanio.com")):
        raise HTTPException(403, "host not allowed")
    now = time.time()
    hit = _IMG_CACHE.get(u)
    if hit and now - hit[0] < _IMG_TTL:
        return Response(content=hit[1], media_type=hit[2],
                        headers={"Cache-Control": "public, max-age=86400"})
    _headers = {"Referer": "https://movie.douban.com/",
                "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                               "AppleWebKit/537.36 (KHTML, like Gecko) "
                               "Chrome/131.0.0.0 Safari/537.36")}
    try:
        r = httpx.get(u, timeout=15, follow_redirects=False,
                      headers=_headers)
        _hops = 0
        while r.status_code in (301, 302, 303, 307, 308) and _hops < 3:
            loc = r.headers.get("location") or ""
            nxt = httpx.URL(u).join(loc)
            nh = (nxt.host or "").lower()
            if not (nh == "doubanio.com" or nh.endswith(".doubanio.com")):
                raise HTTPException(403, "redirect host not allowed")
            u, _hops = str(nxt), _hops + 1
            r = httpx.get(u, timeout=15, follow_redirects=False,
                          headers=_headers)
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(502, "fetch failed")
    if r.status_code != 200 or not r.content:
        raise HTTPException(502, "fetch failed %s" % r.status_code)
    ctype = r.headers.get("content-type") or "image/jpeg"
    if not ctype.lower().startswith("image/"):
        raise HTTPException(502, "not an image")
    _IMG_CACHE[u] = (now, r.content, ctype)
    if len(_IMG_CACHE) > 300:
        for k in sorted(_IMG_CACHE, key=lambda x: _IMG_CACHE[x][0])[:60]:
            _IMG_CACHE.pop(k, None)
    return Response(content=r.content, media_type=ctype,
                    headers={"Cache-Control": "public, max-age=86400",
                             "X-Content-Type-Options": "nosniff"})


@router.get("/sources")
def sources():
    """来源列表与分类（前端来源标签用）。"""
    return catalog_sources.source_status()


@router.get("/list")
def list_source(request: Request, source: str = "iqiyi", kind: str = "series",
                page: int = 1, sort: str = "hot"):
    """按来源拉取目录第一页/下一页；其余 query 参数原样作为筛选条件。"""
    filters = dict(request.query_params)
    for k in ("source", "kind", "page", "sort"):
        filters.pop(k, None)
    try:
        return catalog_sources.list_source(source, kind, page, sort, filters)
    except ValueError as e:
        raise HTTPException(400, str(e))


@router.get("/filters")
def filters(source: str = "tencent", kind: str = "series"):
    """返回某来源在某分类下支持的筛选维度与选项（腾讯动态）。"""
    try:
        return {"ok": True, "source": source, "kind": kind,
                "groups": catalog_sources.filters_schema(source, kind)}
    except Exception as e:
        raise HTTPException(500, str(e)[:160])


@router.get("/detail")
def detail(source: str = "iqiyi", id: str = "", title: str = "",
           kind: str = "series", lite: int = 0, chapter: str = ""):
    """拉取单个作品的详情与更新信息。lite=1 只取进度，chapter 指定腾讯章节。"""
    if not id:
        raise HTTPException(400, "缺少 id")
    try:
        return catalog_sources.detail(source, id, title, kind, bool(lite), chapter)
    except ValueError as e:
        raise HTTPException(400, str(e))


@router.get("/calendar")
def calendar(week: str = "current", kind: str = "series", weekday: int = 1,
             limit: int = 20, cursor: str = "", mode: str = "day"):
    """「最近更新」周表：聚合五个平台官方周表（动漫 / 国创）。"""
    from .. import weekly_sources
    try:
        return weekly_sources.calendar(week, kind, weekday, limit, cursor, mode)
    except ValueError as e:
        raise HTTPException(502, str(e))
