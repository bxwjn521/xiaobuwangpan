"""刮削中心 API（独立功能，手动刮削/整理）。"""
from __future__ import annotations

import base64
import json
import os
import threading
import uuid
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse

from fastapi import APIRouter, HTTPException, Response
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel

from .. import (movie_meta, paths, scrape_db as sdb, scrape_tasks, scrape_tmdb,
                scrape_rename, scrape_cloud, scrape_progress, scrape_override,
                scrape_nfo_cache, scrape_meta, scrape_prefetch, scrape_cache)
from ..scrape_scan import scan_local

router = APIRouter()

# TMDB 海报内存缓存：同一 URL 不重复下载，LRU 限制条目和总大小
_IMG_CACHE: OrderedDict = OrderedDict()
_IMG_CACHE_BYTES = 0
_IMG_CACHE_LOCK = threading.Lock()
_IMG_CACHE_MAX_ITEMS = 400
_IMG_CACHE_MAX_BYTES = 64 * 1024 * 1024


def _img_cache_get(url: str):
    with _IMG_CACHE_LOCK:
        item = _IMG_CACHE.get(url)
        if item is None:
            return None
        _IMG_CACHE.move_to_end(url)
        return item


def _img_cache_put(url: str, data: bytes, ctype: str) -> None:
    global _IMG_CACHE_BYTES
    with _IMG_CACHE_LOCK:
        if url in _IMG_CACHE:
            return
        _IMG_CACHE[url] = (data, ctype)
        _IMG_CACHE_BYTES += len(data)
        while (_IMG_CACHE_BYTES > _IMG_CACHE_MAX_BYTES
               or len(_IMG_CACHE) > _IMG_CACHE_MAX_ITEMS):
            _k, (d, _t) = _IMG_CACHE.popitem(last=False)
            _IMG_CACHE_BYTES -= len(d)


def _check_local_path(p: str, what: str = "路径", want_dir: bool = False) -> str:
    """刮削只允许操作 NAS 允许挂载点内的路径，防止对系统目录改名/移动。"""
    from .. import tasks as _tasks
    raw = str(p or "").strip()
    if not raw:
        raise HTTPException(400, detail={"code": "bad_path",
                                         "message": "%s不能为空" % what})
    rp = os.path.realpath(raw)
    if want_dir and not os.path.isdir(rp):
        raise HTTPException(400, detail={"code": "bad_path",
                                         "message": "%s不存在" % what})
    if not os.path.exists(rp):
        raise HTTPException(400, detail={"code": "bad_path",
                                         "message": "%s不存在" % what})
    if not _tasks.path_allowed(rp):
        raise HTTPException(400, detail={
            "code": "bad_path",
            "message": "%s不在允许的挂载点内：%s" % (what, raw)})
    return rp


class ScanBody(BaseModel):
    path: str = ""
    kind: str = "auto"
    category: str = ""
    source_type: str = "local"
    drive: str = ""
    source_id: str = "0"
    source_path: str = ""


class SearchBody(BaseModel):
    kind: str = "movie"
    query: str = ""
    year: str = ""
    limit: int = 5
    with_details: bool = False
    tmdb_id: int = 0


class DetailBody(BaseModel):
    kind: str = "movie"
    tmdb_id: int = 0


class OverrideUploadBody(BaseModel):
    name: str = ""
    data: str = ""


class NfoBody(BaseModel):
    kind: str = "movie"
    path: str = ""
    name: str = ""
    tmdb_id: int = 0
    tmdb_kind: str = ""
    override: dict | None = None
    seasons: list[int] | None = None
    scope: str = "main"
    season: int = 0
    episode: int = 0
    order: str = ""
    order_group: str = ""


class NfoSaveBody(BaseModel):
    kind: str = "movie"
    path: str = ""
    name: str = ""
    tmdb_id: int = 0
    tmdb_kind: str = ""
    override: dict | None = None
    seasons: list[int] | None = None
    main: dict | None = None
    season_fields: dict | None = None
    episode_fields: dict | None = None


class MetaScopeBody(BaseModel):
    source_type: str = "local"
    drive: str = ""
    source_id: str = "0"
    kind: str = "movie"
    path: str = ""
    name: str = ""
    year: str = ""
    tmdb_id: int = 0
    tmdb_kind: str = ""
    seasons: list[int] | None = None
    meta_id: int = 0
    override: dict | None = None
    # 编辑弹窗：当前选中的是未采用的其它 TMDB 搜索结果，只预览不落库
    preview: bool = False
    # Digital 分组（Episode Group type=4）：order=digital + 分组 id
    order: str = ""
    order_group: str = ""


class MetaSaveBody(MetaScopeBody):
    fields: dict | None = None
    season_fields: dict | None = None
    episode_fields: dict | None = None
    deleted_episodes: list[str] | None = None
    deleted_seasons: list[int] | None = None


class SeasonSplitBody(MetaScopeBody):
    split: bool = False


class SeasonSourceBody(MetaScopeBody):
    season: int = 0
    source_tmdb_id: int = 0
    source_tmdb_kind: str = "tv"
    source_tmdb_season: int = 1
    source_title: str = ""
    source_year: str = ""


class EpisodeSourceBody(MetaScopeBody):
    """S00 特别篇逐集绑定 TMDB 电影来源。"""
    season: int = 0
    episode: int = 0
    source_tmdb_id: int = 0
    source_title: str = ""
    source_year: str = ""


class ItemIn(BaseModel):
    kind: str = "movie"
    path: str
    file_id: str = ""
    parent_id: str = ""
    name: str = ""
    year: str = ""
    group: str = ""
    variant: str = ""
    season_count: int = 0
    episode_count: int = 0
    seasons: list | None = None
    tmdb_id: int = 0
    tmdb_kind: str = ""
    tmdb_title: str = ""
    tmdb_year: str = ""
    poster_url: str = ""
    meta_override: dict | None = None
    # 搜不到 TMDB、靠手动元信息刮削
    manual: bool = False
    season_split: int = 0
    season_sources: dict | None = None
    # 第 4 步手动改的作品文件夹名（只本次任务生效，不进 NFO）
    folder_name: str = ""


class TaskBody(BaseModel):
    name: str = ""
    source_type: str = "local"
    drive: str = ""
    source_id: str = "0"
    source_path: str = ""
    kind: str = "auto"
    category: str = "tv"
    overwrite: bool = True
    include_thumb: bool = True
    auto_rename: bool = False
    plan_token: str = ""
    items: list[ItemIn]




class EpisodesBody(BaseModel):
    tmdb_id: int
    # Digital 分组 id（Episode Group，type=4）；有值时按分组返回多季
    group_id: str = ""


class DigitalBody(BaseModel):
    tmdb_id: int


