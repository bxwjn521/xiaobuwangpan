"""TMDB 账号配置 API"""
import os

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel
from fastapi.responses import JSONResponse

from .. import movie_meta

router = APIRouter()


@router.get("/config")
def get_config(request: Request, reveal: int = 0):
    """reveal=1 时返回明文 Key（用于眼睛按钮查看）。"""
    if reveal:
        d = movie_meta.get_settings(mask=False)
        d["revealed"] = True
        return JSONResponse(content=d,
                            headers={"Cache-Control": "no-store"})
    return movie_meta.get_settings(mask=True)


@router.post("/config")
def save_config(body: dict | None = None):
    try:
        return movie_meta.save_settings(body or {})
    except ValueError as e:
        raise HTTPException(400, detail={"code": "bad_request",
                                         "message": str(e)})


@router.post("/test")
def test_config(body: dict | None = None):
    body = body or {}
    try:
        return movie_meta.test_connection(body.get("api_key") or "",
                                          body.get("proxy"))
    except ValueError as e:
        raise HTTPException(400, detail={"code": "bad_request",
                                         "message": str(e)})


class LookupBody(BaseModel):
    query: str
    year: str = ""


@router.post("/lookup")
def lookup(body: LookupBody):
    try:
        return {"ok": True,
                "results": movie_meta.search_movies(body.query, body.year)}
    except ValueError as e:
        raise HTTPException(400, detail={"code": "bad_request",
                                         "message": str(e)})
