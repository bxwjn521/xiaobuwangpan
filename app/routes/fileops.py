"""网盘写操作 API（P9）：新建文件夹 / 重命名 / 移动 / 复制 / 删除"""
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from ..registry import get_adapter
from .drive import _err

router = APIRouter()


class MkdirBody(BaseModel):
    parent_id: str = "0"
    name: str


class RenameBody(BaseModel):
    file_id: str
    new_name: str


class OpBody(BaseModel):
    ids: list[str]
    target_id: str = "0"
    parent_id: str = "0"   # 删除时：这些文件当前所在的父目录


@router.post("/{drive}/mkdir")
def mkdir(drive: str, body: MkdirBody):
    name = (body.name or "").strip()
    if not name:
        raise HTTPException(400, detail={"code": "bad_name", "message": "名称不能为空"})
    try:
        a = get_adapter(drive)
        fid = a.mkdir(body.parent_id or "0", name)
        return {"ok": True, "id": fid, "name": name}
    except KeyError:
        raise HTTPException(404, detail={"code": "unknown_drive", "message": drive})
    except Exception as e:
        raise _err(e)


@router.post("/{drive}/rename")
def rename(drive: str, body: RenameBody):
    name = (body.new_name or "").strip()
    if not name:
        raise HTTPException(400, detail={"code": "bad_name", "message": "名称不能为空"})
    try:
        a = get_adapter(drive)
        a.rename(body.file_id, name)
        return {"ok": True}
    except KeyError:
        raise HTTPException(404, detail={"code": "unknown_drive", "message": drive})
    except Exception as e:
        raise _err(e)


@router.post("/{drive}/move")
def move(drive: str, body: OpBody):
    if not body.ids:
        raise HTTPException(400, detail={"code": "bad_ids", "message": "未选择文件"})
    try:
        a = get_adapter(drive)
        r = a.move(body.ids, body.target_id or "0")
        if isinstance(r, dict):
            n = r.get("moved", len(body.ids) - len(r.get("failed") or []))
            return {"ok": True, "count": n, "failed": r.get("failed") or []}
        return {"ok": True, "count": len(body.ids), "failed": []}
    except KeyError:
        raise HTTPException(404, detail={"code": "unknown_drive", "message": drive})
    except Exception as e:
        raise _err(e)


@router.post("/{drive}/copy")
def copy(drive: str, body: OpBody):
    if not body.ids:
        raise HTTPException(400, detail={"code": "bad_ids", "message": "未选择文件"})
    try:
        a = get_adapter(drive)
        r = a.copy(body.ids, body.target_id or "0")
        if isinstance(r, dict):
            n = r.get("copied", len(body.ids) - len(r.get("failed") or []))
            return {"ok": True, "count": n, "failed": r.get("failed") or []}
        return {"ok": True, "count": len(body.ids), "failed": []}
    except KeyError:
        raise HTTPException(404, detail={"code": "unknown_drive", "message": drive})
    except Exception as e:
        raise _err(e)


@router.post("/{drive}/delete")
def delete(drive: str, body: OpBody):
    if not body.ids:
        raise HTTPException(400, detail={"code": "bad_ids", "message": "未选择文件"})
    try:
        a = get_adapter(drive)
        a.delete(body.ids, body.parent_id or "0")
        return {"ok": True, "count": len(body.ids)}
    except KeyError:
        raise HTTPException(404, detail={"code": "unknown_drive", "message": drive})
    except Exception as e:
        raise _err(e)
