"""刮削中心：匹配阶段的元信息表。

匹配/采用 TMDB 结果时写入，编辑元信息直接改这张表；预览、整理、刮削都读它。
任务完成或删除任务时按 ``meta_id`` 清理表记录和上传的海报缓存。
"""
from __future__ import annotations

import json
import os
import time
from concurrent.futures import ThreadPoolExecutor

from . import db, scrape_nfo, scrape_override, scrape_tmdb

_MAIN_FIELDS = ("title", "original_title", "year", "plot", "tagline",
                "rating", "runtime", "genres", "actors", "directors",
                "writers", "certification", "tags", "collection",
                "trailer", "english_title", "countries", "studios")


def scope(source_type, drive="", source_id="0") -> tuple[str, str, str]:
    st = str(source_type or "").lower()
    if st == "cloud":
        return "cloud", str(drive or ""), str(source_id or "0")
    if st == "transfer":
        return "transfer", "", str(source_id or "0")
    return "local", "", "0"


def _dumps(value) -> str:
    return json.dumps(value if value is not None else {},
                      ensure_ascii=False)


def _loads(raw, default):
    if isinstance(raw, (dict, list)):
        return raw
    try:
        out = json.loads(raw or "")
    except Exception:
        return default
    return out if isinstance(out, type(default)) else default


def _parse(row) -> dict | None:
    if not row:
        return None
    d = dict(row)
    d["meta"] = _loads(d.pop("meta_json", "{}"), {})
    d["seasons"] = _loads(d.pop("seasons_json", "{}"), {})
    d["episodes"] = _loads(d.pop("episodes_json", "{}"), {})
    d["season_sources"] = _loads(d.pop("season_sources_json", "{}"), {})
    d["episode_sources"] = _loads(d.pop("episode_sources_json", "{}"), {})
    d["season_split"] = int(d.get("season_split") or 0)
    d["override"] = _loads(d.pop("override_json", "{}"), {})
    d["variants"] = _loads(d.pop("variants_json", "{}"), {})
    d["images"] = _loads(d.pop("images_json", "{}"), {})
    d["path_history"] = _loads(d.pop("path_history", "[]"), [])
    d["locked"] = int(d.get("locked") or 0)
    d["tmdb_id"] = int(d.get("tmdb_id") or 0)
    return d


def get(path, source_type="local", drive="", source_id="0") -> dict | None:
    st, dr, sid = scope(source_type, drive, source_id)
    c = db.get_conn()
    row = c.execute(
        "SELECT * FROM scrape_meta WHERE source_type=? AND drive=? "
        "AND source_id=? AND path=?",
        (st, dr, sid, str(path or ""))).fetchone()
    return _parse(row)


def get_by_id(meta_id) -> dict | None:
    try:
        mid = int(meta_id or 0)
    except (TypeError, ValueError):
        return None
    if not mid:
        return None
    c = db.get_conn()
    return _parse(c.execute(
        "SELECT * FROM scrape_meta WHERE id=?", (mid,)).fetchone())


def _put(row: dict) -> dict:
    st, dr, sid = scope(row.get("source_type"), row.get("drive"),
                        row.get("source_id"))
    now = time.time()
    # 多条 TMDB 搜索结果各自的编辑：调用方没显式给 variants 时沿用库里已有的，
    # 避免 sync/保存当前结果时把其它结果的编辑冲掉。
    variants = row.get("variants")
    if variants is None:
        cur = get(row.get("path"), st, dr, sid) or {}
        variants = cur.get("variants") or {}
    with db._LOCK:
        c = db.get_conn()
        c.execute(
            "INSERT INTO scrape_meta(source_type,drive,source_id,path,kind,"
            "tmdb_id,tmdb_kind,name,year,meta_json,seasons_json,episodes_json,"
            "season_split,season_sources_json,episode_sources_json,"
            "override_json,variants_json,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(source_type,drive,source_id,path) DO UPDATE SET "
            "kind=excluded.kind, tmdb_id=excluded.tmdb_id, "
            "tmdb_kind=excluded.tmdb_kind, name=excluded.name, "
            "year=excluded.year, meta_json=excluded.meta_json, "
            "seasons_json=excluded.seasons_json, "
            "episodes_json=excluded.episodes_json, "
            "season_split=excluded.season_split, "
            "season_sources_json=excluded.season_sources_json, "
            "episode_sources_json=excluded.episode_sources_json, "
            "override_json=excluded.override_json, "
            "variants_json=excluded.variants_json, "
            "updated_at=excluded.updated_at",
            (st, dr, sid, str(row.get("path") or ""),
             row.get("kind") or "movie", int(row.get("tmdb_id") or 0),
             row.get("tmdb_kind") or row.get("kind") or "",
             row.get("name") or "", str(row.get("year") or ""),
             _dumps(row.get("meta") or {}),
             _dumps(row.get("seasons") or {}),
             _dumps(row.get("episodes") or {}),
             1 if int(row.get("season_split") or 0) else 0,
             _dumps(row.get("season_sources") or {}),
             _dumps(row.get("episode_sources") or {}),
             _dumps(row.get("override") or {}),
             _dumps(variants or {}),
             now, now))
        c.commit()
    return get(row.get("path"), st, dr, sid)


def delete_ids(ids) -> int:
    ids = [int(x) for x in (ids or []) if str(x).strip().isdigit() and int(x) > 0]
    if not ids:
        return 0
    n = 0
    with db._LOCK:
        c = db.get_conn()
        for i in range(0, len(ids), 200):
            part = ids[i:i + 200]
            cur = c.execute("DELETE FROM scrape_meta WHERE id IN (%s)"
                            % ",".join("?" * len(part)), tuple(part))
            n += cur.rowcount or 0
        c.commit()
    return n


def remove(path: str, source_type="local", drive="", source_id="0") -> int:
    """删除一个作品的表记录和它引用的上传海报。"""
    row = get(path, source_type, drive, source_id)
    if not row:
        return 0
    try:
        scrape_override.cleanup_item(row.get("override") or {})
    except Exception:
        pass
    st, dr, sid = scope(source_type, drive, source_id)
    with db._LOCK:
        c = db.get_conn()
        cur = c.execute(
            "DELETE FROM scrape_meta WHERE source_type=? AND drive=? "
            "AND source_id=? AND path=?",
            (st, dr, sid, str(path or "")))
        c.commit()
    return cur.rowcount or 0


def _movie_file_meta_ids(c) -> set:
    ids = set()
    for table in ("transfer_tasks", "movie_tasks"):
        try:
            rows = c.execute("SELECT movie_files FROM %s" % table).fetchall()
        except Exception:
            continue
        for r in rows:
            raw = r[0] if r else ""
            if isinstance(raw, str):
                try:
                    raw = json.loads(raw or "[]")
                except Exception:
                    raw = []
            for it in (raw or []):
                if isinstance(it, dict):
                    try:
                        mid = int(it.get("scrape_meta_id") or 0)
                    except (TypeError, ValueError):
                        mid = 0
                    if mid > 0:
                        ids.add(mid)
    return ids


def override_has_edits(ov) -> bool:
    """override 里是否有需要长期保留的用户编辑（季/集/海报来源）。"""
    if not isinstance(ov, dict):
        return False
    if ov.get("poster_local") or ov.get("poster_url"):
        return True
    for key in ("deleted_episodes", "deleted_seasons", "extra_seasons",
                "empty_seasons"):
        if ov.get(key):
            return True
    if ov.get("episodes"):
        return True
    for s in (ov.get("seasons") or {}).values():
        if isinstance(s, dict) and any(
                s.get(x) for x in ("title", "plot", "poster_local",
                                   "poster_url")):
            return True
    return False


def has_edits(row) -> bool:
    """这一行是否包含用户编辑，任务完成/定时清理都不能随便删。"""
    if not row:
        return False
    if int(row.get("season_split") or 0):
        return True
    if row.get("season_sources") or row.get("episode_sources"):
        return True
    for var in (row.get("variants") or {}).values():
        if override_has_edits(var):
            return True
    return override_has_edits(row.get("override") or {})


def cleanup_orphans(max_age_days: int = 7) -> int:
    """清理长时间未使用、且没有被进行中任务引用的表记录和上传海报。"""
    cutoff = time.time() - max(1, int(max_age_days)) * 86400
    try:
        c = db.get_conn()
        protected = {
            int(r[0]) for r in c.execute(
                "SELECT DISTINCT meta_id FROM scrape_items WHERE meta_id>0 "
                "AND status IN ('pending','running','paused')") if r and r[0]
        }
        for sql in ("SELECT DISTINCT scrape_meta_id FROM transfer_tasks "
                    "WHERE scrape_meta_id>0",
                    "SELECT DISTINCT scrape_meta_id FROM movie_tasks "
                    "WHERE scrape_meta_id>0"):
            try:
                protected.update(int(r[0]) for r in c.execute(sql)
                                 if r and r[0])
            except Exception:
                pass
        protected.update(_movie_file_meta_ids(c))
        rows = c.execute(
            "SELECT * FROM scrape_meta WHERE updated_at<?",
            (cutoff,)).fetchall()
        gone = []
        for r in rows:
            mid = int(r["id"])
            if mid in protected:
                continue
            parsed = _parse(r) or {}
            # 有用户编辑（手改季/集、分季来源、S00 逐集电影）的永久保留
            if has_edits(parsed):
                continue
            try:
                scrape_override.cleanup_item(r["override_json"])
            except Exception:
                pass
            gone.append(mid)
        if gone:
            delete_ids(gone)
        return len(gone)
    except Exception:
        return 0