class PreviewBatchBody(BaseModel):
    source_type: str = "local"
    drive: str = ""
    source_id: str = "0"
    source_path: str = ""
    category: str = "tv"
    plan_token: str = ""     # 传回上次的 token 表示覆盖同一份计划
    items: list[ItemIn]


class EpisodesStoreBody(BaseModel):
    """第三步已经拉到前端的季/集数据，直接落库（不再请求 TMDB）。"""
    source_type: str = "local"
    drive: str = ""
    source_id: str = "0"
    kind: str = "tv"
    path: str = ""
    name: str = ""
    year: str = ""
    tmdb_id: int = 0
    seasons: list[int] | None = None
    payload: dict | None = None
    order: str = ""
    order_group: str = ""


class PrefetchItemIn(BaseModel):
    kind: str = "tv"
    path: str = ""
    name: str = ""
    year: str = ""
    tmdb_id: int = 0
    seasons: list[dict] | None = None
    # 前端内存里已有的季/集数据，先落库再判断是否还需要联网补差
    cached: dict | None = None


class PrefetchBody(BaseModel):
    source_type: str = "local"
    drive: str = ""
    source_id: str = "0"
    items: list[PrefetchItemIn]


class BindBody(BaseModel):
    tmdb_id: int
    tmdb_kind: str = ""
    tmdb_title: str = ""
    tmdb_year: str = ""
    poster_url: str = ""


class TemplatesBody(BaseModel):
    movie_folder: str | None = None
    movie_file: str | None = None
    tv_folder: str | None = None
    season_folder: str | None = None
    episode_file: str | None = None
    variety_folder: str | None = None
    variety_episode: str | None = None


class RenameApplyBody(BaseModel):
    skip: list[int] | None = None


def _strip_item(it: dict) -> dict:
    out = dict(it)
    out.pop("seasons_json", None)
    out.pop("meta_json", None)
    return out


class DraftBody(BaseModel):
    payload: dict


@router.get("/draft")
def get_scrape_draft():
    """读取刮削向导草稿（第 1-4 步的进度与匹配数据）。"""
    return {"draft": sdb.get_draft()}


@router.put("/draft")
def save_scrape_draft(body: DraftBody):
    if not isinstance(body.payload, dict):
        raise HTTPException(400, detail={"code": "bad_draft",
                                         "message": "草稿格式错误"})
    sdb.save_draft(body.payload)
    return {"ok": True}


@router.delete("/draft")
def delete_scrape_draft():
    sdb.delete_draft()
    return {"ok": True}


@router.post("/scan")
def scan(body: ScanBody):
    """扫描本地/网盘目录，NDJSON 逐条返回识别结果（不落库）。"""
    _local_root = body.path or body.source_path
    if body.source_type != "cloud":
        _check_local_path(_local_root, "扫描目录", want_dir=True)

    def gen():
        try:
            src = "cloud" if body.source_type == "cloud" else "local"
            yield json.dumps({"event": "start", "source_type": src,
                              "path": body.path or body.source_path},
                             ensure_ascii=False) + "\n"
            if src == "cloud":
                from ..registry import get_adapter
                from ..scrape_cloud import scan_cloud
                adapter = get_adapter(body.drive)
                items = scan_cloud(adapter, body.source_id or "0",
                                   body.source_path, body.kind,
                                   category=body.category)
            else:
                items = scan_local(_local_root, body.kind,
                                   category=body.category)
            yield json.dumps({"event": "total", "total": len(items)},
                             ensure_ascii=False) + "\n"
            for idx, it in enumerate(items):
                yield json.dumps({"event": "item", "index": idx,
                                  "item": it}, ensure_ascii=False) + "\n"
            yield json.dumps({"event": "end", "total": len(items)},
                             ensure_ascii=False) + "\n"
        except Exception as e:
            yield json.dumps({"event": "error", "message": str(e)},
                             ensure_ascii=False) + "\n"

    return StreamingResponse(gen(), media_type="application/x-ndjson")


@router.post("/tmdb/episodes")
def tmdb_episodes(body: EpisodesBody):
    """按 TMDB 剧集 ID 拉取所有季的分集信息。

    带 group_id 时返回 Digital 分组（多季，季号按子分组顺序，集号 1..N）。
    """
    from concurrent.futures import ThreadPoolExecutor
    if body.group_id:
        try:
            g = scrape_tmdb.digital_group(body.group_id)
        except ValueError as e:
            raise HTTPException(400, detail={"code": "tmdb", "message": str(e)})
        seasons = []
        for s in g.get("seasons") or []:
            eps = [{
                "episode": e.get("episode"),
                "title": e.get("title") or "",
                "plot": e.get("plot") or "",
                "aired": e.get("aired") or "",
                "runtime": e.get("runtime") or 0,
                "rating": e.get("rating") or 0,
                "still": scrape_tmdb.image_url(e.get("still_path"), "w300"),
            } for e in (s.get("episodes") or [])]
            seasons.append({
                "season": int(s.get("season") or 0),
                "name": s.get("name") or "",
                "plot": s.get("plot") or "",
                "poster": scrape_tmdb.image_url(s.get("poster_path"), "w342"),
                "episodes": eps,
            })
        return {
            "order": "digital",
            "group_id": g.get("id") or "",
            "group_name": g.get("name") or "",
            "seasons": seasons,
        }
    try:
        meta = scrape_tmdb.tv_meta(body.tmdb_id)
    except ValueError as e:
        raise HTTPException(400, detail={"code": "tmdb", "message": str(e)})
    seasons = [int(s.get("season") or 0) for s in (meta.get("seasons") or [])]

    def load(no):
        try:
            sm = scrape_tmdb.season_meta(body.tmdb_id, no)
        except Exception as e:
            msg = str(e) or "加载失败"
            # 该季在 TMDB 不存在可以接受；网络/解析错误不能当成空季返回
            if "没有这一季" in msg:
                return {"season": no, "name": "", "episodes": []}
            return {"season": no, "error": msg}
        eps = []
        for e in sm.get("episodes") or []:
            eps.append({
                "episode": e.get("episode"),
                "title": e.get("title") or "",
                "plot": e.get("plot") or "",
                "aired": e.get("aired") or "",
                "runtime": e.get("runtime") or 0,
                "rating": e.get("rating") or 0,
                "still": scrape_tmdb.image_url(e.get("still_path"), "w300"),
            })
        return {"season": no, "name": sm.get("title") or "",
                "plot": sm.get("plot") or "",
                "poster": scrape_tmdb.image_url(sm.get("poster_path"), "w342"),
                "episodes": eps}

    with ThreadPoolExecutor(max_workers=3) as pool:
        out = list(pool.map(load, seasons))
    failed = [x for x in out if x.get("error")]
    if failed:
        nos = "、".join("第 %d 季" % (int(x.get("season") or 0))
                        for x in failed[:5])
        raise HTTPException(502, detail={
            "code": "tmdb",
            "message": "加载分集信息失败（%s）：%s，请检查网络后重试" % (
                nos, failed[0].get("error") or "TMDB 无响应"),
        })
    return {"seasons": out}


