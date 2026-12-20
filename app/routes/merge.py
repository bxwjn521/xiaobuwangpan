"""音轨合并中心 API"""
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from .. import merge

router = APIRouter()


class FileIn(BaseModel):
    path: str
    title: str = ""
    language: str = ""


class TrackIn(BaseModel):
    f: int = 0
    a: int = 0
    title: str = ""
    language: str = "und"


class CreateIn(BaseModel):
    files: list[FileIn]
    picture_index: int = 0
    tracks: list[TrackIn] = []
    output_dir: str = ""
    output_name: str = ""
    confirm_mismatch: bool = False


def _bad(msg: str, code: str = "bad_request"):
    raise HTTPException(400, detail={"code": code, "message": msg})


@router.get("/probe")
def probe(path: str = Query(..., description="本地文件绝对路径")):
    try:
        return merge.probe(path)
    except ValueError as e:
        _bad(str(e))
    except Exception as e:
        _bad("读取失败：%s" % e)


@router.post("/tasks")
def create(body: CreateIn):
    try:
        task = merge.create_task(
            [f.model_dump() for f in body.files],
            body.picture_index,
            [t.model_dump() for t in body.tracks],
            body.output_dir, body.output_name, body.confirm_mismatch)
        return {"task": task}
    except ValueError as e:
        _bad(str(e))
    except Exception as e:
        _bad("创建任务失败：%s" % e)


@router.get("/tasks")
def list_tasks():
    return {"tasks": merge.list_tasks()}


@router.post("/start_all")
def start_all():
    return {"started": merge.start_all()}


@router.post("/pause_all")
def pause_all():
    return {"paused": merge.pause_all()}


@router.post("/clear")
def clear():
    return {"cleared": merge.clear_tasks()}


@router.get("/tasks/{tid}")
def get_task(tid: int):
    t = merge.get_task(tid)
    if not t:
        raise HTTPException(404, detail={"code": "not_found", "message": "任务不存在"})
    return {"task": t}


@router.put("/tasks/{tid}")
def update(tid: int, body: CreateIn):
    try:
        task = merge.update_task(
            tid, [f.model_dump() for f in body.files], body.picture_index,
            [t.model_dump() for t in body.tracks], body.output_dir,
            body.output_name, body.confirm_mismatch)
        return {"task": task}
    except ValueError as e:
        _bad(str(e))
    except Exception as e:
        _bad("保存失败：%s" % e)


@router.delete("/tasks/{tid}")
def delete(tid: int):
    try:
        ok = merge.delete_task(tid)
    except ValueError as e:
        _bad(str(e))
    if not ok:
        raise HTTPException(404, detail={"code": "not_found", "message": "任务不存在"})
    return {"ok": True}


@router.post("/tasks/{tid}/start")
def start(tid: int):
    try:
        return {"task": merge.start_task(tid)}
    except ValueError as e:
        _bad(str(e))
    except Exception as e:
        _bad("开始失败：%s" % e)


@router.post("/tasks/{tid}/pause")
def pause(tid: int):
    try:
        return {"task": merge.pause_task(tid)}
    except ValueError as e:
        _bad(str(e))
    except Exception as e:
        _bad("暂停失败：%s" % e)


@router.post("/tasks/{tid}/cancel")
def cancel(tid: int):
    try:
        return {"task": merge.cancel_task(tid)}
    except ValueError as e:
        _bad(str(e))
    except Exception as e:
        _bad("取消失败：%s" % e)


# ---------------- 批量合并 ----------------

class BatchScanIn(BaseModel):
    picture_dir: str
    sub_dirs: list[str] = []
    ignore_mismatch: bool = False
    lang_overrides: dict[str, str] = {}


class BatchScanLangsIn(BaseModel):
    lang_overrides: dict[str, str] = {}


class BatchCreateIn(BaseModel):
    scan_id: str
    categories: list[dict] = []
    output_dir: str = ""
    name: str = ""


class BatchOrderIn(BaseModel):
    categories: list[dict] = []


@router.post("/batch/scan")
def batch_scan(body: BatchScanIn):
    try:
        return merge.start_scan(body.picture_dir, body.sub_dirs,
                                body.ignore_mismatch, body.lang_overrides)
    except ValueError as e:
        _bad(str(e))
    except Exception as e:
        _bad("预检启动失败：%s" % e)


@router.get("/batch/scan/{jid}")
def batch_scan_status(jid: str):
    try:
        return merge.scan_job(jid)
    except ValueError as e:
        _bad(str(e))
    except Exception as e:
        _bad("读取预检进度失败：%s" % e)


@router.post("/batch/scan/{jid}/cancel")
def batch_scan_cancel(jid: str):
    try:
        return {"cancelled": merge.cancel_scan(jid)}
    except Exception as e:
        _bad("取消失败：%s" % e)


@router.post("/batch/scan/{jid}/langs")
def batch_scan_langs(jid: str, body: BatchScanLangsIn):
    try:
        return merge.update_scan_langs(jid, body.lang_overrides)
    except ValueError as e:
        _bad(str(e))
    except Exception as e:
        _bad("指定语言失败：%s" % e)


@router.post("/batch")
def batch_create(body: BatchCreateIn):
    try:
        return {"batch": merge.create_batch(
            body.scan_id, body.categories, body.output_dir, body.name)}
    except ValueError as e:
        _bad(str(e))
    except Exception as e:
        _bad("创建批量任务失败：%s" % e)


@router.get("/batches")
def batches():
    return {"batches": merge.list_batches()}


@router.get("/batches/{bid}")
def batch_detail(bid: int):
    b = merge.get_batch(bid)
    if not b:
        raise HTTPException(404, detail={"code": "not_found", "message": "批次不存在"})
    return {"batch": b}


@router.get("/batches/{bid}/tasks")
def batch_tasks(bid: int, offset: int = Query(0, ge=0),
                limit: int = Query(0, ge=0, le=5000)):
    try:
        return merge.list_batch_tasks(bid, offset, limit)
    except ValueError as e:
        _bad(str(e))


@router.put("/batches/{bid}/order")
def batch_order(bid: int, body: BatchOrderIn):
    try:
        return {"batch": merge.update_batch_categories(bid, body.categories)}
    except ValueError as e:
        _bad(str(e))
    except Exception as e:
        _bad("保存音轨顺序失败：%s" % e)


@router.post("/batches/{bid}/start")
def batch_start(bid: int):
    try:
        return {"started": merge.start_batch(bid)}
    except ValueError as e:
        _bad(str(e))
    except Exception as e:
        _bad("开始失败：%s" % e)


@router.post("/batches/{bid}/pause")
def batch_pause(bid: int):
    try:
        return {"paused": merge.pause_batch(bid)}
    except ValueError as e:
        _bad(str(e))
    except Exception as e:
        _bad("暂停失败：%s" % e)


@router.delete("/batches/{bid}")
def batch_delete(bid: int):
    try:
        ok = merge.delete_batch(bid)
    except ValueError as e:
        _bad(str(e))
    if not ok:
        raise HTTPException(404, detail={"code": "not_found", "message": "批次不存在"})
    return {"ok": True}
