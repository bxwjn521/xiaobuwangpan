"""下载任务 API"""
import json
import time
from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from ..registry import get_adapter
from .. import tasks, db, trim_api
from ..local_perm import probe_writable

router = APIRouter()


def _need_auth_detail(path: str, reason: str) -> dict:
    return {
        "code": "need_auth",
        "message": "目标目录没有写入权限：%s" % path,
        "path": path,
        "reason": reason,
        "requestable": bool(trim_api.available()),
    }


def _check_target_dir(p: str):
    if not p:
        return
    import os as _os
    rp = _os.path.realpath(str(p))
    if not _os.path.isdir(rp) or not tasks.path_allowed(rp):
        raise HTTPException(400, detail={
            "code": "bad_path", "message": "目标目录不在允许的挂载点内：%s" % p})
    ok, auth_path, reason = probe_writable(rp)
    if not ok:
        raise HTTPException(403, detail=_need_auth_detail(auth_path or rp, reason))


class TaskNode(BaseModel):
    id: str
    name: str = ""
    is_dir: bool = False
    size: int = 0


class TaskCreate(BaseModel):
    drive: str
    file_ids: list | None = None
    names: list | None = None
    target_dir: str | None = None
    # 新式：带目录信息，走「保留源目录结构」的递归下载
    nodes: list[TaskNode] | None = None
    # 本地电脑下载用的临时目录（浏览器逐个拉取，下完可删）
    temp_dir: str | None = None


class SettingsBody(BaseModel):
    download_limit_mb: int | None = None
    upload_limit_mb: int | None = None
    upload_concurrent: int | None = None
    drive: str | None = None
    drive_limit: int | None = None


@router.post("/create_job")
def create_job(body: TaskCreate):
    """建目录展开 job：立刻返回 job_id，后台并发展开，前端用 SSE 看进度"""
    if not body.nodes:
        raise HTTPException(400, detail={"code": "bad_request", "message": "nodes 为空"})
    try:
        a = get_adapter(body.drive)
        a.ensure_auth()
    except KeyError:
        raise HTTPException(404, detail={"code": "unknown_drive", "message": body.drive})
    except Exception as e:
        raise HTTPException(502, detail={"code": "drive_error", "message": str(e)})

    from .. import tasks as _t
    try:
        _check_target_dir(body.target_dir)
        jid = _t.start_tree_job(body.drive,
                                [n.model_dump() for n in body.nodes],
                                body.target_dir)
    except RuntimeError as e:
        raise HTTPException(409, detail={"code": "busy", "message": str(e)})
    return {"ok": True, "job_id": jid}


@router.post("/job/{job_id}/pause")
def job_pause(job_id: str):
    from .. import tasks as _t
    ok = _t.job_pause(job_id)
    if not ok:
        raise HTTPException(404, detail={"code": "not_found"})
    return {"ok": True}


@router.post("/job/{job_id}/resume")
def job_resume(job_id: str):
    from .. import tasks as _t
    ok = _t.job_resume(job_id)
    if not ok:
        raise HTTPException(404, detail={"code": "not_found"})
    return {"ok": True}


@router.get("/job/{job_id}/status")
def job_status(job_id: str):
    from .. import tasks as _t
    st = _t.job_status(job_id)
    if not st:
        raise HTTPException(404, detail={"code": "not_found"})
    return st


@router.post("/job/{job_id}/cancel")
def job_cancel(job_id: str):
    from .. import tasks as _t
    ok = _t.job_cancel(job_id)
    if not ok:
        raise HTTPException(404, detail={"code": "not_found"})
    return {"ok": True}


@router.get("/job/{job_id}/stream")
def job_stream(job_id: str):
    """SSE：持续推送进度，直到 finished 或连接断开"""
    import json as _json

    from .. import tasks as _t

    def gen():
        last = None
        idle = 0
        while True:
            st = _t.job_status(job_id)
            if not st:
                yield "event: error\ndata: " + _json.dumps({"error": "job_not_found"}) + "\n\n"
                return
            payload = _json.dumps(st, ensure_ascii=False)
            if payload != last:
                yield "data: " + payload + "\n\n"
                last = payload
                idle = 0
            else:
                idle += 1
                if idle % 20 == 0:
                    yield ": ping\n\n"     # 心跳，防代理断连
            if st.get("finished"):
                return
            time.sleep(0.25)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache",
                                      "X-Accel-Buffering": "no"})