def _seasons_from_meta(meta: dict) -> dict:
    out = {}
    for s in meta.get("seasons") or []:
        try:
            sno = int(s.get("season") or 0)
        except (TypeError, ValueError):
            continue
        if sno < 0:
            continue
        out[str(sno)] = {
            "title": s.get("name") or "",
            "plot": s.get("plot") or "",
            "poster_path": s.get("poster_path") or "",
            "episode_count": int(s.get("episode_count") or 0),
            "episodes_loaded": False,
        }
    return out


def _still_path(value) -> str:
    """把前端接口返回的完整剧照 URL 归一成库里保存的 path（去掉尺寸段）。"""
    s = str(value or "").strip()
    base = scrape_tmdb.IMAGE_BASE
    if base and s.startswith(base):
        rest = s[len(base):]
        head, sep, tail = rest.partition("/")
        if sep and tail and (head == "original"
                             or (head[:1] in ("w", "h") and head[1:].isdigit())):
            return "/" + tail
        return rest
    return s


def _apply_season_meta(row: dict, sno: int, sm: dict) -> bool:
    """把一季 TMDB 数据合并进表：只补空位，不覆盖已有（编辑）值，跳过已删除集。

    - 季标题/简介/海报：原来为空才写；
    - 集：库里已有该集就完全保留（可能是手动编辑），只补缺失的集；
    - override.deleted_episodes 里的集永不重新写入；
    - 写成功后标记 episodes_loaded，避免重复请求。
    """
    if not isinstance(sm, dict):
        return False
    try:
        sno = int(sno)
    except (TypeError, ValueError):
        return False
    if sno in _deleted_seasons(row):
        return False
    seasons = dict(row.get("seasons") or {})
    cur = dict(seasons.get(str(sno)) or {})
    if not cur.get("title") and sm.get("title"):
        cur["title"] = sm.get("title") or ""
    if not cur.get("plot") and sm.get("plot"):
        cur["plot"] = sm.get("plot") or ""
    if not cur.get("poster_path") and sm.get("poster_path"):
        cur["poster_path"] = sm.get("poster_path") or ""
    if not cur.get("air_date") and sm.get("air_date"):
        cur["air_date"] = sm.get("air_date") or ""
    episodes = dict(row.get("episodes") or {})
    deleted = {str(x) for x in
               ((row.get("override") or {}).get("deleted_episodes") or [])}
    count = 0
    for e in sm.get("episodes") or []:
        try:
            ep = int(e.get("episode") or 0)
        except (TypeError, ValueError):
            continue
        if ep <= 0:
            continue
        count += 1
        key = "%d:%d" % (sno, ep)
        if key in deleted or key in episodes:
            continue
        episodes[key] = {
            "title": e.get("title") or "",
            "plot": e.get("plot") or "",
            "aired": e.get("aired") or "",
            "runtime": int(e.get("runtime") or 0),
            "rating": float(e.get("rating") or 0),
            "still_path": _still_path(e.get("still_path") or e.get("still") or ""),
        }
    cur["episodes_loaded"] = True
    cur["episode_count"] = count
    seasons[str(sno)] = cur
    row["seasons"] = seasons
    row["episodes"] = episodes
    return True


def store_episodes(item: dict, payload: dict | None) -> dict | None:
    """把前端第三步已经拉到的季/集数据直接写库（不再请求 TMDB）。

    payload 形如 ``{"seasons": [{"season": 1, "name": "...",
    "episodes": [{"episode": 1, "title": "...", ...}]}]}``。
    只写该作品本地实际存在的季；已有编辑/旧数据不覆盖。
    """
    payload = payload or {}
    entries = payload.get("seasons") if isinstance(payload, dict) else payload
    if not entries:
        return None
    path = str(item.get("path") or "")
    tmdb_id = int(item.get("tmdb_id") or 0)
    if not path or not tmdb_id:
        return None
    source_type = item.get("source_type") or "local"
    drive = item.get("drive") or ""
    source_id = item.get("source_id") or "0"
    row = get(path, source_type, drive, source_id)
    if not row or int(row.get("tmdb_id") or 0) != tmdb_id:
        return None
    meta = row.get("meta") or {}
    smap = _local_map(item, meta)
    local_nos = []
    for s in item.get("seasons") or []:
        try:
            local_nos.append(int(s.get("season") if isinstance(s, dict)
                                 else s))
        except (TypeError, ValueError):
            continue
    wanted = {int(smap.get(no, no)) for no in local_nos} if local_nos else None
    deleted_seasons = _deleted_seasons(row)
    changed = False
    for ent in entries:
        if not isinstance(ent, dict) or ent.get("error"):
            # 前端该季加载失败：不把空季当成「已加载」，留给后台补差
            continue
        try:
            sno = int(ent.get("season") or 0)
        except (TypeError, ValueError):
            continue
        if sno in deleted_seasons:
            continue
        if wanted is not None and sno not in wanted:
            continue
        sm = {
            "season": sno,
            "title": ent.get("name") or ent.get("title") or "",
            "plot": ent.get("plot") or "",
            "poster_path": ent.get("poster_path") or "",
            "episodes": ent.get("episodes") or [],
        }
        if _apply_season_meta(row, sno, sm):
            changed = True
    if not changed:
        return row
    return _put(row)


def needs_episodes(item: dict) -> bool:
    """该作品本地各季是否还有没写进表的集数据。"""
    if str(item.get("kind") or "").lower() != "tv":
        return False
    tmdb_id = int(item.get("tmdb_id") or 0)
    if not tmdb_id:
        return False
    row = get(str(item.get("path") or ""), item.get("source_type") or "local",
              item.get("drive") or "", item.get("source_id") or "0")
    if not row or int(row.get("tmdb_id") or 0) != tmdb_id:
        return True
    meta = row.get("meta") or {}
    smap = _local_map(item, meta)
    seasons = row.get("seasons") or {}
    nos = []
    for s in item.get("seasons") or []:
        try:
            nos.append(int(s.get("season") if isinstance(s, dict) else s))
        except (TypeError, ValueError):
            continue
    if not nos:
        for s in meta.get("seasons") or []:
            try:
                nos.append(int(s.get("season") or 0))
            except (TypeError, ValueError):
                continue
    deleted = {str(x) for x in
               ((row.get("override") or {}).get("deleted_episodes") or [])}
    del_seasons = _deleted_seasons(row)
    for no in nos:
        if no in del_seasons:
            continue
        if _season_source(row, no):
            continue
        sno = int(smap.get(no, no))
        if sno in del_seasons:
            continue
        snap = seasons.get(str(sno)) or {}
        if not snap.get("episodes_loaded"):
            return True
        ep_count = sum(1 for k in (row.get("episodes") or {})
                       if str(k).startswith(str(sno) + ":"))
        del_count = sum(1 for k in deleted
                        if k.startswith(str(sno) + ":"))
        # 已加载但一条集都没有，且不是「全被用户删掉」：视为坏数据重拉
        if ep_count + del_count == 0 \
                and int(snap.get("episode_count") or 0) != 0:
            return True
    return False


def backfill_row(row: dict, force: bool = False) -> dict:
    """补齐单行缺失的季/集快照（用于旧数据一次性回填）。"""
    if str(row.get("kind") or "").lower() != "tv":
        return {"fetched": 0, "skipped": True}
    tmdb_id = int(row.get("tmdb_id") or 0)
    if not tmdb_id:
        return {"fetched": 0, "skipped": True}
    meta = row.get("meta") or {}
    snos = []
    for s in meta.get("seasons") or []:
        try:
            snos.append(int(s.get("season") or 0))
        except (TypeError, ValueError):
            continue
    if not snos:
        for k in (row.get("seasons") or {}):
            try:
                snos.append(int(k))
            except (TypeError, ValueError):
                continue
    fetched = 0
    del_seasons = _deleted_seasons(row)
    for sno in snos:
        if sno in del_seasons:
            continue
        snap = (row.get("seasons") or {}).get(str(sno)) or {}
        if snap.get("episodes_loaded") and not force:
            continue
        try:
            sm = scrape_tmdb.season_meta(tmdb_id, sno)
        except Exception as e:
            if "没有这一季" in str(e):
                sm = {"season": sno, "episodes": []}
            else:
                continue
        if _apply_season_meta(row, sno, sm):
            fetched += 1
    if fetched:
        row = _put(row) or row
    return {"fetched": fetched, "id": row.get("id")}


def backfill_all(prefix: str = "", workers: int = 4, force: bool = False,
                 progress=None) -> dict:
    """批量补齐旧数据：只写空位，不覆盖编辑，尊重删除集。"""
    from concurrent.futures import ThreadPoolExecutor
    c = db.get_conn()
    rows = [_parse(r) for r in c.execute("SELECT * FROM scrape_meta")]
    todo = [r for r in rows
            if str(r.get("kind") or "").lower() == "tv"
            and (not prefix or str(r.get("path") or "").startswith(prefix))]
    done = failed = fetched = 0

    def work(row):
        try:
            return backfill_row(row, force=force)
        except Exception as e:
            return {"error": str(e), "name": row.get("name")}

    with ThreadPoolExecutor(max_workers=max(1, int(workers))) as pool:
        for res in pool.map(work, todo):
            if res.get("error"):
                failed += 1
            else:
                if res.get("fetched"):
                    fetched += 1
                done += 1
            if progress:
                try:
                    progress(done, failed, len(todo), fetched)
                except Exception:
                    pass
    return {"rows": len(todo), "done": done, "failed": failed,
            "fetched": fetched}


