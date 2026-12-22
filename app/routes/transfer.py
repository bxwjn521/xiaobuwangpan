"""转存下载任务 API"""
import json
import os

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from .. import cron, db, media, task_scrape, transfer, trim_api
from ..adapters.base import AuthExpired, DriveError

router = APIRouter()


def _err(e: Exception):
    if isinstance(e, AuthExpired):
        return HTTPException(401, detail={"code": "auth_expired",
                                          "message": e.message})
    if isinstance(e, transfer.LocalDirDenied):
        return HTTPException(403, detail={
            "code": "need_auth", "message": str(e),
            "path": getattr(e, "path", ""),
            "reason": getattr(e, "reason", "denied"),
            "requestable": bool(trim_api.available())})
    if isinstance(e, DriveError):
        return HTTPException(502, detail={"code": "drive_error",
                                         "message": e.message})
    if isinstance(e, ValueError):
        return HTTPException(400, detail={"code": "bad_request",
                                         "message": str(e)})
    return HTTPException(500, detail={"code": "internal", "message": str(e)})


def _parse(raw, default):
    if raw is None or raw == "":
        return default
    if isinstance(raw, (dict, list)):
        return raw
    try:
        return json.loads(raw)
    except Exception:
        return default


def _task_out(t: dict, speed_map=None, latest_runs=None) -> dict:
    out = dict(t or {})
    out["filter"] = _parse(out.pop("filter_json", ""), {})
    out["keep_langs"] = _parse(out.get("keep_langs"), [])
    out["keep_ids"] = _parse(out.get("keep_ids"), [])
    out["force_include_ids"] = _parse(out.get("force_include_ids"), [])
    out["force_exclude_ids"] = _parse(out.get("force_exclude_ids"), [])
    out["rename_overrides"] = _parse(out.get("rename_overrides"), {})
    out["movie_files"] = _parse(out.get("movie_files"), [])
    if latest_runs is not None:
        out["latest_run"] = latest_runs.get(int(t["id"]))
    else:
        runs = db.list_transfer_runs(t["id"], 1)
        out["latest_run"] = runs[0] if runs else None
    out["link_invalid"] = transfer.is_link_invalid(out)
    out["next_run"] = transfer.next_run_for(t)
    out["progress"] = None
    if out.get("status") == "downloading" and out["latest_run"]:
        ids = _parse(out["latest_run"].get("download_tasks"), [])
        st = db.download_tasks_finished(ids)
        done_n = sum((x.get("done_n") or (1 if x.get("done") else 0))
                     for x in st.get("items") or [])
        total_n = sum((x.get("total") if x.get("total") is not None
                       else (1 if x.get("status") else 0))
                      for x in st.get("items") or [])
        items = db.download_progress_detail(ids)
        try:
            from .. import tasks as _tasks
            sp = speed_map if speed_map is not None else _tasks._aria2_speed_map()
            for it in items:
                p = os.path.join(it.get("target_dir") or "",
                                 it.get("name") or "")
                it["speed"] = int(sp.get(p) or 0) or int(it.get("speed") or 0)
        except Exception:
            pass
        out["progress"] = {"done": done_n, "total": total_n,
                           "finished": st.get("finished"), "items": items}
    return out


class MovieResolveBody(BaseModel):
    drive: str
    share_url: str
    share_code: str = ""


@router.post("/movie/resolve")
def movie_resolve(body: MovieResolveBody):
    """电影任务专用：解析分享并递归返回全部条目（含目录层级）。"""
    try:
        a = transfer.get_adapter(body.drive)
        a.ensure_auth()
        ctx = a.resolve_share(body.share_url, body.share_code or "")
        files = transfer.walk_share_tree(a, ctx)
        return {"ok": True, "files": files, "count": len(files)}
    except Exception as e:
        raise _err(e)


@router.get("/merge-mains")
def merge_mains(task_id: int = 0):
    """可选配对主任务：已启用音轨合并、角色=主 的剧集任务。"""
    out = []
    for t in db.list_transfer_tasks():
        if task_id and int(t.get("id") or 0) == int(task_id):
            continue
        if str(t.get("task_type") or "series") != "series":
            continue
        if not int(t.get("merge_enabled") or 0):
            continue
        if str(t.get("merge_role") or "") != "main":
            continue
        out.append({"id": int(t["id"]), "name": t.get("name") or "",
                    "drive": t.get("drive") or "",
                    "temp_dir": t.get("merge_output_dir") or ""})
    return {"mains": out}


