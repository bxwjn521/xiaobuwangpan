"""P7 定时任务 API + 运行历史"""
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

import os

from .. import db, jobs, tasks
from ..registry import get_adapter

router = APIRouter()


class JobCreate(BaseModel):
    name: str
    drive: str = "quark"
    job_type: str = "share"          # share / folder
    payload: dict = {}
    interval_sec: int = 0


class JobUpdate(BaseModel):
    name: str | None = None
    payload: dict | None = None
    interval_sec: int | None = None
    enabled: int | None = None


@router.get("/list")
def list_jobs():
    return {"jobs": db.list_jobs()}


def _interval(v):
    try:
        n = int(v or 0)
    except Exception:
        raise HTTPException(400, detail={"code": "bad_interval"})
    if n < 0:
        raise HTTPException(400, detail={"code": "bad_interval"})
    if 0 < n < 60:
        n = 60
    return n


def _check_payload(payload: dict):
    p = (payload or {}).get("target_dir") or ""
    if not p:
        return
    rp = os.path.realpath(str(p))
    if not os.path.isdir(rp) or not tasks.path_allowed(rp):
        raise HTTPException(400, detail={"code": "bad_path",
                                         "message": "目标目录不在允许的挂载点内：%s" % p})
    return rp


@router.post("/create")
def create_job(body: JobCreate):
    import json
    if body.job_type not in ("share", "folder"):
        raise HTTPException(400, detail={"code": "bad_type",
                                         "message": "不支持的任务类型"})
    try:
        get_adapter(body.drive)
    except KeyError:
        raise HTTPException(404, detail={"code": "unknown_drive", "message": body.drive})
    _check_payload(body.payload or {})
    jid = db.create_job(body.name or "未命名任务", body.drive, body.job_type,
                        json.dumps(body.payload or {}, ensure_ascii=False),
                        _interval(body.interval_sec))
    return {"ok": True, "id": jid}


@router.post("/{job_id}/update")
def update_job(job_id: int, body: JobUpdate):
    import json
    job = db.get_job(job_id)
    if not job:
        raise HTTPException(404, detail={"code": "not_found"})
    fields = {}
    if body.name is not None:
        fields["name"] = body.name
    if body.payload is not None:
        _check_payload(body.payload)
        fields["payload"] = json.dumps(body.payload, ensure_ascii=False)
    if body.interval_sec is not None:
        fields["interval_sec"] = _interval(body.interval_sec)
    if body.enabled is not None:
        fields["enabled"] = int(body.enabled)
        if body.enabled:
            fields["status"] = "idle"
            fields["fail_streak"] = 0
            fields["next_run_at"] = None
    db.update_job(job_id, **fields)
    return {"ok": True}


@router.delete("/runs")
def clear_runs(job_id: int | None = None):
    db.clear_runs(job_id)
    return {"ok": True}


@router.delete("/{job_id}")
def delete_job(job_id: int):
    db.delete_job(job_id)
    return {"ok": True}


@router.post("/{job_id}/run")
def run_now(job_id: int):
    """立即运行（不受定时间隔影响）"""
    job = db.get_job(job_id)
    if not job:
        raise HTTPException(404, detail={"code": "not_found"})
    if job.get("status") == "running":
        raise HTTPException(409, detail={"code": "busy", "message": "任务正在运行"})
    import threading

    def _bg():
        try:
            jobs.run_once(job_id, manual=True)
        except Exception:
            pass

    threading.Thread(target=_bg, daemon=True).start()
    return {"ok": True, "started": True}


@router.post("/{job_id}/stop")
def stop_job(job_id: int):
    """停机 / 恢复"""
    job = db.get_job(job_id)
    if not job:
        raise HTTPException(404, detail={"code": "not_found"})
    db.update_job(job_id, status="stopped", next_run_at=None)
    return {"ok": True, "status": "stopped"}


@router.post("/{job_id}/resume")
def resume_job(job_id: int):
    job = db.get_job(job_id)
    if not job:
        raise HTTPException(404, detail={"code": "not_found"})
    db.update_job(job_id, status="idle", fail_streak=0,
                  last_error=None, next_run_at=None)
    return {"ok": True, "status": "idle"}


# ---------- 运行历史 ----------
@router.get("/runs")
def list_runs(job_id: int | None = None, limit: int = 50):
    return {"runs": db.list_runs(job_id, limit)}