def _same(a, b) -> bool:
    if isinstance(a, (list, tuple)) or isinstance(b, (list, tuple)):
        return [str(x) for x in (a or [])] == [str(x) for x in (b or [])]
    if isinstance(a, (int, float)) or isinstance(b, (int, float)):
        try:
            return abs(float(a or 0) - float(b or 0)) < 0.001
        except (TypeError, ValueError):
            return False
    return str(a or "").strip() == str(b or "").strip()


def strip_unchanged(ov: dict, meta: dict) -> dict:
    """演员和 TMDB 原值相同时不写入 override，避免丢掉角色/tmdbid/头像。"""
    out = dict(ov or {})
    base = meta.get("actors")
    if isinstance(base, list) and base and isinstance(base[0], dict):
        base = [x.get("name") for x in base if x.get("name")]
    if "actors" in out and _same(out.get("actors"), base):
        out.pop("actors", None)
    return out


def _import_nfo_edits(item: dict, meta: dict) -> dict:
    """把旧 NFO 缓存里与 TMDB 不同的字段迁移到 override，避免升级丢编辑。"""
    try:
        from . import scrape_nfo_cache
        key = scrape_nfo_cache.cache_key(
            item.get("kind"), item.get("tmdb_id"), item.get("path"))
        text = scrape_nfo_cache._read_text(  # noqa: SLF001
            scrape_nfo_cache.main_path(key))
        if not text:
            return {}
        fields = scrape_nfo_cache.parse_main(text)
    except Exception:
        return {}
    out = {}
    for key in _MAIN_FIELDS:
        if key not in fields:
            continue
        base = meta.get(key)
        if key == "actors" and isinstance(base, list) and base and \
                isinstance(base[0], dict):
            base = [x.get("name") for x in base if x.get("name")]
        if fields.get(key) not in (None, "", []) and not _same(fields.get(key), base):
            out[key] = fields.get(key)
    return out


def _order_group_of(row: dict) -> str:
    """表记录当前来源的 Digital 分组 id（播出顺序为空）。"""
    meta = (row or {}).get("meta") or {}
    if str(meta.get("order") or "").lower() != "digital":
        return ""
    return str(meta.get("order_group") or "").strip()


def _season_snapshot(sno: int, sm: dict) -> tuple[dict, dict]:
    """一季 TMDB 详情 → 表里的季快照 + 集快照。"""
    eps = sm.get("episodes") or []
    season = {
        "title": sm.get("title") or "",
        "plot": sm.get("plot") or "",
        "poster_path": sm.get("poster_path") or "",
        "air_date": (sm.get("air_date")
                     or ((eps[0].get("aired") or "") if eps else "")),
        "episode_count": len(eps),
        "episodes_loaded": True,
    }
    episodes = {}
    for e in eps:
        episodes["%d:%d" % (sno, int(e.get("episode") or 0))] = {
            "title": e.get("title") or "",
            "plot": e.get("plot") or "",
            "aired": e.get("aired") or "",
            "runtime": int(e.get("runtime") or 0),
            "rating": float(e.get("rating") or 0),
            "still_path": e.get("still_path") or "",
        }
    return season, episodes


def _digital_snapshot(group_id: str, tmdb_id: int = 0,
                      local_nos=None) -> tuple[dict, dict]:
    """Digital 分组 → 所有季快照。

    本地有、分组没有的季（常见 S00 特别篇）用播出顺序同名季补齐，
    保证第 4 步预览不联网也能生成 NFO。
    """
    g = scrape_tmdb.digital_group(group_id)
    seasons = {}
    episodes = {}
    for s in g.get("seasons") or []:
        sno = int(s.get("season") or 0)
        season, eps = _season_snapshot(sno, s)
        seasons[str(sno)] = season
        episodes.update(eps)
    for no in local_nos or []:
        if str(no) in seasons:
            continue
        try:
            sm = scrape_tmdb.season_meta(int(tmdb_id or 0), int(no))
        except Exception:
            continue
        season, eps = _season_snapshot(int(no), sm)
        seasons[str(no)] = season
        episodes.update(eps)
    return seasons, episodes


def _local_nos_of(item: dict) -> list:
    out = []
    for s in item.get("seasons") or []:
        try:
            out.append(int(s.get("season") if isinstance(s, dict) else s))
        except (TypeError, ValueError):
            continue
    return out


def _snapshots_for(meta: dict, order_group: str,
                   tmdb_id: int = 0, local_nos=None) -> tuple[dict, dict]:
    if order_group:
        try:
            return _digital_snapshot(order_group, tmdb_id, local_nos)
        except Exception:
            # 抓不到分组详情时先建空壳，后面 _ensure_episodes 会重试
            return {}, {}
    return _seasons_from_meta(meta), {}


def sync(item: dict, meta: dict | None = None, override: dict | None = None,
         reset: bool = False, source_type="local", drive="",
         source_id="0") -> dict:
    """按 TMDB 结果建立/刷新表记录；同 TMDB 反复采用时保留已编辑内容。

    tmdb_id=0 表示搜不到 TMDB、只用手动元信息：只维护 override 和本地季空快照。
    item 带 order=digital + order_group 时按 Digital 分组建分季快照。
    """
    path = str(item.get("path") or "")
    kind = "tv" if str(item.get("kind") or "").lower() == "tv" else "movie"
    tmdb_id = int(item.get("tmdb_id") or 0)
    order = str(item.get("order") or "").strip().lower()
    explicit_order = order in ("digital", "aired")
    order_group = (str(item.get("order_group") or "").strip()
                   if kind == "tv" and order == "digital" else "")
    local_nos = _local_nos_of(item)
    if not path:
        raise ValueError("缺少作品路径")
    cur = get(path, source_type, drive, source_id)
    if not tmdb_id:
        ov = {} if reset else dict(override or {})
        old = cur or {}
        seasons = {} if reset else dict(old.get("seasons") or {})
        for s in item.get("seasons") or []:
            try:
                no = int(s.get("season") if isinstance(s, dict) else s)
            except (TypeError, ValueError):
                continue
            if no < 0:
                continue
            seasons.setdefault(str(no), {
                "title": "", "plot": "", "poster_path": "",
                "episode_count": 0, "episodes_loaded": False,
            })
        title = (ov.get("title") or old.get("name")
                 or item.get("name") or "")
        year = str(ov.get("year") or old.get("year") or item.get("year") or "")
        meta0 = {"tmdb_id": 0, "title": title, "year": year, "kind": kind}
        return _put({
            "source_type": source_type, "drive": drive, "source_id": source_id,
            "path": path, "kind": kind, "tmdb_id": 0, "tmdb_kind": kind,
            "name": title, "year": year,
            "meta": meta0, "seasons": seasons,
            "episodes": {} if reset else dict(old.get("episodes") or {}),
            "season_split": 0 if reset else int(item.get("season_split") or 0),
            "season_sources": {} if reset else (item.get("season_sources") or {}),
            "episode_sources": {} if reset else dict(old.get("episode_sources") or {}),
            "override": ov,
        })
    if cur and cur.get("tmdb_id") == tmdb_id and not reset:
        prev_gid = _order_group_of(cur)
        if not explicit_order:
            # 调用方没指定排序来源（补元数据/预取）：沿用表里已有的选择
            order_group = prev_gid
        switched = order_group != prev_gid
        if meta is None and switched:
            meta = (scrape_tmdb.tv_meta(tmdb_id) if kind == "tv"
                    else scrape_tmdb.movie_meta(tmdb_id))
        if meta is None:
            if override:
                cur["override"] = strip_unchanged(
                    dict(override), cur.get("meta") or {})
                return _put(cur)
            return cur
        # 刷新 TMDB 基础数据，但保留用户编辑和季/集快照
        meta = dict(meta)
        if order_group:
            meta["order"] = "digital"
            meta["order_group"] = order_group
            try:
                meta["order_name"] = (
                    scrape_tmdb.digital_group(order_group).get("name") or "")
            except Exception:
                meta.pop("order_name", None)
        else:
            meta.pop("order", None)
            meta.pop("order_group", None)
            meta.pop("order_name", None)
        cur["meta"] = meta
        cur["name"] = meta.get("title") or cur.get("name") or item.get("name") or ""
        cur["year"] = str(meta.get("year") or cur.get("year") or "")
        if switched:
            # 播出顺序 ↔ Digital 互换：旧季/集快照和编辑不再适用
            seas, eps = _snapshots_for(meta, order_group, tmdb_id, local_nos)
            cur["seasons"] = seas
            cur["episodes"] = eps
            cur["season_split"] = 0
            cur["season_sources"] = {}
            ov = dict(cur.get("override") or {})
            ov.pop("seasons", None)
            ov.pop("episodes", None)
            ov.pop("deleted_episodes", None)
            cur["override"] = ov
        elif not cur.get("seasons") and kind == "tv":
            cur["seasons"] = _seasons_from_meta(meta)
        return _put(cur)
    if meta is None:
        meta = (scrape_tmdb.tv_meta(tmdb_id) if kind == "tv"
                else scrape_tmdb.movie_meta(tmdb_id))
    meta = dict(meta)
    if order_group:
        meta["order"] = "digital"
        meta["order_group"] = order_group
        try:
            meta["order_name"] = (
                scrape_tmdb.digital_group(order_group).get("name") or "")
        except Exception:
            meta.pop("order_name", None)
    ov = dict(override or {})
    if not reset and not ov:
        ov = _import_nfo_edits(item, meta)
    if reset:
        ov = {}
    seas, eps = (_snapshots_for(meta, order_group, tmdb_id, local_nos)
                 if kind == "tv" else ({}, {}))
    return _put({
        "source_type": source_type, "drive": drive, "source_id": source_id,
        "path": path, "kind": kind, "tmdb_id": tmdb_id,
        "tmdb_kind": item.get("tmdb_kind") or kind,
        "name": item.get("name") or meta.get("title") or "",
        "year": str(item.get("year") or meta.get("year") or ""),
        "meta": meta,
        "seasons": seas,
        "episodes": eps,
        "season_split": 0 if reset else int(item.get("season_split") or 0),
        "season_sources": {} if reset else (item.get("season_sources") or {}),
        "episode_sources": {},
        "override": ov,
    })