@router.post("/tmdb/search")
def tmdb_search(body: SearchBody):
    try:
        if body.tmdb_id:
            return {"results": scrape_tmdb.search_by_id(
                body.kind, body.tmdb_id)}
        if body.with_details:
            return {"results": scrape_tmdb.search_detailed(
                body.kind, body.query, body.year, body.limit)}
        return {"results": scrape_tmdb.search(body.kind, body.query, body.year)}
    except ValueError as e:
        raise HTTPException(400, detail={"code": "tmdb", "message": str(e)})


@router.post("/tmdb/digital")
def tmdb_digital(body: DigitalBody):
    """列出该剧的 Digital 分组（Episode Group type=4）。"""
    try:
        return {"groups": scrape_tmdb.digital_groups(body.tmdb_id)}
    except ValueError as e:
        raise HTTPException(400, detail={"code": "tmdb", "message": str(e)})
    except Exception as e:
        raise HTTPException(502, detail={"code": "tmdb", "message": str(e)})


@router.post("/tmdb/detail")
def tmdb_detail(body: DetailBody):
    try:
        return scrape_tmdb.item_detail(body.kind, body.tmdb_id)
    except ValueError as e:
        raise HTTPException(400, detail={"code": "tmdb", "message": str(e)})


@router.get("/image")
def image(url: str, size: str = ""):
    """TMDB 图片代理，前端候选海报用，避免浏览器直连失败。"""
    u = str(url or "").strip()
    host = (urlparse(u).hostname or "").lower()
    if host != "image.tmdb.org":
        try:
            u = scrape_override.safe_image_url(u)
        except ValueError as e:
            raise HTTPException(400, detail={"code": "bad_url", "message": str(e)})
    cached = _img_cache_get(u)
    if cached:
        data, ctype = cached
        return Response(content=data, media_type=ctype,
                        headers={"Cache-Control": "public, max-age=86400"})
    cur = movie_meta.get_settings()
    try:
        c = movie_meta.get_client(cur.get("proxy") or "")
        headers = {}
        if host == "doubanio.com" or host.endswith(".doubanio.com"):
            headers["Referer"] = "https://movie.douban.com/"
        elif host == "media-amazon.com" or host.endswith(".media-amazon.com"):
            headers["Referer"] = "https://www.imdb.com/"
        r = c.get(u, follow_redirects=True, timeout=30.0, headers=headers)
        if r.status_code >= 400:
            raise ValueError("HTTP %d" % r.status_code)
        data = r.content
        if len(data) > 8 * 1024 * 1024:
            raise ValueError("图片过大")
        ctype = r.headers.get("content-type") or "image/jpeg"
        _img_cache_put(u, data, ctype)
        return Response(content=data, media_type=ctype,
                        headers={"Cache-Control": "public, max-age=86400"})
    except ValueError as e:
        raise HTTPException(502, detail={"code": "image", "message": str(e)})
    except Exception as e:
        raise HTTPException(502, detail={"code": "image", "message": str(e)})


@router.get("/override/image/{name:path}")
def override_image(name: str):
    p = scrape_override.local_path(name)
    if not p:
        raise HTTPException(404, detail={"code": "not_found", "message": "图片不存在"})
    return FileResponse(p)


@router.post("/override/upload")
def override_upload(body: OverrideUploadBody):
    raw = str(body.data or "").strip()
    if raw.startswith("data:") and "," in raw:
        raw = raw.split(",", 1)[1]
    try:
        data = base64.b64decode(raw, validate=True)
    except Exception:
        raise HTTPException(400, detail={"code": "bad_image",
                                         "message": "图片数据无效"})
    if not data or len(data) > 10 * 1024 * 1024:
        raise HTTPException(400, detail={"code": "bad_image",
                                         "message": "图片为空或超过 10MB"})
    if data.startswith(b"\xff\xd8\xff"):
        ext = "jpg"
    elif data.startswith(b"\x89PNG\r\n\x1a\n"):
        ext = "png"
    elif data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        ext = "webp"
    else:
        raise HTTPException(400, detail={"code": "bad_image",
                                         "message": "只支持 JPG/PNG/WebP"})
    scrape_override.CACHE_DIR.mkdir(parents=True, exist_ok=True)
    name = uuid.uuid4().hex + "." + ext
    (scrape_override.CACHE_DIR / name).write_bytes(data)
    return {"path": name, "url": "/api/scrape/override/image/" + name}


def _nfo_item(body) -> dict:
    kind = "tv" if str(body.kind or "").lower() == "tv" else "movie"
    nos = [int(x) for x in (body.seasons or []) if str(x).strip().lstrip("-").isdigit()]
    return {"kind": kind, "path": body.path or "", "name": body.name or "",
            "tmdb_id": int(body.tmdb_id or 0),
            "order": str(getattr(body, "order", "") or ""),
            "order_group": str(getattr(body, "order_group", "") or ""),
            "seasons": [{"season": n} for n in nos]}


@router.post("/override/nfo")
def override_nfo(body: NfoBody):
    """编辑弹窗读取本地 NFO；缓存不存在时按 TMDB 生成一次。"""
    if not int(body.tmdb_id or 0):
        raise HTTPException(400, detail={"code": "unbound",
                                        "message": "请先匹配 TMDB"})
    item = _nfo_item(body)
    try:
        if body.scope == "season":
            return scrape_nfo_cache.ensure_season(
                item, body.override, int(body.season or 0))
        if body.scope == "episode":
            return scrape_nfo_cache.ensure_episode(
                item, body.override, int(body.season or 0),
                int(body.episode or 0))
        return scrape_nfo_cache.main_payload(item, body.override)
    except ValueError as e:
        raise HTTPException(400, detail={"code": "tmdb", "message": str(e)})
    except Exception as e:
        raise HTTPException(502, detail={"code": "nfo", "message": str(e)})


@router.put("/override/nfo")
def override_nfo_save(body: NfoSaveBody):
    """把编辑表单写回本地 NFO，并在 override 里记录 nfo_key。"""
    if not int(body.tmdb_id or 0):
        raise HTTPException(400, detail={"code": "unbound",
                                        "message": "请先匹配 TMDB"})
    item = _nfo_item(body)
    key = scrape_nfo_cache.cache_key(item.get("kind"), item.get("tmdb_id"),
                                     item.get("path"))
    ov = dict(body.override or {})
    try:
        result = scrape_nfo_cache.save(
            key, item, ov, main=body.main,
            seasons=body.season_fields, episodes=body.episode_fields)
    except ValueError as e:
        raise HTTPException(400, detail={"code": "tmdb", "message": str(e)})
    except Exception as e:
        raise HTTPException(502, detail={"code": "nfo", "message": str(e)})
    ov["nfo_key"] = result["key"]
    return {"key": result["key"], "written": result["written"],
            "override": ov}


