"""分享 API（P4）：解析分享链接 / 浏览分享目录 / 转存保存

分享上下文（share_ctx）由前端持有并回传，服务端不落库。
"""
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from ..registry import get_adapter
from .drive import _err

router = APIRouter()


class ResolveBody(BaseModel):
    url: str
    code: str = ""


class ListBody(BaseModel):
    drive: str
    share_ctx: dict
    folder_id: str = "0"


class SaveBody(BaseModel):
    drive: str
    share_ctx: dict
    ids: list
    target_id: str = "0"


@router.post("/{drive}/resolve")
def resolve(drive: str, body: ResolveBody):
    if not (body.url or "").strip():
        raise HTTPException(400, detail={"code": "bad_url", "message": "分享链接不能为空"})
    try:
        a = get_adapter(drive)
        ctx = a.resolve_share(body.url.strip(), body.code)
        return {"ok": True, "share_ctx": ctx}
    except KeyError:
        raise HTTPException(404, detail={"code": "unknown_drive", "message": drive})
    except NotImplementedError:
        raise HTTPException(501, detail={"code": "not_supported", "message": f"{drive} 暂不支持分享解析"})
    except Exception as e:
        raise _err(e)


@router.post("/list")
def list_share(body: ListBody):
    try:
        a = get_adapter(body.drive)
        d = a.list_share(body.share_ctx or {}, body.folder_id or "0")
        if isinstance(d, list):
            items = d
        else:
            items = d.get("items") or []
        # 各网盘 mtime 单位不一致（夸克/阿里/123 毫秒，其他多为秒），统一成毫秒
        for it in items:
            try:
                mt = int(it.get("mtime") or 0)
            except Exception:
                mt = 0
            if mt and mt < 100000000000:
                mt *= 1000
            it["mtime"] = mt
        if isinstance(d, list):
            return {"ok": True, "items": d}
        return {"ok": True, **d}
    except KeyError:
        raise HTTPException(404, detail={"code": "unknown_drive", "message": body.drive})
    except Exception as e:
        raise _err(e)


@router.post("/save")
def save_share(body: SaveBody):
    if not body.ids:
        raise HTTPException(400, detail={"code": "bad_ids", "message": "未选择要转存的内容"})
    try:
        a = get_adapter(body.drive)
        return a.save_share(body.share_ctx or {}, body.ids, body.target_id or "0")
    except KeyError:
        raise HTTPException(404, detail={"code": "unknown_drive", "message": body.drive})
    except Exception as e:
        raise _err(e)


class TemplateBody(BaseModel):
    template: str = ""


@router.get("/{drive}/template")
def get_share_template(drive: str):
    try:
        return get_adapter(drive).get_share_template()
    except KeyError:
        raise HTTPException(404, detail={"code": "unknown_drive", "message": drive})
    except NotImplementedError:
        raise HTTPException(501, detail={"code": "not_supported",
                         "message": f"{drive} 暂不支持分享模板"})
    except Exception as e:
        raise _err(e)


@router.post("/{drive}/template")
def set_share_template(drive: str, body: TemplateBody):
    try:
        return get_adapter(drive).set_share_template(body.template)
    except KeyError:
        raise HTTPException(404, detail={"code": "unknown_drive", "message": drive})
    except NotImplementedError:
        raise HTTPException(501, detail={"code": "not_supported",
                         "message": f"{drive} 暂不支持分享模板"})
    except Exception as e:
        raise _err(e)


class CreateShareBody(BaseModel):
    file_id: str
    name: str = ""
    expire_days: int = 0
    access_mode: str = "none"
    access_code: str = ""
    guest_fill: bool = False
    free_extract: bool = True
    paid: bool = False
    pay_amount: float = 0
    resource_desc: str = ""
    auto_fill_code: bool = False


class CancelSharesBody(BaseModel):
    ids: list[str] = []


@router.get("/{drive}/mine")
def my_shares(drive: str, page: int = 1, page_size: int = 50):
    try:
        return get_adapter(drive).list_my_shares(page, page_size)
    except KeyError:
        raise HTTPException(404, detail={"code": "unknown_drive", "message": drive})
    except Exception as e:
        raise _err(e)


@router.post("/{drive}/create")
def create_share(drive: str, body: CreateShareBody):
    try:
        return get_adapter(drive).create_share(
            body.file_id, body.name, body.expire_days, body.access_mode,
            body.access_code, body.guest_fill, body.free_extract,
            body.paid, body.pay_amount, body.resource_desc,
            body.auto_fill_code)
    except KeyError:
        raise HTTPException(404, detail={"code": "unknown_drive", "message": drive})
    except Exception as e:
        raise _err(e)


@router.post("/{drive}/cancel")
def cancel_shares(drive: str, body: CancelSharesBody):
    try:
        return get_adapter(drive).cancel_shares(body.ids)
    except KeyError:
        raise HTTPException(404, detail={"code": "unknown_drive", "message": drive})
    except Exception as e:
        raise _err(e)