def effective_meta(meta: dict, override: dict) -> dict:
    return scrape_override.apply_meta(dict(meta or {}), override or {})


def _actor_field(a, i=0):
    """编辑弹窗的演员字段：保留 name/role/order/tmdb_id/profile，名字必填。"""
    if isinstance(a, dict):
        row = dict(a)
        row["name"] = str(a.get("name") or "").strip()
        row["role"] = str(a.get("role") or "").strip()
        try:
            row["order"] = int(a.get("order") if a.get("order") is not None else i)
        except (TypeError, ValueError):
            row["order"] = i
        return row
    return str(a or "").strip()


def _drop_season_override(row: dict, no: int) -> None:
    """换季来源/清除来源时，丢掉用户针对该季的旧编辑（避免旧季节覆盖新来源）。"""
    ov = dict(row.get("override") or {})
    seasons = dict(ov.get("seasons") or {})
    seasons.pop(str(no), None)
    if seasons:
        ov["seasons"] = seasons
    else:
        ov.pop("seasons", None)
    episodes = dict(ov.get("episodes") or {})
    prefix = str(no) + ":"
    for key in [k for k in episodes if str(k).startswith(prefix)]:
        episodes.pop(key, None)
    if episodes:
        ov["episodes"] = episodes
    else:
        ov.pop("episodes", None)
    row["override"] = ov


def _deleted_seasons(row: dict) -> set:
    """整季删除标记（override.deleted_seasons），值是季号 int。"""
    out = set()
    for x in ((row.get("override") or {}).get("deleted_seasons") or []):
        try:
            out.add(int(x))
        except (TypeError, ValueError):
            continue
    return out


def _season_source(row: dict, no: int) -> dict | None:
    try:
        no = int(no)
    except (TypeError, ValueError):
        return None
    # 第 0 季（特别篇）和第一季跟随主剧集，不参与单独刮削
    if no <= 1:
        return None
    if not int(row.get("season_split") or 0):
        return None
    src = (row.get("season_sources") or {}).get(str(no))
    return src if isinstance(src, dict) and int(src.get("tmdb_id") or 0) else None


def source_season_title(src: dict | None, local_no) -> str:
    """分季来源的季名：默认序号名（第 1 季 / Season 1）按本地季号显示。"""
    title = str((src or {}).get("season_title") or "").strip()
    if scrape_nfo.is_default_season_title(title):
        try:
            no = int(local_no)
        except (TypeError, ValueError):
            no = 0
        return "特别篇" if no == 0 else "第 %d 季" % no
    return title


def source_season_plot(src: dict | None) -> str:
    """分季来源的季简介：TMDB 季简介为空时用来源剧总简介兜底。"""
    src = src or {}
    return str(src.get("plot") or src.get("show_plot") or "")


def _refresh_season_sources(row: dict) -> dict:
    """补齐旧分季来源快照缺的播出日期/来源剧总简介，并清掉默认序号季名。

    只补空位，不覆盖用户编辑；只是为了让旧数据重新生成时也能带上
    季简介和年份。数据完整时不请求 TMDB。
    """
    sources = dict(row.get("season_sources") or {})
    if not sources:
        return row
    changed = False
    for no_s, src in list(sources.items()):
        if not isinstance(src, dict) or not int(src.get("tmdb_id") or 0):
            continue
        title = str(src.get("season_title") or "").strip()
        air_now = str(src.get("air_date") or "").strip()
        need_air = "air_date" not in src
        need_show = "show_plot" not in src and "show_title" not in src
        generic = bool(title) and scrape_nfo.is_default_season_title(title)
        # 旧快照把来源剧/第一季的年份写进了每一季，按本季首播日期纠正
        year_fix = bool(air_now[:4].isdigit()) and \
            str(src.get("year") or "") != air_now[:4]
        if not (need_air or need_show or generic or year_fix):
            continue
        tid = int(src.get("tmdb_id") or 0)
        try:
            sno = int(src.get("tmdb_season") or 1)
        except (TypeError, ValueError):
            sno = 1
        if need_air or generic or "season_title" not in src:
            try:
                sm = scrape_tmdb.season_meta(tid, sno) or {}
            except Exception:
                sm = None
            if sm is not None:
                if need_air:
                    air_now = str(sm.get("air_date") or "").strip()
                    if not air_now and sm.get("episodes"):
                        air_now = str((sm["episodes"][0] or {}).get("aired") or "")
                    # 空串也写入：标记已尝试，避免每次都请求 TMDB
                    src["air_date"] = air_now
                    changed = True
                name = str(sm.get("title") or "").strip()
                if name and not scrape_nfo.is_default_season_title(name):
                    if name != title:
                        src["season_title"] = name
                        changed = True
                elif generic or "season_title" not in src:
                    src["season_title"] = ""
                    changed = True
        if air_now[:4].isdigit() and str(src.get("year") or "") != air_now[:4]:
            src["year"] = air_now[:4]
            changed = True
        if need_show:
            try:
                rows = scrape_tmdb.search_by_id("tv", tid)
            except Exception:
                rows = []
            if rows:
                src["show_title"] = rows[0].get("title") or ""
                src["show_plot"] = rows[0].get("overview") or ""
                changed = True
        sources[no_s] = src
    if not changed:
        return row
    row = dict(row)
    row["season_sources"] = sources
    return _put(row) or row


def _clear_split_override(row: dict) -> None:
    """关闭分季开关：清掉 S02 起（含特别篇）的季/集编辑和上传图片。"""
    ov = dict(row.get("override") or {})
    names = []
    seasons = dict(ov.get("seasons") or {})
    for key in list(seasons):
        try:
            if int(key) <= 1:
                continue
        except (TypeError, ValueError):
            pass
        s = seasons.pop(key, None) or {}
        if isinstance(s, dict) and s.get("poster_local"):
            names.append(s["poster_local"])
    if seasons:
        ov["seasons"] = seasons
    else:
        ov.pop("seasons", None)
    episodes = dict(ov.get("episodes") or {})
    for key in list(episodes):
        try:
            if int(str(key).split(":", 1)[0]) <= 1:
                continue
        except (TypeError, ValueError):
            pass
        e = episodes.pop(key, None) or {}
        if isinstance(e, dict) and e.get("still_local"):
            names.append(e["still_local"])
    if episodes:
        ov["episodes"] = episodes
    else:
        ov.pop("episodes", None)
    row["override"] = ov
    for name in names:
        p = scrape_override.local_path(name)
        if p:
            try:
                os.remove(p)
            except OSError:
                pass


def set_split(item: dict, split: bool, source_type="local", drive="",
              source_id="0") -> dict:
    """打开/关闭「分别刮削」开关（按作品保存）。

    关闭时清除所有后续季的独立来源和这些季的编辑，真正恢复默认；
    主季 S01 和主剧集信息不受影响。
    """
    row = get(item.get("path"), source_type, drive, source_id)
    if not row:
        if not int(item.get("tmdb_id") or 0):
            raise ValueError("请先匹配主季 TMDB")
        row = sync(item, source_type=source_type, drive=drive,
                   source_id=source_id)
    row["season_split"] = 1 if split else 0
    if not split:
        row["season_sources"] = {}
        # S00 逐集电影来源只在「分别刮削」下有效，关闭时一并清除。
        # 同时清掉这些集上由电影来源带出的编辑，真正恢复按主剧集刮削。
        movie_keys = set(row.get("episode_sources") or {})
        row["episode_sources"] = {}
        _clear_split_override(row)
        if movie_keys:
            ov = dict(row.get("override") or {})
            eps = dict(ov.get("episodes") or {})
            for key in movie_keys:
                eps.pop(key, None)
            if eps:
                ov["episodes"] = eps
            else:
                ov.pop("episodes", None)
            row["override"] = ov
    return _put(row)