@router.delete("/override/nfo")
def override_nfo_delete(key: str = ""):
    return {"removed": scrape_nfo_cache.delete_key(key)}


def _meta_item(body) -> dict:
    kind = "tv" if str(body.kind or "").lower() == "tv" else "movie"
    nos = [int(x) for x in (body.seasons or [])
           if str(x).strip().lstrip("-").isdigit()]
    return {
        "source_type": body.source_type or "local",
        "drive": body.drive or "",
        "source_id": body.source_id or "0",
        "kind": kind, "path": body.path or "", "name": body.name or "",
        "year": body.year or "", "tmdb_id": int(body.tmdb_id or 0),
        "tmdb_kind": body.tmdb_kind or kind,
        "seasons": [{"season": n} for n in nos],
        # 草稿里尚未写回表的编辑：优先用于编辑弹窗展示，避免看到 TMDB 原数据
        "override": dict(getattr(body, "override", None) or {}),
        # Digital 分组：选中后按分组建分季快照
        "order": str(getattr(body, "order", "") or "").strip().lower(),
        "order_group": str(getattr(body, "order_group", "") or "").strip(),
    }


@router.post("/meta/sync")
def meta_sync(body: MetaScopeBody):
    """采用 TMDB 结果时写入匹配元信息表（不写季/集详情，打开编辑时再补）。"""
    item = _meta_item(body)
    if not item["tmdb_id"]:
        raise HTTPException(400, detail={"code": "unbound",
                                        "message": "请先匹配 TMDB"})
    try:
        row = scrape_meta.sync(
            item, override=body.override,
            source_type=item["source_type"], drive=item["drive"],
            source_id=item["source_id"])
    except ValueError as e:
        raise HTTPException(400, detail={"code": "tmdb", "message": str(e)})
    except Exception as e:
        raise HTTPException(502, detail={"code": "meta", "message": str(e)})
    # 匹配成功后的季集/图片补齐统一进第 4 步的补全队列：
    # 进度条会统计这次下载，全部完成前不进入预览、不允许开始刮削。
    try:
        seasons = [{"season": int(k)} for k in (row.get("seasons") or {})]
        scrape_prefetch.enqueue([{
            "path": row.get("path") or "",
            "kind": row.get("kind") or "tv",
            "tmdb_id": int(row.get("tmdb_id") or 0),
            "name": row.get("name") or "",
            "year": str(row.get("year") or ""),
            "seasons": seasons,
            "source_type": row.get("source_type") or "local",
            "drive": row.get("drive") or "",
            "source_id": row.get("source_id") or "0",
        }])
    except Exception:
        scrape_cache.async_ensure(row.get("id"))
    return {"id": row.get("id"), "override": row.get("override") or {},
            "title": (row.get("meta") or {}).get("title") or ""}


@router.post("/meta/detail")
def meta_detail(body: MetaScopeBody):
    """编辑弹窗读取表记录；没有则按 TMDB（或手动元信息）建立，剧集同时补齐本地各季集信息。"""
    item = _meta_item(body)
    if not item["path"]:
        raise HTTPException(400, detail={"code": "bad_path",
                                        "message": "缺少作品路径"})
    try:
        return scrape_meta.detail(item, meta_id=int(body.meta_id or 0),
                                  preview=bool(body.preview))
    except ValueError as e:
        raise HTTPException(400, detail={"code": "tmdb", "message": str(e)})
    except Exception as e:
        raise HTTPException(502, detail={"code": "meta", "message": str(e)})


@router.put("/meta/detail")
def meta_detail_save(body: MetaSaveBody):
    item = _meta_item(body)
    if not item["path"]:
        raise HTTPException(400, detail={"code": "bad_path",
                                        "message": "缺少作品路径"})
    try:
        out = scrape_meta.save(item, body.fields, body.season_fields,
                               body.episode_fields, body.override,
                               meta_id=int(body.meta_id or 0),
                               deleted_episodes=body.deleted_episodes,
                               deleted_seasons=body.deleted_seasons)
        # 编辑上传的图立即覆盖本地缓存，后续刮削直接用
        mid = int((out or {}).get("id") or body.meta_id or 0)
        if mid:
            row = scrape_meta.get_by_id(mid)
            if row:
                scrape_cache.ensure(row)
    except ValueError as e:
        raise HTTPException(400, detail={"code": "tmdb", "message": str(e)})
    except Exception as e:
        raise HTTPException(502, detail={"code": "meta", "message": str(e)})
    return out


@router.post("/meta/episodes")
def meta_episodes_store(body: EpisodesStoreBody):
    """把第三步前端已拉到的季/集数据直接写进表（预览/刮削不再联网拉元数据）。"""
    item = {
        "source_type": body.source_type or "local",
        "drive": body.drive or "",
        "source_id": body.source_id or "0",
        "kind": "tv" if str(body.kind or "").lower() == "tv" else "movie",
        "path": body.path or "",
        "name": body.name or "",
        "year": body.year or "",
        "tmdb_id": int(body.tmdb_id or 0),
        "seasons": [{"season": int(x)} for x in (body.seasons or [])],
    }
    try:
        row = scrape_meta.store_episodes(item, body.payload)
    except Exception as e:
        raise HTTPException(502, detail={"code": "meta", "message": str(e)})
    return {"stored": bool(row), "id": (row or {}).get("id")}


@router.post("/meta/prefetch")
def meta_prefetch(body: PrefetchBody):
    """补齐本地各季元数据：先存前端已缓存的数据，缺的再进后台队列。"""
    items = []
    for it in body.items:
        d = it.model_dump()
        d.update({"source_type": body.source_type or "local",
                  "drive": body.drive or "",
                  "source_id": body.source_id or "0"})
        d["seasons"] = d.get("seasons") or []
        if d.get("cached"):
            try:
                row = scrape_meta.store_episodes(d, d["cached"])
                if not row:
                    # 匹配时 /meta/sync 可能失败导致没有表记录：先建行再存缓存
                    scrape_meta.ensure(d, d.get("source_type") or "local",
                                       d.get("drive") or "",
                                       d.get("source_id") or "0")
                    scrape_meta.store_episodes(d, d["cached"])
            except Exception:
                pass
        if int(d.get("tmdb_id") or 0) and (d.get("kind") or "") == "tv":
            items.append(d)
    queued = scrape_prefetch.enqueue(items)
    return {"queued": queued, "status": scrape_prefetch.snapshot()}


@router.get("/meta/prefetch/status")
def meta_prefetch_status():
    return {"status": scrape_prefetch.snapshot()}


