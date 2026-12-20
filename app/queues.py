"""转存任务队列调度：剧集任务、电影任务各一条串行队列。

- 两条队列互不影响，可以同时各跑一个任务
- 同一条队列内按创建时间正序（先建先跑），任务完整结束才跑下一个
- 手动运行在后续版本支持抢占；当前先按队列排队
"""
from __future__ import annotations

import json
import threading
import traceback

from . import aria2, db

_stop = threading.Event()
_lock = threading.Lock()
_manual_lock = threading.Lock()
_started = False
_manual = {"kind": None, "id": None}
_paused = {}
_pending_trigger = {}   # 排队中的任务原本由谁触发：cron / manual


def _status(t):
    return str((t or {}).get("status") or "")


def manual_waiting(kind: str) -> bool:
    with _manual_lock:
        return _manual.get("kind") == kind and _manual.get("id") is not None


def is_manual(kind: str, task_id: int) -> bool:
    with _manual_lock:
        return (_manual.get("kind") == kind
                and _manual.get("id") == int(task_id))


def _run_ids(kind: str, task_id: int) -> list:
    """取最近一次「真正有下载任务」的 run。

    上一次运行未完成时会先建一条 skipped run（download_tasks 为空），
    只取最新一条会让手动抢占永远拿不到要暂停的子任务。
    """
    runs = (db.list_movie_runs(task_id, 20) if kind == "movie"
            else db.list_transfer_runs(task_id, 20))
    for run in (runs or []):
        try:
            ids = json.loads(run.get("download_tasks") or "[]")
        except Exception:
            ids = []
        if isinstance(ids, list) and ids:
            return ids
    return []


def pause_task_downloads(kind: str, task_id: int) -> bool:
    """暂停某个转存任务的下载（用于手动抢占）。"""
    ids = _run_ids(kind, task_id)
    if not ids:
        return False
    paused = []
    for tid in ids:
        try:
            t = db.get_task(int(tid))
            if not t:
                continue
            if (t.get("status") or "") not in ("running", "queueing",
                                               "retrying", "pending"):
                continue
            gid = t.get("gid")
            if gid and str(gid).startswith("qdl:"):
                # 夸克分块下载不在 aria2 里，必须停线程
                try:
                    from . import quark_dl
                    quark_dl.stop(int(tid))
                except Exception:
                    pass
            elif gid:
                # pause 只对 active 生效；waiting 状态必须 forcePause
                if (t.get("status") or "") == "queueing":
                    aria2.force_pause(gid)
                else:
                    aria2.pause(gid)
            db.update_task(int(tid), status="paused", speed=0)
            paused.append(int(tid))
        except Exception:
            pass
    if not paused:
        return False
    _paused[(kind, int(task_id))] = paused
    if kind == "movie":
        db.update_movie_task(task_id, status="paused")
    else:
        db.update_transfer_task(task_id, status="paused")
    return True


def _resume_task(kind: str, task_id: int):
    ids = _paused.pop((kind, int(task_id)), None)
    if not ids:
        return
    for tid in ids:
        t = db.get_task(int(tid))
        gid = t.get("gid") if t else None
        if str(gid or "").startswith("qdl:"):
            # 夸克分块下载：没有 aria2 条目可恢复，交回 pending 重新启动（位图续传）
            try:
                db.update_task(int(tid), status="pending", gid=None, speed=0)
            except Exception:
                pass
            continue
        ok = False
        try:
            if gid:
                ok = bool(aria2.unpause(gid))
        except Exception:
            ok = False
        try:
            # unpause 失败说明 aria2 条目已失效：清 gid 回 pending，避免假运行占并发
            if gid and not ok:
                db.update_task(int(tid), status="pending", gid=None, speed=0)
            else:
                db.update_task(int(tid), status=("running" if gid else "pending"))
        except Exception:
            pass
    if kind == "movie":
        db.update_movie_task(task_id, status="downloading")
    else:
        db.update_transfer_task(task_id, status="downloading")
    print(f"[queue] resume {kind}#{task_id} downloads={ids}", flush=True)


def _busy(kind: str):
    return movie_busy() if kind == "movie" else series_busy()


def set_manual(kind: str, task_id: int):
    """设置手动优先任务，并暂停同队列当前正在跑的任务。"""
    task_id = int(task_id)
    print(f"[queue] set_manual {kind}#{task_id} prev={_manual}", flush=True)
    with _manual_lock:
        prev = dict(_manual)
        _manual["kind"] = kind
        _manual["id"] = task_id
        # 之前点的手动任务作废：如果它在跑，暂停并回队列
        if (prev.get("kind") == kind and prev.get("id")
                and int(prev["id"]) != task_id):
            pause_task_downloads(kind, int(prev["id"]))
        # 暂停同队列当前正在跑的其他任务
        busy = _busy(kind)
        if busy and int(busy["id"]) != task_id:
            pause_task_downloads(kind, int(busy["id"]))


def forget(kind: str, task_id: int):
    """任务被用户停止/删除后，清掉自动恢复登记，避免下一轮 tick 复活。"""
    _paused.pop((kind, int(task_id)), None)
    with _manual_lock:
        if _manual.get("kind") == kind and int(_manual.get("id") or 0) == int(task_id):
            _manual["kind"] = None
            _manual["id"] = None


