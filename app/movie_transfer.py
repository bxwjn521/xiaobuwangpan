"""电影任务：一次性转存 + 下载 + 刷新飞牛媒体库。

与剧集任务（app/transfer.py）分开存储：
movie_tasks / movie_runs / movie_logs / movie_watch
"""
from __future__ import annotations

import json
import os
import threading
import time
import traceback
from pathlib import Path

from . import db, media, tasks, task_scrape
from .adapters.base import AuthExpired
from .registry import get_adapter
from .transfer import (
    _Cancelled,
    _cancel_enqueued,
    _check_cancel,
    _classify_error,
    _cross_result,
    _delete_cloud_folder,
    _dl_progress_text,
    _fmt_speed,
    _drop_same_name,
    _is_video_name,
    _final_media_refresh,
    _save_with_overwrite,
    _start_cross_transfer,
    _unique_names,
    _log_rename_summary,
    _make_stage_folder,
    _stage_actual_map,
    _staged_renamed_map,
    _cleanup_stage,
    _scrape_local_root,
    ensure_cloud_target_id,
    local_target_path,
    resolve_cloud_parent_id,
    rename_saved,
    rename_with_retry,
    save_files,
    task_folder_name,
    wait_saved_items,
    walk_share,
)

_stop = threading.Event()
_running_lock = threading.Lock()
_running_tasks: set[int] = set()
_cancel_runs: set[int] = set()
_watch_progress: dict[int, int] = {}
_watch_done: dict[int, set] = {}
_watch_peak: dict[tuple, int] = {}


def _log_finished_files(run_id, task_id, watch_id, ids):
    try:
        detail = db.download_progress_detail(ids, limit=300)
    except Exception:
        return
    total = len(detail)
    seen = _watch_done.setdefault(watch_id, set())
    for x in detail:
        if (x.get("status") or "") != "done":
            continue
        fid = x.get("id")
        if fid in seen:
            continue
        seen.add(fid)
        peak = _watch_peak.pop((watch_id, fid), 0)
        peak_text = _fmt_speed(peak) if peak > 0 else "—"
        _log(run_id, task_id, "info", "download",
             f"下载完成：{x.get('name')}  {peak_text}"
             f"  已完成 {len(seen)}/{total} 个")


def _peak_track(watch_id, detail):
    for x in detail:
        if (x.get("status") or "") in ("running", "pending", "queueing"):
            k = (watch_id, x.get("id"))
            sp = int(x.get("speed") or 0)
            if sp > _watch_peak.get(k, 0):
                _watch_peak[k] = sp


def _peak_clear(watch_id):
    for k in [k for k in _watch_peak if k[0] == watch_id]:
        _watch_peak.pop(k, None)
    _watch_done.pop(watch_id, None)


def _log(run_id: int, task_id: int, level: str, step: str, message: str,
         data=None):
    db.add_movie_log(run_id, task_id, level, step, message, data)
    try:
        print(f"[movie#{task_id}/{run_id}] {step} {message}", flush=True)
    except Exception:
        pass


def cancel_run(run_id: int):
    _cancel_runs.add(int(run_id))


