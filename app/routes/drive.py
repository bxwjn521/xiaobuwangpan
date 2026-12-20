"""文件管理器 API：列目录 / 登录 / 重置缓存"""
import os

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from .. import signin
from .. import config
from ..registry import get_adapter, list_account_drives, list_drives
from ..adapters.base import AuthExpired, DriveError

router = APIRouter()


def _is_local(request: Request) -> bool:
    # 设置页默认回显已保存凭证（按产品要求）；不再做本机/反代判断。
    return True


def _err(e: Exception):
    if isinstance(e, AuthExpired):
        return HTTPException(401, detail={"code": "auth_expired",
                                          "drive": e.drive,
                                          "message": e.message})
    if isinstance(e, DriveError):
        return HTTPException(502, detail={"code": "drive_error",
                                          "drive": e.drive,
                                          "message": e.message})
    return HTTPException(500, detail={"code": "internal", "message": str(e)})


@router.get("/drives")
def drives():
    return {"drives": list_drives(), "accounts": list_account_drives()}


@router.get("/{drive}/list")
def list_dir(drive: str, folder_id: str = "0"):
    try:
        a = get_adapter(drive)
        return {"folder_id": folder_id, "items": a.list_dir(folder_id)}
    except KeyError:
        raise HTTPException(404, detail={"code": "unknown_drive", "message": drive})
    except Exception as e:
        raise _err(e)


@router.get("/{drive}/credentials")
def get_credentials(drive: str, request: Request):
    """返回 123 已保存的账号密码，供设置页回显。"""
    if config.resolve_type(drive) != "pan123":
        raise HTTPException(400, detail={"code": "not_supported", "message": drive})
    if not _is_local(request):
        return {"passport": "", "password": "", "masked": True}
    data = config.get_drive(drive) or {}
    return {"passport": data.get("passport") or "",
            "password": data.get("password") or ""}


@router.get("/{drive}/cookie")
def get_cookie(drive: str, request: Request):
    """返回已保存的 Cookie，供设置页回显。"""
    try:
        get_adapter(drive)
    except KeyError:
        raise HTTPException(404, detail={"code": "unknown_drive", "message": drive})
    if not _is_local(request):
        return {"cookie": "", "masked": True}
    data = config.get_drive(drive) or {}
    return {"cookie": data.get("cookie") or ""}


@router.get("/{drive}/resolve")
def resolve_path(drive: str, path: str = "/"):
    try:
        a = get_adapter(drive)
        fn = getattr(a, "resolve_path", None)
        if not fn:
            raise HTTPException(400, detail={"code": "not_supported",
                                             "message": "该网盘暂不支持路径解析"})
        return fn(path)
    except KeyError:
        raise HTTPException(404, detail={"code": "unknown_drive", "message": drive})
    except HTTPException:
        raise
    except Exception as e:
        raise _err(e)


@router.get("/{drive}/search")
def search_dir(drive: str, q: str = "", folder_id: str = "0",
               page: int = 1, limit: int = 100,
               scope: str = "current", cursor: str = ""):
    try:
        a = get_adapter(drive)
        fn = getattr(a, "search", None)
        if not fn:
            raise HTTPException(400, detail={"code": "not_supported",
                                             "message": "该网盘暂不支持搜索"})
        scope = "all" if str(scope or "").lower() == "all" else "current"
        return fn(q, folder_id, page, limit, scope=scope, cursor=cursor)
    except KeyError:
        raise HTTPException(404, detail={"code": "unknown_drive", "message": drive})
    except HTTPException:
        raise
    except Exception as e:
        raise _err(e)


@router.get("/{drive}/status")
def status(drive: str):
    try:
        a = get_adapter(drive)
        return {"status": a.login_status()}
    except KeyError:
        raise HTTPException(404, detail={"code": "unknown_drive", "message": drive})


class CookieBody(BaseModel):
    cookie: str


@router.post("/{drive}/cookie")
def set_cookie(drive: str, body: CookieBody):
    t = drive if drive in ("quark", "115", "baidu", "cloud189", "alipan") \
        else config.account_type(drive)
    if t not in ("quark", "115", "baidu", "cloud189", "alipan"):
        raise HTTPException(400, detail={"code": "unsupported"})
    a = get_adapter(drive)
    try:
        st = a.set_cookie(body.cookie)
    except Exception as e:
        raise _err(e)
    return {"status": st or a.login_status()}


