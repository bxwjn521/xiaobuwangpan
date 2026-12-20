"""刮削中心：后台执行器（顺序处理作品，支持取消/重跑）。"""
from __future__ import annotations

import os
import re
import threading
import time

from . import scrape_db as sdb
from . import scrape_progress, scrape_tmdb, scrape_writer

_PROG = scrape_progress.PROGRESS
_KIND_CN = {
    "tvshow-nfo": "剧集 NFO", "movie-nfo": "影片 NFO", "poster": "海报",
    "fanart": "背景图", "season-nfo": "季 NFO", "season-poster": "季海报",
    "episode-nfo": "集 NFO", "thumb": "缩略图",
}
_CUR_LOCAL = threading.local()   # 每个生成线程各自的当前作品（并行时不能共用）


def _cur() -> dict:
    cur = getattr(_CUR_LOCAL, "value", None)
    if cur is None:
        cur = {"tid": 0, "iid": 0, "item_name": ""}
        _CUR_LOCAL.value = cur
    return cur


def _set_cur(tid=None, iid=None, item_name=None) -> dict:
    cur = _cur()
    if tid is not None:
        cur["tid"] = int(tid or 0)
    if iid is not None:
        cur["iid"] = int(iid or 0)
    if item_name is not None:
        cur["item_name"] = str(item_name or "")
    return cur


# 同一输出目录的作品不能同时写（多语种电影、分季等可能共用根目录）
_ROOT_LOCKS: dict[str, threading.Lock] = {}
_ROOT_LOCKS_GUARD = threading.Lock()


def _item_root(item: dict) -> str:
    path = str(item.get("path") or "")
    if item.get("kind") == "movie":
        path = os.path.dirname(path)
    return os.path.abspath(path) if path else ""


def _root_lock(root: str) -> threading.Lock:
    with _ROOT_LOCKS_GUARD:
        lock = _ROOT_LOCKS.get(root)
        if lock is None:
            lock = threading.Lock()
            _ROOT_LOCKS[root] = lock
        return lock

_STOP = {}          # task_id -> 是否请求暂停/取消（文件级检查）

_lock = threading.RLock()
_running: set[int] = set()


def start():
    """服务启动：把上次中断的任务恢复并自动继续（同一时间只有一个刮削任务）。"""
    try:
        sdb.reset_running()
    except Exception:
        pass
    try:
        from . import scrape_cloud
        scrape_cloud.cleanup_cache()
    except Exception:
        pass
    try:
        sdb.prune_plans(24)
    except Exception:
        pass
    # 重启后自动继续未完成任务；用户手动暂停的保持暂停
    try:
        t = sdb.active_task()
        if t and str(t.get("status") or "") != "paused":
            tid = int(t["id"])
            sdb.update_task(tid, status="running")
            sdb.add_log(tid, "info", "task", "服务重启，自动继续刮削")
            dispatch(tid)
    except Exception:
        pass


def is_running(task_id) -> bool:
    with _lock:
        return int(task_id) in _running


def dispatch(task_id, only_item_id: int = 0) -> bool:
    tid = int(task_id)
    with _lock:
        if tid in _running:
            return False
        # 刮削执行器使用进程级 _STOP/PROGRESS，同一时间只能跑一个任务。
        # 除了本任务重入，其他任务一律拒绝，避免暂停/进度/文件记录互相覆盖。
        if any(int(x) != tid for x in _running):
            return False
        _running.add(tid)
    t = threading.Thread(target=_run, args=(tid, int(only_item_id or 0)),
                         daemon=True, name="scrape-%d" % tid)
    t.start()
    return True


def cancel(task_id):
    _STOP[int(task_id)] = True
    sdb.update_task(task_id, status="cancelled")
    sdb.add_log(task_id, "info", "task", "已取消")


def pause(task_id):
    """暂停：当前文件处理完就停，已完成的不回滚，可随时继续。"""
    t = sdb.get_task(task_id)
    if not t:
        return False
    _STOP[int(task_id)] = True
    sdb.update_task(task_id, status="paused")
    sdb.add_log(task_id, "info", "task", "已暂停")
    return True


def resume(task_id):
    """继续：从当前进度往下跑，已完成的集不重做。"""
    t = sdb.get_task(task_id)
    if not t:
        return False
    _STOP[int(task_id)] = False
    sdb.update_task(task_id, status="running", error="")
    sdb.add_log(task_id, "info", "task", "继续执行")
    ok = dispatch(task_id)
    if not ok and not is_running(task_id):
        sdb.update_task(task_id, status="paused",
                        error="已有其他刮削任务在运行，请稍后再继续")
        sdb.add_log(task_id, "warn", "task", "已有其他刮削任务在运行，未启动")
    return ok