def set_season_source(item: dict, local_season: int, tmdb_id=0,
                      tmdb_kind="tv", tmdb_season=1, title="", year="",
                      source_type="local", drive="", source_id="0") -> dict:
    """为某一本地季绑定独立的 TMDB 来源；tmdb_id=0 表示清除该季来源。

    来源季的季标题/简介/海报和每集元信息直接快照进 season_sources，
    不混进主条目的 seasons/episodes（避免跨剧季号冲突）。
    """
    no = int(local_season or 0)
    if no <= 1:
        raise ValueError("第 0 季和第一季跟随主剧集，不能单独匹配")
    row = get(item.get("path"), source_type, drive, source_id)
    if not row:
        if not int(item.get("tmdb_id") or 0):
            raise ValueError("请先匹配主季 TMDB")
        row = sync(item, source_type=source_type, drive=drive,
                   source_id=source_id)
    if str(row.get("kind") or "").lower() != "tv":
        raise ValueError("只有剧集支持分季匹配")
    sources = dict(row.get("season_sources") or {})
    if not int(tmdb_id or 0):
        sources.pop(str(no), None)
        row["season_sources"] = sources
        _drop_season_override(row, no)
        return _put(row)
    sno = int(tmdb_season or 1)
    sm = scrape_tmdb.season_meta(int(tmdb_id), sno)
    if not sm:
        raise ValueError("TMDB 没有这一季")
    # 来源剧本身的总简介/标题/年份：TMDB 有些季（如《灵魂摆渡·十年》第 1 季）
    # 季简介为空，生成 NFO 时用剧集总简介兜底，年份用季播出日期。
    show_title, show_plot = "", ""
    try:
        rows = scrape_tmdb.search_by_id("tv", int(tmdb_id))
        if rows:
            show_title = rows[0].get("title") or ""
            show_plot = rows[0].get("overview") or ""
    except Exception:
        pass
    eps = {}
    for e in sm.get("episodes") or []:
        ep = int(e.get("episode") or 0)
        if ep <= 0:
            continue
        eps[str(ep)] = {
            "title": e.get("title") or "",
            "plot": e.get("plot") or "",
            "aired": e.get("aired") or "",
            "runtime": int(e.get("runtime") or 0),
            "rating": float(e.get("rating") or 0),
            "still_path": e.get("still_path") or "",
        }
    air_date = str(sm.get("air_date") or "").strip()
    if not air_date:
        air_date = str((sm.get("episodes") or [{}])[0].get("aired") or "")
    # 季年份必须按这一季自己的首播日期取，不能沿用来源剧/第一季的年份
    season_year = air_date[:4] if len(air_date) >= 4 and air_date[:4].isdigit() else ""
    if not season_year:
        season_year = str(year or "")
    season_title = str(sm.get("title") or "").strip()
    if scrape_nfo.is_default_season_title(season_title):
        season_title = ""
    sources[str(no)] = {
        "tmdb_id": int(tmdb_id),
        "tmdb_kind": tmdb_kind or "tv",
        "tmdb_season": sno,
        "title": title or "",
        "year": season_year,
        "season_title": season_title,
        "plot": sm.get("plot") or "",
        "show_title": show_title,
        "show_plot": show_plot,
        "air_date": air_date,
        "poster_path": sm.get("poster_path") or "",
        "episodes": eps,
    }
    row["season_sources"] = sources
    row["season_split"] = 1
    _drop_season_override(row, no)
    return _put(row)


def _drop_episode_override(row: dict, no: int, ep: int) -> None:
    """给某一集重新绑定来源时，丢掉这一集的手动编辑，避免旧值挡住新元信息。"""
    ov = dict(row.get("override") or {})
    episodes = dict(ov.get("episodes") or {})
    episodes.pop("%d:%d" % (int(no), int(ep)), None)
    if episodes:
        ov["episodes"] = episodes
    else:
        ov.pop("episodes", None)
    deleted = [x for x in (ov.get("deleted_episodes") or [])
               if str(x) != "%d:%d" % (int(no), int(ep))]
    if deleted:
        ov["deleted_episodes"] = deleted
    else:
        ov.pop("deleted_episodes", None)
    row["override"] = ov


def _episode_source(row: dict, no: int, ep: int) -> dict | None:
    """S00 某一集绑定的 TMDB 电影来源（仅在分别刮削打开时生效）。"""
    try:
        no, ep = int(no), int(ep)
    except (TypeError, ValueError):
        return None
    if no != 0 or ep <= 0:
        return None
    if not int(row.get("season_split") or 0):
        return None
    src = (row.get("episode_sources") or {}).get("%d:%d" % (no, ep))
    return src if isinstance(src, dict) and int(src.get("tmdb_id") or 0) else None


def set_episode_source(item: dict, local_season: int, episode: int,
                       tmdb_id=0, source_title="", source_year="",
                       source_type="local", drive="", source_id="0") -> dict:
    """给 S00 的某一集绑定 TMDB 电影来源；tmdb_id=0 表示清除。

    电影条目的完整元信息快照进 episode_sources（不混进主条目的季/集），
    写 NFO 时按集取用。绑定/更换会覆盖这一集之前的手动编辑。
    """
    no = int(local_season or 0)
    ep = int(episode or 0)
    if no != 0:
        raise ValueError("只有第 0 季（特别篇）支持逐集匹配电影")
    if ep <= 0:
        raise ValueError("缺少集号")
    row = get(item.get("path"), source_type, drive, source_id)
    if not row:
        if not int(item.get("tmdb_id") or 0):
            raise ValueError("请先匹配主季 TMDB")
        row = sync(item, source_type=source_type, drive=drive,
                   source_id=source_id)
    if str(row.get("kind") or "").lower() != "tv":
        raise ValueError("只有剧集支持特别篇逐集匹配")
    sources = dict(row.get("episode_sources") or {})
    key = "%d:%d" % (no, ep)
    if not int(tmdb_id or 0):
        sources.pop(key, None)
        row["episode_sources"] = sources
        _drop_episode_override(row, no, ep)
        return _put(row)
    m = scrape_tmdb.movie_meta(int(tmdb_id))
    if not m:
        raise ValueError("TMDB 没有这部电影")
    backdrop = m.get("fanart_path") or ""
    still = backdrop or m.get("poster_path") or ""
    actors = []
    for i, a in enumerate(m.get("actors") or []):
        if not isinstance(a, dict) or not str(a.get("name") or "").strip():
            continue
        actors.append({
            "name": str(a.get("name") or "").strip(),
            "role": str(a.get("role") or "").strip(),
            "order": int(a.get("order") if a.get("order") is not None else i),
            "tmdb_id": int(a.get("tmdb_id") or 0),
            "profile": a.get("profile") or "",
        })
    sources[key] = {
        "tmdb_id": int(m.get("tmdb_id") or tmdb_id),
        "tmdb_kind": "movie",
        "title": str(m.get("title") or source_title or ""),
        "original_title": str(m.get("original_title") or ""),
        "year": str(m.get("year") or source_year or ""),
        "premiered": str(m.get("premiered") or ""),
        "plot": str(m.get("plot") or ""),
        "tagline": str(m.get("tagline") or ""),
        "runtime": int(m.get("runtime") or 0),
        "rating": float(m.get("rating") or 0),
        "votes": int(m.get("votes") or 0),
        "genres": list(m.get("genres") or []),
        "countries": list(m.get("countries") or []),
        "languages": list(m.get("languages") or []),
        "studios": list(m.get("studios") or []),
        "actors": actors,
        "directors": list(m.get("directors") or []),
        "writers": list(m.get("writers") or []),
        "certification": str(m.get("certification") or ""),
        "tags": list(m.get("tags") or []),
        "collection": str(m.get("collection") or ""),
        "trailer": str(m.get("trailer") or ""),
        "english_title": str(m.get("english_title") or ""),
        "poster_path": m.get("poster_path") or "",
        # 横版背景图作为这一集的剧照/缩略图
        "fanart_path": backdrop,
        "still_path": still,
        # 兼容现有集 NFO 字段
        "aired": str(m.get("premiered") or ""),
    }
    row["episode_sources"] = sources
    row["season_split"] = 1
    # 绑定即覆盖：清掉这一集旧的手动编辑和旧集快照
    _drop_episode_override(row, no, ep)
    eps = dict(row.get("episodes") or {})
    eps.pop(key, None)
    row["episodes"] = eps
    return _put(row)


def season_state(item: dict, source_type="local", drive="",
                 source_id="0") -> dict:
    """前端打开某部作品时读回开关和各季来源摘要。"""
    row = get(item.get("path"), source_type, drive, source_id)
    if not row:
        return {"split": 0, "sources": {}, "episodes": {}, "meta_id": 0}
    if (row.get("kind") or "") == "tv" and row.get("season_sources"):
        row = _refresh_season_sources(row)
    sources = {}
    for no, src in (row.get("season_sources") or {}).items():
        try:
            if int(no) <= 1:
                continue
        except (TypeError, ValueError):
            continue
        if not isinstance(src, dict) or not int(src.get("tmdb_id") or 0):
            continue
        sources[str(no)] = {
            "tmdb_id": int(src.get("tmdb_id") or 0),
            "tmdb_season": int(src.get("tmdb_season") or 1),
            "title": src.get("title") or "",
            "year": str(src.get("year") or ""),
        }
    episodes = {}
    if int(row.get("season_split") or 0):
        for key, src in (row.get("episode_sources") or {}).items():
            if not isinstance(src, dict) or not int(src.get("tmdb_id") or 0):
                continue
            try:
                no, ep = str(key).split(":", 1)
                if int(no) != 0 or int(ep) <= 0:
                    continue
            except (TypeError, ValueError):
                continue
            episodes[str(key)] = {
                "tmdb_id": int(src.get("tmdb_id") or 0),
                "title": src.get("title") or "",
                "year": str(src.get("year") or ""),
                "still": scrape_tmdb.image_url(src.get("still_path"), "w780"),
            }
    return {"split": int(row.get("season_split") or 0),
            "sources": sources, "episodes": episodes,
            "meta_id": int(row.get("id") or 0)}