@router.post("/meta/season-state")
def meta_season_state(body: MetaScopeBody):
    """读回某部作品的分季开关与各季来源摘要。"""
    item = _meta_item(body)
    return scrape_meta.season_state(item, item["source_type"], item["drive"],
                                    item["source_id"])


@router.post("/meta/season-split")
def meta_season_split(body: SeasonSplitBody):
    """打开/关闭「分别刮削」开关；关闭后整部剧按主剧集信息刮削。"""
    item = _meta_item(body)
    if not item["tmdb_id"]:
        raise HTTPException(400, detail={"code": "unbound",
                                        "message": "请先匹配主季 TMDB"})
    try:
        row = scrape_meta.set_split(item, body.split,
                                    item["source_type"], item["drive"],
                                    item["source_id"])
    except ValueError as e:
        raise HTTPException(400, detail={"code": "tmdb", "message": str(e)})
    except Exception as e:
        raise HTTPException(502, detail={"code": "meta", "message": str(e)})
    state = scrape_meta.season_state(item, item["source_type"], item["drive"],
                                     item["source_id"])
    state["split"] = int(row.get("season_split") or 0)
    return state


@router.post("/meta/season-source")
def meta_season_source(body: SeasonSourceBody):
    """给某一季绑定独立 TMDB 来源，或清除该季来源（source_tmdb_id=0）。"""
    item = _meta_item(body)
    if not item["tmdb_id"]:
        raise HTTPException(400, detail={"code": "unbound",
                                        "message": "请先匹配主季 TMDB"})
    try:
        scrape_meta.set_season_source(
            item, body.season, body.source_tmdb_id,
            body.source_tmdb_kind or "tv", body.source_tmdb_season or 1,
            body.source_title, body.source_year,
            item["source_type"], item["drive"], item["source_id"])
    except ValueError as e:
        raise HTTPException(400, detail={"code": "tmdb", "message": str(e)})
    except Exception as e:
        raise HTTPException(502, detail={"code": "meta", "message": str(e)})
    return scrape_meta.season_state(item, item["source_type"], item["drive"],
                                    item["source_id"])


@router.post("/meta/episode-source")
def meta_episode_source(body: EpisodeSourceBody):
    """给 S00 的某一集绑定 TMDB 电影来源，或清除（source_tmdb_id=0）。"""
    item = _meta_item(body)
    if not item["tmdb_id"]:
        raise HTTPException(400, detail={"code": "unbound",
                                        "message": "请先匹配主季 TMDB"})
    try:
        scrape_meta.set_episode_source(
            item, body.season, body.episode, body.source_tmdb_id,
            body.source_title, body.source_year,
            item["source_type"], item["drive"], item["source_id"])
    except ValueError as e:
        raise HTTPException(400, detail={"code": "tmdb", "message": str(e)})
    except Exception as e:
        raise HTTPException(502, detail={"code": "meta", "message": str(e)})
    return scrape_meta.season_state(item, item["source_type"], item["drive"],
                                    item["source_id"])


@router.post("/meta/remove")
def meta_remove(body: MetaScopeBody):
    """清除匹配时同步删除表记录和上传海报。"""
    if int(body.meta_id or 0) > 0:
        row = scrape_meta.get_by_id(body.meta_id)
        if row:
            try:
                scrape_override.cleanup_item(row.get("override") or {})
            except Exception:
                pass
            scrape_meta.delete_ids([int(body.meta_id)])
        return {"removed": 1 if row else 0}
    return {"removed": scrape_meta.remove(
        body.path, body.source_type, body.drive, body.source_id)}


@router.post("/meta/reset")
def meta_reset(body: MetaScopeBody):
    item = _meta_item(body)
    if not item["tmdb_id"] and not item["path"]:
        raise HTTPException(400, detail={"code": "bad_path",
                                        "message": "缺少作品路径"})
    try:
        res = scrape_meta.detail(item, reset=True,
                                 meta_id=int(body.meta_id or 0))
        # 恢复 TMDB：丢弃本地编辑图，重新下载 TMDB 原图覆盖缓存
        mid = int((res or {}).get("id") or body.meta_id or 0)
        if mid:
            scrape_cache.async_ensure(mid, force=True)
        return res
    except ValueError as e:
        raise HTTPException(400, detail={"code": "tmdb", "message": str(e)})
    except Exception as e:
        raise HTTPException(502, detail={"code": "meta", "message": str(e)})


@router.get("/tasks")
def list_tasks():
    tasks = sdb.list_tasks()
    for t in tasks:
        t["running"] = scrape_tasks.is_running(t["id"])
    return {"tasks": tasks}