def retry(task_id):
    """重试：只重跑失败/有失败项的作品，已完成的不动。"""
    tid = int(task_id)
    c = sdb.db.get_conn()
    reset_ids = set()
    n = sdb.reset_items_status(tid, ("failed",))
    with sdb.db._LOCK:
        for r in c.execute(
                "SELECT id FROM scrape_items WHERE task_id=? AND "
                "(status='failed' OR (failed>0 AND status='done'))",
                (tid,)).fetchall():
            reset_ids.add(int(r["id"] or 0))
        cur = c.execute(
            "UPDATE scrape_items SET status='pending', error='' "
            "WHERE task_id=? AND failed>0 AND status='done'", (tid,))
        c.commit()
        n += int(cur.rowcount or 0)
        # 老任务/整理阶段被跳过的作品（重名没搬走）也要能重试：
        # 这些作品在旧版本里可能还标着 done，重试时一并重置并重新整理。
        rows = c.execute(
            "SELECT DISTINCT item_id FROM scrape_renames "
            "WHERE task_id=? AND status IN ('skipped','failed') "
            "AND action IN ('move','rename')", (tid,)).fetchall()
        for row in rows:
            iid = int(row[0] or 0)
            if not iid:
                continue
            cur2 = c.execute(
                "UPDATE scrape_items SET status='pending', error='', organized=0 "
                "WHERE task_id=? AND id=? AND status IN ('done','failed','skipped')",
                (tid, iid))
            n += int(cur2.rowcount or 0)
            reset_ids.add(iid)
        c.commit()
    # 重试的作品清掉已生成文件记录：整理后集号/文件名可能变了，
    # 旧记录会让生成阶段误以为「已生成」而跳过，导致缺 NFO/缩略图。
    for iid in reset_ids:
        if iid:
            try:
                sdb.clear_item_files(iid)
            except Exception:
                pass
    sdb.update_task(tid, status="running", error="")
    sdb.add_log(tid, "info", "task", "重试失败项：%d 个作品" % n)
    ok = dispatch(tid)
    if not ok and not is_running(tid):
        sdb.update_task(tid, status="paused",
                        error="已有其他刮削任务在运行，请稍后再重试")
        sdb.add_log(tid, "warn", "task", "已有其他刮削任务在运行，未启动")
    return n


def _should_stop() -> bool:
    tid = int(_cur().get("tid") or 0)
    return bool(_STOP.get(tid))


def _gen_total(items: list, include_thumb: bool) -> int:
    """按作品精确计算要生成的文件数（skip/失败也算完成）。"""
    n = 0
    for it in items:
        if it.get("match_status") not in ("bound", "manual"):
            continue
        if it.get("kind") == "movie":
            n += 3
            continue
        seasons = it.get("seasons") or []
        eps = sum(len(s.get("episodes") or []) for s in seasons)
        n += 3 + len(seasons) * 2 + eps * (2 if include_thumb else 1)
    return n


def _rename_total(task: dict, items: list) -> int:
    from . import scrape_plan
    plan = scrape_plan.load(task.get("plan_token") or "")
    if not plan:
        return 0
    paths = {str(it.get("path") or "") for it in items}
    n = 0
    for ent in (plan.get("payload") or {}).get("items") or []:
        if str(ent.get("path") or "") not in paths:
            continue
        n += len(ent.get("actions") or [])
    return n


def _start_progress(task: dict, items: list) -> None:
    gen_total = _gen_total(items, True)
    ren_total = _rename_total(task, items)
    ren_done = sdb.count_renames(task["id"])
    gen_done = sdb.count_files(task["id"])
    _PROG.start(task["id"], rename_total=ren_total, gen_total=gen_total,
                rename_done=ren_done, gen_done=gen_done)


def _short(path: str, n: int = 46) -> str:
    p = str(path or "")
    if len(p) <= n:
        return p
    return "…" + p[-n:]


def _action_text(a: dict) -> str:
    act = a.get("action") or ""
    src = str(a.get("src") or "")
    dst = str(a.get("dst") or "")
    base_s = os.path.basename(src.rstrip("/")) if src else ""
    base_d = os.path.basename(dst.rstrip("/")) if dst else ""
    if act == "mkdir":
        return "创建文件夹：" + _short(base_d or dst)
    if act == "rmdir":
        return "清理空目录：" + _short(base_s or src)
    if act == "move":
        return "移动：%s → %s" % (base_s, base_d) if (base_s and base_d) \
            else "移动：" + _short(src)
    if act == "rename":
        return "重命名：%s → %s" % (base_s, base_d) if (base_s and base_d) \
            else "重命名：" + _short(src)
    if act in ("root", "link"):
        return "更新作品路径"
    return "整理：" + _short(src or dst)


def _on_action(a: dict) -> None:
    _PROG.set_phase("rename")
    _PROG.set_text(_action_text(a))