def stop_run(task_id: int) -> bool:
    """停止电影任务：运行中取消；下载中暂停下载并结束本次运行。"""
    t = db.get_movie_task(task_id)
    if not t:
        return False
    runs = db.list_movie_runs(task_id, 10)
    active = [r for r in runs if (r.get("status") or "") in ("running", "downloading")]
    if not active:
        if (t.get("status") or "") in ("queued", "paused"):
            db.update_movie_task(task_id, status="idle", last_finish_at=time.time())
            return True
        return False
    from . import aria2, queues, tasks as _tasks
    touched = False
    for r in active:
        rid = int(r["id"])
        _cancel_runs.add(rid)
        touched = True
        if (r.get("status") or "") != "downloading":
            continue
        # 暂停本次运行的所有下载任务（按路径找 aria2 条目，兼容 gid 变化）
        try:
            queues.pause_task_downloads("movie", task_id)
        except Exception:
            pass
        try:
            ids = json.loads(r.get("download_tasks") or "[]")
        except Exception:
            ids = []
        for tid in (ids or []):
            try:
                dt = db.get_task(int(tid))
                if not dt or (dt.get("status") or "") in ("done", "failed"):
                    continue
                full = str(Path(dt.get("target_dir") or "") /
                           (dt.get("file_name") or ""))
                gid0 = str(dt.get("gid") or "")
                if gid0.startswith("qdl:"):
                    # 夸克分块下载不在 aria2 里，必须停线程
                    try:
                        from . import quark_dl
                        quark_dl.stop(int(tid))
                    except Exception:
                        pass
                gids = [g for g in (_tasks._aria2_gids_by_paths({full}) if full else [])
                        if not str(g).startswith("qdl:")]
                if gids:
                    aria2.pause_many(gids)
                elif dt.get("gid") and not gid0.startswith("qdl:"):
                    try:
                        aria2.pause(dt["gid"])
                    except Exception:
                        pass
                db.update_task(int(tid), status="paused", speed=0,
                               pause_reason="user",
                               gid=(gids[0] if gids else dt.get("gid")))
            except Exception:
                pass
        db.finish_movie_run(rid, "stopped", error="用户停止",
                            error_kind="cancelled")
        for w in db.list_waiting_movie_watches():
            if int(w.get("run_id") or 0) == rid:
                try:
                    db.delete_movie_watch(w["id"])
                except Exception:
                    pass
        _log(rid, task_id, "warn", "stop", "用户停止任务，已暂停下载")
    if touched:
        # 停止后清掉队列的自动恢复登记，否则 3 秒后会被 _resume_one 复活成 downloading
        try:
            from . import queues
            queues.forget("movie", task_id)
        except Exception:
            pass
        remaining = [r for r in db.list_movie_runs(task_id, 20)
                     if (r.get("status") or "") in ("running", "downloading")]
        if not remaining:
            db.update_movie_task(task_id, status="idle",
                                 last_finish_at=time.time())
    return touched


def _parse_movie_files(raw) -> list:
    if isinstance(raw, str):
        try:
            val = json.loads(raw or "[]")
        except Exception:
            return []
    else:
        val = raw
    return val if isinstance(val, list) else []


def run_now(task_id: int) -> int:
    t = db.get_movie_task(task_id)
    if not t:
        raise ValueError("任务不存在")
    if t.get("status") in ("running", "downloading"):
        raise RuntimeError("任务正在运行或等待下载，请稍后再试")
    with _running_lock:
        if int(task_id) in _running_tasks:
            raise RuntimeError("任务正在运行")
        _running_tasks.add(int(task_id))
    try:
        rid = db.start_movie_run(task_id, "manual")
        db.update_movie_task(task_id, status="running",
                             last_run_at=time.time(), last_error=None,
                             last_error_kind=None)
    except Exception:
        with _running_lock:
            _running_tasks.discard(int(task_id))
        raise
    threading.Thread(target=_execute_wrapper, args=(task_id, rid),
                     daemon=True, name=f"movie-run-{task_id}").start()
    return rid


def _execute_wrapper(task_id: int, run_id: int):
    try:
        _execute_sync(task_id, run_id)
    finally:
        with _running_lock:
            _running_tasks.discard(int(task_id))
        _cancel_runs.discard(int(run_id))
        try:
            from . import queues
            cur = db.get_movie_task(task_id)
            if cur and (cur.get("status") or "") not in ("running", "downloading"):
                queues.on_task_done("movie", task_id)
            else:
                queues.notify()
        except Exception:
            pass