@router.post("/create")
def create(body: TaskCreate):
    # 新式：nodes 走递归 + 保留目录结构
    if body.nodes:
        try:
            a = get_adapter(body.drive)
            a.ensure_auth()
        except KeyError:
            raise HTTPException(404, detail={"code": "unknown_drive", "message": body.drive})
        except Exception as e:
            raise HTTPException(502, detail={"code": "drive_error", "message": str(e)})
        try:
            _check_target_dir(body.target_dir)
            res = tasks.enqueue_tree(
                body.drive,
                [n.model_dump() for n in body.nodes],
                body.target_dir,
            )
            return {"ok": True, **res}
        except HTTPException:
            raise
        except ValueError as e:
            raise HTTPException(400, detail={"code": "bad_path", "message": str(e)})
        except Exception as e:
            raise HTTPException(500, detail={"code": "tree_failed", "message": str(e)})

    if not body.file_ids:
        raise HTTPException(400, detail={"code": "bad_request", "message": "file_ids 为空"})
    try:
        a = get_adapter(body.drive)
        a.ensure_auth()
    except KeyError:
        raise HTTPException(404, detail={"code": "unknown_drive", "message": body.drive})
    except Exception as e:
        raise HTTPException(502, detail={"code": "drive_error", "message": str(e)})

    ids = []
    names = body.names or []
    for i, fid in enumerate(body.file_ids):
        name = names[i] if i < len(names) and names[i] else f"file_{fid}"
        size = 0
        try:
            name = a.get_file_name(fid) or name
            size = a.get_file_size(fid) or 0
        except Exception:
            pass
        _check_target_dir(body.target_dir)
        ids.append(tasks.enqueue(body.drive, fid, name, size, body.target_dir))
    return {"ok": True, "task_ids": ids}


@router.get("/progress")
def progress(kind: str | None = None, group: str | None = None,
             page: int = 1, page_size: int = 15, drive: str | None = None):
    k = kind or "download"
    g = group or "running"
    return tasks.unified_tasks(k, g, page, page_size, drive)


@router.post("/cross/create")
def cross_create(body: dict):
    """文件管理器右键创建跨盘任务：每个选中项一条任务。"""
    from .. import cross_tasks
    try:
        return cross_tasks.create_tasks(
            str(body.get("source_drive") or ""),
            body.get("items") or [],
            str(body.get("target_drive") or ""),
            str(body.get("target_parent_id") or "0"),
            str(body.get("target_parent_path") or ""),
            str(body.get("conflict") or "skip"),
            local_dir=str(body.get("local_dir") or ""),
            source_parent_path=str(body.get("source_parent_path") or ""))
    except ValueError as e:
        raise HTTPException(400, detail={"code": "bad_request",
                                         "message": str(e)})


