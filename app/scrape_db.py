"""刮削中心数据库读写。

表结构在 db.SCHEMA 中创建（scrape_tasks / scrape_items / scrape_logs）。
"""
from __future__ import annotations

import json
import time

from . import db

_TASK_FIELDS = {
    "name", "source_type", "drive", "source_id", "source_path", "kind",
    "category", "auto_rename", "plan_token", "status", "overwrite",
    "include_thumb", "items_total", "items_done",
    "items_failed", "updated_at", "scanned_at", "error",
}

_ITEM_FIELDS = {
    "kind", "path", "file_id", "parent_id", "name", "year", "group_name", "variant",
    "season_count", "episode_count", "seasons_json", "match_status", "tmdb_id",
    "tmdb_kind", "tmdb_title", "tmdb_year", "meta_json", "poster_url",
    "status", "generated", "failed", "error", "sort", "override_json",
    "meta_id", "season_split", "season_sources_json", "organized",
}


def _row(r):
    if not r:
        return None
    d = dict(r)
    for key in ("seasons_json", "meta_json", "season_sources_json"):
        if key in d and isinstance(d[key], str):
            try:
                d[key] = json.loads(d[key]) if d[key] else ([] if key == "seasons_json" else {})
            except Exception:
                d[key] = [] if key == "seasons_json" else {}
    # 便捷别名：writer 直接读 item["seasons"]
    if "seasons_json" in d:
        d["seasons"] = d["seasons_json"]
    if "meta_json" in d:
        d["meta"] = d["meta_json"]
    if "season_sources_json" in d:
        d["season_sources"] = d["season_sources_json"]
    if "season_split" in d:
        d["season_split"] = int(d["season_split"] or 0)
    if "override_json" in d:
        if isinstance(d["override_json"], str):
            try:
                d["override_json"] = json.loads(d["override_json"] or "{}")
            except Exception:
                d["override_json"] = {}
        d["override"] = d["override_json"]
        d["meta_override"] = d["override_json"]
    if "group_name" in d:
        d["group"] = d["group_name"]
    return d


def create_task(name, source_type="local", drive="", source_id="0",
                source_path="", kind="auto", overwrite=1,
                include_thumb=1, category="tv", auto_rename=0,
                plan_token="") -> int:
    now = time.time()
    with db._LOCK:
        c = db.get_conn()
        cur = c.execute(
            "INSERT INTO scrape_tasks(name,source_type,drive,source_id,"
            "source_path,kind,category,status,overwrite,include_thumb,"
            "auto_rename,plan_token,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (str(name or "").strip(), source_type, drive, str(source_id or "0"),
             source_path, kind, category or "tv", "pending",
             1 if overwrite else 0, 1 if include_thumb else 0,
             1 if auto_rename else 0, str(plan_token or ""), now, now))
        c.commit()
        return int(cur.lastrowid)


def get_task(task_id) -> dict | None:
    c = db.get_conn()
    return _row(c.execute("SELECT * FROM scrape_tasks WHERE id=?",
                          (int(task_id),)).fetchone())


def list_tasks() -> list:
    c = db.get_conn()
    rows = c.execute("SELECT * FROM scrape_tasks ORDER BY id DESC").fetchall()
    return [_row(r) for r in rows]


def update_task(task_id, **fields):
    kv = {k: v for k, v in fields.items() if k in _TASK_FIELDS}
    if not kv:
        return
    kv.setdefault("updated_at", time.time())
    cols = ", ".join(k + "=?" for k in kv)
    with db._LOCK:
        c = db.get_conn()
        c.execute("UPDATE scrape_tasks SET " + cols + " WHERE id=?",
                  tuple(kv.values()) + (int(task_id),))
        c.commit()