def _on_action_done(ok: bool = True) -> None:
    _PROG.step_done(ok)


def _on_file_start(kind: str, meta: dict, name: str) -> None:
    season = int(meta.get("season", 0) or 0)
    ep = int(meta.get("episode", 0) or 0)
    where = ""
    if season >= 0 and ep > 0:
        where = " S%02dE%02d" % (season, ep)
    _PROG.set_phase("generate")
    _PROG.set_text("正在下载%s：%s%s %s" % (
        _KIND_CN.get(kind, kind), _cur().get("item_name") or "", where, name))


def _on_file_done(kind: str, meta: dict, name: str, ok: bool,
                  err: str = "") -> None:
    tid, iid = int(_cur().get("tid") or 0), int(_cur().get("iid") or 0)
    season = int(meta.get("season", 0) or 0)
    ep = int(meta.get("episode", 0) or 0)
    if err in ("已生成", "无图片"):
        return
    if tid and iid:
        try:
            sdb.record_file(tid, iid, season, ep, kind, name,
                            "ok" if ok else "failed", err)
        except Exception:
            pass
    if tid:
        where = (" S%02dE%02d" % (season, ep)) if (season > 0 and ep > 0) else ""
        try:
            if ok:
                # 只把这一个文件对应的旧失败日志标绿，其他失败项保持红色
                if name and iid:
                    try:
                        sdb.resolve_fail_log_for_file(tid, iid, name)
                    except Exception:
                        pass
                sdb.add_log(tid, "info", "generate",
                            "成功下载%s %s" % (where, name), item_id=iid)
            else:
                sdb.add_log(tid, "warn", "generate",
                            "下载失败%s %s：%s" % (where, name, err or "未知错误"),
                            item_id=iid)
        except Exception:
            pass
    _PROG.step_done(ok, skipped=(err in ("已生成", "无图片")))


def _inject_images(item: dict, meta: dict) -> dict:
    """把匹配阶段缓存的本地图片注入 meta：海报/背景/季海报/集剧照。"""
    try:
        from . import scrape_meta
        mid = int(item.get("meta_id") or 0)
        row = scrape_meta.get_by_id(mid) if mid else None
        images = (row or {}).get("images") or {}
        if not images:
            return meta

        def _rel(name):
            return ("scrape_img/%d/%s" % (mid, name)) if name else ""

        if images.get("poster") and not meta.get("poster_local"):
            meta["poster_local"] = _rel(images["poster"])
        if images.get("fanart") and not meta.get("fanart_local"):
            meta["fanart_local"] = _rel(images["fanart"])
        sm = dict(meta.get("seasons_meta") or {})
        for k, v in sm.items():
            d = dict(v or {})
            name = (images.get("seasons") or {}).get(str(k))
            if name and not d.get("poster_local"):
                d["poster_local"] = _rel(name)
            sm[k] = d
        if sm:
            meta["seasons_meta"] = sm
        em = dict(meta.get("episodes_meta") or {})
        for k, v in em.items():
            d = dict(v or {})
            name = (images.get("episodes") or {}).get(str(k))
            if name and not d.get("still_local"):
                d["still_local"] = _rel(name)
            em[k] = d
        if em:
            meta["episodes_meta"] = em
        # 只在 override 里出现、快照没有的集，也记一份本地缩略图映射
        meta["_still_local"] = {
            str(k): _rel(v) for k, v in (images.get("episodes") or {}).items()}
    except Exception:
        pass
    return meta


def _fetch_meta(item: dict) -> dict:
    from . import scrape_override
    meta = item.get("meta") or item.get("meta_json") or {}
    if isinstance(meta, str):
        try:
            import json as _json
            meta = _json.loads(meta or "{}")
        except Exception:
            meta = {}
    if isinstance(meta, dict) and meta.get("tmdb_id"):
        return _inject_images(item, scrape_override.apply_meta(
            dict(meta), item.get("override") or item.get("override_json")))
    kind = item.get("kind")
    tmdb_id = int(item.get("tmdb_id") or 0)
    if not tmdb_id:
        # 手动元信息：没有 TMDB，用表里快照的手填标题/简介/海报生成
        if isinstance(meta, dict) and meta.get("title"):
            return _inject_images(item, scrape_override.apply_meta(
                dict(meta), item.get("override") or item.get("override_json")))
        raise ValueError("作品还没有匹配 TMDB，也未手动编辑元信息")
    if kind == "tv":
        meta = scrape_tmdb.tv_meta(tmdb_id)
    else:
        meta = scrape_tmdb.movie_meta(tmdb_id)
    return _inject_images(item, scrape_override.apply_meta(
        meta, item.get("override") or item.get("override_json")))