def _execute_sync(task_id: int, run_id: int):
    task = db.get_movie_task(task_id)
    if not task:
        db.finish_movie_run(run_id, "failed", error="任务已删除",
                            error_kind="missing")
        return
    try:
        _log(run_id, task_id, "info", "start", "开始运行（电影任务）")
        a = get_adapter(task["drive"])
        a.ensure_auth()
        _check_cancel(run_id)
        _log(run_id, task_id, "info", "auth", "网盘登录状态正常")

        ctx = a.resolve_share(task.get("share_url") or "",
                              task.get("share_code") or "")
        _log(run_id, task_id, "info", "resolve", "分享链接解析成功")

        files = walk_share(a, ctx, "0", True, "根目录")
        by_id = {str(f.get("id") or ""): f for f in files}
        _log(run_id, task_id, "info", "scan",
             f"扫描分享完成：{len(files)} 个文件")

        wanted = _parse_movie_files(task.get("movie_files"))
        if not wanted:
            raise ValueError("任务没有勾选文件，请重新解析链接并勾选")
        matched, missing = [], []
        for it in wanted:
            fid = str(it.get("id") or "")
            src = by_id.get(fid)
            if not src:
                missing.append(it.get("name") or fid)
                continue
            full = (it.get("full_name") or it.get("new_name")
                    or src.get("name") or "")
            matched.append({**src, "new_name": full, "full_name": full})
        if missing:
            raise ValueError("分享内容已变化，找不到文件："
                             + "、".join(missing[:3])
                             + "（共 %d 个），请重新解析后保存" % len(missing))
        _log(run_id, task_id, "info", "filter",
             f"按勾选清单匹配 {len(matched)} 个文件")

        scrape_on = bool(int(task.get("scrape_enabled") or 0))
        stage_name = stage_id = cloud_root_id = ""
        if scrape_on:
            cloud_root_id = resolve_cloud_parent_id(
                a, task.get("cloud_parent_id"),
                task.get("cloud_parent_path"))
            stage_name, stage_id = _make_stage_folder(a, cloud_root_id, run_id)
            target_id = stage_id
            _log(run_id, task_id, "info", "cloud_dir",
                 "自动刮削模式：先转存到临时目录，再按模板整理到所选网盘目录",
                 {"target_id": target_id, "cloud_root_id": cloud_root_id})
            _check_cancel(run_id)
            save_result = save_files(a, ctx, matched, target_id) \
                if matched else {"saved": 0, "items": []}
            saved_items = save_result.get("items") or []
            if matched and not all(x.get("new_fid") for x in saved_items):
                actual = wait_saved_items(
                    a, target_id, [x.get("name") or "" for x in matched])
                by_id = {str(x.get("id") or ""): x for x in actual}
                fixed = []
                for x in matched:
                    row = by_id.get(str(x.get("id") or ""))
                    if row:
                        fixed.append({**x, "new_fid": str(row.get("id") or ""),
                                      "name": row.get("name") or x.get("name") or ""})
                saved_items = fixed
            actual_by_id = _stage_actual_map(a, target_id)
            renamed, name_map = _staged_renamed_map(saved_items, actual_by_id)
            rename_failed = 0
            _log(run_id, task_id, "info", "map",
                 f"自动刮削：已生成后台映射表 {len(name_map)} 条（暂不改名）")
        else:
            parent_id = str(task.get("cloud_parent_id") or "0")
            folder = task_folder_name(task)
            save_mode = str(task.get("save_mode") or "full")
            groups = task_scrape.movie_groups(task)
            by_group = {}
            for g in groups:
                for fid in g["ids"]:
                    by_group[str(fid)] = g
            _check_cancel(run_id)
            _log(run_id, task_id, "info", "save",
                 f"开始转存 {len(matched)} 个文件（{len(groups)} 部电影）")
            if folder:
                if save_mode == "full":
                    _delete_cloud_folder(a, parent_id, folder)
                    _log(run_id, task_id, "info", "clear",
                         f"全新模式：已删除云端文件夹「{folder}」")
                target_id = ensure_cloud_target_id(a, parent_id, folder)
                _log(run_id, task_id, "info", "cloud_dir",
                     f"云端目标目录就绪：{folder}")
            else:
                target_id = parent_id
                _log(run_id, task_id, "info", "cloud_dir",
                     f"未填写目标文件夹名，直接保存到所选目录")

            renamed = []
            saved_total = 0
            rename_failed = 0
            for g in groups:
                _check_cancel(run_id)
                gm = [m for m in matched
                      if str(m.get("id") or "") in g["ids"]]
                if not gm:
                    continue
                gid = target_id
                if g.get("folder"):
                    gid = ensure_cloud_target_id(a, target_id, g["folder"])
                    _log(run_id, task_id, "info", "movie_dir",
                         f"电影目录：{g['folder']}")
                gnames = [m.get("full_name") or "" for m in gm]
                # 目标文件夹名为空时保持老逻辑：同名覆盖，不整目录清空
                if folder and save_mode == "full":
                    save_result = save_files(a, ctx, gm, gid)
                else:
                    n_same = _drop_same_name(a, gid, gnames)
                    if n_same:
                        _log(run_id, task_id, "info", "incremental",
                             f"{g.get('folder') or folder or '所选目录'}：同名 {n_same} 个直接覆盖")
                    save_result = _save_with_overwrite(a, ctx, gm, gid, gnames)
                saved_total += int(save_result.get("saved") or 0)
                saved_items = save_result.get("items") or []
                if saved_items and all(x.get("new_fid") for x in saved_items):
                    for x in saved_items:
                        fid = x.get("new_fid")
                        old_name = x.get("name") or ""
                        new_name = x.get("full_name") or old_name
                        size = int(x.get("size") or 0)
                        ok = True
                        if new_name and new_name != old_name:
                            try:
                                # 两阶段改名：若目标名正好是另一个待改名文件的现名，
                                # 先把那个文件挪到临时名，避免 A 覆盖 B 的内容。
                                for _y in saved_items:
                                    _yid = _y.get("new_fid") or _y.get("id")
                                    if (str(_yid) != str(fid)
                                            and str(_y.get("name") or "") == new_name):
                                        _tmp = ".__rename_%s" % _yid
                                        try:
                                            a.rename(_yid, _tmp)
                                            _y["name"] = _tmp
                                        except Exception as e:
                                            raise RuntimeError(
                                                "目标名被占用且无法让位（%s）：%s"
                                                % (new_name, e))
                                        break
                                ok = rename_with_retry(a, fid, old_name, new_name,
                                                       run_id, task_id,
                                                       verify_parent=gid)
                            except Exception as e:
                                _log(run_id, task_id, "error", "rename",
                                     f"重命名失败 {old_name} → {new_name}：{e}")
                                ok = False
                        if not ok:
                            rename_failed += 1
                        renamed.append({"id": fid,
                                        "name": new_name if ok else old_name,
                                        "size": size,
                                        "movie_folder": g.get("folder") or ""})
                else:
                    actual = wait_saved_items(a, gid,
                                              [x.get("name") or "" for x in gm])
                    _n0 = len(renamed)
                    _stats = {}
                    renamed.extend(rename_saved(a, actual, gm, run_id, task_id,
                                                verify_parent=gid, stats=_stats))
                    rename_failed += _stats.get("failed", 0)
                    for _x in renamed[_n0:]:
                        _x["movie_folder"] = g.get("folder") or ""
            _log(run_id, task_id, "info", "save",
                 f"转存提交完成：{saved_total} 个文件")
        _log_rename_summary(run_id, task_id, renamed, rename_failed)
        _check_cancel(run_id)

        # 自动刮削：网盘先转存后刮削，再让本地/跨盘按定稿名预写元信息
        scrape_info = None
        if int(task.get("scrape_enabled") or 0):
            if scrape_on:
                scrape_info = task_scrape.after_cloud(
                    task, run_id, a, stage_id, renamed, name_map,
                    lambda lv, st, msg, data=None: _log(
                        run_id, task_id, lv, st, msg, data), "movie",
                    final_root_id=cloud_root_id)
                renamed = scrape_info.get("items") or renamed
                _cleanup_stage(
                    a, cloud_root_id, stage_id, stage_name,
                    lambda lv, st, msg, data=None: _log(
                        run_id, task_id, lv, st, msg, data))
                target_id = cloud_root_id
            else:
                name_map = task_scrape.build_name_map(matched, renamed)
                scrape_info = task_scrape.after_cloud(
                    task, run_id, a, target_id, renamed, name_map,
                    lambda lv, st, msg, data=None: _log(
                        run_id, task_id, lv, st, msg, data), "movie")
                renamed = scrape_info.get("items") or renamed
                for i, row in enumerate(name_map):
                    if i < len(renamed):
                        row["final"] = str(renamed[i].get("name") or "")
        else:
            name_map = []

        dest_dirs = {}
        for _x in renamed:
            _rel = str(_x.get("rel_dir") or "").strip().strip("/")
            _mf = _rel or str(_x.get("movie_folder") or "")
            _fid = str(_x.get("id") or "")
            if _mf and _fid:
                dest_dirs[_fid] = _mf
            if _mf and _x.get("name"):
                dest_dirs[str(_x.get("name"))] = _mf

        cross_thread = None
        if int(task.get("other_enabled") or 0) and renamed:
            _cross_local = ""
            if int(task.get("download_local", 1) or 0):
                try:
                    _cross_local = (_scrape_local_root(task) if scrape_on
                                    else local_target_path(task))
                except Exception:
                    _cross_local = ""
            cross_prepare = (task_scrape.make_cross_prepare(
                task, run_id, renamed, name_map,
                lambda lv, st, msg, data=None: _log(
                    run_id, task_id, lv, st, msg, data), "movie")
                if scrape_info is not None else None)
            cross_thread = _start_cross_transfer(
                task, run_id, a, target_id, renamed, "movie",
                should_cancel=(lambda: int(run_id) in _cancel_runs),
                local_dir=_cross_local, prepare=cross_prepare,
                dest_dirs=dest_dirs, log_fn=_log)

        if not int(task.get("download_local", 1) or 0):
            _log(run_id, task_id, "info", "done", "仅转存模式：不下载到本地")
            if cross_thread is not None:
                _log(run_id, task_id, "info", "cross", "等待跨盘转存完成…")
                cross_thread.join()
            elif scrape_info is not None:
                task_scrape.cross_prepare_adhoc(
                    task, run_id, renamed, name_map,
                    lambda lv, st, msg, data=None: _log(
                        run_id, task_id, lv, st, msg, data), "movie")
            cross_status, cross_error = _cross_result(run_id, "movie")
            cross_failed = (cross_status == "failed")
            media_status, media_error = _final_media_refresh(task, run_id, task_id, log_fn=_log)
            _last_err = cross_error if cross_failed else None
            _last_kind = "cross_transfer" if cross_failed else None
            db.finish_movie_run(
                run_id, "failed" if cross_failed else "done",
                matched=len(matched), saved=len(renamed), skipped=0,
                downloaded=0, download_tasks="[]",
                error=(cross_error if cross_failed else None),
                error_kind=("cross_transfer" if cross_failed else None),
                media_status=media_status, media_error=media_error)
            db.update_movie_task(
                task_id, status=("failed" if cross_failed else "done"),
                last_finish_at=time.time(),
                last_error=_last_err, last_error_kind=_last_kind)
            _log(run_id, task_id, "error" if cross_failed else "info", "done",
                 "任务结束：跨盘转存失败" if cross_failed else "任务结束")
            return

        local_target = (_scrape_local_root(task) if scrape_on
                        else local_target_path(task))
        Path(local_target).mkdir(parents=True, exist_ok=True)
        _log(run_id, task_id, "info", "local_dir",
             f"本地目标目录就绪：{local_target}")

        if int(task.get("scrape_enabled") or 0):
            task_scrape.prepare_local(
                task, run_id, local_target, renamed, name_map,
                lambda lv, st, msg, data=None: _log(
                    run_id, task_id, lv, st, msg, data), "movie")

        _check_cancel(run_id)
        task_ids = []
        files_total = 0
        folder_count = 0
        if scrape_on:
            nodes = []
            for x in renamed:
                name = x.get("name") or ""
                if not name:
                    continue
                node = {"id": x.get("id"), "name": name,
                        "size": int(x.get("size") or 0), "is_dir": False}
                rel = str(x.get("rel_dir") or "").strip().strip("/")
                if rel:
                    node["rel_dir"] = rel
                nodes.append(node)
            if nodes:
                res = tasks.enqueue_tree(task["drive"], nodes, local_target,
                                         origin="transfer")
                task_ids.extend(res.get("task_ids") or [])
                files_total += int(res.get("files") or 0)
        else:
            # 电影多部时，每部下到自己的文件夹；单部仍下到公共目标目录
            name_to_group = {}
            folder_to_group = {}
            for g in groups:
                folder_to_group[str(g.get("folder") or "")] = g
                for _n in g.get("names") or []:
                    name_to_group[_n] = g
            groups_nodes = {}
            fallback_nodes = []
            for x in renamed:
                name = x.get("name") or ""
                if not name:
                    continue
                g = folder_to_group.get(str(x.get("movie_folder") or ""))
                if g is None:
                    g = name_to_group.get(name)
                if g is None:
                    for n2, g2 in name_to_group.items():
                        if os.path.splitext(n2)[0] == os.path.splitext(name)[0]:
                            g = g2
                            break
                node = {"id": x.get("id"), "name": name,
                        "size": int(x.get("size") or 0), "is_dir": False}
                if g is None:
                    fallback_nodes.append(node)
                else:
                    groups_nodes.setdefault(id(g), (g, []))[1].append(node)

            for g, gnodes in groups_nodes.values():
                if not gnodes:
                    continue
                base = local_target
                if g.get("folder"):
                    base = os.path.join(local_target, g["folder"])
                    Path(base).mkdir(parents=True, exist_ok=True)
                    folder_count += 1
                res = tasks.enqueue_tree(task["drive"], gnodes, base,
                                         origin="transfer")
                task_ids.extend(res.get("task_ids") or [])
                files_total += int(res.get("files") or 0)
            if fallback_nodes:
                res = tasks.enqueue_tree(task["drive"], fallback_nodes,
                                         local_target, origin="transfer")
                task_ids.extend(res.get("task_ids") or [])
                files_total += int(res.get("files") or 0)

        if not task_ids:
            # 没有需要下载的文件
            if cross_thread is not None:
                _log(run_id, task_id, "info", "cross", "等待跨盘转存完成…")
                cross_thread.join()
            elif scrape_info is not None:
                task_scrape.cross_prepare_adhoc(
                    task, run_id, renamed, name_map,
                    lambda lv, st, msg, data=None: _log(
                        run_id, task_id, lv, st, msg, data), "movie")
            cross_status, cross_error = _cross_result(run_id, "movie")
            cross_failed = (cross_status == "failed")
            # 只要选了媒体库，任务结束前都刷新一次（不看之前流程结果）
            media_status, media_error = _final_media_refresh(
                task, run_id, task_id, log_fn=_log)
            _log(run_id, task_id, "info", "done", "没有需要下载的文件")
            _last_err = cross_error if cross_failed else None
            _last_kind = "cross_transfer" if cross_failed else None
            db.finish_movie_run(
                run_id, "failed" if cross_failed else "done",
                matched=len(matched), saved=len(renamed), skipped=0,
                downloaded=0, download_tasks="[]",
                error=(cross_error if cross_failed else None),
                error_kind=("cross_transfer" if cross_failed else None),
                media_status=media_status, media_error=media_error)
            db.update_movie_task(
                task_id, status=("failed" if cross_failed else "done"),
                last_finish_at=time.time(),
                last_error=_last_err, last_error_kind=_last_kind)
            return
        try:
            _check_cancel(run_id)
        except _Cancelled:
            _cancel_enqueued(task_ids)
            raise
        db.update_movie_run(run_id, status="downloading",
                            matched=len(matched), saved=len(renamed),
                            skipped=0, downloaded=0,
                            download_tasks=json.dumps(task_ids))
        _paused_by_manual = False
        try:
            from . import queues
            if queues.manual_waiting("movie") and not queues.is_manual("movie", task_id):
                _paused_by_manual = queues.pause_task_downloads("movie", task_id)
        except Exception:
            _paused_by_manual = False
        _log(run_id, task_id, "info", "download",
             f"已创建下载任务 {len(task_ids)} 条，文件 {files_total} 个"
             + (f"（{folder_count} 个电影文件夹）" if folder_count else ""),
             {"task_ids": task_ids})
        db.update_movie_task(task_id, status=("paused" if _paused_by_manual else "downloading"))
        db.create_movie_watch(task_id, run_id, task_ids, local_target,
                              task.get("media_library_guid") or "",
                              task.get("media_library_name") or "")
        _log(run_id, task_id, "info", "wait_download", "等待下载完成…")
    except _Cancelled:
        _log(run_id, task_id, "warn", "cancel", "运行已取消")
        db.finish_movie_run(run_id, "stopped", error="用户取消",
                            error_kind="cancelled")
        db.update_movie_task(task_id, status="idle",
                             last_finish_at=time.time())
    except AuthExpired as e:
        _log(run_id, task_id, "error", "auth", str(e))
        db.finish_movie_run(run_id, "failed", error=str(e), error_kind="auth")
        db.update_movie_task(task_id, status="failed", last_error=str(e),
                             last_error_kind="auth")
    except Exception as e:
        msg = f"{type(e).__name__}: {e}"
        kind = _classify_error(e)
        _log(run_id, task_id, "error", "error", msg,
             {"trace": traceback.format_exc()[-2000:]})
        db.finish_movie_run(run_id, "failed", error=msg, error_kind=kind)
        if kind == "share_invalid":
            db.update_movie_task(task_id, status="expired",
                                 last_error=msg, last_error_kind=kind)
        else:
            db.update_movie_task(task_id, status="failed", last_error=msg,
                                 last_error_kind=kind)