@router.post("/tasks")
def create_task(body: TaskBody):
    if not body.items:
        raise HTTPException(400, detail={"code": "empty", "message": "没有作品"})
    # 只把「已匹配 TMDB」或「手动编辑过元信息」的作品入库：其余跑了也是跳过
    def _manual(it):
        return bool(getattr(it, "manual", False)
                    or (getattr(it, "meta_override", None)
                        and not int(getattr(it, "tmdb_id", 0) or 0)))
    matched = [it for it in body.items
               if int(getattr(it, "tmdb_id", 0) or 0) > 0 or _manual(it)]
    skipped_n = len(body.items) - len(matched)
    if not matched:
        raise HTTPException(400, detail={
            "code": "empty", "message": "没有已匹配的作品，请先在「匹配」里匹配 TMDB 或手动编辑元信息"})
    body.items = matched
    if body.source_type == "cloud":
        if not body.drive:
            raise HTTPException(400, detail={"code": "bad_drive", "message": "请选择网盘"})
    else:
        _check_local_path(body.source_path, "扫描目录", want_dir=True)
        for it in body.items:
            _check_local_path(it.path, "作品路径")
    # 整理开启时，作品文件夹重名必须先处理完才能建任务（防绕过前端）
    if body.auto_rename:
        tpl = scrape_rename.load_templates()
        ctx = {"source_type": body.source_type, "drive": body.drive,
               "source_path": body.source_path, "category": body.category}
        dlist = []
        flist = []
        for it in body.items:
            d = it.model_dump()
            if not d.get("tmdb_id") and not d.get("manual"):
                continue
            d["meta"] = {
                "tmdb_id": d.get("tmdb_id") or 0,
                "title": d.get("tmdb_title") or d.get("name") or "",
                "year": d.get("tmdb_year") or d.get("year") or "",
                "kind": d.get("kind") or "movie",
            }
            ov = dict(d.get("meta_override") or {})
            row = scrape_meta.get(d.get("path") or "", body.source_type,
                                  body.drive, body.source_id)
            if row and int(row.get("tmdb_id") or 0) == int(d.get("tmdb_id") or 0):
                d["meta"] = scrape_meta.effective_meta(
                    row.get("meta") or {}, row.get("override") or {})
                d["meta"]["tmdb_id"] = d.get("tmdb_id") or 0
                for key in ("title", "year", "original_title"):
                    if ov.get(key) not in (None, ""):
                        d["meta"][key] = ov[key]
            if d.get("folder_name"):
                ov["folder_name"] = scrape_rename.safe_name(d["folder_name"])
            d["override"] = ov
            try:
                f = scrape_rename.target_folder(d, ctx, tpl)
            except Exception:
                f = {"path": "", "name": "", "editable": False,
                     "check": False}
            dlist.append(d)
            flist.append(f)
        _, dups = scrape_rename.duplicate_folders(dlist, flist)
        if dups:
            raise HTTPException(400, detail={
                "code": "duplicate_folder",
                "message": "有 %d 组作品整理后文件夹重名，请先在第四步修改"
                           % len(dups),
                "duplicates": dups})
    active = sdb.active_task()
    if active:
        raise HTTPException(400, detail={
            "code": "busy",
            "message": "已有刮削任务在队列中（同一时间只能有一个任务）"})
    name = (body.name or "").strip() or os.path.basename(
        body.source_path.rstrip("/")) or "刮削任务"
    tid = sdb.create_task(
        name, source_type=body.source_type, drive=body.drive,
        source_id=body.source_id, source_path=body.source_path,
        kind=body.kind, overwrite=1 if body.overwrite else 0,
        include_thumb=1 if body.include_thumb else 0,
        category=body.category or "tv",
        auto_rename=1 if body.auto_rename else 0,
        plan_token=body.plan_token or "")
    items = []
    # 计划/建任务阶段预热季集详情，避免生成时逐季重复请求
    def _warm_episodes(it):
        d = it.model_dump()
        if (d.get("kind") or "") != "tv":
            return
        try:
            scrape_meta.ensure_episodes(d, body.source_type, body.drive,
                                        body.source_id)
        except Exception:
            pass
    try:
        with ThreadPoolExecutor(max_workers=3) as pool:
            list(pool.map(_warm_episodes, body.items))
    except Exception:
        pass
    for it in body.items:
        d = it.model_dump()
        if not d.get("seasons"):
            d["seasons"] = []
        snap = scrape_meta.snapshot(d, body.source_type, body.drive,
                                    body.source_id)
        if not snap and int(d.get("tmdb_id") or 0):
            try:
                scrape_meta.ensure(d, body.source_type, body.drive,
                                   body.source_id)
                snap = scrape_meta.snapshot(d, body.source_type, body.drive,
                                            body.source_id)
            except Exception:
                snap = None
        if snap:
            d["meta_json"] = snap["meta"]
            d["override_json"] = snap["override"]
            d["meta_id"] = snap["id"]
            if not d.get("season_sources"):
                d["season_sources"] = (snap["meta"] or {}).get("season_sources") or {}
            if (snap["meta"] or {}).get("season_split"):
                d["season_split"] = 1
        # 第 4 步改的文件夹名随任务保存，计划失效重算时仍生效（只本次任务）
        if d.get("folder_name"):
            ov = d.get("override_json") or d.get("meta_override") or {}
            if isinstance(ov, str):
                try:
                    ov = json.loads(ov)
                except Exception:
                    ov = {}
            ov["folder_name"] = scrape_rename.safe_name(d["folder_name"])
            d["override_json"] = ov
        items.append(d)
    ids = sdb.add_items(tid, items)
    for iid, it in zip(ids, body.items):
        if it.tmdb_id:
            sdb.bind_item(iid, it.tmdb_id, it.tmdb_kind or it.kind,
                          it.tmdb_title or it.name, it.tmdb_year,
                          it.poster_url)
        elif it.manual:
            # 手动元信息：没有 TMDB，标 manual，后续按手填内容整理/生成
            sdb.update_item(iid, match_status="manual",
                            tmdb_title=it.tmdb_title or it.name or "",
                            tmdb_year=str(it.tmdb_year or it.year or ""))
    if body.plan_token:
        sdb.attach_plan(body.plan_token, tid)
    sdb.add_log(tid, "info", "create", "创建任务：%s（%d 个作品）" % (name, len(ids)))
    if skipped_n:
        sdb.add_log(tid, "info", "create",
                    "已忽略 %d 部未匹配作品（不进入运行列表）" % skipped_n)
    if body.auto_rename and not body.plan_token:
        sdb.add_log(tid, "warn", "rename",
                    "没有带回整理预览计划，将按磁盘现状重算后再整理")
    if not scrape_tasks.dispatch(tid):
        sdb.update_task(tid, status="paused",
                        error="已有其他刮削任务在运行，创建后未启动，可稍后继续")
        raise HTTPException(409, detail={
            "code": "busy",
            "message": "已有其他刮削任务在运行，新任务已保存但未启动"})
    return {"id": tid}


@router.get("/tasks/active")
def active_task():
    t = sdb.active_task()
    if not t:
        return {"task": None}
    return {"task": t, "running": scrape_tasks.is_running(t["id"])}


@router.get("/tasks/{task_id}/live")
def live_progress(task_id: int):
    """运行页顶部进度条：只读进程内进度，150ms 轮询也不打数据库。"""
    t = sdb.get_task(task_id) or {}
    snap = scrape_progress.snapshot(task_id)
    status = t.get("status", "")
    if not snap.get("running") and not snap.get("finished"):
        # 不是本次进程跑的任务（历史任务/演示数据）：给个状态文案
        snap["text"] = {"paused": "已暂停", "done": "已完成",
                        "failed": "已结束（有失败）", "cancelled": "已取消",
                        "pending": "等待开始…"}.get(status, snap.get("text") or "")
    return {"progress": snap, "status": status}


@router.get("/tasks/{task_id}")
def get_task(task_id: int):
    task = sdb.get_task(task_id)
    if not task:
        raise HTTPException(404, detail={"code": "not_found", "message": "任务不存在"})
    task["running"] = scrape_tasks.is_running(task_id)
    items = [_strip_item(it) for it in sdb.list_items(task_id)]
    # 每个作品的整理结果（来自 scrape_renames），运行页显示整理状态
    ren = {}
    c = sdb.db.get_conn()
    for r in c.execute(
            "SELECT item_id, status, action, COUNT(1) AS n FROM scrape_renames "
            "WHERE task_id=? AND status!='superseded' "
            "GROUP BY item_id, status, action",
            (int(task_id),)).fetchall():
        d = ren.setdefault(int(r["item_id"]), {"done": 0, "failed": 0,
                                               "skipped": 0, "bad": 0})
        d[str(r["status"])] = d.get(str(r["status"]), 0) + int(r["n"])
        # 视频没搬走（重名/失败）才算失败；季目录非空这类 rmdir 跳过不算
        if str(r["status"]) in ("skipped", "failed") \
                and str(r["action"]) in ("move", "rename"):
            d["bad"] = int(d.get("bad") or 0) + int(r["n"])
    return {"task": task, "items": items,
            "files": sdb.list_files(task_id), "renames": ren}


