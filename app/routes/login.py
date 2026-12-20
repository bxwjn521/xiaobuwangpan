"""网盘登录（扫码 / 验证码 / OAuth）"""
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from .. import config
from ..registry import get_adapter
from ..adapters.base import DriveError

router = APIRouter()

# LitePan 统一 OAuth 代理（回调地址固定，换 token 由代理完成）
OAUTH_PROXY = "https://oauth.litepan.top"


def _adapter(aid):
    try:
        return get_adapter(aid or "quark")
    except KeyError:
        raise HTTPException(404, detail={"code": "unknown_drive",
                                         "message": str(aid)})


@router.post("/quark/qrcode")
def quark_qrcode(aid: str = ""):
    """启动扫码登录，返回二维码图片地址（夸克官方图片接口，无需外部生成）"""
    a = _adapter(aid)
    try:
        info = a.create_qrcode()
    except DriveError as e:
        raise HTTPException(502, detail={"code": "drive_error", "message": e.message})
    return {
        "qr_token": info["qr_token"],
        "qr_image": info["qr_image"],
        "login_url": info["login_url"],
        "message": info.get("message"),
    }


@router.get("/quark/poll")
def quark_poll(qr_token: str, aid: str = ""):
    a = _adapter(aid)
    try:
        return a.poll_qrcode(qr_token)
    except DriveError as e:
        raise HTTPException(502, detail={"code": "drive_error", "message": e.message})


@router.post("/115/qrcode")
def pan115_qrcode(aid: str = ""):
    """启动 115 扫码登录"""
    a = _adapter(aid or "115")
    try:
        info = a.qrcode_start()
    except DriveError as e:
        raise HTTPException(502, detail={"code": "drive_error", "message": e.message})
    return {
        "uid": info["uid"],
        "time": info["time"],
        "sign": info["sign"],
        "qr_image": "api/login/115/qrcode/image?uid=" + info["uid"],
    }


@router.get("/115/qrcode/image")
def pan115_qrcode_image(uid: str, aid: str = ""):
    from fastapi import Response
    a = _adapter(aid or "115")
    try:
        data = a.qrcode_image(uid)
    except DriveError as e:
        raise HTTPException(502, detail={"code": "drive_error", "message": e.message})
    return Response(content=data, media_type="image/png")


@router.get("/115/poll")
def pan115_poll(uid: str, time: int, sign: str, aid: str = ""):
    a = _adapter(aid or "115")
    try:
        return a.qrcode_status(uid, time, sign)
    except DriveError as e:
        raise HTTPException(502, detail={"code": "drive_error", "message": e.message})


class Pan115LoginBody(BaseModel):
    uid: str


@router.post("/115/qrcode/login")
def pan115_qrcode_login(body: Pan115LoginBody, aid: str = ""):
    a = _adapter(aid or "115")
    try:
        return a.qrcode_login(body.uid)
    except DriveError as e:
        raise HTTPException(502, detail={"code": "drive_error", "message": e.message})


class GuangYaCodeBody(BaseModel):
    phone: str


class GuangYaLoginBody(BaseModel):
    phone: str
    code: str


@router.post("/guangya/send_code")
def guangya_send_code(body: GuangYaCodeBody, aid: str = ""):
    a = _adapter(aid or "guangya")
    try:
        return a.send_code(body.phone)
    except Exception as e:
        if isinstance(e, DriveError):
            raise HTTPException(502, detail={"code": "drive_error", "message": e.message})
        if isinstance(e, ValueError):
            raise HTTPException(400, detail={"code": "bad_params", "message": str(e)})
        raise HTTPException(500, detail={"code": "internal", "message": str(e)})


@router.post("/guangya/login")
def guangya_login(body: GuangYaLoginBody, aid: str = ""):
    a = _adapter(aid or "guangya")
    try:
        return a.login(body.phone, body.code)
    except Exception as e:
        if isinstance(e, DriveError):
            raise HTTPException(502, detail={"code": "drive_error", "message": e.message})
        if isinstance(e, ValueError):
            raise HTTPException(400, detail={"code": "bad_params", "message": str(e)})
        raise HTTPException(500, detail={"code": "internal", "message": str(e)})