def delete_task(task_id) -> None:
    task = get_task(task_id) or {}
    with db._LOCK:
        c = db.get_conn()
        if task.get("plan_token"):
            c.execute("DELETE FROM scrape_rename_plans WHERE token=?",
                      (str(task["plan_token"]),))
        # 删除任务时一并清理匹配元信息表和上传海报缓存
        try:
            from . import scrape_override
            rows = c.execute(
                "SELECT meta_id, override_json FROM scrape_items WHERE task_id=?",
                (int(task_id),)).fetchall()
            meta_ids = [int(r["meta_id"] or 0) for r in rows]
            for r in rows:
                try:
                    scrape_override.cleanup_item(r["override_json"])
                except Exception:
                    pass
            meta_ids = [x for x in meta_ids if x > 0]
            if meta_ids:
                # 任务终结：连同本地图片缓存一起删除，避免目录越滚越大
                try:
                    from . import scrape_cache
                    for mid in set(meta_ids):
                        scrape_cache.delete(mid)
                except Exception:
                    pass
                c.execute("DELETE FROM scrape_meta WHERE id IN (%s)"
                          % ",".join("?" * len(meta_ids)), tuple(meta_ids))
        except Exception:
            pass
        # 重建任务 = 本次刮削终结：向导草稿一并清空，不保留过往记录
        c.execute("DELETE FROM scrape_draft WHERE key='current'")
        c.execute("DELETE FROM scrape_files WHERE task_id=?", (int(task_id),))
        c.execute("DELETE FROM scrape_renames WHERE task_id=?", (int(task_id),))
        c.execute("DELETE FROM scrape_items WHERE task_id=?", (int(task_id),))
        c.execute("DELETE FROM scrape_logs WHERE task_id=?", (int(task_id),))
        c.execute("DELETE FROM scrape_tasks WHERE id=?", (int(task_id),))
        c.commit()


def add_items(task_id, items: list) -> list[int]:
    """items 为扫描结果字典列表，写入 scrape_items 并返回 id 列表。"""
    ids = []
    now = time.time()
    with db._LOCK:
        c = db.get_conn()
        for i, it in enumerate(items or []):
            seasons = it.get("seasons") or []
            meta_json = it.get("meta_json") or {}
            if not isinstance(meta_json, str):
                meta_json = json.dumps(meta_json, ensure_ascii=False)
            override_json = (it.get("override_json") or it.get("meta_override")
                             or it.get("override") or {})
            if not isinstance(override_json, str):
                override_json = json.dumps(override_json, ensure_ascii=False)
            season_sources = (it.get("season_sources")
                              or it.get("season_sources_json") or {})
            if not isinstance(season_sources, str):
                season_sources = json.dumps(season_sources, ensure_ascii=False)
            cur = c.execute(
                "INSERT INTO scrape_items(task_id,kind,path,file_id,parent_id,"
                "name,year,group_name,variant,season_count,episode_count,seasons_json,"
                "status,sort,override_json,meta_json,meta_id,season_split,"
                "season_sources_json) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (int(task_id), it.get("kind") or "movie",
                 it.get("path") or "", it.get("file_id") or "",
                 it.get("parent_id") or "",
                 it.get("name") or "", it.get("year") or "",
                 it.get("group") or it.get("group_name") or "",
                 it.get("variant") or "",
                 int(it.get("season_count") or 0),
                 int(it.get("episode_count") or 0),
                 json.dumps(seasons, ensure_ascii=False),
                 "pending", i, override_json, meta_json,
                 int(it.get("meta_id") or 0),
                 1 if int(it.get("season_split") or 0) else 0,
                 season_sources))
            ids.append(int(cur.lastrowid))
        n = len(ids)
        c.execute(
            "UPDATE scrape_tasks SET items_total=?, updated_at=? WHERE id=?",
            (n, now, int(task_id)))
        c.commit()
    return ids


def list_items(task_id) -> list:
    c = db.get_conn()
    rows = c.execute(
        "SELECT * FROM scrape_items WHERE task_id=? ORDER BY sort, id",
        (int(task_id),)).fetchall()
    return [_row(r) for r in rows]


def get_item(item_id) -> dict | None:
    c = db.get_conn()
    return _row(c.execute("SELECT * FROM scrape_items WHERE id=?",
                          (int(item_id),)).fetchone())