@router.post("/tasks/{task_id}/pause")
def pause_task(task_id: int):
    if not sdb.get_task(task_id):
        raise HTTPException(404, detail={"code": "not_found", "message": "任务不存在"})
    scrape_tasks.pause(task_id)
    return {"ok": True}


@router.post("/tasks/{task_id}/resume")
def resume_task(task_id: int):
    if not sdb.get_task(task_id):
        raise HTTPException(404, detail={"code": "not_found", "message": "任务不存在"})
    ok = scrape_tasks.resume(task_id)
    return {"ok": bool(ok), "dispatched": bool(ok)}


@router.post("/tasks/{task_id}/retry")
def retry_task(task_id: int):
    task = sdb.get_task(task_id)
    if not task:
        raise HTTPException(404, detail={"code": "not_found", "message": "任务不存在"})
    if task.get("status") in ("running", "pending", "paused") \
            or scrape_tasks.is_running(task_id):
        raise HTTPException(400, detail={
            "code": "busy",
            "message": "任务结束后才能重试（进行中/暂停中不可重试）"})
    n = scrape_tasks.retry(task_id)
    return {"ok": True, "items": n}


@router.post("/tasks/{task_id}/rename/undo")
def undo_rename(task_id: int):
    task = sdb.get_task(task_id)
    if not task:
        raise HTTPException(404, detail={"code": "not_found", "message": "任务不存在"})
    if task.get("status") in ("running", "pending", "paused"):
        raise HTTPException(400, detail={
            "code": "busy",
            "message": "任务结束后才能撤销整理（进行中/暂停中不可撤销）"})
    if task.get("source_type") == "cloud":
        raise HTTPException(400, detail={
            "code": "unsupported",
            "message": "网盘暂不支持撤销整理（本地可以）"})
    result = scrape_rename.undo_task(task_id)
    # 撤销后：后续继续生成按原文件名、原路径写，不再自动整理一遍
    sdb.update_task(task_id, auto_rename=0)
    if task.get("plan_token"):
        sdb.delete_plan(str(task["plan_token"]))
        sdb.update_task(task_id, plan_token="")
    sdb.add_log(task_id, "info", "undo",
                "已撤销整理，后续生成将使用原文件名/原路径")
    return result


@router.post("/tasks/{task_id}/cancel")
def cancel_task(task_id: int):
    if not sdb.get_task(task_id):
        raise HTTPException(404, detail={"code": "not_found", "message": "任务不存在"})
    scrape_tasks.cancel(task_id)
    return {"ok": True}


@router.delete("/tasks/{task_id}")
def delete_task(task_id: int):
    # 关闭向导时允许强制结束：先取消，再删除记录（已生成的文件保留）
    if scrape_tasks.is_running(task_id):
        scrape_tasks.cancel(task_id)
    sdb.delete_task(task_id)
    return {"ok": True}


@router.get("/tasks/{task_id}/logs")
def task_logs(task_id: int, kind: str = "all", page: int = 1, size: int = 50):
    """分页日志：kind = all|ok|fail；同时返回三个标签的条数。"""
    return sdb.list_logs_page(task_id, kind=kind, page=page, size=size)


@router.post("/items/{item_id}/search")
def search_item(item_id: int, query: str = "", year: str = ""):
    item = sdb.get_item(item_id)
    if not item:
        raise HTTPException(404, detail={"code": "not_found", "message": "作品不存在"})
    q = (query or item.get("name") or "").strip()
    y = (year or item.get("year") or "").strip()
    try:
        return {"results": scrape_tmdb.search(item.get("kind") or "movie", q, y)}
    except ValueError as e:
        raise HTTPException(400, detail={"code": "tmdb", "message": str(e)})


@router.post("/items/{item_id}/bind")
def bind_item(item_id: int, body: BindBody):
    item = sdb.get_item(item_id)
    if not item:
        raise HTTPException(404, detail={"code": "not_found", "message": "作品不存在"})
    sdb.bind_item(item_id, body.tmdb_id, body.tmdb_kind or item.get("kind"),
                  body.tmdb_title, body.tmdb_year, body.poster_url)
    sdb.add_log(item["task_id"], "info", "bind",
                "%s → TMDB %d %s" % (item.get("name") or "", body.tmdb_id,
                                     body.tmdb_title or ""), item_id=item_id)
    return {"ok": True}


@router.post("/items/{item_id}/generate")
def generate_item(item_id: int):
    item = sdb.get_item(item_id)
    if not item:
        raise HTTPException(404, detail={"code": "not_found", "message": "作品不存在"})
    if not item.get("tmdb_id") and item.get("match_status") != "manual":
        raise HTTPException(400, detail={"code": "unbound", "message": "请先匹配 TMDB 或手动编辑元信息"})
    ok = scrape_tasks.dispatch(item["task_id"], only_item_id=item_id)
    if not ok:
        raise HTTPException(409, detail={
            "code": "busy", "message": "已有刮削任务在运行，请稍后再试"})
    return {"ok": True, "dispatched": True}


def _item_and_task(item_id: int):
    item = sdb.get_item(item_id)
    if not item:
        raise HTTPException(404, detail={"code": "not_found", "message": "作品不存在"})
    task = sdb.get_task(item["task_id"])
    if not task:
        raise HTTPException(404, detail={"code": "not_found", "message": "任务不存在"})
    return item, task


@router.get("/rename/templates")
def get_templates():
    return {"templates": scrape_rename.load_templates(),
            "defaults": scrape_rename.DEFAULT_TEMPLATES}


@router.put("/rename/templates")
def put_templates(body: TemplatesBody):
    return {"templates": scrape_rename.save_templates(body.model_dump(exclude_none=True))}


