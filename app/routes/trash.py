"""网盘回收站 API。"""
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from ..registry import get_adapter
from .drive import _err

router = APIRouter()


class IdsBody(BaseModel):
    ids: list[str] = []


@router.get("/{drive}")
def list_trash(drive: str, page: int = 1, page_size: int = 50):
    try:
        return get_adapter(drive).list_trash(page, page_size)
    except KeyError:
        raise HTTPException(404, detail={"code": "unknown_drive", "message": drive})
    except Exception as e:
        raise _err(e)


@router.post("/{drive}/restore")
def restore_trash(drive: str, body: IdsBody):
    try:
        return get_adapter(drive).restore_trash(body.ids)
    except KeyError:
        raise HTTPException(404, detail={"code": "unknown_drive", "message": drive})
    except Exception as e:
        raise _err(e)


@router.post("/{drive}/purge")
def purge_trash(drive: str, body: IdsBody):
    try:
        return get_adapter(drive).purge_trash(body.ids)
    except KeyError:
        raise HTTPException(404, detail={"code": "unknown_drive", "message": drive})
    except Exception as e:
        raise _err(e)


@router.post("/{drive}/empty")
def empty_trash(drive: str):
    try:
        return get_adapter(drive).empty_trash()
    except KeyError:
        raise HTTPException(404, detail={"code": "unknown_drive", "message": drive})
    except Exception as e:
        raise _err(e)
