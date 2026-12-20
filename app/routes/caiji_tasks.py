"""视频站任务 API（来源=视频站，参照转存任务中心 movie_tasks 的形态）"""
import json
import os
import re

from fastapi import APIRouter, HTTPException

from .. import caiji_runner, db, tasks
from ..adapters.base import AuthExpired, DriveError
from ..registry import get_adapter
from . import caiji as caiji_api

router = APIRouter()


def _err(e: Exception):
    if isinstance(e, AuthExpired):
        return HTTPException(401, detail={"code": "auth_expired", "message": e.message})
    if isinstance(e, DriveError):
        return HTTPException(502, detail={"code": "drive_error", "message": e.message})
    if isinstance(e, KeyError):
        return HTTPException(404, detail={"code": "not_found",
                                          "message": str(e).strip("'")})
    if isinstance(e, ValueError):
        return HTTPException(400, detail={"code": "bad_request", "message": str(e)})
    return HTTPException(500, detail={"code": "internal", "message": str(e)})


def _task_out(t: dict, full: bool = True) -> dict:
    out = dict(t or {})
    try:
        eps = json.loads(out.get("episodes") or "[]")
    except Exception:
        eps = []
    out["episode_count"] = len(eps)
    out["episodes"] = eps if full else []
    try:
        out["done_list"] = json.loads(out.get("done_list") or "[]")
    except Exception:
        out["done_list"] = []
    try:
        out["failed_eps"] = json.loads(out.get("failed_eps") or "[]")
    except Exception:
        out["failed_eps"] = []
    runs = db.list_caiji_runs(t["id"], 1)
    out["latest_run"] = runs[0] if runs else None
    return out


def _pick_line(site_url: str, vod_id: str, line_name: str):
    data = caiji_api._get_json(site_url, {"ac": "detail", "ids": vod_id})
    lst = data.get("list") or []
    if not lst:
        raise ValueError("视频站没有返回该资源")
    it = lst[0]
    lines = caiji_api._parse_play(it.get("vod_play_from") or "",
                                  it.get("vod_play_url") or "")
    if not lines:
        raise ValueError("该资源没有可用播放线路")
    chosen = None
    for ln in lines:
        if line_name and ln["name"] == line_name:
            chosen = ln
            break
    if chosen is None:
        chosen = lines[0]
    name = str(it.get("vod_name") or "").strip() or "未命名"
    return name, chosen


@router.get("/tasks")
def list_tasks():
    return {"tasks": [_task_out(t, full=False) for t in db.list_caiji_tasks()]}


@router.post("/tasks")
def create_task(body: dict):
    try:
        site_id = str(body.get("site_id") or "").strip()
        vod_id = str(body.get("vod_id") or "").strip()
        if not site_id or not vod_id:
            raise ValueError("缺少视频站或资源 ID")
        site = next((s for s in caiji_api._load() if s["id"] == site_id), None)
        if not site:
            raise ValueError("视频站不存在")
        line_name = str(body.get("line_name") or "").strip()
        name, line = _pick_line(site["url"], vod_id, line_name)
        kind = str(body.get("kind") or "").strip().lower()
        if kind not in ("movie", "series"):
            kind = "movie" if len(line["episodes"]) <= 1 else "series"

        start_index = int(body.get("start_index") or 1)
        start_index = max(1, start_index)

        save_mode = str(body.get("save_mode") or "local").strip().lower()
        if save_mode not in ("local", "cloud"):
            save_mode = "local"
        local_dir = str(body.get("local_dir") or "").strip()
        drive = str(body.get("drive") or "").strip()
        if save_mode == "local":
            if not local_dir or not os.path.isdir(local_dir):
                raise ValueError("本地保存目录不存在")
            if not tasks.path_allowed(local_dir):
                raise ValueError("本地目录不在允许的挂载点内")
        else:
            if not drive:
                raise ValueError("请选择网盘")
            get_adapter(drive)

        schedule = str(body.get("schedule") or "").strip()
        if schedule and not _valid_hhmm(schedule):
            raise ValueError("定时格式应为 HH:MM")

        filters = body.get("filter") or {}
        if not isinstance(filters, dict):
            filters = {}
        name_pattern = str(filters.get("name_pattern") or "").strip()
        if name_pattern:
            try:
                re.compile(name_pattern)
            except re.error as e:
                raise ValueError("文件名正则无效：%s" % e)

        def _int_or_none(v):
            try:
                return int(v)
            except Exception:
                return None

        ep_min = _int_or_none(filters.get("ep_min"))
        ep_max = _int_or_none(filters.get("ep_max"))
        if ep_min is not None and ep_max is not None and ep_min > ep_max:
            raise ValueError("集数范围：最小值不能大于最大值")
        filter_json = json.dumps({
            "name_pattern": name_pattern,
            "ep_min": ep_min,
            "ep_max": ep_max,
        }, ensure_ascii=False)

        rename_rule = str(body.get("rename_rule") or "").strip()
        if rename_rule:
            try:
                re.compile(rename_rule)
            except re.error as e:
                raise ValueError("重命名正则无效：%s" % e)
        rename_repl = str(body.get("rename_repl") or "")
        rename_full = 1 if body.get("rename_full") else 0
        media_guid = str(body.get("media_library_guid") or "").strip()
        media_name = str(body.get("media_library_name") or "").strip()

        fields = {
            "name": name,
            "kind": kind,
            "site_id": site_id,
            "site_name": site.get("name") or "",
            "vod_id": vod_id,
            "line_name": line["name"],
            "episodes": json.dumps(line["episodes"], ensure_ascii=False),
            "start_index": start_index,
            "total_eps": len(line["episodes"]),
            "save_mode": save_mode,
            "local_dir": local_dir,
            "drive": drive,
            "cloud_parent_id": str(body.get("cloud_parent_id") or "0"),
            "cloud_parent_path": str(body.get("cloud_parent_path") or "").strip(),
            "schedule": schedule,
            "last_ep_count": len(line["episodes"]),
            "filter_json": filter_json,
            "rename_rule": rename_rule,
            "rename_repl": rename_repl,
            "rename_full": rename_full,
            "media_library_guid": media_guid,
            "media_library_name": media_name,
        }
        tid = db.create_caiji_task(fields)
        if body.get("run_now"):
            caiji_runner.run_task(tid, "manual")
        return {"ok": True, "task": _task_out(db.get_caiji_task(tid) or {})}
    except HTTPException:
        raise
    except Exception as e:
        raise _err(e)


