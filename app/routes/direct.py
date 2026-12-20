"""123 直链空间 API。"""
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from .. import config
from ..registry import get_adapter
from .drive import _err

router = APIRouter()


class FileBody(BaseModel):
    file_id: str


class LinksBody(BaseModel):
    ids: list[str] = []
    link_type: int = 1


def _adapter(drive: str):
    if config.resolve_type(drive) != "pan123":
        raise HTTPException(501, detail={"code": "not_supported",
                                          "message": "只有 123 网盘支持直链空间"})
    return get_adapter(drive)


@router.get("/{drive}/info")
def info(drive: str):
    try:
        return _adapter(drive).direct_link_info()
    except HTTPException:
        raise
    except Exception as e:
        raise _err(e)


@router.post("/{drive}/enable")
def enable(drive: str, body: FileBody):
    try:
        return _adapter(drive).enable_direct_link(body.file_id)
    except HTTPException:
        raise
    except Exception as e:
        raise _err(e)


@router.post("/{drive}/disable")
def disable(drive: str, body: FileBody):
    try:
        return _adapter(drive).disable_direct_link(body.file_id)
    except HTTPException:
        raise
    except Exception as e:
        raise _err(e)


@router.post("/{drive}/links")
def links(drive: str, body: LinksBody):
    try:
        return _adapter(drive).get_direct_links(body.ids, body.link_type)
    except HTTPException:
        raise
    except Exception as e:
        raise _err(e)


@router.get("/{drive}/links")
def list_links(drive: str, page: int = 1, page_size: int = 100):
    try:
        return _adapter(drive).list_direct_links(page, page_size)
    except HTTPException:
        raise
    except Exception as e:
        raise _err(e)