def _generate_one(task: dict, item: dict) -> bool:
    """返回 False 表示被暂停中断（当前文件已处理完）。"""
    iid = int(item["id"])
    tid = int(task["id"])
    start_ts = time.time()
    sdb.update_item(iid, status="running", error="")
    done = sdb.done_set(iid)
    _set_cur(tid=tid, iid=iid, item_name=item.get("name") or "")
    scrape_writer.set_hooks(_on_file_start, _on_file_done)
    try:
        from . import scrape_cloud as _sc
        _sc.set_hooks(_on_file_start, _on_file_done)
    except Exception:
        pass
    try:
        # 整理阶段移动过视频时，先把库里失效的旧路径修正到实际位置，
        # 否则 NFO/缩略图会写回旧目录（视频已移走）。只修不存在的路径。
        if task.get("auto_rename"):
            from . import scrape_rename
            try:
                if scrape_rename.sync_paths_from_history(iid, tid):
                    item = sdb.get_item(iid) or item
            except Exception:
                pass
        stale = None
        if task.get("auto_rename"):
            try:
                stale = scrape_rename.stale_paths(iid, tid)
            except Exception:
                stale = None
        meta = _fetch_meta(item)
        # 覆盖已有文件 / 生成集缩略图已固定开启，界面不再提供关闭入口
        overwrite = True
        # 多语种电影、分季等可能共用输出目录：同一目录的作品串行写，避免互相覆盖
        root = _item_root(item)
        lock = _root_lock(root) if root else None
        if lock:
            lock.acquire()
        try:
            if task.get("source_type") == "cloud":
                from . import scrape_cloud
                from .registry import get_adapter
                adapter = get_adapter(task.get("drive") or "")
                if item.get("kind") == "tv":
                    stats = scrape_cloud.write_tv_cloud(
                        item, meta, adapter, task_id=task["id"],
                        overwrite=overwrite,
                        include_thumb=True,
                        done=done)
                else:
                    stats = scrape_cloud.write_movie_cloud(
                        item, meta, adapter, task_id=task["id"],
                        overwrite=overwrite, done=done)
            elif item.get("kind") == "tv":
                stats = scrape_writer.write_tv(
                    item, meta, overwrite=overwrite,
                    include_thumb=True, done=done, stale=stale)
            else:
                stats = scrape_writer.write_movie(item, meta, overwrite=overwrite,
                                                  done=done, stale=stale)
        finally:
            if lock:
                lock.release()
        # 每个文件的记录由进度回调实时写入（_on_file_done）
        ok = len(stats["ok"])
        failed = len(stats["failed"])
        skipped = len(stats.get("skipped") or [])
        # 全部文件都已存在/已生成（skipped）不是失败，重试也不会有变化
        status = "done" if (ok > 0 or skipped > 0) else "failed"
        err = ""
        if failed:
            err = "；".join("%s: %s" % (x.get("action"), x.get("error"))
                           for x in stats["failed"][:3])
        sdb.update_item(
            iid, status=status, generated=ok, failed=failed, error=err,
            meta_json=meta, tmdb_title=meta.get("title") or item.get("tmdb_title"),
            tmdb_year=str(meta.get("year") or ""),
            poster_url=scrape_tmdb.image_url(meta.get("poster_path"), "w342"))
        # 重试成功：把该作品上一次的失败日志标记为已修复（保留记录，前端变绿）
        if status == "done" and failed == 0:
            try:
                sdb.resolve_fail_logs(tid, iid, start_ts, only_generic=True)
            except Exception:
                pass
        # 按季输出明确结果（S01 成功 / S02 失败），失败计入「失败」日志标签
        for s in stats.get("seasons") or []:
            try:
                label = "S%02d" % int(s.get("season") or 0)
            except Exception:
                label = "S??"
            if s.get("ok"):
                sdb.add_log(tid, "info", "generate",
                            "%s：%s 刮削成功" % (item.get("name") or "", label),
                            item_id=iid)
            else:
                sdb.add_log(tid, "error", "generate",
                            "%s：%s 刮削失败（%s）" % (
                                item.get("name") or "", label,
                                s.get("error") or ""),
                            item_id=iid)
        sdb.add_log(
            task["id"],
            "error" if failed else "info",
            "generate",
            "%s：生成 %d 个文件，失败 %d 个%s" % (
                item.get("name") or "", ok, failed,
                ("（%s）" % err) if err else ""),
            item_id=iid)
    except scrape_progress.ScrapePaused:
        sdb.update_item(iid, status="pending", error="")
        sdb.add_log(task["id"], "info", "generate",
                    "%s：已暂停（当前文件完成后停下）" % (item.get("name") or ""),
                    item_id=iid)
        return False
    except Exception as e:
        sdb.update_item(iid, status="failed", error=str(e))
        sdb.add_log(task["id"], "error", "generate",
                    "%s：生成失败 %s" % (item.get("name") or "", e),
                    item_id=iid)
    return True