@router.get("/tasks")
def list_tasks(task_type: str = ""):
    expr = transfer.get_cron()
    try:
        nxt = cron.next_run(expr, tz=transfer._tz())
    except Exception:
        nxt = None
    try:
        from .. import tasks as _tasks
        _sp = _tasks._aria2_speed_map()
    except Exception:
        _sp = {}
    tt = str(task_type or "").strip().lower()
    if tt not in ("series", "variety"):
        tt = ""
    _tasks_list = db.list_transfer_tasks(tt or None)
    try:
        _latest = db.latest_transfer_runs([t["id"] for t in _tasks_list])
    except Exception:
        _latest = {}
    return {"tasks": [_task_out(t, _sp, _latest) for t in _tasks_list],
            "counts": db.transfer_task_counts(tt or None),
            "cron": expr, "next_run": nxt}


@router.get("/tasks/{task_id}")
def get_task(task_id: int):
    t = db.get_transfer_task(task_id)
    if not t:
        raise HTTPException(404, detail={"code": "not_found",
                                         "message": "任务不存在"})
    out = _task_out(t)
    out["merge_sources"] = [_merge_source_out(x)
                            for x in db.list_merge_sources(task_id)]
    return out


def _merge_source_out(x: dict) -> dict:
    out = dict(x or {})
    out["filter"] = _parse(out.pop("filter_json", ""), {})
    for k in ("keep_langs", "keep_ids", "force_include_ids",
              "force_exclude_ids"):
        out[k] = _parse(out.get(k), [])
    out["rename_overrides"] = _parse(out.get("rename_overrides"), {})
    out.pop("task_id", None)
    return out


@router.post("/tasks")
def create_task(body: dict):
    try:
        sources = transfer.validate_merge_sources(body.get("merge_sources"))
        fields = transfer.validate_draft(body)
        fields = transfer.prepare_targets(fields)
        fields = task_scrape.ensure_task_scrape_meta(fields)
        if isinstance(fields.get("movie_files"), list):
            fields["movie_files"] = json.dumps(
                fields["movie_files"], ensure_ascii=False)
        tid = db.create_transfer_task(fields)
        db.replace_merge_sources(tid, sources)
        db.name_history_touch("transfer_name", fields.get("name") or "")
        if body.get("run_now"):
            # 与 /run 一致：空闲立即运行，队列忙则按点击顺序排队
            from .. import queues
            res = queues.start_manual_series(tid)
            return {"ok": True, "id": tid, "queued": bool(res.get("queued")),
                    "run_id": res.get("run_id")}
        return {"ok": True, "id": tid}
    except Exception as e:
        raise _err(e)


@router.put("/tasks/{task_id}")
def update_task(task_id: int, body: dict):
    t = db.get_transfer_task(task_id)
    if not t:
        raise HTTPException(404, detail={"code": "not_found",
                                         "message": "任务不存在"})
    if t.get("status") in ("running", "downloading"):
        raise HTTPException(409, detail={"code": "busy",
                                         "message": "任务正在运行或等待下载"})
    try:
        sources = transfer.validate_merge_sources(body.get("merge_sources"))
        fields = transfer.validate_draft(body, task_id=task_id)
        fields = transfer.prepare_targets(fields)
        fields = task_scrape.ensure_task_scrape_meta(fields)
        if isinstance(fields.get("movie_files"), list):
            fields["movie_files"] = json.dumps(
                fields["movie_files"], ensure_ascii=False)
        fields["status"] = "idle"
        fields["last_error"] = None
        fields["last_error_kind"] = None
        db.update_transfer_task(task_id, **fields)
        db.replace_merge_sources(task_id, sources)
        db.name_history_touch("transfer_name", fields.get("name") or "")
        return {"ok": True}
    except Exception as e:
        raise _err(e)


@router.delete("/tasks/{task_id}")
def delete_task(task_id: int):
    t = db.get_transfer_task(task_id)
    if not t:
        return {"ok": True}
    if t.get("status") in ("running", "downloading"):
        raise HTTPException(409, detail={"code": "busy",
                                         "message": "任务正在运行或等待下载，请先停止"})
    try:
        from .. import scrape_cache, scrape_meta, scrape_override
        ids = []
        mid = int(t.get("scrape_meta_id") or 0)
        if mid:
            ids.append(mid)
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
    try:
        db.detach_merge_subs(task_id)
    except Exception:
        pass
    db.delete_transfer_task_records(task_id)
    return {"ok": True}


