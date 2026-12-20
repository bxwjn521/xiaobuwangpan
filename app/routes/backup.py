"""备份计划 API。"""
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from .. import backup

router = APIRouter()


class PlanBody(BaseModel):
    name: str = ""
    drive: str = "pan123"
    local_path: str = ""
    remote_id: str = "0"
    remote_name: str = ""
    interval_minutes: int = 60
    enabled: bool = True


@router.get("/plans")
def list_plans():
    return {"items": backup.list_plans()}


@router.post("/plans")
def create_plan(body: PlanBody):
    try:
        return backup.create_plan(body.model_dump())
    except ValueError as e:
        raise HTTPException(400, detail={"code": "bad_plan", "message": str(e)})


@router.put("/plans/{pid}")
def update_plan(pid: str, body: PlanBody):
    try:
        p = backup.update_plan(pid, body.model_dump(exclude_unset=True))
    except ValueError as e:
        raise HTTPException(400, detail={"code": "bad_plan", "message": str(e)})
    if not p:
        raise HTTPException(404, detail={"code": "not_found", "message": "计划不存在"})
    return p


@router.delete("/plans/{pid}")
def delete_plan(pid: str):
    return {"ok": backup.delete_plan(pid)}


@router.post("/plans/{pid}/run")
def run_plan(pid: str):
    p = backup.run_plan(pid)
    if not p:
        raise HTTPException(404, detail={"code": "not_found", "message": "计划不存在"})
    backup.execute_plan_async(pid)
    return p


@router.post("/plans/{pid}/stop")
def stop_plan(pid: str):
    p = backup.stop_plan(pid)
    if not p:
        raise HTTPException(404, detail={"code": "not_found", "message": "计划不存在"})
    return p


@router.post("/plans/{pid}/scan")
def scan_plan(pid: str):
    try:
        return backup.scan_plan(pid)
    except ValueError as e:
        raise HTTPException(400, detail={"code": "bad_plan", "message": str(e)})
    except Exception as e:
        raise HTTPException(502, detail={"code": "scan_failed", "message": str(e)})