def _generate_items(task_id: int, task: dict, todo: list, workers: int) -> None:
    """作品级并发生成 NFO/图片；每个作品内部仍按文件顺序逐个生成。

    只同时派发 workers 个作品；暂停/取消后不再派发新作品，
    已在跑的作品由 writer 的文件级 should_stop 检查在当前文件完成后退出。
    """
    if not todo:
        return
    from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

    workers = max(1, min(int(workers or 1), len(todo)))
    idx = 0
    futures = set()
    fresh = sdb.get_task(task_id) or {}
    stopped = (fresh.get("status") in ("cancelled", "paused")
               or bool(_STOP.get(int(task_id))))
    with ThreadPoolExecutor(max_workers=workers,
                            thread_name_prefix="scrape-gen-%d" % int(task_id)) as pool:
        while True:
            while (not stopped and idx < len(todo)
                   and len(futures) < workers):
                it = todo[idx]
                idx += 1
                _PROG.set_item(it.get("name") or "")
                futures.add(pool.submit(_generate_one, task, it))
            if not futures:
                break
            done, futures = wait(futures, return_when=FIRST_COMPLETED)
            for fut in done:
                try:
                    fut.result()
                except Exception as e:
                    sdb.add_log(task_id, "error", "task",
                                "生成线程异常：%s" % e)
            fresh = sdb.get_task(task_id) or {}
            if fresh.get("status") in ("cancelled", "paused"):
                stopped = True


def _ensure_meta(task_id: int, item: dict) -> dict:
    """重算计划时才需要 TMDB 详情；正常情况下用预览计划，不请求。"""
    meta = item.get("meta") or item.get("meta_json") or {}
    if isinstance(meta, dict) and meta.get("tmdb_id"):
        return item
    try:
        meta = _fetch_meta(item)
    except Exception as e:
        sdb.add_log(task_id, "error", "rename",
                    "%s：读取 TMDB 详情失败 %s" % (item.get("name") or "", e),
                    item_id=item.get("id"))
        return item
    sdb.update_item(int(item["id"]), meta_json=meta,
                    tmdb_title=meta.get("title") or item.get("tmdb_title"),
                    tmdb_year=str(meta.get("year") or ""))
    return sdb.get_item(int(item["id"])) or item


def _norm_show_name(name: str) -> str:
    return re.sub(r"[\s._\-\[\]【】()（）]+", "", str(name or "")).lower()


def _find_local_show(task: dict, item: dict) -> str:
    """作品目录被手动改名/移走时，在任务保存目录下按名字找回来。"""
    root = str(task.get("source_path") or "")
    if not root or not os.path.isdir(root):
        return ""
    targets = {_norm_show_name(os.path.basename(item.get("path") or "")),
               _norm_show_name(item.get("name") or "")}
    targets.discard("")
    if not targets:
        return ""
    from .scrape_scan import is_video

    root_abs = os.path.abspath(root)
    base_depth = root_abs.count(os.sep)
    cands = []
    for dp, dns, fns in os.walk(root_abs):
        depth = dp.count(os.sep) - base_depth
        if depth >= 4:
            dns[:] = []
            continue
        dns[:] = [d for d in dns if not d.startswith(".")]
        if _norm_show_name(os.path.basename(dp)) not in targets:
            continue
        has_video = False
        sub_depth = dp.count(os.sep)
        for dp2, _dn2, fn2 in os.walk(dp):
            if any(is_video(f) for f in fn2):
                has_video = True
                break
            if dp2.count(os.sep) - sub_depth >= 2:
                _dn2[:] = []
        if has_video:
            cands.append(dp)
    if not cands:
        return ""
    old_parent = _norm_show_name(
        os.path.basename(os.path.dirname(item.get("path") or "")))
    if old_parent:
        for c in cands:
            if _norm_show_name(os.path.basename(os.path.dirname(c))) == old_parent:
                return c
    return cands[0]