def _resume_one(kind: str) -> bool:
    """恢复一个被暂停的任务（按创建时间最早），保持队列串行。"""
    cands = []
    for (k, tid) in list(_paused.keys()):
        if k != kind:
            continue
        t = (db.get_movie_task(tid) if kind == "movie"
             else db.get_transfer_task(tid))
        if not t or (t.get("status") or "") not in ("paused", "downloading"):
            _paused.pop((k, tid), None)
            continue
        cands.append((float(t.get("created_at") or 0), int(tid)))
    if not cands:
        return False
    cands.sort()
    tid = cands[0][1]
    print(f"[queue] resume_paused {kind}#{tid}", flush=True)
    _resume_task(kind, tid)
    return True


def release_manual(kind: str):
    with _manual_lock:
        _manual["kind"] = None
        _manual["id"] = None
    notify()


def on_task_done(kind: str, task_id: int):
    """任务完成：如果是手动优先任务，清除优先标记。"""
    _paused.pop((kind, int(task_id)), None)
    is_man = False
    with _manual_lock:
        is_man = (_manual.get("kind") == kind
                  and _manual.get("id") == int(task_id))
        if is_man:
            _manual["kind"] = None
            _manual["id"] = None
    print(f"[queue] on_task_done {kind}#{task_id} manual={is_man}",
          flush=True)
    notify()




def series_busy():
    for t in db.list_transfer_tasks():
        st = _status(t)
        if st in ("running", "downloading"):
            return t
        # 用户手动暂停的任务仍占着串行队列，避免暂停期间又拉起另一个转存任务
        if st == "paused" and ("series", int(t["id"])) not in _paused:
            return t
    return None


def movie_busy():
    for t in db.list_movie_tasks():
        if _status(t) in ("running", "downloading"):
            return t
    return None


def _sort_key(t):
    try:
        return (float(t.get("created_at") or 0), int(t.get("id") or 0))
    except Exception:
        return (0.0, 0)


def next_queued_series():
    rows = [t for t in db.list_transfer_tasks()
            if _status(t) == "queued" and int(t.get("enabled") or 0)]
    rows.sort(key=_sort_key)
    return rows[0] if rows else None


def next_queued_movie():
    rows = [t for t in db.list_movie_tasks() if _status(t) == "queued"]
    rows.sort(key=_sort_key)
    return rows[0] if rows else None


def any_queued(kind: str) -> bool:
    if kind == "movie":
        return bool([t for t in db.list_movie_tasks()
                     if _status(t) == "queued"])
    return bool([t for t in db.list_transfer_tasks()
                 if _status(t) == "queued" and int(t.get("enabled") or 0)])


def _start_series(task_id: int):
    from . import transfer
    trig = _pending_trigger.pop(int(task_id), "manual")
    try:
        transfer.run_now(task_id, trigger=trig)
    except Exception:
        traceback.print_exc()


def _start_movie(task_id: int):
    from . import movie_transfer
    try:
        movie_transfer.run_now(task_id)
    except Exception:
        traceback.print_exc()


def tick():
    """有空位就把队列里最早的任务拉起来。"""
    with _lock:
        if not series_busy():
            if not _resume_one("series"):
                t = next_queued_series()
                if t:
                    _start_series(t["id"])
        if not movie_busy():
            if not _resume_one("movie"):
                t = next_queued_movie()
                if t:
                    _start_movie(t["id"])


def notify():
    threading.Thread(target=tick, daemon=True, name="queue-tick").start()


def enqueue_series(task_id: int, trigger: str = "manual"):
    _pending_trigger[int(task_id)] = trigger or "manual"
    db.update_transfer_task(task_id, status="queued")
    notify()


def enqueue_movie(task_id: int):
    db.update_movie_task(task_id, status="queued")
    notify()


def _recover_paused():
    """服务重启后恢复被队列抢占暂停的任务，避免永久卡在 paused。

    只认活动 run 的真实子任务；用户手动暂停（pause_reason=user）、
    已完成/失败或已清理的旧 run 任务都不能把任务重新改成 downloading。
    """
    for kind, list_fn, update_fn in (
            ("series", db.list_transfer_tasks, db.update_transfer_task),
            ("movie", db.list_movie_tasks, db.update_movie_task)):
        for t in list_fn():
            if _status(t) != "paused":
                continue
            tid0 = int(t["id"])
            try:
                runs = (db.list_movie_runs(tid0, 20) if kind == "movie"
                        else db.list_transfer_runs(tid0, 20))
            except Exception:
                runs = []
            ids = []
            for run in runs or []:
                if (run.get("status") or "") not in ("running", "downloading"):
                    continue
                try:
                    _ids = json.loads(run.get("download_tasks") or "[]")
                except Exception:
                    _ids = []
                if isinstance(_ids, list) and _ids:
                    ids = _ids
                    break
            _resumed = 0
            for tid in ids:
                try:
                    child = db.get_task(int(tid))
                    if not child:
                        continue
                    if (child.get("status") or "") in ("done", "failed"):
                        continue
                    # 用户手动暂停的子任务不能因为服务重启被自动恢复
                    if str(child.get("pause_reason") or "") == "user":
                        continue
                    db.update_task(int(tid), status="pending")
                    _resumed += 1
                except Exception:
                    pass
            try:
                # 没有任何可恢复子任务时保持 paused，避免父任务显示下载中却永远等不到
                update_fn(tid0, status=("downloading" if _resumed else "paused"))
            except Exception:
                pass
            if _resumed:
                print(f"[queue] recover paused {kind}#{tid0}", flush=True)


def start():
    global _started
    if _started:
        return
    _started = True
    try:
        _recover_paused()
    except Exception:
        traceback.print_exc()

    def loop():
        while not _stop.is_set():
            try:
                tick()
            except Exception:
                traceback.print_exc()
            _stop.wait(3)

    threading.Thread(target=loop, daemon=True, name="transfer-queues").start()


def stop():
    _stop.set()