def update_item(item_id, **fields):
    kv = {k: v for k, v in fields.items() if k in _ITEM_FIELDS}
    if not kv:
        return
    for key in ("meta_json", "seasons_json", "season_sources_json"):
        if key in kv and not isinstance(kv[key], str):
            kv[key] = json.dumps(kv[key], ensure_ascii=False)
    cols = ", ".join(k + "=?" for k in kv)
    with db._LOCK:
        c = db.get_conn()
        c.execute("UPDATE scrape_items SET " + cols + " WHERE id=?",
                  tuple(kv.values()) + (int(item_id),))
        c.commit()


def bind_item(item_id, tmdb_id, tmdb_kind, tmdb_title="", tmdb_year="",
              poster_url="", meta: dict | None = None):
    fields = dict(
        match_status="bound",
        tmdb_id=int(tmdb_id or 0),
        tmdb_kind=tmdb_kind or "",
        tmdb_title=tmdb_title or "",
        tmdb_year=str(tmdb_year or ""),
        poster_url=poster_url or "",
    )
    # 没传 meta 时不要覆盖 add_items 写入的表快照（否则会变成 {}）
    if meta is not None:
        fields["meta_json"] = json.dumps(meta or {}, ensure_ascii=False)
    update_item(item_id, **fields)


def add_log(task_id, level, step, message, item_id=0):
    with db._LOCK:
        c = db.get_conn()
        c.execute(
            "INSERT INTO scrape_logs(task_id,item_id,ts,level,step,message) "
            "VALUES(?,?,?,?,?,?)",
            (int(task_id), int(item_id or 0), time.time(),
             level or "info", step or "", str(message or "")))
        c.commit()


_LOG_FILTER_SQL = {
    "ok": "level='info'",
    "fail": "level IN ('error','warn')",
}


