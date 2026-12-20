"""通用输入框历史：所有输入框各自的最近输入（程序管理，替代浏览器表单历史）"""
from __future__ import annotations

import re

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from .. import db

router = APIRouter()

_KIND_RX = re.compile(r"^[^\s]{1,80}$")


def _kind(v) -> str:
    k = str(v or "").strip()
    if not _KIND_RX.match(k):
        raise HTTPException(400, detail={"code": "bad_request",
                                         "message": "历史记录标识不合法"})
    return k


class HistoryBody(BaseModel):
    kind: str
    value: str = ""


@router.get("/history")
def get_history(kind: str, limit: int = 10):
    k = _kind(kind)
    if k == "transfer_name":
        # 任务名第一次打开时用已保存的任务名补一份，避免空下拉
        db.name_history_seed_transfer()
    return {"ok": True, "items": db.name_history_list(k, max(1, min(int(limit), 50)))}


@router.post("/history")
def add_history(body: HistoryBody):
    db.name_history_touch(_kind(body.kind), body.value)
    return {"ok": True}


@router.delete("/history")
def delete_history(kind: str, name: str = ""):
    k = _kind(kind)
    if str(name or "").strip():
        db.name_history_delete(k, name)
    else:
        db.name_history_clear(k)
    return {"ok": True}
