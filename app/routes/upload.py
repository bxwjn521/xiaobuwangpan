"""上传 API（P8）：从 NAS 选文件/文件夹上传到网盘

- 只接受 NAS 根目录内的路径（防越界）
- 递归展开目录，按源结构记录到 upload_batches / upload_files
- 实际传输由 tasks 的上传队列执行
"""
import os
import threading
import time
from pathlib import Path

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from .. import db, tasks
from ..registry import get_adapter
from .drive import _err

router = APIRouter()

MAX_DEPTH = 32


class UploadBody(BaseModel):
    drive: str
    paths: list[str]          # NAS 上的文件或文件夹路径（可多个）
    target_id: str = "0"      # 网盘目标目录 fid
    instant: bool = True      # 是否允许秒传（仅作为后端标记/策略）


def _nas_root() -> str:
    r = str(tasks._nas_root() or "").strip()
    if not r:
        roots = tasks.allowed_roots()
        r = roots[0] if roots else ""
    if not r:
        raise HTTPException(400, detail={"code": "no_roots",
                                         "message": "尚未授权任何目录，请先在网盘管理里添加目录授权"})
    return str(Path(r).resolve())


def _safe(p: str) -> str:
    """路径校验：必须落在任一挂载点内（多挂载点白名单）"""
    rp = str(Path(p).resolve())
    if not tasks.path_allowed(rp):
        raise HTTPException(400, detail={"code": "bad_path",
                                         "message": "只能上传挂载点内的文件"})
    return rp


def _expand(base: str, _depth=0):
    """递归展开：返回 [(local_path, rel_path)]"""
    if _depth > MAX_DEPTH:
        return []
    out = []
    base_path = Path(base)
    if base_path.is_file():
        return [(str(base_path), base_path.name)]
    if not base_path.is_dir():
        return []
    for entry in sorted(base_path.iterdir()):
        if entry.name.startswith('.') or entry.is_symlink():
            continue
        if entry.is_dir():
            for sub in _expand(str(entry), _depth + 1):
                out.append((sub[0], entry.name + "/" + sub[1]))
        else:
            out.append((str(entry), entry.name))
    return out


def _walk_dirs(base: str):
    """返回目录自身及所有非隐藏子目录。"""
    out = []
    if not os.path.isdir(base):
        return out
    out.append(base)
    for root, dirs, _files in os.walk(base):
        dirs[:] = sorted(d for d in dirs
                         if not d.startswith('.')
                         and not os.path.islink(os.path.join(root, d)))
        for d in dirs:
            out.append(os.path.join(root, d))
    return out


class _JobCancelled(Exception):
    pass


def _job_check(job_id):
    st = tasks.job_status(job_id) or {}
    if st.get("cancelled"):
        raise _JobCancelled()
    while st.get("paused"):
        time.sleep(0.2)
        st = tasks.job_status(job_id) or {}
        if st.get("cancelled"):
            raise _JobCancelled()


def _drop_upload_batch(batch_id):
    if not batch_id:
        return
    try:
        c = db.get_conn()
        c.execute("DELETE FROM upload_files WHERE batch_id=?", (int(batch_id),))
        c.execute("DELETE FROM upload_tasks WHERE batch_id=?", (int(batch_id),))
        c.execute("DELETE FROM upload_dir_stats WHERE batch_id=?", (int(batch_id),))
        c.execute("DELETE FROM upload_batches WHERE id=?", (int(batch_id),))
        c.commit()
    except Exception:
        pass