# ---------- 下载等待 + 媒体库刷新 ----------
def _watch_loop():
    while not _stop.is_set():
        try:
            for w in db.list_waiting_movie_watches():
                try:
                    _check_watch(w)
                except Exception:
                    traceback.print_exc()
        except Exception:
            traceback.print_exc()
        _stop.wait(5)


def _check_watch(w: dict):
    run = db.get_movie_run(w["run_id"])
    task = db.get_movie_task(w["task_id"])
    if not run or not task:
        _peak_clear(w["id"])
        _watch_progress.pop(w["id"], None)
        db.delete_movie_watch(w["id"])
        try:
            if run:
                db.cleanup_hidden_downloads_for_run(w["run_id"], "movie")
            else:
                db.delete_hidden_download_tasks(
                    _parse_movie_files(w.get("download_tasks")))
        except Exception:
            pass
        return
    if run.get("status") not in ("downloading", "running"):
        _peak_clear(w["id"])
        _watch_progress.pop(w["id"], None)
        db.delete_movie_watch(w["id"])
        try:
            db.cleanup_hidden_downloads_for_run(w["run_id"], "movie")
        except Exception:
            pass
        return
    ids = _parse_movie_files(w.get("download_tasks"))
    st = db.download_tasks_finished(ids)
    done_n = sum((x.get("done_n") or (1 if x.get("done") else 0))
                 for x in st.get("items") or [])
    if not st.get("finished"):
        if w.get("status") != "running":
            db.update_movie_watch(w["id"], status="running")
        db.update_movie_run(w["run_id"], downloaded=done_n)
        try:
            _detail = db.download_progress_detail(ids, limit=300)
        except Exception:
            _detail = []
        _peak_track(w["id"], _detail)
        _log_finished_files(w["run_id"], w["task_id"], w["id"], ids)
        _watch_progress[w["id"]] = done_n
        return

    _watch_progress.pop(w["id"], None)
    _log_finished_files(w["run_id"], w["task_id"], w["id"], ids)
    db.update_movie_run(w["run_id"], downloaded=done_n)

    cross_status = str(run.get("cross_status") or "")
    if cross_status == "running":
        if w.get("status") != "running":
            db.update_movie_watch(w["id"], status="running")
            _log(w["run_id"], w["task_id"], "info", "cross",
                 "下载已完成，等待跨盘转存结束…")
        return
    cross_failed = (cross_status == "failed")
    cross_error = str(run.get("cross_error") or "")

    media_status, media_error = _final_media_refresh(
        task, w["run_id"], w["task_id"], log_fn=_log)

    failed_n = 0
    for _it in (st.get("items") or []):
        if _it.get("status") in ("failed", "missing"):
            # 下载记录被删/丢失也算失败，不能显示任务成功
            failed_n += max(1, int(_it.get("failed_n") or 0))
        else:
            failed_n += int(_it.get("failed_n") or 0)

    if done_n <= 0:
        err = "全部下载失败"
        if cross_failed and cross_error:
            err += f"；{cross_error}"
        db.finish_movie_run(w["run_id"], "failed", downloaded=0,
                            error=err, error_kind="download",
                            media_status=media_status,
                            media_error=media_error)
        db.update_movie_task(w["task_id"], status="failed",
                             last_finish_at=time.time(),
                             last_error=err,
                             last_error_kind="download")
        _log(w["run_id"], w["task_id"], "error", "done", f"任务结束：{err}")
    elif failed_n > 0 and not cross_failed:
        err = f"{failed_n} 个文件下载失败"
        db.finish_movie_run(w["run_id"], "failed", downloaded=done_n,
                            error=err, error_kind="download",
                            media_status=media_status,
                            media_error=media_error)
        db.update_movie_task(w["task_id"], status="failed",
                             last_finish_at=time.time(),
                             last_error=err, last_error_kind="download")
        _log(w["run_id"], w["task_id"], "error", "done",
             f"任务结束：下载 {done_n} 个完成，{err}")
    elif cross_failed:
        err = cross_error or "跨盘转存失败"
        db.finish_movie_run(w["run_id"], "failed", downloaded=done_n,
                            error=err, error_kind="cross_transfer",
                            media_status=media_status,
                            media_error=media_error)
        db.update_movie_task(w["task_id"], status="failed",
                             last_finish_at=time.time(),
                             last_error=err,
                             last_error_kind="cross_transfer")
        _log(w["run_id"], w["task_id"], "error", "done",
             f"任务结束：下载 {done_n} 个完成，但{err}")
    else:
        db.finish_movie_run(w["run_id"], "done", downloaded=done_n,
                            media_status=media_status,
                            media_error=media_error)
        db.update_movie_task(w["task_id"], status="done",
                             last_finish_at=time.time(),
                             last_error=None,
                             last_error_kind=None)
        _log(w["run_id"], w["task_id"], "info", "done",
             f"任务完成，共下载 {done_n} 个文件"
             + (f"；媒体库刷新失败：{media_error}" if media_error else ""))
    db.update_movie_watch(w["id"], status="done", error=media_error)
    db.delete_movie_watch(w["id"])
    _peak_clear(w["id"])
    try:
        from . import queues
        queues.on_task_done("movie", w["task_id"])
    except Exception:
        pass


def start():
    if getattr(start, "_started", False):
        return
    start._started = True
    threading.Thread(target=_watch_loop, daemon=True,
                     name="movie-watch").start()


def stop():
    _stop.set()
