"""转存下载任务：分享浏览 -> 云端目标 -> 本地目标

一条任务 = 一次完整流程：
解析分享 -> 扫描来源目录 -> 过滤/重命名 -> 清空云端目标顶层 ->
转存 -> 等待 -> 云端重命名 -> 下载到本地 -> 等待下载 -> 刷新飞牛媒体库。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import threading
import time
import traceback
import uuid
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from pathlib import Path

from . import config, cron, db, media, tasks, task_scrape
from .adapters.base import AuthExpired, DriveError, ShareInvalid
from .local_perm import probe_writable
from .media_parser import (parse_media_name, rename_daily,
                           detect_language, quality_label, quality_rank,
                           language_tag, _cjk_to_int)
from .registry import get_adapter

DEFAULT_CRON = "0 8,18,20 * * *"
MAX_SCAN = 50000
MAX_DEPTH = 12
PREVIEW_LIMIT = 5000
SCAN_WORKERS = 4          # 分享目录并发扫描数（夸克接口别开太大，避免限流）
SCAN_CACHE_TTL = 30       # 重命名预览/过滤预览共用扫描结果的秒数

_SCAN_CACHE: dict = {}
_SCAN_CACHE_LOCK = threading.Lock()
_SCAN_INFLIGHT: dict = {}
_SHARE_CTX_CACHE: dict = {}
_SHARE_CTX_LOCK = threading.Lock()
_SHARE_CTX_TTL = 60


class LocalDirDenied(Exception):
    """本地目标目录没有写权限：前端据此弹出飞牛授权。"""

    def __init__(self, path: str, reason: str = "denied"):
        self.path = path
        self.reason = reason
        super().__init__("本地目录没有写入权限：%s" % path)

_started = False
_stop = threading.Event()
_cron_lock = threading.Lock()
_running_lock = threading.Lock()
_running_tasks: set[int] = set()
_cancel_runs: set[int] = set()
_pause_runs: set[int] = set()
_pause_cond = threading.Condition()
_watch_progress: dict[int, int] = {}
_watch_done: dict[int, set] = {}
_watch_peak: dict[tuple, int] = {}
_merge_threads: set[int] = set()
_merge_threads_lock = threading.Lock()
_MERGE_STATUS_WAITING = "waiting"
_MERGE_STATUS_PREPARING = "preparing"
_MERGE_STATUS_MERGING = "merging"
_MERGE_STATUS_SKIPPED = "skipped"
_MERGE_STATUS_DONE = "merged"
_MERGE_STATUS_FAILED = "failed"
_MERGE_STATUS_STOPPED = "stopped"
_MERGE_STATUS_SUBMITTED = "submitted"


def _log_finished_files(run_id, task_id, watch_id, ids):
    """逐条记录已完成/已失败的下载（含峰值速度、大小）。"""
    try:
        detail = db.download_progress_detail(ids, limit=300)
    except Exception:
        return
    try:
        _st = db.download_tasks_finished(ids)
        total = sum((x.get("total") if x.get("total") is not None
                     else (1 if x.get("status") else 0))
                    for x in (_st.get("items") or [])) or len(ids)
    except Exception:
        total = len(ids)
    seen = _watch_done.setdefault(watch_id, set())
    for x in detail:
        st = x.get("status") or ""
        if st not in ("done", "failed"):
            continue
        key = (x.get("id"), st)
        if key in seen:
            continue
        seen.add(key)
        if st == "done":
            peak = _watch_peak.pop((watch_id, x.get("id")), 0)
            peak_text = _fmt_speed(peak) if peak > 0 else "—"
            done_seen = sum(1 for k in seen
                            if isinstance(k, tuple) and k[1] == "done")
            _log(run_id, task_id, "info", "download",
                 f"下载完成：{x.get('name')}  {_fmt_size(x.get('size'))}"
                 f"  {peak_text}  已完成 {done_seen}/{total} 个")
        else:
            _log(run_id, task_id, "error", "download",
                 f"下载失败：{x.get('name')}  {_fmt_size(x.get('size'))}"
                 f"  {x.get('error') or ''}".rstrip())


def _peak_track(watch_id, detail):
    for x in detail:
        st = x.get("status") or ""
        if st in ("running", "pending", "queueing"):
            k = (watch_id, x.get("id"))
            sp = int(x.get("speed") or 0)
            if sp > _watch_peak.get(k, 0):
                _watch_peak[k] = sp


def _peak_clear(watch_id):
    for k in [k for k in _watch_peak if k[0] == watch_id]:
        _watch_peak.pop(k, None)
    _watch_done.pop(watch_id, None)
_last_cron_minute = None
_bad_cron_logged = ""


class _Cancelled(Exception):
    pass


def start():
    global _started
    if _started:
        return
    _started = True
    _stop.clear()
    try:
        _recover_merge_runs()
    except Exception:
        traceback.print_exc()
    try:
        _recover_cross_runs()
    except Exception:
        traceback.print_exc()
    try:
        n = db.cleanup_orphan_hidden_downloads()
        if n:
            print(f"[transfer] 已清理隐藏下载孤儿记录 {n} 条", flush=True)
    except Exception:
        traceback.print_exc()
    for name, fn in (("transfer-cron", _cron_loop),
                     ("transfer-watch", _watch_loop)):
        t = threading.Thread(target=fn, daemon=True, name=name)
        t.start()
    print("[transfer] scheduler started", flush=True)


def stop():
    _stop.set()


def get_cron() -> str:
    try:
        return (config.get_settings().get("transfer_cron") or DEFAULT_CRON).strip()
    except Exception:
        return DEFAULT_CRON


def set_cron(expr: str) -> str:
    expr = (expr or "").strip()
    cron.validate(expr)
    config.update_settings({"transfer_cron": expr})
    return expr


def _log(run_id: int, task_id: int, level: str, step: str, message: str,
         data=None):
    db.add_transfer_log(run_id, task_id, level, step, message, data)
    try:
        print(f"[transfer#{task_id}/{run_id}] {step} {message}", flush=True)
    except Exception:
        pass


def _run_download_ids(run: dict) -> list:
    ids = _load_json((run or {}).get("download_tasks"), [])
    out = []
    for x in (ids or []):
        try:
            out.append(int(x))
        except Exception:
            pass
    return out


def _download_full_path(dt: dict) -> str:
    if not dt:
        return ""
    name = dt.get("file_name") or ""
    if not name:
        return ""
    return str(Path(dt.get("target_dir") or "") / name)


def _aria2_gids_for(dt: dict) -> list:
    full = _download_full_path(dt)
    gids = []
    if full:
        try:
            gids = list(tasks._aria2_gids_by_paths({full}) or [])
        except Exception:
            gids = []
    gid = str(dt.get("gid") or "")
    if gid and gid not in gids:
        gids.append(gid)
    return gids


def _row_gids_map(rows: list) -> dict:
    """一次性给一批下载记录找 aria2 gid，避免每个文件都全量查询 aria2。"""
    need = any(not str(dt.get("gid") or "") for _tid, dt in rows)
    entries = {}
    if need:
        try:
            entries = tasks._aria2_entries_by_path() or {}
        except Exception:
            entries = {}
    out = {}
    for tid, dt in rows:
        gids = []
        gid = str(dt.get("gid") or "")
        if gid:
            gids.append(gid)
        for en in entries.get(_download_full_path(dt), []) or []:
            g = str(en.get("gid") or "")
            if g and g not in gids:
                gids.append(g)
        out[tid] = gids
    return out


def _pause_download_ids(ids: list) -> None:
    """暂停本次运行的下载（保留进度），不登记队列自动恢复。"""
    from . import aria2
    rows = []
    for tid in ids:
        try:
            dt = db.get_task(int(tid))
            if not dt or (dt.get("status") or "") in ("done", "failed"):
                continue
            rows.append((int(tid), dt))
        except Exception:
            pass
    gid_map = _row_gids_map(rows)
    pause_gids = []
    force_gids = []
    updates = []
    for tid, dt in rows:
        gid = str(dt.get("gid") or "")
        # 夸克分块任务不在 aria2 里，必须停线程
        if gid.startswith("qdl:"):
            try:
                from . import quark_dl
                quark_dl.stop(tid)
            except Exception:
                pass
        gids = [g for g in (gid_map.get(tid) or [])
                if not str(g).startswith("qdl:")]
        if gids:
            st = dt.get("status") or ""
            if st in ("queueing", "pending", "paused"):
                force_gids.extend(gids)
            else:
                pause_gids.extend(gids)
        # 没有 gid 的排队行也必须落库为 paused，否则调度器会继续把它拉起来
        updates.append((tid, gids[0] if gids else (gid or None)))
    if pause_gids:
        try:
            aria2.pause_many(list(dict.fromkeys(pause_gids)))
        except Exception:
            pass
    for g in list(dict.fromkeys(force_gids)):
        try:
            aria2.force_pause(g)
        except Exception:
            pass
    for tid, gid in updates:
        try:
            db.update_task(tid, status="paused", speed=0,
                           pause_reason="user", gid=gid)
        except Exception:
            pass


def _is_partial(path: str) -> bool:
    """文件是否仍处于未下载完状态（aria2 或夸克分块下载的续传标记）。"""
    p = str(path or "")
    return bool(p) and (os.path.exists(p + ".aria2")
                        or os.path.exists(p + ".qdl.json"))


def _remove_download_files(path: str) -> None:
    """删掉文件本体和两种下载器留下的续传/位图标记。"""
    for suf in ("", ".aria2", ".qdl.json", ".qdl.json.tmp"):
        try:
            x = str(path or "") + suf
            if x and os.path.isfile(x):
                os.remove(x)
        except OSError:
            pass


def _cleanup_paths_later(paths: list, gids: list) -> None:
    """延迟再删一次：aria2 forceRemove 之后仍可能把 .aria2 控制文件写回来。"""
    if not paths:
        return
    paths = [p for p in paths if p]

    def _run():
        from . import aria2
        for delay in (0.8, 2.5):
            time.sleep(delay)
            for p in paths:
                _remove_download_files(p)
            for gid in gids:
                try:
                    aria2.remove_result(gid)
                except Exception:
                    pass

    threading.Thread(target=_run, daemon=True,
                     name="transfer-stop-cleanup").start()


def _cleanup_run_downloads(run: dict, task_id: int) -> int:
    """停止时清理本次运行未完成的下载：删 aria2 条目、半成品文件、隐藏记录。

    已完成（done）的文件和记录保留，下次运行靠本地完整文件检查跳过。
    """
    from . import aria2
    remove_ids = []
    paths = []
    gids_all = []
    rows = []
    for tid in _run_download_ids(run):
        try:
            dt = db.get_task(int(tid))
            if not dt:
                continue
            if (dt.get("status") or "") == "done":
                continue
            rows.append((int(tid), dt))
        except Exception:
            pass
    gid_map = _row_gids_map(rows)
    for tid, dt in rows:
        try:
            full = _download_full_path(dt)
            # 夸克分块下载不在 aria2 里：先停线程再删文件，避免边删边写
            try:
                from . import quark_dl
                quark_dl.cancel(int(tid))
            except Exception:
                pass
            gids = [g for g in (gid_map.get(tid) or [])
                    if not str(g).startswith("qdl:")]
            for gid in gids:
                try:
                    aria2.remove(gid, force=True)
                except Exception:
                    pass
                gids_all.append(gid)
            if gids:
                time.sleep(0.15)
            if full:
                _remove_download_files(full)
                paths.append(full)
            remove_ids.append(int(tid))
        except Exception:
            pass
    if remove_ids:
        try:
            db.delete_tasks(remove_ids)
        except Exception:
            pass
    # aria2 可能在移除后才写回 .aria2；延迟再清一遍并清结果历史
    _cleanup_paths_later(paths, list(dict.fromkeys(gids_all)))
    return len(remove_ids)


def pause_run(task_id: int) -> bool:
    """暂停本次运行：下载阶段暂停 aria2；其他阶段在下个检查点停住。"""
    t = db.get_transfer_task(task_id)
    if not t:
        return False
    runs = [r for r in db.list_transfer_runs(task_id, 20)
            if (r.get("status") or "") in ("running", "downloading")]
    if not runs:
        return False
    for r in runs:
        rid = int(r["id"])
        _pause_runs.add(rid)
        ids = _run_download_ids(r)
        if ids:
            _pause_download_ids(ids)
        _log(rid, task_id, "info", "pause", "用户暂停本次运行")
    db.update_transfer_task(task_id, status="paused")
    with _pause_cond:
        _pause_cond.notify_all()
    return True


def resume_run(task_id: int) -> bool:
    """继续本次运行：解除暂停，下载队列/跨盘线程恢复；不重新扫描/转存。"""
    t = db.get_transfer_task(task_id)
    if not t:
        return False
    runs = [r for r in db.list_transfer_runs(task_id, 20)
            if (r.get("status") or "") in ("running", "downloading")]
    if not runs:
        if (t.get("status") or "") == "paused":
            db.update_transfer_task(task_id, status="idle")
        return False
    run_ids = {int(r["id"]) for r in runs}
    has_download = any((r.get("status") or "") == "downloading"
                       for r in runs)
    has_cross = any((r.get("cross_status") or "") == "running"
                    for r in runs)
    has_watch = False
    try:
        has_watch = any(
            int(w.get("run_id") or 0) in run_ids
            for w in db.list_waiting_transfer_watches())
    except Exception:
        has_watch = False
    has_thread = int(task_id) in _running_tasks
    # 只有确实没有任何存活执行上下文（下载 watch / 跨盘线程 / 主线程）时，
    # 才按停止 + 重新运行兜底；不能仅凭 _running_tasks 判断，准备线程在
    # 启动跨盘后会退出，此时跨盘线程仍活着。
    if not (has_download or has_cross or has_watch or has_thread):
        stop_run(task_id)
        run_now(task_id)
        return True
    for r in runs:
        rid = int(r["id"])
        _pause_runs.discard(rid)
        if (r.get("status") or "") == "downloading":
            for tid in _run_download_ids(r):
                try:
                    dt = db.get_task(int(tid))
                    if not dt or (dt.get("status") or "") != "paused":
                        continue
                    # 回到 pending，由调度器复用 aria2 条目继续下载
                    db.update_task(int(tid), status="pending", speed=0,
                                   pause_reason=None)
                except Exception:
                    pass
        _log(rid, task_id, "info", "resume", "用户继续本次运行")
    with _pause_cond:
        _pause_cond.notify_all()
    st = "downloading" if has_download else "running"
    db.update_transfer_task(task_id, status=st)
    return True


def _wait_if_paused(run_id: int) -> bool:
    """运行线程/跨盘线程的暂停闸门；返回是否已被取消。"""
    rid = int(run_id)
    with _pause_cond:
        while rid in _pause_runs and rid not in _cancel_runs:
            _pause_cond.wait(1.0)
    return rid in _cancel_runs


def _is_cancelled(run_id: int) -> bool:
    """只读判断本次运行是否已被用户停止（供刮削等长循环主动中断）。"""
    return int(run_id) in _cancel_runs


def stop_run(task_id: int) -> bool:
    """停止本次运行：终止运行并清理未完成的下载（队列/半成品/隐藏记录）。"""
    t = db.get_transfer_task(task_id)
    if not t:
        return False
    if (t.get("status") or "") == "queued":
        db.update_transfer_task(task_id, status="idle", queue_at=0)
        try:
            from . import queues
            queues.forget("series", task_id)
        except Exception:
            pass
        return True
    runs = [r for r in db.list_transfer_runs(task_id, 20)
            if (r.get("status") or "") in ("running", "downloading")]
    touched = False
    for r in runs:
        rid = int(r["id"])
        _cancel_runs.add(rid)
        _pause_runs.discard(rid)
        with _pause_cond:
            _pause_cond.notify_all()
        # 先删 watch，避免 watcher 继续下载完成后的跨盘/刮削/媒体库步骤
        for w in db.list_waiting_transfer_watches():
            if int(w.get("run_id") or 0) == rid:
                try:
                    db.delete_transfer_watch(w["id"])
                except Exception:
                    pass
                _watch_progress.pop(w["id"], None)
                _peak_clear(w["id"])
        try:
            from . import merge
            merge.cancel_transfer_run(rid)
        except Exception:
            pass
        # 先停未完成下载/清半成品，再结束运行（finish 会清理全部隐藏下载记录）
        n = _cleanup_run_downloads(r, task_id)
        db.finish_transfer_run(rid, "stopped", error="用户停止",
                               error_kind="cancelled")
        _log(rid, task_id, "warn", "stop",
             f"用户停止任务，已删除未完成下载 {n} 个及对应队列")
        touched = True
    if touched or (t.get("status") or "") == "paused":
        try:
            from . import queues
            queues.forget("series", task_id)
        except Exception:
            pass
        remaining = [r for r in db.list_transfer_runs(task_id, 20)
                     if (r.get("status") or "") in ("running", "downloading")]
        if not remaining:
            db.update_transfer_task(task_id, status="idle",
                                    last_finish_at=time.time())
        return True
    return False


def _check_cancel(run_id: int):
    if _wait_if_paused(run_id):
        raise _Cancelled()


def cancel_run(run_id: int):
    _cancel_runs.add(int(run_id))
    with _pause_cond:
        _pause_cond.notify_all()


def run_now(task_id: int, trigger: str = "manual"):
    t = db.get_transfer_task(task_id)
    if not t:
        raise ValueError("任务不存在")
    if t.get("status") in ("running", "downloading"):
        raise RuntimeError("任务正在运行或等待下载，请稍后再试")
    if (t.get("status") or "") == "paused":
        # 暂停中再次运行/定时触发 = 先按停止清理，再开一次全新运行
        stop_run(task_id)
        deadline = time.time() + 20
        while time.time() < deadline:
            with _running_lock:
                busy = int(task_id) in _running_tasks
            active = [r for r in db.list_transfer_runs(task_id, 10)
                      if (r.get("status") or "") in ("running", "downloading")]
            if not busy and not active:
                break
            time.sleep(0.2)
        else:
            raise RuntimeError("上一次运行正在停止，请稍后再试")
    with _running_lock:
        if int(task_id) in _running_tasks:
            raise RuntimeError("任务正在运行")
        _running_tasks.add(int(task_id))
    try:
        rid = db.start_transfer_run(task_id, trigger or "manual")
        db.update_transfer_task(task_id, status="running",
                                last_run_at=time.time(), last_error=None,
                                last_error_kind=None)
    except Exception:
        with _running_lock:
            _running_tasks.discard(int(task_id))
        raise
    threading.Thread(target=_execute_wrapper, args=(task_id, rid),
                     daemon=True, name=f"transfer-run-{task_id}").start()
    return rid


def _execute_wrapper(task_id: int, run_id: int):
    try:
        _execute_sync(task_id, run_id)
    finally:
        with _running_lock:
            _running_tasks.discard(int(task_id))
        _cancel_runs.discard(int(run_id))
        # 下载阶段暂停要跨越主线程：watch 还在跑时不能清掉暂停标记
        try:
            _run = db.get_transfer_run(int(run_id))
            if not _run or (_run.get("status") or "") != "downloading":
                _pause_runs.discard(int(run_id))
        except Exception:
            _pause_runs.discard(int(run_id))
        with _pause_cond:
            _pause_cond.notify_all()
        try:
            from . import queues
            cur = db.get_transfer_task(task_id)
            if cur and (cur.get("status") or "") not in ("running", "downloading"):
                queues.on_task_done("series", task_id)
            else:
                queues.notify()
        except Exception:
            pass


def _cron_loop():
    global _last_cron_minute
    while not _stop.is_set():
        try:
            now = _now_local()
            key = now.strftime("%Y-%m-%d %H:%M")
            if _last_cron_minute != key:
                _last_cron_minute = key
                due = []
                for t in db.list_transfer_tasks():
                    if not t.get("enabled"):
                        continue
                    if t.get("cron_enabled") is not None and not int(t.get("cron_enabled") or 0):
                        continue
                    expr = (t.get("cron") or "").strip()
                    if not expr:
                        continue
                    try:
                        c = cron.parse(expr)
                    except Exception:
                        continue
                    if not c.match(now):
                        continue
                    if (t.get("last_cron_key") or "") == key:
                        continue
                    due.append(t)
                if due:
                    threading.Thread(target=_run_due_tasks, args=(due, key),
                                     daemon=True, name="transfer-cron-run").start()
        except Exception:
            traceback.print_exc()
        _stop.wait(5)


def _run_due_tasks(due, key):
    if not _cron_lock.acquire(blocking=False):
        return
    try:
        for t in due:
            cur = db.get_transfer_task(t["id"])
            if not cur or not cur.get("enabled"):
                continue
            if cur.get("cron_enabled") is not None and not int(cur.get("cron_enabled") or 0):
                continue
            if (cur.get("last_cron_key") or "") == key:
                continue
            db.update_transfer_task(cur["id"], last_cron_key=key)
            st = cur.get("status") or "idle"
            if st == "expired":
                continue
            if st == "paused":
                # 暂停中到点 = 先按停止清理，再按本次定时开新运行
                try:
                    stop_run(cur["id"])
                except Exception:
                    traceback.print_exc()
                cur = db.get_transfer_task(cur["id"]) or cur
                st = cur.get("status") or "idle"
            if st in ("running", "downloading", "queued"):
                rid = db.start_transfer_run(cur["id"], "cron")
                _log(rid, cur["id"], "warn", "skip", "上次运行尚未完成，跳过本次")
                db.finish_transfer_run(rid, "skipped")
                continue
            from . import queues
            if queues.series_blocked():
                db.update_transfer_task(cur["id"], last_error=None,
                                        last_error_kind=None)
                queues.enqueue_series(cur["id"], trigger="cron")
                continue
            try:
                run_now(cur["id"], trigger="cron")
            except Exception:
                traceback.print_exc()
    finally:
        _cron_lock.release()


# ---------- 分享扫描 / 过滤 / 重命名 ----------
def _load_json(raw, default):
    if raw is None or raw == "":
        return default
    if isinstance(raw, (dict, list)):
        return raw
    try:
        return json.loads(raw)
    except Exception:
        return default


def _tz():
    try:
        return ZoneInfo(config.get("timezone") or "Asia/Shanghai")
    except Exception:
        return None


def _now_local():
    tz = _tz()
    return datetime.now(tz) if tz else datetime.now()


def next_run_for(task: dict):
    # 任务已停用（定时区勾选取消 / 列表停用）时不再自动触发，下次更新视为无
    if task.get("enabled") is not None and not int(task.get("enabled") or 0):
        return None
    # 定时勾选关闭时保留 cron 配置，但不参与定时触发
    if task.get("cron_enabled") is not None and not int(task.get("cron_enabled") or 0):
        return None
    expr = (task.get("cron") or "").strip()
    if not expr:
        return None
    try:
        c = cron.parse(expr)
    except Exception:
        return None
    cur = _now_local().replace(second=0, microsecond=0) + timedelta(minutes=1)
    for _ in range(525600):
        if c.match(cur):
            return cur.timestamp()
        cur += timedelta(minutes=1)
    return None


def _to_ms(v):
    if v is None or v == "":
        return 0
    if isinstance(v, (int, float)):
        n = float(v)
        return int(n * 1000) if n < 1e12 else int(n)
    s = str(v).strip().replace("T", " ")
    if not s:
        return 0
    tz = _tz()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            dt = datetime.strptime(s, fmt)
            if tz:
                dt = dt.replace(tzinfo=tz)
            return int(dt.timestamp() * 1000)
        except Exception:
            pass
    try:
        n = float(s)
        return int(n * 1000) if n < 1e12 else int(n)
    except Exception:
        return 0


_VIDEO_EXTS = {
    "mp4", "mkv", "avi", "mov", "wmv", "flv", "ts", "m2ts",
    "rmvb", "webm", "mpg", "mpeg", "m4v", "3gp",
}


def _is_video_name(name: str) -> bool:
    ext = os.path.splitext(name or "")[1].lstrip(".").lower()
    return ext in _VIDEO_EXTS


def _safe_name(name: str) -> str:
    s = (name or "").replace("/", "_").replace("\\", "_").strip()
    s = s.replace("\x00", "")
    if s in (".", "..", ""):
        return "未命名"
    return s


# 云盘目录名不能包含的字符：夸克对半角冒号直接返回「bad file name」，
# * ? " < > | 同理（各网盘规则一致）。统一按刮削整理的清洗方式：
# 冒号换全角，其余换空格；网盘与本地目录名保持一致。
_FOLDER_BAD_RE = re.compile(r'[*?"<>|\x00-\x1f]')


def clean_folder_name(name: str) -> str:
    s = str(name or "").strip()
    s = s.replace(":", "：")
    s = _FOLDER_BAD_RE.sub(" ", s)
    s = re.sub(r"\s{2,}", " ", s).strip(" .")
    return s


def task_folder_name(task: dict) -> str:
    """任务的目标文件夹名（落库前已清洗，老任务运行时兜底清洗）。"""
    return clean_folder_name((task.get("target_folder") or "").strip().strip("/"))


def _pad_episode(val: str) -> str:
    if val and val.isdigit():
        n = int(val)
        if n < 100:
            w = 2
        elif n < 1000:
            w = 3
        else:
            w = len(str(n))
        return str(n).zfill(w)
    return val


def _expand_repl(match, repl: str) -> str:
    def ref(m):
        n = int(m.group(1))
        try:
            val = match.group(n)
        except IndexError:
            val = ""
        if val is None:
            val = ""
        return _pad_episode(val) if n == 1 else val
    return re.sub(r"\\(\d+)", ref, repl)


def apply_rename(name: str, rule: str, repl: str, full: bool = False) -> str:
    name = name or ""
    if not rule:
        return name
    if repl:
        repl = re.sub(r"\$(\d+)", lambda m: "\\" + m.group(1), repl)
    try:
        rx = re.compile(rule)
        sub = lambda m: _expand_repl(m, repl or "")
        if full:
            out = rx.sub(sub, name)
        else:
            base, dot, ext = name.rpartition(".")
            if not dot:
                base, ext = name, ""
            out = rx.sub(sub, base) + (("." + ext) if ext else "")
    except re.error as e:
        raise ValueError(f"重命名正则无效：{e}")
    out = (out or "").strip()
    return out or name


def _split_ext(name: str):
    base, dot, ext = (name or "").rpartition(".")
    if not dot:
        return name or "", ""
    return base, ext


def _dedupe_new_names(items: list, only_included: bool = True) -> None:
    """去掉语种后缀后同集多版本会重名：给每个文件补源文件名的语种备注。

    例如同一集保留国语/日语两个版本，最终名分别是
    「… - S01E1203（国）.mp4」「… - S01E1203（日）.mp4」；
    中英/国粤双语写「（中英双语）」「（国粤双语）」。
    预览和任务运行共用同一套规则，保证看到的最终文件名就是落盘名。
    """
    groups = {}
    for it in items or []:
        if only_included and not it.get("included", True):
            continue
        nm = it.get("new_name") or ""
        if not nm:
            continue
        groups.setdefault(nm, []).append(it)
    for nm, arr in groups.items():
        if len(arr) < 2:
            continue
        arr.sort(key=lambda x: str(x.get("name") or ""))
        base, ext = _split_ext(nm)
        tail = ("." + ext) if ext else ""
        used = {}
        for it in arr:
            orig = str(it.get("name") or "")
            tag = language_tag(orig)
            if not tag:
                q = quality_label(orig)
                tag = "原声" + ((" " + q) if q else "")
            # 同语种仍撞名（例如手动保留同语种多版本）时再用画质区分
            label = tag
            if label in used:
                q = quality_label(orig)
                if q and q not in tag:
                    label = tag + " " + q
                if label in used:
                    used[tag] = used.get(tag, 1) + 1
                    label = tag + " " + str(used[tag])
            used[label] = used.get(label, 1)
            it["new_name"] = "%s（%s）%s" % (base, label, tail)


_VARIETY_DEFAULT_REPL = ("{task}-S{season:02d}E{episode:02d}-"
                         "{date}期-第{period}期{part}")
_VARIETY_PART_ORDER = {"上": 0, "中": 1, "下": 2}
_VARIETY_E_RE = re.compile(r"(?i)(?<![A-Za-z0-9])S\d{1,3}E(\d{1,5})(?!\d)")
_VARIETY_PERIOD_NUM = r"(?:\d{1,4}|[零〇一二两三四五六七八九十百]{1,5})"


def _variety_old_default_repl(tpl: str) -> bool:
    """旧版综艺默认模板（含把 {task} 替换成任务名后的形式）需要迁移到新模板。"""
    t = str(tpl or "").strip()
    if not t:
        return True
    if t in ("{date}-期{part}", "{date}-期"):
        return True
    if t == "{task} - S{season:02d}E{episode:02d} - {date}期":
        return True
    # 旧默认模板保存时 {task} 通常已经替换为任务名
    return bool(re.fullmatch(
        r".+?\s-\sS\{season:02d\}E\{episode:02d\}\s-\s\{date\}期", t))


def _extract_date_ymd(name: str) -> str:
    s = str(name or "")
    for m in re.finditer(r"(?<!\d)((?:19|20)\d{2})[._-](\d{1,2})[._-](\d{1,2})(?!\d)", s):
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if 1 <= mo <= 12 and 1 <= d <= 31:
            return "%04d-%02d-%02d" % (y, mo, d)
    for m in re.finditer(r"(?<!\d)((?:19|20)\d{2})(\d{2})(\d{2})(?!\d)", s):
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if 1 <= mo <= 12 and 1 <= d <= 31:
            return "%04d-%02d-%02d" % (y, mo, d)
    return ""


def _variety_period(info, orig: str = ""):
    """原文件名里明确写出的「第N期」期号；没有则 None。

    只在文件名里真的出现「第N期」时才输出「第几期」段，避免给 SxxEyy
    或纯日期文件凭空补出「第1期」。
    """
    s = str(orig or "")
    if s:
        m = re.search(r"第\s*(" + _VARIETY_PERIOD_NUM + r")\s*期", s)
        if m:
            v = _cjk_to_int(m.group(1))
            if v is not None:
                return int(v)
        m = re.search(r"(?<![\d.])(\d{1,4})\s*期", s)
        return int(m.group(1)) if m else None
    per = getattr(info, "variety_period", None) if info is not None else None
    if per is not None:
        try:
            return int(per)
        except Exception:
            pass
    return None


def _variety_date_ymd(info, orig: str = "") -> str:
    d = str(getattr(info, "date", "") or "") if info is not None else ""
    if len(d) == 8 and d.isdigit():
        return "%s-%s-%s" % (d[:4], d[4:6], d[6:8])
    return _extract_date_ymd(orig)


def _variety_part(info, orig: str = "") -> str:
    part = str(getattr(info, "part", "") or "") if info is not None else ""
    if part in ("上", "中", "下"):
        return part
    m = re.search(r"第\s*" + _VARIETY_PERIOD_NUM
                  + r"\s*期\s*[（(\[【]?\s*([上中下])", orig or "")
    if not m:
        m = re.search(r"期\s*[（(\[【]?\s*([上中下])", orig or "")
    return m.group(1) if m else ""


def _variety_key_from_name(name: str):
    """从目标目录已有文件名识别综艺同一集键，用于沿用原 E 号。"""
    nm = str(name or "")
    date_ymd = _extract_date_ymd(nm)
    period = None
    part = ""
    pm = re.search(r"第\s*(" + _VARIETY_PERIOD_NUM + r")\s*期(.*)$", nm)
    if pm:
        period = _cjk_to_int(pm.group(1))
        mp = re.match(r"[\s:：\-–—_.·]*[（(\[【]?\s*([上中下])",
                      pm.group(2) or "")
        if mp:
            part = mp.group(1)
    if not part:
        mp = re.search(r"期\s*[（(\[【]?\s*([上中下])", nm)
        if mp:
            part = mp.group(1)
    if date_ymd:
        return ("d", date_ymd.replace("-", ""), part)
    if period is not None:
        return ("p", period, part)
    return ("",)


def _variety_sort_key(info, orig: str = ""):
    period = _variety_period(info, orig)
    date_ymd = _variety_date_ymd(info, orig)
    part = _variety_part(info, orig)
    pr = _VARIETY_PART_ORDER.get(part, -1)
    name = str(orig or "")
    if period is not None:
        return (0, period, pr, date_ymd, name)
    if date_ymd:
        return (1, date_ymd, pr, "", name)
    return (2, 0, pr, "", name)


def _variety_existing_plan(names):
    """已有目标文件名 -> (最大 E 号, 识别键 -> E 号)。

    旧版本曾出现同 E 号不同文件（第N期上/下都 E04），检测到这种冲突时
    不沿用旧编号，让本次列表从 01 重新顺排。
    """
    entries = []
    for raw in names or []:
        nm = os.path.basename(str(raw or ""))
        m = _VARIETY_E_RE.search(nm)
        if not m:
            continue
        entries.append((_variety_key_from_name(nm), int(m.group(1))))
    ep_to_keys = {}
    for key, ep in entries:
        ep_to_keys.setdefault(ep, set()).add(key)
    if any(len(ks) > 1 for ks in ep_to_keys.values()):
        entries = []
    max_ep = max([ep for _, ep in entries], default=0)
    key_map = {}
    for key, ep in sorted(entries, key=lambda x: x[1]):
        if key and key[0] and key not in key_map:
            key_map[key] = ep
    return max_ep, key_map


def _assign_variety_episodes(items, existing_names):
    """items: [(info, orig)]，按整批列表排序后从 01/已有最大 E+1 顺排分配 E 号。

    已有目标文件里能识别到的同一集沿用原 E 号；新集接着最大 E 号往后排。
    返回 {items 下标: E 号}。
    """
    max_ep, key_map = _variety_existing_plan(existing_names)
    order = sorted(range(len(items)),
                   key=lambda i: _variety_sort_key(items[i][0], items[i][1]))
    out = {}
    used = set()
    pending = []
    for i in order:
        info, _orig = items[i]
        k = _variety_key(info)
        if k and k[0] and k in key_map and key_map[k] not in used:
            ep = key_map[k]
            out[i] = ep
            used.add(ep)
        else:
            pending.append(i)
    next_ep = max_ep + 1
    for i in pending:
        while next_ep in used:
            next_ep += 1
        out[i] = next_ep
        used.add(next_ep)
        next_ep += 1
    return out


def _variety_existing_names(payload: dict, adapter=None) -> list:
    """读取目标目录（本地 + 主网盘）已有文件名，用于 E 号续排。"""
    names = []
    try:
        if int(payload.get("download_local", 1) or 0):
            parent = str(payload.get("local_parent") or "").strip()
            if parent and os.path.isdir(parent) and tasks.path_allowed(parent):
                folder = task_folder_name(payload)
                join = int(payload.get("local_join_target", 1) or 0)
                p = Path(parent)
                if folder and join:
                    p = p / folder
                    lang = lang_folder_name(payload) if (folder and join) else ""
                    if lang:
                        p = p / lang
                    season = season_folder_name(payload) if (folder and join) else ""
                    if season:
                        p = p / season
                if p.is_dir():
                    names.extend([x for x in os.listdir(p) if (p / x).is_file()])
    except Exception:
        pass
    try:
        if adapter is not None:
            parent = resolve_cloud_parent_id(
                adapter, payload.get("cloud_parent_id"),
                payload.get("cloud_parent_path"))
            folder = task_folder_name(payload)
            join = int(payload.get("cloud_join_target", 1) or 0)
            tid = parent
            ok = True
            if folder and join:
                tid = _find_subdir_id(adapter, parent, folder)
                if not tid:
                    ok = False
                if ok:
                    lang = lang_folder_name(payload) if (folder and join) else ""
                    if lang:
                        tid = _find_subdir_id(adapter, tid, lang)
                        if not tid:
                            ok = False
                if ok:
                    season = season_folder_name(payload) if (folder and join) else ""
                    if season:
                        tid = _find_subdir_id(adapter, tid, season)
                        if not tid:
                            ok = False
            if ok and tid:
                for x in (adapter.list_dir(tid) or []):
                    if not x.get("is_dir"):
                        names.append(str(x.get("name") or ""))
    except Exception:
        pass
    return names


def _render_variety_repl(tpl: str, name: str, season: int, ep: int,
                         date_s: str, part: str, orig: str,
                         period=None) -> str:
    """渲染综艺任务默认/模板重命名。

    时间缺失时移除 `{date}期` 整段及其前后的连字符；无期数时移除
    `-第{period}期{part}` 整段；日期格式为 YYYY-MM-DD。
    """
    raw_tpl = str(tpl or "")
    t = raw_tpl
    if not date_s:
        t = re.sub(r"(?:\s*[-–—]\s*)?\{date\}\s*(?:[-–—]\s*)?期", "", t)
    else:
        d = date_s.replace("-", ".") if "{date}-" in raw_tpl else date_s
        t = t.replace("{date}", d)
    if period is None:
        t = re.sub(r"(?:\s*[-–—]\s*)?第\s*\{period(?::[^{}]*)?\}\s*期"
                   r"\s*(?:\{part\})?", "", t)
    else:
        t = re.sub(r"\{period(?::0?(\d+)d)?\}",
                   lambda m: str(int(period)).zfill(
                       int(m.group(1)) if m.group(1) else 0), t)
    t = t.replace("{task}", name).replace("剧集名称", name)
    t = t.replace("{title}", name).replace("节目名", name).replace("剧集名", name)
    t = re.sub(r"\{season(?::0?(\d+)d)?\}",
               lambda m: str(season).zfill(int(m.group(1)) if m.group(1) else 0), t)
    t = re.sub(r"\{episode(?::0?(\d+)d)?\}",
               lambda m: str(ep).zfill(int(m.group(1)) if m.group(1) else 0), t)
    t = t.replace("$1", str(ep))
    if not date_s:
        t = t.replace("{date}", "")
    t = t.replace("{part}", part or "")
    if part and "{part}" not in raw_tpl:
        t = t + part
    t = re.sub(r"[（(]\s*[)）]", "", t)
    sep = " - " if re.search(r"\s[-–—]\s", raw_tpl) else "-"
    t = re.sub(r"(?:\s*[-–—]\s*){2,}", sep, t)
    t = re.sub(r"(\s*[-–—]\s*)+$", "", t)
    t = re.sub(r"^(\s*[-–—]\s*)+", "", t)
    t = re.sub(r"\s{2,}", " ", t)
    return t.strip(" .-_\u3000")


def build_new_name(orig: str, parents, task_name: str, rule: str,
                   repl: str, full: bool, mode: str = "smart",
                   info=None, lang: str = "",
                   force_daily: bool = False, lib: str = "episode",
                   episode_no=None) -> str:
    """按前端选择的模式重命名。

    mode=smart（默认正则）：后台用识别库，任务名 + SxxEyy；识别不出保留原名。
    mode=regex（提取正则）：完全使用用户配置的旧正则 + 映射表。
    lib=variety（综艺库）：按综艺模板改名；episode_no 为整批列表顺排的 E 号，
    未传时回退用期号/集号。
    lang: 多语种并存时追加的语种后缀（如 "国语"），已包含则不重复加。
    """
    mode = "regex" if str(mode or "").lower() == "regex" else "smart"
    if mode == "regex":
        # 语种只用于过滤/合并，不再写进最终文件名（预览与落盘一致）
        return _safe_name(apply_rename(orig, rule, repl, full))
    if not str(rule or "").strip():
        return orig
    info = info or parse_media_name(orig, kind=lib, parents=parents)
    tpl = str(repl or "").strip()
    if lib == "variety":
        if info.is_daily:
            if not (info.is_daily_episode or force_daily):
                return orig
        elif not getattr(info, "is_variety_episode", False):
            return orig
        name = (task_name or "").strip() or "未命名任务"
        if _variety_old_default_repl(tpl):
            tpl = _VARIETY_DEFAULT_REPL
        season = int(info.season or 1)
        period = _variety_period(info, orig)
        if episode_no is not None:
            ep = int(episode_no)
        else:
            ep = period
            if ep is None:
                ep = (info.variety_period
                      if info.variety_period is not None else info.episode)
            if ep is None:
                pm = re.search(r"第\s*(\d{1,4})\s*期", orig or "")
                if pm:
                    ep = int(pm.group(1))
            if ep is None:
                ep = 1
        date_s = _variety_date_ymd(info, orig)
        part = _variety_part(info, orig)
        out = _render_variety_repl(
            tpl or _VARIETY_DEFAULT_REPL,
            name, season, int(ep), date_s, part, orig, period=period)
        if not out:
            return orig
        base = _safe_name(out)
        _, ext = _split_ext(orig)
        return base + (("." + ext) if ext else "")
    if info.is_daily:
        if not (info.is_daily_episode or force_daily):
            return orig
        # 日期类模板：{date} → 2026.11.14，默认 2026.11.14-期
        if tpl and "{date}" in tpl:
            d = info.date or ""
            if len(d) == 8:
                d = "%s.%s.%s" % (d[:4], d[4:6], d[6:8])
            part = info.part or ""
            out = tpl.replace("{date}", d).replace("{part}", part)
            # 旧模板没有 {part} 时，日期综艺的上/中/下自动补在末尾
            if part and "{part}" not in tpl:
                out = out + part
            base = _safe_name(out)
            _, ext = _split_ext(orig)
            return base + (("." + ext) if ext else "")
        return rename_daily(orig, force=force_daily)
    ep = info.episode
    if ep is None:
        # 纯集数文件名（1097.mp4 / 1203国语.mp4）用默认正则兜底识别
        ep = _smart_episode_fallback(orig, rule)
    if ep is None:
        return orig
    season = info.season or 1
    name = (task_name or "").strip() or "未命名任务"
    if tpl:
        # 默认正则模式也允许自定义「重命名正则」模板：
        # 支持 {task}/剧集名称、{season:02d}、{episode:02d}、$1
        ep2 = str(ep).zfill(2) if ep < 100 else str(ep)
        out = tpl.replace("{task}", name).replace("剧集名称", name)
        out = re.sub(r"\{season(?::0?(\d+)d)?\}",
                     lambda m: str(season).zfill(int(m.group(1)) if m.group(1) else 0),
                     out)
        out = re.sub(r"\{episode(?::0?(\d+)d)?\}",
                     lambda m: str(ep).zfill(int(m.group(1)) if m.group(1) else 0),
                     out)
        out = out.replace("$1", ep2)
        base = _safe_name(out)
    else:
        base = _safe_name("%s - S%02dE%02d" % (name, season, ep))
    _, ext = _split_ext(orig)
    return base + (("." + ext) if ext else "")


def _with_lang_suffix(name: str, lang: str) -> str:
    """在扩展名之前追加语种后缀；文件名里已经出现该语种时不重复加。"""
    if not lang:
        return name
    base, ext = _split_ext(name)
    if lang in base:
        return name
    return _safe_name(base + " " + lang) + (("." + ext) if ext else "")


def name_preview(payload: dict) -> dict:
    parents = payload.get("parents") or []
    if isinstance(parents, str):
        parents = [p for p in parents.replace("\\", "/").split("/") if p]
    task_name = str(payload.get("task_name") or "")
    rule = str(payload.get("rule") or "")
    repl = str(payload.get("repl") or "")
    full = bool(payload.get("full", True))
    mode = "regex" if str(payload.get("mode") or "").lower() == "regex" else "smart"
    names = payload.get("names")
    if not isinstance(names, list) or not names:
        names = [payload.get("name") or ""]
    names = [str(n) for n in names if str(n or "").strip()]
    if not names:
        return {"ok": False, "error": "没有可用的示例文件"}

    first = None
    lib = _task_library(payload.get("task_type") or payload.get("lib") or "series")
    transfer_rows = []
    for nm in names[:100]:
        info = parse_media_name(nm, kind=lib, parents=parents)
        new_name = build_new_name(nm, parents, task_name, rule, repl, full,
                                  mode, info, lib=lib)
        transfer_rows.append((nm, info, new_name))
    # 自动刮削：同时按最终落盘规则（刮削模板 + TMDB 季集/日期优先级）算最终名
    scrape_rows = []
    scrape_task = payload.get("scrape")
    if (isinstance(scrape_task, dict)
            and int(scrape_task.get("scrape_enabled") or 0)
            and str(scrape_task.get("task_type")
                    or payload.get("task_type") or "").lower() != "movie"):
        try:
            st = dict(scrape_task)
            st["name"] = str(st.get("name") or task_name or "")
            st.setdefault("task_type", payload.get("task_type") or "series")
            sres = task_scrape.preview_scrape_names(
                st, [{"name": nm, "logical": nn, "parents": parents}
                     for nm, _info, nn in transfer_rows])
            scrape_rows = sres.get("items") or []
        except Exception:
            traceback.print_exc()
            scrape_rows = []
    for idx, (nm, info, new_name) in enumerate(transfer_rows):
        skip = _item_library_skip(info, lib)
        row = {"ok": True, "sample": nm, "new_name": new_name,
               "skip": skip, "info": info.as_dict()}
        if idx < len(scrape_rows) and scrape_rows[idx]:
            row["scrape_name"] = scrape_rows[idx].get("scrape_name") or ""
            row["scrape_rel_dir"] = scrape_rows[idx].get("scrape_rel_dir") or ""
        if first is None:
            first = row
        if mode == "smart":
            identifiable = bool(
                (lib == "variety" and info.is_variety_episode)
                or (info.is_daily and info.is_daily_episode)
                or (not info.is_daily and info.episode is not None))
        else:
            identifiable = bool(new_name and new_name != nm)
        if identifiable and new_name and (new_name != nm or
                                           (lib == "variety"
                                            and info.is_variety_episode)):
            row["found"] = True
            return row
    first["found"] = False
    return first


def find_sample(payload: dict) -> dict:
    """遍历来源目录，返回第一个能成功重命名的文件作为示例。"""
    drive = str(payload.get("drive") or "").strip()
    if not drive:
        raise ValueError("缺少网盘")
    a = get_adapter(drive)
    a.ensure_auth()
    ctx = payload.get("share_ctx")
    if not isinstance(ctx, dict) or not ctx:
        ctx = a.resolve_share(payload.get("share_url") or "",
                              payload.get("share_code") or "")
    source_id = str(payload.get("source_folder_id") or "0")
    recursive = bool(payload.get("recursive"))
    source_name = str(payload.get("source_folder_name") or "")
    task_name = str(payload.get("task_name") or "")
    rule = str(payload.get("rule") or "")
    repl = str(payload.get("repl") or "")
    full = bool(payload.get("full", True))
    mode = "regex" if str(payload.get("mode") or "").lower() == "regex" else "smart"
    filt = payload.get("filter")
    if not isinstance(filt, dict):
        filt = {}
    exclude_ids = {str(x) for x in (payload.get("force_exclude_ids") or [])}
    lib = _task_library(payload.get("task_type") or payload.get("lib") or "series")
    files = walk_share_cached(a, ctx, source_id, recursive, source_name)
    scanned = 0
    for f in files:
        scanned += 1
        if scanned > 5000:
            break
        if str(f.get("id") or "") in exclude_ids:
            continue
        nm = f.get("name") or ""
        info = parse_media_name(nm, kind=lib, parents=f.get("_parent_names"))
        if _item_library_skip(info, lib):
            continue
        new_name = build_new_name(nm, f.get("_parent_names"), task_name,
                                  rule, repl, full, mode, info, lib=lib)
        if mode == "smart":
            ok = bool(
                (lib == "variety" and info.is_variety_episode)
                or (info.is_daily and info.is_daily_episode)
                or (not info.is_daily and info.episode is not None))
        else:
            ok = bool(new_name and new_name != nm)
        if ok and new_name and (new_name != nm or
                                (lib == "variety" and info.is_variety_episode)):
            # 示例不能取被过滤规则排除的文件（后缀/大小/日期/文件名/集数）
            keep, _why = match_filters(f, new_name, filt, rule, mode, lib)
            if not keep:
                continue
            return {"ok": True, "found": True, "sample": nm,
                    "new_name": new_name, "scanned": scanned,
                    "total": len(files)}
    return {"ok": True, "found": False, "sample": "", "scanned": scanned,
            "total": len(files)}


def parse_mapping(text: str) -> dict:
    out = {}
    for i, line in enumerate((text or "").splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            raise ValueError(f"映射表第 {i} 行缺少 =")
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip()
        if not k or not v:
            raise ValueError(f"映射表第 {i} 行格式不对")
        if "/" in v or "\\" in v:
            raise ValueError(f"映射表第 {i} 行新文件名不能包含路径")
        out[k] = v
    return out


def apply_mapping(name: str, mapping: dict, original: str = "") -> str:
    if not mapping:
        return name
    if name in mapping:
        return mapping[name]
    if original and original in mapping:
        return mapping[original]
    return name


def extract_episode(name: str, regex: str):
    if not regex:
        return None
    try:
        m = re.search(regex, name or "")
    except re.error as e:
        raise ValueError(f"集数正则无效：{e}")
    if not m:
        return None
    s = m.group(1) if m.groups() else m.group(0)
    d = re.search(r"\d+", s or "")
    return int(d.group(0)) if d else None


_QUALITY_RX = (
    (3, re.compile(r"(?i)(4k|2160p|uhd)")),
    (2, re.compile(r"(?i)(1080p|2k|1440p)")),
    (1, re.compile(r"(?i)(720p)")),
)


def _quality_score(name: str) -> int:
    for score, rx in _QUALITY_RX:
        if rx.search(name or ""):
            return score
    return 0


def _guess_episode(name: str):
    n = name or ""
    m = (re.search(r"(?i)\bS\d{1,3}E(\d{1,4})\b", n)
         or re.search(r"(?i)\bE(?:P)?\s*0*(\d{1,4})\b", n))
    if m:
        return int(m.group(1))
    m = re.search(r"第\s*0*(\d{1,4})\s*[集话期]", n)
    if m:
        return int(m.group(1))
    m = re.search(r"(?:\b|^)0*(\d{1,3})(?:[.\-_ ]|$)", n)
    if m:
        v = int(m.group(1))
        if 1 <= v <= 999:
            return v
    return None


# 语种/字幕词：识别集数前临时去掉用，不影响原文件名和语种过滤
_LANG_STRIP_RX = re.compile(
    r"(?i)(国语|普通话|国配|中配|粤语|广东话|港配|台配|台语|台湾配音|"
    r"英语|英文|日语|日配|韩语|韩配|双语|双音轨|双语音|中字|简体|繁体|"
    r"mandarin|cantonese|english|japanese|korean|"
    r"dual[._-]?audio|(?<![A-Za-z])eng(?![A-Za-z])|"
    r"(?<![A-Za-z])jpn(?![A-Za-z])|(?<![A-Za-z])kor(?![A-Za-z]))"
)

# 明显是分辨率/年份的数字，不当成集数
_BARE_NOT_EPISODE = {360, 480, 540, 576, 720, 1080, 1440, 2160, 4320}


def _smart_episode_fallback(name: str, rule: str = ""):
    """智能识别失败时的兜底：1080.mp4、1203国语.mp4 这类「纯集数」文件名。

    只把语种词临时去掉后，用默认提取正则或结尾数字取集数；
    分辨率/年份等数字跳过。识别不出返回 None。
    """
    base, ext = _split_ext(name or "")
    cands = [base]
    cleaned = _LANG_STRIP_RX.sub("", base)
    cleaned = re.sub(r"[.\-_\s]+", " ", cleaned).strip()
    if cleaned and cleaned != base:
        cands.append(cleaned)
    for c in cands:
        if not c:
            continue
        full = c + (("." + ext) if ext else "")
        ep = extract_episode(full, rule) if rule else None
        if ep is not None and ep > 0 and ep not in _BARE_NOT_EPISODE:
            return ep
        m = re.search(r"(?<!\d)(\d{1,5})(?!\d)\s*$", c)
        if m:
            v = int(m.group(1))
            if v > 0 and v not in _BARE_NOT_EPISODE and not (1900 <= v <= 2099):
                return v
    return None


def _task_library(task_or_type) -> str:
    """剧集库 / 综艺库：剧集（含电影任务以外）用 episode，综艺任务用 variety。"""
    if isinstance(task_or_type, dict):
        t = str(task_or_type.get("task_type") or "series").lower()
    else:
        t = str(task_or_type or "series").lower()
    return "variety" if t == "variety" else "episode"


def _variety_key(info) -> tuple:
    """综艺「同一集」判定键：日期+上/中/下，或纯第N期。"""
    if info is None:
        return ("",)
    if getattr(info, "date", None):
        return ("d", info.date, getattr(info, "part", "") or "")
    per = getattr(info, "variety_period", None)
    if per is not None:
        return ("p", int(per), getattr(info, "part", "") or "")
    return ("",)


def _item_library_skip(info, lib: str) -> bool:
    """按识别库判断是否属于花絮/非正片（综艺）或日期非正剧。"""
    if lib == "variety":
        return bool(getattr(info, "is_variety", False)
                    and not getattr(info, "is_variety_episode", False))
    return bool(info.is_daily and not info.is_daily_episode)


def _item_episode(it: dict, episode_regex: str = "", mode: str = "smart",
                  lib: str = "episode"):
    name = it.get("name") or ""
    if lib == "variety":
        info = parse_media_name(name, kind="variety",
                                parents=it.get("_parent_names"))
        if info.variety_period is not None:
            return int(info.variety_period)
        return None
    if str(mode or "").lower() != "regex":
        info = parse_media_name(name, parents=it.get("_parent_names"))
        if info.is_daily:
            return None
        if info.episode is not None:
            return info.episode
        # 纯集数文件名（1097.mp4 / 1203国语.mp4）识别库拿不到，走默认正则兜底
        return _smart_episode_fallback(name, episode_regex)
    if episode_regex:
        ep = extract_episode(name, episode_regex)
        if ep is not None:
            return ep
    return _guess_episode(name)


def dedupe_same_episode(items: list, episode_regex: str = "",
                        mode: str = "smart", skip_ids=None,
                        lib: str = "episode") -> list:
    """同一季、同一集、同一语种有多个文件时，只保留画质最高（其次体积最大）的一个。

    注意 key 必须带 season + lang：只按集号会把 S01E05/S02E05、国语/日语
    误判成同集，整季转存会丢一半文件。
    综艺库按「日期+上/中/下 / 第N期」判定，没有这些时按最终文件名。
    """
    def _key(it):
        if lib == "variety":
            k = it.get("_variety_key")
            if k and k[0]:
                return k
            nm = str(it.get("new_name") or it.get("name") or "")
            nm = re.sub(r"\.[^.]+$", "", nm).strip()
            return ("n", nm) if nm else None
        ep = _item_episode(it, episode_regex, mode)
        if ep is None:
            return None
        season = it.get("season")
        if season is None:
            info = parse_media_name(it.get("name") or "",
                                    parents=it.get("_parent_names"))
            season = info.season
        lang = it.get("lang")
        if lang is None:
            lang = detect_language(it.get("name") or "")
        return (season if season is not None else 1, ep, lang or "")

    skip_ids = {str(x) for x in (skip_ids or set())}
    best = {}
    forced_keep = set()
    for idx, it in enumerate(items or []):
        k = _key(it)
        if k is None:
            continue
        if it.get("forced") or str(it.get("id") or "") in skip_ids:
            forced_keep.add(idx)
            continue
        name = (it.get("name") or "") + " " + (it.get("new_name") or "")
        score = (_quality_score(name), int(it.get("size") or 0))
        prev = best.get(k)
        if prev is None or score > prev[0]:
            best[k] = (score, idx)
    keep = {v[1] for v in best.values()} | forced_keep
    out = []
    for idx, it in enumerate(items or []):
        if _key(it) is None or idx in keep:
            out.append(it)
    return out


def merge_multi_versions(items: list, keep_langs=None, keep_ids=None,
                         pick: str = "best") -> list:
    """同集同语种只保留一个最优版本。

    - keep_langs 非空时只保留这些语种（未标记语种不受影响）
    - keep_ids 里手动指定的文件优先保留，可突破「每组一个」
    - 识别不出集数的文件原样保留
    """
    raw_langs = [str(x) for x in (keep_langs or []) if str(x)]
    none_langs = "__none__" in raw_langs
    keep_langs = {x for x in raw_langs if x != "__none__"}
    keep_ids = {str(x) for x in (keep_ids or []) if str(x)}
    groups = {}
    out = []
    for it in items:
        ep = it.get("episode")
        if ep is None:
            out.append(it)
            continue
        lang = it.get("lang") or ""
        if lang and not it.get("forced"):
            if none_langs or (keep_langs and lang not in keep_langs):
                continue
        k = (it.get("season") or 1, ep, lang)
        groups.setdefault(k, []).append(it)
    for arr in groups.values():
        picked = [x for x in arr if str(x.get("id")) in keep_ids]
        if picked:
            out.extend(picked)
            continue
        key = lambda x: (x.get("score") or 0, int(x.get("size") or 0))
        best = min(arr, key=key) if str(pick).lower() == "worst" else max(arr, key=key)
        out.append(best)
    return out


def match_filters(item: dict, new_name: str, filt: dict,
                  episode_regex: str = "", mode: str = "smart",
                  lib: str = "episode") -> tuple[bool, str]:
    if not filt:
        return True, ""
    mtime = int(item.get("mtime") or 0)
    after = filt.get("mtime_after")
    before = filt.get("mtime_before")
    if after and mtime and mtime < _to_ms(after):
        return False, "修改时间早于下限"
    if before and mtime and mtime > _to_ms(before):
        return False, "修改时间晚于上限"
    orig = item.get("name") or new_name or ""
    suffixes = filt.get("suffixes") or []
    if isinstance(suffixes, str):
        suffixes = [x for x in re.split(r"[,，\s]+", suffixes) if x]
    if suffixes:
        ext = orig.rsplit(".", 1)[-1].lower() if "." in orig else ""
        allowed = {str(x).strip().lower().lstrip(".") for x in suffixes}
        suffix_mode = str(filt.get("suffix_mode") or "include").lower()
        if suffix_mode == "exclude":
            if ext in allowed:
                return False, f"后缀 {ext} 已排除"
        elif ext not in allowed:
            return False, f"后缀 {ext or '无'} 不匹配"
    pat = filt.get("name_pattern") or ""
    if pat:
        try:
            if not re.search(pat, orig):
                return False, "文件名不匹配"
        except re.error as e:
            raise ValueError(f"文件名正则无效：{e}")
    emin = filt.get("episode_min")
    emax = filt.get("episode_max")
    if lib != "variety" and ((emin not in (None, "")) or (emax not in (None, ""))):
        ep = _item_episode({"name": item.get("name") or new_name,
                           "_parent_names": item.get("_parent_names")},
                          episode_regex, mode)
        if ep is None:
            return False, "未提取到集数"
        if emin not in (None, "") and ep < int(emin):
            return False, f"集数 {ep} 小于 {emin}"
        if emax not in (None, "") and ep > int(emax):
            return False, f"集数 {ep} 大于 {emax}"
    size_mb = (item.get("size") or 0) / 1024 / 1024
    smin = filt.get("size_min_mb")
    smax = filt.get("size_max_mb")
    if smin not in (None, "") and size_mb < float(smin):
        return False, "文件太小"
    if smax not in (None, "") and size_mb > float(smax):
        return False, "文件太大"
    return True, ""


def walk_share(a, ctx: dict, folder_id: str, recursive: bool,
               root_name: str = "") -> list:
    out = []

    def add_file(it, parents):
        mt = int(it.get("mtime") or 0)
        if mt and mt < 100000000000:   # 光鸭等返回秒，统一成毫秒
            mt *= 1000
        out.append({**it, "mtime": mt,
                    "_parent_names": list(parents)})

    base = [root_name] if (root_name and str(folder_id or "0") != "0") else []

    if not recursive:
        d = a.list_share(ctx, folder_id or "0") or []
        items = d.get("items") if isinstance(d, dict) else d
        for it in (items or []):
            if not it.get("is_dir"):
                add_file(it, base)
                if len(out) >= MAX_SCAN:
                    break
        return out

    # 非夸克网盘保持原来的串行递归，避免并发触碰到适配器内部的签名/会话状态。
    if getattr(a, "key", "") != "quark":
        def rec(fid, depth, parents):
            if depth > MAX_DEPTH or len(out) >= MAX_SCAN:
                return
            d = a.list_share(ctx, fid or "0") or []
            items = d.get("items") if isinstance(d, dict) else d
            for it in (items or []):
                if it.get("is_dir"):
                    rec(it.get("path") or it.get("id"), depth + 1,
                        parents + [it.get("name") or ""])
                else:
                    add_file(it, parents)
                if len(out) >= MAX_SCAN:
                    return
        rec(folder_id or "0", 0, base)
        return out

    # 夸克多层分享目录并发扫描：串行时每个目录都要等一次完整请求，
    # 深层目录多时会几十秒甚至更久。按层并发（每层最多 4 个目录），
    # 结果顺序为层序，不影响过滤/重命名本身。
    from concurrent.futures import ThreadPoolExecutor
    frontier = [(folder_id or "0", 0, base)]
    with ThreadPoolExecutor(max_workers=SCAN_WORKERS) as pool:
        while frontier and len(out) < MAX_SCAN:
            level = frontier
            frontier = []
            futs = [pool.submit(a.list_share, ctx, fid or "0")
                    for fid, _depth, _parents in level]
            for (fid, depth, parents), fut in zip(level, futs):
                d = fut.result() or []
                items = d.get("items") if isinstance(d, dict) else d
                for it in (items or []):
                    if it.get("is_dir"):
                        if depth + 1 <= MAX_DEPTH:
                            frontier.append((it.get("path") or it.get("id"),
                                             depth + 1,
                                             parents + [it.get("name") or ""]))
                    else:
                        add_file(it, parents)
                    if len(out) >= MAX_SCAN:
                        break
                if len(out) >= MAX_SCAN:
                    break
    return out


# ---------------- ZIP 自动解压 ----------------
# 分享里的 ZIP 未转存前读不了包内清单（preview_tree 返回 file not found），
# 所以预览阶段先临时转存到网盘、读完清单立即删除；执行阶段再转存到任务临时目录。
_ARCHIVE_EXTS = (".zip", ".rar", ".7z")
_ZIP_PREVIEW_TTL = 1800
_ZIP_PREVIEW_CACHE: dict = {}
_ZIP_PREVIEW_LOCK = threading.Lock()
# 预览异步任务（读取大包时前端轮询/SSE 展示进度）
_PREVIEW_JOBS: dict = {}
_PREVIEW_JOBS_LOCK = threading.Lock()
_PREVIEW_JOB_TTL = 1800
# 这些数字出现在「1080-2160」这类分辨率/尺寸里，不当成集数范围
_FAKE_RANGE = {480, 576, 720, 1080, 1440, 2160, 4320}


def _is_archive(name: str) -> bool:
    return str(name or "").strip().lower().endswith(_ARCHIVE_EXTS)


def _zip_name_range(name: str):
    """从压缩包名里猜集数范围：001-029.zip -> (1, 29)；猜不出返回 None。"""
    for m in re.finditer(r"(\d{1,4})\s*[-~～至]\s*(\d{1,4})", str(name or "")):
        lo, hi = int(m.group(1)), int(m.group(2))
        if lo <= 0 or hi <= 0 or lo >= hi:
            continue
        if lo in _FAKE_RANGE or hi in _FAKE_RANGE:
            continue
        if hi > 2000:
            continue
        return lo, hi
    return None


def _episode_filter_range(filters: dict):
    try:
        lo = filters.get("episode_min")
        hi = filters.get("episode_max")
        lo = int(lo) if lo not in (None, "") else None
        hi = int(hi) if hi not in (None, "") else None
    except (TypeError, ValueError):
        return None
    if lo is None and hi is None:
        return None
    return (lo, hi)


def _zip_out_of_range(name: str, rng) -> bool:
    """包名集数范围与过滤范围完全不相交时返回 True（可跳过预览转存）。"""
    r = _zip_name_range(name)
    if not r:
        return False          # 猜不出范围：保守处理，不跳过
    lo, hi = r
    flo, fhi = rng
    if flo is not None and hi < flo:
        return True
    if fhi is not None and lo > fhi:
        return True
    return False


def _zip_payload(zip_item: dict) -> dict:
    return {
        "id": zip_item.get("id"),
        "name": zip_item.get("name"),
        "size": zip_item.get("size"),
        "share_fid_token": zip_item.get("share_fid_token") or zip_item.get("id"),
        "type": 0,
        "etag": "",
    }


def _preview_zip_data(a, ctx: dict, zip_item: dict, pwd: str,
                      preview_parent: str, preview_name: str) -> dict:
    """把分享 ZIP 临时转存到网盘、读包内清单后立即删除（30 分钟缓存）。"""
    zid = str(zip_item.get("id") or "")
    size = int(zip_item.get("size") or 0)
    key = (zid, size, pwd or "")
    now = time.time()
    with _ZIP_PREVIEW_LOCK:
        hit = _ZIP_PREVIEW_CACHE.get(key)
        if hit and hit[0] > now:
            return hit[1]
    tmp_id = ensure_cloud_target_id(a, preview_parent, preview_name)
    # 这是预览专用目录，先把上次中断留下的残留清空，避免占空间和转存撞名
    try:
        for x in (a.list_dir(tmp_id) or []):
            if x.get("id"):
                a.delete([x.get("id")], parent_id=tmp_id)
    except Exception:
        pass
    saved = save_files(a, ctx, [_zip_payload(zip_item)], tmp_id, timeout=180)
    new_fid = ""
    for x in saved.get("items") or []:
        if x.get("new_fid"):
            new_fid = str(x["new_fid"])
            break
    if not new_fid:
        raise DriveError("quark", "ZIP 临时转存失败：%s"
                         % (zip_item.get("name") or ""))
    try:
        data = a.preview_archive_all(new_fid, pwd)
    finally:
        try:
            a.delete([new_fid], tmp_id)
        except Exception:
            pass
    with _ZIP_PREVIEW_LOCK:
        _ZIP_PREVIEW_CACHE[key] = (now + _ZIP_PREVIEW_TTL, data)
    return data


def _delete_empty_cloud_dir(a, parent_id: str, name: str) -> bool:
    """只删空目录，避免误删并发预览正在写入的 ZIP。"""
    name = (name or "").strip()
    if not name:
        return False
    try:
        for x in (a.list_dir(parent_id) or []):
            if x.get("is_dir") and (x.get("name") or "") == name:
                if not (a.list_dir(x.get("id")) or []):
                    a.delete([x.get("id")], parent_id=parent_id)
                    return True
    except Exception:
        pass
    return False


def _zip_nodes(zip_item: dict, data: dict, base_parents: list) -> list:
    """包内文件 -> 虚拟文件节点，现有过滤/重命名逻辑可直接使用。"""
    out = []
    zid = str(zip_item.get("id") or "")
    for x in data.get("files") or []:
        if x.get("is_folder"):
            continue
        name = str(x.get("file_name") or "")
        if not name:
            continue
        parents = list(base_parents or [])
        path = str(x.get("path") or "").strip().strip("/")
        if path:
            parents.extend([p for p in path.split("/") if p])
        out.append({
            "id": "%s#%s" % (zid, x.get("path_no")),
            "name": name,
            "size": int(x.get("size") or 0),
            "mtime": int(zip_item.get("mtime") or 0),
            "is_dir": False,
            "_parent_names": parents,
            "_zip_fid": zid,
            "_zip_name": zip_item.get("name") or "",
            "_zip_path_no": x.get("path_no"),
            "_zip_item": zip_item,
            "_virtual_zip": True,
        })
    return out


def _expand_zip_preview(a, ctx: dict, files: list, pwd: str, filters: dict,
                        preview_parent: str, preview_name: str,
                        log=None, progress=None) -> tuple:
    """预览用：把扫描结果里的 ZIP 逐个展开成包内文件。

    分享内的 ZIP 必须先真实转存到网盘才能读清单，所以这里会串行转存
    每个包；progress 回调用来给前端汇报「第几个 / 共几个、当前包名」。
    """
    zips = [f for f in files if _is_archive(f.get("name"))]
    if not zips:
        return files, [], []
    rng = _episode_filter_range(filters)
    out = [f for f in files if not _is_archive(f.get("name"))]
    errors = []
    skipped = []
    total = len(zips)
    for i, z in enumerate(zips):
        name = z.get("name") or ""
        size = int(z.get("size") or 0)
        def _report(done, message):
            if progress:
                try:
                    progress({"stage": "zip", "done": done, "total": total,
                              "message": message})
                except Exception:
                    pass
        if rng and _zip_out_of_range(name, rng):
            if log:
                log("info", "zip", "跳过 ZIP（包名集数范围不匹配）：%s" % name)
            skipped.append({"name": name, "size": size,
                            "reason": "包名集数范围不匹配"})
            _report(i + 1, "跳过 %s（包名集数范围不匹配）" % name)
            continue
        _report(i, "读取压缩包 %d/%d：%s（%s）"
                % (i + 1, total, name, _fmt_size(size)))
        try:
            data = _preview_zip_data(a, ctx, z, pwd, preview_parent,
                                     preview_name)
        except Exception as e:
            errors.append({"name": name, "error": str(e)})
            if log:
                log("warn", "zip", "读取 ZIP 失败：%s（%s）" % (name, e))
            _report(i + 1, "压缩包 %s 读取失败" % name)
            continue
        if log:
            log("info", "zip", "读取 ZIP 完成：%s（%d 个文件）"
                % (name, len(data.get("files") or [])))
        out.extend(_zip_nodes(z, data, z.get("_parent_names") or []))
        _report(i + 1, "已读取 %d/%d：%s" % (i + 1, total, name))
    _delete_empty_cloud_dir(a, preview_parent, preview_name)
    return out, errors, skipped


def _prepare_unzip_sources(a, ctx: dict, task: dict, run_id: int, task_id: int,
                           files: list, filters: dict) -> tuple:
    """执行用：把 ZIP 转存到任务临时目录、读清单、展开成虚拟节点。

    返回 (合并后的 files, zip_map, tmp_name)。
    zip_map: {zip_fid: {"item": zip_item, "fid": 云端zip fid, "nodes": [...]}}
    """
    zips = [f for f in files if _is_archive(f.get("name"))]
    plain = [f for f in files if not _is_archive(f.get("name"))]
    if not zips:
        return files, {}, ""
    target_id = ensure_cloud_target(a, task)
    tmp_name = "_unzip_tmp_%d_%d" % (int(task_id), int(run_id))
    tmp_id = ensure_cloud_target_id(a, target_id, tmp_name)
    rng = _episode_filter_range(filters)
    pwd = task.get("unzip_password") or ""
    zip_map = {}
    nodes = []
    try:
        for z in zips:
            if rng and _zip_out_of_range(z.get("name"), rng):
                _log(run_id, task_id, "info", "zip",
                     "跳过 ZIP（包名集数范围不匹配）：%s" % (z.get("name") or ""))
                continue
            _check_cancel(run_id)
            _log(run_id, task_id, "info", "zip",
                 "转存 ZIP：%s" % (z.get("name") or ""))
            saved = save_files(a, ctx, [_zip_payload(z)], tmp_id)
            fid = ""
            for x in saved.get("items") or []:
                if x.get("new_fid"):
                    fid = str(x["new_fid"])
                    break
            if not fid:
                raise DriveError("quark", "ZIP 转存失败：%s"
                                 % (z.get("name") or ""))
            data = a.preview_archive_all(fid, pwd)
            _log(run_id, task_id, "info", "zip",
                 "读取 ZIP 完成：%s（%d 个文件）"
                 % (z.get("name") or "", len(data.get("files") or [])))
            znodes = _zip_nodes(z, data, z.get("_parent_names") or [])
            nodes.extend(znodes)
            zip_map[str(z.get("id"))] = {"item": z, "fid": fid,
                                        "nodes": znodes}
    except Exception:
        try:
            _delete_cloud_folder(a, target_id, tmp_name)
        except Exception:
            pass
        raise
    return plain + nodes, zip_map, tmp_name


def _place_extracted(a, run_id: int, task_id: int, tmp_id: str,
                     target_id: str, items: list) -> list:
    """把临时目录里解压出的文件按 new_name 改名并移到目标目录。"""
    want = {}
    for it in items:
        want.setdefault(str(it.get("name") or ""), []).append(it)
    found = []

    def _walk(fid, depth=0):
        if depth > 8:
            return
        for x in a.list_dir(fid) or []:
            if x.get("is_dir"):
                _walk(x.get("id"), depth + 1)
            else:
                found.append(x)

    _walk(tmp_id)
    out = []
    for f in found:
        name = str(f.get("name") or "")
        arr = want.get(name)
        if not arr:
            continue
        it = arr.pop(0)
        new_name = str(it.get("new_name") or name)
        fid = f.get("id")
        if not fid:
            continue
        if new_name != name:
            ok = rename_with_retry(a, fid, name, new_name, run_id, task_id,
                                   verify_parent=tmp_id)
            if not ok:
                new_name = name
        try:
            a.move([fid], target_id)
        except Exception as e:
            _log(run_id, task_id, "error", "zip",
                 "移动解压产物失败：%s（%s）" % (new_name, e))
            continue
        out.append({"id": fid, "name": new_name,
                    "size": int(f.get("size") or 0),
                    "_seq": it.get("_seq")})
    return out


def _execute_unzip(a, ctx: dict, task: dict, run_id: int, task_id: int,
                   target_id: str, tmp_name: str, zip_map: dict,
                   zip_matched: list) -> list:
    """逐个 ZIP：查次数 -> 云解压 -> 等完成 -> 产物改名落位。"""
    if not zip_map or not zip_matched:
        return []
    hit = {}
    for it in zip_matched:
        hit.setdefault(str(it.get("_zip_fid") or ""), []).append(it)
    pwd = task.get("unzip_password") or ""
    tmp_id = ensure_cloud_target_id(a, target_id, tmp_name)
    out = []
    try:
        for zid, info in zip_map.items():
            items = hit.get(zid) or []
            if not items:
                continue
            zitem = info.get("item") or {}
            zname = zitem.get("name") or ""
            _check_cancel(run_id)
            zfid = info.get("fid")
            if not zfid:
                raise DriveError("quark", "ZIP 云端 fid 丢失：%s" % zname)
            rt = a.archive_right_times(zfid) or {}
            if not rt.get("base_enough", True):
                raise DriveError("quark", "今日解压次数不足或会员已过期：%s"
                                 % zname)
            _log(run_id, task_id, "info", "zip",
                 "提交云解压：%s（命中 %d 个文件）" % (zname, len(items)))
            tid = a.unarchive(zfid, tmp_id, pwd)
            last = [-1]

            def _prog(p, _name=zname, _last=last):
                pct = max(0, min(100, int(p) // 10))
                if pct != _last[0]:
                    _last[0] = pct
                    _log(run_id, task_id, "info", "zip",
                         "解压中 %s：%d%%" % (_name, pct))

            a.wait_archive_task(tid, timeout=1800, on_progress=_prog)
            _log(run_id, task_id, "info", "zip", "解压完成：%s" % zname)
            out.extend(_place_extracted(a, run_id, task_id, tmp_id,
                                        target_id, items))
    finally:
        try:
            _delete_cloud_folder(a, target_id, tmp_name)
        except Exception as e:
            _log(run_id, task_id, "warn", "zip",
                 "清理临时目录失败：%s" % e)
    return out


def _scan_cache_key(a, ctx: dict, folder_id: str, recursive: bool,
                    root_name: str) -> tuple:
    try:
        ctx_key = "|".join("%s=%s" % (k, ctx[k])
                           for k in sorted((ctx or {}).keys()))
    except Exception:
        ctx_key = repr(ctx)
    return (type(a).__name__, ctx_key, str(folder_id or "0"),
            bool(recursive), str(root_name or ""))


def walk_share_cached(a, ctx: dict, folder_id: str, recursive: bool,
                      root_name: str = "", ttl: float = SCAN_CACHE_TTL) -> list:
    """预览/找示例用：短时缓存扫描结果，重命名预览和过滤预览不必各扫一遍。"""
    if getattr(a, "key", "") != "quark":
        return walk_share(a, ctx, folder_id, recursive, root_name)
    key = _scan_cache_key(a, ctx, folder_id, recursive, root_name)
    now = time.time()
    with _SCAN_CACHE_LOCK:
        hit = _SCAN_CACHE.get(key)
        if hit and now - hit[0] <= ttl:
            return hit[1]
        lock = _SCAN_INFLIGHT.setdefault(key, threading.Lock())
    # 同一分享的两个预览按钮同时点开时，只真正扫描一次，另一个等结果。
    with lock:
        now = time.time()
        with _SCAN_CACHE_LOCK:
            hit = _SCAN_CACHE.get(key)
            if hit and now - hit[0] <= ttl:
                return hit[1]
        try:
            files = walk_share(a, ctx, folder_id, recursive, root_name)
        except Exception:
            with _SCAN_CACHE_LOCK:
                if _SCAN_INFLIGHT.get(key) is lock:
                    _SCAN_INFLIGHT.pop(key, None)
            raise
        with _SCAN_CACHE_LOCK:
            _SCAN_CACHE[key] = (time.time(), files)
            if _SCAN_INFLIGHT.get(key) is lock:
                _SCAN_INFLIGHT.pop(key, None)
            if len(_SCAN_CACHE) > 32:
                for k, _v in sorted(_SCAN_CACHE.items(),
                                    key=lambda kv: kv[1][0])[:16]:
                    _SCAN_CACHE.pop(k, None)
        return files


def walk_share_tree(a, ctx: dict, folder_id: str = "0",
                    max_items: int = 20000) -> list:
    """电影任务：递归列出分享内全部条目（含目录），扁平返回并带层级信息。"""
    out = []

    def rec(fid, depth, prefix):
        if depth > MAX_DEPTH or len(out) >= max_items:
            return
        d = a.list_share(ctx, fid or "0") or []
        items = d.get("items") if isinstance(d, dict) else d
        for it in (items or []):
            name = it.get("name") or ""
            is_dir = 1 if it.get("is_dir") else 0
            out.append({
                "id": str(it.get("id") or ""),
                "name": name,
                "is_dir": is_dir,
                "size": int(it.get("size") or 0),
                "path": prefix,
                "depth": depth,
            })
            if is_dir:
                rec(it.get("path") or it.get("id"), depth + 1,
                    prefix + name + "/")
            if len(out) >= max_items:
                return

    rec(folder_id or "0", 0, "")
    return out


# ---------- 云端 / 本地目录 ----------
def _find_subdir_id(a, parent: str, name: str):
    """在父目录里找同名文件夹；列表请求失败时返回空串。"""
    try:
        items = a.list_dir(parent)
    except Exception:
        return ""
    for x in items:
        if x.get("is_dir") and (x.get("name") or "") == name:
            return str(x.get("id") or "")
    return ""


def _wait_subdir_id(a, parent: str, name: str,
                    timeout: float = 5.0, interval: float = 0.5) -> str:
    """轮询等待目录出现在列表里（应对网盘建目录后的同步延迟）。"""
    deadline = time.time() + timeout
    while True:
        tid = _find_subdir_id(a, parent, name)
        if tid:
            return tid
        if time.time() >= deadline:
            return ""
        time.sleep(interval)


def ensure_cloud_target_id(a, parent_id: str, target_folder: str) -> str:
    parent = str(parent_id or "0")
    raw = (target_folder or "").strip().strip("/")
    if "/" in raw or "\\" in raw:
        raise ValueError("目标文件夹名无效（不能包含 / 或 \\）")
    name = clean_folder_name(raw)
    if not name:
        if raw:
            raise ValueError("目标文件夹名无效（不能只包含网盘不允许的字符）")
        return parent
    # 夸克等网盘创建目录后，列表有约 2 秒同步延迟：刚保存完任务立刻运行时
    # 看不到刚建好的目录，再 mkdir 一次就会被拒（file is doloading[同名冲突]）。
    # 先短重试 3 次；仍未出现再创建；创建撞到同名冲突时轮询等待目录同步出来。
    for attempt in range(3):
        tid = _find_subdir_id(a, parent, name)
        if tid:
            return tid
        if attempt < 2:
            time.sleep(0.5)
    try:
        tid = a.mkdir(parent, name)
    except Exception:
        tid = _wait_subdir_id(a, parent, name)
        if not tid:
            raise
    if not tid:
        tid = _wait_subdir_id(a, parent, name)
    if not tid:
        raise RuntimeError("创建云端目标目录失败")
    return str(tid)


def lang_folder_name(task: dict) -> str:
    """语种文件夹名：勾选「语种」且名字合法时生效，否则返回空串。

    语种文件夹挂在「目标文件夹名」之后、季文件夹之前（例如 剧名/国语/S01）；
    没勾选建目标文件夹时不单独加这一层。
    """
    if not int(task.get("lang_folder_enabled") or 0):
        return ""
    name = clean_folder_name(
        (task.get("lang_folder_name") or "").strip().strip("/"))
    if not name:
        name = "国语"
    if name in (".", "..") or "/" in name or "\\" in name:
        return ""
    return name


def season_folder_name(task: dict) -> str:
    """季文件夹名：手工指定刮削季时按该季生成；否则按「季文件夹」开关。

    季文件夹只挂在「目标文件夹名」这一层之后（例如 剧名/S01）；
    没勾选建目标文件夹时不单独加这一层，避免在父目录下生成孤立的 S01。
    指定了自动刮削匹配季（scrape_season >= 0）时始终建对应季目录，
    与 task_scrape 的文件改名/季目录保持一致。
    """
    sel = task_scrape.selected_season(task)
    if sel is not None:
        return task_scrape.season_folder_name_for(task, sel)
    if not int(task.get("season_folder_enabled") or 0):
        return ""
    name = clean_folder_name(
        (task.get("season_folder_name") or "").strip().strip("/"))
    if not name:
        name = "S01"
    if name in (".", "..") or "/" in name or "\\" in name:
        return ""
    return name


def resolve_cloud_parent_id(a, parent_id, parent_path) -> str:
    """运行时解析网盘父目录：优先用 id；手动填写的路径按层级逐级查找。"""
    pid = str(parent_id or "").strip()
    if pid and pid != "0":
        return pid
    path = str(parent_path or "").strip().strip("/")
    if not path or path == "根目录":
        return "0"
    cur = "0"
    for part in [x for x in path.split("/") if x and x != "根目录"]:
        tid = _find_subdir_id(a, cur, part)
        if not tid:
            raise ValueError(f"网盘目录不存在或无法访问：{path}")
        cur = tid
    return cur


def ensure_cloud_target(a, task: dict) -> str:
    name = task_folder_name(task)
    join = int(task.get("cloud_join_target", 1) or 0)
    parent = resolve_cloud_parent_id(a, task.get("cloud_parent_id"),
                                     task.get("cloud_parent_path"))
    if str(task.get("cloud_parent_id") or "") != parent:
        try:
            db.update_transfer_task(task["id"], cloud_parent_id=parent)
        except Exception:
            pass
    if name and join:
        tid = ensure_cloud_target_id(a, parent, name)
        lang = lang_folder_name(task)
        if lang:
            tid = ensure_cloud_target_id(a, tid, lang)
        season = season_folder_name(task)
        if season:
            tid = ensure_cloud_target_id(a, tid, season)
    else:
        tid = parent
    if str(task.get("cloud_target_id") or "") != tid:
        db.update_transfer_task(task["id"], cloud_target_id=tid)
    return tid


def clear_cloud_target(a, target_id: str, exclude=()) -> int:
    """清空云端目标目录顶层；exclude 里的名字保留（ZIP 临时目录）。"""
    skip = set(exclude or ())
    items = a.list_dir(target_id)
    ids = [x.get("id") for x in items
           if x.get("id") and (x.get("name") or "") not in skip]
    if not ids:
        return 0
    a.delete(ids, parent_id=target_id)
    return len(ids)


def save_files(a, ctx: dict, files: list, target_id: str,
               timeout: float = 900) -> dict:
    """分批转存，拿回每批的 save_as_top_fids。

    对齐 T3FAP：100 个/次（query_task 的 save_as_top_fids 最多 100），
    返回的 fid 顺序与提交的 fid_list 一致。
    """
    saved = 0
    saved_items = []
    chunk = 100
    for i in range(0, len(files), chunk):
        part = files[i:i + chunk]
        ids = [{"fid": x.get("id"),
                "share_fid_token": x.get("share_fid_token") or x.get("id"),
                "size": x.get("size") or 0,
                "etag": x.get("etag") or "",
                "type": x.get("type") or 0,
                "name": x.get("name") or ""}
               for x in part]
        res = a.save_share(ctx, ids, target_id) or {}
        saved += int(res.get("saved") or len(part))
        tid = res.get("task_id")
        fids = res.get("file_ids") or []
        if not fids and tid:
            try:
                d = a.query_task(tid, timeout=timeout)
                save_as = (d or {}).get("save_as") or {}
                fids = save_as.get("save_as_top_fids") or []
            except Exception as e:
                raise RuntimeError(f"等待转存完成失败：{e}")
        if len(fids) == len(part):
            for f, fid in zip(part, fids):
                saved_items.append({**f, "new_fid": str(fid)})
        else:
            for f in part:
                saved_items.append({**f, "new_fid": ""})
    return {"saved": saved, "items": saved_items}


def _unique_names(expected: list) -> list:
    used = set()
    out = []
    for exp in expected:
        new_name = _safe_name(exp.get("new_name") or exp.get("name") or "")
        base, dot, ext = new_name.rpartition(".")
        if not dot:
            base, ext = new_name, ""
        candidate = new_name
        n = 1
        while candidate in used:
            candidate = f"{base} ({n})" + (("." + ext) if ext else "")
            n += 1
        used.add(candidate)
        out.append(candidate)
    return out


def wait_saved_items(a, target_id: str, expected_names: list,
                     timeout: float = 180) -> list:
    remaining = {}
    for n in expected_names:
        remaining[n] = remaining.get(n, 0) + 1
    deadline = time.time() + timeout
    last = []
    while time.time() < deadline:
        try:
            last = a.list_dir(target_id)
        except Exception:
            last = []
        left = dict(remaining)
        for x in last:
            n = x.get("name") or ""
            if left.get(n, 0) > 0:
                left[n] -= 1
        if all(v <= 0 for v in left.values()):
            return last
        time.sleep(2)
    return last


def rename_with_retry(a, fid: str, old_name: str, new_name: str,
                      run_id: int, task_id: int,
                      attempts: int = 3, verify_parent: str = "") -> bool:
    """改名单文件，失败自动重试；全部失败后再核对云端是否其实已生效。

    夸克等网盘偶尔会对单条 rename 返回瞬时错误（如 illegal text / 限流），
    但同批其它文件都成功。转存完成后必须检查并把失败的补改，避免漏一集。
    """
    if not new_name or new_name == old_name:
        return True
    delays = (0.8, 2.0)
    last_err = None
    for i in range(1, attempts + 1):
        try:
            a.rename(fid, new_name)
            suffix = f"（第 {i} 次尝试）" if i > 1 else ""
            _log(run_id, task_id, "info", "rename",
                 f"{old_name} → {new_name}{suffix}")
            return True
        except Exception as e:
            last_err = e
            if i < attempts:
                delay = delays[min(i - 1, len(delays) - 1)]
                _log(run_id, task_id, "warn", "rename",
                     f"重命名失败，{delay:g} 秒后重试（{i}/{attempts}）"
                     f"{old_name} → {new_name}：{e}")
                time.sleep(delay)
    # 接口报错不代表一定没改成功：核对目标目录里是否已有目标文件名
    if verify_parent:
        try:
            for x in a.list_dir(verify_parent):
                if (x.get("name") or "") == new_name:
                    _log(run_id, task_id, "info", "rename",
                         f"{old_name} → {new_name}（接口报错但云端已生效）")
                    return True
        except Exception:
            pass
    _log(run_id, task_id, "error", "rename",
         f"重命名失败（已重试 {attempts - 1} 次）{old_name} → {new_name}：{last_err}")
    return False


def _log_rename_summary(run_id: int, task_id: int, renamed: list,
                        failed: int) -> None:
    total = len(renamed)
    if failed:
        _log(run_id, task_id, "error", "rename",
             f"重命名完成：成功 {max(0, total - failed)} 个，失败 {failed} 个")
    else:
        _log(run_id, task_id, "info", "rename",
             f"重命名完成：{total} 个文件")


def rename_saved(a, actual: list, expected: list, run_id: int,
                 task_id: int, verify_parent: str = "",
                 stats: dict | None = None) -> list:
    by_name = {}
    for x in actual:
        by_name.setdefault(x.get("name") or "", []).append(x)
    names = _unique_names(expected)
    out = []
    for exp, candidate in zip(expected, names):
        orig = exp.get("name") or ""
        lst = by_name.get(orig) or []
        if not lst:
            _log(run_id, task_id, "warn", "rename", f"未在云端找到：{orig}")
            if stats is not None:
                stats["missing"] = stats.get("missing", 0) + 1
            continue
        item = lst.pop(0)
        if candidate != (item.get("name") or ""):
            ok = rename_with_retry(a, item["id"], item.get("name") or orig,
                                   candidate, run_id, task_id,
                                   verify_parent=verify_parent)
            if not ok:
                if stats is not None:
                    stats["failed"] = stats.get("failed", 0) + 1
                candidate = item.get("name") or orig
        out.append({**item, "name": candidate})
    return out


def _scrape_local_root(task: dict) -> str:
    """自动刮削开启时，本地保存根 = 所选本地父目录（作品文件夹按模板创建）。"""
    parent = (task.get("local_parent") or "").strip()
    if not parent:
        raise ValueError("本地父目录未设置")
    if not os.path.isdir(parent):
        raise ValueError(f"本地父目录不存在：{parent}")
    if not tasks.path_allowed(parent):
        raise ValueError("本地目标目录不在允许的挂载点内")
    return parent


def local_target_path(task: dict) -> str:
    parent = (task.get("local_parent") or "").strip()
    folder = task_folder_name(task)
    join = int(task.get("local_join_target", 1) or 0)
    if not parent:
        raise ValueError("本地父目录未设置")
    if not os.path.isdir(parent):
        raise ValueError(f"本地父目录不存在：{parent}")
    p = str(Path(parent) / folder) if (folder and join) else parent
    lang = lang_folder_name(task) if (folder and join) else ""
    if lang:
        p = str(Path(p) / lang)
    season = season_folder_name(task) if (folder and join) else ""
    if season:
        p = str(Path(p) / season)
    if not tasks.path_allowed(p):
        raise ValueError("本地目标目录不在允许的挂载点内")
    return p


# ---------- 执行 ----------
def _cancel_enqueued(task_ids) -> None:
    """停止请求落在「入队后、建 watch 前」时，清掉刚建的任务和 aria2 条目。"""
    ids = [int(x) for x in (task_ids or [])]
    if not ids:
        return
    paths = set()
    for tid in ids:
        try:
            t = db.get_task(tid) or {}
            if t.get("target_dir") and t.get("file_name"):
                paths.add(str(Path(t["target_dir"]) / t["file_name"]))
        except Exception:
            pass
    try:
        if paths:
            tasks._remove_aria2_by_paths(paths)
    except Exception:
        pass
    try:
        db.delete_task_rows(ids)
    except Exception:
        pass


def _classify_error(e: Exception) -> str:
    if isinstance(e, AuthExpired):
        return "auth"
    # 分享失效只由「解析分享链接」这一步显式抛出（见 _resolve_share_for_task）：
    # 本地目录不存在、扫描/转存/下载阶段出错仍算普通错误，避免误停定时任务。
    if isinstance(e, ShareInvalid):
        return "share_invalid"
    if isinstance(e, DriveError):
        return "drive"
    return "internal"


# 解析分享链接时的临时故障：网络抖动/限流/服务端 5xx 不能当链接失效，
# 否则一次网络波动就会把定时任务永久停用。
_TRANSIENT_RX = re.compile(
    r"网络错误|网络请求失败|连接失败|超时|timeout|timed out|非 JSON|"
    r"请求过于频繁|频繁|限流|429|HTTP 5\d\d|50[0234]|服务(器)?(错误|繁忙)|"
    r"系统繁忙|稍后再试|too many|bad gateway|gateway timeout",
    re.I)


def _resolve_share_for_task(a, url: str, code: str = "") -> dict:
    """任务运行时的分享解析：明确失效 → ShareInvalid；临时故障原样抛出。

    只判定「解析分享链接」这一步；后续扫描/转存/下载阶段的错误不在此转换。
    """
    try:
        return a.resolve_share(url, code)
    except AuthExpired:
        raise
    except ShareInvalid:
        raise
    except Exception as e:
        if _TRANSIENT_RX.search(str(e)):
            raise
        drive = (getattr(e, "drive", "") or getattr(a, "key", "") or "share")
        msg = getattr(e, "message", "") or str(e)
        raise ShareInvalid(drive, msg, getattr(e, "code", None)) from e


# 旧数据兜底：v1800 之前解析分享失败会被记成普通 drive 错误，
# 这里按网盘返回的原文识别「分享不可用」，仅用于列表展示。
_LEGACY_INVALID_RX = re.compile(
    r"取消.{0,8}分享|分享.{0,8}(取消|失效|过期|屏蔽|删除|不存在)|"
    r"分享链接.{0,8}(失效|过期|无效|不存在)|链接已?(失效|过期)|提取码|stoken|"
    r"无法识别.{0,10}分享",
    re.I)


def is_link_invalid(task: dict) -> bool:
    """列表展示口径：这条任务当前是否应显示「链接失效」。

    - 新数据：status=expired，或 last_error_kind=share_invalid；
    - 旧数据：当前 last_error 文案明确是分享取消/失效/过期/屏蔽/提取码等。
    只认任务当前保存的错误；历史运行记录不参与，避免用户改链接/重新启用后仍标红。
    """
    t = task or {}
    if str(t.get("status") or "") == "expired":
        return True
    if str(t.get("last_error_kind") or "") == "share_invalid":
        return True
    msg = str(t.get("last_error") or "")
    return bool(msg and _LEGACY_INVALID_RX.search(msg))


def _make_stage_folder(a, parent_id: str, run_id: int) -> tuple[str, str]:
    name = ".__wb_stage_%d_%s" % (int(run_id or 0), uuid.uuid4().hex[:6])
    sid = str(a.mkdir(str(parent_id), name) or "")
    if not sid:
        raise RuntimeError("创建转存临时目录失败")
    return name, sid


def _stage_actual_map(a, stage_id: str) -> dict:
    out = {}
    try:
        for x in a.list_dir(str(stage_id)) or []:
            if x.get("id"):
                out[str(x["id"])] = str(x.get("name") or "")
    except Exception:
        pass
    return out


def _cleanup_stage(a, parent_id: str, stage_id: str, stage_name: str, log_fn=None):
    if not stage_id:
        return
    try:
        rows = a.list_dir(str(stage_id)) or []
    except Exception:
        rows = []
    if rows:
        if log_fn:
            log_fn("warn", "scrape",
                   "临时转存目录仍有 %d 个文件未整理，保留在 %s"
                   % (len(rows), stage_name))
        return
    try:
        a.delete([str(stage_id)], parent_id=str(parent_id))
    except Exception:
        pass


def _staged_renamed_map(saved_items: list, actual_by_id: dict):
    """自动刮削开启时：不实际改名，构造后台映射表与待下载项。"""
    renamed, name_map = [], []
    for x in saved_items or []:
        fid = str(x.get("new_fid") or x.get("id") or "")
        orig = str(x.get("name") or "")
        logical = str(x.get("new_name") or x.get("full_name") or orig)
        regex_name = str(x.get("regex_name") or logical)
        mapped = str(x.get("mapped_name") or logical)
        actual = actual_by_id.get(fid) or orig
        renamed.append({
            "id": fid, "name": logical, "size": int(x.get("size") or 0),
            "logical": logical, "actual": actual, "orig_name": orig,
            "rel_dir": "",
        })
        name_map.append({
            "id": fid, "orig": orig, "task": regex_name, "mapped": mapped,
            "logical": logical, "final": logical, "actual": actual,
            "rel_dir": "",
        })
    return renamed, name_map


def _save_with_overwrite(a, ctx: dict, matched: list, target_id: str,
                         final_names: list) -> dict:
    """增量模式：同名文件直接覆盖。

    夸克等网盘对「同一分享文件 + 同一目标目录」的重复转存会复用旧任务、
    不再真正执行，所以不能「先删旧文件再转存」。改为：
    先转到临时子目录 -> 删除目标目录同名旧文件 -> 把新文件移动回来。
    """
    want = {str(n or "").strip() for n in (final_names or [])
            if str(n or "").strip()}
    existing = set()
    # 列举失败必须显式中止：当成「没有同名文件」会退化为直接转存，
    # 该覆盖的没覆盖，旧的同名文件会一直留在目标目录。
    try:
        for x in (a.list_dir(target_id) or []):
            if not x.get("is_dir"):
                existing.add(str(x.get("name") or ""))
    except Exception as e:
        raise RuntimeError("读取目标目录失败，已中止覆盖：%s" % e)
    if not (want & existing):
        return save_files(a, ctx, matched, target_id)

    # 生成唯一临时目录名，避免剧集/电影队列同秒撞名
    tmp_name = ".__ow_%d_%s" % (int(time.time()),
                                uuid.uuid4().hex[:8])
    tmp_id = a.mkdir(target_id, tmp_name)
    if not tmp_id:
        raise RuntimeError("创建临时转存目录失败")
    moved_ok = False
    old_backups = []
    try:
        # 先给目标目录里同名的旧文件改名让位，绝不在新文件到位前删除
        for x in (a.list_dir(target_id) or []):
            if str(x.get("name") or "") not in want or not x.get("id"):
                continue
            old_id = str(x.get("id"))
            orig = str(x.get("name") or "")
            bak = ".wb_old_%s" % old_id
            try:
                a.rename(old_id, bak)
                old_backups.append((old_id, orig))
            except Exception as e:
                raise RuntimeError("旧文件无法让位（%s）：%s" % (orig, e))

        res = save_files(a, ctx, matched, tmp_id)
        expect_names = {str(x.get("name") or "")
                        for x in (res.get("items") or [])}
        expect_names.discard("")
        expect_fids = {str(x.get("new_fid") or "")
                       for x in (res.get("items") or [])}
        expect_fids.discard("")
        moved_ok = not (expect_names or expect_fids)
        for _ in range(30):
            try:
                move_ids = [x.get("id") for x in (a.list_dir(tmp_id) or [])
                            if x.get("id")]
                if move_ids:
                    a.move(move_ids, target_id)
                rows = [x for x in (a.list_dir(target_id) or [])
                        if not x.get("is_dir")]
                now_names = {str(x.get("name") or "") for x in rows}
                now_ids = {str(x.get("id") or "") for x in rows}
                if (not (expect_names - now_names)
                        and not (expect_fids - now_ids)):
                    moved_ok = True
                    break
            except Exception:
                pass
            time.sleep(1)
        if not moved_ok:
            raise RuntimeError("转存文件未能全部移回目标目录，旧文件已保留备用名")
        # 新文件确认到位后才删旧文件
        for old_id, _orig in old_backups:
            try:
                a.delete([old_id], parent_id=target_id)
            except Exception:
                pass
        return res
    except Exception:
        # 失败时尽量把旧文件改回原名；目标已有同名新文件则保留 .wb_old_*
        try:
            names = {str(x.get("name") or "")
                     for x in (a.list_dir(target_id) or [])}
            for old_id, orig in old_backups:
                if orig and orig not in names:
                    try:
                        a.rename(old_id, orig)
                    except Exception:
                        pass
        except Exception:
            pass
        raise
    finally:
        # 失败时临时目录里可能还留着新文件；不清理会在用户目标目录永久留下
        # .__ow_ 目录（旧文件已回滚原名，新副本没有用途）。
        try:
            a.delete([tmp_id], parent_id=target_id)
        except Exception:
            pass

def _drop_same_name(a, target_id: str, names) -> int:
    """兼容旧调用：只统计同名文件数量（不删除）。"""
    want = {str(n or "").strip() for n in (names or []) if str(n or "").strip()}
    if not want:
        return 0
    try:
        return sum(1 for x in (a.list_dir(target_id) or [])
                   if not x.get("is_dir")
                   and str(x.get("name") or "") in want)
    except Exception:
        return 0


def _delete_cloud_folder(a, parent_id: str, name: str) -> bool:
    """删除云端 parent 下的同名目录（含内容），用于电影任务「全新」重建。"""
    name = (name or "").strip().strip("/")
    if not name:
        return False
    for x in (a.list_dir(parent_id) or []):
        if x.get("is_dir") and (x.get("name") or "") == name:
            a.delete([x.get("id")], parent_id=parent_id)
            return True
    return False


def _execute_movie_sync(task_id: int, run_id: int):
    task = db.get_transfer_task(task_id)
    if not task:
        db.finish_transfer_run(run_id, "failed", error="任务已删除",
                               error_kind="missing")
        return
    try:
        _log(run_id, task_id, "info", "start", "开始运行（电影任务）")
        a = get_adapter(task["drive"])
        a.ensure_auth()
        _check_cancel(run_id)
        _log(run_id, task_id, "info", "auth", "网盘登录状态正常")

        ctx = _resolve_share_for_task(a, task.get("share_url") or "",
                                      task.get("share_code") or "")
        _log(run_id, task_id, "info", "resolve", "分享链接解析成功")

        files = walk_share(a, ctx, "0", True, "根目录")
        by_id = {}
        for f in files:
            by_id[str(f.get("id") or "")] = f
        _log(run_id, task_id, "info", "scan",
             f"扫描分享完成：{len(files)} 个文件")

        wanted = _load_json(task.get("movie_files"), [])
        if not isinstance(wanted, list) or not wanted:
            raise ValueError("任务没有勾选文件，请重新解析链接并勾选")
        matched, missing = [], []
        for it in wanted:
            fid = str(it.get("id") or "")
            src = by_id.get(fid)
            if not src:
                missing.append(it.get("name") or fid)
                continue
            full = (it.get("full_name")
                    or it.get("new_name")
                    or src.get("name") or "")
            matched.append({**src, "new_name": full,
                            "full_name": full})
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
            _log(run_id, task_id, "info", "save",
                 f"转存提交完成：{save_result.get('saved', 0)} 个文件")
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
            names = [x.get("full_name") or "" for x in matched]
            _check_cancel(run_id)
            if folder:
                if save_mode == "full":
                    _delete_cloud_folder(a, parent_id, folder)
                    _log(run_id, task_id, "info", "clear",
                         f"全新模式：已删除云端文件夹「{folder}」")
                target_id = ensure_cloud_target_id(a, parent_id, folder)
                if str(task.get("cloud_target_id") or "") != target_id:
                    db.update_transfer_task(task_id, cloud_target_id=target_id)
                _log(run_id, task_id, "info", "cloud_dir",
                     f"云端目标目录就绪：{folder}")
                if save_mode == "full":
                    save_result = save_files(a, ctx, matched, target_id)
                else:
                    n_same = _drop_same_name(a, target_id, names)
                    _log(run_id, task_id, "info", "incremental",
                         f"增量模式：同名 {n_same} 个直接覆盖")
                    save_result = _save_with_overwrite(
                        a, ctx, matched, target_id, names)
            else:
                target_id = parent_id
                n_same = _drop_same_name(a, target_id, names)
                _log(run_id, task_id, "info", "cloud_dir",
                     f"未填写目标文件夹名，直接保存到所选目录（同名 {n_same} 个直接覆盖）")
                save_result = _save_with_overwrite(
                    a, ctx, matched, target_id, names)
            saved_items = save_result.get("items") or []
            _log(run_id, task_id, "info", "save",
                 f"转存提交完成：{save_result.get('saved', 0)} 个文件")

            if saved_items and all(x.get("new_fid") for x in saved_items):
                renamed = []
                rename_failed = 0
                for x in saved_items:
                    fid = x.get("new_fid")
                    old_name = x.get("name") or ""
                    new_name = x.get("full_name") or old_name
                    size = int(x.get("size") or 0)
                    if new_name and new_name != old_name:
                        ok = rename_with_retry(a, fid, old_name, new_name,
                                               run_id, task_id,
                                               verify_parent=target_id)
                    else:
                        ok = True
                    if not ok:
                        rename_failed += 1
                    renamed.append({"id": fid,
                                    "name": new_name if ok else old_name,
                                    "size": size})
            else:
                actual = wait_saved_items(a, target_id,
                                          [x.get("name") or "" for x in matched])
                rename_stats = {}
                renamed = rename_saved(a, actual, matched, run_id, task_id,
                                       verify_parent=target_id,
                                       stats=rename_stats)
                rename_failed = rename_stats.get("failed", 0)
            _check_cancel(run_id)
        _log_rename_summary(run_id, task_id, renamed, rename_failed)
        locate_missing = max(0, len(matched) - len(renamed))
        if locate_missing:
            _log(run_id, task_id, "error", "locate",
                 f"有 {locate_missing} 个文件未在云端找到，本次不会下载")

        # 自动刮削：网盘先转存后刮削，再让本地/跨盘按定稿名预写元信息
        scrape_info = None
        if int(task.get("scrape_enabled") or 0):
            if scrape_on:
                scrape_info = task_scrape.after_cloud(
                    task, run_id, a, stage_id, renamed, name_map,
                    lambda lv, st, msg, data=None: _log(
                        run_id, task_id, lv, st, msg, data), "series",
                    should_cancel=(lambda: _wait_if_paused(run_id)),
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
                        run_id, task_id, lv, st, msg, data), "series",
                    should_cancel=(lambda: _wait_if_paused(run_id)))
                renamed = scrape_info.get("items") or renamed
                for i, row in enumerate(name_map):
                    if i < len(renamed):
                        row["final"] = str(renamed[i].get("name") or "")
        else:
            name_map = []

        _check_cancel(run_id)
        cross_thread = None
        if int(task.get("other_enabled") or 0) and renamed:
            _cross_local = ""
            if int(task.get("download_local", 1) or 0):
                try:
                    _cross_local = (_scrape_local_root(task) if scrape_on
                                    else local_target_path(task))
                except Exception:
                    _cross_local = ""
            _cross_dests = {}
            for _x in renamed:
                _rel = str(_x.get("rel_dir") or "").strip().strip("/")
                if _rel:
                    if _x.get("name"):
                        _cross_dests[str(_x["name"])] = _rel
                    if _x.get("id"):
                        _cross_dests[str(_x["id"])] = _rel
            cross_prepare = (task_scrape.make_cross_prepare(
                task, run_id, renamed, name_map,
                lambda lv, st, msg, data=None: _log(
                    run_id, task_id, lv, st, msg, data), "series",
                should_cancel=(lambda: _wait_if_paused(run_id)))
                if scrape_info is not None else None)
            cross_thread = _start_cross_transfer(
                task, run_id, a, target_id, renamed, "movie",
                should_cancel=(lambda: _wait_if_paused(run_id)),
                local_dir=_cross_local, prepare=cross_prepare,
                dest_dirs=_cross_dests)

        if not int(task.get("download_local", 1) or 0):
            _log(run_id, task_id, "info", "done", "仅转存模式：不下载到本地")
            if cross_thread is not None:
                _log(run_id, task_id, "info", "cross", "等待跨盘转存完成…")
                cross_thread.join()
            elif scrape_info is not None:
                task_scrape.cross_prepare_adhoc(
                    task, run_id, renamed, name_map,
                    lambda lv, st, msg, data=None: _log(
                        run_id, task_id, lv, st, msg, data), "series",
                    should_cancel=(lambda: _wait_if_paused(run_id)))
            cross_status, cross_error = _cross_result(run_id, "series")
            cross_failed = (cross_status == "failed")
            db.finish_transfer_run(
                run_id, "failed" if cross_failed else "done",
                matched=len(matched), saved=len(renamed), skipped=0,
                downloaded=0, download_tasks="[]",
                error=(cross_error if cross_failed else None),
                error_kind=("cross_transfer" if cross_failed else None))
            db.update_transfer_task(
                task_id, status="idle", last_finish_at=time.time(),
                last_error=(cross_error if cross_failed else None),
                last_error_kind=("cross_transfer" if cross_failed else None))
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
                    run_id, task_id, lv, st, msg, data), "series",
                should_cancel=(lambda: _wait_if_paused(run_id)))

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
        if not nodes:
            if cross_thread is not None:
                _log(run_id, task_id, "info", "cross", "等待跨盘转存完成…")
                cross_thread.join()
            elif scrape_info is not None:
                task_scrape.cross_prepare_adhoc(
                    task, run_id, renamed, name_map,
                    lambda lv, st, msg, data=None: _log(
                        run_id, task_id, lv, st, msg, data), "series",
                    should_cancel=(lambda: _wait_if_paused(run_id)))
            cross_status, cross_error = _cross_result(run_id, "series")
            cross_failed = (cross_status == "failed")
            _log(run_id, task_id, "info", "done", "没有需要下载的文件")
            db.finish_transfer_run(
                run_id, "failed" if cross_failed else "done",
                matched=len(matched), saved=len(renamed), skipped=0,
                downloaded=0, download_tasks="[]",
                error=(cross_error if cross_failed else None),
                error_kind=("cross_transfer" if cross_failed else None))
            db.update_transfer_task(
                task_id, status="idle", last_finish_at=time.time(),
                last_error=(cross_error if cross_failed else None),
                last_error_kind=("cross_transfer" if cross_failed else None))
            return

        res = tasks.enqueue_tree(task["drive"], nodes, local_target, origin="transfer")
        task_ids = res.get("task_ids") or []
        # 先写 download_tasks，再尝试手动抢占：pause_task_downloads 要读这份 id
        db.update_transfer_run(run_id, status="downloading",
                               matched=len(matched), saved=len(renamed),
                               skipped=0, downloaded=0,
                               download_tasks=json.dumps(task_ids))
        _log(run_id, task_id, "info", "download",
             f"已创建下载任务 {len(task_ids)} 条，文件 {res.get('files', len(nodes))} 个",
             {"task_ids": task_ids})
        db.update_transfer_task(task_id, status="downloading")
        db.create_transfer_watch(task_id, run_id, task_ids, local_target,
                                 task.get("media_library_guid") or "",
                                 task.get("media_library_name") or "")
        _log(run_id, task_id, "info", "wait_download", "等待下载完成…")
    except _Cancelled:
        _log(run_id, task_id, "warn", "cancel", "运行已取消")
        db.finish_transfer_run(run_id, "stopped", error="用户取消",
                               error_kind="cancelled")
        db.update_transfer_task(task_id, status="idle",
                                last_finish_at=time.time())
    except AuthExpired as e:
        _log(run_id, task_id, "error", "auth", str(e))
        db.finish_transfer_run(run_id, "failed", error=str(e),
                               error_kind="auth")
        db.update_transfer_task(task_id, status="idle", last_error=str(e),
                                last_error_kind="auth")
    except Exception as e:
        msg = f"{type(e).__name__}: {e}"
        kind = _classify_error(e)
        _log(run_id, task_id, "error", "error", msg,
             {"trace": traceback.format_exc()[-2000:]})
        db.finish_transfer_run(run_id, "failed", error=msg, error_kind=kind)
        _run = db.get_transfer_run(run_id) or {}
        _is_cron = (_run.get("trigger") or "") == "cron"
        if kind == "share_invalid" and _is_cron:
            _log(run_id, task_id, "warn", "resolve",
                 "分享链接解析失败：已标记「链接失效」并停用，"
                 "请更新链接或重新启用后再运行")
            db.update_transfer_task(task_id, status="expired", enabled=0,
                                    last_error=msg, last_error_kind=kind)
        else:
            db.update_transfer_task(task_id, status="idle", last_error=msg,
                                    last_error_kind=kind)


def _movie_cross_cancelled(run_id: int) -> bool:
    try:
        from . import movie_transfer as _mv
        return int(run_id) in _mv._cancel_runs
    except Exception:
        return False


def _other_instant_ok(source_drive: str, other_enabled, other_cloud_drive: str) -> int:
    """跨盘转存是否支持「凭来源盘 hash 直接秒传」（按能力表判定）。"""
    if not other_enabled or not other_cloud_drive:
        return 0
    try:
        from . import cross_tasks
        return 1 if cross_tasks.instant_supported(
            config.account_type(source_drive),
            config.account_type(other_cloud_drive)) else 0
    except Exception:
        # 判定失败按「不支持秒传」处理，安全退化为中转，不能反过来宣称支持
        return 0


def _start_cross_transfer(task, run_id, source_adapter, source_dir_id, renamed,
                          kind="series", should_cancel=None, local_dir="",
                          prepare=None, dest_dirs=None, log_fn=None):
    """启动跨盘转存线程（与下载并行），结果写回 run.cross_status。"""
    from . import cross_transfer

    if kind == "movie":
        db.update_movie_run(run_id, cross_status="running", cross_error=None)
    else:
        db.update_transfer_run(run_id, cross_status="running", cross_error=None)

    def _log_cross(level, step, message, data=None):
        if log_fn:
            log_fn(run_id, task["id"], level, step, message, data)
        else:
            _log(run_id, task["id"], level, step, message, data)

    def _finish(stats, error):
        if error:
            status, msg = "failed", str(error)
        elif stats is None:
            # 没有实际可跨盘的文件（saved_items 为空等）：不能让 cross_status
            # 永远停在 running，否则转存 watch 永不结束。
            status, msg = "done", None
        elif stats.get("failed"):
            status = "failed"
            msg = f"跨盘失败 {stats['failed']} 个文件"
        else:
            status, msg = "done", None
        try:
            if kind == "movie":
                db.update_movie_run(run_id, cross_status=status, cross_error=msg)
            else:
                db.update_transfer_run(run_id, cross_status=status, cross_error=msg)
            if status == "failed":
                cur = (db.get_movie_run(run_id) if kind == "movie"
                       else db.get_transfer_run(run_id)) or {}
                if str(cur.get("status") or "") == "done":
                    if kind == "movie":
                        db.update_movie_run(run_id, status="failed",
                                            error=msg, error_kind="cross_transfer")
                    else:
                        db.update_transfer_run(run_id, status="failed",
                                               error=msg, error_kind="cross_transfer")
        except Exception:
            traceback.print_exc()

    return cross_transfer.start_async(task, run_id, source_adapter,
                                      str(source_dir_id or "0"), renamed,
                                      _log_cross, _finish,
                                      should_cancel=should_cancel,
                                      local_dir=local_dir,
                                      prepare=prepare,
                                      dest_dirs=dest_dirs,
                                      run_kind=kind)


def _cross_result(run_id: int, kind="series"):
    """读取本次 run 的跨盘结果：(status, error)。"""
    try:
        run = (db.get_movie_run(run_id) if kind == "movie"
               else db.get_transfer_run(run_id)) or {}
    except Exception:
        return "", ""
    return str(run.get("cross_status") or ""), str(run.get("cross_error") or "")


def _run_trace_files(run_id: int, kind: str = "series") -> list:
    """读取本次 run 里「追溯更新过 NFO 的旧集」本地路径。"""
    try:
        get = db.get_movie_run if kind == "movie" else db.get_transfer_run
        run = get(int(run_id)) or {}
    except Exception:
        return []
    try:
        js = json.loads(run.get("scrape_json") or "{}")
    except Exception:
        return []
    out, seen = [], set()

    def _take(x):
        p = str(x or "").strip()
        if p and p not in seen:
            seen.add(p)
            out.append(p)

    for site in js.get("sites") or []:
        if isinstance(site, dict):
            for p in site.get("trace_files") or []:
                _take(p)
    for p in js.get("trace_files") or []:
        _take(p)
    return out


def _refresh_media(run_id: int, task_id: int, media_guid, media_name,
                   local_target, log_fn=None, kind: str = "series",
                   tmdb_id: int = 0, title: str = "") -> tuple[str, str]:
    """刷新飞牛媒体库；成功/失败都写日志，返回 (status, error)。

    追溯更新过旧集 NFO 时，先按文件路径删掉旧条目（保留视频）并清黑名单，
    再扫描剧根，这样飞牛才会按最新 NFO 重建，而不是继续用入库时的旧数据。
    """
    guid = str(media_guid or "").strip()
    if not guid:
        return "", ""
    _emit = log_fn or _log
    try:
        libs = media.list_libraries()
        lib = next((x for x in libs if x.get("guid") == guid), None)
        trace = _run_trace_files(run_id, kind)
        rebuilt = False
        if trace:
            try:
                r = media.rebuild_items(guid, trace,
                                        tmdb_id=int(tmdb_id or 0), title=title)
                roots = r.get("scanned") or []
                progress = r.get("progress") or []
                if roots:
                    media.scan_dirs(guid, roots)
                    rebuilt = True
                _emit(run_id, task_id, "info", "media",
                      "影视库按最新 NFO 重建 %d 个旧集条目（扫描 %d 部，跳过 %d 个）"
                      % (int(r.get("deleted") or 0), len(roots),
                         len(r.get("skipped") or [])))
                if progress:
                    pr = media.restore_progress(progress)
                    if pr.get("ok"):
                        _emit(run_id, task_id, "info", "media",
                              "播放进度已恢复 %d 集（跳过 %d 集）"
                              % (int(pr.get("restored") or 0),
                                 int(pr.get("skipped") or 0)))
                    else:
                        _emit(run_id, task_id, "warn", "media",
                              "播放进度恢复失败：%s（已重启的集进度可能丢失）"
                              % (pr.get("error") or "未知错误"))
            except Exception as e:
                _emit(run_id, task_id, "warn", "media",
                      "按最新 NFO 重建影视库失败，改走普通扫描：%s" % e)
        dirs = media.resolve_dir_list(local_target or "", lib or {})
        if not rebuilt:
            media.refresh_library(guid, local_target or "", lib or {})
        _emit(run_id, task_id, "info", "media",
              f"媒体库刷新完成：{media_name or guid}", {"dir_list": dirs})
        return "done", ""
    except Exception as e:
        _emit(run_id, task_id, "error", "media",
              f"媒体库刷新失败：{e}（本地目录：{local_target or ''}）")
        return "failed", str(e)


def _final_media_refresh(task: dict, run_id: int, task_id: int, log_fn=None):
    """任务最后一步：只要选了媒体库，就尝试刷新一次（成功/失败都记录）。"""
    guid = str(task.get("media_library_guid") or "").strip()
    if not guid:
        return "", ""
    if not int(task.get("download_local", 1) or 0):
        # 不落本地：没有可刷新的本地文件，直接跳过
        _emit = log_fn or _log
        _emit(run_id, task_id, "info", "media",
              "未勾选「下载到本地硬盘」，跳过媒体库刷新")
        return "", ""
    _emit = log_fn or _log
    local_target = ""
    try:
        if task.get("local_parent"):
            local_target = local_target_path(task)
    except Exception as e:
        msg = f"无法确定本地目录，跳过媒体库刷新：{e}"
        _emit(run_id, task_id, "error", "media", msg)
        return "failed", msg
    if not local_target:
        msg = "任务未设置本地目录，跳过媒体库刷新"
        _emit(run_id, task_id, "error", "media", msg)
        return "failed", msg
    kind = "movie" if str(task.get("task_type") or "") == "movie" else "series"
    return _refresh_media(run_id, task_id, guid,
                          task.get("media_library_name"), local_target,
                          log_fn=log_fn, kind=kind,
                          tmdb_id=int(task.get("scrape_tmdb_id") or 0),
                          title=str(task.get("scrape_tmdb_title")
                                    or task.get("name") or ""))


def _execute_sync(task_id: int, run_id: int):
    task = db.get_transfer_task(task_id)
    if not task:
        db.finish_transfer_run(run_id, "failed", error="任务已删除",
                               error_kind="missing")
        return
    if (task.get("task_type") or "series") == "movie":
        _execute_movie_sync(task_id, run_id)
        return
    _merge_on = (bool(int(task.get("merge_enabled") or 0))
                 and str(task.get("merge_role") or "") != "sub"
                 and str(task.get("task_type") or "series") == "series")
    if _merge_on:
        # 临时中转目录配置不完整时尽早失败，不浪费转存/下载
        try:
            _merge_download_dir(task)
        except Exception as e:
            msg = str(e)
            db.finish_transfer_run(run_id, "failed", error=msg,
                                   error_kind="merge_config")
            db.update_transfer_task(task_id, status="idle",
                                    last_finish_at=time.time(),
                                    last_error=msg,
                                    last_error_kind="merge_config")
            _log(run_id, task_id, "error", "merge", msg)
            return
    try:
        _log(run_id, task_id, "info", "start", "开始运行")
        a = get_adapter(task["drive"])
        a.ensure_auth()
        _check_cancel(run_id)
        _log(run_id, task_id, "info", "auth", "网盘登录状态正常")

        ctx = _resolve_share_for_task(a, task.get("share_url") or "",
                                      task.get("share_code") or "")
        _log(run_id, task_id, "info", "resolve", "分享链接解析成功")

        source_id = task.get("source_folder_id") or "0"
        source_name = task.get("source_folder_name") or "根目录"
        recursive = bool(task.get("recursive"))
        # 剧集任务从未点过「解析链接」时，默认递归转存分享内全部文件
        if ((task.get("task_type") or "series") != "movie"
                and not task.get("parsed_once")):
            recursive = True
        try:
            ctx["current_level"] = 1 if str(source_id) != "0" else 0
        except Exception:
            pass
        _log(run_id, task_id, "info", "scan",
             f"扫描来源：{source_name}（{'递归' if recursive else '仅当前目录'}）")
        files = walk_share(a, ctx, source_id, recursive, source_name)
        _log(run_id, task_id, "info", "scan",
             f"扫描完成：{len(files)} 个文件", {"count": len(files)})

        filters = _load_json(task.get("filter_json"), {})
        zip_map = {}
        tmp_name = ""
        if int(task.get("unzip_enabled") or 0):
            files, zip_map, tmp_name = _prepare_unzip_sources(
                a, ctx, task, run_id, task_id, files, filters)
            _log(run_id, task_id, "info", "zip",
                 f"ZIP 来源准备完成：{len(zip_map)} 个包，"
                 f"参与过滤 {len(files)} 个文件")
        mapping = parse_mapping(task.get("mapping") or "")
        rmode = ("regex" if str(task.get("rename_mode") or "").lower() == "regex"
                 else "smart")
        filtered = []
        daily_skipped = 0
        lib = _task_library(task)
        force_ids = set(_as_str_list(task.get("force_include_ids")))
        force_exclude_ids = set(_as_str_list(task.get("force_exclude_ids")))
        rename_overrides = _as_str_map(task.get("rename_overrides"))
        for f in files:
            orig = f.get("name") or ""
            info = parse_media_name(orig, kind=lib,
                                    parents=f.get("_parent_names"))
            fid = str(f.get("id") or "")
            if fid and fid in force_exclude_ids:
                continue
            forced = bool(fid) and fid in force_ids
            if _item_library_skip(info, lib) and not forced:
                daily_skipped += 1
                continue
            ok, _reason = match_filters(f, orig, filters,
                                        task.get("episode_regex") or "", rmode,
                                        lib)
            if not ok and not forced:
                continue
            filtered.append({
                **f,
                "episode": _item_episode(f, task.get("episode_regex") or "",
                                         rmode, lib),
                "season": info.season,
                "lang": detect_language(orig),
                "score": quality_rank(orig),
                "forced": forced,
                "_info": info,
                "_orig": orig,
            })

        # 同集同语种合并：每个语种只保留画质最优的一个
        # 综艺没有 season/episode，放到生成最终名之后按日期/期号选优
        keep_langs = _load_json(task.get("keep_langs"), []) or []
        keep_ids = _load_json(task.get("keep_ids"), []) or []
        merge_on = task.get("merge_versions")
        merge_on = True if merge_on is None else bool(merge_on)
        if merge_on and filtered and lib != "variety":
            before = len(filtered)
            manual = list(set(keep_ids) | set(force_ids))
            filtered = merge_multi_versions(filtered, keep_langs, manual,
                                            task.get("merge_pick") or "best")
            if len(filtered) != before:
                _log(run_id, task_id, "info", "merge",
                     f"同集版本合并：{before} → {len(filtered)}"
                     f"（按语种保留画质最优）")

        # 综艺：先按日期/期号选优，再按整批最终列表顺排 E 号（同期上/中/下各占一号，
        # 并沿用目标目录已有集的 E 号、新集接着最大 E 往后排），最后生成文件名
        if lib == "variety":
            for it in filtered:
                it["_variety_key"] = _variety_key(it.get("_info"))
            if merge_on and filtered:
                _keep_ids = set(_as_str_list(task.get("keep_ids")))
                _forced_ids = set(_as_str_list(task.get("force_include_ids")))
                deduped = dedupe_same_episode(
                    filtered, task.get("episode_regex") or "", rmode,
                    skip_ids=_keep_ids | _forced_ids, lib="variety")
                if len(deduped) != len(filtered):
                    _log(run_id, task_id, "info", "dedupe",
                         f"同集去重：{len(filtered)} → {len(deduped)}（同集保留画质最高）")
                    filtered = deduped
            if filtered:
                try:
                    _existing = _variety_existing_names(task, a)
                except Exception:
                    _existing = []
                _ep_map = _assign_variety_episodes(
                    [(it.get("_info"),
                      it.get("_orig") or it.get("name") or "")
                     for it in filtered], _existing)
                for _i, it in enumerate(filtered):
                    it["_variety_ep"] = _ep_map.get(_i)

        # 语种只用于过滤/合并，不写进最终文件名；同集多版本重名由后面的
        # 同名兜底追加 (2)、(3)…，预览与落盘保持一致
        matched = []
        for it in filtered:
            orig = it.get("_orig") or it.get("name") or ""
            info = it.get("_info") or parse_media_name(orig, kind=lib)
            new_name = build_new_name(
                orig, it.get("_parent_names"), task.get("name") or "",
                task.get("rename_rule") or "", task.get("rename_repl") or "",
                bool(task.get("rename_full")), rmode, info, "",
                force_daily=bool(it.get("forced")), lib=lib,
                episode_no=(it.get("_variety_ep")
                            if lib == "variety" else None))
            regex_name = new_name
            if task.get("rename_rule") and mapping:
                new_name = apply_mapping(new_name, mapping, orig)
            mapped_name = new_name
            ov = rename_overrides.get(str(it.get("id") or ""), "")
            if ov:
                new_name = ov
            if lib == "variety":
                it["_variety_key"] = it.get("_variety_key") or _variety_key(info)
            else:
                it["_variety_key"] = None
            it.pop("_info", None)
            it.pop("_orig", None)
            matched.append({**it, "new_name": new_name,
                            "regex_name": regex_name,
                            "mapped_name": mapped_name})

        # 同名兜底：同集同语种手动勾选多个时，追加序号避免云端冲突
        _dedupe_new_names(matched)
        if daily_skipped:
            _log(run_id, task_id, "info", "filter",
                 f"日期综艺非正剧已排除：{daily_skipped} 个")
        _log(run_id, task_id, "info", "filter",
             f"过滤命中 {len(matched)} 个，跳过 {len(files) - len(matched)} 个",
             {"matched": len(matched), "total": len(files)})
        if not matched:
            _log(run_id, task_id, "warn", "filter",
                 "没有匹配文件，保留云端目标目录不变")
            if tmp_name and zip_map:
                try:
                    _delete_cloud_folder(a, ensure_cloud_target(a, task),
                                         tmp_name)
                except Exception:
                    pass
            media_status, media_error = _final_media_refresh(task, run_id, task_id)
            db.finish_transfer_run(run_id, "done", matched=0, saved=0,
                                   skipped=len(files),
                                   media_status=media_status,
                                   media_error=media_error)
            db.update_transfer_task(
                task_id, status="idle", last_finish_at=time.time(),
                last_error=None, last_error_kind=None)
            return

        merge_on = task.get("merge_versions")
        merge_on = True if merge_on is None else bool(merge_on)
        deduped = matched
        if merge_on and lib != "variety":
            _keep_ids = set(_as_str_list(task.get("keep_ids")))
            _forced_ids = set(_as_str_list(task.get("force_include_ids")))
            deduped = dedupe_same_episode(
                matched, task.get("episode_regex") or "", rmode,
                skip_ids=_keep_ids | _forced_ids)
        if len(deduped) != len(matched):
            _log(run_id, task_id, "info", "dedupe",
                 f"同集去重：{len(matched)} → {len(deduped)}（同集保留画质最高）")
            matched = deduped

        # 记录最终顺序，解压产物按此顺序插回，保证下载/刮削对齐
        for _i, _it in enumerate(matched):
            _it["_seq"] = _i
        plain_matched = [x for x in matched if not x.get("_virtual_zip")]
        zip_matched = [x for x in matched if x.get("_virtual_zip")]

        scrape_on = bool(int(task.get("scrape_enabled") or 0))
        staged_scrape = scrape_on and not (
            _merge_on and str(task.get("merge_role") or "") == "main")
        stage_name = stage_id = cloud_root_id = ""
        if staged_scrape:
            cloud_root_id = resolve_cloud_parent_id(
                a, task.get("cloud_parent_id"),
                task.get("cloud_parent_path"))
            stage_name, stage_id = _make_stage_folder(a, cloud_root_id, run_id)
            target_id = stage_id
            final_cloud_id = str(stage_id)
            _log(run_id, task_id, "info", "cloud_dir",
                 "自动刮削模式：先转存到临时目录，再按模板整理到所选网盘目录",
                 {"target_id": target_id, "cloud_root_id": cloud_root_id})
            _check_cancel(run_id)
            save_result = save_files(a, ctx, plain_matched, target_id) \
                if plain_matched else {"saved": 0, "items": []}
            saved_items = save_result.get("items") or []
            _log(run_id, task_id, "info", "save",
                 f"转存提交完成：{save_result.get('saved', 0)} 个文件")
            _check_cancel(run_id)
            if plain_matched and not all(x.get("new_fid") for x in saved_items):
                actual = wait_saved_items(
                    a, target_id,
                    [x.get("name") or "" for x in plain_matched])
                by_id = {str(x.get("id") or ""): x for x in actual}
                fixed = []
                for x in plain_matched:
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
            if zip_matched:
                _log(run_id, task_id, "warn", "zip",
                     "压缩包解压与自动刮削映射暂未合并处理，已跳过 %d 个压缩包"
                     % len(zip_matched))
        else:
            target_id = ensure_cloud_target(a, task)
            final_cloud_id = str(target_id)
            if _merge_on and str(task.get("merge_role") or "") == "main":
                _tmp_name = ".wb_merge_tmp_%d" % int(task_id)
                _temp_id = ensure_cloud_target_id(
                    a, final_cloud_id, _tmp_name)
                db.update_transfer_run(
                    run_id, merge_cloud_target_id=str(final_cloud_id),
                    merge_cloud_temp_id=str(_temp_id))
                target_id = _temp_id
                _log(run_id, task_id, "info", "cloud_dir",
                     f"音轨合并网盘临时子目录：最终目录下的 {_tmp_name}"
                     f"（最终目录 id={final_cloud_id}）",
                     {"target_id": target_id, "final_cloud_id": final_cloud_id})
            tfolder = task_folder_name(task)
            _lang = lang_folder_name(task) if tfolder else ""
            _season = season_folder_name(task) if tfolder else ""
            _log(run_id, task_id, "info", "cloud_dir",
                 f"云端目标目录就绪：{tfolder or '所选网盘目录'}"
                 + (f"/{_lang}" if _lang else "")
                 + (f"/{_season}" if _season else ""),
                 {"target_id": target_id})

            save_mode = str(task.get("save_mode") or "full")
            # 安全兜底：没有独立目标文件夹（未填文件夹名/未勾选建文件夹）时，
            # 目标就是用户选的父目录；此时绝不能执行「清空目录」。
            if save_mode != "incremental" and not (
                    tfolder and int(task.get("cloud_join_target", 1) or 0)):
                _log(run_id, task_id, "warn", "clear",
                     "未指定独立目标文件夹，已自动改为增量覆盖，跳过清空目录")
                save_mode = "incremental"
            _check_cancel(run_id)
            if save_mode == "incremental":
                names = [x.get("new_name") or x.get("name") or "" for x in matched]
                n_same = _drop_same_name(a, target_id, names)
                _log(run_id, task_id, "info", "incremental",
                     f"增量模式：同名 {n_same} 个直接覆盖，待转存 {len(plain_matched)} 个")
                if plain_matched:
                    _log(run_id, task_id, "info", "save",
                         f"开始转存 {len(plain_matched)} 个文件")
                    save_result = _save_with_overwrite(
                        a, ctx, plain_matched, target_id,
                        [x.get("new_name") or x.get("name") or ""
                         for x in plain_matched])
                else:
                    save_result = {"saved": 0, "items": []}
            else:
                n_clear = clear_cloud_target(
                    a, target_id, exclude=(tmp_name,) if tmp_name else ())
                _log(run_id, task_id, "info", "clear",
                     f"已清空云端目标目录顶层：{n_clear} 项")
                if plain_matched:
                    _log(run_id, task_id, "info", "save",
                         f"开始转存 {len(plain_matched)} 个文件")
                    save_result = save_files(a, ctx, plain_matched, target_id)
                else:
                    save_result = {"saved": 0, "items": []}
            saved_items = save_result.get("items") or []
            _log(run_id, task_id, "info", "save",
                 f"转存提交完成：{save_result.get('saved', 0)} 个文件")
            _check_cancel(run_id)

            if plain_matched and saved_items and all(x.get("new_fid") for x in saved_items):
                names = _unique_names(saved_items)
                renamed = []
                rename_failed = 0
                for x, nm in zip(saved_items, names):
                    fid = x["new_fid"]
                    old_name = x.get("name") or ""
                    size = int(x.get("size") or 0)
                    if nm != old_name:
                        ok = rename_with_retry(a, fid, old_name, nm,
                                               run_id, task_id,
                                               verify_parent=target_id)
                    else:
                        ok = True
                    if not ok:
                        rename_failed += 1
                    renamed.append({"id": fid,
                                    "name": nm if ok else old_name,
                                    "size": size})
                _log(run_id, task_id, "info", "locate",
                     f"已获取 {len(renamed)} 个新文件 ID")
            elif plain_matched:
                actual = wait_saved_items(a, target_id,
                                          [x.get("name") or "" for x in plain_matched])
                _log(run_id, task_id, "info", "locate",
                     f"云端已找到 {len(actual)} 个文件")
                rename_stats = {}
                renamed = rename_saved(a, actual, plain_matched, run_id, task_id,
                                       verify_parent=target_id,
                                       stats=rename_stats)
                rename_failed = rename_stats.get("failed", 0)
            else:
                renamed = []
                rename_failed = 0

            # ZIP：转存 -> 云解压 -> 产物改名落位（只处理有命中的包）
            if zip_matched:
                zip_renamed = _execute_unzip(
                    a, ctx, task, run_id, task_id, target_id, tmp_name,
                    zip_map, zip_matched)
                _log(run_id, task_id, "info", "zip",
                     f"解压产物已落位：{len(zip_renamed)}/{len(zip_matched)} 个文件")
                renamed = renamed + zip_renamed
                _seq_by_name = {}
                for _it in matched:
                    _seq_by_name.setdefault(_it.get("new_name") or "",
                                            _it.get("_seq", 10 ** 9))
                for _r in renamed:
                    _r.setdefault("_seq", _seq_by_name.get(
                        _r.get("name") or "", 10 ** 9))
                renamed.sort(key=lambda r: r.get("_seq", 10 ** 9))
            elif tmp_name:
                # ZIP 全部被过滤掉：只清理临时目录，不浪费一次云解压
                try:
                    _delete_cloud_folder(a, target_id, tmp_name)
                except Exception:
                    pass
        _log_rename_summary(run_id, task_id, renamed, rename_failed)
        locate_missing = max(0, len(matched) - len(renamed))
        if locate_missing:
            _log(run_id, task_id, "error", "locate",
                 f"有 {locate_missing} 个文件未在云端找到，本次不会下载")

        # 自动刮削：网盘先转存后刮削，再让本地/跨盘按定稿名预写元信息
        scrape_info = None
        if int(task.get("scrape_enabled") or 0):
            if staged_scrape:
                scrape_info = task_scrape.after_cloud(
                    task, run_id, a, stage_id, renamed, name_map,
                    lambda lv, st, msg, data=None: _log(
                        run_id, task_id, lv, st, msg, data), "series",
                    should_cancel=(lambda: _wait_if_paused(run_id)),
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
                        run_id, task_id, lv, st, msg, data), "series",
                    should_cancel=(lambda: _wait_if_paused(run_id)),
                    meta_dir_id=(final_cloud_id if _merge_on else ""))
                renamed = scrape_info.get("items") or renamed
                for i, row in enumerate(name_map):
                    if i < len(renamed):
                        row["final"] = str(renamed[i].get("name") or "")
        else:
            name_map = []

        # 音轨合并：把本轮最终落盘清单持久化，副任务提交 / 主任务配对都依赖它
        try:
            _manifest = [{
                "name": str(x.get("name") or ""),
                "id": str(x.get("id") or ""),
                "size": int(x.get("size") or 0),
                "parent_id": str(target_id or ""),
            } for x in renamed if str(x.get("name") or "")]
            db.update_transfer_run(
                run_id, files_json=json.dumps(_manifest, ensure_ascii=False))
        except Exception:
            traceback.print_exc()

        cross_thread = None
        if int(task.get("other_enabled") or 0) and renamed and not _merge_on:
            _cross_local = ""
            if int(task.get("download_local", 1) or 0):
                try:
                    _cross_local = (_scrape_local_root(task) if staged_scrape
                                    else local_target_path(task))
                except Exception:
                    _cross_local = ""
            _cross_dests = {}
            for _x in renamed:
                _rel = str(_x.get("rel_dir") or "").strip().strip("/")
                if _rel:
                    if _x.get("name"):
                        _cross_dests[str(_x["name"])] = _rel
                    if _x.get("id"):
                        _cross_dests[str(_x["id"])] = _rel
            cross_prepare = (task_scrape.make_cross_prepare(
                task, run_id, renamed, name_map,
                lambda lv, st, msg, data=None: _log(
                    run_id, task_id, lv, st, msg, data), "series",
                should_cancel=(lambda: _wait_if_paused(run_id)))
                if scrape_info is not None else None)
            cross_thread = _start_cross_transfer(
                task, run_id, a, target_id, renamed, "series",
                should_cancel=(lambda: _wait_if_paused(run_id)),
                local_dir=_cross_local, prepare=cross_prepare,
                dest_dirs=_cross_dests)

        if (not int(task.get("download_local", 1) or 0)
                and not _merge_on):
            _log(run_id, task_id, "info", "done", "仅转存模式：不下载到本地")
            if cross_thread is not None:
                _log(run_id, task_id, "info", "cross", "等待跨盘转存完成…")
                cross_thread.join()
            elif scrape_info is not None:
                task_scrape.cross_prepare_adhoc(
                    task, run_id, renamed, name_map,
                    lambda lv, st, msg, data=None: _log(
                        run_id, task_id, lv, st, msg, data), "series",
                    should_cancel=(lambda: _wait_if_paused(run_id)))
            cross_status, cross_error = _cross_result(run_id, "series")
            cross_failed = (cross_status == "failed")
            media_status, media_error = _final_media_refresh(task, run_id, task_id)
            _last_err = cross_error if cross_failed else None
            _last_kind = "cross_transfer" if cross_failed else None
            db.finish_transfer_run(
                run_id, "failed" if cross_failed else "done",
                matched=len(matched), saved=len(renamed), skipped=0,
                downloaded=0, download_tasks="[]",
                error=(cross_error if cross_failed else None),
                error_kind=("cross_transfer" if cross_failed else None),
                media_status=media_status, media_error=media_error)
            db.update_transfer_task(
                task_id, status="idle", last_finish_at=time.time(),
                last_error=_last_err, last_error_kind=_last_kind)
            _log(run_id, task_id, "error" if cross_failed else "info", "done",
                 "任务结束：跨盘转存失败" if cross_failed else "任务结束")
            return

        # 合并开启：先下载到临时中转目录（不勾选下载到本地时，成品只回传网盘）
        final_local_dir = ""
        if _merge_on:
            local_target = _merge_download_dir(task)
            if int(task.get("download_local", 1) or 0):
                final_local_dir = local_target_path(task)
                _log(run_id, task_id, "info", "local_dir",
                     f"音轨合并中转目录：{local_target}（最终目录：{final_local_dir}）")
            else:
                _log(run_id, task_id, "info", "local_dir",
                     f"音轨合并中转目录：{local_target}（仅回传网盘，本地不落盘）")
        else:
            local_target = (_scrape_local_root(task) if staged_scrape
                            else local_target_path(task))
        Path(local_target).mkdir(parents=True, exist_ok=True)
        _log(run_id, task_id, "info", "local_dir",
             f"本地下载目录就绪：{local_target}")
        try:
            _mf = _load_json((db.get_transfer_run(run_id) or {}).get("files_json"), [])
            if _mf:
                for _x in _mf:
                    _x["local_dir"] = local_target
                db.update_transfer_run(
                    run_id, files_json=json.dumps(_mf, ensure_ascii=False))
        except Exception:
            traceback.print_exc()

        if int(task.get("scrape_enabled") or 0):
            _scrape_dir = ""
            if _merge_on:
                if str(task.get("merge_role") or "") == "main":
                    _scrape_dir = final_local_dir
            else:
                _scrape_dir = local_target
            if _scrape_dir:
                task_scrape.prepare_local(
                    task, run_id, _scrape_dir, renamed, name_map,
                    lambda lv, st, msg, data=None: _log(
                        run_id, task_id, lv, st, msg, data), "series",
                    should_cancel=(lambda: _wait_if_paused(run_id)))

        local_exact = set()
        # stem -> [(文件名, 字节数, 是否有 .aria2/.qdl.json 续传标记)]
        local_videos = {}
        try:
            with os.scandir(local_target) as it:
                for ent in it:
                    try:
                        if ent.is_file(follow_symlinks=False):
                            local_exact.add(ent.name)
                            if _is_video_name(ent.name):
                                stem = os.path.splitext(ent.name)[0]
                                partial = _is_partial(ent.path)
                                local_videos.setdefault(stem, []).append(
                                    (ent.name, ent.stat().st_size, partial))
                    except OSError:
                        continue
        except OSError:
            pass

        nodes = []
        local_skipped = 0
        video_dir_cache = {os.path.normpath(local_target): local_videos}

        def _dir_videos(dpath):
            key = os.path.normpath(dpath)
            got = video_dir_cache.get(key)
            if got is not None:
                return got
            got = {}
            try:
                with os.scandir(dpath) as it:
                    for ent in it:
                        try:
                            if not ent.is_file(follow_symlinks=False):
                                continue
                            if not _is_video_name(ent.name):
                                continue
                            stem = os.path.splitext(ent.name)[0]
                            try:
                                sz = ent.stat().st_size
                            except OSError:
                                sz = 0
                            got.setdefault(stem, []).append(
                                (ent.name, sz, _is_partial(ent.path)))
                        except OSError:
                            continue
            except OSError:
                pass
            video_dir_cache[key] = got
            return got

        for x in renamed:
            name = x.get("name") or ""
            rel_dir = str(x.get("rel_dir") or "").strip().strip("/")
            if staged_scrape or rel_dir:
                full = os.path.join(local_target, rel_dir, name) \
                    if rel_dir else os.path.join(local_target, name)
                skip = False
                if _is_video_name(name):
                    dpath = os.path.dirname(full) or local_target
                    stem = os.path.splitext(name)[0]
                    cands = _dir_videos(dpath).get(stem) or []
                    complete = any(sz > 0 and not p for _n, sz, p in cands)
                    if complete:
                        skip = True
                        hit = next((c for c in cands
                                    if c[1] > 0 and not c[2]), None)
                        if hit:
                            _log(run_id, task_id, "info", "download",
                                 f"本地已完整，跳过：{Path(dpath) / hit[0]}")
                    elif cands:
                        _log(run_id, task_id, "warn", "download",
                             f"发现半成品（带 .aria2/.qdl.json），删除后重新下载：{name}")
                        for cn, _sz, _p in cands:
                            _remove_download_files(os.path.join(dpath, cn))
                elif os.path.isfile(full):
                    try:
                        sz = os.path.getsize(full)
                    except OSError:
                        sz = 0
                    partial = _is_partial(full)
                    if sz > 0 and not partial:
                        skip = True
                        _log(run_id, task_id, "info", "download",
                             f"本地已完整，跳过：{full}")
                    else:
                        _remove_download_files(full)
            elif _is_video_name(name):
                stem = os.path.splitext(name)[0]
                cands = local_videos.get(stem) or []
                # 不比较大小：不同资源同集的体积可能不同。
                # 只认「非空且没有 .aria2/.qdl.json 续传标记」为完整；带标记就是半成品。
                complete = any(sz > 0 and not p for _n, sz, p in cands)
                if complete:
                    skip = True
                    hit = next((c for c in cands if c[1] > 0 and not c[2]), None)
                    if hit:
                        _log(run_id, task_id, "info", "download",
                             f"本地已完整，跳过：{Path(local_target) / hit[0]}")
                elif cands:
                    skip = False
                    _log(run_id, task_id, "warn", "download",
                         f"发现半成品（带 .aria2/.qdl.json），删除后重新下载：{name}")
                    for cn, _sz, _p in cands:
                        _remove_download_files(os.path.join(local_target, cn))
                else:
                    skip = False
            else:
                skip = name in local_exact
            if skip:
                local_skipped += 1
                continue
            node = {"id": x.get("id"), "name": name,
                    "size": int(x.get("size") or 0), "is_dir": False}
            if rel_dir:
                node["rel_dir"] = rel_dir
            nodes.append(node)
        _log(run_id, task_id, "info", "download",
             f"本地完整文件跳过 {local_skipped} 个（视频需非空且无 .aria2/.qdl.json），待下载 {len(nodes)} 个")

        if not nodes:
            if _merge_on:
                # 主画面本地已完整（重试场景）：不下载也要继续准备副音轨并合并
                db.update_transfer_run(
                    run_id, status="downloading", matched=len(matched),
                    saved=len(renamed), skipped=local_skipped, downloaded=0,
                    download_tasks="[]")
                db.update_transfer_task(task_id, status="downloading")
                db.create_transfer_watch(
                    task_id, run_id, [], local_target,
                    task.get("media_library_guid") or "",
                    task.get("media_library_name") or "")
                _log(run_id, task_id, "info", "wait_download",
                     "主画面本地文件已完整，直接准备副音轨")
                return
            if cross_thread is not None:
                _log(run_id, task_id, "info", "cross", "等待跨盘转存完成…")
                cross_thread.join()
            elif scrape_info is not None:
                task_scrape.cross_prepare_adhoc(
                    task, run_id, renamed, name_map,
                    lambda lv, st, msg, data=None: _log(
                        run_id, task_id, lv, st, msg, data), "series",
                    should_cancel=(lambda: _wait_if_paused(run_id)))
            cross_status, cross_error = _cross_result(run_id, "series")
            cross_failed = (cross_status == "failed")
            # 只要选了媒体库，任务结束前都刷新一次（不看之前流程结果）
            media_status, media_error = _final_media_refresh(
                task, run_id, task_id)
            _log(run_id, task_id, "info", "done", "没有需要下载的文件")
            _last_err = cross_error if cross_failed else None
            _last_kind = "cross_transfer" if cross_failed else None
            db.finish_transfer_run(
                run_id, "failed" if cross_failed else "done",
                matched=len(matched), saved=len(renamed),
                skipped=local_skipped, downloaded=0, download_tasks="[]",
                error=(cross_error if cross_failed else None),
                error_kind=("cross_transfer" if cross_failed else None),
                media_status=media_status, media_error=media_error)
            db.update_transfer_task(
                task_id, status="idle", last_finish_at=time.time(),
                last_error=_last_err, last_error_kind=_last_kind)
            return

        _check_cancel(run_id)
        res = tasks.enqueue_tree(task["drive"], nodes, local_target,
                                 origin="transfer")
        task_ids = res.get("task_ids") or []
        _log(run_id, task_id, "info", "download",
             f"已创建下载任务 {len(task_ids)} 条，文件 {res.get('files', len(nodes))} 个",
             {"task_ids": task_ids})

        try:
            _check_cancel(run_id)
        except _Cancelled:
            _cancel_enqueued(task_ids)
            raise
        db.update_transfer_run(run_id, status="downloading",
                               matched=len(matched), saved=len(renamed),
                               skipped=local_skipped, downloaded=0,
                               download_tasks=json.dumps(task_ids))
        db.update_transfer_task(task_id, status="downloading")
        db.create_transfer_watch(task_id, run_id, task_ids, local_target,
                                 task.get("media_library_guid") or "",
                                 task.get("media_library_name") or "")
        _log(run_id, task_id, "info", "wait_download", "等待下载完成…")
    except _Cancelled:
        _log(run_id, task_id, "warn", "cancel", "运行已取消")
        db.finish_transfer_run(run_id, "stopped", error="用户取消",
                               error_kind="cancelled")
        db.update_transfer_task(task_id, status="idle",
                                last_finish_at=time.time())
    except AuthExpired as e:
        _log(run_id, task_id, "error", "auth", str(e))
        db.finish_transfer_run(run_id, "failed", error=str(e),
                               error_kind="auth")
        db.update_transfer_task(task_id, status="idle", last_error=str(e),
                                last_error_kind="auth")
    except Exception as e:
        msg = f"{type(e).__name__}: {e}"
        kind = _classify_error(e)
        _log(run_id, task_id, "error", "error", msg,
             {"trace": traceback.format_exc()[-2000:]})
        db.finish_transfer_run(run_id, "failed", error=msg, error_kind=kind)
        _run = db.get_transfer_run(run_id) or {}
        _is_cron = (_run.get("trigger") or "") == "cron"
        if kind == "share_invalid" and _is_cron:
            _log(run_id, task_id, "warn", "resolve",
                 "分享链接解析失败：已标记「链接失效」并停用，"
                 "请更新链接或重新启用后再运行")
            db.update_transfer_task(task_id, status="expired", enabled=0,
                                    last_error=msg, last_error_kind=kind)
        else:
            db.update_transfer_task(task_id, status="idle", last_error=msg,
                                    last_error_kind=kind)


# ---------- 下载等待 + 媒体库刷新 ----------
# ---------- 转存任务音轨合并（一主多副） ----------

class _MergeSkip(Exception):
    """配对/时长/文件异常：整条主任务跳过合并，按原流程继续。"""


class _MergeStop(Exception):
    """用户停止/取消。"""


def _merge_is_on(task) -> bool:
    # 旧的「副音轨任务」已下线：role=sub 的任务按普通转存任务运行
    # 音轨合并只支持剧集任务，电影/综艺不参与
    return (bool(int((task or {}).get("merge_enabled") or 0))
            and str((task or {}).get("merge_role") or "") != "sub"
            and str((task or {}).get("task_type") or "series") == "series")


def _delete_watch_for_run(run_id: int):
    try:
        for w in db.list_waiting_transfer_watches():
            if int(w.get("run_id") or 0) == int(run_id):
                db.delete_transfer_watch(w["id"])
                _peak_clear(w["id"])
                _watch_progress.pop(w["id"], None)
    except Exception:
        traceback.print_exc()


def _merge_local_base(task: dict) -> str:
    """音轨合并本地工作根：优先最终本地落盘目录，未配置本地目录时用数据目录。"""
    try:
        return local_target_path(task)
    except Exception:
        return os.path.join(str(config.DATA_DIR), "merge_tmp")


def _merge_temp_root(task: dict) -> str:
    """音轨合并临时根：最终本地落盘目录/.wb_merge_tmp/task_<主任务ID>。

    过程文件（main_/sub_）都放在这里，任务完成后整目录删除。
    """
    role = str((task or {}).get("merge_role") or "")
    if role == "main":
        base = _merge_local_base(task)
        mid = int(task["id"])
        return os.path.join(base, ".wb_merge_tmp", "task_%d" % mid)
    main_id = int((task or {}).get("merge_pair_task_id") or 0)
    main = db.get_transfer_task(main_id) if main_id else None
    if (not main or not int(main.get("merge_enabled") or 0)
            or str(main.get("merge_role") or "") != "main"):
        raise ValueError("配对主任务不存在或未启用音轨合并")
    base = _merge_local_base(main)
    return os.path.join(base, ".wb_merge_tmp", "task_%d" % int(main["id"]))


def _merge_download_dir(task: dict) -> str:
    """合并开启后的下载中转目录：主任务 main_<id>，副任务 sub_<id>。"""
    role = str(task.get("merge_role") or "")
    if role == "main":
        root = _merge_temp_root(task)
        d = os.path.join(root, "main_%s" % int(task["id"]))
    else:
        root = _merge_temp_root(task)
        d = os.path.join(root, "sub_%s" % int(task["id"]))
    return d


def _manifest_with_local(run, task) -> list:
    """本轮最终落盘清单：文件名 + 云端 id + 本地绝对路径。"""
    raw = _load_json((run or {}).get("files_json"), [])
    try:
        local_dir = local_target_path(task)
    except Exception:
        local_dir = ""
    out = []
    for x in raw or []:
        name = str(x.get("name") or "")
        if not name:
            continue
        lp = str(x.get("local_path") or "")
        if not lp:
            base = str(x.get("local_dir") or local_dir)
            lp = os.path.join(base, name) if base else ""
        out.append({**x, "name": name, "local_path": lp})
    return out


def _sub_payload_files(payload) -> list:
    files = (payload or {}).get("files") if isinstance(payload, dict) else None
    out = []
    for x in files or []:
        if not isinstance(x, dict):
            continue
        name = str(x.get("name") or "")
        lp = str(x.get("local_path") or "")
        if not name or not lp:
            continue
        out.append({"name": name, "local_path": lp,
                    "id": str(x.get("id") or ""),
                    "size": int(x.get("size") or 0),
                    "parent_id": str(x.get("parent_id") or "0")})
    return out


def _finish_queue_task(task_id: int):
    try:
        from . import queues
        queues.on_task_done("series", task_id)
    except Exception:
        pass


def _log_merge_temp_dirs(run_id: int, task_id: int, task: dict):
    """失败/停止时把本地与网盘中转目录写进日志，方便人工找源文件。"""
    try:
        _d = _merge_download_dir(task or {})
        _log(run_id, task_id, "warn", "merge",
             "本地中转目录：%s" % _d)
    except Exception:
        pass
    try:
        _cp = str((task or {}).get("merge_cloud_temp_parent_path") or "").strip()
        if not _cp and str((task or {}).get("merge_role") or "") == "sub":
            _main = db.get_transfer_task(
                int((task or {}).get("merge_pair_task_id") or 0))
            _cp = str((_main or {}).get("merge_cloud_temp_parent_path") or "").strip()
        if _cp:
            _log(run_id, task_id, "warn", "merge",
                 "网盘中转目录：%s" % _cp)
    except Exception:
        pass


def _merge_fail(run_id: int, task_id: int, watch_id, error: str,
                kind: str = "merge"):
    """主任务合并/回传失败：保留全部源文件，任务失败可重试。"""
    run = db.get_transfer_run(run_id)
    if not run or (run.get("status") or "") not in ("downloading", "running"):
        if watch_id:
            try:
                db.delete_transfer_watch(watch_id)
            except Exception:
                pass
        return
    msg = str(error or "音轨合并失败")
    db.update_transfer_run(run_id, merge_status=_MERGE_STATUS_FAILED,
                           merge_error=msg)
    db.revert_merge_subs(run_id)
    db.finish_transfer_run(run_id, "failed", error=msg, error_kind=kind)
    db.update_transfer_task(task_id, status="idle",
                            last_finish_at=time.time(),
                            last_error=msg, last_error_kind=kind)
    _log(run_id, task_id, "error", "merge", "音轨合并失败：" + msg)
    _log_merge_temp_dirs(run_id, task_id,
                         db.get_transfer_task(task_id) or {})
    try:
        _delete_merge_sources(db.get_transfer_task(task_id) or {}, run,
                              run_id, task_id)
    except Exception:
        pass
    if watch_id:
        try:
            db.delete_transfer_watch(watch_id)
        except Exception:
            pass
    _peak_clear(watch_id or 0)
    _pause_runs.discard(int(run_id))
    _finish_queue_task(task_id)


def _merge_stopped(run_id: int, task_id: int, watch_id):
    run = db.get_transfer_run(run_id)
    if not run or (run.get("status") or "") not in ("downloading", "running"):
        return
    try:
        from . import merge
        merge.cancel_transfer_run(run_id)
    except Exception:
        pass
    db.update_transfer_run(run_id, merge_status=_MERGE_STATUS_STOPPED)
    db.revert_merge_subs(run_id)
    db.finish_transfer_run(run_id, "stopped", error="用户停止",
                           error_kind="cancelled")
    db.update_transfer_task(task_id, status="idle",
                            last_finish_at=time.time())
    _log(run_id, task_id, "warn", "merge", "音轨合并已停止，清理临时文件")
    _log_merge_temp_dirs(run_id, task_id,
                         db.get_transfer_task(task_id) or {})
    try:
        _delete_merge_sources(db.get_transfer_task(task_id) or {}, run,
                              run_id, task_id)
    except Exception:
        pass
    if watch_id:
        try:
            db.delete_transfer_watch(watch_id)
        except Exception:
            pass
    _pause_runs.discard(int(run_id))
    _finish_queue_task(task_id)


def _merge_restore_local(task: dict, run: dict, run_id: int,
                         task_id: int):
    """跳过合并时，把主画面中转文件搬回正常目标目录。"""
    moved = failed = 0
    src_dirs = set()
    try:
        dst_dir = local_target_path(task)
    except Exception as e:
        _log(run_id, task_id, "error", "merge",
             "确定最终目录失败：%s" % e)
        return
    os.makedirs(dst_dir, exist_ok=True)
    for f in _manifest_with_local(run, task):
        src = str(f.get("local_path") or "")
        name = str(f.get("name") or "")
        if not src or not name or not os.path.isfile(src):
            continue
        src_dirs.add(os.path.dirname(src))
        dst = os.path.join(dst_dir, name)
        if os.path.abspath(src) == os.path.abspath(dst):
            continue
        try:
            shutil.move(src, dst)
            moved += 1
        except Exception as e:
            failed += 1
            _log(run_id, task_id, "error", "merge",
                 "搬回文件失败：%s → %s（%s）" % (src, dst, e))
    if moved or failed:
        _log(run_id, task_id,
             "warn" if failed else "info", "merge",
             "已把中转文件搬回最终目录：%d 个%s"
             % (moved, ("；失败 %d 个" % failed) if failed else ""))
    if not failed:
        # 主画面搬走后，main_<ID> 里只剩本次副音轨素材，整目录删除
        _cleanup_local_temp(task, src_dirs, run_id, task_id)
    else:
        for d in src_dirs:
            if not d:
                continue
            try:
                os.rmdir(d)
            except OSError:
                pass


def _merge_skip(run_id: int, task_id: int, task: dict, reason: str):
    """跳过音轨合并：按原流程继续（原文件跨盘 + 刷新媒体库），不删源。"""
    run = db.get_transfer_run(run_id)
    if not run or (run.get("status") or "") not in ("downloading", "running"):
        return
    if str(run.get("merge_status") or "") == _MERGE_STATUS_SKIPPED:
        return
    reason = str(reason or "音轨合并已跳过")
    if int(task.get("download_local", 1) or 0):
        # 勾选下载到本地：先把中转文件搬回最终目录，再按原流程继续
        try:
            _merge_restore_local(task, run, run_id, task_id)
        except Exception:
            traceback.print_exc()
    else:
        # 不落本地：主画面中转文件直接随任务目录清理，不搬回最终目录
        try:
            root = _merge_temp_root(task)
            _cleanup_local_temp(
                task, [os.path.join(root, "main_%s" % int(task_id))],
                run_id, task_id)
        except Exception:
            traceback.print_exc()
    # 网盘中转文件也挪回主任务正常的网盘目标目录，后续跨盘按原流程走
    try:
        _final_cloud = str(run.get("merge_cloud_target_id") or "")
        if _final_cloud:
            _files = _manifest_with_local(run, task)
            _ids = [str(f.get("id") or "") for f in _files
                    if str(f.get("id") or "")]
            _a = get_adapter(task["drive"])
            _a.ensure_auth()
            if _ids:
                _a.move(_ids, _final_cloud)
                for _f in _files:
                    _f["parent_id"] = _final_cloud
                db.update_transfer_run(
                    run_id, files_json=json.dumps(_files, ensure_ascii=False))
                _log(run_id, task_id, "info", "merge",
                     "已把网盘中转文件移动到最终目录：%d 个" % len(_ids))
            # 中转目录里的剩余文件（如 NFO/缩略图）也一并清掉；只删 main_<ID>
            _delete_cloud_temp_folder(_a, task, run, run_id, task_id)
            _delete_source_cloud_roots(run, run_id, task_id)
    except Exception as e:
        _log(run_id, task_id, "error", "merge",
             "网盘中转文件移动失败（跨盘将使用中转目录）：%s" % e)
    # 原本为合并而推迟的跨盘，现在按原文件继续（先启动，避免 watch 提前收尾）
    try:
        if int(task.get("other_enabled") or 0):
            files = _manifest_with_local(run, task)
            if files:
                a = get_adapter(task["drive"])
                a.ensure_auth()
                renamed = [{"id": f.get("id"), "name": f.get("name"),
                            "size": int(f.get("size") or 0)} for f in files]
                local_dir = ""
                if int(task.get("download_local", 1) or 0):
                    try:
                        local_dir = local_target_path(task)
                    except Exception:
                        local_dir = ""
                _start_cross_transfer(
                    task, run_id, a, str(files[0].get("parent_id") or "0"),
                    renamed, "series",
                    should_cancel=(lambda: _wait_if_paused(run_id)),
                    local_dir=local_dir)
    except Exception as e:
        _log(run_id, task_id, "error", "cross",
             "跳过合并后启动原文件跨盘失败：%s" % e)
    db.update_transfer_run(run_id, merge_status=_MERGE_STATUS_SKIPPED,
                           merge_skip=reason)
    _log(run_id, task_id, "warn", "merge",
         "音轨合并已跳过（按原流程继续，副音轨素材已清理）：" + reason)


def _handle_sub_merge(w: dict, run: dict, task: dict):
    """副任务：把落盘清单提交给主任务，然后结束（不跨盘/不刷库/不删源）。"""
    run_id = int(w["run_id"])
    task_id = int(w["task_id"])
    main_id = int(task.get("merge_pair_task_id") or 0)
    main = db.get_transfer_task(main_id) if main_id else None
    if (not main or not int(main.get("merge_enabled") or 0)
            or str(main.get("merge_role") or "") != "main"
            or str(main.get("task_type") or "series") != "series"):
        reason = "未找到已启用的配对主任务"
        db.update_transfer_run(run_id, merge_status=_MERGE_STATUS_SKIPPED,
                               merge_skip=reason)
        db.finish_transfer_run(run_id, "done",
                               downloaded=int(run.get("downloaded") or 0))
        db.update_transfer_task(task_id, status="idle",
                                last_finish_at=time.time())
        _log(run_id, task_id, "warn", "merge", reason + "，本次未提交落盘信息")
        db.delete_transfer_watch(w["id"])
        _peak_clear(w["id"])
        _finish_queue_task(task_id)
        return

    files = _manifest_with_local(run, task)
    if not files:
        _merge_fail(run_id, task_id, w["id"], "本轮没有落盘文件可提交")
        return
    missing = [f["name"] for f in files if not os.path.isfile(f["local_path"])]
    if missing:
        _merge_fail(run_id, task_id, w["id"],
                    "落盘文件缺失：%s" % "、".join(missing[:5]))
        return

    payload = {
        "drive": task.get("drive") or "",
        "local_dir": (os.path.dirname(files[0]["local_path"])
                      if files else ""),
        "files": [{"name": f["name"], "local_path": f["local_path"],
                   "id": f.get("id") or "", "size": int(f.get("size") or 0),
                   "parent_id": f.get("parent_id") or "0"} for f in files],
    }
    db.submit_merge_sub(int(main["id"]), task_id, run_id, payload)
    db.update_transfer_run(run_id, merge_status=_MERGE_STATUS_SUBMITTED)
    db.finish_transfer_run(run_id, "done",
                           downloaded=int(run.get("downloaded") or 0))
    db.update_transfer_task(task_id, status="idle",
                            last_finish_at=time.time(),
                            last_error=None, last_error_kind=None)
    _log(run_id, task_id, "info", "merge",
         "已提交落盘信息给主任务《%s》：%d 个文件，请在主任务里查看"
         % (main.get("name") or ("任务 #%s" % main["id"]), len(files)))
    db.delete_transfer_watch(w["id"])
    _peak_clear(w["id"])
    _finish_queue_task(task_id)


def _handle_main_merge(w: dict, run: dict, task: dict) -> bool:
    """主任务：下载完成后先准备副音轨素材，再按最终文件名配对合并。

    返回 True 表示本次已处理（watch 继续或已结束）；False 表示跳过合并，
    交给外层按原流程收尾。
    """
    run_id = int(w["run_id"])
    task_id = int(w["task_id"])
    status = str(run.get("merge_status") or "")

    if status in (_MERGE_STATUS_PREPARING, _MERGE_STATUS_MERGING,
                  _MERGE_STATUS_SUBMITTED):
        return True
    if status in (_MERGE_STATUS_DONE, _MERGE_STATUS_FAILED,
                  _MERGE_STATUS_STOPPED):
        return True
    if status == _MERGE_STATUS_SKIPPED:
        return False

    if not status:
        sources = [s for s in db.list_merge_sources(task_id)
                   if str(s.get("share_url") or "").strip()]
        if not sources:
            _merge_skip(run_id, task_id, task, "没有配置副音轨链接")
            return True
        ids = [int(s["id"]) for s in sources]
        db.update_transfer_run(run_id,
                               merge_status=_MERGE_STATUS_PREPARING,
                               merge_subs=json.dumps(ids))
        _log(run_id, task_id, "info", "merge",
             "主画面下载完成，开始准备 %d 条副音轨素材" % len(ids))
        with _merge_threads_lock:
            if run_id in _merge_threads:
                return True
            _merge_threads.add(run_id)
        threading.Thread(target=_merge_sources_worker,
                         args=(run_id, task_id, w["id"], list(ids)),
                         daemon=True,
                         name="transfer-merge-src-%s" % run_id).start()
        return True
    return True


def _source_matched_files(task: dict, src: dict, files: list,
                          run_id: int, task_id: int, label: str) -> list:
    """按某条副音轨来源自己的过滤/重命名配置生成待转存清单。"""
    filters = _load_json(src.get("filter_json"), {})
    mapping = parse_mapping(src.get("mapping") or "")
    rmode = ("regex" if str(src.get("rename_mode") or "").lower() == "regex"
             else "smart")
    ep_regex = str(src.get("episode_regex") or "")
    force_ids = set(_as_str_list(src.get("force_include_ids")))
    force_exclude_ids = set(_as_str_list(src.get("force_exclude_ids")))
    rename_overrides = _as_str_map(src.get("rename_overrides"))
    filtered = []
    for f in files:
        orig = f.get("name") or ""
        info = parse_media_name(orig, parents=f.get("_parent_names"))
        fid = str(f.get("id") or "")
        if fid and fid in force_exclude_ids:
            continue
        forced = bool(fid) and fid in force_ids
        if info.is_daily and not info.is_daily_episode and not forced:
            continue
        ok, _reason = match_filters(f, orig, filters, ep_regex, rmode)
        if not ok and not forced:
            continue
        filtered.append({
            **f,
            "episode": _item_episode(f, ep_regex, rmode),
            "season": info.season,
            "lang": detect_language(orig),
            "score": quality_rank(orig),
            "forced": forced,
            "_info": info,
            "_orig": orig,
        })
    mv = src.get("merge_versions")
    mv = True if mv is None else bool(int(mv))
    if mv and filtered:
        filtered = merge_multi_versions(
            filtered,
            _load_json(src.get("keep_langs"), []) or [],
            list(set(_as_str_list(src.get("keep_ids"))) | force_ids),
            src.get("merge_pick") or "best")
    matched = []
    for it in filtered:
        orig = it.get("_orig") or it.get("name") or ""
        info = it.get("_info") or parse_media_name(orig)
        new_name = build_new_name(
            orig, it.get("_parent_names"), task.get("name") or "",
            src.get("rename_rule") or "", src.get("rename_repl") or "",
            bool(int(src.get("rename_full") or 0)), rmode, info, "",
            force_daily=bool(it.get("forced")))
        regex_name = new_name
        if src.get("rename_rule") and mapping:
            new_name = apply_mapping(new_name, mapping, orig)
        mapped_name = new_name
        ov = rename_overrides.get(str(it.get("id") or ""), "")
        if ov:
            new_name = ov
        it.pop("_info", None)
        it.pop("_orig", None)
        matched.append({**it, "new_name": new_name,
                        "regex_name": regex_name,
                        "mapped_name": mapped_name})
    _dedupe_new_names(matched)
    if mv:
        matched = dedupe_same_episode(
            matched, ep_regex, rmode,
            skip_ids=set(_as_str_list(src.get("keep_ids")))
            | set(_as_str_list(src.get("force_include_ids"))))
    _log(run_id, task_id, "info", "merge",
         "%s：过滤命中 %d 个（扫描 %d 个）"
         % (label, len(matched), len(files)),
         {"matched": len(matched), "total": len(files)})
    return matched


def _download_source_files(drive: str, renamed: list, local_dir: str,
                           run_id: int, task_id: int, label: str) -> list:
    """把某条副音轨的整理结果下载到本地子目录，返回落盘清单。"""
    nodes = []
    for x in renamed:
        name = str(x.get("name") or "")
        if not name:
            continue
        lp = os.path.join(local_dir, name)
        if os.path.isfile(lp) and os.path.getsize(lp) > 0 \
                and not _is_partial(lp):
            continue
        _remove_download_files(lp)
        nodes.append({"id": x.get("id"), "name": name,
                      "size": int(x.get("size") or 0), "is_dir": False})
    if nodes:
        _log(run_id, task_id, "info", "merge",
             "%s：开始下载 %d 个文件" % (label, len(nodes)))
        res = tasks.enqueue_tree(drive, nodes, local_dir,
                                 origin="transfer")
        ids = res.get("task_ids") or []
        while True:
            if _wait_if_paused(run_id):
                _cancel_enqueued(ids)
                raise _MergeStop()
            st = db.download_tasks_finished(ids)
            if st.get("finished"):
                break
            time.sleep(2)
        failed = 0
        for it in st.get("items") or []:
            if it.get("status") == "failed":
                failed += max(1, int(it.get("failed_n") or 0))
            else:
                failed += int(it.get("failed_n") or 0)
        if failed:
            raise _MergeSkip("%s 有 %d 个文件下载失败" % (label, failed))
    out = []
    for x in renamed:
        name = str(x.get("name") or "")
        if not name:
            continue
        lp = os.path.join(local_dir, name)
        if not os.path.isfile(lp):
            raise _MergeSkip("%s 下载文件不存在：%s" % (label, name))
        out.append({"name": name, "local_path": lp,
                    "id": str(x.get("id") or ""),
                    "size": int(x.get("size") or 0),
                    "parent_id": str(x.get("parent_id") or "")})
    return out


def _prepare_one_merge_source(task: dict, src: dict, label: str, run_id: int,
                              task_id: int, main_local_root: str,
                              cloud_main_id: str, idx: int):
    """解析一条副音轨链接 -> 过滤/重命名 -> 转存 -> 下载。

    返回 (files, meta)。meta 记录该源的网盘与临时中转目录，供成功后清理。
    副音轨可以来自不同网盘：不同网盘时在该网盘建
    「小布音轨中转/主任务名」临时目录，任务结束自动删除。
    """
    task_drive = str(task.get("drive") or "")
    src_drive = str(src.get("drive") or "").strip() or task_drive
    a = get_adapter(src_drive)
    a.ensure_auth()
    ctx = a.resolve_share(src.get("share_url") or "",
                          src.get("share_code") or "")
    _log(run_id, task_id, "info", "merge",
         "%s：分享链接解析成功（%s）" % (label, src_drive))
    files = walk_share(a, ctx, "0", True, "根目录")
    _log(run_id, task_id, "info", "merge",
         "%s：扫描完成，共 %d 个文件" % (label, len(files)),
         {"count": len(files)})
    matched = _source_matched_files(task, src, files, run_id, task_id, label)
    if not matched:
        return [], {}
    if _wait_if_paused(run_id):
        raise _MergeStop()
    if src_drive == task_drive:
        cloud_root_id = str(cloud_main_id)
        cloud_root_is_temp = False
        cloud_root_parent_id = ""
        cloud_root_name = ""
        sub_cloud_id = ensure_cloud_target_id(a, cloud_root_id, "sub_%d" % idx)
    else:
        # 跨网盘：源网盘根目录下自动建隐藏临时子目录，任务完成后整目录删除
        task_dir_name = ".wb_merge_tmp_%d" % int(task_id)
        cloud_root_id = ensure_cloud_target_id(a, "0", task_dir_name)
        cloud_root_is_temp = True
        cloud_root_parent_id = "0"
        cloud_root_name = task_dir_name
        sub_cloud_id = ensure_cloud_target_id(a, cloud_root_id, "sub_%d" % idx)
    try:
        try:
            clear_cloud_target(a, sub_cloud_id)
        except Exception:
            pass
        save_result = save_files(a, ctx, matched, sub_cloud_id)
        saved_items = save_result.get("items") or []
        if saved_items and all(x.get("new_fid") for x in saved_items):
            names = _unique_names(saved_items)
            renamed = []
            for x, nm in zip(saved_items, names):
                fid = x["new_fid"]
                old_name = x.get("name") or ""
                ok = (True if nm == old_name else
                      rename_with_retry(a, fid, old_name, nm, run_id, task_id,
                                        verify_parent=sub_cloud_id))
                renamed.append({"id": fid,
                                "name": nm if ok else old_name,
                                "size": int(x.get("size") or 0)})
        else:
            actual = wait_saved_items(
                a, sub_cloud_id, [x.get("name") or "" for x in matched])
            renamed = rename_saved(a, actual, matched, run_id, task_id,
                                   verify_parent=sub_cloud_id)
        if not renamed:
            raise _MergeSkip("%s 转存后没有找到文件" % label)
        _log(run_id, task_id, "info", "merge",
             "%s：已转存并整理 %d 个文件" % (label, len(renamed)))
        local_dir = os.path.join(main_local_root, "sub_%d" % idx)
        Path(local_dir).mkdir(parents=True, exist_ok=True)
        downloaded = _download_source_files(src_drive, renamed, local_dir,
                                            run_id, task_id, label)
    except _MergeStop:
        raise
    except Exception:
        # 跨网盘时本函数自己建的临时根，失败立即清理，避免残留
        if cloud_root_is_temp:
            try:
                a.delete([cloud_root_id], cloud_root_parent_id or "0")
                _log(run_id, task_id, "warn", "merge",
                     "%s：已清理失败的临时目录（%s）" % (label, src_drive))
            except Exception:
                pass
        raise
    return downloaded, {"drive": src_drive,
                        "cloud_root_id": cloud_root_id,
                        "cloud_root_parent_id": cloud_root_parent_id,
                        "cloud_root_name": cloud_root_name,
                        "cloud_root_is_temp": cloud_root_is_temp}


def _merge_sources_worker(run_id: int, task_id: int, watch_id,
                          source_ids: list):
    """主任务线程：准备全部副音轨素材，然后交给配对合并。"""
    try:
        task = db.get_transfer_task(task_id)
        run = db.get_transfer_run(run_id)
        if not task or not run:
            return
        sources = {int(s["id"]): s for s in db.list_merge_sources(task_id)}
        main_local_root = _merge_download_dir(task)
        cloud_main_id = str(run.get("merge_cloud_temp_id") or "")
        if not cloud_main_id:
            raise _MergeSkip("主任务缺少网盘中转目录")

        # 合并前：最终目录已有全部成品时，直接跳过副音轨下载与合并
        if int(task.get("download_local", 1) or 0):
            try:
                _final_dir = local_target_path(task)
            except Exception:
                _final_dir = ""
            _files0 = _manifest_with_local(run, task)
            if _final_dir and _files0:
                _all_have = True
                for _f in _files0:
                    if not _local_finished_video(
                            _final_dir, os.path.splitext(_f["name"])[0]):
                        _all_have = False
                        break
                if _all_have:
                    _log(run_id, task_id, "info", "merge",
                         "最终目录已有全部成品，跳过副音轨下载与合并")
                    db.update_transfer_run(run_id, merge_sources_json="[]")
                    _pair_merge_worker(run_id, task_id, watch_id, [])
                    return

        prepared = []
        for idx, sid in enumerate(source_ids, 1):
            if _wait_if_paused(run_id):
                raise _MergeStop()
            src = sources.get(int(sid))
            if not src:
                continue
            label = "副音轨 %d" % idx
            files, meta = _prepare_one_merge_source(
                task, src, label, run_id, task_id, main_local_root,
                cloud_main_id, idx)
            if not files:
                raise _MergeSkip("%s 没有匹配的文件" % label)
            prepared.append({"source_id": int(sid), "label": label,
                             "share_url": src.get("share_url") or "",
                             "drive": (meta or {}).get("drive") or "",
                             "cloud_root_id": (meta or {}).get("cloud_root_id") or "",
                             "cloud_root_parent_id": (
                                 (meta or {}).get("cloud_root_parent_id") or ""),
                             "cloud_root_name": (meta or {}).get("cloud_root_name") or "",
                             "cloud_root_is_temp": bool(
                                 (meta or {}).get("cloud_root_is_temp")),
                             "files": files})
            # 每完成一条就落库：后面的源失败跳过时，已完成的临时目录也能清理
            db.update_transfer_run(
                run_id,
                merge_sources_json=json.dumps(prepared, ensure_ascii=False))
        if not prepared:
            raise _MergeSkip("没有可用的副音轨素材")
        db.update_transfer_run(
            run_id,
            merge_sources_json=json.dumps(prepared, ensure_ascii=False))
        _log(run_id, task_id, "info", "merge",
             "副音轨素材准备完成：%d 条，开始按最终文件名配对" % len(prepared))
        _pair_merge_worker(run_id, task_id, watch_id,
                           [int(x["source_id"]) for x in prepared])
    except _MergeSkip as e:
        _merge_skip(run_id, task_id, db.get_transfer_task(task_id) or {},
                    str(e))
        with _merge_threads_lock:
            _merge_threads.discard(int(run_id))
    except _MergeStop:
        _merge_stopped(run_id, task_id, watch_id)
        with _merge_threads_lock:
            _merge_threads.discard(int(run_id))
    except Exception as e:
        _merge_skip(run_id, task_id, db.get_transfer_task(task_id) or {},
                    "副音轨处理异常：%s: %s" % (type(e).__name__, e))
        with _merge_threads_lock:
            _merge_threads.discard(int(run_id))


def _build_merge_tracks(norm: list) -> list:
    from . import merge
    tracks = []
    for fi, f in enumerate(norm):
        for ai, a in enumerate(f.get("audios") or []):
            code = merge.normalize_lang(a.get("language"))
            if code in ("", "und"):
                code = merge.normalize_lang(f.get("language"))
            if code in ("", "und"):
                title = str(f.get("title") or "").strip() or ("音轨 %d" % (ai + 1))
            else:
                title = merge.lang_title(code)
            tracks.append({"f": fi, "a": ai, "title": title,
                           "language": code or "und",
                           "_r": merge.lang_rank(code or "und"),
                           "_s": fi, "_a": ai})
    tracks.sort(key=lambda t: (t["_r"], t["_s"], t["_a"]))
    for t in tracks:
        t.pop("_r", None)
        t.pop("_s", None)
        t.pop("_a", None)
    return tracks


def _cleanup_local_temp(task: dict, dirs, run_id: int, task_id: int):
    """删除本次合并的整个本地隐藏临时目录（含 main_/sub_ 及 .wb_merge_tmp）。"""
    try:
        root = os.path.abspath(_merge_temp_root(task))
    except Exception:
        root = ""
    if not root:
        return
    removed = False
    try:
        if os.path.isdir(root):
            shutil.rmtree(root)
            removed = True
    except FileNotFoundError:
        pass
    except Exception as e:
        _log(run_id, task_id, "warn", "merge",
             "删除本地临时目录失败：%s（%s）" % (root, e))
        return
    # 清掉空的隐藏父目录 .wb_merge_tmp，保证最终目录不留多余目录
    parent = os.path.dirname(root)
    try:
        if (os.path.basename(parent) == ".wb_merge_tmp"
                and os.path.isdir(parent) and not os.listdir(parent)):
            os.rmdir(parent)
    except OSError:
        pass
    if removed:
        _log(run_id, task_id, "info", "merge",
             "已删除本地临时目录：%s" % root)


def _delete_cloud_temp_folder(a, task: dict, run: dict, run_id: int,
                              task_id: int) -> bool:
    """删除主任务的网盘中转子目录（main_<id>）及其内容；回收站不管。"""
    folder_id = str((run or {}).get("merge_cloud_temp_id") or "")
    if not folder_id:
        return False
    parent_id = str((run or {}).get("merge_cloud_target_id") or "")
    if not parent_id:
        try:
            parent_id = resolve_cloud_parent_id(
                a, task.get("merge_cloud_temp_parent_id"),
                task.get("merge_cloud_temp_parent_path"))
        except Exception:
            parent_id = str(task.get("merge_cloud_temp_parent_id") or "0")
    name = ".wb_merge_tmp_%d" % int(task_id)
    try:
        a.delete([folder_id], str(parent_id))
    except Exception as e:
        # 兜底：先删目录内条目，再删目录
        try:
            items = a.list_dir(folder_id) or []
            ids = [str(x.get("id") or "") for x in items
                   if str(x.get("id") or "")]
            if ids:
                a.delete(ids, folder_id)
            a.delete([folder_id], str(parent_id))
        except Exception:
            _log(run_id, task_id, "warn", "merge",
                 "删除网盘临时子目录失败：%s（%s）" % (name, e))
            return False
    _log(run_id, task_id, "info", "merge",
         "已删除网盘临时子目录：%s" % name)
    return True


def _delete_source_cloud_roots(run: dict, run_id: int, task_id: int):
    """不同网盘的副音轨临时目录（小布音轨中转/主任务名）用完即删。"""
    raw = _load_json((run or {}).get("merge_sources_json"), []) or []
    if not isinstance(raw, list):
        return
    seen = set()
    for s in raw:
        if not isinstance(s, dict) or not s.get("cloud_root_is_temp"):
            continue
        drive = str(s.get("drive") or "")
        root_id = str(s.get("cloud_root_id") or "")
        parent_id = str(s.get("cloud_root_parent_id") or "0")
        if not drive or not root_id or (drive, root_id) in seen:
            continue
        seen.add((drive, root_id))
        try:
            a = get_adapter(drive)
            a.ensure_auth()
            a.delete([root_id], parent_id or "0")
            _log(run_id, task_id, "info", "merge",
                 "已删除副音轨临时目录：小布音轨中转/%s（%s）"
                 % (s.get("cloud_root_name") or root_id, drive))
        except Exception as e:
            _log(run_id, task_id, "warn", "merge",
                 "删除副音轨临时目录失败（%s）：%s" % (drive, e))


def _delete_merge_sources(task: dict, run: dict, run_id: int,
                          task_id: int):
    """合并成功后清理中转：本地 main_<ID>（含 sub_*）与网盘 main_<ID>。"""
    try:
        root = _merge_temp_root(task)
        main_dir = os.path.join(root, "main_%s" % int(task_id))
    except Exception:
        main_dir = ""
    if main_dir:
        _cleanup_local_temp(task, [main_dir], run_id, task_id)
    try:
        a_main = get_adapter(task.get("drive") or "")
        a_main.ensure_auth()
    except Exception as e:
        _log(run_id, task_id, "error", "merge",
             "连接主任务网盘失败，跳过网盘中转目录删除：%s" % e)
        return
    if run is not None:
        _delete_cloud_temp_folder(a_main, task, run, run_id, task_id)
        _delete_source_cloud_roots(run, run_id, task_id)


def _local_finished_video(local_dir: str, stem: str) -> dict:
    """按下载跳过规则在最终目录找成品：主干相同、非空、无 .aria2/.qdl.json。"""
    try:
        with os.scandir(local_dir) as it:
            for ent in it:
                try:
                    if not ent.is_file(follow_symlinks=False):
                        continue
                    if not _is_video_name(ent.name):
                        continue
                    if os.path.splitext(ent.name)[0] != stem:
                        continue
                    if ent.stat().st_size <= 0:
                        continue
                    if _is_partial(ent.path):
                        continue
                    return {"name": ent.name, "path": ent.path}
                except OSError:
                    continue
    except OSError:
        pass
    return {}


def _pair_merge_worker(run_id: int, task_id: int, watch_id, sub_ids):
    from . import merge
    mt_ids = []
    try:
        task = db.get_transfer_task(task_id)
        run = db.get_transfer_run(run_id)
        if not task or not run:
            return
        if _wait_if_paused(run_id):
            raise _MergeStop()
        main_files = _manifest_with_local(run, task)
        if not main_files:
            raise _MergeSkip("主任务没有落盘文件")
        main_names = [f["name"] for f in main_files]
        if len(set(main_names)) != len(main_names):
            raise _MergeSkip("主任务存在重名文件，无法逐集配对")

        subs = _load_json(run.get("merge_sources_json"), []) or []
        if not isinstance(subs, list):
            subs = []
        clean_subs = []
        for s in subs:
            if not isinstance(s, dict):
                continue
            files = []
            for f in s.get("files") or []:
                if not isinstance(f, dict):
                    continue
                name = str(f.get("name") or "")
                lp = str(f.get("local_path") or "")
                if not name or not lp:
                    continue
                files.append({"name": name, "local_path": lp,
                              "id": str(f.get("id") or ""),
                              "size": int(f.get("size") or 0),
                              "parent_id": str(f.get("parent_id") or "0")})
            clean_subs.append({"label": str(s.get("label") or "副音轨"),
                               "share_url": str(s.get("share_url") or ""),
                               "files": files})
        subs = clean_subs

        keep_local = bool(int(task.get("download_local", 1) or 0))
        try:
            if keep_local:
                out_dir = local_target_path(task)
            else:
                # 不落本地：成品先放到中转目录的 _merged，上传后随中转目录一起删
                out_dir = os.path.join(_merge_download_dir(task), "_merged")
        except Exception as e:
            raise _MergeSkip("无法确定成品输出目录：%s" % e)
        if not tasks.path_allowed(out_dir):
            raise _MergeSkip("成品输出目录不在授权目录内")
        os.makedirs(out_dir, exist_ok=True)

        # 合并前：最终本地目录里已有的成品，按下载跳过规则逐集跳过
        existing = {}
        need_names = list(main_names)
        if keep_local:
            need_names = []
            for name in main_names:
                hit = _local_finished_video(
                    out_dir, os.path.splitext(name)[0])
                if hit:
                    existing[name] = hit
                else:
                    need_names.append(name)
        if existing:
            _log(run_id, task_id, "info", "merge",
                 "最终目录已有成品 %d 个，跳过这些集的合并：%s"
                 % (len(existing),
                    "、".join(sorted(existing.keys())[:5])
                    + ("…" if len(existing) > 5 else "")))

        if not subs and need_names:
            raise _MergeSkip("没有可用的副音轨素材")

        need_set = set(need_names)
        for s in subs:
            names = [f["name"] for f in s["files"]]
            name_set = set(names)
            miss = sorted(need_set - name_set)
            extra = sorted(name_set - set(main_names))
            if miss or extra:
                detail = []
                if miss:
                    detail.append("缺 " + "、".join(miss[:3]))
                if extra:
                    detail.append("多 " + "、".join(extra[:3]))
                raise _MergeSkip(
                    "%s 文件集合不一致（%s）" % (
                        s.get("label") or "副音轨",
                        "；".join(detail) or "数量不同"))

        groups = []
        for name in need_names:
            mf = next(f for f in main_files if f["name"] == name)
            sf = [next((f for f in s["files"] if f["name"] == name), None)
                  for s in subs]
            if any(x is None for x in sf):
                raise _MergeSkip("副任务缺少文件：%s" % name)
            entries = [mf] + sf
            paths = [str(f.get("local_path") or "") for f in entries]
            if any(not p or not os.path.isfile(p) for p in paths):
                raise _MergeSkip("落盘文件不存在：%s" % name)
            groups.append((name, paths, entries))

        prepared = []
        for name, paths, entries in groups:
            if _wait_if_paused(run_id):
                raise _MergeStop()
            try:
                norm = merge.normalize_files(paths)
            except ValueError as e:
                raise _MergeSkip("读取文件信息失败：%s（%s）" % (e, name))
            durs = [float(x.get("duration") or 0) for x in norm]
            if durs and (max(durs) - min(durs)) > 1.0:
                raise _MergeSkip(
                    "文件时长相差超过 1 秒：%s（%s）" % (
                        name, "、".join("%.0f秒" % d for d in durs)))
            if not norm[0].get("video"):
                raise _MergeSkip("主画面没有视频流：%s" % name)
            tracks = _build_merge_tracks(norm)
            if not tracks:
                raise _MergeSkip("没有可用音轨：%s" % name)
            stem = os.path.splitext(name)[0]
            out_path = os.path.join(out_dir, stem + ".mkv")
            src = {os.path.abspath(p) for p in paths}
            if os.path.abspath(out_path) in src:
                raise _MergeSkip("输出文件与源文件同名：%s" % out_path)
            prepared.append((norm, tracks, out_path, name))

        if prepared:
            for norm, tracks, out_path, name in prepared:
                t = merge.create_internal_task(norm, tracks, out_path, run_id)
                mt_ids.append(int(t["id"]))
                merge.start_task(int(t["id"]))
            _log(run_id, task_id, "info", "merge",
                 "已创建 %d 条合并任务（串行执行）" % len(mt_ids))

            while True:
                if _is_cancelled(run_id):
                    raise _MergeStop()
                states = [merge.get_task(x) for x in mt_ids]
                active = [s for s in states
                          if s and s.get("status") in ("queued", "running")]
                if int(run_id) in _pause_runs:
                    for s in active:
                        try:
                            merge.pause_task(int(s["id"]))
                        except Exception:
                            pass
                    if _wait_if_paused(run_id):
                        raise _MergeStop()
                    for s in [merge.get_task(x) for x in mt_ids]:
                        if s and s.get("status") == "paused":
                            try:
                                merge.start_task(int(s["id"]))
                            except Exception:
                                pass
                    continue
                if all(s and s.get("status") == "done" for s in states):
                    break
                bad = [s for s in states
                       if s and s.get("status") in ("failed", "cancelled")]
                if bad:
                    b = bad[0]
                    raise ValueError("合并任务失败：%s" % (
                        b.get("message") or b.get("stage") or b.get("status")))
                time.sleep(2)
        else:
            _log(run_id, task_id, "info", "merge",
                 "没有需要合并的集，跳过合并任务")

        if _wait_if_paused(run_id):
            raise _MergeStop()
        drive = str(task.get("drive") or "")
        parent = str(run.get("merge_cloud_target_id") or "")
        if not parent:
            parent = next((str(f.get("parent_id") or "") for f in main_files
                           if str(f.get("parent_id") or "")), "")
        if not parent:
            raise ValueError("主任务缺少网盘最终目录，无法回传")
        a = get_adapter(drive)
        a.ensure_auth()
        uploaded = []
        # 增量模式：最终目录已有的成品补传到网盘；全新模式不回传
        incremental = (str(task.get("save_mode") or "full")
                       == "incremental")
        if existing:
            if incremental:
                # 网盘与本地对比：只按文件名主干（不看后缀、不看大小）
                cloud_stems = set()
                try:
                    for _x in (a.list_dir(parent) or []):
                        _n = str(_x.get("name") or "")
                        if _n and _is_video_name(_n):
                            cloud_stems.add(os.path.splitext(_n)[0])
                except Exception as e:
                    _log(run_id, task_id, "warn", "merge",
                         "读取网盘最终目录失败，按全部补传：%s" % e)
                for _name in sorted(existing):
                    if _wait_if_paused(run_id):
                        raise _MergeStop()
                    hit = existing[_name]
                    _stem = os.path.splitext(_name)[0]
                    if _stem in cloud_stems:
                        _log(run_id, task_id, "info", "merge",
                             "网盘已有同名成品，跳过补传：%s" % hit["name"])
                        continue
                    try:
                        fid = a.upload(hit["path"], parent)
                        size = os.path.getsize(hit["path"])
                        uploaded.append({"id": str(fid),
                                         "name": hit["name"],
                                         "size": size})
                        _log(run_id, task_id, "info", "merge",
                             "增量补传已有成品：%s（%s）"
                             % (hit["name"], _fmt_size(size)))
                    except Exception as e:
                        _log(run_id, task_id, "warn", "merge",
                             "增量补传失败：%s（%s）" % (hit["name"], e))
            else:
                _log(run_id, task_id, "info", "merge",
                     "当前为「全新」模式，最终目录已有成品不回传")
        for norm, tracks, out_path, name in prepared:
            if _wait_if_paused(run_id):
                raise _MergeStop()
            fid = a.upload(out_path, parent)
            size = os.path.getsize(out_path)
            uploaded.append({"id": str(fid),
                             "name": os.path.basename(out_path),
                             "size": size})
            _log(run_id, task_id, "info", "merge",
                 "已回传网盘：%s（%s）" % (
                     os.path.basename(out_path), _fmt_size(size)))
        if _wait_if_paused(run_id):
            raise _MergeStop()

        cross_status, cross_error = "", ""
        if int(task.get("other_enabled") or 0) and uploaded:
            ct = _start_cross_transfer(
                task, run_id, a, parent, uploaded, "series",
                should_cancel=(lambda: _wait_if_paused(run_id)),
                local_dir=out_dir)
            if ct is not None:
                ct.join()
            cross_status, cross_error = _cross_result(run_id, "series")
        if _is_cancelled(run_id):
            raise _MergeStop()

        if keep_local:
            media_status, media_error = _refresh_media(
                run_id, task_id, task.get("media_library_guid"),
                task.get("media_library_name"), out_dir, kind="series",
                tmdb_id=int(task.get("scrape_tmdb_id") or 0),
                title=str(task.get("scrape_tmdb_title")
                          or task.get("name") or ""))
        else:
            # 不落本地：没有可刷新的本地文件，直接跳过媒体库刷新
            media_status, media_error = "", ""
            if str(task.get("media_library_guid") or "").strip():
                _log(run_id, task_id, "info", "media",
                     "未勾选「下载到本地硬盘」，跳过媒体库刷新")

        err, kind = None, None
        if cross_status == "failed":
            err = cross_error or "跨盘转存失败"
            kind = "cross_transfer"
        elif media_error:
            err = "媒体库刷新失败：%s" % media_error
        # 删中转放最后：合并、回传、跨盘成功就删；媒体库刷新失败不阻止清理
        if not kind:
            if _wait_if_paused(run_id):
                raise _MergeStop()
            _delete_merge_sources(task, run, run_id, task_id)
        db.finish_transfer_run(
            run_id, "failed" if kind else "done",
            downloaded=int(run.get("downloaded") or 0),
            media_status=media_status, media_error=media_error,
            cross_status=cross_status, cross_error=cross_error,
            merge_status=_MERGE_STATUS_DONE, error=err, error_kind=kind)
        db.update_transfer_task(task_id, status="idle",
                                last_finish_at=time.time(),
                                last_error=err, last_error_kind=kind)
        _log(run_id, task_id, "info" if not kind else "error", "merge",
             "音轨合并完成：新合并 %d 个，回传/补传 %d 个%s" % (
                 len(prepared), len(uploaded),
                 ("；" + err) if err else ""))
        try:
            db.delete_transfer_watch(watch_id)
        except Exception:
            pass
        _peak_clear(watch_id)
        _pause_runs.discard(int(run_id))
        _finish_queue_task(task_id)
    except _MergeSkip as e:
        for x in mt_ids:
            try:
                merge.cancel_task(x)
            except Exception:
                pass
        _merge_skip(run_id, task_id, db.get_transfer_task(task_id) or {},
                    str(e))
    except _MergeStop:
        _merge_stopped(run_id, task_id, watch_id)
    except Exception as e:
        for x in mt_ids:
            try:
                merge.cancel_task(x)
            except Exception:
                pass
        _merge_fail(run_id, task_id, watch_id,
                    "%s: %s" % (type(e).__name__, e))
    finally:
        for x in mt_ids:
            try:
                merge.delete_task(x)
            except Exception:
                pass
        with _merge_threads_lock:
            _merge_threads.discard(int(run_id))


def _finalize_recovered_cross_run(rid: int, tid: int, task=None):
    """恢复/无 watch 的跨盘运行在跨盘线程结束后补做收尾，避免任务卡在运行中。"""
    try:
        run = db.get_transfer_run(rid) or {}
        if (run.get("status") or "") not in ("running", "downloading"):
            return
        cs = str(run.get("cross_status") or "")
        if cs == "running" or cs == "":
            return
        task = task or db.get_transfer_task(tid) or {}
        cross_failed = (cs == "failed")
        err = str(run.get("cross_error") or "") if cross_failed else ""
        downloaded = int(run.get("downloaded") or 0)
        media_status, media_error = _final_media_refresh(task, rid, tid)
        if cross_failed:
            err = err or "跨盘转存失败"
            db.finish_transfer_run(
                rid, "failed", downloaded=downloaded, error=err,
                error_kind="cross_transfer",
                media_status=media_status, media_error=media_error)
            db.update_transfer_task(
                tid, status="idle", last_finish_at=time.time(),
                last_error=err, last_error_kind="cross_transfer")
            _log(rid, tid, "error", "done", f"任务结束：{err}")
        else:
            db.finish_transfer_run(
                rid, "done", downloaded=downloaded, error=None,
                error_kind=None, media_status=media_status,
                media_error=media_error)
            db.update_transfer_task(
                tid, status="idle", last_finish_at=time.time(),
                last_error=None, last_error_kind=None)
            _log(rid, tid, "info", "done",
                 f"任务完成，共下载 {downloaded} 个文件")
        _finish_queue_task(tid)
    except Exception:
        traceback.print_exc()


def _recover_cross_runs():
    """应用重启：继续上次未完成的跨盘转存（已上传的按增量跳过）。"""
    try:
        runs = db.list_transfer_runs(None, 200)
    except Exception:
        return
    for run in runs:
        _run_active = str(run.get("status") or "") in ("running", "downloading")
        _cs = str(run.get("cross_status") or "")
        active = (_run_active and _cs == "running")
        # 历史版本重启时会把跨盘标成这个失败；新版本可据此恢复续传一次
        interrupted = (str(run.get("status") or "") == "failed"
                       and str(run.get("error_kind") or "") == "cross_transfer"
                       and str(run.get("cross_error") or "")
                       == "服务重启，跨盘转存中断")
        if not active and not interrupted:
            # 跨盘实际已结束但 run 仍卡在 running/downloading（重启时
            # 主线程/ watch 不在，没人收尾）：这里补收尾。
            if _run_active and _cs in ("done", "failed"):
                try:
                    has_watch = any(
                        int(w.get("run_id") or 0) == int(run["id"])
                        for w in db.list_waiting_transfer_watches())
                except Exception:
                    has_watch = False
                if not has_watch:
                    _finalize_recovered_cross_run(
                        int(run["id"]), int(run["task_id"]))
            continue
        rid = int(run["id"])
        tid = int(run["task_id"])
        task = db.get_transfer_task(tid)
        if not task or not int(task.get("other_enabled") or 0):
            try:
                db.update_transfer_run(rid, cross_status="done", cross_error=None)
            except Exception:
                pass
            continue
        try:
            if interrupted:
                # 恢复历史被重启打断的失败运行：切回进行中并重建 watch
                db.update_transfer_run(
                    rid, status="downloading", finished_at=None,
                    error=None, error_kind=None,
                    cross_status="running", cross_error=None)
                db.update_transfer_task(
                    tid, status="downloading",
                    last_error=None, last_error_kind=None)
                dl_ids = _load_json(run.get("download_tasks"), [])
                has_watch = any(int(w.get("run_id") or 0) == rid
                                for w in db.list_waiting_transfer_watches())
                if not has_watch:
                    lt = ""
                    try:
                        lt = (_scrape_local_root(task)
                              if int(task.get("scrape_enabled") or 0)
                              else local_target_path(task))
                    except Exception:
                        lt = ""
                    db.create_transfer_watch(
                        tid, rid, dl_ids, lt,
                        task.get("media_library_guid") or "",
                        task.get("media_library_name") or "")
                _log(rid, tid, "warn", "cross",
                     "应用重启导致跨盘转存中断，自动恢复继续上传…")
            files = _load_json(run.get("files_json"), [])
            name_map = _load_json(run.get("name_map"), [])
            rel_by_id, rel_by_name = {}, {}
            for row in name_map or []:
                if not isinstance(row, dict):
                    continue
                rel = str(row.get("rel_dir") or "").strip().strip("/")
                if not rel:
                    continue
                if row.get("id"):
                    rel_by_id[str(row["id"])] = rel
                for k in ("final", "name", "mapped", "task", "orig"):
                    if row.get(k):
                        rel_by_name[str(row[k])] = rel
            renamed = []
            for x in files or []:
                if not isinstance(x, dict):
                    continue
                name = str(x.get("name") or "")
                fid = str(x.get("id") or "")
                if not name or not fid:
                    continue
                rel = rel_by_id.get(fid) or rel_by_name.get(name) or ""
                renamed.append({"id": fid, "name": name,
                                "size": int(x.get("size") or 0),
                                "rel_dir": rel})
            if not renamed:
                db.update_transfer_run(
                    rid, cross_status="failed",
                    cross_error="应用重启且缺少跨盘落盘清单，请重新运行")
                continue
            tcopy = dict(task)
            # 恢复续传时不清空已有目标目录，已上传文件按同名同大小跳过
            tcopy["other_save_mode"] = "incremental"
            a = get_adapter(task["drive"])
            a.ensure_auth()
            local_dir = ""
            if int(task.get("download_local", 1) or 0):
                try:
                    local_dir = (_scrape_local_root(task)
                                 if int(task.get("scrape_enabled") or 0)
                                 else local_target_path(task))
                except Exception:
                    local_dir = ""
            dest_dirs = {}
            for x in renamed:
                rel = x.get("rel_dir") or ""
                if rel:
                    dest_dirs[str(x["name"])] = rel
                    dest_dirs[str(x["id"])] = rel
            src_dir = "0"
            for x in files or []:
                if isinstance(x, dict) and x.get("parent_id"):
                    src_dir = str(x.get("parent_id"))
                    break
            _task_paused = (str(task.get("status") or "") == "paused")
            if _task_paused:
                # 重启时任务处于暂停中：恢复线程先挂起，等用户点「开始」继续
                _pause_runs.add(int(rid))
                _log(rid, tid, "info", "cross",
                     "应用重启，跨盘转存保持暂停（点「开始」从断点继续）")
            else:
                _log(rid, tid, "info", "cross",
                     "应用重启，继续未完成的跨盘转存（已上传文件自动跳过）…")
            try:
                has_watch = any(
                    int(w.get("run_id") or 0) == int(rid)
                    for w in db.list_waiting_transfer_watches())
            except Exception:
                has_watch = False
            _cthread = _start_cross_transfer(
                tcopy, rid, a, src_dir, renamed, "series",
                should_cancel=(lambda _rid=rid: _wait_if_paused(_rid)),
                local_dir=local_dir, dest_dirs=dest_dirs)
            if _cthread is not None and not has_watch:
                def _monitor_close(_rid=rid, _tid=tid,
                                   _task=dict(task), _th=_cthread):
                    try:
                        _th.join()
                    except Exception:
                        pass
                    _finalize_recovered_cross_run(_rid, _tid, _task)
                threading.Thread(target=_monitor_close, daemon=True,
                                 name=f"cross-finish-{rid}").start()
        except Exception as e:
            traceback.print_exc()
            try:
                db.update_transfer_run(
                    rid, cross_status="failed",
                    cross_error="应用重启恢复跨盘转存失败：%s" % e)
            except Exception:
                pass


def _recover_merge_runs():
    """应用重启：合并中的任务没有线程可续跑，转失败并保留源文件。"""
    from . import merge
    for run in db.list_merge_recovery_runs():
        rid = int(run["id"])
        tid = int(run["task_id"])
        try:
            merge.cancel_transfer_run(rid)
            db.revert_merge_subs(rid)
            msg = "应用重启，合并中断；源文件已保留，请重新运行"
            db.update_transfer_run(rid, merge_status=_MERGE_STATUS_FAILED,
                                   merge_error=msg)
            db.finish_transfer_run(rid, "failed", error=msg,
                                   error_kind="merge_interrupted")
            db.update_transfer_task(tid, status="idle",
                                    last_finish_at=time.time(),
                                    last_error=msg,
                                    last_error_kind="merge_interrupted")
            _delete_watch_for_run(rid)
            _log(rid, tid, "error", "merge", msg)
        except Exception:
            traceback.print_exc()


def _watch_loop():
    last_orphan_sweep = 0.0
    while not _stop.is_set():
        try:
            now = time.time()
            if now - last_orphan_sweep >= 60:
                last_orphan_sweep = now
                try:
                    # 周期兜底：只清 5 分钟前创建且无归属的隐藏记录，避开
                    # 入队后、run.download_tasks 落库前的极短窗口
                    db.cleanup_orphan_hidden_downloads(min_age_sec=300)
                except Exception:
                    traceback.print_exc()
            for w in db.list_waiting_transfer_watches():
                try:
                    _check_watch(w)
                except Exception:
                    traceback.print_exc()
        except Exception:
            traceback.print_exc()
        _stop.wait(5)


def _fmt_speed(bps) -> str:
    try:
        v = float(bps or 0)
    except Exception:
        v = 0
    if v <= 0:
        return "0 B/s"
    for unit in ("B", "KB", "MB", "GB"):
        if v < 1024 or unit == "GB":
            return f"{v:.1f} {unit}/s" if unit != "B" else f"{int(v)} B/s"
        v /= 1024


def _fmt_size(n) -> str:
    try:
        v = float(n or 0)
    except Exception:
        v = 0
    if v <= 0:
        return "0 B"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if v < 1024 or unit == "TB":
            return f"{int(v)} B" if unit == "B" else f"{v:.1f} {unit}"
        v /= 1024
    return "0 B/s"


def _dl_progress_text(ids, done_n) -> str:
    try:
        items = db.download_progress_detail(ids, limit=20)
    except Exception:
        items = []
    active = [x for x in items
              if (x.get("status") or "") in ("running", "queueing", "pending")]
    if not active:
        return f"下载进度：{done_n} 个文件已完成"
    x = active[0]
    size = int(x.get("size") or 0)
    got = int(x.get("downloaded") or 0)
    pct = (got * 100.0 / size) if size else 0
    sp = _fmt_speed(x.get("speed"))
    more = f"（另有 {len(active) - 1} 个排队）" if len(active) > 1 else ""
    return (f"下载中：{x.get('name')}  {sp}  {pct:.1f}%"
            f"  · 已完成 {done_n} 个{more}")


def _check_watch(w: dict):
    run = db.get_transfer_run(w["run_id"])
    task = db.get_transfer_task(w["task_id"])
    if not run or not task:
        _peak_clear(w["id"])
        _watch_progress.pop(w["id"], None)
        _pause_runs.discard(int(w["run_id"]))
        db.delete_transfer_watch(w["id"])
        try:
            if run:
                db.cleanup_hidden_downloads_for_run(w["run_id"], "series")
            else:
                db.delete_hidden_download_tasks(
                    _load_json(w.get("download_tasks"), []))
        except Exception:
            pass
        return
    if run.get("status") not in ("downloading", "running"):
        _peak_clear(w["id"])
        _watch_progress.pop(w["id"], None)
        _pause_runs.discard(int(w["run_id"]))
        db.delete_transfer_watch(w["id"])
        try:
            db.cleanup_hidden_downloads_for_run(w["run_id"], "series")
        except Exception:
            pass
        return
    ids = _load_json(w.get("download_tasks"), [])
    st = db.download_tasks_finished(ids)
    done_n = sum((x.get("done_n") or (1 if x.get("done") else 0))
                 for x in st.get("items") or [])
    if not st.get("finished"):
        if w.get("status") != "running":
            db.update_transfer_watch(w["id"], status="running")
        db.update_transfer_run(w["run_id"], downloaded=done_n)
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
    db.update_transfer_run(w["run_id"], downloaded=done_n)

    # 暂停中先不做后续跨盘/刮削/媒体库，等「开始」后再继续
    if int(w["run_id"]) in _pause_runs:
        return

    # 音轨合并：副任务提交、主任务等待/配对
    if _merge_is_on(task):
        _failed_n = 0
        for _it in (st.get("items") or []):
            if _it.get("status") == "failed":
                _failed_n += max(1, int(_it.get("failed_n") or 0))
            else:
                _failed_n += int(_it.get("failed_n") or 0)
        if ids and (done_n <= 0 or _failed_n > 0):
            _err = ("全部下载失败" if done_n <= 0
                    else f"{_failed_n} 个文件下载失败")
            db.update_transfer_run(w["run_id"], merge_status=_MERGE_STATUS_FAILED,
                                   merge_error=_err)
            db.revert_merge_subs(w["run_id"])
            db.finish_transfer_run(w["run_id"], "failed", downloaded=done_n,
                                   error=_err, error_kind="download")
            db.update_transfer_task(w["task_id"], status="idle",
                                    last_finish_at=time.time(),
                                    last_error=_err, last_error_kind="download")
            _log(w["run_id"], w["task_id"], "error", "done",
                 f"任务结束：{_err}")
            db.delete_transfer_watch(w["id"])
            _peak_clear(w["id"])
            _pause_runs.discard(int(w["run_id"]))
            _finish_queue_task(w["task_id"])
            return
        if str(task.get("merge_role") or "") == "sub":
            _handle_sub_merge(w, run, task)
            return
        if _handle_main_merge(w, run, task):
            return
        # 跳过合并：继续按原流程收尾（跨盘/媒体库）
        run = db.get_transfer_run(w["run_id"]) or run

    cross_status = str(run.get("cross_status") or "")
    if cross_status == "running":
        if w.get("status") != "running":
            db.update_transfer_watch(w["id"], status="running")
            _log(w["run_id"], w["task_id"], "info", "cross",
                 "下载已完成，等待跨盘转存结束…")
        return
    cross_failed = (cross_status == "failed")
    cross_error = str(run.get("cross_error") or "")

    media_status, media_error = _final_media_refresh(
        task, w["run_id"], w["task_id"])

    failed_n = 0
    for _it in (st.get("items") or []):
        if _it.get("status") == "failed":
            failed_n += max(1, int(_it.get("failed_n") or 0))
        else:
            failed_n += int(_it.get("failed_n") or 0)

    if done_n <= 0:
        err = "全部下载失败"
        if cross_failed and cross_error:
            err += f"；{cross_error}"
        db.finish_transfer_run(w["run_id"], "failed", downloaded=0,
                               error=err, error_kind="download",
                               media_status=media_status,
                               media_error=media_error)
        db.update_transfer_task(w["task_id"], status="idle",
                                last_finish_at=time.time(),
                                last_error=err,
                                last_error_kind="download")
        _log(w["run_id"], w["task_id"], "error", "done", f"任务结束：{err}")
    elif failed_n > 0 and not cross_failed:
        err = f"{failed_n} 个文件下载失败"
        db.finish_transfer_run(w["run_id"], "failed", downloaded=done_n,
                               error=err, error_kind="download",
                               media_status=media_status,
                               media_error=media_error)
        db.update_transfer_task(w["task_id"], status="idle",
                                last_finish_at=time.time(),
                                last_error=err, last_error_kind="download")
        _log(w["run_id"], w["task_id"], "error", "done",
             f"任务结束：下载 {done_n} 个完成，{err}")
    elif cross_failed:
        err = cross_error or "跨盘转存失败"
        db.finish_transfer_run(w["run_id"], "failed", downloaded=done_n,
                               error=err, error_kind="cross_transfer",
                               media_status=media_status,
                               media_error=media_error)
        db.update_transfer_task(w["task_id"], status="idle",
                                last_finish_at=time.time(),
                                last_error=err,
                                last_error_kind="cross_transfer")
        _log(w["run_id"], w["task_id"], "error", "done",
             f"任务结束：下载 {done_n} 个完成，但{err}")
    else:
        try:
            _fresh_run = db.get_transfer_run(w["run_id"]) or {}
        except Exception:
            _fresh_run = {}
        _miss = max(0, int(_fresh_run.get("matched") or 0)
                    - int(_fresh_run.get("saved") or 0))
        _err = (f"有 {_miss} 个文件未在云端找到" if _miss else
                (f"媒体库刷新失败：{media_error}" if media_error else None))
        db.finish_transfer_run(w["run_id"], "done", downloaded=done_n,
                               error=_err,
                               error_kind=("locate" if _miss else None),
                               media_status=media_status,
                               media_error=media_error)
        db.update_transfer_task(w["task_id"], status="idle",
                                last_finish_at=time.time(),
                                last_error=_err,
                                last_error_kind=("locate" if _miss else None))
        _log(w["run_id"], w["task_id"], "info", "done",
             f"任务完成，共下载 {done_n} 个文件"
             + (f"；{_err}" if _err else ""))
    db.update_transfer_watch(w["id"], status="done", error=media_error)
    db.delete_transfer_watch(w["id"])
    _peak_clear(w["id"])
    _pause_runs.discard(int(w["run_id"]))
    try:
        from . import queues
        queues.on_task_done("series", w["task_id"])
    except Exception:
        pass


# ---------- 预览 / 校验 ----------
def _ext_of(name: str) -> str:
    _base, dot, ext = str(name or "").rpartition(".")
    return ext if dot and ext else ""


def _validate_movie_files(raw) -> list:
    """校验电影任务勾选的文件清单，返回规范化列表。

    规则：至少一个文件；重命名只改主名，扩展名自动保留；
    重命名后的完整文件名（含扩展名）不允许重复。
    """
    if isinstance(raw, str):
        try:
            files = json.loads(raw or "[]")
        except Exception:
            raise ValueError("文件清单格式错误")
    else:
        files = raw or []
    if not isinstance(files, list) or not files:
        raise ValueError("请先解析链接并勾选要保存的文件")
    out, seen = [], set()
    for it in files:
        if not isinstance(it, dict):
            continue
        fid = str(it.get("id") or "").strip()
        name = str(it.get("name") or "").strip()
        if not fid or not name:
            continue
        new_name = str(it.get("new_name") or "").strip()
        ext = _ext_of(name)
        if ext and new_name.lower().endswith("." + ext.lower()):
            new_name = new_name[:-(len(ext) + 1)].strip()
        if not new_name:
            new_name = name.rpartition(".")[0] or name
        if "/" in new_name or "\\" in new_name:
            raise ValueError("重命名不能包含斜杠：%s" % (new_name or name))
        full = new_name + (("." + ext) if ext else "")
        tid = int(it.get("tmdb_id") or 0)
        # 不同电影会落到不同文件夹，允许同名；同一部电影（同 TMDB ID / 同文件夹）内不允许重名
        group_key = ("tmdb", tid) if tid > 0 else ("name", new_name.strip().lower())
        dup_key = (group_key, full)
        if dup_key in seen:
            raise ValueError("同一部电影内文件名重复：%s，请修改后保存" % full)
        seen.add(dup_key)
        out.append({
            "id": fid,
            "name": name,
            "new_name": new_name,
            "full_name": full,
            "size": int(it.get("size") or 0),
            "path": str(it.get("path") or ""),
            # 电影按文件单独刮削：每部电影自己的 TMDB 条目
            "tmdb_id": tid,
            "tmdb_title": str(it.get("tmdb_title") or ""),
            "tmdb_year": str(it.get("tmdb_year") or ""),
            "tmdb_poster": str(it.get("tmdb_poster") or ""),
            "scrape_meta_id": int(it.get("scrape_meta_id") or 0),
        })
    if not out:
        raise ValueError("请先解析链接并勾选要保存的文件")
    return out

def _as_str_map(value) -> dict:
    """把 dict / JSON 字符串统一成 {str: str}。"""
    if isinstance(value, dict):
        return {str(k): str(v).strip() for k, v in value.items()
                if str(k).strip() and str(v).strip()}
    if isinstance(value, str):
        try:
            d = json.loads(value)
            if isinstance(d, dict):
                return {str(k): str(v).strip() for k, v in d.items()
                        if str(k).strip() and str(v).strip()}
        except Exception:
            pass
    return {}


def _as_str_list(value) -> list:
    """把 list / JSON 字符串 / 逗号分隔字符串统一成字符串列表。"""
    if value is None:
        return []
    if isinstance(value, str):
        s = value.strip()
        if not s:
            return []
        try:
            value = json.loads(s)
        except Exception:
            value = [x.strip() for x in s.split(",") if x.strip()]
    if not isinstance(value, list):
        return []
    return [str(x) for x in value if str(x).strip()]


def _preview_job_cleanup():
    now = time.time()
    with _PREVIEW_JOBS_LOCK:
        dead = [k for k, v in _PREVIEW_JOBS.items()
                if now - float(v.get("created_at") or 0) > _PREVIEW_JOB_TTL]
        for k in dead:
            _PREVIEW_JOBS.pop(k, None)


def _preview_job_progress(job: dict, p: dict):
    job["stage"] = p.get("stage") or job.get("stage")
    job["done"] = int(p.get("done") or 0)
    job["total"] = int(p.get("total") or 0)
    job["message"] = p.get("message") or job.get("message")


def preview_job_start(payload: dict) -> str:
    """后台跑一次预览，返回 job_id；前端通过 SSE/轮询读进度。"""
    _preview_job_cleanup()
    jid = uuid.uuid4().hex
    job = {"id": jid, "state": "running", "stage": "auth", "done": 0,
           "total": 0, "message": "正在准备预览…", "result": None,
           "error": None, "finished": False, "created_at": time.time()}
    with _PREVIEW_JOBS_LOCK:
        _PREVIEW_JOBS[jid] = job

    def _run():
        try:
            res = preview(payload,
                          progress=lambda p: _preview_job_progress(job, p))
            job["result"] = res
            job["state"] = "done"
            job["stage"] = "done"
            job["message"] = "预览完成"
        except Exception as e:
            traceback.print_exc()
            job["state"] = "error"
            job["error"] = str(e)
            job["message"] = "预览失败：%s" % e
        job["finished"] = True

    threading.Thread(target=_run, daemon=True,
                     name="preview-%s" % jid).start()
    return jid


def preview_job_status(jid: str):
    with _PREVIEW_JOBS_LOCK:
        job = _PREVIEW_JOBS.get(jid)
        if not job:
            return None
        return {"id": jid, "state": job.get("state"),
                "stage": job.get("stage"), "done": int(job.get("done") or 0),
                "total": int(job.get("total") or 0),
                "message": job.get("message") or "",
                "error": job.get("error"),
                "finished": bool(job.get("finished"))}


def preview_job_result(jid: str):
    with _PREVIEW_JOBS_LOCK:
        job = _PREVIEW_JOBS.get(jid)
        if not job:
            raise ValueError("预览任务不存在或已过期")
        if not job.get("finished"):
            raise ValueError("预览还没完成")
        if job.get("error"):
            raise ValueError(job["error"])
        return job.get("result") or {}


def validate_draft(payload: dict, require_targets: bool = True,
                   task_id: int = 0) -> dict:
    raw_type = str(payload.get("task_type") or "").lower()
    task_type = ("variety" if raw_type == "variety"
                 else ("movie" if raw_type == "movie" else "series"))
    if task_type == "movie":
        raise ValueError("电影任务请使用电影任务接口（/api/movie-tasks）")
    movie_files = []
    if task_type == "movie":
        movie_files = _validate_movie_files(payload.get("movie_files"))
    drive = (payload.get("drive") or "").strip()
    if not drive:
        raise ValueError("请选择网盘")
    get_adapter(drive)
    name = (payload.get("name") or "").strip()
    if require_targets and not name:
        raise ValueError("任务名不能为空")
    if not name:
        name = "未命名任务"
    share_url = (payload.get("share_url") or "").strip()
    if not share_url:
        raise ValueError("分享链接不能为空")
    raw_tf = (payload.get("target_folder") or "").strip().strip("/")
    if require_targets and raw_tf and ("/" in raw_tf or "\\" in raw_tf):
        raise ValueError("目标文件夹名无效")
    if raw_tf in (".", ".."):
        raise ValueError("目标文件夹名无效")
    target_folder = clean_folder_name(raw_tf)
    if raw_tf and not target_folder:
        raise ValueError("目标文件夹名无效（不能只包含网盘不允许的字符）")
    lang_enabled = bool(payload.get("lang_folder_enabled"))
    lang_name = clean_folder_name(
        (payload.get("lang_folder_name") or "").strip().strip("/")) or "国语"
    if lang_enabled and (lang_name in (".", "..")
                         or "/" in lang_name or "\\" in lang_name):
        raise ValueError("语种文件夹名无效")
    season_enabled = bool(payload.get("season_folder_enabled"))
    season_name = clean_folder_name(
        (payload.get("season_folder_name") or "").strip().strip("/")) or "S01"
    if season_enabled and (season_name in (".", "..")
                           or "/" in season_name or "\\" in season_name):
        raise ValueError("季文件夹名无效")
    download_local = bool(payload.get("download_local", True))
    save_mode = str(payload.get("save_mode") or "full").strip().lower()
    if save_mode not in ("full", "incremental"):
        save_mode = "full"
    other_enabled = bool(payload.get("other_enabled"))
    other_cloud_drive = (payload.get("other_cloud_drive") or "").strip()
    other_cloud_parent_id = str(payload.get("other_cloud_parent_id") or "0")
    other_cloud_parent_path = (payload.get("other_cloud_parent_path") or "").strip()
    other_save_mode = str(payload.get("other_save_mode") or "full").strip().lower()
    if other_save_mode not in ("full", "incremental"):
        other_save_mode = "full"
    _merge_sub_preview = (bool(payload.get("merge_enabled"))
                          and str(payload.get("merge_role") or "").strip().lower()
                          == "sub")
    if require_targets and other_enabled and not _merge_sub_preview:
        if not other_cloud_drive:
            raise ValueError("请选择跨盘转存的目标网盘")
        if other_cloud_drive == drive:
            raise ValueError("跨盘转存不能选择当前任务网盘")
        if not other_cloud_parent_path:
            raise ValueError("请选择跨盘转存的目标目录")
    local_parent = (payload.get("local_parent") or "").strip()
    if require_targets and download_local:
        if not local_parent:
            raise ValueError("本地父目录未选择")
        # 目录是否存在/可写由目录选择器在“选择”时校验；保存只落库，不碰磁盘
        if not tasks.path_allowed(local_parent):
            raise ValueError("本地父目录不在允许的挂载点内")

    merge_enabled = False
    merge_role = ""
    merge_pair_task_id = 0
    merge_output_dir = ""
    merge_cloud_temp_parent_id = "0"
    merge_cloud_temp_parent_path = ""
    merge_upload_drive = ""
    merge_upload_parent_id = "0"
    merge_upload_parent_path = ""
    if payload.get("merge_enabled") and task_type == "series":
        merge_enabled = True
        if str(payload.get("merge_role") or "").strip().lower() == "sub":
            raise ValueError(
                "副音轨任务方式已下线，请在主任务的「音轨合并设置」里添加副音轨链接")
        merge_role = "main"
        merge_pair_task_id = 0
        merge_output_dir = ""
        merge_cloud_temp_parent_id = "0"
        merge_cloud_temp_parent_path = ""
        merge_upload_drive = ""
        merge_upload_parent_id = "0"
        merge_upload_parent_path = ""
    media_library_guid = (payload.get("media_library_guid") or "").strip()
    cloud_parent_id = str(payload.get("cloud_parent_id") or "0")
    filters = payload.get("filter") or {}
    if not isinstance(filters, dict) or task_type == "movie":
        filters = {}
    if filters.get("name_pattern"):
        re.compile(str(filters["name_pattern"]))
    rule = (payload.get("rename_rule") or "").strip()
    if rule and task_type in ("series", "variety"):
        re.compile(rule)
    ep = (payload.get("episode_regex") or "").strip()
    if ep and task_type in ("series", "variety"):
        re.compile(ep)
    mapping_text = (payload.get("mapping") or "").strip()
    if mapping_text and task_type in ("series", "variety"):
        parse_mapping(mapping_text)
    task_cron = (payload.get("cron") or "").strip()
    if task_cron:
        cron.validate(task_cron)
    return {
        "name": name,
        "drive": drive,
        "share_url": share_url,
        "share_code": (payload.get("share_code") or "").strip(),
        "source_folder_id": str(payload.get("source_folder_id") or "0"),
        "source_folder_name": (payload.get("source_folder_name") or "").strip(),
        "source_folder_path": (payload.get("source_folder_path") or "").strip(),
        "recursive": 1 if payload.get("recursive") else 0,
        "cloud_parent_id": cloud_parent_id,
        "cloud_parent_path": (payload.get("cloud_parent_path") or "").strip(),
        "cloud_target_id": str(payload.get("cloud_target_id") or ""),
        "local_parent": local_parent,
        "download_local": 1 if download_local else 0,
        "merge_enabled": 1 if merge_enabled else 0,
        "merge_role": merge_role,
        "merge_pair_task_id": merge_pair_task_id,
        "merge_output_dir": merge_output_dir,
        "merge_cloud_temp_parent_id": merge_cloud_temp_parent_id,
        "merge_cloud_temp_parent_path": merge_cloud_temp_parent_path,
        "merge_upload_drive": merge_upload_drive,
        "merge_upload_parent_id": merge_upload_parent_id,
        "merge_upload_parent_path": merge_upload_parent_path,
        "save_mode": save_mode,
        "other_enabled": 1 if other_enabled else 0,
        "other_cloud_drive": other_cloud_drive,
        "other_cloud_parent_id": other_cloud_parent_id,
        "other_cloud_parent_path": other_cloud_parent_path,
        "other_save_mode": other_save_mode,
        "other_instant_ok": _other_instant_ok(drive, other_enabled,
                                              other_cloud_drive),
        "cloud_join_target": 1 if payload.get("cloud_join_target", True) else 0,
        "local_join_target": 1 if payload.get("local_join_target", True) else 0,
        "lang_folder_enabled": 1 if lang_enabled else 0,
        "lang_folder_name": lang_name,
        "season_folder_enabled": 1 if season_enabled else 0,
        "season_folder_name": season_name,
        "target_folder": target_folder,
        "filter_json": json.dumps(filters, ensure_ascii=False),
        "rename_rule": rule,
        "rename_repl": payload.get("rename_repl") or "",
        "rename_full": 1 if payload.get("rename_full") else 0,
        "rename_mode": ("regex"
                        if str(payload.get("rename_mode") or "").lower() == "regex"
                        else "smart"),
        "episode_regex": ep,
        "mapping": mapping_text,
        "media_library_guid": media_library_guid,
        "media_library_name": (payload.get("media_library_name") or "").strip(),
        "cron": task_cron,
        "cron_enabled": 1 if payload.get("cron_enabled", True) else 0,
        "task_type": task_type,
        "movie_files": json.dumps(movie_files, ensure_ascii=False),
        "parsed_once": 1 if payload.get("parsed_once") else 0,
        "keep_langs": json.dumps(_as_str_list(payload.get("keep_langs")),
                                 ensure_ascii=False),
        "keep_ids": json.dumps(_as_str_list(payload.get("keep_ids")),
                               ensure_ascii=False),
        "force_include_ids": json.dumps(
            _as_str_list(payload.get("force_include_ids")), ensure_ascii=False),
        "force_exclude_ids": json.dumps(
            _as_str_list(payload.get("force_exclude_ids")), ensure_ascii=False),
        "rename_overrides": json.dumps(
            {str(k): _safe_name(v) for k, v in
             _as_str_map(payload.get("rename_overrides")).items()},
            ensure_ascii=False),
        "merge_versions": 0 if payload.get("merge_versions") is False else 1,
        "merge_pick": ("worst" if str(payload.get("merge_pick") or "").lower() == "worst"
                       else "best"),
        "unzip_enabled": 1 if payload.get("unzip_enabled") else 0,
        "unzip_password": (payload.get("unzip_password") or "").strip(),
        "enabled": 1 if payload.get("enabled", True) else 0,
        **task_scrape.validate(payload, task_type),
    }


def validate_merge_sources(raw) -> list:
    """校验并规范化主任务的副音轨来源列表（网盘链接 + 独立过滤/重命名）。"""
    if raw in (None, ""):
        return []
    if not isinstance(raw, list):
        raise ValueError("副音轨配置格式不正确")
    out = []
    for i, it in enumerate(raw):
        if not isinstance(it, dict):
            continue
        label = "第 %d 条副音轨" % (i + 1)
        url = str(it.get("share_url") or "").strip()
        if not url:
            raise ValueError(label + "：分享链接不能为空")
        drive = str(it.get("drive") or "").strip()
        if drive:
            try:
                get_adapter(drive)
            except KeyError:
                raise ValueError(label + "：所选网盘不存在或未登录")
        filters = it.get("filter")
        if not isinstance(filters, dict):
            filters = {}
        name_pat = str(filters.get("name_pattern") or "")
        if name_pat:
            try:
                re.compile(name_pat)
            except re.error as e:
                raise ValueError(label + "：文件名正则无效（%s）" % e)
        rename_enabled = bool(it.get("rename_enabled", True))
        rename_mode = ("regex" if str(it.get("rename_mode") or "").lower()
                       == "regex" else "smart")
        episode_regex = str(it.get("episode_regex") or "").strip()
        rename_repl = str(it.get("rename_repl") or "")
        if rename_enabled:
            if episode_regex:
                try:
                    re.compile(episode_regex)
                except re.error as e:
                    raise ValueError(label + "：提取正则无效（%s）" % e)
            if rename_mode == "regex" and not episode_regex:
                raise ValueError(label + "：手动正则模式下提取正则不能为空")
        mapping_text = str(it.get("mapping") or "").strip()
        if mapping_text:
            parse_mapping(mapping_text)
        out.append({
            "sort": len(out),
            "drive": drive,
            "share_url": url,
            "share_code": str(it.get("share_code") or "").strip(),
            "filter_json": json.dumps(filters, ensure_ascii=False),
            "rename_enabled": 1 if rename_enabled else 0,
            "rename_mode": rename_mode,
            "rename_rule": episode_regex if rename_enabled else "",
            "rename_repl": rename_repl,
            "rename_full": 1,
            "episode_regex": episode_regex,
            "mapping": mapping_text,
            "merge_versions": 0 if it.get("merge_versions") is False else 1,
            "merge_pick": ("worst" if str(it.get("merge_pick") or "").lower()
                           == "worst" else "best"),
            "keep_langs": json.dumps(
                _as_str_list(it.get("keep_langs")), ensure_ascii=False),
            "keep_ids": json.dumps(
                _as_str_list(it.get("keep_ids")), ensure_ascii=False),
            "force_include_ids": json.dumps(
                _as_str_list(it.get("force_include_ids")), ensure_ascii=False),
            "force_exclude_ids": json.dumps(
                _as_str_list(it.get("force_exclude_ids")), ensure_ascii=False),
            "rename_overrides": json.dumps(
                {str(k): _safe_name(v) for k, v in
                 _as_str_map(it.get("rename_overrides")).items()},
                ensure_ascii=False),
        })
    return out


def prepare_targets(fields: dict) -> dict:
    """只做落库前清洗：保存时不在云端/本地建目录。

    目标目录（含季目录）在「运行」或定时触发时由 ensure_cloud_target 创建；
    本地目录在下载入队时创建。目录选择/权限在 UI 的“选择”阶段校验。
    """
    name = clean_folder_name((fields.get("target_folder") or "").strip().strip("/"))
    fields["target_folder"] = name
    # 旧的 cloud_target_id 可能指向已改名/删除的目录，运行时重新解析
    fields["cloud_target_id"] = ""
    return fields


def _resolve_share_cached(a, url: str, code: str = "") -> dict:
    """预览用：短时复用分享解析结果，避免每次点预览都重解析分享。"""
    if getattr(a, "key", "") != "quark":
        return a.resolve_share(url, code)
    key = (type(a).__name__, str(getattr(a, "account_id", "") or ""),
           str(url or ""), str(code or "").strip().upper())
    now = time.time()
    with _SHARE_CTX_LOCK:
        hit = _SHARE_CTX_CACHE.get(key)
        if hit and now - hit[0] <= _SHARE_CTX_TTL:
            return dict(hit[1])
    ctx = a.resolve_share(url, code)
    with _SHARE_CTX_LOCK:
        _SHARE_CTX_CACHE[key] = (time.time(), dict(ctx))
        if len(_SHARE_CTX_CACHE) > 32:
            for k, _v in sorted(_SHARE_CTX_CACHE.items(),
                                key=lambda kv: kv[1][0])[:16]:
                _SHARE_CTX_CACHE.pop(k, None)
    return ctx


def preview(payload: dict, progress=None) -> dict:
    def _p(stage, done=0, total=0, message=""):
        if not progress:
            return
        if isinstance(stage, dict):
            p = dict(stage)
        else:
            p = {"stage": stage, "done": int(done), "total": int(total),
                 "message": message}
        try:
            progress(p)
        except Exception:
            pass

    _p("auth", 0, 0, "正在解析分享链接…")
    fields = validate_draft(payload, require_targets=False)
    a = get_adapter(fields["drive"])
    a.ensure_auth()
    ctx = _resolve_share_cached(a, fields["share_url"], fields["share_code"])
    _p("scan", 0, 0, "正在扫描分享目录…")
    files = walk_share_cached(a, ctx, fields["source_folder_id"],
                              bool(fields["recursive"]),
                              fields.get("source_folder_name") or "")
    _p("scan", len(files), len(files), "扫描完成：%d 个文件" % len(files))
    filters = _load_json(fields["filter_json"], {})
    zip_errors = []
    zip_skipped = []
    if int(fields.get("unzip_enabled") or 0):
        try:
            _pre_parent = resolve_cloud_parent_id(
                a, fields.get("cloud_parent_id"),
                fields.get("cloud_parent_path"))
        except Exception:
            _pre_parent = str(fields.get("cloud_parent_id") or "0")
        files, zip_errors, zip_skipped = _expand_zip_preview(
            a, ctx, files, fields.get("unzip_password") or "", filters,
            _pre_parent, "_wp_unzip_preview", progress=_p)
    _p("filter", 0, 0, "正在应用过滤条件和重命名规则…")
    mapping = parse_mapping(fields.get("mapping") or "")
    rmode = fields.get("rename_mode") or "smart"
    lib = _task_library(fields)
    scrape_sel_season = task_scrape.selected_season(fields)
    # 过滤预览需要把「被排除」的文件也返回，并带排除原因
    include_excluded = bool(payload.get("include_excluded"))
    force_ids = set(_as_str_list(payload.get("force_include_ids")))
    force_exclude_ids = set(_as_str_list(payload.get("force_exclude_ids")))
    rename_overrides = {str(k): _safe_name(v) for k, v in
                        _as_str_map(payload.get("rename_overrides")).items()}
    keep_raw = _as_str_list(payload.get("keep_langs"))
    none_langs = "__none__" in keep_raw
    keep_langs = {x for x in keep_raw if x != "__none__"}
    merge_pick = ("worst" if str(payload.get("merge_pick") or "").lower() == "worst"
                  else "best")
    collected = []
    matched = 0
    excluded = 0
    seen = 0
    for f in files:
        if seen >= PREVIEW_LIMIT:
            break
        seen += 1
        try:
            orig = f.get("name") or ""
            info = parse_media_name(orig, kind=lib,
                                    parents=f.get("_parent_names"))
            daily_skip = _item_library_skip(info, lib)
            fid = str(f.get("id") or "")
            forced = bool(fid) and fid in force_ids
            forced_exclude = bool(fid) and fid in force_exclude_ids
            ok, reason = match_filters(f, orig, filters,
                                       fields["episode_regex"], rmode, lib)
            automatic = (not daily_skip) and ok
            base_reason = ("" if automatic else
                           ("综艺·花絮/非正片" if daily_skip
                            else (reason or "过滤条件不匹配")))
            if forced or automatic:
                reason = ""
            elif forced_exclude:
                reason = "手动排除"
            elif daily_skip:
                reason = "综艺·花絮/非正片"
            ep = _item_episode(f, fields["episode_regex"], rmode, lib)
        except Exception as e:
            return {"ok": False, "error": str(e)}
        collected.append({
            "raw": f, "orig": orig, "info": info, "ep": ep,
            "lang": detect_language(orig),
            "quality": quality_label(orig),
            "score": quality_rank(orig),
            "included": False,
            "automatic": automatic,
            "base_included": automatic,
            "base_reason": base_reason,
            "forced": forced,
            "forced_exclude": forced_exclude,
            "reason": reason,
        })

    # 语种勾选：只影响自动结果，手动保留不受影响（综艺任务不参与语种过滤）
    if lib != "variety":
        for c in collected:
            if not c["automatic"] or c["forced"]:
                continue
            lang = c["lang"]
            if lang and (none_langs or (keep_langs and lang not in keep_langs)):
                c["automatic"] = False
                c["reason"] = "语种未勾选"

    # 同集同语种选优：best / worst；手动保留的组全部保留
    # 综艺库按「日期+上/中/下」或「第N期」判定同一集，不看 season/episode
    groups = {}
    for c in collected:
        if not c["automatic"] and not c["forced"]:
            continue
        if lib == "variety":
            k = _variety_key(c["info"])
            if not k[0]:
                continue
            groups.setdefault(k + (c["lang"],), []).append(c)
            continue
        if c["ep"] is None:
            continue
        groups.setdefault((c["info"].season or 1, c["ep"], c["lang"]), []).append(c)
    pick_key = lambda x: (x["score"], int(x["raw"].get("size") or 0))
    for arr in groups.values():
        forced = [x for x in arr if x["forced"]]
        # 手动保留的版本额外保留；同组其余非手动版本仍选一个最优（与执行端一致）
        rest = [x for x in arr if not x["forced"]]
        if not rest:
            continue
        best = min(rest, key=pick_key) if merge_pick == "worst" else max(rest, key=pick_key)
        best["recommended"] = True
        for x in rest:
            if x is not best:
                x["automatic"] = False
                x["reason"] = ("同集已选更低画质" if merge_pick == "worst"
                               else "同集已选更高画质")

    # 最终结果 = 手动保留 或 自动结果；手动排除优先
    for c in collected:
        if c["forced_exclude"]:
            c["included"] = False
            c["reason"] = "手动排除"
        elif c["forced"]:
            c["included"] = True
            c["reason"] = ""
        else:
            c["included"] = c["automatic"]

    passed = [c for c in collected if c["included"]]
    matched = len(passed)
    excluded = len(collected) - matched

    # 综艺任务：E 号按本次最终保留文件列表排序顺排（同期上/中/下各占一号），
    # 并沿用目标目录已有同名集的 E 号，新集接着最大 E 往后排
    variety_ep = {}
    if lib == "variety" and passed:
        try:
            _existing = _variety_existing_names(fields, a)
        except Exception:
            _existing = []
        _ep_map = _assign_variety_episodes(
            [(c["info"], c["orig"]) for c in passed], _existing)
        variety_ep = {id(c): _ep_map[i] for i, c in enumerate(passed)}

    items = []
    scrape_ctx = []
    for c in collected:
        if not c["included"] and not include_excluded:
            continue
        f = c["raw"]
        scrape_ctx.append({"name": c["orig"],
                           "parents": f.get("_parent_names") or []})
        def _mk_name(suffix, force_daily):
            nm = build_new_name(
                c["orig"], f.get("_parent_names"), fields.get("name") or "",
                fields["rename_rule"], fields["rename_repl"],
                bool(fields["rename_full"]), rmode, c["info"], suffix,
                force_daily=force_daily, lib=lib,
                episode_no=variety_ep.get(id(c)))
            if fields.get("rename_rule") and mapping:
                nm = apply_mapping(nm, mapping, c["orig"])
            if scrape_sel_season is not None and nm:
                nm = re.sub(
                    r"(?i)S(\d{1,3})(?=E\d{1,5})",
                    lambda _m: "S%02d" % int(scrape_sel_season), nm)
            return nm

        # 语种只用于过滤/合并；最终文件名一律不带语种后缀
        name_no_lang = _mk_name("", False)
        auto_name = name_no_lang
        forced_no_lang = name_no_lang
        forced_with_lang = name_no_lang
        if _item_library_skip(c["info"], lib):
            forced_no_lang = _mk_name("", True)
            forced_with_lang = forced_no_lang
        fid = str(f.get("id") or "")
        override = rename_overrides.get(fid, "") if fid else ""
        new_name = override or (forced_with_lang if c.get("forced")
                                else auto_name)
        items.append({
            "id": f.get("id"),
            "name": c["orig"],
            "new_name": new_name,
            "auto_name": auto_name,
            "name_no_lang": name_no_lang,
            "name_with_lang": auto_name,
            "forced_name_no_lang": forced_no_lang,
            "forced_name_with_lang": forced_with_lang,
            "manual_name": bool(override),
            "size": int(f.get("size") or 0),
            "mtime": int(f.get("mtime") or 0),
            "episode": c["ep"],
            "season": (scrape_sel_season if scrape_sel_season is not None
                       else ((c["info"].season or 1)
                             if c["ep"] is not None else None))
                      if c["ep"] is not None else None,
            "lang": c["lang"],
            "quality": c["quality"],
            "score": c["score"],
            "recommended": bool(c.get("recommended")) if c["included"] else False,
            "included": bool(c["included"]),
            "automatic": bool(c.get("automatic")),
            "base_included": bool(c.get("base_included")),
            "base_reason": c.get("base_reason") or "",
            "forced": bool(c.get("forced")),
            "forced_exclude": bool(c.get("forced_exclude")),
            "keep": bool(c["included"]),
            "is_daily": bool(c["info"].is_daily),
            "is_variety": bool(c["info"].is_variety),
            "is_variety_episode": bool(c["info"].is_variety_episode),
            "variety_period": (_variety_period(c["info"], c["orig"])
                               if lib == "variety" else c["info"].variety_period),
            "part": c["info"].part or "",
            "date": c["info"].date or "",
            "reason": c["reason"],
        })

    # 与任务运行端一致：同集多版本（不同语种）去掉语种后缀后重名时，
    # 按原文件名排序追加 (2)、(3)…，预览里显示的就是落盘用的名字
    _dedupe_new_names(items)

    # 勾选自动刮削：附带按最终落盘规则算出的文件名/相对目录（只给预览展示）
    # 刮削识别输入与执行端一致，使用转存重命名后的逻辑文件名
    if (int(fields.get("scrape_enabled") or 0)
            and str(fields.get("task_type") or "") != "movie"
            and scrape_ctx):
        try:
            for _ctx, _it in zip(scrape_ctx, items):
                _ctx["logical"] = str(_it.get("new_name") or _ctx["name"])
            sres = task_scrape.preview_scrape_names(fields, scrape_ctx)
            for it, sn in zip(items, sres.get("items") or []):
                if not sn:
                    continue
                it["scrape_name"] = sn.get("scrape_name") or ""
                it["scrape_rel_dir"] = sn.get("scrape_rel_dir") or ""
        except Exception:
            traceback.print_exc()

    # 日期类节目（没有 SxxEyy 之类可判定的集号）不做缺集检测；
    # 综艺任务没有固定集数，同样不做缺集检测
    ep_items = [it for it in items
                if it["included"] and it["episode"] is not None]
    has_series_eps = any(not it.get("is_daily") and not it.get("is_variety")
                         for it in ep_items)
    is_daily_program = (lib == "variety") or (not has_series_eps)

    # 每季「最小集 ~ 最大集」之间的缺失集（只统计通过过滤的剧集文件）
    by_season = {}
    if not is_daily_program:
        for it in ep_items:
            by_season.setdefault(it["season"] or 1, set()).add(it["episode"])
    missing = []
    if by_season:
        # 缺集检测的下界：用户填了最小集数就从该集开始算；
        # 只设了文件名正则等其他过滤时，从过滤后实际最早的一集开始，
        # 不把被过滤条件排除的集误报成缺集。
        missing_from = 1
        raw_emin = filters.get("episode_min")
        try:
            if raw_emin not in (None, ""):
                missing_from = max(1, int(raw_emin))
        except (TypeError, ValueError):
            missing_from = 1
        filter_min = (filters.get("name_pattern") and raw_emin in (None, ""))
        # 先判断集号是「季内编号」还是「全剧绝对编号」：
        # - 多季集号有交集：真正的季内编号（S01E01、S02E01…），每季从第 1 集补；
        # - 多季集号互不重复：全剧绝对编号（第一季 1-26、第二季 27-…），
        #   按全剧 1~最大集连续检测，不能每季都从 1 开始补。
        seasons = sorted(by_season)
        seen_eps = set()
        duplicate = False
        for s in seasons:
            if seen_eps & by_season[s]:
                duplicate = True
                break
            seen_eps |= by_season[s]
        if duplicate:
            for s in seasons:
                eps = by_season[s]
                start = max(1, min(eps)) if filter_min else missing_from
                for e in range(start, max(eps)):
                    if e not in eps:
                        missing.append({"season": s, "episode": e})
        else:
            all_eps = set().union(*by_season.values())
            start = max(1, min(all_eps)) if filter_min else missing_from
            # 缺集归到哪一季：取包含该集的最窄季区间；同一份分享里番外/
            # 根目录文件可能归到第一季导致区间过大，用最窄匹配避免抢季。
            ranges = []
            for s in seasons:
                eps = by_season[s]
                ranges.append((max(eps) - min(eps), s, min(eps), max(eps)))
            ranges.sort()
            for e in range(start, max(all_eps)):
                if e in all_eps:
                    continue
                miss_season = seasons[0]
                for _span, s, lo, hi in ranges:
                    if lo <= e <= hi:
                        miss_season = s
                        break
                missing.append({"season": miss_season, "episode": e})
    missing.sort(key=lambda x: (x["season"], x["episode"]))

    langs = []
    for c in collected:
        l = c["lang"] or ""
        if l and l not in langs:
            langs.append(l)

    _p("done", 0, 0, "预览完成")
    return {"ok": True, "total": len(files), "scanned": seen,
            "matched": matched, "excluded": excluded, "items": items,
            "missing": missing, "langs": langs,
            "merge_pick": merge_pick,
            "is_daily_program": is_daily_program,
            "zip_errors": zip_errors,
            "zip_skipped": zip_skipped,
            "series_name": (fields.get("name") or "").strip()}