@router.post("/cross/scan")
def cross_scan(body: dict):
    """流式扫描源目录（并发 6），扫描完成后创建任务并入队。

    事件：
      start / progress{directories,files,item,item_total} / item{id,files}
      / end{ok,ids,files,truncated,reason} / error{message}
    """
    import queue as _q
    import threading as _th
    from .. import cross_tasks

    source_drive = str(body.get("source_drive") or "").strip()
    target_drive = str(body.get("target_drive") or "").strip()
    items = body.get("items") or []
    target_parent_id = str(body.get("target_parent_id") or "0")
    target_parent_path = str(body.get("target_parent_path") or "")
    conflict = str(body.get("conflict") or "skip")
    if conflict not in ("skip", "rename", "overwrite"):
        conflict = "skip"
    local_dir = str(body.get("local_dir") or "").strip()
    source_parent_path = str(body.get("source_parent_path") or "").strip()

    def gen():
        cancel = _th.Event()
        finished = False
        ids = []
        try:
            if not source_drive or not target_drive:
                raise ValueError("请选择源网盘和目标网盘")
            if source_drive == target_drive:
                raise ValueError("源网盘和目标网盘不能相同")
            src = get_adapter(source_drive)
            tgt = get_adapter(target_drive)
            src.ensure_auth()
            tgt.ensure_auth()
            hint = str(tgt.instant_probe_hint() or "")
            need_md5 = ("MD5" in hint) or (not hint)
            need_sha1 = ("SHA1" in hint) or (not hint)
            yield json.dumps({"event": "start", "items": len(items)},
                             ensure_ascii=False) + "\n"
            total_files = 0
            reasons = []
            for idx, it in enumerate(items):
                name = str(it.get("name") or "").strip()
                if not name:
                    continue
                is_dir = bool(it.get("is_dir"))
                if is_dir:
                    q = _q.Queue()

                    def _worker(folder_id=it.get("id"), nm=name):
                        try:
                            files, dirs, reason = cross_tasks.scan_folder(
                                src, folder_id, nm, need_md5, need_sha1,
                                should_cancel=cancel.is_set,
                                on_progress=lambda d, n: q.put(("p", d, n)))
                        except Exception as e:
                            q.put(("err", str(e)))
                            return
                        q.put(("done", files, dirs, reason))

                    _th.Thread(target=_worker, daemon=True).start()
                    files, reason = [], ""
                    while True:
                        try:
                            msg = q.get(timeout=1)
                        except _q.Empty:
                            if cancel.is_set():
                                return
                            continue
                        if msg[0] == "p":
                            yield json.dumps({
                                "event": "progress", "item": idx,
                                "item_total": len(items),
                                "directories": msg[1], "files": msg[2],
                            }, ensure_ascii=False) + "\n"
                            continue
                        if msg[0] == "err":
                            raise RuntimeError(msg[1])
                        files, _dirs, reason = msg[1], msg[2], msg[3]
                        break
                    if cancel.is_set() or reason == "cancelled":
                        return
                    if reason:
                        reasons.append(reason)
                    tid = cross_tasks.create_scanned_task(
                        name, source_drive, target_drive, target_parent_id,
                        target_parent_path, conflict, True,
                        it.get("id"), files, reason=reason,
                        local_dir=local_dir,
                        source_parent_path=source_parent_path)
                    ids.append(tid)
                    total_files += len(files)
                else:
                    md5, sha1 = cross_tasks._hash_for(
                        src, it, need_md5, need_sha1)
                    tid = cross_tasks.create_scanned_task(
                        name, source_drive, target_drive, target_parent_id,
                        target_parent_path, conflict, False,
                        it.get("id"), [{
                            "source_file_id": str(it.get("id") or ""),
                            "rel_path": name, "name": name,
                            "size": int(it.get("size") or 0),
                            "is_dir": False, "md5": md5, "sha1": sha1,
                        }], local_dir=local_dir,
                        source_parent_path=source_parent_path)
                    ids.append(tid)
                    total_files += 1
                yield json.dumps({"event": "item", "item": idx,
                                  "id": tid}, ensure_ascii=False) + "\n"
            cross_tasks.wake()
            finished = True
            yield json.dumps({
                "event": "end", "ok": True, "ids": ids, "files": total_files,
                "truncated": bool(reasons), "reason": "；".join(reasons),
            }, ensure_ascii=False) + "\n"
        except Exception as e:
            try:
                yield json.dumps({"event": "error",
                                  "message": str(e)}, ensure_ascii=False) + "\n"
            except Exception:
                pass
        finally:
            cancel.set()
            if not finished and ids:
                # 浏览器中途断开/用户终止：回滚本次已创建的跨盘任务
                for _tid in ids:
                    try:
                        cross_tasks.delete(_tid)
                    except Exception:
                        pass

    return StreamingResponse(gen(), media_type="application/x-ndjson")


def _cross_requeue(task_id: int):
    from .. import cross_tasks
    t = db.get_cross_task(task_id) or {}
    if (t.get("status") or "") in ("done", "failed", "paused"):
        db.update_cross_task(task_id, status="pending", error=None,
                             finished_at=None)
    db.refresh_cross_counts(task_id)
    cross_tasks.wake()