def _rescan_local_item(task: dict, item: dict) -> dict:
    """计划对不上时按磁盘现状重扫这个作品（只扫它所在目录，很快）。"""
    from . import scrape_scan

    path = item.get("path") or ""
    base = path if os.path.isdir(path) else os.path.dirname(path)
    target = os.path.abspath(path)

    def _apply_found(found, target_path, moved_from=""):
        fresh = None
        for f in found or []:
            if os.path.abspath(f.get("path") or "") != target_path:
                continue
            sdb.update_item(
                int(item["id"]),
                path=f.get("path") or "",
                seasons_json=f.get("seasons") or [],
                season_count=f.get("season_count") or 0,
                episode_count=f.get("episode_count") or 0)
            fresh = sdb.get_item(int(item["id"])) or item
            break
        if fresh and moved_from:
            sdb.add_log(int(task["id"]), "info", "rename",
                        "%s：已重新定位作品目录 %s → %s" % (
                            item.get("name") or "", moved_from,
                            target_path), item_id=item.get("id"))
        return fresh

    if base and os.path.isdir(base):
        try:
            found = scrape_scan.scan_local(
                base, "auto", category=task.get("category") or "tv")
        except Exception:
            found = []
        fresh = _apply_found(found, target)
        if fresh:
            return fresh

    # 目录被改名/挪走后，按作品名在保存目录下兜底查找一次
    located = _find_local_show(task, item)
    if located:
        try:
            found = scrape_scan.scan_local(
                located, "auto", category=task.get("category") or "tv")
        except Exception:
            found = []
        fresh = _apply_found(found, os.path.abspath(located), moved_from=path)
        if fresh:
            return fresh
    return item


def _filter_group_root_rmdir(acts: list, it: dict, items: list) -> list:
    """IP 分组目录（下面还有其他作品）不要尝试删除根目录。

    例如 /动漫/工作细胞 下有 工作细胞/ 和 工作细胞BLACK/，整理 工作细胞
    时把文件放进 工作细胞/工作细胞/ 后就够了；根目录还要留给另一个作品，
    删不掉是正常的，不应记成「跳过/失败」。
    """
    root = os.path.abspath(it.get("path") or "")
    if not acts or not root:
        return acts
    iid = int(it.get("id") or 0)
    has_sibling = False
    for x in items:
        if int(x.get("id") or 0) == iid:
            continue
        p = os.path.abspath(x.get("path") or "")
        if p and p != root and (p.startswith(root + os.sep)
                                or root.startswith(p + os.sep)):
            has_sibling = True
            break
    if not has_sibling:
        return acts
    return [a for a in acts
            if not (a.get("action") == "rmdir"
                    and os.path.abspath(a.get("src") or "") == root)]


def _rename_incomplete(r: dict) -> bool:
    """整理是否没做完：有失败，或有文件因重名/目标存在被跳过（没搬走）。"""
    if int(r.get("failed") or 0) > 0:
        return True
    for d in r.get("details") or []:
        if d.get("status") == "skipped" \
                and d.get("action") in ("move", "rename"):
            return True
    return False


def _rename_error(r: dict) -> str:
    bits = []
    for d in r.get("details") or []:
        st = d.get("status")
        reason = d.get("error") or "目标重名或已存在"
        if st == "failed":
            bits.append("%s：%s" % (d.get("action") or "整理", reason))
        elif st == "skipped" and d.get("action") in ("move", "rename"):
            bits.append("%s 被跳过：%s" % (d.get("action") or "整理", reason))
    return ("整理未完成：" + "；".join(bits[:3])) if bits else "整理未完成"