def _run_upload_job(job_id, body):
    batch_id = None
    try:
        paths = []
        for raw in body.paths:
            p = _safe(raw)
            if not os.path.exists(p):
                raise ValueError(f"路径不存在：{raw}")
            paths.append(p)

        items = []
        dir_rels = set()
        dir_local = {}
        done = 0
        last = 0.0
        for p in paths:
            base = os.path.basename(p)
            if os.path.isfile(p):
                items.append((p, base))
                tasks.update_job(job_id, files=len(items), cur=base)
                continue
            for root, dirs, fnames in os.walk(p):
                dirs[:] = sorted(d for d in dirs
                                 if not d.startswith(".")
                                 and not os.path.islink(os.path.join(root, d)))
                rel_root = os.path.relpath(root, p)
                if rel_root == ".":
                    r_rel = base
                else:
                    r_rel = base + "/" + rel_root.replace(os.sep, "/")
                dir_rels.add(r_rel)
                dir_local[r_rel] = root
                for fn in sorted(fnames):
                    if fn.startswith("."):
                        continue
                    fp = os.path.join(root, fn)
                    # 软链接可能指向挂载点外（如 /etc/passwd），必须跳过
                    if os.path.islink(fp):
                        continue
                    items.append((fp, r_rel + "/" + fn))
                done += 1
                now = time.time()
                if now - last >= 0.25:
                    last = now
                    tasks.update_job(job_id, phase="scan", done=done, total=0,
                                     files=len(items), cur=r_rel)
                    _job_check(job_id)
            _job_check(job_id)

        if not items and not dir_rels:
            raise ValueError("没有可上传的文件或文件夹")

        dirs_with_files = set()
        for _lp, rel in items:
            cur = ""
            for seg in rel.split("/")[:-1]:
                cur = (cur + "/" + seg) if cur else seg
                dirs_with_files.add(cur)
        empty_dir_rels = sorted(
            [d for d in dir_rels if d not in dirs_with_files],
            key=lambda x: (x.count("/"), x))
        total = len(items) + len(empty_dir_rels)

        tasks.update_job(job_id, phase="write", done=0, total=total,
                         files=len(items), cur="写入任务")
        _job_check(job_id)

        base_dir = os.path.dirname(paths[0]) if len(body.paths) == 1 else _nas_root()
        _disp = os.path.basename(paths[0]) if len(body.paths) == 1 else f"{len(body.paths)} 个项目"
        batch_id = db.create_upload_batch(
            body.drive, base_dir, body.target_id, total,
            display_name=_disp, instant=body.instant, hold=1)
        target_root = body.target_id or "0"

        file_rows = []
        for local_path, rel in items:
            try:
                size = os.path.getsize(local_path)
            except OSError:
                size = 0
            parent_rel = "/".join(rel.split("/")[:-1])
            file_rows.append((batch_id, body.drive, rel, local_path,
                              os.path.basename(local_path), size,
                              target_root, 0, parent_rel))

        CH = 5000
        for i in range(0, len(file_rows), CH):
            db.bulk_add_upload_files(file_rows[i:i + CH], rebuild=False)
            tasks.update_job(job_id, done=min(i + CH, total), total=total,
                             cur="写入文件明细")
            _job_check(job_id)

        for n, rel in enumerate(empty_dir_rels, 1):
            parent_rel = rel.rsplit("/", 1)[0] if "/" in rel else ""
            uid = db.add_upload_file(
                batch_id, body.drive, rel, dir_local.get(rel, ""),
                rel.rsplit("/", 1)[-1], 0, remote_parent=target_root,
                is_dir=1, parent_rel=parent_rel)
            db.update_upload_file(id=uid, status="pending", progress=0.0,
                                  hash_status="hashed")
            if n % 200 == 0:
                tasks.update_job(job_id, done=len(items) + n, total=total,
                                 cur="创建空目录任务")
                _job_check(job_id)

        tasks.update_job(job_id, cur="建立目录统计")
        db.rebuild_upload_dir_stats(batch_id)
        tasks.update_job(job_id, cur="汇总上传任务")
        db.sync_upload_tasks(batch_id)
        try:
            db.release_upload_batch(batch_id)
        except Exception:
            pass
        try:
            threading.Thread(target=tasks.prewarm_upload_dirs,
                             args=(batch_id,), daemon=True,
                             name=f"upload-prewarm-{batch_id}").start()
        except Exception:
            pass
        tasks.update_job(job_id, finished=True, phase="done", done=total,
                         total=total, task_count=total, batch_id=batch_id,
                         cur="")
    except _JobCancelled:
        _drop_upload_batch(batch_id)
        tasks.update_job(job_id, finished=True, phase="cancelled", cur="")
    except Exception as e:
        _drop_upload_batch(batch_id)
        tasks.update_job(job_id, finished=True, phase="error", cur="",
                         error=f"{type(e).__name__}: {e}")


