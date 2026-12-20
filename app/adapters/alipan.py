"""阿里云盘适配器（参考飞牛 alipan 应用 + OpenList + cloud-auto-save 实现）"""
import base64
import hashlib
import json
import logging
import os
import re
import secrets
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, quote, urlencode, urlparse

import httpx

from .. import config
from .base import AuthExpired, DriveAdapter, DriveError

API = "https://api.aliyundrive.com"
API_FALLBACK = "https://api.alipan.com"
USER_API = "https://user.aliyundrive.com"
AUTH = "https://auth.aliyundrive.com"
PASSPORT = "https://passport.aliyundrive.com"
OPENAPI = "https://openapi.alipan.com"
SHARE_WWW = "https://www.alipan.com"
RETURN_URL = quote("https://www.aliyundrive.com/drive", safe="")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36")
REFERER = "https://www.aliyundrive.com/"
ORIGIN = "https://www.aliyundrive.com"
CANARY_WEB = "client=web,app=adrive,version=v5.0.0"
CANARY_SHARE = "client=web,app=adrive,version=v6.8.12"
CANARY_ANDROID = "client=Android,app=adrive,version=v4.1.0"
SHARE_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/144.0.0.0 Safari/537.36 QuarkPC/7.4.2.1020")
CLIENT_ID = "25dzX3vbYqktVxyX"
CLIENT_SECRET = "D3hNKtCeFW1c0n3y"
APP_ID = "5dde4e1bdf9e4966b387ba58f4b3fdc3"
ROOT = "root"
PART_SIZE = 10 * 1024 * 1024
QR_APP = "aliyun_drive"
PASSPORT_QUERY = (
    f"appName={QR_APP}&fromSite=52&appEntrance=web&isMobile=false"
    f"&lang=zh_CN&return_url={RETURN_URL}"
)
AUTH_CODES = re.compile(
    r"AccessTokenInvalid|AccessTokenExpired|InvalidParameter\.AccessToken|"
    r"TokenExpired|RefreshTokenExpired|InvalidRefreshToken|I400JD", re.I)
RATE_CODES = ("TooManyRequests", "BlockException", "ParamFlowException", "Throttling")

_P = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEFFFFFC2F
_N = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141
_GX = 0x79BE667EF9DCBBAC55A06295CE870B07029BFCDB2DCE28D959F2815B16F81798
_GY = 0x483ADA7726A3C4655DA4FBFC0E1108A8FD17B448A68554199C47D08FFB10D4B8

_log = logging.getLogger("pan.alipan")


def _root(fid) -> str:
    v = str(fid or "").strip()
    return ROOT if v in ("", "0", "root") else v


def _ts(v) -> int:
    if v is None or v == "":
        return 0
    if isinstance(v, (int, float)):
        return int(v if v > 1e12 else v * 1000)
    s = str(v)
    if s.isdigit():
        n = int(s)
        return n if n > 1e12 else n * 1000
    try:
        from datetime import datetime
        return int(datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp() * 1000)
    except Exception:
        return 0


def _deep_find(obj, keys, depth=0):
    if not isinstance(obj, (dict, list)) or depth > 8:
        return None
    if isinstance(obj, dict):
        for k in keys:
            v = obj.get(k)
            if v not in (None, ""):
                return v
        for v in obj.values():
            hit = _deep_find(v, keys, depth + 1)
            if hit is not None:
                return hit
    else:
        for v in obj:
            hit = _deep_find(v, keys, depth + 1)
            if hit is not None:
                return hit
    return None


def _norm_tokens(payload) -> dict:
    if not isinstance(payload, dict):
        return {}
    access = str(_deep_find(payload, ["access_token", "accessToken"]) or "")
    refresh = str(_deep_find(payload, ["refresh_token", "refreshToken"]) or "")
    if not access:
        return {}
    try:
        expires_in = int(_deep_find(payload, ["expires_in", "expiresIn"]) or 7200)
    except Exception:
        expires_in = 7200
    return {
        "access_token": access,
        "refresh_token": refresh,
        "expires_in": expires_in,
        "user_id": str(_deep_find(payload, ["user_id", "userId"]) or ""),
        "nickname": str(_deep_find(
            payload, ["nick_name", "nickName", "user_name", "userName", "name"]) or ""),
        "drive_id": str(_deep_find(
            payload, ["default_drive_id", "defaultDriveId", "resource_drive_id"]) or ""),
    }


def _parse_refresh_input(text: str) -> str:
    raw = str(text or "").strip().replace("\n", "").replace("\r", "")
    raw = re.sub(r"^Bearer\s+", "", raw, flags=re.I)
    if not raw:
        raise DriveError("alipan", "请粘贴 refresh_token")
    if raw.startswith("{"):
        try:
            obj = json.loads(raw)
            for k in ("refresh_token", "refreshToken"):
                if obj.get(k):
                    return str(obj[k]).strip()
        except Exception:
            pass
    m = re.search(
        r"refresh_?token[\"']?\s*[:=]\s*[\"']?([A-Za-z0-9._\-]+)", raw, re.I)
    if m:
        return m.group(1)
    compact = re.sub(r"[{}\"'\s]", "", raw)
    if re.fullmatch(r"[A-Za-z0-9._\-]{16,512}", compact):
        return compact
    raise DriveError("alipan", "refresh_token 格式不正确")


def _ec_add(p, q):
    if p is None:
        return q
    if q is None:
        return p
    if p[0] == q[0]:
        return _ec_double(p) if p[1] == q[1] else None
    lam = (q[1] - p[1]) * pow(q[0] - p[0], -1, _P) % _P
    x = (lam * lam - p[0] - q[0]) % _P
    return x, (lam * (p[0] - x) - p[1]) % _P


def _ec_double(p):
    if p is None or p[1] == 0:
        return None
    lam = 3 * p[0] * p[0] * pow(2 * p[1], -1, _P) % _P
    x = (lam * lam - 2 * p[0]) % _P
    return x, (lam * (p[0] - x) - p[1]) % _P


def _ec_mul(k, point=(_GX, _GY)):
    result = None
    addend = point
    while k > 0:
        if k & 1:
            result = _ec_add(result, addend)
        addend = _ec_double(addend)
        k >>= 1
    return result


def _sign_hash(digest: bytes, d: int) -> bytes:
    e = int.from_bytes(digest, "big")
    for _ in range(64):
        k = int.from_bytes(os.urandom(32), "big") % (_N - 1) + 1
        point = _ec_mul(k)
        if point is None:
            continue
        r = point[0] % _N
        if r == 0:
            continue
        s = pow(k, -1, _N) * (e + r * d) % _N
        if s == 0:
            continue
        v = (point[1] & 1) | (2 if point[0] >= _N else 0)
        if s > _N // 2:
            s = _N - s
            v ^= 1
        return r.to_bytes(32, "big") + s.to_bytes(32, "big") + bytes([v])
    raise RuntimeError("阿里云盘设备签名失败")


def _device_of(user_id: str) -> dict:
    device_id = hashlib.sha256(str(user_id).encode()).hexdigest()
    d = int(device_id, 16) % _N
    point = _ec_mul(d)
    pub = f"{point[0]:064x}{point[1]:064x}"
    digest = hashlib.sha256(
        f"{APP_ID}:{device_id}:{user_id}:0".encode()).digest()
    return {"device_id": device_id, "pub_key": pub,
            "signature": _sign_hash(digest, d).hex()}