def _organize(task: dict, items: list, force: bool = False) -> None:
    """按预览计划先整理（改名/归位），随后刮削生成的文件直接用新名字。

    计划里没有这个作品、或源文件已不存在（被改过名/删掉）时，该作品重算一份。
    已完成整理的作品会写 `organized=1`，暂停后继续时跳过，从断点接着做。
    force=True（单条生成）时忽略标记，对该作品重新整理。
    """
    from . import scrape_cloud, scrape_plan, scrape_rename

    scrape_rename.assign_variant_index(items)
    plan = scrape_plan.load(task.get("plan_token") or "")
    adapter = None
    if task.get("source_type") == "cloud":
        try:
            from .registry import get_adapter
            adapter = get_adapter(task.get("drive") or "")
        except Exception as e:
            sdb.add_log(task["id"], "error", "rename", "整理初始化失败：%s" % e)
            return

    for it in items:
        # 暂停/取消在整理阶段也要立即生效，不要等当前作品全部走完
        if _should_stop():
            sdb.add_log(task["id"], "info", "rename",
                        "整理已暂停，继续后接着做")
            return
        if it.get("match_status") not in ("bound", "manual"):
            continue
        iid = int(it.get("id") or 0)
        if not force:
            if int(it.get("organized") or 0):
                continue
            # 整理阶段失败的条目等用户手工修正后点「重试」再处理，
            # 普通继续/恢复时不要自动重试，避免反复失败刷日志。
            if it.get("status") == "failed":
                continue
            # 旧任务没有整理标记：已生成完成的作品说明整理阶段早已走完，
            # 补写标记后跳过，避免升级/恢复后把已整理的作品整段重走一遍。
            if it.get("status") == "done":
                if iid:
                    sdb.update_item(iid, organized=1)
                continue
        try:
            vindex = it.get("_variant_index")
            has_variant = bool(scrape_rename.variant_label(it))
            has_override = bool(it.get("override"))
            # 多语种/手动编辑过元信息的条目强制按新规则重算，避免旧计划失效
            acts = None if (has_variant or has_override) else scrape_plan.actions_for(task, it, plan)
            if acts is None:
                _PROG.add_total(0)
                # 计划缺失 / 已过期：该作品重算
                it = _ensure_meta(task["id"], it)
                if not adapter:
                    it = _rescan_local_item(task, it)
                if vindex is not None:
                    it["_variant_index"] = vindex
                if adapter:
                    acts = scrape_cloud.mark_conflicts_cloud(
                        scrape_cloud.plan_for_item(it, task, adapter), adapter)
                else:
                    acts = scrape_rename.mark_conflicts(
                        scrape_rename.plan(it, task))
                # 计划重算：把这段动作数补进整理段分母
                _PROG.add_total(len(acts or []))
            acts = _filter_group_root_rmdir(acts or [], it, items)
            if not acts:
                # 目录结构和整理目标完全一致：不需要搬任何文件，标为跳过
                if iid:
                    sdb.update_item(iid, organized=1)
                _PROG.add_total(1)
                _PROG.step_done(True)
                try:
                    scrape_rename._save_history(task["id"], iid, [{
                        "status": "skipped", "action": "noop", "src": "",
                        "dst": "", "error": "结构与目标一致，无需整理"}])
                except Exception:
                    pass
                sdb.add_log(task["id"], "info", "rename",
                            "%s：结构与目标一致，无需整理" % (
                                it.get("name") or ""), item_id=it["id"])
                continue
            _PROG.set_item(it.get("name") or "")
            # 本次重新整理前，把该作品上一次的记录标成 superseded，
            # 运行页只统计最近一次尝试，撤销也只回滚最近一次。
            if iid:
                sdb.supersede_renames(task["id"], iid)
            if adapter:
                r = scrape_cloud.apply_for_item(
                    it, task, acts, adapter,
                    on_action=_on_action, on_action_done=_on_action_done,
                    should_stop=_should_stop)
                if r.get("failed"):
                    fresh = _ensure_meta(task["id"],
                                         sdb.get_item(it["id"]) or it)
                    acts2 = scrape_cloud.mark_conflicts_cloud(
                        scrape_cloud.plan_for_item(fresh, task, adapter), adapter)
                    acts2 = _filter_group_root_rmdir(acts2 or [], fresh, items)
                    r2 = scrape_cloud.apply_for_item(
                        fresh, task, acts2, adapter,
                        on_action=_on_action, on_action_done=_on_action_done,
                        should_stop=_should_stop)
                    r = {"done": r["done"] + r2["done"],
                         "failed": r2["failed"],
                         "skipped": r["skipped"] + r2["skipped"],
                         "details": r2.get("details") or r.get("details") or []}
            else:
                r = scrape_rename.apply_actions(
                    it, task, acts,
                    on_action=_on_action, on_action_done=_on_action_done,
                    should_stop=_should_stop)
            if r.get("paused"):
                sdb.add_log(task["id"], "info", "rename",
                            "%s：整理到一半已暂停，继续后接着做" % (
                                it.get("name") or ""), item_id=it["id"])
                return
            if _rename_incomplete(r):
                # 整理没做完（文件没搬过去/重名跳过）：停止这一条的刮削，
                # 标成失败并在「失败」日志里给出原因，等手工修正后重试。
                err = _rename_error(r)
                if iid:
                    sdb.update_item(iid, status="failed", organized=0,
                                    error=err)
                sdb.add_log(task["id"], "error", "rename",
                            "%s：%s（成功 %d，失败 %d，跳过 %d）" % (
                                it.get("name") or "", err, r["done"],
                                r["failed"], r["skipped"]),
                            item_id=it["id"])
            else:
                # 整理成功才标记完成；失败/跳过都留给重试时重做这一个作品
                if iid:
                    sdb.update_item(iid, organized=1)
                sdb.add_log(task["id"], "info", "rename",
                            "%s：整理成功 %d，跳过 %d" % (
                                it.get("name") or "", r["done"],
                                r["skipped"]),
                            item_id=it["id"])
        except Exception as e:
            if iid:
                sdb.update_item(iid, status="failed", organized=0,
                                error="整理失败：" + str(e))
            sdb.add_log(task["id"], "error", "rename",
                        "%s：整理失败 %s" % (it.get("name") or "", e),
                        item_id=it["id"])


