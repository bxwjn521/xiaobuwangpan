"""电影任务 API（与剧集任务分表）"""
import json
import os

from fastapi import APIRouter, HTTPException

from .. import db, movie_transfer, tasks, task_scrape, transfer
from ..adapters.base import AuthExpired, DriveError
from ..registry import get_adapter

router = APIRouter()


def _err(e: Exception):
    if isinstance(e, AuthExpired):
        return HTTPException(401, detail={"code": "auth_expired",
                                          "message": e.message})
    if isinstance(e, DriveError):
        return HTTPException(502, detail={"code": "drive_error",
                                         "message": e.message})
    if isinstance(e, ValueError):
        return HTTPException(400, detail={"code": "bad_request",
                                         "message": str(e)})
    return HTTPException(500, detail={"code": "internal", "message": str(e)})


def _validate(payload: dict) -> dict:
    drive = (payload.get("drive") or "").strip()
    if not drive:
        raise ValueError("请选择网盘")
    get_adapter(drive)
    name = (payload.get("name") or "").strip()
    if not name:
        raise ValueError("任务名不能为空")
    share_url = (payload.get("share_url") or "").strip()
    if not share_url:
        raise ValueError("分享链接不能为空")
    raw_tf = (payload.get("target_folder") or "").strip().strip("/")
    if raw_tf and ("/" in raw_tf or "\\" in raw_tf or raw_tf in (".", "..")):
        raise ValueError("目标文件夹名无效")
    target_folder = transfer.clean_folder_name(raw_tf)
    if raw_tf and not target_folder:
        raise ValueError("目标文件夹名无效（不能只包含网盘不允许的字符）")
    download_local = bool(payload.get("download_local", True))
    local_parent = (payload.get("local_parent") or "").strip()
    if download_local:
        if not local_parent or not os.path.isdir(local_parent):
            raise ValueError("本地父目录不存在")
        if not tasks.path_allowed(local_parent):
            raise ValueError("本地父目录不在允许的挂载点内")
    media_library_guid = (payload.get("media_library_guid") or "").strip()
    save_mode = str(payload.get("save_mode") or "full").strip().lower()
    if save_mode not in ("full", "incremental"):
        save_mode = "full"
    other_enabled = bool(payload.get("other_enabled"))
    other_cloud_drive = (payload.get("other_cloud_drive") or "").strip()
    other_cloud_parent_id = str(payload.get("other_cloud_parent_id") or "0")
    other_cloud_parent_path = (payload.get("other_cloud_parent_path") or "").strip()
    if other_enabled:
        if not other_cloud_drive:
            raise ValueError("请选择跨盘转存的目标网盘")
        if other_cloud_drive == drive:
            raise ValueError("跨盘转存不能选择当前任务网盘")
        if not other_cloud_parent_path:
            raise ValueError("请选择跨盘转存的目标目录")
    movie_files = transfer._validate_movie_files(payload.get("movie_files"))
    movie_files = task_scrape.ensure_task_scrape_meta(
        {"movie_files": movie_files, "drive": drive,
         "source_id": str(payload.get("source_id") or "0")})["movie_files"]
    return {
        "name": name,
        "drive": drive,
        "share_url": share_url,
        "share_code": (payload.get("share_code") or "").strip(),
        "cloud_parent_id": str(payload.get("cloud_parent_id") or "0"),
        "cloud_parent_path": (payload.get("cloud_parent_path") or "").strip(),
        "target_folder": target_folder,
        "local_parent": local_parent,
        "download_local": 1 if download_local else 0,
        "save_mode": save_mode,
        "other_enabled": 1 if other_enabled else 0,
        "other_cloud_drive": other_cloud_drive,
        "other_cloud_parent_id": other_cloud_parent_id,
        "other_cloud_parent_path": other_cloud_parent_path,
        "other_save_mode": save_mode,
        "movie_files": json.dumps(movie_files, ensure_ascii=False),
        "media_library_guid": media_library_guid,
        "media_library_name": (payload.get("media_library_name") or "").strip(),
        **task_scrape.validate(payload, "movie"),
    }


def _run_out(r: dict | None) -> dict | None:
    return dict(r) if r else None


def _task_out(t: dict) -> dict:
    out = dict(t or {})
    runs = db.list_movie_runs(t["id"], 1)
    out["latest_run"] = _run_out(runs[0] if runs else None)
    out["link_invalid"] = transfer.is_link_invalid(out)
    if out.get("status") == "downloading" and out["latest_run"]:
        raw_ids = out["latest_run"].get("download_tasks") or []
        if isinstance(raw_ids, str):
            try:
                ids = json.loads(raw_ids or "[]")
            except Exception:
                ids = []
        else:
            ids = raw_ids
        st = db.download_tasks_finished(ids)
        done_n = sum((x.get("done_n") or (1 if x.get("done") else 0))
                     for x in st.get("items") or [])
        total_n = sum((x.get("total") if x.get("total") is not None
                       else (1 if x.get("status") else 0))
                      for x in st.get("items") or [])
        items = db.download_progress_detail(ids)
        try:
            from .. import tasks as _tasks
            sp = _tasks._aria2_speed_map()
            for it in items:
                p = os.path.join(it.get("target_dir") or "",
                                 it.get("name") or "")
                it["speed"] = int(sp.get(p) or 0) or int(it.get("speed") or 0)
        except Exception:
            pass
        out["progress"] = {"done": done_n, "total": total_n,
                           "finished": st.get("finished"), "items": items}
    else:
        out["progress"] = None
    return out


