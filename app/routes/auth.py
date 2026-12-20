"""应用登录 + 目录授权接口。"""
import json
import os

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from .. import auth_dirs, login as app_login, trim_api

router = APIRouter()

COOKIE = "wp_session"
MAX_AGE = 10 * 365 * 24 * 3600  # 永久直到退出


def _client_ip(request: Request) -> str:
    raw = request.headers.get("x-forwarded-for") or ""
    if raw:
        return raw.split(",")[0].strip()
    return request.client.host if request.client else ""


def _err(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        {"ok": False, "detail": {"code": code, "message": message}},
        status_code=status,
    )


def _is_admin(request: Request) -> bool:
    """应用自有登录账号即管理员；兼容旧网关注入的管理员头。"""
    val = (request.headers.get("x-trim-isadmin") or "").lower()
    if val in ("true", "1"):
        return True
    if app_login.check_session(request.cookies.get(COOKIE)):
        return True
    if app_login.configured():
        return False
    return not (os.environ.get("TRIM_APPNAME") or "").strip()


def _nas_origin(request: Request) -> str:
    """飞牛 Web 服务地址（用于弹出飞牛登录/目录授权页）。"""
    host = (request.headers.get("x-forwarded-host")
            or request.headers.get("host") or "").split(",")[0].strip()
    if host.startswith("["):
        hostname = host[:host.find("]") + 1] if "]" in host else host
    elif host.count(":") == 1:
        hostname = host.rsplit(":", 1)[0]
    else:
        hostname = host or "localhost"

    scheme, port = "http", "5666"
    cfg_path = os.environ.get("TRIM_NETWORK_GATEWAY_SETTING",
                              "/usr/trim/etc/network_gateway_setting.conf")
    try:
        with open(cfg_path, encoding="utf-8") as f:
            cfg = json.load(f)
        schema = cfg.get("schema") if isinstance(cfg, dict) else {}
        if isinstance(schema, dict):
            force_https = bool(cfg.get("force_https"))
            key = "https" if force_https else "http"
            scheme = key
            sec = schema.get(key) if isinstance(schema.get(key), dict) else {}
            p = str(sec.get("port") or "").strip()
            if p.isdigit():
                port = p
    except Exception:
        pass
    return f"{scheme}://{hostname}:{port}"


@router.post("/login")
def login(body: dict, request: Request):
    ip = _client_ip(request)
    if app_login.too_many_failures(ip):
        return _err(429, "too_many", "尝试次数过多，请 5 分钟后再试")
    if not app_login.configured():
        return _err(503, "not_initialized", "尚未设置登录账号，请通过安装向导安装")
    name = str((body or {}).get("username") or "").strip()
    password = str((body or {}).get("password") or "")
    if not name or not password:
        return _err(400, "invalid", "请输入账号和密码")
    if not app_login.verify(name, password):
        app_login.record_failure(ip)
        return _err(401, "bad_credentials", "账号或密码错误")
    app_login.clear_failures(ip)
    token = app_login.create_session(name)
    resp = JSONResponse({"ok": True})
    resp.set_cookie(COOKIE, token, max_age=MAX_AGE, httponly=True,
                    samesite="lax", path="/")
    return resp


@router.post("/logout")
def logout(request: Request):
    app_login.revoke(request.cookies.get(COOKIE))
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(COOKIE, path="/")
    return resp


@router.get("/login_settings")
def login_settings():
    return {"ok": True, "username": app_login.username(),
            "configured": app_login.configured()}


@router.post("/login_settings")
def update_login_settings(body: dict, request: Request):
    data = body or {}
    old_password = str(data.get("old_password") or "")
    new_name = str(data.get("username") or "").strip()
    new_password = str(data.get("new_password") or "")
    confirm = str(data.get("confirm_password") or "")

    if not app_login.verify(app_login.username(), old_password):
        return _err(403, "bad_password", "旧密码不正确")
    if not new_name:
        return _err(400, "invalid", "账号不能为空")
    if new_password and new_password != confirm:
        return _err(400, "invalid", "两次输入的新密码不一致")
    if new_password and not app_login.password_ok(new_password):
        return _err(400, "invalid",
                    f"新密码至少 {app_login._MIN_PASSWORD} 位")
    try:
        app_login.update(new_name, new_password or None)
    except Exception as exc:
        return _err(400, "invalid", str(exc) or "保存失败")
    # 改密码后让其他设备上的会话失效，保留当前这台
    app_login.revoke_all(except_token=request.cookies.get(COOKIE))
    return {"ok": True, "username": new_name}


@router.get("/whoami")
def whoami(request: Request):
    """当前请求的登录身份（应用自有登录账号）。"""
    return {
        "gateway_auth": False,
        "userid": "",
        "username": "",
        "app_user": app_login.username(),
        "is_admin": _is_admin(request),
    }


@router.get("/status")
def status(request: Request):
    available = trim_api.available()
    paths = auth_dirs.refresh() if available else auth_dirs.get()
    # 过滤掉已经不存在的历史路径展示（不修改系统授权）
    visible = [p for p in paths if os.path.isdir(p)]
    return {
        "available": available,
        "is_admin": _is_admin(request),
        "paths": visible,
        "count": len(visible),
        "nas_origin": _nas_origin(request),
    }


@router.post("/refresh")
def refresh(request: Request):
    if not trim_api.available():
        return {"available": False, "is_admin": _is_admin(request),
                "paths": auth_dirs.get(),
                "nas_origin": _nas_origin(request)}
    return {"available": True, "is_admin": _is_admin(request),
            "paths": auth_dirs.refresh(force=True),
            "nas_origin": _nas_origin(request)}


@router.delete("/dirs")
def delete_dir(request: Request, body: dict):
    if not _is_admin(request):
        raise HTTPException(403, detail={"code": "forbidden",
                                         "message": "仅管理员可管理授权目录"})
    path = str((body or {}).get("path") or "").strip()
    try:
        paths = auth_dirs.remove(path)
    except Exception as exc:
        raise HTTPException(400, detail={"code": "auth_error",
                                         "message": str(exc)})
    return {"ok": True, "paths": paths}