def _cleanup_override_files(task_id: int, only_item_id: int = 0) -> None:
    """任务正常完成后删除用户上传的临时海报与 NFO 缓存。

    单条生成（only_item_id）只清理这一条，避免删掉其他作品尚未使用的缓存；
    失败的作品保留缓存，方便重试时继续用用户编辑过的 NFO/海报。
    """
    try:
        from . import scrape_meta, scrape_override
        meta_ids = []
        for it in sdb.list_items(task_id):
            if only_item_id and int(it.get("id") or 0) != int(only_item_id):
                continue
            mid = int(it.get("meta_id") or 0)
            row = scrape_meta.get_by_id(mid) if mid else None
            # 手改过季/集（含 S00 季信息、逐集电影、分季来源）的作品：
            # 表记录和它引用的上传图/NFO 缓存都保留，下次再刮不回到 TMDB 默认
            if (scrape_meta.has_edits(row)
                    or scrape_meta.override_has_edits(it.get("override") or {})):
                continue
            scrape_override.cleanup_item(it.get("override"))
            # 上传海报缓存已删，对应的匹配元信息表记录也一起删
            if mid > 0:
                meta_ids.append(mid)
        if meta_ids:
            scrape_meta.delete_ids(meta_ids)
    except Exception:
        pass


def _run(task_id: int, only_item_id: int = 0):
    try:
        task = sdb.get_task(task_id)
        if not task:
            return
        # 整理阶段发生在 _generate_one 之前，当前任务/作品上下文必须在这里就指向当前任务，
        # 否则 _should_stop() 永远读到 0，暂停/取消对整理完全无效。
        _set_cur(tid=int(task_id), iid=0, item_name="")
        sdb.update_task(task_id, status="running", error="")
        sdb.add_log(task_id, "info", "start",
                    "开始刮削：%s" % (task.get("name") or task.get("source_path")))
        items = sdb.list_items(task_id)
        if only_item_id:
            items = [it for it in items if int(it["id"]) == only_item_id]
        _STOP[task_id] = False
        scrape_progress.set_stop_check(lambda: _STOP.get(task_id, False))
        _start_progress(task, items)
        # 勾选了整理：先按预览计划整理，再生成 NFO/图片（生成时就落在新名字旁）
        if task.get("auto_rename"):
            _organize(task, items, force=bool(only_item_id))
            items = sdb.list_items(task_id)
            if only_item_id:
                items = [it for it in items if int(it["id"]) == only_item_id]
        # 生成阶段按作品并行：本地 5 部、网盘 2 部（网盘限速，开太多反而慢）
        todo = []
        for it in items:
            if int(it.get("id") or 0) == 0:
                continue
            if it.get("status") == "done" and not only_item_id:
                continue
            if it.get("status") == "failed" and not only_item_id:
                # 整理/生成失败的条目等「重试」，不自动重跑
                continue
            if it.get("match_status") not in ("bound", "manual"):
                sdb.update_item(it["id"], status="skipped",
                                error="尚未匹配 TMDB")
                sdb.add_log(task_id, "warn", "skip",
                            "%s：尚未匹配 TMDB，跳过" % (it.get("name") or ""),
                            item_id=it["id"])
                continue
            todo.append(it)
        task = sdb.get_task(task_id) or task
        workers = 2 if (task.get("source_type") or "local") == "cloud" else 5
        _generate_items(task_id, task, todo, workers)

        counts = sdb.refresh_counts(task_id)
        task = sdb.get_task(task_id)
        if task and task.get("status") not in ("cancelled", "paused"):
            sdb.update_task(task_id, status="done")
            _cleanup_override_files(task_id, only_item_id=only_item_id)
            sdb.add_log(task_id, "info", "done",
                        "刮削结束：%d 个作品，完成 %d，失败 %d" % (
                            counts["total"], counts["done"], counts["failed"]))
        elif task and task.get("status") == "cancelled":
            # 取消也是任务结束：清掉表记录和上传海报，避免缓存残留
            _cleanup_override_files(task_id, only_item_id=only_item_id)
        snap = _PROG.snapshot()
        if task and task.get("status") == "paused":
            _PROG.finish("已暂停：已完成 %d/%d" % (snap["done"], snap["total"]),
                         fill=False)
        elif task and task.get("status") == "cancelled":
            _PROG.finish("已取消", fill=False)
        else:
            _PROG.finish()
    except Exception as e:
        sdb.update_task(task_id, status="failed", error=str(e))
        sdb.add_log(task_id, "error", "task", "任务异常：%s" % e)
        try:
            _PROG.finish("异常结束", fill=False)
        except Exception:
            pass
    finally:
        scrape_progress.set_stop_check(None)
        _STOP.pop(int(task_id), None)
        with _ROOT_LOCKS_GUARD:
            _ROOT_LOCKS.clear()
        # 计划是一次性的：任务结束（完成/失败/取消）即删
        try:
            t = sdb.get_task(task_id) or {}
            if t.get("plan_token"):
                sdb.delete_plan(str(t["plan_token"]))
        except Exception:
            pass
        with _lock:
            _running.discard(task_id)