class AlipanAdapter(DriveAdapter):
    key = "alipan"
    display_name = "阿里云盘"
    capabilities = {
        "copy": True, "move": True, "mkdir": True,
        "trash": True, "share": True, "rename": True,
    }

    def __init__(self, account_id: str | None = None):
        self.account_id = account_id or self.key
        self._lock = threading.RLock()
        self._qr_sessions: dict = {}
        self._devices: dict = {}
        self._dir_cache: dict = {}
        self._client = httpx.Client(timeout=30, follow_redirects=True)
        self._on_account_bound()

    def _on_account_bound(self) -> None:
        d = self._acct_data()
        self._access = d.get("access_token") or ""
        self._refresh = d.get("refresh_token") or ""
        self._expire_at = float(d.get("expire_at") or 0)
        self._drive_id = d.get("drive_id") or ""
        self._drive_kind = d.get("drive_kind") or ""
        self._resource_drive_id = d.get("resource_drive_id") or ""
        self._backup_drive_id = d.get("backup_drive_id") or ""
        self._user_id = d.get("user_id") or ""
        self._nickname = d.get("nickname") or ""
        self._sig_device_id = d.get("sig_device_id") or ""
        self._sig_priv = d.get("sig_priv") or ""
        self._sig_nonce = int(d.get("sig_nonce") or 0)
        self._sig_value = d.get("sig_value") or ""
        self._sig_expire_at = float(d.get("sig_expire_at") or 0)

    def _save(self, **kw):
        d = self._acct_data()
        d.update({
            "access_token": self._access,
            "refresh_token": self._refresh,
            "expire_at": self._expire_at,
            "drive_id": self._drive_id,
            "drive_kind": self._drive_kind,
            "resource_drive_id": self._resource_drive_id,
            "backup_drive_id": self._backup_drive_id,
            "user_id": self._user_id,
            "nickname": self._nickname,
            "sig_device_id": self._sig_device_id,
            "sig_priv": self._sig_priv,
            "sig_nonce": self._sig_nonce,
            "sig_value": self._sig_value,
            "sig_expire_at": self._sig_expire_at,
        })
        d.update(kw)
        self._save_data(d)

    def _store_tokens(self, tokens: dict, fallback_refresh: str = ""):
        if not tokens:
            return
        self._access = tokens.get("access_token") or self._access
        self._refresh = tokens.get("refresh_token") or fallback_refresh or self._refresh
        try:
            self._expire_at = time.time() + max(
                60, int(tokens.get("expires_in") or 7200) - 60)
        except Exception:
            self._expire_at = time.time() + 7000
        if tokens.get("user_id"):
            self._user_id = tokens["user_id"]
        if tokens.get("drive_id") and not self._drive_id:
            self._drive_id = tokens["drive_id"]
        if tokens.get("nickname"):
            self._nickname = tokens["nickname"]
        self._save()

    def _headers(self, token: str = "", extra: dict | None = None,
                 android: bool = False) -> dict:
        h = {
            "User-Agent": UA,
            "Referer": REFERER,
            "Origin": ORIGIN,
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "zh-CN,zh;q=0.9",
            "x-canary": CANARY_ANDROID if android else CANARY_WEB,
        }
        if android:
            h.update({
                "Authorization": "Bearer\t" + token,
                "content-type": "application/json",
                "origin": "https://www.alipan.com",
                "Referer": "https://alipan.com/",
            })
        elif token:
            h["Authorization"] = "Bearer " + token
            h["Content-Type"] = "application/json"
        if extra:
            h.update(extra)
        return h

    def _http(self, url: str, *, headers=None, json_body=None, form=None,
              method="POST", timeout=30):
        try:
            r = self._client.request(
                method, url, headers=headers or {},
                json=json_body if form is None else None,
                data=form, timeout=timeout)
        except Exception as e:
            return 0, {}, str(e)
        text = r.text or ""
        try:
            data = r.json()
        except Exception:
            data = {}
        if not isinstance(data, dict):
            data = {"data": data}
        return r.status_code, data, text

    def _err_text(self, data: dict, text: str = "") -> str:
        return str(data.get("message") or data.get("code") or text or "")

    def _refresh_token(self, force: bool = False) -> bool:
        with self._lock:
            if (not force and self._access
                    and self._expire_at > time.time() + 120):
                return True
            if not self._refresh:
                return False
            web_body = {"refresh_token": self._refresh,
                        "grant_type": "refresh_token"}
            attempts = [
                (API + "/v2/account/token", web_body),
                (AUTH + "/v2/account/token", web_body),
                (OPENAPI + "/oauth/access_token", {
                    "client_id": CLIENT_ID,
                    "client_secret": CLIENT_SECRET,
                    "grant_type": "refresh_token",
                    "refresh_token": self._refresh,
                }),
            ]
            transient = 0
            for url, body in attempts:
                status, data, text = self._http(
                    url, headers=self._headers(), json_body=body, timeout=20)
                tokens = _norm_tokens(data)
                if tokens.get("access_token"):
                    self._store_tokens(tokens, fallback_refresh=self._refresh)
                    self._refresh_transient = False
                    return True
                # 网络错误 / 5xx / 429 是暂时失败，不能据此判定 refresh_token 失效
                if status == 0 or status >= 500 or status == 429:
                    transient += 1
                    continue
            self._refresh_transient = (transient == len(attempts))
            return False

    def _ensure_token(self, force: bool = False):
        if not self._refresh and not self._access:
            raise AuthExpired("alipan", "未登录，请先扫码登录")
        if (not force and self._access
                and self._expire_at > time.time() + 120):
            return
        if not self._refresh_token(force=True):
            if getattr(self, "_refresh_transient", False):
                raise DriveError("alipan", "刷新令牌暂时失败（网络或服务端异常），请稍后重试")
            raise AuthExpired("alipan", "刷新令牌失败，请重新扫码登录")

    def _request(self, path: str, body: dict | None = None, *,
                 method="POST", auth=True, headers: dict | None = None,
                 host: str | None = None, timeout=30, retry_auth=True):
        if auth:
            self._ensure_token()
        hosts = [host] if host else [API, API_FALLBACK]
        hi = 0
        rate_tries = 0
        payload = body if body is not None else {}
        while True:
            url = hosts[min(hi, len(hosts) - 1)] + path
            hdrs = self._headers(self._access if auth else "", headers)
            status, data, text = self._http(
                url, headers=hdrs, json_body=payload, method=method, timeout=timeout)
            code = str(data.get("code") or "")
            if status == 0:
                if hi < len(hosts) - 1:
                    hi += 1
                    continue
                raise DriveError("alipan", f"网络请求失败：{text}")
            if status == 404 and hi < len(hosts) - 1:
                hi += 1
                continue
            if auth and (status == 401 or AUTH_CODES.search(code)):
                if retry_auth and self._refresh_token(force=True):
                    retry_auth = False
                    continue
                raise AuthExpired("alipan", "登录已失效，请重新扫码登录")
            if status == 429 or code in RATE_CODES:
                rate_tries += 1
                if rate_tries > 3:
                    raise DriveError("alipan", "请求过于频繁，请稍后再试", code)
                time.sleep(0.7 * (2 ** (rate_tries - 1)))
                continue
            if code:
                raise DriveError("alipan", self._err_text(data, text), code)
            if status >= 400:
                raise DriveError("alipan", f"接口返回 HTTP {status}", status)
            return data

    def _reset_drive_state(self):
        self._drive_id = ""
        self._drive_kind = ""
        self._resource_drive_id = ""
        self._backup_drive_id = ""
        self._sig_device_id = ""
        self._sig_priv = ""
        self._sig_nonce = 0
        self._sig_value = ""
        self._sig_expire_at = 0

    def _fetch_profile(self) -> dict:
        self._ensure_token()
        d = {}
        try:
            status, data, text = self._http(
                USER_API + "/v2/user/get",
                headers=self._headers(self._access), json_body={}, timeout=20)
            if status and status < 400 and not data.get("code"):
                d = data
        except Exception:
            d = {}
        if not d:
            d = self._request("/v2/user/get", {})
        self._user_id = str(d.get("user_id") or d.get("userId") or self._user_id)
        self._nickname = str(
            d.get("nick_name") or d.get("display_name")
            or d.get("user_name") or self._nickname)
        res = str(d.get("resource_drive_id") or "")
        bak = str(d.get("backup_drive_id") or "")
        default = str(d.get("default_drive_id") or d.get("drive_id") or "")
        if res:
            self._resource_drive_id = res
        if bak:
            self._backup_drive_id = bak
        if self._resource_drive_id:
            self._drive_id = self._resource_drive_id
            self._drive_kind = "resource"
        elif default:
            self._drive_id = default
            self._drive_kind = "default"
        self._save()
        return d

    def _ensure_user(self):
        if self._user_id and self._drive_id and self._drive_kind:
            return
        try:
            self._fetch_profile()
        except Exception:
            if self._user_id and self._drive_id:
                return
            raise

    def _drive_ids(self) -> list:
        out = []
        for did in (self._drive_id, self._resource_drive_id,
                    self._backup_drive_id):
            if did and did not in out:
                out.append(did)
        return out

    def _ensure_drive_id(self) -> str:
        if self._drive_id and self._drive_kind:
            return self._drive_id
        self._ensure_user()
        if not self._drive_id:
            raise DriveError("alipan", "无法获取阿里云盘 drive_id")
        return self._drive_id

    def _android_request(self, path: str, body: dict | None = None,
                         timeout=30):
        self._ensure_token()
        self._ensure_user()
        retry_auth = True
        retried_session = False
        while True:
            dev = self._devices.get(self._user_id) or _device_of(self._user_id)
            self._devices[self._user_id] = dev
            h = self._headers(self._access, android=True)
            h.update({
                "X-Signature": dev["signature"],
                "X-Device-Id": dev["device_id"],
                "x-request-id": uuid.uuid4().hex,
            })
            status, data, text = self._http(
                API_FALLBACK + path, headers=h,
                json_body=body if body is not None else {}, timeout=timeout)
            code = str(data.get("code") or "")
            if status == 0:
                raise DriveError("alipan", f"网络请求失败：{text}")
            if status == 401 or AUTH_CODES.search(code):
                if retry_auth and self._refresh_token(force=True):
                    retry_auth = False
                    continue
                raise AuthExpired("alipan", "登录已失效，请重新扫码登录")
            if code and not retried_session and re.search(
                    r"DeviceSession|Signature|X-Device-Id|InvalidDevice", code + text):
                retried_session = True
                self._create_device_session()
                continue
            if code:
                raise DriveError("alipan", self._err_text(data, text), code)
            if status >= 400:
                raise DriveError("alipan", f"接口返回 HTTP {status}", status)
            return data

    def _create_device_session(self):
        dev = self._devices.get(self._user_id) or _device_of(self._user_id)
        self._devices[self._user_id] = dev
        h = self._headers(self._access, android=True)
        h.update({
            "X-Signature": dev["signature"],
            "X-Device-Id": dev["device_id"],
            "x-request-id": uuid.uuid4().hex,
        })
        self._http(API_FALLBACK + "/users/v1/users/device/create_session",
                   headers=h, json_body={
                       "deviceName": "samsung",
                       "modelName": "SM-G9810",
                       "nonce": 0,
                       "pubKey": dev["pub_key"],
                       "refreshToken": self._refresh,
                   }, timeout=20)


    # ---------- 网页端设备签名（分享接口需要） ----------
    def _sig_sign(self, nonce: int) -> str:
        self._ensure_user()
        if not self._sig_device_id or not self._sig_priv:
            self._sig_init()
        digest = hashlib.sha256(
            f"{APP_ID}:{self._sig_device_id}:{self._user_id}:{nonce}".encode()
        ).digest()
        sig = _sign_hash(digest, int(self._sig_priv, 16))
        return sig[:64].hex() + "0" + str(sig[64] & 1)

    def _sig_init(self, force: bool = False):
        ready = bool(self._sig_device_id and self._sig_priv and self._sig_value
                     and self._sig_expire_at > time.time() + 30)
        if ready and not force:
            return
        if not self._sig_device_id or not self._sig_priv:
            self._sig_device_id = secrets.token_hex(16)
            priv = int.from_bytes(os.urandom(32), "big") % (_N - 1) + 1
            self._sig_priv = f"{priv:064x}"
            self._sig_nonce = 0
            self._sig_value = ""
            self._sig_expire_at = 0
            self._sig_create_session()
            return
        if self._sig_value and not force:
            self._sig_renew()
            return
        self._sig_create_session()

    def _sig_base_headers(self, signature: str) -> dict:
        return {
            "accept": "application/json, text/plain, */*",
            "authorization": "Bearer " + self._access,
            "content-type": "application/json",
            "origin": SHARE_WWW,
            "referer": SHARE_WWW + "/",
            "user-agent": SHARE_UA,
            "x-canary": CANARY_SHARE,
            "x-device-id": self._sig_device_id,
            "x-signature": signature,
            "x-request-id": uuid.uuid4().hex,
        }

    def _sig_create_session(self):
        self._ensure_user()
        priv = int(self._sig_priv, 16)
        pt = _ec_mul(priv)
        pub = f"{pt[0]:064x}{pt[1]:064x}"
        body = {"deviceName": "Chrome浏览器",
                "modelName": "Windows网页版", "pubKey": pub}
        nonce = 0
        sig = self._sig_sign(nonce)
        h = self._sig_base_headers(sig)
        status, data, text = self._http(
            API + "/users/v1/users/device/create_session", headers=h,
            json_body=body, timeout=20)
        if status == 0 or status >= 400 or data.get("code") or not data.get("result"):
            status2, data2, text2 = self._http(
                API_FALLBACK + "/users/v1/users/device/create_session",
                headers=h, json_body=body, timeout=20)
            if not (status2 and status2 < 400 and not data2.get("code")
                    and data2.get("result")):
                raise DriveError(
                    "alipan",
                    f"设备签名会话创建失败：{self._err_text(data2 or data, text2 or text)}")
        self._sig_nonce = nonce
        self._sig_value = sig
        self._sig_expire_at = time.time() + 600
        self._save()

    def _sig_renew(self):
        nonce = self._sig_nonce + 1
        if nonce > 2147483647:
            nonce = 0
        sig = self._sig_sign(nonce)
        h = self._sig_base_headers(sig)
        status, data, text = self._http(
            API + "/users/v1/users/device/renew_session", headers=h,
            json_body={}, timeout=20)
        if status and status < 400 and not data.get("code") and data.get("result"):
            self._sig_nonce = nonce
            self._sig_value = sig
            self._sig_expire_at = time.time() + 600
            self._save()
            return True
        self._sig_create_session()
        return False

    def _request_share(self, path: str, body: dict | None = None):
        self._ensure_token()
        self._ensure_user()
        payload = body if body is not None else {}
        for _ in range(3):
            self._sig_init()
            h = self._sig_base_headers(self._sig_value)
            status, data, text = self._http(
                API + path, headers=h, json_body=payload, timeout=25)
            code = str(data.get("code") or "")
            if status == 0:
                status, data, text = self._http(
                    API_FALLBACK + path, headers=h, json_body=payload,
                    timeout=25)
                code = str(data.get("code") or "")
            if status == 0:
                raise DriveError("alipan", f"网络请求失败：{text}")
            if status == 401 or AUTH_CODES.search(code):
                if self._refresh_token(force=True):
                    continue
                raise AuthExpired(
                    "alipan", "登录已失效，请重新扫码登录")
            if code and re.search(
                    r"DeviceSession|Signature|UserDeviceOffline|InvalidDevice",
                    code + text):
                self._sig_renew()
                continue
            if code:
                msg = (data.get("display_message") or data.get("message")
                       or data.get("code") or text)
                friendly = {
                    "CreateShareForbidden": "分享功能禁止使用",
                    "SharelinkCreateExceedDailyLimit": "今日分享次数已达上限，请明天再试",
                    "UserForbidShare": "该账号暂时无法分享",
                    "UserPunished": "账号分享行为异常，暂时无法分享",
                    "FileShareNotAllowed": "该文件不允许分享",
                    "FeatureTemporaryDisabled": "分享功能升级中，请稍后再试",
                    "RealPersonVerifyRequired": "需要先完成实名验证",
                    "ForbiddenDriveLocked": "请先验证身份开启密码箱",
                    "FileNameIllegal": "文件名称违规，无法分享",
                    "InvalidParameter.FileIdList": "选择的文件过多，无法分享",
                }.get(code)
                if not friendly and re.search(
                        r"daily.?limit|exceed.*limit|分享次数", str(msg), re.I):
                    friendly = "今日分享次数已达上限，请明天再试"
                raise DriveError("alipan", friendly or str(msg), code)
            if status >= 400:
                raise DriveError("alipan", f"接口返回 HTTP {status}", status)
            return data
        raise DriveError("alipan", "分享接口调用失败")

    def login_status(self) -> dict:
        if not self._refresh and not self._access:
            return {"ok": False, "account": None, "reason": "未登录"}
        try:
            d = self._fetch_profile() or {}
            # vip_identity=member 只是普通账号身份，不代表付费会员；
            # 以 vip_expire_at 或明确 vip/svip 标识判断
            identity = str(d.get("vip_identity") or "").lower()
            vip_exp = d.get("vip_expire_at")
            is_vip = bool(vip_exp) or identity in ("vip", "svip", "super_vip")
            label = "VIP" if is_vip else "非会员"
            return {"ok": True,
                    "account": self._nickname or "阿里云盘账号",
                    "vip": {"label": label,
                            "expire": self._fmt_expire(vip_exp)}}
        except AuthExpired:
            return {"ok": False, "account": None, "reason": "登录已失效"}
        except Exception as e:
            return {"ok": False, "account": None, "reason": str(e)}

    def ensure_auth(self) -> None:
        if not self._refresh and not self._access:
            raise AuthExpired("alipan", "未登录，请先扫码登录")
        try:
            self._request("/v2/user/get", {})
        except AuthExpired:
            raise AuthExpired("alipan", "登录已失效，请重新扫码登录")

    def set_cookie(self, cookie: str) -> dict:
        token = _parse_refresh_input(cookie)
        self._refresh = token
        self._access = ""
        self._expire_at = 0
        self._user_id = ""
        self._nickname = ""
        self._reset_drive_state()
        self._save()
        if not self._refresh_token(force=True):
            self._save()
            raise DriveError("alipan", "refresh_token 无效或已过期")
        st = self.login_status()
        if not st.get("ok"):
            raise DriveError("alipan", st.get("reason") or "登录失败")
        return st

    def logout(self) -> None:
        self._access = ""
        self._refresh = ""
        self._expire_at = 0
        self._user_id = ""
        self._nickname = ""
        self._reset_drive_state()
        self._qr_sessions.clear()
        self._devices.clear()

    def create_qrcode(self) -> dict:
        url = f"{PASSPORT}/newlogin/qrcode/generate.do?{PASSPORT_QUERY}"
        form = {
            "appName": QR_APP, "fromSite": "52", "appEntrance": "web",
            "isMobile": "false", "lang": "zh_CN",
        }
        status, data, text = self._http(
            url, headers=self._headers(), form=form, timeout=15)
        if status == 0:
            raise DriveError("alipan", f"二维码生成失败：{text}")
        inner = ((data.get("content") or {}).get("data")
                 or data.get("data") or data)
        t = str(_deep_find(inner, ["t", "tid", "token"]) or "")
        ck = str(_deep_find(inner, ["ck", "checkCode"]) or "")
        content = str(_deep_find(inner, [
            "codeContent", "code_content", "qrCodeUrl", "qr_code_url", "url"]) or "")
        if not t or not ck or not content:
            raise DriveError("alipan", "二维码生成失败，上游未返回必要参数")
        low = content.lower()
        if content.startswith("data:image/") or re.search(
                r"\.(png|jpe?g|gif|svg|webp)(\?|$)", low):
            qr_image = content
        else:
            qr_image = ("https://api.qrserver.com/v1/create-qr-code/"
                        "?size=220x220&data=" + quote(content, safe=""))
        token = uuid.uuid4().hex
        self._qr_sessions[token] = {"t": t, "ck": ck}
        return {"qr_token": token, "qr_image": qr_image,
                "login_url": content, "status": "waiting",
                "message": "请使用阿里云盘 App 扫码并在手机端确认登录。"}

    def poll_qrcode(self, qr_token: str) -> dict:
        sess = self._qr_sessions.get(qr_token)
        if not sess:
            return {"status": "expired", "message": "扫码会话不存在，请重新获取。"}
        url = f"{PASSPORT}/newlogin/qrcode/query.do?{PASSPORT_QUERY}"
        form = {
            "t": sess["t"], "ck": sess["ck"], "appName": QR_APP,
            "appEntrance": "web", "isMobile": "false", "lang": "zh_CN",
        }
        status, data, text = self._http(
            url, headers=self._headers(), form=form, timeout=15)
        if status == 0:
            raise DriveError("alipan", f"查询扫码状态失败：{text}")
        inner = ((data.get("content") or {}).get("data")
                 or data.get("data") or data)
        raw = str(inner.get("qrCodeStatus")
                  or inner.get("qr_code_status") or "").upper()
        if raw == "CONFIRMED":
            biz = inner.get("bizExt") or inner.get("biz_ext") or ""
            login = self._decode_biz_ext(biz)
            tokens = _norm_tokens(login.get("pds_login_result") or login)
            if not tokens.get("refresh_token"):
                return {"status": "waiting",
                        "message": "扫码已确认，但未返回登录令牌，请稍后重新扫码。"}
            self._store_tokens(tokens)
            self._qr_sessions.pop(qr_token, None)
            st = self.login_status()
            return {"status": "confirmed",
                    "account": st.get("account"), "message": "登录成功。"}
        if raw in ("EXPIRED",):
            self._qr_sessions.pop(qr_token, None)
            return {"status": "expired", "message": "二维码已过期，请重新获取。"}
        if raw in ("CANCELED", "CANCELLED"):
            self._qr_sessions.pop(qr_token, None)
            return {"status": "canceled", "message": "扫码已取消。"}
        if raw in ("SCANED", "SCANNED"):
            return {"status": "scanned", "message": "已扫码，请在手机上确认。"}
        return {"status": "waiting", "message": "等待扫码或手机端确认。"}

    @staticmethod
    def _decode_biz_ext(biz) -> dict:
        if isinstance(biz, dict):
            return biz
        if not biz:
            return {}
        text = str(biz)
        try:
            raw = base64.b64decode(text)
            for enc in ("utf-8", "gb18030"):
                try:
                    return json.loads(raw.decode(enc))
                except Exception:
                    continue
        except Exception:
            pass
        try:
            return json.loads(text)
        except Exception:
            return {}

    def list_dir(self, folder_id: str) -> list:
        self.ensure_auth()
        drive = self._ensure_drive_id()
        parent = _root(folder_id)
        out = []
        marker = ""
        for _ in range(100):
            d = self._request("/v2/file/list", {
                "drive_id": drive,
                "parent_file_id": parent,
                "limit": 100,
                "order_by": "name",
                "order_direction": "ASC",
                "fields": "*",
                "image_thumbnail_process": "image/resize,w_256/format,jpeg",
                "video_thumbnail_process": "video/snapshot,t_1000,f_jpg,w_256",
                **({"marker": marker} if marker else {}),
            })
            items = d.get("items") or []
            for x in items:
                out.append(self._map_item(x, parent))
            marker = str(d.get("next_marker") or "")
            if not marker or not items:
                break
        return [x for x in out if x]

    @staticmethod
    def _map_item(x: dict, parent: str = "") -> dict:
        if not isinstance(x, dict):
            return {}
        fid = x.get("file_id") or x.get("fileId") or x.get("id")
        if not fid:
            return {}
        is_dir = str(x.get("type") or "") == "folder"
        return {
            "id": str(fid),
            "name": x.get("name") or x.get("file_name") or "",
            "size": int(x.get("size") or 0),
            "is_dir": is_dir,
            "mtime": _ts(x.get("updated_at") or x.get("created_at")),
            "format": "" if is_dir else str(x.get("file_extension") or ""),
            "parent_id": str(x.get("parent_file_id") or parent or ""),
            "drive_id": str(x.get("drive_id") or ""),
            "sha1": (str(x.get("content_hash") or "").lower()
                     if str(x.get("content_hash_name") or "").lower() == "sha1"
                     else ""),
        }

    def _dir_meta(self, file_id: str) -> dict:
        fid = str(file_id or "")
        if not fid or fid == "root":
            return {}
        if fid in self._dir_cache:
            return self._dir_cache[fid]
        drive = self._ensure_drive_id()
        try:
            meta = self._request("/v2/file/get",
                                 {"drive_id": drive, "file_id": fid})
        except Exception:
            return {}
        if meta:
            if len(self._dir_cache) >= 2000:
                self._dir_cache.clear()
            self._dir_cache[fid] = meta
        return meta

    def _parents_of(self, parent_id: str):
        chain, cur, seen = [], str(parent_id or ""), set()
        while cur and cur != "root" and cur not in seen:
            seen.add(cur)
            m = self._dir_meta(cur)
            if not m:
                break
            chain.append({"id": cur, "name": str(m.get("name") or "")})
            cur = str(m.get("parent_file_id") or "root")
        chain.reverse()
        return chain

    def search(self, keyword: str, folder_id: str = "0",
               page: int = 1, limit: int = 100,
               scope: str = "current", cursor: str = "") -> dict:
        kw = (keyword or "").strip()
        page = max(1, int(page or 1))
        limit = min(100, max(1, int(limit or 100)))
        if not kw:
            return {"items": [], "total": 0, "page": page,
                    "has_more": False, "next_cursor": ""}
        self.ensure_auth()
        drive = self._ensure_drive_id()
        parent = _root(folder_id)
        safe = kw.replace("\\", "\\\\").replace("'", "\\'")
        marker = str(cursor or "")

        def fetch(mark: str) -> dict:
            body = {
                "drive_id": drive,
                "query": f"name match '{safe}'",
                "limit": limit,
            }
            if mark:
                body["marker"] = mark
            return self._request("/adrive/v3/file/search", body)

        def collect(d: dict, filtered: bool):
            rows = d.get("items") or []
            out = []
            for x in rows:
                item = self._map_item(x, parent)
                if not item:
                    continue
                pid = str(x.get("parent_file_id") or item.get("parent_id") or "")
                parents = self._parents_of(pid)
                if filtered and parent != "root":
                    in_scope = (pid == parent or
                                any(p["id"] == parent for p in parents))
                    if not in_scope:
                        continue
                if str(item["id"]) == str(folder_id or ""):
                    continue
                item["parents"] = parents
                item["rel_path"] = "/" + "/".join(
                    [p["name"] for p in parents] + [item["name"]])
                out.append(item)
            return out, rows

        if scope == "all":
            d = fetch(marker)
            out, _rows = collect(d, False)
            nxt = str(d.get("next_marker") or "")
            return {
                "items": out,
                "total": int(d.get("total_count") or len(out)),
                "page": page,
                "has_more": bool(nxt),
                "next_cursor": nxt,
            }

        # 当前目录：阿里只能全盘搜，后端按父链过滤。最多连续拉 3 页，
        # 避免当前目录结果稀疏时一次请求拖太久。
        out = []
        for _ in range(3):
            d = fetch(marker)
            got, rows = collect(d, True)
            out.extend(got)
            marker = str(d.get("next_marker") or "")
            if not marker or len(out) >= limit or not rows:
                break
        return {
            "items": out,
            "total": len(out),
            "page": page,
            "has_more": bool(marker),
            "next_cursor": marker if marker else "",
        }

    def get_download_url(self, file_id: str) -> str:
        self.ensure_auth()
        drive = self._ensure_drive_id()
        fid = _root(file_id)
        try:
            d = self._request("/v2/file/get_download_url", {
                "drive_id": drive, "file_id": fid, "expire_sec": 900})
            url = (d.get("url") or d.get("cdn_url")
                   or d.get("internal_url") or "")
            if url:
                return url
        except AuthExpired:
            raise
        except DriveError:
            pass
        d = self._android_request("/v2/file/get_download_url", {
            "drive_id": drive, "file_id": fid, "expire_sec": 14400})
        url = d.get("url") or d.get("cdn_url") or d.get("internal_url") or ""
        if url:
            return url
        raise DriveError("alipan", "未取得下载直链（可能受客户端下载限制）")

    def _file_info(self, file_id: str) -> dict:
        fid = _root(file_id)
        last = None
        for drive in self._drive_ids() or [self._ensure_drive_id()]:
            try:
                return self._request("/v2/file/get", {
                    "drive_id": drive, "file_id": fid})
            except DriveError as e:
                last = e
        if last:
            raise last
        raise DriveError("alipan", "未找到文件")

    def get_file_name(self, file_id: str) -> str:
        try:
            return str(self._file_info(file_id).get("name") or "")
        except Exception:
            return ""

    def get_file_size(self, file_id: str) -> int:
        try:
            return int(self._file_info(file_id).get("size") or 0)
        except Exception:
            return 0

    def download_user_agent(self) -> str:
        return UA

    def download_headers(self) -> dict:
        return {"Referer": REFERER}

    def quota(self) -> dict:
        try:
            drive = self._ensure_drive_id()
            d = self._request("/v2/drive/get", {"drive_id": drive})
            used = int(d.get("used_size") or 0)
            total = int(d.get("total_size") or 0)
            return {"used": used, "total": total}
        except Exception:
            return {"used": None, "total": None}

    def mkdir(self, parent_id: str, name: str) -> str:
        self.ensure_auth()
        drive = self._ensure_drive_id()
        d = self._request("/v2/file/create", {
            "drive_id": drive,
            "parent_file_id": _root(parent_id),
            "name": name,
            "type": "folder",
            "check_name_mode": "refuse",
        })
        fid = d.get("file_id") or d.get("fileId")
        if not fid:
            raise DriveError("alipan", "创建文件夹失败：未返回 file_id")
        return str(fid)

    def rename(self, file_id: str, new_name: str) -> None:
        self.ensure_auth()
        drive = self._ensure_drive_id()
        self._request("/v2/file/update", {
            "drive_id": drive,
            "file_id": _root(file_id),
            "name": new_name,
            "check_name_mode": "refuse",
        })

    def move(self, ids: list, target_id: str) -> None:
        self.ensure_auth()
        if not ids:
            raise DriveError("alipan", "没有可移动的文件")
        drive = self._ensure_drive_id()
        to = _root(target_id)
        for fid in ids:
            self._request("/v2/file/move", {
                "drive_id": drive,
                "file_id": _root(fid),
                "to_parent_file_id": to,
                "check_name_mode": "auto_rename",
                "auto_rename": True,
            })

    def copy(self, ids: list, target_id: str) -> None:
        self.ensure_auth()
        if not ids:
            raise DriveError("alipan", "没有可复制的文件")
        drive = self._ensure_drive_id()
        to = _root(target_id)
        for fid in ids:
            self._request("/v2/file/copy", {
                "drive_id": drive,
                "file_id": _root(fid),
                "to_drive_id": drive,
                "to_parent_file_id": to,
                "check_name_mode": "auto_rename",
                "auto_rename": True,
            })

    def delete(self, ids: list, parent_id: str = "0") -> None:
        self.ensure_auth()
        if not ids:
            raise DriveError("alipan", "没有可删除的文件")
        drive = self._ensure_drive_id()
        for fid in ids:
            self._request("/v2/recyclebin/trash", {
                "drive_id": drive, "file_id": _root(fid)})

    def exists(self, parent_id: str, name: str):
        try:
            for x in self.list_dir(parent_id):
                if x.get("name") == name:
                    return x
        except Exception:
            return None
        return None

    def _trash_page(self, marker: str = "", limit: int = 100) -> dict:
        drive = self._ensure_drive_id()
        return self._request("/v2/recyclebin/list", {
            "drive_id": drive, "limit": int(limit),
            "order_by": "name", "order_direction": "ASC",
            **({"marker": marker} if marker else {})})

    def list_trash(self, page: int = 1, page_size: int = 50) -> dict:
        self.ensure_auth()
        drive = self._ensure_drive_id()
        rows = []
        marker = ""
        for _ in range(100):
            d = self._request("/v2/recyclebin/list", {
                "drive_id": drive, "limit": 100,
                "order_by": "name", "order_direction": "ASC",
                **({"marker": marker} if marker else {})})
            items = d.get("items") or []
            rows.extend(items)
            marker = str(d.get("next_marker") or "")
            if not marker or not items:
                break
        p = max(1, int(page or 1))
        n = min(100, max(1, int(page_size or 50)))
        start = (p - 1) * n
        out = []
        for x in rows[start:start + n]:
            fid = x.get("file_id") or x.get("fileId")
            if not fid:
                continue
            is_dir = str(x.get("type") or "") == "folder"
            out.append({
                "id": str(fid), "fid": str(fid),
                "name": x.get("name") or "",
                "is_dir": is_dir,
                "size": int(x.get("size") or 0),
                "deleted_at": _ts(x.get("updated_at") or x.get("created_at")),
            })
        return {"items": out, "total": len(rows), "page": p,
                "page_size": n, "has_more": start + n < len(rows),
                "can_restore": True}

    def restore_trash(self, ids: list) -> dict:
        self.ensure_auth()
        vals = [str(x) for x in (ids or []) if str(x)]
        if not vals:
            raise DriveError("alipan", "请选择要还原的项目")
        drive = self._ensure_drive_id()
        for fid in vals:
            self._request("/v2/recyclebin/restore",
                          {"drive_id": drive, "file_id": fid})
        return {"count": len(vals)}

    def purge_trash(self, ids: list) -> dict:
        self.ensure_auth()
        vals = [str(x) for x in (ids or []) if str(x)]
        if not vals:
            raise DriveError("alipan", "请选择要彻底删除的项目")
        drive = self._ensure_drive_id()
        for fid in vals:
            self._request("/v2/file/delete", {"drive_id": drive, "file_id": fid})
        return {"count": len(vals)}

    def empty_trash(self) -> dict:
        self.ensure_auth()
        total = 0
        # 每轮只拉第 1 页（删除后条目会前移），不要每次 list_trash 全量列举
        for _ in range(2000):
            d = self._trash_page("", 100)
            rows = d.get("items") or []
            ids = [str(x.get("file_id") or x.get("fileId") or "")
                   for x in rows]
            ids = [i for i in ids if i]
            if not ids:
                break
            total += self.purge_trash(ids).get("count", 0)
        return {"count": total}

    def list_my_shares(self, page: int = 1, page_size: int = 50) -> dict:
        self.ensure_auth()
        p = max(1, int(page or 1))
        n = min(100, max(1, int(page_size or 50)))
        marker = "" if p <= 1 else str((p - 1) * n)
        d = self._request_share("/adrive/v3/share_link/list", {
            "creator": self._user_id,
            "include_canceled": False,
            "category": "file,album",
            "limit": n,
            "marker": marker,
            "order_by": "created_at",
            "order_direction": "DESC",
        })
        items = []
        for x in (d.get("items") or []):
            sid = str(x.get("share_id") or x.get("shareId") or "")
            if not sid:
                continue
            expired = bool(x.get("expired"))
            status = str(x.get("status") or "")
            canceled = bool(x.get("canceled")) or status in ("canceled", "cancelled")
            items.append({
                "id": sid,
                "name": x.get("share_name") or x.get("display_name") or sid,
                "url": x.get("share_url") or f"{SHARE_WWW}/s/{sid}",
                "access_code": x.get("share_pwd") or "",
                "target_id": str(x.get("file_id") or ""),
                "expire_desc": _ts_desc({"expiration": x.get("expiration")}),
                "created_at": _ts(x.get("created_at")),
                "state": "已取消" if canceled else ("已过期" if expired else "正常"),
            })
        return {"items": items, "total": len(items), "page": p,
                "page_size": n, "has_more": bool(d.get("next_marker"))}

    def create_share(self, file_id: str, name: str = "", expire_days: int = 0,
                     access_mode: str = "none", access_code: str = "",
                     guest_fill: bool = False, free_extract: bool = True,
                     paid: bool = False, pay_amount: float = 0,
                     resource_desc: str = "", auto_fill_code: bool = False) -> dict:
        if paid:
            raise DriveError("alipan", "阿里云盘暂不支持付费分享")
        self.ensure_auth()
        fid = str(file_id or "").strip()
        if not fid:
            raise DriveError("alipan", "缺少要分享的文件")
        info = self._file_info(fid)
        drive_id = str(info.get("drive_id") or self._ensure_drive_id())
        days = int(expire_days or 0)
        expiration = ""
        if days > 0:
            expiration = (datetime.now(timezone.utc)
                          + timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        mode = str(access_mode or "none").lower()
        pwd = ""
        if mode == "custom":
            pwd = str(access_code or "").strip()
            if not re.fullmatch(r"[A-Za-z0-9]{4}", pwd):
                raise DriveError("alipan", "阿里云盘提取码需为 4 位字母或数字")
        elif mode == "random":
            pwd = "".join(secrets.choice("abcdefghijklmnopqrstuvwxyz0123456789")
                          for _ in range(4))
        elif mode == "paid":
            raise DriveError("alipan", "阿里云盘暂不支持付费分享")
        d = self._request_share("/adrive/v2/share_link/create", {
            "drive_id": drive_id,
            "file_id_list": [fid],
            "expiration": expiration,
            "share_pwd": pwd,
        })
        sid = str(d.get("share_id") or "")
        if not sid:
            raise DriveError("alipan", "创建分享失败：未返回 share_id")
        url = str(d.get("share_url") or f"{SHARE_WWW}/s/{sid}")
        code = str(d.get("share_pwd") or pwd or "")
        desc = "永久" if not d.get("expiration") else _ts_desc(d)
        return {
            "id": sid,
            "name": str(d.get("share_name") or info.get("name") or name or ""),
            "url": url,
            "access_code": code,
            "expire_desc": desc,
            "full_share_msg": str(d.get("full_share_msg") or ""),
        }

    def cancel_shares(self, ids: list) -> dict:
        self.ensure_auth()
        vals = [str(x) for x in (ids or []) if str(x)]
        if not vals:
            raise DriveError("alipan", "请选择要取消的分享")
        for sid in vals:
            self._request_share("/adrive/v2/share_link/cancel",
                                {"share_id": sid})
        return {"count": len(vals)}

    @staticmethod
    def parse_share_url(url: str) -> str:
        m = re.search(r"(?:alipan\.com|aliyundrive\.com)/s/([A-Za-z0-9_-]+)",
                      str(url or ""))
        if m:
            return m.group(1)
        m = re.search(r"share_id=([A-Za-z0-9_-]+)", str(url or ""))
        if m:
            return m.group(1)
        raise DriveError("alipan", "无法识别的阿里云盘分享链接")

    def _share_token(self, share_id: str, pwd: str = "") -> str:
        body = {"share_id": share_id, "share_pwd": pwd or ""}
        status, data, text = self._http(
            API + "/v2/share_link/get_share_token",
            headers=self._headers(), json_body=body, timeout=20)
        if status == 0:
            status, data, text = self._http(
                API_FALLBACK + "/v2/share_link/get_share_token",
                headers=self._headers(), json_body=body, timeout=20)
        code = str(data.get("code") or "")
        if code:
            if re.search(r"NeedPassword", code):
                raise DriveError("alipan", "该分享需要提取码", code)
            if re.search(r"PasswordWrong|InvalidResource\.SharePwd", code):
                raise DriveError("alipan", "提取码错误", code)
            if re.search(r"ShareLinkExpired", code):
                raise DriveError("alipan", "分享链接已过期", code)
            if re.search(r"Cancelled|Deleted", code):
                raise DriveError("alipan", "分享链接已取消", code)
            if re.search(r"NotFound", code):
                raise DriveError("alipan", "分享链接不存在或已失效", code)
            raise DriveError("alipan", self._err_text(data, text), code)
        token = str(data.get("share_token") or "")
        if not token:
            raise DriveError("alipan", "获取分享访问令牌失败")
        return token

    def _share_title(self, share_id: str) -> str:
        try:
            status, data, _ = self._http(
                API + "/adrive/v2/share_link/get_share_by_anonymous",
                headers=self._headers(), json_body={"share_id": share_id},
                timeout=15)
            if not status:
                return ""
            return str(data.get("share_name") or data.get("share_title")
                       or data.get("name") or "")
        except Exception:
            return ""

    def resolve_share(self, url: str, code: str = "") -> dict:
        share_id = self.parse_share_url(url)
        pwd = str(code or "").strip()
        if not pwd:
            q = parse_qs(urlparse(str(url or "")).query)
            pwd = (q.get("pwd") or q.get("password") or [""])[0]
            if not pwd:
                m = re.search(r"提取码[:：\s]*([A-Za-z0-9]{4})", str(url or ""))
                if m:
                    pwd = m.group(1)
        token = self._share_token(share_id, pwd)
        return {
            "drive": "alipan",
            "share_id": share_id,
            "share_token": token,
            "share_pwd": pwd,
            "share_title": self._share_title(share_id),
            "share_url": url,
        }

    def list_share(self, share_ctx: dict, folder_id: str = "0") -> dict:
        ctx = share_ctx or {}
        share_id = str(ctx.get("share_id") or "")
        token = str(ctx.get("share_token") or "")
        pwd = str(ctx.get("share_pwd") or "")
        if not share_id:
            raise DriveError("alipan", "分享上下文缺少 share_id")
        if not token:
            token = self._share_token(share_id, pwd)
            ctx["share_token"] = token
        parent = _root(folder_id)
        out = []
        marker = ""
        for _ in range(100):
            try:
                d = self._request("/v2/file/list", {
                    "share_id": share_id,
                    "parent_file_id": parent,
                    "limit": 100,
                    "order_by": "name",
                    "order_direction": "ASC",
                    "fields": "*",
                    **({"marker": marker} if marker else {}),
                }, headers={"x-share-token": token})
            except DriveError as e:
                if re.search(r"ShareLinkToken|share.*token", str(e), re.I):
                    token = self._share_token(share_id, pwd)
                    ctx["share_token"] = token
                    d = self._request("/v2/file/list", {
                        "share_id": share_id,
                        "parent_file_id": parent,
                        "limit": 100,
                        "order_by": "name",
                        "order_direction": "ASC",
                        "fields": "*",
                        **({"marker": marker} if marker else {}),
                    }, headers={"x-share-token": token})
                else:
                    raise
            items = d.get("items") or []
            for x in items:
                it = self._map_item(x, parent)
                if it:
                    it["share_fid_token"] = it["id"]
                    out.append(it)
            marker = str(d.get("next_marker") or "")
            if not marker or not items:
                break
        return {"folder_id": folder_id or "0", "items": out,
                "title": str(ctx.get("share_title") or "")}

    def save_share(self, share_ctx: dict, ids: list, target_id: str = "0") -> dict:
        self.ensure_auth()
        ctx = share_ctx or {}
        share_id = str(ctx.get("share_id") or "")
        token = str(ctx.get("share_token") or "")
        pwd = str(ctx.get("share_pwd") or "")
        if not share_id:
            raise DriveError("alipan", "分享上下文缺少 share_id")
        if not token:
            token = self._share_token(share_id, pwd)
            ctx["share_token"] = token
        drive = self._ensure_drive_id()
        to = _root(target_id)
        reqs = []
        for it in (ids or []):
            if isinstance(it, dict):
                fid = it.get("fid") or it.get("id")
            else:
                fid = it
            if not fid:
                continue
            fid = str(fid)
            reqs.append({
                "body": {
                    "file_id": fid,
                    "share_id": share_id,
                    "to_drive_id": drive,
                    "to_parent_file_id": to,
                    "auto_rename": True,
                },
                "headers": {"Content-Type": "application/json"},
                "id": fid,
                "method": "POST",
                "url": "/file/copy",
            })
        if not reqs:
            raise DriveError("alipan", "未选择要转存的文件")
        d = self._request("/adrive/v2/batch", {
            "requests": reqs, "resource": "file",
        }, headers={"x-share-token": token})
        file_ids = []
        first_err = ""
        for r in (d.get("responses") or []):
            status = int(r.get("status") or 0)
            body = r.get("body") or {}
            if 200 <= status < 300:
                file_ids.append(str(body.get("file_id") or body.get("fileId") or ""))
            else:
                first_err = first_err or str(
                    body.get("message") or body.get("code") or status)
        if not file_ids and first_err:
            raise DriveError("alipan", f"转存失败：{first_err}")
        return {"ok": True, "saved": len(file_ids),
                "file_ids": file_ids, "target_id": target_id or "0"}

    def _sha1(self, path: str, on_progress=None, should_cancel=None) -> str:
        h = hashlib.sha1()
        total = os.path.getsize(path)
        done = 0
        with open(path, "rb") as f:
            while True:
                if should_cancel and should_cancel():
                    raise DriveError("alipan", "上传已取消")
                chunk = f.read(1024 * 1024)
                if not chunk:
                    break
                h.update(chunk)
                done += len(chunk)
                if on_progress and total:
                    on_progress(round(20.0 * done / total, 2))
        return h.hexdigest()

    def instant_probe_hint(self) -> str:
        return "阿里云盘秒传需要 proof_code，必须读取本地文件"

    def upload(self, local_path: str, parent_id: str, on_progress=None,
               pre_md5: str = "", pre_sha1: str = "", on_bytes=None,
               before_bytes=None, allow_instant: bool = True,
               should_cancel=None, on_multipart=None, should_abort=None,
               on_part=None, up_info: dict | None = None,
               on_stage=None) -> str:
        self.ensure_auth()
        if not local_path or not os.path.isfile(local_path):
            raise DriveError("alipan", f"文件不存在: {local_path}")
        drive = self._ensure_drive_id()
        name = os.path.basename(local_path)
        size = os.path.getsize(local_path)
        if on_progress:
            on_progress(0.0)
        sha1 = pre_sha1 or self._sha1(local_path, on_progress, should_cancel)
        if on_multipart:
            try:
                on_multipart(None)
            except Exception:
                pass
        count = max(1, (size + PART_SIZE - 1) // PART_SIZE)
        parts = ([{"part_number": i} for i in range(1, count + 1)]
                 if size > 0 else [])
        base = {
            "drive_id": drive,
            "parent_file_id": _root(parent_id),
            "name": name,
            "type": "file",
            "size": size,
            "check_name_mode": "auto_rename",
            "part_info_list": parts,
        }
        created = None
        if not allow_instant:
            created = self._request("/v2/file/create", base)
        else:
            # 秒传握手（对齐网页端）：
            # >=1MB 先发前 1KB SHA1(pre_hash)，命中时服务端返回 PreHashMatched；
            # 再用完整 SHA1 + proof_code + proof_version 换 rapid_upload。
            # <1MB 直接走完整 SHA1 + proof_code。
            if size >= 1024 * 1024:
                try:
                    with open(local_path, "rb") as f:
                        pre_hash = hashlib.sha1(f.read(1024)).hexdigest()
                except Exception:
                    pre_hash = ""
                if pre_hash:
                    body1 = dict(base)
                    body1["pre_hash"] = pre_hash
                    try:
                        created = self._request("/v2/file/create", body1)
                    except DriveError as e:
                        if not re.search(r"PreHashMatched", str(e), re.I):
                            created = None
            if created is None:
                proof = ""
                if size > 0:
                    try:
                        md5hex = hashlib.md5(self._access.encode()).hexdigest()
                        offset = int(md5hex[:16], 16) % size
                        with open(local_path, "rb") as f:
                            f.seek(offset)
                            buf = f.read(8)
                        proof = base64.b64encode(buf).decode()
                    except Exception:
                        proof = ""
                body2 = dict(base)
                body2["content_hash"] = sha1
                body2["content_hash_name"] = "sha1"
                if proof:
                    body2["proof_version"] = "v1"
                    body2["proof_code"] = proof
                try:
                    created = self._request("/v2/file/create", body2)
                except DriveError as e:
                    if re.search(r"PreHashMatched", str(e), re.I):
                        created = self._request("/v2/file/create", dict(base))
                    else:
                        raise
        file_id = str(created.get("file_id") or "")
        upload_id = str(created.get("upload_id") or "")
        if not file_id:
            raise DriveError("alipan", "上传创建失败：未返回 file_id")
        if created.get("rapid_upload") is True or created.get("exist") is True:
            if on_stage:
                try:
                    on_stage("hit")
                except Exception:
                    pass
            if up_info is not None:
                up_info["instant"] = True
            if on_progress:
                on_progress(100.0)
            return file_id
        if on_stage:
            try:
                on_stage("miss")
            except Exception:
                pass
        urls = {}
        for p in (created.get("part_info_list") or []):
            if p.get("part_number") and p.get("upload_url"):
                urls[int(p["part_number"])] = p["upload_url"]
        if size > 0 and not urls:
            d = self._request("/v2/file/get_upload_url", {
                "drive_id": drive, "file_id": file_id,
                "upload_id": upload_id,
                "part_info_list": [{"part_number": i}
                                   for i in range(1, count + 1)],
            })
            for p in (d.get("part_info_list") or []):
                if p.get("part_number") and p.get("upload_url"):
                    urls[int(p["part_number"])] = p["upload_url"]
        if size == 0:
            # 空文件没有分片地址，服务端 create 成功即视为完成
            if upload_id:
                try:
                    self._request("/v2/file/complete", {
                        "drive_id": drive, "file_id": file_id,
                        "upload_id": upload_id,
                    }, timeout=120)
                except Exception:
                    pass
            if on_progress:
                on_progress(100.0)
            return file_id
        done = 0
        with open(local_path, "rb") as f:
            for n in range(1, count + 1):
                if should_cancel and should_cancel():
                    raise DriveError("alipan", "上传已取消")
                if should_abort and should_abort():
                    raise DriveError("alipan", "上传已取消")
                url = urls.get(n)
                if not url:
                    raise DriveError("alipan", f"缺少第 {n} 个分片的上传地址")
                chunk = f.read(PART_SIZE)
                if before_bytes:
                    try:
                        before_bytes(len(chunk))
                    except Exception:
                        pass
                t0 = time.time()
                r = None
                last_err = None
                for _try in range(3):
                    try:
                        r = self._client.put(url, content=chunk, timeout=120)
                        if r.status_code < 400:
                            break
                        last_err = f"HTTP {r.status_code}"
                    except Exception as e:
                        last_err = str(e)
                    if _try < 2:
                        time.sleep(0.8 * (_try + 1))
                if r is None or r.status_code >= 400:
                    raise DriveError("alipan", f"分片上传失败：{last_err}")
                done += len(chunk)
                if on_bytes:
                    try:
                        on_bytes(len(chunk))
                    except Exception:
                        pass
                if on_part:
                    try:
                        on_part(len(chunk), time.time() - t0)
                    except Exception:
                        pass
                if on_progress:
                    on_progress(round(20.0 + 75.0 * done / max(1, size), 2))
        if upload_id:
            self._request("/v2/file/complete", {
                "drive_id": drive, "file_id": file_id,
                "upload_id": upload_id,
            }, timeout=120)
        if on_progress:
            on_progress(100.0)
        return file_id


def _ts_desc(x: dict) -> str:
    exp = x.get("expiration") or x.get("expire_time") or ""
    if not exp:
        return "永久"
    if isinstance(exp, str) and exp.isdigit():
        exp = int(exp)
    t = _ts(exp) // 1000
    if not t:
        return "永久"
    try:
        return time.strftime("%Y-%m-%d", time.localtime(t))
    except Exception:
        return "永久"