def _local_map(item: dict, meta: dict) -> dict:
    nos = []
    for s in item.get("seasons") or []:
        try:
            nos.append(int(s.get("season") or 0))
        except (TypeError, ValueError):
            continue
    try:
        return scrape_tmdb.season_map_for(item.get("name") or "", meta, nos)
    except Exception:
        return {}


def _ensure_episodes(row: dict, item: dict, persist: bool = True) -> dict:
    """打开剧集编辑弹窗时补齐本地各季的集信息（只请求缺失的季）。

    persist=False 用于预览未采用的其它 TMDB 搜索结果：只补齐内存里的行，
    不写库，避免打开弹窗就把作品切换成该结果。
    """
    meta = row.get("meta") or {}
    if (row.get("kind") or "movie") != "tv" or not meta.get("tmdb_id"):
        return row
    seasons = row.setdefault("seasons", {})
    episodes = row.setdefault("episodes", {})
    smap = _local_map(item, meta)
    local_nos = []
    for s in item.get("seasons") or []:
        try:
            local_nos.append(int(s.get("season") or 0))
        except (TypeError, ValueError):
            continue
    need = []
    del_seasons = _deleted_seasons(row)
    for no in local_nos:
        if no in del_seasons:
            continue
        if _season_source(row, no):
            continue                      # 已单独绑定来源的季不拉主条目同号季
        if no == 0:
            # S00 的集已全部绑定电影时，不用再拉 TMDB 第 0 季
            local_eps = []
            src_season = next((s for s in (item.get("seasons") or [])
                               if int((s or {}).get("season") or 0) == 0), None)
            for ep in ((src_season or {}).get("episodes") or []):
                try:
                    e_no = int((ep or {}).get("episode") or 0)
                except (TypeError, ValueError):
                    e_no = 0
                if e_no > 0:
                    local_eps.append(e_no)
            if local_eps and all(_episode_source(row, 0, e) for e in local_eps):
                continue
        sno = int(smap.get(no, no))
        if sno in del_seasons:
            continue
        s_obj = seasons.get(str(sno)) or {}
        loaded = bool(s_obj.get("episodes_loaded"))
        ep_count = sum(1 for k in episodes if str(k).startswith(str(sno) + ":"))
        deleted = {str(x) for x in
                   ((row.get("override") or {}).get("deleted_episodes") or [])}
        del_count = sum(1 for k in deleted if k.startswith(str(sno) + ":"))
        # 标了已加载但一条集都没有，视为之前网络失败留下的坏数据，重拉；
        # TMDB 本来就没有集的季（episode_count=0）或整季被用户删掉时不重拉。
        if not loaded or (ep_count + del_count == 0
                          and int(s_obj.get("episode_count") or 0) != 0):
            need.append(sno)
    if not need:
        return row
    tmdb_id = int(meta.get("tmdb_id") or 0)

    def load(sno):
        try:
            return sno, scrape_tmdb.season_meta_for(meta, sno)
        except Exception as e:
            # TMDB 没有这一季（如本地 S00 但 TMDB 无特别篇）：标记为空季，
            # 否则每次预览都会把它当成缺失反复请求。
            if "没有这一季" in str(e):
                return sno, {"season": sno, "episodes": []}
            return sno, None

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(load, need))
    changed = False
    for sno, sm in results:
        if sm and _apply_season_meta(row, sno, sm):
            changed = True
    if not changed:
        return row
    if not persist:
        row = dict(row)
        row["seasons"] = seasons
        row["episodes"] = episodes
        return row
    return _put(row)


def override_with_titles(row: dict, item: dict) -> dict:
    """把表里的季/集标题合并进 override（预览/任务快照用）。"""
    meta = row.get("meta") or {}
    ov = dict(row.get("override") or {})
    smap = _local_map(item, meta)
    local_nos = []
    for s in item.get("seasons") or []:
        try:
            local_nos.append(int(s.get("season") or 0))
        except (TypeError, ValueError):
            continue
    out_s = dict(ov.get("seasons") or {})
    out_e = dict(ov.get("episodes") or {})
    del_seasons = _deleted_seasons(row)
    for no in local_nos:
        if no in del_seasons:
            continue
        src = _season_source(row, no)
        if src:
            cur = dict(out_s.get(str(no)) or {})
            # 编辑优先：override 里已有值时不覆盖
            if src.get("season_title") and not cur.get("title"):
                cur["title"] = source_season_title(src, no)
            if source_season_plot(src) and not cur.get("plot"):
                cur["plot"] = source_season_plot(src)
            if cur:
                out_s[str(no)] = cur
            continue
        sno = int(smap.get(no, no))
        s = (row.get("seasons") or {}).get(str(sno)) or {}
        cur = dict(out_s.get(str(no)) or {})
        if s.get("title") and not cur.get("title"):
            cur["title"] = s["title"]
        if s.get("plot") and not cur.get("plot"):
            cur["plot"] = s["plot"]
        if cur:
            out_s[str(no)] = cur
    for no in local_nos:
        if no in del_seasons:
            continue
        src = _season_source(row, no)
        if not src:
            continue
        for ep_no, e in (src.get("episodes") or {}).items():
            k2 = "%d:%s" % (no, ep_no)
            cur = dict(out_e.get(k2) or {})
            # 编辑优先：已有值保留，只补空
            cur["title"] = cur.get("title") or e.get("title") or ""
            cur["plot"] = cur.get("plot") or e.get("plot") or ""
            cur["aired"] = cur.get("aired") or e.get("aired") or ""
            cur["rating"] = cur.get("rating") or e.get("rating") or 0
            if cur:
                out_e[k2] = cur
    # S00 逐集绑定的 TMDB 电影：标题/简介/日期/评分/时长补进预览和任务快照
    for key, e in (row.get("episode_sources") or {}).items():
        try:
            no, ep_no = str(key).split(":", 1)
            no, ep_no = int(no), int(ep_no)
        except (TypeError, ValueError):
            continue
        if no not in local_nos or no in del_seasons:
            continue
        if not _episode_source(row, no, ep_no):
            continue
        cur = dict(out_e.get(key) or {})
        cur["title"] = cur.get("title") or e.get("title") or ""
        cur["plot"] = cur.get("plot") or e.get("plot") or ""
        cur["aired"] = cur.get("aired") or e.get("aired") or ""
        cur["rating"] = cur.get("rating") or e.get("rating") or 0
        cur["runtime"] = cur.get("runtime") or e.get("runtime") or 0
        out_e[key] = cur
    for key, e in (row.get("episodes") or {}).items():
        try:
            sno, ep_no = key.split(":", 1)
            sno, ep_no = int(sno), int(ep_no)
        except (TypeError, ValueError):
            continue
        local = None
        for no in local_nos:
            if int(smap.get(no, no)) == sno:
                local = no
                break
        if local is None:
            continue
        if local in del_seasons or sno in del_seasons:
            continue
        if _season_source(row, local):
            continue
        if _episode_source(row, local, ep_no):
            continue
        k2 = "%d:%s" % (local, ep_no)
        cur = dict(out_e.get(k2) or {})
        # 编辑优先：已有值保留，只补空
        cur["title"] = cur.get("title") or e.get("title") or ""
        cur["plot"] = cur.get("plot") or e.get("plot") or ""
        cur["aired"] = cur.get("aired") or e.get("aired") or ""
        cur["rating"] = cur.get("rating") or e.get("rating") or 0
        if cur:
            out_e[k2] = cur
    if out_s:
        ov["seasons"] = out_s
    if out_e:
        ov["episodes"] = out_e
    return ov


def _preview_row(item: dict, pid: int, cur: dict | None = None) -> dict:
    """按另一条 TMDB 搜索结果构造内存行（不写库），用于编辑弹窗预览。"""
    kind = "tv" if str(item.get("kind") or "").lower() == "tv" else "movie"
    meta = (scrape_tmdb.tv_meta(pid) if kind == "tv"
            else scrape_tmdb.movie_meta(pid))
    if not meta:
        raise ValueError("TMDB 没有这个条目")
    variants = (cur or {}).get("variants") or {}
    ov = variants.get(str(int(pid)))
    if not isinstance(ov, dict):
        ov = dict(item.get("override") or {})
    return {
        "source_type": item.get("source_type") or "local",
        "drive": item.get("drive") or "",
        "source_id": item.get("source_id") or "0",
        "path": item.get("path") or "",
        "kind": kind,
        "tmdb_id": int(pid),
        "tmdb_kind": item.get("tmdb_kind") or kind,
        "name": meta.get("title") or item.get("name") or "",
        "year": str(meta.get("year") or item.get("year") or ""),
        "meta": meta,
        "seasons": _seasons_from_meta(meta) if kind == "tv" else {},
        "episodes": {},
        "season_split": 0,
        "season_sources": {},
        "episode_sources": {},
        "override": ov,
        "variants": variants,
        "id": 0,
    }