@router.post("/cross/{task_id}/file/{file_id}/{act}")
def cross_file_action(task_id: int, file_id: int, act: str):
    if act == "pause":
        db.set_cross_file_status(task_id, file_id, "paused")
    elif act == "resume":
        db.set_cross_file_status(task_id, file_id, "pending")
    elif act == "retry":
        # 失败 / 跳过 / 暂停 → 重新排队（并清掉旧的进度/大小）
        db.retry_cross_files(task_id, file_ids=[file_id])
    else:
        raise HTTPException(404, detail={"code": "not_found",
                                         "message": "未知操作"})
    _cross_requeue(task_id)
    return {"ok": True}


@router.delete("/cross/{task_id}/file/{file_id}")
def cross_file_delete(task_id: int, file_id: int):
    db.delete_cross_files(task_id, file_ids=[file_id])
    _cross_requeue(task_id)
    return {"ok": True}


@router.post("/cross/{task_id}/folder/{act}")
def cross_folder_action(task_id: int, act: str, rel: str = ""):
    if not rel:
        raise HTTPException(400, detail={"code": "bad_request",
                                         "message": "缺少目录路径"})
    if act == "pause":
        db.pause_cross_files(task_id, rel)
    elif act == "resume":
        db.resume_cross_files(task_id, rel)
    elif act == "retry":
        db.retry_cross_files(task_id, rel=rel)
    else:
        raise HTTPException(404, detail={"code": "not_found",
                                         "message": "未知操作"})
    _cross_requeue(task_id)
    return {"ok": True}


@router.delete("/cross/{task_id}/folder")
def cross_folder_delete(task_id: int, rel: str = ""):
    if not rel:
        raise HTTPException(400, detail={"code": "bad_request",
                                         "message": "缺少目录路径"})
    db.delete_cross_files(task_id, rel=rel)
    _cross_requeue(task_id)
    return {"ok": True}


@router.get("/cross/{task_id}/tree")
def cross_tree(task_id: int, group: str = "all"):
    from .. import cross_tasks
    return cross_tasks.tree(task_id)


@router.get("/cross/{task_id}/dir")
def cross_dir(task_id: int, rel: str = "", group: str = "all"):
    from .. import cross_tasks
    return cross_tasks.dir_children(task_id, rel, group)


@router.get("/cross/{task_id}/children")
def cross_children(task_id: int, group: str = "all", rels: str | None = None):
    from .. import cross_tasks
    try:
        rel_list = json.loads(rels) if rels else ["__root__"]
        if not isinstance(rel_list, list):
            rel_list = ["__root__"]
    except Exception:
        rel_list = ["__root__"]
    return cross_tasks.children(task_id, rel_list, group)


@router.get("/cross/instant-matrix")
def cross_instant_matrix():
    """跨盘秒传能力表：来源能提供什么 / 目标要求什么 / 组合是否支持。"""
    from .. import cross_tasks
    return cross_tasks.instant_matrix()


@router.get("/cross/settings")
def cross_settings():
    from .. import cross_tasks
    return {"cross_down_limit_mb": cross_tasks.down_limit_mb(),
            "cross_up_limit_mb": cross_tasks.up_limit_mb(),
            "cross_limit_mb": cross_tasks.down_limit_mb()}


class CrossSettingsBody(BaseModel):
    down_limit_mb: int | None = None
    up_limit_mb: int | None = None
    limit_mb: int | None = None  # 兼容旧前端：同时设置上下行


@router.post("/cross/settings")
def cross_settings_set(body: CrossSettingsBody):
    from .. import cross_tasks
    down = body.down_limit_mb if body.down_limit_mb is not None else body.limit_mb
    up = body.up_limit_mb if body.up_limit_mb is not None else body.limit_mb
    out = cross_tasks.set_limits(down=down, up=up)
    return {"ok": True, **out,
            "cross_limit_mb": out["cross_down_limit_mb"]}


@router.post("/cross/{task_id}/{act}")
def cross_action(task_id: int, act: str):
    from .. import cross_tasks
    try:
        if act == "pause":
            cross_tasks.pause(task_id)
        elif act == "resume":
            cross_tasks.resume(task_id)
        elif act == "retry":
            cross_tasks.retry(task_id)
        else:
            raise HTTPException(404, detail={"code": "not_found",
                                             "message": "未知操作"})
    except ValueError as e:
        raise HTTPException(409, detail={"code": "busy", "message": str(e)})
    return {"ok": True}