@router.post("/rename/preview-batch")
def rename_preview_batch(body: PreviewBatchBody):
    """按扫描结果批量预演整理路径（不落库、不改文件）。"""
    task = {"source_type": body.source_type, "drive": body.drive,
            "source_path": body.source_path, "category": body.category}
    tpl = scrape_rename.load_templates()
    adapter = None
    if body.source_type == "cloud":
        from ..registry import get_adapter
        adapter = get_adapter(body.drive)
    else:
        _check_local_path(body.source_path, "扫描目录", want_dir=True)
        for it in body.items:
            _check_local_path(it.path, "作品路径")
    ds = []
    for it in body.items:
        d = it.model_dump()
        d["seasons"] = d.get("seasons") or []
        d["meta"] = {
            "tmdb_id": d.get("tmdb_id") or 0,
            "title": d.get("tmdb_title") or d.get("name") or "",
            "year": d.get("tmdb_year") or d.get("year") or "",
            "kind": d.get("kind") or "movie",
        }
        ov = d.get("meta_override") or {}
        # 第 4 步严格只读表：不在这里 sync / 请求 TMDB
        row = scrape_meta.get(d.get("path") or "", body.source_type,
                              body.drive, body.source_id)
        matched_row = bool(row and int(row.get("tmdb_id") or 0) ==
                           int(d.get("tmdb_id") or 0))
        if matched_row:
            d["meta"] = scrape_meta.effective_meta(
                row.get("meta") or {}, row.get("override") or {})
            d["meta"]["tmdb_id"] = d.get("tmdb_id") or row.get("tmdb_id") or 0
            d["meta"]["season_split"] = int(row.get("season_split") or 0)
            d["meta"]["season_sources"] = row.get("season_sources") or {}
            ov = scrape_meta.override_with_titles(row, d)
        for key in ("title", "year", "original_title"):
            if ov.get(key) not in (None, ""):
                d["meta"][key] = ov[key]
        # 第 4 步手动改的作品文件夹名：只用于本次预览/任务，不写回元信息表
        if d.get("folder_name"):
            ov = dict(ov or {})
            ov["folder_name"] = scrape_rename.safe_name(d["folder_name"])
        d["meta_override"] = ov
        # plan() 读取 override：把表里的季/集标题和手动编辑带进纯本地预览
        d["override"] = ov
        # 保留纯手动编辑（不含 TMDB 补齐），用于综艺 {date} 按
        # 「手动编辑 > 文件名 > TMDB」取值
        if matched_row:
            d["manual_override"] = row.get("override") or {}
        else:
            d["manual_override"] = ov or {}
        ds.append(d)
    scrape_rename.assign_variant_index(ds)
    out = []
    folders = []
    plan_items = []
    for d in ds:
        try:
            if adapter:
                actions = scrape_cloud.mark_conflicts_cloud(
                    scrape_cloud.plan_for_item(d, task, adapter,
                                               templates=tpl,
                                               fetch_titles=False), adapter)
            else:
                actions = scrape_rename.mark_conflicts(
                    scrape_rename.plan(d, task, templates=tpl,
                                       fetch_titles=False))
            out.append({
                "name": d.get("name"), "path": d.get("path"),
                "actions": [{
                    "action": a["action"], "src": a.get("src", ""),
                    "dst": a.get("dst", ""), "kind": a.get("kind", ""),
                    "conflict": a.get("conflict", False),
                } for a in actions],
            })
            # 完整动作（含网盘 id 等）存进计划表
            plan_items.append({"path": d.get("path"), "name": d.get("name"),
                               "kind": d.get("kind") or "movie",
                               "actions": actions})
        except Exception as e:
            out.append({"name": d.get("name"), "path": d.get("path"),
                        "actions": [], "error": str(e)})
        try:
            folders.append(scrape_rename.target_folder(d, task, tpl))
        except Exception:
            folders.append({"path": "", "name": "",
                            "editable": False, "check": False})
    # 作品文件夹重名检测：只比整理后落到同一个作品文件夹的情况
    dup_idx, duplicates = scrape_rename.duplicate_folders(ds, folders)
    for idx, entry in enumerate(out):
        f = folders[idx]
        entry["folder"] = f.get("path") or ""
        entry["folder_name"] = f.get("name") or ""
        entry["folder_editable"] = bool(f.get("editable"))
        entry["folder_duplicate"] = idx in dup_idx
    token = sdb.save_plan(body.plan_token or "", {
        "source_type": body.source_type,
        "drive": body.drive,
        "source_path": body.source_path,
        "category": body.category,
        "items": plan_items,
    }, source_type=body.source_type)
    return {"items": out, "plan_token": token, "duplicates": duplicates}


@router.delete("/rename/plans/{token}")
def drop_plan(token: str):
    sdb.delete_plan(token)
    return {"ok": True}


def _summarize(actions: list) -> dict:
    summary = {"total": len(actions), "conflict": 0, "mkdir": 0,
               "move": 0, "rename": 0, "rmdir": 0}
    for a in actions:
        summary[a["action"]] = summary.get(a["action"], 0) + 1
        if a.get("conflict"):
            summary["conflict"] += 1
    return summary


def _planned_actions(task: dict, item: dict):
    """优先用第 4 步预览存下的计划；没有/过期返回 None（调用方重算）。"""
    from .. import scrape_plan
    try:
        return scrape_plan.actions_for(task, item)
    except Exception:
        return None


@router.post("/items/{item_id}/rename/preview")
def preview_rename(item_id: int):
    item, task = _item_and_task(item_id)
    try:
        planned = _planned_actions(task, item)
        if task.get("source_type") == "cloud":
            from ..registry import get_adapter
            from .. import scrape_cloud
            adapter = get_adapter(task.get("drive") or "")
            if planned is not None:
                actions = scrape_cloud.mark_conflicts_cloud(planned, adapter)
                return {"actions": actions,
                        "summary": _summarize(actions),
                        "templates": scrape_rename.load_templates(),
                        "planned": True}
            return scrape_cloud.preview_for_item(item, task, adapter)
        if planned is not None:
            actions = scrape_rename.mark_conflicts(planned)
            return {"actions": actions,
                    "summary": _summarize(actions),
                    "templates": scrape_rename.load_templates(),
                    "planned": True}
        return scrape_rename.preview(item, task)
    except ValueError as e:
        raise HTTPException(400, detail={"code": "rename", "message": str(e)})


@router.post("/items/{item_id}/rename/apply")
def apply_rename(item_id: int, body: RenameApplyBody | None = None):
    item, task = _item_and_task(item_id)
    skip = set((body.skip if body else None) or [])
    if task.get("source_type") != "cloud":
        _check_local_path(item.get("path"), "作品路径")
    try:
        planned = _planned_actions(task, item)
        if task.get("source_type") == "cloud":
            from ..registry import get_adapter
            from .. import scrape_cloud
            adapter = get_adapter(task.get("drive") or "")
            actions = scrape_cloud.mark_conflicts_cloud(
                planned if planned is not None
                else scrape_cloud.plan_for_item(item, task, adapter), adapter)
            result = scrape_cloud.apply_for_item(item, task, actions, adapter, skip)
        else:
            actions = scrape_rename.mark_conflicts(
                planned if planned is not None
                else scrape_rename.plan(item, task))
            result = scrape_rename.apply_actions(item, task, actions, skip)
    except ValueError as e:
        raise HTTPException(400, detail={"code": "rename", "message": str(e)})
    result["item"] = _strip_item(sdb.get_item(item_id) or {})
    return result


@router.get("/items/{item_id}/rename/history")
def rename_history(item_id: int):
    return {"history": scrape_rename.history(item_id)}