def detail(item: dict, reset: bool = False, meta_id: int = 0,
           preview: bool = False) -> dict:
    source_type = item.get("source_type") or "local"
    drive = item.get("drive") or ""
    source_id = item.get("source_id") or "0"
    row = get_by_id(meta_id) if meta_id else None
    if not row:
        row = get(item.get("path"), source_type, drive, source_id)
    if reset:
        base = item
        if row:
            base = {"path": row.get("path") or item.get("path"),
                    "kind": row.get("kind") or item.get("kind"),
                    "tmdb_id": row.get("tmdb_id") or item.get("tmdb_id"),
                    "tmdb_kind": row.get("tmdb_kind") or "",
                    "name": item.get("name") or row.get("name"),
                    "year": row.get("year") or item.get("year")}
            source_type = row.get("source_type") or source_type
            drive = row.get("drive") or drive
            source_id = row.get("source_id") or source_id
        row = sync(base, reset=True, source_type=source_type,
                   drive=drive, source_id=source_id)
        # 「恢复 TMDB 原始信息」同时丢掉这条结果自己的编辑
        variants = dict((row or {}).get("variants") or {})
        try:
            vid = str(int((row or {}).get("tmdb_id") or 0))
        except (TypeError, ValueError):
            vid = "0"
        if vid != "0" and vid in variants:
            variants.pop(vid, None)
            row["variants"] = variants
            row = _put(row)
    elif preview:
        pid = int(item.get("tmdb_id") or 0)
        if pid and (not row or int(row.get("tmdb_id") or 0) != pid):
            row = _preview_row(item, pid, row)
    elif not row:
        row = sync(item, source_type=source_type, drive=drive,
                   source_id=source_id)
    elif int(row.get("tmdb_id") or 0) != int(item.get("tmdb_id") or 0):
        row = sync(item, source_type=source_type, drive=drive,
                   source_id=source_id)
    if (row.get("kind") or "") == "tv":
        row = _refresh_season_sources(row)
    # 转存/电影任务还没有本地文件结构：按 TMDB 的季列表展示全部季
    if not item.get("seasons") and (row.get("kind") or "") == "tv":
        item = dict(item)
        item["seasons"] = [
            {"season": int(s.get("season") or 0)}
            for s in ((row.get("meta") or {}).get("seasons") or [])
            if int(s.get("season") or 0) >= 0]
    row = _ensure_episodes(row, item, persist=not preview)
    # 草稿里的编辑可能还没写回表（例如重新扫描后表被清理/重建）：
    # 表里没有 override 时用请求带来的草稿编辑，避免编辑弹窗退回 TMDB 原始数据。
    item_ov = item.get("override") or {}
    if item_ov and not reset and not (row.get("override") or {}):
        row = dict(row)
        row["override"] = item_ov
    meta = row.get("meta") or {}
    ov = override_with_titles(row, item)
    fields = effective_meta(meta, ov)
    fields["actors"] = [
        _actor_field(a, i) for i, a in enumerate(fields.get("actors") or [])
        if (a.get("name") if isinstance(a, dict) else a)
    ]
    smap = _local_map(item, meta)
    del_seasons = _deleted_seasons(row)
    seasons = {}
    bound = set()
    for no in (item.get("seasons") or []):
        try:
            local = int(no.get("season") if isinstance(no, dict) else no)
        except (TypeError, ValueError):
            continue
        sno = int(smap.get(local, local))
        if local in del_seasons or sno in del_seasons:
            continue
        src = _season_source(row, local)
        if src:
            bound.add(local)
            seasons[str(local)] = {
                "title": source_season_title(src, local),
                "plot": source_season_plot(src),
                "poster": scrape_tmdb.image_url(src.get("poster_path"), "w342"),
            }
            continue
        s = (row.get("seasons") or {}).get(str(sno)) or {}
        seasons[str(local)] = {
            "title": s.get("title") or "",
            "plot": s.get("plot") or "",
            "poster": scrape_tmdb.image_url(s.get("poster_path"), "w342"),
        }
    episodes = {}
    for local in sorted(bound):
        src = _season_source(row, local) or {}
        for ep_str, e in (src.get("episodes") or {}).items():
            try:
                ep_no = int(ep_str)
            except (TypeError, ValueError):
                continue
            episodes["%d:%d" % (local, ep_no)] = {
                "title": e.get("title") or "",
                "plot": e.get("plot") or "",
                "aired": e.get("aired") or "",
                "rating": e.get("rating") or 0,
                "runtime": e.get("runtime") or 0,
                "still": scrape_tmdb.image_url(e.get("still_path"), "w300"),
            }
    local_set = set()
    for no in (item.get("seasons") or []):
        try:
            local_set.add(int(no.get("season") if isinstance(no, dict) else no))
        except (TypeError, ValueError):
            continue
    ep_sources = {}
    for key, e in (row.get("episode_sources") or {}).items():
        try:
            no, ep_no = str(key).split(":", 1)
            no, ep_no = int(no), int(ep_no)
        except (TypeError, ValueError):
            continue
        if no not in local_set or no in del_seasons or not _episode_source(row, no, ep_no):
            continue
        ep_sources[key] = {
            "tmdb_id": int(e.get("tmdb_id") or 0),
            "title": e.get("title") or "",
            "year": str(e.get("year") or ""),
            "still": scrape_tmdb.image_url(e.get("still_path"), "w780"),
        }
        episodes[key] = {
            "title": e.get("title") or "",
            "plot": e.get("plot") or "",
            "aired": e.get("aired") or e.get("premiered") or "",
            "rating": e.get("rating") or 0,
            "runtime": e.get("runtime") or 0,
            "still": scrape_tmdb.image_url(e.get("still_path"), "w780"),
            "movie": 1,
        }
    for key, e in (row.get("episodes") or {}).items():
        try:
            sno, ep_no = key.split(":", 1)
            sno, ep_no = int(sno), int(ep_no)
        except (TypeError, ValueError):
            continue
        local = None
        for no in (item.get("seasons") or []):
            ln = int(no.get("season") if isinstance(no, dict) else no)
            if int(smap.get(ln, ln)) == sno:
                local = ln
                break
        if local is None or local in bound or local in del_seasons:
            continue
        if _episode_source(row, local, ep_no):
            continue
        k2 = "%d:%d" % (local, ep_no)
        episodes[k2] = {
            "title": e.get("title") or "",
            "plot": e.get("plot") or "",
            "aired": e.get("aired") or "",
            "rating": e.get("rating") or 0,
            "runtime": e.get("runtime") or 0,
            "still": scrape_tmdb.image_url(e.get("still_path"), "w300"),
        }
    return {
        "id": row.get("id"),
        "fields": fields,
        "seasons": seasons,
        "episodes": episodes,
        "override": ov,
        "season_split": int(row.get("season_split") or 0),
        "season_sources": season_state(item, source_type, drive, source_id)["sources"],
        "episode_sources": ep_sources,
        "poster": scrape_tmdb.image_url(meta.get("poster_path"), "w342"),
        "fanart": scrape_tmdb.image_url(meta.get("fanart_path"), "w1280"),
    }