@router.post("/create_job")
def create_upload_job(body: UploadBody):
    if not body.paths:
        raise HTTPException(400, detail={"code": "bad_request", "message": "未选择文件"})
    try:
        a = get_adapter(body.drive)
        a.ensure_auth()
    except KeyError:
        raise HTTPException(404, detail={"code": "unknown_drive", "message": body.drive})
    except Exception as e:
        raise _err(e)
    for raw in body.paths:
        p = _safe(raw)
        if not os.path.exists(p):
            raise HTTPException(400, detail={"code": "not_found",
                                             "message": f"路径不存在：{raw}"})
    try:
        jid = tasks.new_job("upload", target_id=body.target_id, drive=body.drive)
    except RuntimeError as e:
        raise HTTPException(409, detail={"code": "busy", "message": str(e)})
    threading.Thread(target=_run_upload_job, args=(jid, body),
                     daemon=True, name="upload-job").start()
    return {"ok": True, "job_id": jid}


@router.post("/create")
def create_upload(body: UploadBody):
    if not body.paths:
        raise HTTPException(400, detail={"code": "bad_request", "message": "未选择文件"})
    try:
        a = get_adapter(body.drive)
        a.ensure_auth()
    except KeyError:
        raise HTTPException(404, detail={"code": "unknown_drive", "message": body.drive})
    except Exception as e:
        raise _err(e)

    # 汇总所有待传文件 + 需要创建的目录（空目录也要建出来）
    items = []          # (local_path, rel_path)
    dir_rels = set()    # 相对目标根目录的目录路径
    dir_local = {}      # rel_dir -> 本地路径
    for raw in body.paths:
        p = _safe(raw)
        if not os.path.exists(p):
            raise HTTPException(400, detail={"code": "not_found",
                                             "message": f"路径不存在：{raw}"})
        base = os.path.basename(p)
        if os.path.isdir(p):
            for local, rel in _expand(p):
                items.append((local, base + "/" + rel))
            for d in _walk_dirs(p):
                rel = os.path.relpath(d, p)
                if rel == ".":
                    r_rel = base
                else:
                    r_rel = base + "/" + rel.replace(os.sep, "/")
                dir_rels.add(r_rel)
                dir_local[r_rel] = d
        else:
            items.append((p, base))

    if not items and not dir_rels:
        raise HTTPException(400, detail={"code": "empty",
                                         "message": "没有可上传的文件或文件夹"})

    dirs_with_files = set()
    for _lp, rel in items:
        cur = ""
        for seg in rel.split("/")[:-1]:
            cur = (cur + "/" + seg) if cur else seg
            dirs_with_files.add(cur)
    # 没有文件内容的目录（包括只含空子目录的父目录）逐个作为上传任务
    empty_dir_rels = sorted(
        [d for d in dir_rels if d not in dirs_with_files],
        key=lambda x: (x.count("/"), x))

    base_dir = os.path.dirname(_safe(body.paths[0])) if len(body.paths) == 1 else _nas_root()
    if len(body.paths) == 1:
        _disp = os.path.basename(_safe(body.paths[0]))
    else:
        _disp = f"{len(body.paths)} 个项目"
    batch_id = db.create_upload_batch(body.drive, base_dir, body.target_id,
                                      len(items) + len(empty_dir_rels),
                                      display_name=_disp,
                                      instant=body.instant)

    target_root = body.target_id or "0"
    uids = []
    file_rows = []
    for local_path, rel in items:
        try:
            size = os.path.getsize(local_path)
        except OSError:
            size = 0
        parent_rel = "/".join(rel.split("/")[:-1])
        file_rows.append((batch_id, body.drive, rel, local_path,
                          os.path.basename(local_path), size,
                          target_root, 0, parent_rel))
    db.bulk_add_upload_files(file_rows)

    # 空目录作为独立上传任务：进入 pending，由上传调度逐个 mkdir。
    for rel in empty_dir_rels:
        parent_rel = rel.rsplit("/", 1)[0] if "/" in rel else ""
        uid = db.add_upload_file(
            batch_id, body.drive, rel, dir_local.get(rel, ""),
            rel.rsplit("/", 1)[-1], 0, remote_parent=target_root,
            is_dir=1, parent_rel=parent_rel)
        db.update_upload_file(id=uid, status="pending", progress=0.0,
                              hash_status="hashed")
        uids.append(uid)

    db.sync_upload_tasks(batch_id)
    try:
        threading.Thread(target=tasks.prewarm_upload_dirs,
                         args=(batch_id,), daemon=True,
                         name=f"upload-prewarm-{batch_id}").start()
    except Exception:
        pass
    print(f"[upload] batch={batch_id} files={len(items)} "
          f"empty_dirs={len(empty_dir_rels)} target={body.target_id}", flush=True)
    return {"ok": True, "batch_id": batch_id,
            "files": len(items) + len(empty_dir_rels),
            "dirs": len(dir_rels), "empty_dirs": len(empty_dir_rels),
            "ids": uids}