@router.get("/baidu/auth_url")
def baidu_auth_url(aid: str = ""):
    """百度 OAuth 授权链接（走 LitePan 统一的 OAuth 代理）。

    回调地址固定为 https://oauth.litepan.top/callback-popup，代理负责用 code
    换 token，客户端通过 session_id 轮询结果。这样不依赖本机公网地址，
    多用户/多网络都能用。
    """
    cfg = config.get("baidu_app") or {}
    body = {"driver_type": "百度网盘Open", "server_use": True}
    # 如果配置了自己的 AppID/Secret，可改用自有应用（代理需支持时）
    if cfg.get("app_id") and cfg.get("secret_key") and cfg.get("use_own_app"):
        body.update({
            "server_use": False,
            "client_id": cfg.get("app_id"),
            "client_secret": cfg.get("secret_key"),
        })
    import httpx
    try:
        r = httpx.post(OAUTH_PROXY + "/api/oauth/start", json=body, timeout=20)
        d = r.json()
    except Exception as e:
        raise HTTPException(502, detail={"code": "upstream", "message": "OAuth 服务连接失败：" + str(e)})
    data = d.get("data") or {}
    sid = str(data.get("session_id") or "")
    url = str(data.get("oauth_url") or "")
    if not sid or not url:
        raise HTTPException(502, detail={
            "code": "upstream",
            "message": d.get("message") or "OAuth 服务未返回授权地址"})
    return {"session_id": sid, "url": url}


@router.get("/baidu/oauth/status")
def baidu_oauth_status(session_id: str, aid: str = ""):
    """轮询 OAuth 代理的授权结果，成功后自动保存百度 token。"""
    import httpx
    from urllib.parse import quote
    try:
        r = httpx.get(OAUTH_PROXY + "/api/oauth/status/" + quote(session_id),
                      timeout=20)
        d = r.json()
    except Exception as e:
        raise HTTPException(502, detail={"code": "upstream", "message": "OAuth 服务连接失败：" + str(e)})
    data = d.get("data") or {}
    st = str(data.get("status") or "")
    if st == "success":
        tok = data.get("token_data") or {}
        access = str(tok.get("access_token") or "")
        refresh = str(tok.get("refresh_token") or "")
        if not access or not refresh:
            return {"status": "error", "message": "OAuth 服务未返回令牌"}
        try:
            a = get_adapter("baidu")
            a.set_tokens(access, refresh)
            stt = a.login_status() or {}
        except Exception as e:
            return {"status": "error", "message": "保存令牌失败：" + str(e)}
        return {"status": "success", "account": stt.get("account") or ""}
    if st == "error":
        return {"status": "error",
                "message": data.get("error") or data.get("message") or "授权失败"}
    return {"status": "pending"}


@router.post("/baidu/qrcode")
def baidu_qrcode(aid: str = ""):
    a = _adapter(aid or "baidu")
    try:
        return a.qrcode_start()
    except DriveError as e:
        raise HTTPException(502, detail={"code": "drive_error", "message": e.message})


@router.get("/baidu/qrcode/image")
def baidu_qrcode_image(sign: str, aid: str = ""):
    from fastapi import Response
    a = _adapter(aid or "baidu")
    try:
        data = a.qrcode_image(sign)
    except DriveError as e:
        raise HTTPException(502, detail={"code": "drive_error", "message": e.message})
    return Response(content=data, media_type="image/png")


@router.get("/baidu/qrcode/poll")
def baidu_qrcode_poll(sign: str, gid: str, aid: str = ""):
    a = _adapter(aid or "baidu")
    try:
        return a.qrcode_poll(sign, gid)
    except DriveError as e:
        raise HTTPException(502, detail={"code": "drive_error", "message": e.message})


class BaiduQRLoginBody(BaseModel):
    sign: str
    gid: str
    v: str = ""
    u: str = ""


@router.post("/baidu/qrcode/login")
def baidu_qrcode_login(body: BaiduQRLoginBody, aid: str = ""):
    a = _adapter(aid or "baidu")
    try:
        return a.qrcode_login(body.sign, body.gid, body.v, body.u)
    except DriveError as e:
        raise HTTPException(502, detail={"code": "drive_error", "message": e.message})


class Cloud189PollBody(BaseModel):
    handle: str


@router.post("/cloud189/qrcode")
def cloud189_qrcode(aid: str = ""):
    from base64 import b64encode
    a = _adapter(aid or "cloud189")
    try:
        info = a.qrcode_start()
    except DriveError as e:
        raise HTTPException(502, detail={"code": "drive_error", "message": e.message})
    except Exception as e:
        raise HTTPException(502, detail={"code": "drive_error", "message": str(e)})
    img = info.get("image") or b""
    return {"handle": info.get("handle"),
            "qr_image": "data:image/png;base64," + b64encode(img).decode("ascii")}


@router.post("/cloud189/qrcode/poll")
def cloud189_poll(body: Cloud189PollBody, aid: str = ""):
    a = _adapter(aid or "cloud189")
    try:
        return a.qrcode_poll(body.handle)
    except DriveError as e:
        raise HTTPException(502, detail={"code": "drive_error", "message": e.message})
    except Exception as e:
        raise HTTPException(502, detail={"code": "drive_error", "message": str(e)})