def save(item: dict, fields: dict | None, seasons: dict | None,
         episodes: dict | None, override: dict | None,
         meta_id: int = 0, deleted_episodes: list | None = None,
         deleted_seasons: list | None = None) -> dict:
    source_type = item.get("source_type") or "local"
    drive = item.get("drive") or ""
    source_id = item.get("source_id") or "0"
    row = get_by_id(meta_id) if meta_id else None
    if not row:
        row = get(item.get("path"), source_type, drive, source_id)
    # 在另一条 TMDB 搜索结果的编辑弹窗里点保存：作品切换成该结果，
    # 旧结果自己的编辑留在 variants 里（切回去还能显示）。
    if row and int(row.get("tmdb_id") or 0) != int(item.get("tmdb_id") or 0):
        row = sync(item, override=override, source_type=source_type,
                   drive=drive, source_id=source_id)
    if not row:
        row = sync(item, override=override, source_type=source_type,
                   drive=drive, source_id=source_id)
    meta = row.get("meta") or {}
    for key, value in (fields or {}).items():
        if key not in _MAIN_FIELDS or value is None:
            continue
        if key == "actors":
            base = [a.get("name") for a in (meta.get("actors") or [])
                    if isinstance(a, dict) and a.get("name")]
            if _same(value, base):
                continue
        meta[key] = value
    row["meta"] = meta
    # 删除集：从表 episodes、override 和分季来源里一起移除，
    # 避免 TMDB 多出的集再次出现
    deletes = []
    for key in (deleted_episodes or []):
        key = str(key or "").strip()
        parts = key.split(":", 1)
        if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
            deletes.append(key)
    if deletes:
        cur_eps = dict(row.get("episodes") or {})
        ov_now = dict(row.get("override") or {})
        ov_eps = dict(ov_now.get("episodes") or {})
        src_all = dict(row.get("season_sources") or {})
        ep_src_all = dict(row.get("episode_sources") or {})
        for key in deletes:
            cur_eps.pop(key, None)
            ov_eps.pop(key, None)
            ep_src_all.pop(key, None)
            no_s, ep_s = key.split(":", 1)
            src = _season_source(row, int(no_s))
            if src:
                eps = dict(src.get("episodes") or {})
                eps.pop(ep_s, None)
                src["episodes"] = eps
                src_all[no_s] = src
        row["episodes"] = cur_eps
        row["season_sources"] = src_all
        row["episode_sources"] = ep_src_all
        if ov_eps:
            ov_now["episodes"] = ov_eps
        else:
            ov_now.pop("episodes", None)
        row["override"] = ov_now
    # 删除整季：清掉该季的季快照、集记录和分季来源，记住季号避免 TMDB 再补回来
    season_deletes = []
    for x in (deleted_seasons or []):
        try:
            n = int(x)
        except (TypeError, ValueError):
            continue
        if n >= 0:
            season_deletes.append(n)
    season_deletes = sorted(set(season_deletes))
    if season_deletes:
        smap0 = _local_map(item, meta)
        del_keys = set()
        for n in season_deletes:
            del_keys.add(str(n))
            try:
                del_keys.add(str(int(smap0.get(n, n))))
            except (TypeError, ValueError):
                del_keys.add(str(n))
        prefixes = tuple(k + ":" for k in del_keys)
        row["seasons"] = {
            k: v for k, v in (row.get("seasons") or {}).items()
            if str(k) not in del_keys}
        row["episodes"] = {
            k: v for k, v in (row.get("episodes") or {}).items()
            if not str(k).startswith(prefixes)}
        src_all = dict(row.get("season_sources") or {})
        ep_src_all = {k: v for k, v in (row.get("episode_sources") or {}).items()
                      if str(k).split(":", 1)[0] not in del_keys}
        for n in season_deletes:
            src_all.pop(str(n), None)
        row["season_sources"] = src_all
        row["episode_sources"] = ep_src_all
        ov_now = dict(row.get("override") or {})
        ov_s = {k: v for k, v in (ov_now.get("seasons") or {}).items()
                if str(k) not in del_keys}
        if ov_s:
            ov_now["seasons"] = ov_s
        else:
            ov_now.pop("seasons", None)
        ov_e = {k: v for k, v in (ov_now.get("episodes") or {}).items()
                if not str(k).startswith(prefixes)}
        if ov_e:
            ov_now["episodes"] = ov_e
        else:
            ov_now.pop("episodes", None)
        row["override"] = ov_now
    smap = _local_map(item, meta)
    ov = dict(override or {})
    sources = dict(row.get("season_sources") or {})
    if seasons:
        cur = row.get("seasons") or {}
        for no_str, sf in seasons.items():
            try:
                no = int(no_str)
            except (TypeError, ValueError):
                continue
            src = _season_source(row, no)
            if src:
                for key in ("title", "plot"):
                    if key in (sf or {}):
                        val = (sf or {}).get(key) or ""
                        field = "season_title" if key == "title" else "plot"
                        # 空值不覆盖已有的非空编辑（防止空渲染回写把手改抹掉）
                        if val or not src.get(field):
                            src[field] = val
                sources[str(no)] = src
                continue
            sno = int(smap.get(no, no))
            s = dict(cur.get(str(sno)) or {})
            for key in ("title", "plot"):
                if key in (sf or {}):
                    val = (sf or {}).get(key) or ""
                    if val or not s.get(key):
                        s[key] = val
            cur[str(sno)] = s
        row["seasons"] = cur
    if episodes:
        cur = row.get("episodes") or {}
        ov_eps = dict(ov.get("episodes") or {})
        for key, ef in episodes.items():
            try:
                no_s, ep_s = str(key).split(":", 1)
                no, ep = int(no_s), int(ep_s)
            except (TypeError, ValueError):
                continue
            # S00 已绑定电影来源的集：编辑写进 override，写盘时覆盖电影快照，
            # 不写进主条目集快照（否则会被逐集电影来源盖住）
            if _episode_source(row, no, ep):
                k = "%d:%d" % (no, ep)
                e = dict(ov_eps.get(k) or {})
                for key2 in ("title", "plot", "aired", "rating", "runtime"):
                    if key2 in (ef or {}):
                        e[key2] = (ef or {}).get(key2)
                ov_eps[k] = e
                continue
            src = _season_source(row, no)
            if src:
                eps = dict(src.get("episodes") or {})
                e = dict(eps.get(str(ep)) or {})
                for key2 in ("title", "plot", "aired", "rating", "runtime"):
                    if key2 in (ef or {}):
                        e[key2] = (ef or {}).get(key2)
                eps[str(ep)] = e
                src["episodes"] = eps
                sources[str(no)] = src
                continue
            sno = int(smap.get(no, no))
            e = dict(cur.get("%d:%d" % (sno, ep)) or {})
            for key2 in ("title", "plot", "aired", "rating", "runtime"):
                if key2 in (ef or {}):
                    e[key2] = (ef or {}).get(key2)
            cur["%d:%d" % (sno, ep)] = e
        row["episodes"] = cur
        if ov_eps:
            ov["episodes"] = ov_eps
    row["season_sources"] = sources
    ov.pop("nfo_key", None)
    ov = strip_unchanged(ov, meta)
    if deletes and "deleted_episodes" not in ov:
        ov["deleted_episodes"] = deletes
    if season_deletes:
        merged = set(season_deletes)
        for x in (ov.get("deleted_seasons") or []):
            try:
                n = int(x)
            except (TypeError, ValueError):
                continue
            if n >= 0:
                merged.add(n)
        ov["deleted_seasons"] = sorted(merged)
        del_keys = {str(n) for n in merged}
        if ov.get("seasons"):
            kept = {k: v for k, v in ov["seasons"].items()
                    if str(k) not in del_keys}
            if kept:
                ov["seasons"] = kept
            else:
                ov.pop("seasons", None)
        if ov.get("episodes"):
            prefixes = tuple(k + ":" for k in del_keys)
            kept = {k: v for k, v in ov["episodes"].items()
                    if not str(k).startswith(prefixes)}
            if kept:
                ov["episodes"] = kept
            else:
                ov.pop("episodes", None)
        extras = []
        for x in (ov.get("extra_seasons") or []):
            try:
                n = int(x)
            except (TypeError, ValueError):
                continue
            if n not in merged:
                extras.append(n)
        if extras:
            ov["extra_seasons"] = extras
        else:
            ov.pop("extra_seasons", None)
    row["override"] = ov
    row["name"] = meta.get("title") or row.get("name") or ""
    row["year"] = str(meta.get("year") or row.get("year") or "")
    # 这条 TMDB 搜索结果自己的编辑单独留一份，切到别的结果再切回来不丢
    try:
        vid = str(int(row.get("tmdb_id") or 0))
        if vid != "0":
            variants = dict(row.get("variants") or {})
            variants[vid] = ov
            row["variants"] = variants
    except (TypeError, ValueError):
        pass
    saved = _put(row)
    # 手动编辑过的集写入标记表：刮削/追溯命中即跳过（按 TMDB 作品全局）
    try:
        tid = int(row.get("tmdb_id") or 0)
        if tid > 0:
            mark_ov = dict(ov)
            mark_eps = {}
            for key, value in (ov.get("episodes") or {}).items():
                parts = str(key).split(":", 1)
                if (len(parts) == 2 and parts[0].strip().isdigit()
                        and parts[1].strip().isdigit()):
                    no = int(parts[0])
                    ep = int(parts[1])
                    sno = int(smap.get(no, no))
                    mark_eps["%d:%d" % (sno, ep)] = value
                else:
                    mark_eps[str(key)] = value
            mark_ov["episodes"] = mark_eps
            mark_del = []
            for key in (ov.get("deleted_episodes") or []):
                parts = str(key).split(":", 1)
                if (len(parts) == 2 and parts[0].strip().isdigit()
                        and parts[1].strip().isdigit()):
                    no = int(parts[0])
                    ep = int(parts[1])
                    mark_del.append("%d:%d" % (int(smap.get(no, no)), ep))
                else:
                    mark_del.append(str(key))
            mark_ov["deleted_episodes"] = mark_del
            db.sync_scrape_manual_marks(
                tid, (saved or row).get("id") or meta_id, mark_ov,
                source="edit")
    except Exception:
        pass
    return {"id": saved.get("id") if saved else row.get("id"),
            "override": ov}


def ensure(item: dict, source_type="local", drive="", source_id="0") -> dict | None:
    """读取表记录；没有或 TMDB 变了就按 TMDB 建立（预览/建任务时自动补齐）。"""
    path = item.get("path") or ""
    row = get(path, source_type, drive, source_id)
    if row and int(row.get("tmdb_id") or 0) == int(item.get("tmdb_id") or 0):
        return row
    if not int(item.get("tmdb_id") or 0):
        return row
    return sync(item, source_type=source_type, drive=drive,
                source_id=source_id)


def ensure_episodes(item: dict, source_type="local", drive="",
                    source_id="0") -> dict | None:
    """计划/建任务阶段预热：补齐本地各季的 TMDB 季集详情。

    已经 episodes_loaded 的季会跳过，不会重复请求。
    """
    row = ensure(item, source_type=source_type, drive=drive,
                 source_id=source_id)
    if not row:
        return None
    if (row.get("kind") or "") == "tv":
        row = _ensure_episodes(row, item)
    return row


def snapshot(item: dict, source_type="local", drive="", source_id="0") -> dict | None:
    """创建任务时把表记录快照进任务；整理改名后仍以快照为准。"""
    row = get(item.get("path"), source_type, drive, source_id)
    if not row:
        return None
    if int(row.get("tmdb_id") or 0) != int(item.get("tmdb_id") or 0):
        return None
    if (row.get("kind") or "") == "tv" and row.get("season_sources"):
        row = _refresh_season_sources(row)
    meta = effective_meta(row.get("meta") or {}, row.get("override") or {})
    meta["seasons_meta"] = row.get("seasons") or {}
    meta["episodes_meta"] = row.get("episodes") or {}
    if (row.get("kind") or "") == "tv":
        meta["season_split"] = int(row.get("season_split") or 0)
        meta["season_sources"] = row.get("season_sources") or {}
        meta["episode_sources"] = (row.get("episode_sources") or {}
                                   if int(row.get("season_split") or 0) else {})
    ov = override_with_titles(row, item)
    return {"id": row.get("id"), "meta": meta, "override": ov}