@router.post("/tasks/{task_id}/run")
def run_task(task_id: int):
    t = db.get_transfer_task(task_id)
    if not t:
        raise HTTPException(404, detail={"code": "not_found",
                                         "message": "任务不存在"})
    try:
        from .. import queues
        res = queues.start_manual_series(task_id)
        return {"ok": True, "run_id": res.get("run_id"),
                "queued": bool(res.get("queued"))}
    except Exception as e:
        raise _err(e)


@router.post("/tasks/{task_id}/stop")
def stop_task(task_id: int):
    t = db.get_transfer_task(task_id)
    if not t:
        raise HTTPException(404, detail={"code": "not_found",
                                         "message": "任务不存在"})
    stopped = transfer.stop_run(task_id)
    return {"ok": True, "stopped": bool(stopped)}


@router.post("/tasks/{task_id}/pause")
def pause_task(task_id: int):
    t = db.get_transfer_task(task_id)
    if not t:
        raise HTTPException(404, detail={"code": "not_found",
                                         "message": "任务不存在"})
    return {"ok": True, "paused": bool(transfer.pause_run(task_id))}


@router.post("/tasks/{task_id}/resume")
def resume_task(task_id: int):
    t = db.get_transfer_task(task_id)
    if not t:
        raise HTTPException(404, detail={"code": "not_found",
                                         "message": "任务不存在"})
    return {"ok": True, "resumed": bool(transfer.resume_run(task_id))}


@router.post("/tasks/{task_id}/enable")
def enable_task(task_id: int):
    t = db.get_transfer_task(task_id)
    if not t:
        raise HTTPException(404, detail={"code": "not_found"})
    if t.get("status") in ("running", "downloading"):
        raise HTTPException(409, detail={"code": "busy",
                                         "message": "任务正在运行，请先停止"})
    # 启用/停用只切换自动调度开关，不清除上次出错信息（链接失效、媒体库刷新失败等）；
    # 链接失效的 expired 状态保留，避免“链接失效”提示被抹掉
    fields = {"enabled": 1}
    if str(t.get("status") or "") != "expired":
        fields["status"] = "idle"
    db.update_transfer_task(task_id, **fields)
    return {"ok": True}


@router.post("/tasks/{task_id}/disable")
def disable_task(task_id: int):
    t = db.get_transfer_task(task_id)
    if not t:
        raise HTTPException(404, detail={"code": "not_found"})
    # 运行中直接改 idle 不会取消本次运行，队列会立刻拉起下一个任务，
    # 造成两个任务并发；必须先停止。
    if t.get("status") in ("running", "downloading"):
        raise HTTPException(409, detail={"code": "busy",
                                         "message": "任务正在运行，请先停止"})
    fields = {"enabled": 0}
    if str(t.get("status") or "") != "expired":
        fields["status"] = "idle"
    db.update_transfer_task(task_id, **fields)
    return {"ok": True}


@router.post("/preview")
def preview(body: dict):
    try:
        return transfer.preview(body)
    except Exception as e:
        raise _err(e)


@router.post("/preview/job")
def preview_job(body: dict):
    """后台预览（大 ZIP 需要先转存再读清单，用进度接口避免前端干等）。"""
    try:
        return {"ok": True, "job_id": transfer.preview_job_start(body)}
    except Exception as e:
        raise _err(e)


@router.get("/preview/job/{job_id}/status")
def preview_job_status(job_id: str):
    st = transfer.preview_job_status(job_id)
    if not st:
        raise HTTPException(404, detail={"code": "not_found",
                                         "message": "预览任务不存在或已过期"})
    return st


@router.get("/preview/job/{job_id}/result")
def preview_job_result(job_id: str):
    try:
        return transfer.preview_job_result(job_id)
    except Exception as e:
        raise _err(e)


@router.get("/preview/job/{job_id}/stream")
def preview_job_stream(job_id: str):
    """SSE：推送预览进度，finished 后前端再取 result。"""
    import time as _time

    from fastapi.responses import StreamingResponse

    def gen():
        last = None
        idle = 0
        while True:
            st = transfer.preview_job_status(job_id)
            if not st:
                yield ("event: error\ndata: "
                       + json.dumps({"error": "job_not_found"}) + "\n\n")
                return
            payload = json.dumps(st, ensure_ascii=False)
            if payload != last:
                yield "data: " + payload + "\n\n"
                last = payload
                idle = 0
            else:
                idle += 1
                if idle % 40 == 0:
                    yield ": ping\n\n"
            if st.get("finished"):
                return
            _time.sleep(0.25)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache",
                                      "X-Accel-Buffering": "no"})