def list_logs_page(task_id, kind="all", page=1, size=50) -> dict:
    """分页取日志：kind = all|ok|fail，返回条目 + 分页信息 + 三个标签的数量。"""
    tid = int(task_id)
    size = max(1, min(200, int(size or 50)))
    page = max(1, int(page or 1))
    where = "task_id=?"
    args = [tid]
    cond = _LOG_FILTER_SQL.get(str(kind or "all"))
    if cond:
        where += " AND " + cond
    c = db.get_conn()
    total = int(c.execute("SELECT COUNT(1) FROM scrape_logs WHERE " + where,
                          tuple(args)).fetchone()[0] or 0)
    pages = max(1, (total + size - 1) // size)
    page = min(page, pages)
    rows = c.execute(
        "SELECT * FROM scrape_logs WHERE " + where +
        " ORDER BY id ASC LIMIT ? OFFSET ?",
        tuple(args) + (size, (page - 1) * size)).fetchall()
    counts = {}
    for name, cond_sql in (("all", "1=1"), ("ok", _LOG_FILTER_SQL["ok"]),
                           ("fail", _LOG_FILTER_SQL["fail"])):
        counts[name] = int(c.execute(
            "SELECT COUNT(1) FROM scrape_logs WHERE task_id=? AND " + cond_sql,
            (tid,)).fetchone()[0] or 0)
    return {"logs": [dict(r) for r in rows], "total": total,
            "page": page, "pages": pages, "size": size, "counts": counts}


def list_logs(task_id, limit=300) -> list:
    c = db.get_conn()
    rows = c.execute(
        "SELECT * FROM scrape_logs WHERE task_id=? ORDER BY id DESC LIMIT ?",
        (int(task_id), int(limit))).fetchall()
    return [dict(r) for r in reversed(rows)]


def refresh_counts(task_id) -> dict:
    with db._LOCK:
        c = db.get_conn()
        rows = c.execute(
            "SELECT status, COUNT(*) n, SUM(generated) g, SUM(failed) f "
            "FROM scrape_items WHERE task_id=? GROUP BY status",
            (int(task_id),)).fetchall()
        total = 0
        done = 0
        failed = 0
        for r in rows:
            n = int(r["n"] or 0)
            total += n
            st = str(r["status"] or "")
            if st == "done":
                # 有部分文件失败的作品算 failed，避免 done+failed 超过 total
                if int(r["f"] or 0) > 0:
                    failed += n
                else:
                    done += n
            elif st == "failed":
                failed += n
        c.execute(
            "UPDATE scrape_tasks SET items_total=?, items_done=?, "
            "items_failed=?, updated_at=? WHERE id=?",
            (total, done, failed, time.time(), int(task_id)))
        c.commit()
    return {"total": total, "done": done, "failed": failed}


def reset_running():
    """服务重启：运行中的任务回到 pending，避免永久卡住。"""
    with db._LOCK:
        c = db.get_conn()
        c.execute("UPDATE scrape_tasks SET status='pending' WHERE status='running'")
        c.execute("UPDATE scrape_items SET status='pending' WHERE status='running'")
        c.commit()


# ---------- 刮削向导草稿（第 1-4 步，服务端持久化） ----------

_DRAFT_KEY = "current"


def get_draft() -> dict | None:
    c = db.get_conn()
    row = c.execute("SELECT payload, updated_at FROM scrape_draft WHERE key=?",
                    (_DRAFT_KEY,)).fetchone()
    if not row:
        return None
    try:
        payload = json.loads(row["payload"] or "{}")
    except Exception:
        return None
    if not isinstance(payload, dict):
        return None
    payload["saved_at"] = float(row["updated_at"] or 0)
    return payload


def save_draft(payload: dict) -> None:
    with db._LOCK:
        c = db.get_conn()
        c.execute(
            "INSERT INTO scrape_draft(key,payload,updated_at) VALUES(?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET payload=excluded.payload, "
            "updated_at=excluded.updated_at",
            (_DRAFT_KEY, json.dumps(payload or {}, ensure_ascii=False), time.time()))
        c.commit()


def cleanup_draft_cache(payload: dict) -> dict:
    """删除草稿条目对应的作品级缓存：scrape_meta 记录 + scrape_img 图片。

    刮削向导的匹配数据（季集、海报、剧照、人工编辑）都按作品路径挂在
    scrape_meta 上，换目录/重开向导时旧草稿作废，这些缓存必须一起删，
    否则会一直留在库里。只处理本地/云盘草稿，跳过转存任务的虚拟草稿。
    """
    from . import scrape_cache, scrape_meta

    p = payload or {}
    st = str(p.get("source_type") or "local").lower()
    if st not in ("local", "cloud"):
        return {"metas": 0, "images": 0}
    st, dr, sid = scrape_meta.scope(st, p.get("drive"), p.get("source_id"))
    paths = []
    seen = set()
    for it in (p.get("items") or []):
        path = str((it or {}).get("path") or "").strip()
        if not path or path.startswith("transfer:") or path in seen:
            continue
        seen.add(path)
        paths.append(path)
    if not paths:
        return {"metas": 0, "images": 0}
    c = db.get_conn()
    rows = []
    for i in range(0, len(paths), 200):
        part = paths[i:i + 200]
        rows.extend(c.execute(
            "SELECT id, override_json FROM scrape_meta WHERE source_type=? "
            "AND drive=? AND source_id=? AND path IN (%s)"
            % ",".join("?" * len(part)), (st, dr, sid, *part)).fetchall())
    ids = [int(r["id"]) for r in rows if int(r["id"] or 0) > 0]
    if not ids:
        return {"metas": 0, "images": 0}
    try:
        from . import scrape_override
        for r in rows:
            try:
                scrape_override.cleanup_item(
                    json.loads(r["override_json"] or "{}") or {})
            except Exception:
                pass
    except Exception:
        pass
    for mid in ids:
        try:
            scrape_cache.delete(mid)
        except Exception:
            pass
    scrape_meta.delete_ids(ids)
    return {"metas": len(ids), "images": len(ids)}


def delete_draft() -> None:
    """删除向导草稿，并清掉该草稿对应作品的元数据/图片缓存。"""
    payload = {}
    try:
        c = db.get_conn()
        row = c.execute("SELECT payload FROM scrape_draft WHERE key=?",
                        (_DRAFT_KEY,)).fetchone()
        if row:
            payload = json.loads(row["payload"] or "{}")
    except Exception:
        payload = {}
    try:
        cleanup_draft_cache(payload)
    except Exception:
        pass
    with db._LOCK:
        c = db.get_conn()
        c.execute("DELETE FROM scrape_draft WHERE key=?", (_DRAFT_KEY,))
        c.commit()


# ---------- 整理预览计划（一次一份，用完即删） ----------

def save_plan(token: str, payload: dict, source_type="local", task_id=0) -> str:
    token = str(token or "").strip()
    if not token:
        import uuid
        token = uuid.uuid4().hex
    with db._LOCK:
        c = db.get_conn()
        c.execute(
            "INSERT INTO scrape_rename_plans(token,task_id,source_type,payload,created_at) "
            "VALUES(?,?,?,?,?) ON CONFLICT(token) DO UPDATE SET "
            "task_id=excluded.task_id, source_type=excluded.source_type, "
            "payload=excluded.payload, created_at=excluded.created_at",
            (token, int(task_id or 0), source_type,
             json.dumps(payload or {}, ensure_ascii=False), time.time()))
        c.commit()
    return token


def get_plan(token: str) -> dict | None:
    if not str(token or "").strip():
        return None
    c = db.get_conn()
    row = c.execute("SELECT * FROM scrape_rename_plans WHERE token=?",
                    (str(token),)).fetchone()
    if not row:
        return None
    d = dict(row)
    try:
        d["payload"] = json.loads(d.get("payload") or "{}")
    except Exception:
        d["payload"] = {}
    return d


def attach_plan(token: str, task_id: int) -> None:
    if not str(token or "").strip():
        return
    with db._LOCK:
        c = db.get_conn()
        c.execute("UPDATE scrape_rename_plans SET task_id=? WHERE token=?",
                  (int(task_id), str(token)))
        c.commit()


def delete_plan(token: str) -> None:
    if not str(token or "").strip():
        return
    with db._LOCK:
        c = db.get_conn()
        c.execute("DELETE FROM scrape_rename_plans WHERE token=?", (str(token),))
        c.commit()


def prune_plans(max_age_hours: float = 24.0) -> int:
    """清掉没被任务使用、又超过时限的残留计划。"""
    cutoff = time.time() - max(1.0, float(max_age_hours)) * 3600.0
    with db._LOCK:
        c = db.get_conn()
        cur = c.execute(
            "DELETE FROM scrape_rename_plans WHERE created_at < ? AND task_id=0",
            (cutoff,))
        c.commit()
        return int(cur.rowcount or 0)


# ---------- 生成记录（进度 / 续跑） ----------

def record_file(task_id, item_id, season, episode, kind, name="", status="ok",
                error=""):
    with db._LOCK:
        c = db.get_conn()
        c.execute(
            "INSERT INTO scrape_files(task_id,item_id,season,episode,kind,name,"
            "status,error,ts) VALUES(?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(item_id,season,episode,kind) DO UPDATE SET "
            "task_id=excluded.task_id, name=excluded.name, status=excluded.status, "
            "error=excluded.error, ts=excluded.ts",
            (int(task_id), int(item_id), int(season), int(episode), str(kind),
             str(name or ""), str(status or "ok"), str(error or ""), time.time()))
        c.commit()


def list_files(task_id) -> list:
    c = db.get_conn()
    rows = c.execute(
        "SELECT task_id,item_id,season,episode,kind,name,status,error "
        "FROM scrape_files WHERE task_id=? ORDER BY item_id, season, episode",
        (int(task_id),)).fetchall()
    return [dict(r) for r in rows]


def done_set(item_id) -> set:
    """该作品已成功生成的文件集合 (kind, season, episode)。"""
    c = db.get_conn()
    rows = c.execute(
        "SELECT kind,season,episode FROM scrape_files "
        "WHERE item_id=? AND status='ok'", (int(item_id),)).fetchall()
    return {(str(r["kind"]), int(r["season"]), int(r["episode"])) for r in rows}


def clear_item_files(item_id) -> None:
    with db._LOCK:
        c = db.get_conn()
        c.execute("DELETE FROM scrape_files WHERE item_id=?", (int(item_id),))
        c.commit()


def resolve_fail_logs(task_id, item_id, before_ts: float = 0,
                      only_generic: bool = False) -> int:
    """把某个作品旧的失败日志标成已修复（保留记录，前端显示绿色）。

    only_generic=True 时只标作品级日志（整理失败、缺元数据等），
    带具体文件名（.jpg/.nfo/.mp4 等）的日志由 resolve_fail_log_for_file 逐条标。
    """
    with db._LOCK:
        c = db.get_conn()
        sql = ("UPDATE scrape_logs SET resolved=1 WHERE task_id=? AND item_id=? "
               "AND level IN ('error','warn') AND resolved=0")
        args = [int(task_id), int(item_id)]
        if before_ts:
            sql += " AND ts < ?"
            args.append(float(before_ts))
        if only_generic:
            for ext in (".jpg", ".jpeg", ".png", ".webp", ".nfo", ".mp4",
                        ".mkv", ".avi", ".ts", ".ass", ".srt"):
                sql += " AND message NOT LIKE ?"
                args.append("%" + ext + "%")
        cur = c.execute(sql, tuple(args))
        c.commit()
        return int(cur.rowcount or 0)


def resolve_fail_log_for_file(task_id, item_id, name, before_ts: float = 0) -> int:
    """某个文件这次生成成功后，只把它对应的旧失败日志标绿。"""
    n = str(name or "").strip()
    if not n:
        return 0
    with db._LOCK:
        c = db.get_conn()
        sql = ("UPDATE scrape_logs SET resolved=1 WHERE task_id=? AND item_id=? "
               "AND level IN ('error','warn') AND resolved=0 AND message LIKE ?")
        args = [int(task_id), int(item_id), "%" + n + "%"]
        if before_ts:
            sql += " AND ts < ?"
            args.append(float(before_ts))
        cur = c.execute(sql, tuple(args))
        c.commit()
        return int(cur.rowcount or 0)


def active_task() -> dict | None:
    c = db.get_conn()
    row = c.execute(
        "SELECT * FROM scrape_tasks WHERE status IN "
        "('pending','running','paused') ORDER BY id DESC LIMIT 1").fetchone()
    return _row(row)


def reset_items_status(task_id, statuses=("failed",)) -> int:
    marks = ",".join("?" for _ in statuses)
    with db._LOCK:
        c = db.get_conn()
        cur = c.execute(
            "UPDATE scrape_items SET status='pending', error='' "
            "WHERE task_id=? AND status IN (" + marks + ")",
            (int(task_id),) + tuple(statuses))
        c.commit()
        return int(cur.rowcount or 0)


def count_renames(task_id) -> int:
    c = db.get_conn()
    return int(c.execute(
        "SELECT COUNT(1) FROM scrape_renames WHERE task_id=? AND status IN "
        "('done','skipped','failed')", (int(task_id),)).fetchone()[0] or 0)


def supersede_renames(task_id, item_id) -> int:
    """重新整理某个作品前，把上一次尝试的记录标成 superseded。

    运行页只显示最近一次整理的成功/失败/跳过；撤销整理也只回滚最近一次。
    """
    with db._LOCK:
        c = db.get_conn()
        cur = c.execute(
            "UPDATE scrape_renames SET status='superseded' "
            "WHERE task_id=? AND item_id=? AND status IN "
            "('done','skipped','failed')",
            (int(task_id), int(item_id)))
        c.commit()
        return int(cur.rowcount or 0)


def count_files(task_id) -> int:
    c = db.get_conn()
    return int(c.execute(
        "SELECT COUNT(1) FROM scrape_files WHERE task_id=? AND status='ok'",
        (int(task_id),)).fetchone()[0] or 0)