def _valid_hhmm(s: str) -> bool:
    try:
        hh, mm = s.split(":")
        return 0 <= int(hh) <= 23 and 0 <= int(mm) <= 59
    except Exception:
        return False


@router.get("/tasks/{task_id}")
def get_task(task_id: int):
    t = db.get_caiji_task(task_id)
    if not t:
        raise HTTPException(404, "任务不存在")
    return {"ok": True, "task": _task_out(t)}


@router.patch("/tasks/{task_id}")
def update_task(task_id: int, body: dict):
    t = db.get_caiji_task(task_id)
    if not t:
        raise HTTPException(404, "任务不存在")
    fields = {}
    if "start_index" in body:
        try:
            fields["start_index"] = max(1, int(body.get("start_index") or 1))
        except (TypeError, ValueError):
            raise HTTPException(400, "起始集数必须是数字")
    if "schedule" in body:
        sch = str(body.get("schedule") or "").strip()
        if sch and not _valid_hhmm(sch):
            raise HTTPException(400, "定时格式应为 HH:MM")
        fields["schedule"] = sch
    if "save_mode" in body:
        sm = str(body.get("save_mode") or "local").lower()
        if sm not in ("local", "cloud"):
            raise HTTPException(400, "保存方式无效")
        fields["save_mode"] = sm
    if "local_dir" in body:
        ld = str(body.get("local_dir") or "").strip()
        if ld != str(t.get("local_dir") or ""):
            if ld and not (os.path.isdir(ld) and tasks.path_allowed(ld)):
                raise HTTPException(400, "本地目录不存在或不在允许的挂载点内")
        fields["local_dir"] = ld
    if "drive" in body:
        dv = str(body.get("drive") or "").strip()
        if dv:
            try:
                get_adapter(dv)
            except KeyError:
                raise HTTPException(400, "网盘账号不存在")
        fields["drive"] = dv
    if "cloud_parent_id" in body:
        fields["cloud_parent_id"] = str(body.get("cloud_parent_id") or "0")
    if "cloud_parent_path" in body:
        fields["cloud_parent_path"] = str(body.get("cloud_parent_path") or "").strip()
    if fields:
        db.update_caiji_task(task_id, **fields)
    return {"ok": True, "task": _task_out(db.get_caiji_task(task_id) or {})}


@router.delete("/tasks/{task_id}")
def delete_task(task_id: int):
    t = db.get_caiji_task(task_id)
    if not t:
        raise HTTPException(404, "任务不存在")
    caiji_runner.stop_task(task_id)
    db.delete_caiji_task_records(task_id)
    return {"ok": True}


@router.post("/clear-movies")
def clear_movies():
    n = db.clear_caiji_movie_tasks()
    return {"ok": True, "cleared": n}


@router.post("/tasks/{task_id}/run")
def run_task(task_id: int):
    try:
        rid = caiji_runner.run_task(task_id, "manual")
        return {"ok": True, "run_id": rid}
    except Exception as e:
        raise _err(e)


@router.post("/tasks/{task_id}/stop")
def stop_task(task_id: int):
    caiji_runner.stop_task(task_id)
    return {"ok": True}


@router.post("/tasks/{task_id}/retry")
def retry_task(task_id: int):
    try:
        rid = caiji_runner.retry_failed(task_id)
        return {"ok": True, "run_id": rid}
    except Exception as e:
        raise _err(e)


@router.get("/tasks/{task_id}/runs")
def list_runs(task_id: int):
    return {"runs": db.list_caiji_runs(task_id, 30)}


@router.get("/runs/{run_id}/logs")
def run_logs(run_id: int, after: int = 0):
    return {"logs": db.list_caiji_logs(run_id, after)}