class EntryBody(BaseModel):
    batch_id: int
    top: str | None = None


@router.post("/pause")
def pause_entry(body: EntryBody):
    n = db.set_upload_files_status(body.batch_id, body.top, "paused",
                                   only_from=["running", "pending", "retrying"])
    return {"ok": True, "count": n}


@router.post("/resume")
def resume_entry(body: EntryBody):
    n = db.resume_upload_files(body.batch_id, body.top)
    return {"ok": True, "count": n}


@router.post("/retry")
def retry_entry(body: EntryBody):
    n = db.retry_upload_files(body.batch_id, body.top)
    return {"ok": True, "count": n}


@router.delete("/entry")
def delete_entry(batch_id: int, top: str | None = None):
    db.set_upload_files_status(batch_id, top, "paused", only_from=["running", "pending", "retrying"])
    try:
        tasks.abort_upload_entry(batch_id, top)
    except Exception:
        pass
    n = db.delete_upload_files(batch_id, top)
    return {"ok": True, "count": n}


@router.post("/task/{task_id}/pause")
def task_pause(task_id: int, top: str | None = None):
    return tasks.pause_upload_task(task_id, top)


@router.post("/task/{task_id}/resume")
def task_resume(task_id: int, top: str | None = None):
    return tasks.resume_upload_task(task_id, top)


@router.post("/task/{task_id}/retry")
def task_retry(task_id: int, top: str | None = None):
    return tasks.retry_upload_task(task_id, top)


@router.delete("/task/{task_id}")
def task_delete(task_id: int, top: str | None = None):
    return tasks.delete_upload_task(task_id, top)


@router.get("/batch/latest")
def batch_latest(drive: str | None = None):
    bid = db.latest_upload_batch(drive)
    if not bid:
        return {"batch": None}
    return _batch_payload(bid)


@router.get("/batch/{batch_id}")
def batch_get(batch_id: int):
    return _batch_payload(batch_id)


@router.get("/batch/{batch_id}/entries")
def batch_entries(batch_id: int):
    b = db.get_upload_batch(batch_id)
    if not b:
        raise HTTPException(404, detail={"code": "not_found"})
    out = []
    for f in db.list_upload_files(batch_id):
        out.append({
            "id": f["id"],
            "rel_path": f["rel_path"],
            "file_name": f["file_name"],
            "file_size": f["file_size"],
            "status": f["status"],
            "progress": f["progress"],
            "error": f["error"],
            "hash_status": f.get("hash_status"),
            "hash_error": f.get("hash_error"),
            "instant": b.get("instant"),
            "remote_id": f.get("remote_id"),
        })
    return {"batch_id": batch_id, "drive": b["drive"],
            "base_dir": b["base_dir"], "total": b["total"], "items": out}


def _batch_payload(batch_id):
    b = db.get_upload_batch(batch_id)
    if not b:
        raise HTTPException(404, detail={"code": "not_found"})
    files = db.list_upload_files(batch_id)
    counts = {"pending": 0, "running": 0, "done": 0, "failed": 0}
    total_size = 0
    done_size = 0
    for f in files:
        counts[f["status"]] = counts.get(f["status"], 0) + 1
        sz = int(f["file_size"] or 0)
        total_size += sz
        if f["status"] == "done":
            done_size += sz
        else:
            done_size += int(sz * (f["progress"] or 0) / 100.0)
    progress = round(done_size / total_size * 100, 2) if total_size else (
        100.0 if counts.get("done") and not counts.get("failed") else 0.0)
    return {"batch": b, "files": len(files), "counts": counts,
            "progress": progress, "total_size": total_size}