@router.delete("/cross/{task_id}")
def cross_delete(task_id: int):
    from .. import cross_tasks
    cross_tasks.delete(task_id)
    return {"ok": True}


@router.get("/upload/{task_id}/tree")
def upload_tree(task_id: int, group: str = "all"):
    """展开上传任务树（任务 id 来自 upload_tasks）。"""
    return tasks.upload_task_detail(task_id, group)


@router.get("/upload/{task_id}/dir")
def upload_dir(task_id: int, rel: str = "", group: str = "running"):
    """上传树懒加载：只返回某个目录的直接子项。"""
    return tasks.upload_task_dir(task_id, rel, group)


@router.get("/upload/{task_id}/children")
def upload_children(task_id: int, group: str = "running",
                    rels: str | None = None):
    """上传树轻量轮询：只返回已展开目录的直接子项。"""
    try:
        rel_list = json.loads(rels) if rels else ["__root__"]
        if not isinstance(rel_list, list):
            rel_list = ["__root__"]
    except Exception:
        rel_list = ["__root__"]
    return tasks.upload_task_children(task_id, rel_list, group)


@router.get("/download/{task_id}/tree")
def download_tree(task_id: int, group: str = "all"):
    """展开一个文件夹任务的目录树（含每层聚合进度）

    group=running/done/failed 时只保留该状态的文件与目录分支。
    """
    return tasks.download_task_detail(task_id, group)


@router.get("/download/{task_id}/dir")
def download_dir(task_id: int, rel: str = "", group: str = "all"):
    """懒加载：只取某个目录的直接子项（不构建整棵树）"""
    tasks.clear_dir_cache(task_id)
    return tasks.directory_children(task_id, rel, group)


@router.get("/download/{task_id}/colors")
def download_colors(task_id: int, group: str = "running", rows: str = ""):
    """快速目录/文件颜色：只查可见行的状态，不扫描子文件"""
    return tasks.task_dir_colors(task_id, group, rows)


@router.get("/download/{task_id}/children")
def download_children(task_id: int, group: str = "all", rels: str = ""):
    """轻量：取已加载目录的直接子项状态（子树轮询用）"""
    return tasks.task_children_state(task_id, group, rels)


@router.get("/root")
def get_root():
    return {"root": tasks.download_root(), "nas_root": tasks._nas_root()}


class RootBody(BaseModel):
    path: str


@router.post("/root")
def set_root(body: RootBody):
    _check_target_dir(body.path)
    tasks.set_download_root(body.path)
    return {"ok": True, "root": body.path}


@router.post("/settings")
def settings(body: SettingsBody):
    return tasks.apply_settings(
        download_limit_mb=body.download_limit_mb,
        upload_limit_mb=body.upload_limit_mb,
        upload_concurrent=body.upload_concurrent,
        drive=body.drive, drive_limit=body.drive_limit)


@router.post("/{task_id}/pause")
def pause(task_id: int):
    t = db.get_task(task_id)
    if not t:
        raise HTTPException(404, detail={"code": "not_found"})
    tasks.reset_slow_state(task_id)
    # 夸克分块下载线程先停掉；已完成的块和位图保留，恢复时续传
    try:
        from .. import quark_dl
        quark_dl.stop(task_id)
    except Exception:
        pass
    full = ""
    if t.get("target_dir") and t.get("file_name"):
        full = str(Path(t["target_dir"]) / t["file_name"])
    # 按路径找出 aria2 里所有同路径条目（含 gid 已变的孤儿）再暂停。
    # 老逻辑只 pause 数据库里的 gid，aria2 重启换 gid 后会“前台停了后台还在下”。
    gids = []
    if full:
        try:
            gids = tasks._aria2_gids_by_paths({full}, 2000)
        except Exception:
            gids = []
    from .. import aria2
    if gids:
        aria2.pause_many(gids)
    # 无论 aria2 里有没有真实条目，数据库都必须立刻进入 paused，
    # 否则调度器会把它当成 running 继续排队/重新下。
    db.update_task(task_id, status="paused", speed=0,
                   gid=(gids[0] if gids else None),
                   pause_reason="user",
                   queue_boost=0, queue_deferred=0,
                   slow_resign_count=0, slow_defer_count=0, slow_defer_at=0)
    try:
        tasks._note_task_status(t, "paused")
    except Exception:
        pass
    try:
        tasks._live_speed_clear({full} if full else set())
    except Exception:
        pass
    return {"ok": True}