@router.post("/name_preview")
def name_preview(body: dict):
    try:
        return transfer.name_preview(body)
    except Exception as e:
        raise _err(e)

@router.post("/find_sample")
def find_sample(body: dict):
    try:
        return transfer.find_sample(body)
    except Exception as e:
        raise _err(e)


def _brief_runs(rows: list, brief: int) -> list:
    """轮询时只给最近 N 条保留刮削明细，历史记录去掉大字段。

    运行详情现在按 100ms 轮询，若不裁剪，几百条历史 run 的
    scrape_json/name_map 会每 100ms 全量传一遍。
    """
    n = int(brief or 0)
    if n > 0:
        for r in rows[n:]:
            for k in ("scrape_json", "name_map", "download_tasks"):
                r.pop(k, None)
    return rows


@router.get("/tasks/{task_id}/runs")
def task_runs(task_id: int, limit: int = 200, brief: int = 0):
    limit = max(1, min(1000, int(limit or 200)))
    return {"runs": _brief_runs(db.list_transfer_runs(task_id, limit), brief)}


@router.get("/runs/{run_id}/logs")
def run_logs(run_id: int, after_id: int = 0, limit: int = 5000):
    limit = max(1, min(2000, int(limit or 5000)))
    run = db.get_transfer_run(run_id)
    tid = run.get("task_id") if run else None
    logs = db.list_transfer_logs(run_id, after_id, limit, task_id=tid)
    for x in logs:
        x["data"] = _parse(x.get("data"), None)
    return {"logs": logs}


class NameHistoryBody(BaseModel):
    name: str = ""


@router.get("/name_history")
def get_name_history(limit: int = 10):
    db.name_history_seed_transfer()
    return {"ok": True, "items": db.name_history_list("transfer_name", limit)}


@router.post("/name_history")
def add_name_history(body: NameHistoryBody):
    db.name_history_touch("transfer_name", body.name)
    return {"ok": True}


@router.delete("/name_history")
def clear_name_history(name: str = ""):
    if str(name or "").strip():
        db.name_history_delete("transfer_name", name)
    else:
        db.name_history_clear("transfer_name")
    return {"ok": True}


class ClearBody(BaseModel):
    task_id: int | None = None
    logs_only: bool = False


@router.post("/history/clear")
def clear_history(body: ClearBody):
    if body.task_id and not body.logs_only:
        t = db.get_transfer_task(body.task_id) or {}
        if t.get("status") in ("running", "downloading"):
            raise HTTPException(409, detail={
                "code": "busy", "message": "任务正在运行，请先停止再清空历史"})
    if not body.logs_only:
        # 清空运行历史前，先清理这些运行未完成的下载记录和半成品，
        # 避免运行记录删掉后留下一堆没人引用的孤儿下载
        tids = ([body.task_id] if body.task_id
                else [x["id"] for x in db.list_transfer_tasks()])
        for tid in tids:
            for run in db.list_transfer_runs(int(tid), 1000):
                try:
                    transfer._cleanup_run_downloads(run, int(tid))
                except Exception:
                    pass
    db.clear_transfer_history(body.task_id, body.logs_only)
    return {"ok": True}


@router.get("/settings")
def get_settings():
    expr = transfer.get_cron()
    try:
        nxt = cron.next_run(expr, tz=transfer._tz())
    except Exception:
        nxt = None
    return {"cron": expr, "next_run": nxt,
            "media": media.get_settings(mask=True)}


@router.put("/settings")
def put_settings(body: dict):
    try:
        if body.get("cron") is not None:
            transfer.set_cron(body.get("cron"))
        if body.get("media") is not None:
            media.save_settings(body.get("media") or {})
        return get_settings()
    except Exception as e:
        raise _err(e)


@router.post("/media/test")
def media_test(body: dict | None = None):
    try:
        return media.test_login(body or {})
    except Exception as e:
        raise _err(e)


@router.get("/media/libraries")
def media_libraries():
    if not media.is_configured():
        return {"configured": False, "libraries": []}
    try:
        return {"configured": True, "libraries": media.list_libraries()}
    except Exception as e:
        raise _err(e)


@router.post("/media/refresh")
def media_refresh(body: dict):
    try:
        guid = (body.get("guid") or "").strip()
        local_target = (body.get("local_target") or "").strip()
        return media.refresh_library(guid, local_target)
    except Exception as e:
        raise _err(e)