class Cloud189PasswordBody(BaseModel):
    username: str
    password: str


class Cloud189CodeBody(BaseModel):
    login_id: str
    code: str = ""


@router.post("/cloud189/password")
def cloud189_password(body: Cloud189PasswordBody, aid: str = ""):
    a = _adapter(aid or "cloud189")
    try:
        return a.login_init(body.username, body.password)
    except DriveError as e:
        raise HTTPException(502, detail={"code": "drive_error", "message": e.message})
    except Exception as e:
        raise HTTPException(400, detail={"code": "bad_request", "message": str(e)})


@router.post("/cloud189/password/captcha")
def cloud189_password_captcha(body: Cloud189CodeBody, aid: str = ""):
    a = _adapter(aid or "cloud189")
    try:
        return a.login_submit(body.login_id, body.code)
    except DriveError as e:
        raise HTTPException(502, detail={"code": "drive_error", "message": e.message})
    except Exception as e:
        raise HTTPException(400, detail={"code": "bad_request", "message": str(e)})


@router.post("/cloud189/password/sms")
def cloud189_password_sms(body: Cloud189CodeBody, aid: str = ""):
    a = _adapter(aid or "cloud189")
    try:
        return a.login_sms(body.login_id, body.code)
    except DriveError as e:
        raise HTTPException(502, detail={"code": "drive_error", "message": e.message})
    except Exception as e:
        raise HTTPException(400, detail={"code": "bad_request", "message": str(e)})


class Cloud189PhoneBody(BaseModel):
    phone: str


@router.post("/cloud189/sms/start")
def cloud189_sms_start(body: Cloud189PhoneBody, aid: str = ""):
    a = _adapter(aid or "cloud189")
    try:
        return a.login_sms_start(body.phone)
    except DriveError as e:
        raise HTTPException(502, detail={"code": "drive_error", "message": e.message})
    except Exception as e:
        raise HTTPException(400, detail={"code": "bad_request", "message": str(e)})


@router.post("/cloud189/sms/send")
def cloud189_sms_send(body: Cloud189CodeBody, aid: str = ""):
    a = _adapter(aid or "cloud189")
    try:
        return a.login_sms_send(body.login_id, body.code)
    except DriveError as e:
        raise HTTPException(502, detail={"code": "drive_error", "message": e.message})
    except Exception as e:
        raise HTTPException(400, detail={"code": "bad_request", "message": str(e)})


@router.post("/cloud189/sms/verify")
def cloud189_sms_verify(body: Cloud189CodeBody, aid: str = ""):
    a = _adapter(aid or "cloud189")
    try:
        return a.login_sms_verify(body.login_id, body.code)
    except DriveError as e:
        raise HTTPException(502, detail={"code": "drive_error", "message": e.message})
    except Exception as e:
        raise HTTPException(400, detail={"code": "bad_request", "message": str(e)})


class AlipanTokenBody(BaseModel):
    token: str = ""
    refresh_token: str = ""
    cookie: str = ""


@router.post("/alipan/qrcode")
def alipan_qrcode(aid: str = ""):
    a = get_adapter(aid or "alipan")
    try:
        return a.create_qrcode()
    except DriveError as e:
        raise HTTPException(502, detail={"code": "drive_error", "message": e.message})
    except Exception as e:
        raise HTTPException(502, detail={"code": "drive_error", "message": str(e)})


@router.get("/alipan/qrcode/poll")
def alipan_qrcode_poll(qr_token: str, aid: str = ""):
    a = get_adapter(aid or "alipan")
    try:
        return a.poll_qrcode(qr_token)
    except DriveError as e:
        raise HTTPException(502, detail={"code": "drive_error", "message": e.message})
    except Exception as e:
        raise HTTPException(502, detail={"code": "drive_error", "message": str(e)})


@router.post("/alipan/token")
def alipan_token(body: AlipanTokenBody, aid: str = ""):
    a = get_adapter(aid or "alipan")
    raw = (body.token or body.refresh_token or body.cookie or "").strip()
    if not raw:
        raise HTTPException(400, detail={"code": "bad_params",
                                         "message": "refresh_token 不能为空"})
    try:
        st = a.set_cookie(raw)
        return {"status": st}
    except DriveError as e:
        raise HTTPException(502, detail={"code": "drive_error", "message": e.message})
    except Exception as e:
        raise HTTPException(502, detail={"code": "drive_error", "message": str(e)})
