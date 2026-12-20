"""P7 定时任务执行器：调度循环 + 单次运行

- 到点检查 scheduled_jobs，串行执行
- 失败 2 次自动停机（status=stopped），可手动恢复
- 每次运行写一条 job_runs 记录
"""
import json
import os
import threading
import time
import traceback

from . import db, filters, tasks
from .registry import get_adapter

MAX_FAIL_STREAK = 2          # 连续失败 2 次停机
TICK = 5.0                   # 调度轮询间隔（秒）

_started = False
_stop = threading.Event()
_thread = None
_running_jobs = set()
_lock = threading.Lock()


def start():
    global _started, _thread
    if _started:
        return
    _started = True
    _stop.clear()
    _thread = threading.Thread(target=_loop, daemon=True, name="job-sched")
    _thread.start()
    print("[jobs] scheduler started", flush=True)


def stop():
    _stop.set()


def _loop():
    while not _stop.is_set():
        try:
            for job in db.due_jobs():
                jid = job["id"]
                threading.Thread(target=_run_guarded, args=(job,),
                                 daemon=True, name=f"job-{jid}").start()
        except Exception:
            traceback.print_exc()
        _stop.wait(TICK)


def _run_guarded(job):
    jid = job["id"]
    try:
        run_once(jid)
    except Exception as e:
        print(f"[jobs] job {jid} crashed: {e}", flush=True)
        traceback.print_exc()


def run_once(job_id, manual=False) -> dict:
    """执行一次任务，返回 {run_id, status, ...}"""
    job = db.get_job(job_id)
    if not job:
        return {"ok": False, "error": "任务不存在"}
    # 原子占位：手动运行与调度器同时触发时只有一个能进来
    with _lock:
        if job_id in _running_jobs:
            return {"ok": False, "error": "任务正在运行"}
        _running_jobs.add(job_id)
    try:
        return _run_once_inner(job, manual)
    finally:
        with _lock:
            _running_jobs.discard(job_id)


def _run_once_inner(job, manual=False) -> dict:
    job_id = job["id"]

    cfg = {}
    try:
        cfg = json.loads(job.get("payload") or "{}")
    except Exception:
        cfg = {}

    run_id = db.start_run(job_id, 0)
    db.update_job(job_id, status="running", last_run_at=time.time())

    try:
        res = _execute(job, cfg)
        db.finish_run(run_id, "done",
                      saved=res.get("saved", 0),
                      kept=res.get("kept", 0))
        db.update_job(
            job_id,
            status="idle",
            fail_streak=0,
            last_error=None,
            next_run_at=(time.time() + job["interval_sec"]) if job["interval_sec"] else None,
        )
        return {"ok": True, "run_id": run_id, **res}

    except Exception as e:
        msg = f"{type(e).__name__}: {e}"
        streak = (job.get("fail_streak") or 0) + 1
        db.finish_run(run_id, "failed", error=msg)
        if streak >= MAX_FAIL_STREAK:
            db.update_job(job_id, status="stopped", fail_streak=streak,
                          last_error=msg, next_run_at=None)
            print(f"[jobs] job {job_id} 连续失败 {streak} 次，已停机", flush=True)
        else:
            db.update_job(
                job_id, status="idle", fail_streak=streak, last_error=msg,
                next_run_at=(time.time() + job["interval_sec"]) if job["interval_sec"] else None,
            )
        return {"ok": False, "run_id": run_id, "error": msg}


def _safe_target_dir(p):
    """定时任务下载目录必须存在且在允许的挂载点内（enqueue_tree 本身不校验）。"""
    if not p:
        return None
    rp = os.path.realpath(str(p))
    if not os.path.isdir(rp) or not tasks.path_allowed(rp):
        raise ValueError("目标目录不在允许的挂载点内：%s" % p)
    return rp


def _execute(job, cfg) -> dict:
    drive = job["drive"]
    a = get_adapter(drive)
    a.ensure_auth()

    target_id = cfg.get("target_id") or "0"
    target_dir = _safe_target_dir(cfg.get("target_dir"))
    filt = cfg.get("filter") or {}
    rename_rule = cfg.get("rename") or {}
    nodes = []

    if job["job_type"] == "share":
        ctx = cfg.get("share_ctx") or {}
        if not ctx:
            url = cfg.get("share_url") or ""
            ctx = a.resolve_share(url, cfg.get("share_code") or "")
        d = a.list_share(ctx, cfg.get("share_folder_id") or "0")
        items = d if isinstance(d, list) else (d.get("items") or [])
        kept = [it for it in items if filters.keep(it, filt)]
        if not kept:
            return {"saved": 0, "kept": 0, "downloaded": 0}

        save_ids = []
        for it in kept:
            save_ids.append({
                "fid": it.get("id"),
                "share_fid_token": it.get("share_fid_token") or "",
            })
        saved = a.save_share(ctx, save_ids, target_id)
        count = saved.get("saved", 0)

        # P6：转存后立刻下载到 NAS
        if cfg.get("download_after_save") and target_dir:
            # 转存后无法直接拿到新 fid，用目标目录列目录取最新
            try:
                new_items = a.list_dir(target_id)
                picked = [x for x in new_items
                          if x.get("name") in {i.get("name") for i in kept}]
                if rename_rule:
                    for x in picked:
                        new_name = filters.apply_rename(
                            x.get("name") or "",
                            rename_rule.get("rule") or "",
                            rename_rule.get("repl") or "")
                        if new_name and new_name != x.get("name"):
                            try:
                                a.rename(x["id"], new_name)
                                x["name"] = new_name
                            except Exception:
                                pass
                nodes = picked
            except Exception:
                nodes = []
            if nodes:
                tasks.enqueue_tree(drive, nodes, target_dir)

        return {"saved": count, "kept": len(kept),
                "downloaded": len(nodes)}

    # job_type == folder：直接从自己网盘某个目录抓文件下载
    folder_id = cfg.get("folder_id") or "0"
    items = a.list_dir(folder_id)
    kept = [it for it in items if filters.keep(it, filt)]
    nodes = [x for x in kept if not x.get("is_dir")]
    if not nodes:
        return {"saved": 0, "kept": len(kept), "downloaded": 0}
    if rename_rule:
        for x in nodes:
            new_name = filters.apply_rename(
                x.get("name") or "",
                rename_rule.get("rule") or "",
                rename_rule.get("repl") or "")
            if new_name and new_name != x.get("name"):
                try:
                    a.rename(x["id"], new_name)
                    x["name"] = new_name
                except Exception:
                    pass
    tasks.enqueue_tree(drive, nodes, target_dir)
    return {"saved": 0, "kept": len(kept), "downloaded": len(nodes)}