@router.post("/{task_id}/resume")
def resume(task_id: int):
    """恢复任务：一律换链重下，不复用旧 gid。

    暂停很久后 aria2 内存里的直链早已过期，unpause 只会 412。
    改为：移除 aria2 旧任务 → 置 pending → 调度器重新签发链接，
    aria2 靠 .aria2 控制文件续传，已下载分片不丢。
    """
    t = db.get_task(task_id)
    if not t:
        raise HTTPException(404, detail={"code": "not_found"})
    if t["status"] not in ("paused", "failed", "pending", "running"):
        raise HTTPException(400, detail={"code": "bad_state", "message": t["status"]})

    # 夸克分块下载：先停线程，再按原逻辑重新取链；位图续传，已完成块不重下
    try:
        from .. import quark_dl
        quark_dl.stop(task_id)
    except Exception:
        pass

    from .. import aria2
    gid = t.get("gid")
    if gid:
        # 先 pause 让 aria2 把进度写回 .aria2，再移除，保证续传点完整
        try:
            aria2.pause(gid)
        except Exception:
            pass
        import time as _t
        _t.sleep(0.6)
        try:
            aria2.remove(gid)
        except Exception:
            pass

    tasks.reset_slow_state(task_id)
    db.update_task(task_id, status="pending", gid=None, error=None,
                   speed=0, link_retry=0, pause_reason=None,
                   queue_boost=0, queue_deferred=0,
                   slow_resign_count=0, slow_defer_count=0, slow_defer_at=0)
    try:
        tasks._note_task_status(t, "pending")
    except Exception:
        pass
    return {"ok": True, "relinked": True}


@router.post("/{task_id}/retry")
def retry(task_id: int):
    """失败任务重试：清掉残片和 .aria2 后按原队列位置重新入队。"""
    t = db.get_task(task_id)
    if not t:
        raise HTTPException(404, detail={"code": "not_found"})
    if int(t.get("is_dir") or 0) == 1:
        return tasks.folder_retry(task_id, "")
    return tasks.retry_task(task_id)


@router.post("/{task_id}/redownload")
def redownload(task_id: int, rel: str = ""):
    """已完成任务重新下载：删已下载文件，就地重置为进行中（保持原队列）。"""
    return tasks.redownload_task_scoped(task_id, rel)


@router.post("/{task_id}/retry_scan")
def retry_scan(task_id: int):
    """补扫该父任务下上次扫描失败的目录。"""
    try:
        return tasks.start_rescan_job(task_id)
    except KeyError:
        raise HTTPException(404, detail={"code": "not_found",
                                        "message": "任务不存在"})
    except RuntimeError as e:
        raise HTTPException(409, detail={"code": "busy", "message": str(e)})
    except ValueError as e:
        raise HTTPException(400, detail={"code": "bad_state", "message": str(e)})


@router.post("/{task_id}/folder/pause")
def folder_pause(task_id: int, rel: str = ""):
    """暂停该顶层文件夹任务下，rel 子文件夹（留空=全部）里的所有下载任务。"""
    return tasks.folder_pause(task_id, rel)


@router.post("/{task_id}/folder/resume")
def folder_resume(task_id: int, rel: str = ""):
    """开始该顶层文件夹任务下，rel 子文件夹（留空=全部）里的所有未完成任务。"""
    return tasks.folder_resume(task_id, rel)


@router.post("/{task_id}/folder/retry")
def folder_retry(task_id: int, rel: str = ""):
    """重试该文件夹子树下所有失败任务（清残片后重新入队，位置不变）。"""
    return tasks.folder_retry(task_id, rel)


@router.delete("/{task_id}/folder/delete")
def folder_delete(task_id: int, rel: str = "", scope: str = "running",
                  remove_files: bool = False):
    """删除文件夹/子文件夹项目；文件处理对齐对应子标签的清空规则。"""
    if not db.get_task(task_id):
        raise HTTPException(404, detail={"code": "not_found",
                                         "message": "任务不存在"})
    try:
        return tasks.folder_delete_scoped(task_id, rel, scope=scope,
                                          remove_files=remove_files)
    except ValueError as e:
        raise HTTPException(400, detail={"code": "bad_path",
                                         "message": str(e)})