@router.get("/tasks")
def list_tasks():
    return {"tasks": [_task_out(t) for t in db.list_movie_tasks()]}


@router.post("/tasks")
def create_task(body: dict):
    try:
        fields = _validate(body)
        tid = db.create_movie_task(fields)
        if body.get("run_now"):
            from .. import queues
            queues.set_manual("movie", tid)
            movie_transfer.run_now(tid)
        return {"ok": True, "id": tid}
    except Exception as e:
        raise _err(e)


@router.get("/tasks/{task_id}")
def get_task(task_id: int):
    t = db.get_movie_task(task_id)
    if not t:
        raise HTTPException(404, detail={"code": "not_found",
                                         "message": "任务不存在"})
    return _task_out(t)


@router.put("/tasks/{task_id}")
def update_task(task_id: int, body: dict):
    t = db.get_movie_task(task_id)
    if not t:
        raise HTTPException(404, detail={"code": "not_found",
                                         "message": "任务不存在"})
    if t.get("status") in ("running", "downloading"):
        raise HTTPException(409, detail={"code": "busy",
                                         "message": "任务正在运行或等待下载"})
    try:
        fields = _validate(body)
        fields["status"] = "idle"
        fields["last_error"] = None
        fields["last_error_kind"] = None
        db.update_movie_task(task_id, **fields)
        return {"ok": True}
    except Exception as e:
        raise _err(e)


@router.delete("/tasks")
def clear_all_tasks():
    for t in db.list_movie_tasks():
        if t.get("status") in ("running", "downloading"):
            raise HTTPException(409, detail={
                "code": "busy",
                "message": "有电影任务正在运行，请先停止再清空"})
    db.clear_movie_tasks_all()
    return {"ok": True}


@router.delete("/tasks/{task_id}")
def delete_task(task_id: int):
    t = db.get_movie_task(task_id)
    if not t:
        return {"ok": True}
    if t.get("status") in ("running", "downloading"):
        raise HTTPException(409, detail={"code": "busy",
                                         "message": "任务正在运行或等待下载，请先停止"})
    # 任务终结：清掉每部电影的元信息记录、上传图和本地图片缓存
    try:
        from .. import scrape_cache, scrape_meta, scrape_override
        ids = []
        raw = t.get("movie_files") or []
        if isinstance(raw, str):
            try:
                raw = json.loads(raw or "[]")
            except Exception:
                raw = []
        for it in raw or []:
            if isinstance(it, dict):
                x = int(it.get("scrape_meta_id") or 0)
                if x:
                    ids.append(x)
        for x in set(ids):
            row = scrape_meta.get_by_id(x)
            if row:
                scrape_override.cleanup_item(row.get("override") or {})
            scrape_cache.delete(x)
        scrape_meta.delete_ids(list(set(ids)))
    except Exception:
        pass
    db.delete_movie_task_records(task_id)
    return {"ok": True}


@router.post("/tasks/{task_id}/run")
def run_task(task_id: int):
    t = db.get_movie_task(task_id)
    if not t:
        raise HTTPException(404, detail={"code": "not_found",
                                         "message": "任务不存在"})
    try:
        from .. import queues
        queues.set_manual("movie", task_id)
        rid = movie_transfer.run_now(task_id)
        return {"ok": True, "run_id": rid}
    except Exception as e:
        raise _err(e)


@router.post("/tasks/{task_id}/stop")
def stop_task(task_id: int):
    t = db.get_movie_task(task_id)
    if not t:
        raise HTTPException(404, detail={"code": "not_found",
                                         "message": "任务不存在"})
    stopped = movie_transfer.stop_run(task_id)
    return {"ok": True, "stopped": bool(stopped)}


@router.get("/tasks/{task_id}/runs")
def list_runs(task_id: int, brief: int = 0):
    rows = [_run_out(r) for r in db.list_movie_runs(task_id)]
    n = int(brief or 0)
    if n > 0:
        for r in rows[n:]:
            for k in ("scrape_json", "name_map", "download_tasks"):
                r.pop(k, None)
    return {"runs": rows}


@router.get("/runs/{run_id}/logs")
def run_logs(run_id: int, after_id: int = 0):
    run = db.get_movie_run(run_id)
    tid = run.get("task_id") if run else None
    return {"logs": db.list_movie_logs(run_id, after_id, task_id=tid)}