class SignAddBody(BaseModel):
    name: str | None = None
    text: str


class SignUpdateBody(BaseModel):
    name: str | None = None
    text: str | None = None


def _sign_http(e: Exception):
    if isinstance(e, KeyError):
        raise HTTPException(404, detail={"code": "not_found", "message": "账号不存在"})
    if isinstance(e, ValueError):
        raise HTTPException(400, detail={"code": "bad_params", "message": str(e)})
    if isinstance(e, signin.SignError):
        raise HTTPException(502, detail={"code": "sign_error", "message": e.message})
    raise HTTPException(500, detail={"code": "internal", "message": str(e)})


@router.get("/quark/sign/accounts")
def quark_sign_accounts():
    return signin.list_accounts()


@router.post("/quark/sign/accounts")
def quark_sign_add(body: SignAddBody):
    try:
        return signin.add_account(body.name or "", body.text)
    except Exception as e:
        _sign_http(e)


@router.get("/quark/sign/account/{account_id}")
def quark_sign_detail(account_id: str):
    try:
        return signin.account_detail(account_id, live=True)
    except Exception as e:
        _sign_http(e)


@router.get("/quark/sign/account/{account_id}/history")
def quark_sign_history(account_id: str, days: int = 30):
    try:
        return signin.get_history(account_id, days)
    except Exception as e:
        _sign_http(e)


@router.patch("/quark/sign/account/{account_id}")
def quark_sign_update(account_id: str, body: SignUpdateBody):
    try:
        if body.text is not None:
            return signin.update_account_params(account_id, body.text)
        if body.name is not None:
            return signin.rename_account(account_id, body.name)
        raise ValueError("没有要更新的内容")
    except Exception as e:
        _sign_http(e)


@router.delete("/quark/sign/account/{account_id}")
def quark_sign_delete(account_id: str):
    try:
        return signin.delete_account(account_id)
    except Exception as e:
        _sign_http(e)


@router.post("/quark/sign/account/{account_id}/sign")
def quark_sign_do(account_id: str):
    try:
        return signin.manual_sign(account_id)
    except Exception as e:
        _sign_http(e)


@router.get("/quark/sign/badge")
def quark_sign_badge():
    return signin.badge()


class CredBody(BaseModel):
    passport: str
    password: str


@router.post("/{drive}/credentials")
def set_credentials(drive: str, body: CredBody):
    """123 网盘：用账号密码登录"""
    if drive != "pan123" and config.account_type(drive) != "pan123":
        raise HTTPException(400, detail={"code": "unsupported"})
    a = get_adapter(drive)
    try:
        st = a.set_credentials(body.passport, body.password)
    except Exception as e:
        raise _err(e)
    return {"status": st}


@router.post("/{drive}/logout")
def logout(drive: str):
    """退出登录：删除该网盘已保存的凭据"""
    from .. import config
    try:
        adapter = get_adapter(drive)
        if hasattr(adapter, "logout"):
            adapter.logout()
    except KeyError:
        raise HTTPException(404, detail={"code": "unknown_drive", "message": drive})
    aid = config.find_aid(drive) or drive
    config.del_drive(drive)
    from ..registry import drop_adapter
    drop_adapter(aid)
    return {"ok": True, "status": {"ok": False, "account": None, "reason": "未登录"}}


@router.post("/reset")
def reset():
    """清空会话内路径缓存（P1 尚无缓存，占位保证前端接口稳定）"""
    return {"ok": True}


class BaiduTokenBody(BaseModel):
    access_token: str = ""
    refresh_token: str


@router.get("/alipan/token")
def get_alipan_token(request: Request, aid: str = ""):
    if not _is_local(request):
        return {"refresh_token": "", "masked": True}
    data = config.get_drive(aid or "alipan") or {}
    return {"refresh_token": data.get("refresh_token") or ""}


@router.get("/baidu/tokens")
def get_baidu_tokens(request: Request, aid: str = ""):
    if not _is_local(request):
        return {"access_token": "", "refresh_token": "", "masked": True}
    data = config.get_drive(aid or "baidu") or {}
    return {"access_token": data.get("access_token") or "",
            "refresh_token": data.get("refresh_token") or ""}


@router.post("/baidu/tokens")
def baidu_tokens(body: BaiduTokenBody, aid: str = ""):
    a = get_adapter(aid or "baidu")
    try:
        return {"status": a.set_tokens(body.access_token, body.refresh_token)}
    except Exception as e:
        raise _err(e)