@router.post("/batch/start_all")
def batch_start_all(kind: str = "download"):
    """全部开始：pending/paused/failed → 排队；并行数以外自动等待"""
    return tasks.start_all(kind)


@router.post("/batch/pause_all")
def batch_pause_all(kind: str = "download"):
    """全部暂停"""
    return tasks.pause_all(kind)


@router.post("/batch/retry_all")
def batch_retry_all(kind: str = "download"):
    """全部重试：重试当前类型下所有失败任务"""
    return tasks.retry_all_failed(kind)


def _clear_upload(sts):
    """清空上传记录，并立即重建 upload_tasks 聚合缓存。

    upload_tasks 是 upload_files 的聚合表，_upload_view 有 5 秒同步节流。
    清空如果只删 upload_files，前端强刷会在节流窗口内读到旧的任务列表，
    表现就是「点清空后列表没变化，刷新页面才消失」。
    """
    removed = db.batch_delete("upload", sts)
    try:
        db.sync_upload_tasks()
    except Exception:
        pass
    try:
        from .. import tasks as _tasks
        _tasks._last_upload_task_sync = 0.0
    except Exception:
        pass
    return removed


@router.delete("/clear")
def clear(kind: str = "all", status: str = "all"):
    """清空记录（按子标签语义）

      done    → 只删记录，已完成文件保留
      failed  → 删记录 + 半成品 + .aria2
      running → 删记录 + 半成品，停止 aria2 并清 session，防止后台继续/孤儿
    """
    from .. import tasks as _tasks

    k = None if kind == "all" else kind

    # 跨盘：只删记录和缓存，不删云端文件
    if k == "cross":
        from .. import cross_tasks
        if status == "all":
            ids = [t["id"] for t in db.list_cross_tasks()]
        else:
            want = ("done",) if status == "done" else ("failed",) if status == "failed" else ("pending", "running", "paused")
            ids = [t["id"] for t in db.list_cross_tasks()
                   if (t.get("status") or "") in want]
        for tid in ids:
            cross_tasks.delete(tid)
        return {"ok": True, "removed": len(ids)}

    # 上传：只删记录（不涉及落盘文件）
    if k == "upload":
        if status == "done":
            sts = ("done",)
        elif status == "failed":
            sts = ("failed",)
        elif status == "running":
            sts = ("pending", "hashing", "running", "paused", "retrying")
        else:
            sts = None
        # 删 running/all 前先暂停并中止在途上传/分片，否则上传线程会继续写云端，
        # 而 UI 记录和 mp_state 已被删掉，既无法续传也无法清理。
        if sts is None or status == "running":
            _live_sts = ("running", "hashing", "pending", "retrying")
            try:
                c = db.get_conn()
                ph = ",".join("?" * len(_live_sts))
                bids = [r[0] for r in c.execute(
                    "SELECT DISTINCT batch_id FROM upload_files "
                    "WHERE batch_id IS NOT NULL AND status IN (" + ph + ")",
                    _live_sts).fetchall()]
                for bid in bids:
                    db.set_upload_files_status(int(bid), None, "paused",
                                               only_from=list(_live_sts))
                    try:
                        _tasks.abort_upload_entry(int(bid))
                    except Exception:
                        pass
            except Exception:
                pass
        return {"ok": True, "removed": _clear_upload(sts)}

    # 下载：只针对普通文件任务（is_dir=0）；文件夹任务在子任务清空后单独回收
    if status == "done":
        sts = ("done",)
    elif status == "failed":
        sts = ("failed",)
    elif status == "running":
        sts = ("running", "queueing", "retrying", "pending", "paused")
    else:
        sts = None

    rows = [r for r in db.list_tasks(status=None, limit=1000000)
            if (r.get("kind") or "download") == "download"
            and int(r.get("is_dir") or 0) == 0
            and (r.get("origin") or "") != "transfer"
            and (sts is None or (r.get("status") or "") in sts)]
    ids = [r["id"] for r in rows]

    # 记录这些任务所属的父文件夹（删除子任务后再判断文件夹是否已空）
    parent_ids = set()
    if ids:
        try:
            c = db.get_conn()
            for i in range(0, len(ids), 500):
                chunk = ids[i:i + 500]
                ph = ",".join("?" * len(chunk))
                for (pid,) in c.execute(
                        "SELECT DISTINCT parent_task_id FROM download_files "
                        "WHERE task_id IN (" + ph + ") AND parent_task_id IS NOT NULL",
                        chunk):
                    parent_ids.add(pid)
        except Exception:
            pass

    paths = set()
    for r in rows:
        if r.get("target_dir") and r.get("file_name"):
            paths.add(str(Path(r["target_dir"]) / r["file_name"]))

    # 进度账本：已完成清空=只删记录；进行中/失败清空=从未添加
    _mode = "record_done" if status == "done" else (
        "never" if status in ("running", "failed") else None)
    for r in rows:
        try:
            _m = _mode or ("record_done"
                           if (r.get("status") or "") == "done" else "never")
            _tasks._stats_note_leaf_deleted(r["id"], _m)
        except Exception:
            pass

    for _tid in ids:
        try:
            _tasks.reset_slow_state(_tid)
        except Exception:
            pass

    if sts is None:
        # 全部：删记录 + 停 aria2 + 删半成品（已完成文件保留）
        n = db.delete_task_rows(ids)
        # 只移除本次删除任务自己的 aria2 条目；全局 pauseAll + wipe_session
        # 会连隐藏的转存/电影下载一起打断，且它们不在本次删除范围内。
        try:
            _tasks._remove_aria2_by_paths(paths)
        except Exception:
            pass
        for r in rows:
            if (r.get("status") or "") == "done":
                continue
            try:
                _tasks.cleanup_task_files(r, remove_partial=True)
            except Exception:
                pass
    elif status == "running":
        # 先删记录，阻断调度器 / 在途 _run_task 再次入队
        n = db.delete_task_rows(ids)
        try:
            _tasks._remove_aria2_by_paths(paths)
        except Exception:
            pass
        for r in rows:
            try:
                _tasks.cleanup_task_files(r, remove_partial=True)
            except Exception:
                pass
    elif status == "failed":
        # 先移除 aria2 里可能残留的同路径条目，再删记录/文件
        try:
            _tasks._remove_aria2_by_paths(paths)
        except Exception:
            pass
        n = db.delete_task_rows(ids)
        for r in rows:
            try:
                _tasks.cleanup_task_files(r, remove_partial=True)
            except Exception:
                pass
    else:  # done：只删记录，已完成文件保留，不动 aria2
        n = db.delete_task_rows(ids)

    # 回收已经没有任何文件子任务的文件夹记录（只删记录，文件按上面的规则处理过）
    for pid in parent_ids:
        try:
            c = db.get_conn()
            left = c.execute(
                "SELECT COUNT(*) FROM download_files "
                "WHERE parent_task_id=? AND COALESCE(is_dir,0)=0 AND task_id IS NOT NULL",
                (pid,)).fetchone()[0]
            if left:
                continue
            fids = [r[0] for r in c.execute(
                "SELECT id FROM download_files WHERE parent_task_id=?", (pid,))]
            if fids:
                db.delete_download_files(fids)
            db.delete_tasks([pid])
            try:
                db.folder_stats_delete(pid)
            except Exception:
                pass
            try:
                c2 = db.get_conn()
                c2.execute("DELETE FROM folder_status WHERE task_id=?", (pid,))
                c2.commit()
            except Exception:
                pass
        except Exception:
            pass
    # 仍存在的父任务：重建状态计数
    for pid in parent_ids:
        if db.get_task(pid):
            try:
                _tasks._rebuild_folder_status(pid)
            except Exception:
                pass

    return {"ok": True, "removed": n}


@router.delete("/{task_id}")
def remove(task_id: int, scope: str = "running", remove_files: bool = False):
    from .. import tasks as _tasks
    t = db.get_task(task_id)
    if not t:
        raise HTTPException(404, detail={"code": "not_found"})
    if int(t.get("is_dir") or 0) == 1:
        return _tasks.folder_delete_scoped(task_id, "", scope=scope or "running",
                                           remove_files=remove_files)
    return _tasks.delete_task_scoped(task_id, scope=scope or "running",
                                     remove_files=remove_files)



