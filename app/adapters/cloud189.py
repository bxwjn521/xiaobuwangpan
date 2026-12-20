"""天翼云盘适配器（扫码登录，个人云）

参考飞牛 cloud189 应用（/workspace/参考源码/cloud189）。
认证：扫码 → getSessionForPC 换 sessionKey/sessionSecret；
请求：HMAC-SHA1 签名 + clientSuffix；分享/回收站需要网页 Cookie（COOKIE_LOGIN_USER）。
"""
import email.utils
import hashlib
import hmac
import json
import logging
import random
import re
import time
import uuid
from urllib.parse import urlparse, urljoin, parse_qs, quote

import httpx

from .base import DriveAdapter, AuthExpired, DriveError
from .. import config

_log = logging.getLogger("cloud189")

APP_ID = "9317140619"
WEB_URL = "https://cloud.189.cn"
AUTH_URL = "https://open.e.189.cn"
API_URL = "https://api.cloud.189.cn"
UPLOAD_URL = "https://upload.cloud.189.cn"
RETURN_URL = "https://m.cloud.189.cn/zhuanti/2020/loginErrorPc/index.html"
CLIENT_TYPE = "10020"
PC = "TELEPC"
VERSION = "7.2.4.0"
CHANNEL_ID = "web_cloud.189.cn"
ROOT_ID = "-11"
ACCOUNT_TYPE = "02"
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")

_QR = {}
_LOGIN = {}


def _cleanup_login_sessions():
    """清理超过 30 分钟仍未完成的扫码/账密登录会话，关闭其 HTTP 客户端。"""
    now = time.time()
    for box in (_QR, _LOGIN):
        for k, v in list(box.items()):
            ts = float(v.get("created_at") or 0)
            if ts and now - ts > 1800:
                c = v.get("client")
                try:
                    if c is not None:
                        c.close()
                except Exception:
                    pass
                box.pop(k, None)


def _rsa_hex(pub_key: str, text: str) -> str:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import padding
    pem = ("-----BEGIN PUBLIC KEY-----\n" + (pub_key or "").strip()
           + "\n-----END PUBLIC KEY-----").encode()
    key = serialization.load_pem_public_key(pem)
    return key.encrypt(str(text).encode("utf-8"), padding.PKCS1v15()).hex().upper()


def _need_web_verify(code, msg) -> bool:
    try:
        c = int(code or 0)
    except Exception:
        c = 0
    if c == -10320:
        return True
    text = str(msg or "")
    return any(k in text for k in ("图形", "行为验证", "滑动", "拖动", "安全验证",
                                   "完成验证", "其他登录方式", "captcha", "CAPTCHA"))


def _root(fid) -> str:
    v = "" if fid is None else str(fid)
    return ROOT_ID if v in ("0", "") else v


def _mask_phone(mobile: str) -> str:
    s = re.sub(r"\D", "", str(mobile or ""))
    if len(s) >= 7:
        return s[:3] + "****" + s[-4:]
    return s


def _client_suffix() -> dict:
    return {
        "clientType": PC,
        "version": VERSION,
        "channelId": CHANNEL_ID,
        "rand": f"{random.randint(0, 99999)}_{random.randint(0, 9999999999)}",
    }


def _aes_hex(data: str, secret: str) -> str:
    from cryptography.hazmat.primitives import padding
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    key = (secret or "")[:16].encode("utf-8")
    padder = padding.PKCS7(128).padder()
    raw = padder.update(data.encode("utf-8")) + padder.finalize()
    enc = Cipher(algorithms.AES(key), modes.ECB()).encryptor()
    return (enc.update(raw) + enc.finalize()).hex().upper()


def _sign(secret: str, session_key: str, method: str, url: str,
          date: str, params: str = "") -> str:
    uri = urlparse(url).path or "/"
    plain = (f"SessionKey={session_key}&Operate={method.upper()}"
             f"&RequestURI={uri}&Date={date}")
    if params:
        plain += f"&params={params}"
    return hmac.new(secret.encode("utf-8"), plain.encode("utf-8"),
                    hashlib.sha1).hexdigest().upper()


def _flat_xml(text: str) -> dict:
    out = {}
    for m in re.finditer(r"<([A-Za-z0-9_]+)(?:\s[^>]*)?>([^<]*)</\1>", text or ""):
        out[m.group(1)] = m.group(2).strip()
    return out


def _parse_session(text: str) -> dict:
    t = (text or "").strip()
    try:
        d = json.loads(t)
    except Exception:
        d = None
    if not isinstance(d, dict):
        d = _flat_xml(t)
    return {
        "res_code": int(d.get("res_code") or d.get("resCode") or 0),
        "res_message": d.get("res_message") or d.get("resMsg") or "",
        "login_name": d.get("loginName") or "",
        "session_key": d.get("sessionKey") or "",
        "session_secret": d.get("sessionSecret") or "",
        "access_token": d.get("accessToken") or "",
        "refresh_token": d.get("refreshToken") or "",
    }


def _qr_date() -> str:
    t = time.localtime()
    base = (f"{t.tm_year}-{t.tm_mon:02d}-{t.tm_mday:02d}"
            f"{t.tm_hour:02d}:{t.tm_min:02d}:{t.tm_sec:02d}")
    return base + f"{random.randint(0, 99):02d}"


def _parse_time(v):
    s = str(v or "").strip()
    if not s:
        return 0
    if s.isdigit():
        n = int(s)
        return n // 1000 if n > 10 ** 12 else n
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
        try:
            return int(time.mktime(time.strptime(s[:19], fmt)))
        except Exception:
            continue
    return 0


class Cloud189Adapter(DriveAdapter):
    key = "cloud189"
    display_name = "天翼云盘"
    capabilities = {
        "copy": True, "move": True, "mkdir": True,
        "trash": True, "share": True, "rename": True,
    }

    def __init__(self, account_id: str | None = None):
        self.account_id = account_id or self.key
        self._dir_cache: dict = {}
        # 天翼会校验网页 Cookie 绑定的出口 IP（cookiesIp 必须等于 curIp）。
        # 之前用 transport=HTTPTransport(local_address="0.0.0.0") 想强制 IPv4，
        # 但这个写法在 httpx 0.28 下并不生效，反而让同一 client 的不同请求
        # 分别走 IPv6 / IPv4，触发 check ip error。这里统一走系统默认出口，
        # 让同一连接池内的请求保持同一协议，Cookie 才能和后续网页请求匹配。
        self._client = httpx.Client(
            timeout=60, follow_redirects=True,
            headers={"User-Agent": UA},
        )
        self._on_account_bound()

    def _on_account_bound(self) -> None:
        d = self._acct_data()
        self._session_key = d.get("session_key") or ""
        self._session_secret = d.get("session_secret") or ""
        self._access = d.get("access_token") or ""
        self._refresh_token = d.get("refresh_token") or ""
        self._cookie = d.get("cookie") or ""
        self._login_name = d.get("login_name") or ""
        self._expire_at = float(d.get("expire_at") or 0)

    # ---------- 持久化 ----------
    def _save(self, **kw):
        d = self._acct_data()
        d.update({
            "session_key": self._session_key,
            "session_secret": self._session_secret,
            "access_token": self._access,
            "refresh_token": self._refresh_token,
            "cookie": self._cookie,
            "login_name": self._login_name,
            "expire_at": self._expire_at,
        })
        d.update(kw)
        self._save_data(d)

    def _apply_session(self, s: dict):
        self._session_key = s.get("session_key") or self._session_key
        self._session_secret = s.get("session_secret") or self._session_secret
        self._access = s.get("access_token") or self._access
        self._refresh_token = s.get("refresh_token") or self._refresh_token
        if s.get("login_name"):
            self._login_name = s["login_name"]
        self._expire_at = time.time() + 3600

    # ---------- 登录 ----------
    def _login_entry(self, client: httpx.Client) -> dict:
        r = client.get(f"{WEB_URL}/api/portal/unifyLoginForPC.action", params={
            "appId": APP_ID, "clientType": CLIENT_TYPE,
            "returnURL": RETURN_URL, "timeStamp": int(time.time() * 1000),
        })
        final = str(r.url)
        text = r.text or ""
        lt = req_id = param_id = referer = captcha_token = encrypt_url = ""
        if "/api/logbox" in final:
            q = parse_qs(urlparse(final).query)
            lt = (q.get("lt") or [""])[0]
            req_id = (q.get("reqId") or [""])[0]
            referer = final
        if not lt or not req_id:
            m = re.search(r'lt\s*=\s*"([^"]+)"', text)
            lt = m.group(1) if m else lt
            m = re.search(r'reqId\s*=\s*"([^"]+)"', text)
            req_id = m.group(1) if m else req_id
            m = re.search(r'paramId\s*=\s*"([^"]+)"', text)
            param_id = m.group(1) if m else param_id
            m = re.search(r"'captchaToken'\s+value='([^']+)'", text)
            captcha_token = m.group(1) if m else ""
            m = re.search(r'encryptUrl\s*=\s*"([^"]+)"', text)
            encrypt_url = m.group(1) if m else ""
            referer = (f"{AUTH_URL}/api/logbox/separate/web/index.html"
                       f"?appId={quote(APP_ID)}&lt={quote(lt)}&reqId={quote(req_id)}"
                       + (f"&encryptUrl={quote(encrypt_url)}" if encrypt_url else ""))
        if not lt or not req_id:
            raise DriveError("cloud189", "获取天翼登录参数失败，请稍后重试")
        if not param_id:
            r2 = client.post(f"{AUTH_URL}/api/logbox/oauth2/appConf.do",
                             data={"version": "2.0", "appKey": APP_ID},
                             headers={"REQID": req_id, "lt": lt,
                                      "Referer": referer or AUTH_URL})
            try:
                cfg = r2.json()
            except Exception:
                cfg = {}
            param_id = str((cfg.get("data") or {}).get("paramId") or "")
            if not param_id:
                raise DriveError("cloud189", "获取登录配置失败（缺少 paramId）")
        return {"lt": lt, "req_id": req_id, "param_id": param_id,
                "referer": referer, "captcha_token": captcha_token}

    @staticmethod
    def _qr_headers(entry: dict, finger: str) -> dict:
        return {
            "REQID": entry["req_id"], "lt": entry["lt"],
            "user-finger": finger,
            "Referer": entry.get("referer") or AUTH_URL,
            "Origin": AUTH_URL,
        }

    def qrcode_start(self) -> dict:
        _cleanup_login_sessions()
        client = httpx.Client(timeout=30, follow_redirects=True,
                              headers={"User-Agent": UA})
        entry = self._login_entry(client)
        finger = f"{random.randint(10**9, 10**10 - 1)}"
        r = client.post(f"{AUTH_URL}/api/logbox/oauth2/getUUID.do",
                        data={"appId": APP_ID},
                        headers=self._qr_headers(entry, finger))
        d = r.json() if r.text.strip().startswith("{") else {}
        uid = str(d.get("uuid") or "")
        enc = str(d.get("encryuuid") or "")
        if int(d.get("result") or 0) != 0 or not uid or not enc:
            raise DriveError("cloud189", d.get("msg") or "获取二维码失败")
        img = client.get(f"{AUTH_URL}/api/logbox/oauth2/image.do",
                         params={"uuid": uid, "REQID": entry["req_id"]},
                         headers={"Referer": entry.get("referer") or AUTH_URL})
        if img.status_code != 200 or len(img.content) <= 1000:
            raise DriveError("cloud189", "二维码图片获取失败")
        handle = uuid.uuid4().hex
        _QR[handle] = {"client": client, "uuid": uid, "encryuuid": enc,
                       "entry": entry, "finger": finger,
                       "created_at": time.time(),
                       "expire_at": time.time() + 180}
        return {"handle": handle, "image": img.content}

    def _session_by_redirect(self, client: httpx.Client, redirect: str) -> dict:
        r = client.post(f"{API_URL}/getSessionForPC.action",
                        params={**_client_suffix(), "returnType": "JSON",
                                "redirectURL": redirect},
                        headers={"X-Request-ID": str(uuid.uuid4())})
        s = _parse_session(r.text)
        if s["res_code"] != 0 or not s["session_key"]:
            raise DriveError("cloud189", s["res_message"] or "换取登录会话失败")
        return s

    def qrcode_poll(self, handle: str) -> dict:
        st = _QR.get(str(handle or ""))
        if not st:
            return {"status": "expired", "msg": "二维码会话已失效"}
        if time.time() > st["expire_at"]:
            _QR.pop(str(handle), None)
            return {"status": "expired"}
        entry = st["entry"]
        r = st["client"].post(
            f"{AUTH_URL}/api/logbox/oauth2/qrcodeLoginState.do",
            data={
                "appId": APP_ID, "encryuuid": st["encryuuid"],
                "date": _qr_date(), "uuid": st["uuid"],
                "returnUrl": RETURN_URL, "clientType": "1",
                "timeStamp": str(int(time.time() * 1000)),
                "cb_SaveName": "3", "isOauth2": "false", "state": "",
                "paramId": entry["param_id"],
            },
            headers=self._qr_headers(entry, st["finger"]))
        try:
            d = r.json()
        except Exception:
            raise DriveError("cloud189", f"扫码状态响应异常（HTTP {r.status_code}）")
        status = int(d.get("status") or 0)
        if status == 0:
            redirect = str(d.get("redirectUrl") or "")
            if not redirect:
                raise DriveError("cloud189", "扫码登录失败：未返回跳转地址")
            s = self._session_by_redirect(st["client"], redirect)
            self._apply_session(s)
            self._save_client_cookie(st["client"])
            self._sync_portal()
            _QR.pop(str(handle), None)
            st_info = self.login_status()
            return {"status": "confirmed",
                    "account": st_info.get("account") or "天翼云盘"}
        if status == -106:
            return {"status": "waiting"}
        if status == -11002:
            return {"status": "scanned"}
        if status in (-11001, -20099):
            _QR.pop(str(handle), None)
            return {"status": "expired"}
        raise DriveError("cloud189", d.get("msg") or f"扫码状态异常（{status}）")

    def _save_client_cookie(self, client: httpx.Client):
        try:
            ck = "; ".join(f"{k}={v}" for k, v in client.cookies.items())
        except Exception:
            return
        m = re.search(r"COOKIE_LOGIN_USER=([^;]+)", ck)
        if m:
            self._cookie = "COOKIE_LOGIN_USER=" + m.group(1)

    def _fetch_portal_via_session(self) -> tuple[str, str]:
        """用同一个 client 完成「session_key 换网页 Cookie + 立刻用它查昵称」。

        天翼会校验 Cookie 绑定的出口 IP：换 Cookie 与使用 Cookie 必须是同一
        IP，否则报 check ip error（cookiesIp 与 curIp 不一致）。这里复用
        self._client（与后续 _web 分享/回收站同一连接池），保证出口一致；
        失败重试几次。返回 (cookie, 昵称)。
        """
        if not self._session_key:
            return "", ""
        for _ in range(3):
            try:
                r1 = self._client.get(
                    f"{WEB_URL}/api/portal/getUserInfoForPortal.action",
                    params={"sessionKey": self._session_key,
                            "noCache": f"{random.random():.16f}"},
                    headers={"Accept": "application/json;charset=UTF-8",
                             "Referer": f"{WEB_URL}/web/main.action"})
                m = re.search(r"COOKIE_LOGIN_USER=([^;]+)",
                              r1.headers.get("set-cookie") or "")
                if not m:
                    continue
                ck = "COOKIE_LOGIN_USER=" + m.group(1)
                r2 = self._client.get(
                    f"{WEB_URL}/api/portal/getUserInfoForPortal.action",
                    params={"noCache": f"{random.random():.16f}"},
                    headers={"Cookie": ck,
                             "Accept": "application/json;charset=UTF-8",
                             "Referer": f"{WEB_URL}/web/main.action"})
                if r2.status_code != 200:
                    continue
                try:
                    d = r2.json()
                except Exception:
                    continue
                ext = d.get("userExtResp") or {}
                nick = str(ext.get("nickName") or ext.get("nickname")
                           or ext.get("userName") or ext.get("name")
                           or "").strip()
                if nick:
                    return ck, nick
            except Exception as e:
                _log.info("天翼换网页 Cookie 失败：%s", e)
        return "", ""

    def _sync_portal(self):
        """登录成功后补齐网页 Cookie 并保存昵称；任何一步失败都不影响登录。"""
        if not self._cookie:
            ck, nick = self._fetch_portal_via_session()
            if ck:
                self._cookie = ck
            if nick:
                self._save(nickname=nick)
                return
        self._save(nickname=(self._fetch_nickname() or None))

    def _login_headers(self, st: dict) -> dict:
        e = st["entry"]
        return {"REQID": e["req_id"], "lt": e["lt"],
                "user-finger": st["finger"],
                "Referer": e.get("referer") or AUTH_URL,
                "Origin": AUTH_URL}

    def _captcha_image(self, st: dict) -> bytes:
        e = st["entry"]
        r = st["client"].get(
            f"{AUTH_URL}/api/logbox/oauth2/picCaptcha.do",
            params={"token": e.get("captcha_token") or "",
                    "REQID": e["req_id"], "rnd": int(time.time() * 1000)},
            headers={"User-Agent": UA, "Referer": e.get("referer") or AUTH_URL})
        return r.content if r.status_code == 200 else b""

    def login_init(self, username: str, password: str) -> dict:
        _cleanup_login_sessions()
        username = str(username or "").strip()
        password = str(password or "")
        if not username or not password:
            raise ValueError("请填写账号和密码")
        client = httpx.Client(timeout=30, follow_redirects=True,
                              headers={"User-Agent": UA})
        entry = self._login_entry(client)
        finger = f"{random.randint(10 ** 9, 10 ** 10 - 1)}"
        r = client.post(f"{AUTH_URL}/api/logbox/config/encryptConf.do",
                        data={"appId": APP_ID}, headers={"User-Agent": UA})
        try:
            conf = r.json()
        except Exception:
            conf = {}
        data = conf.get("data") or {}
        pub = str(data.get("pubKey") or "")
        pre = str(data.get("pre") or "")
        if not pub:
            raise DriveError("cloud189", "获取登录加密公钥失败")
        rsa_user = pre + _rsa_hex(pub, username)
        rsa_pass = pre + _rsa_hex(pub, password)
        st = {"client": client, "entry": entry, "finger": finger,
              "rsa_user": rsa_user, "rsa_pass": rsa_pass,
              "pub": pub, "pre": pre, "mode": "password", "mobile": ""}
        cap = client.post(f"{AUTH_URL}/api/logbox/oauth2/needcaptcha.do",
                          data={"appKey": APP_ID, "accountType": ACCOUNT_TYPE,
                                "userName": rsa_user},
                          headers=self._login_headers(st))
        need = (cap.text or "").strip() != "0"
        login_id = uuid.uuid4().hex
        st["created_at"] = time.time()
        _LOGIN[login_id] = st
        if need:
            import base64
            img = self._captcha_image(st)
            return {"status": "need_captcha", "login_id": login_id,
                    "captcha_image": "data:image/png;base64,"
                                     + base64.b64encode(img).decode("ascii")}
        return self.login_submit(login_id, "")

    def login_submit(self, login_id: str, validate_code: str = "") -> dict:
        st = _LOGIN.get(str(login_id))
        if not st:
            raise DriveError("cloud189", "登录已过期，请重新发起")
        e = st["entry"]
        r = st["client"].post(
            f"{AUTH_URL}/api/logbox/oauth2/loginSubmit.do",
            data={"version": "v2.0", "apToken": "", "appKey": APP_ID,
                  "pageKey": "normal", "accountType": ACCOUNT_TYPE,
                  "userName": st["rsa_user"], "password": st["rsa_pass"],
                  "epd": st["rsa_pass"],
                  "validateCode": str(validate_code or ""),
                  "captchaToken": e.get("captcha_token") or "",
                  "returnUrl": RETURN_URL, "dynamicCheck": "FALSE",
                  "clientType": CLIENT_TYPE, "cb_SaveName": "1",
                  "isOauth2": "false", "state": "",
                  "paramId": e["param_id"]},
            headers=self._login_headers(st))
        try:
            d = r.json()
        except Exception:
            raise DriveError("cloud189", "登录返回非 JSON")
        res = int(d.get("result") or 0)
        if res == -133:
            st["mode"] = "sms"
            st["mobile"] = str(d.get("mobile") or "")
            if st["mobile"]:
                st["client"].post(
                    f"{AUTH_URL}/api/logbox/oauth2/sendSmsCodeForSecondAuth.do",
                    data={"mobile": st["mobile"], "appKey": APP_ID},
                    headers=self._login_headers(st))
            return {"status": "need_sms", "login_id": str(login_id),
                    "mobile": _mask_phone(st["mobile"])}
        if res != 0 or not d.get("toUrl"):
            _LOGIN.pop(str(login_id), None)
            raise DriveError("cloud189", d.get("msg") or "账号、密码或验证码错误")
        s = self._session_by_redirect(st["client"], d["toUrl"])
        self._apply_session(s)
        self._save_client_cookie(st["client"])
        self._sync_portal()
        _LOGIN.pop(str(login_id), None)
        return {"status": "ok", "account": self.login_status().get("account") or "天翼云盘"}

    def login_sms(self, login_id: str, code: str) -> dict:
        st = _LOGIN.get(str(login_id))
        if not st:
            raise DriveError("cloud189", "登录已过期，请重新发起")
        if st.get("mode") != "sms" or not st.get("mobile"):
            raise DriveError("cloud189", "当前登录不需要短信验证")
        epd = st["pre"] + _rsa_hex(st["pub"], str(code or ""))
        e = st["entry"]
        r = st["client"].post(
            f"{AUTH_URL}/api/logbox/oauth2/submitForSecondAuth.do",
            data={"mobile": st["mobile"], "appKey": APP_ID,
                  "userName": st["rsa_user"], "epd": epd,
                  "accountType": ACCOUNT_TYPE, "returnUrl": RETURN_URL,
                  "isOauth2": "false", "cb_SaveName": "1", "state": "",
                  "paramId": e["param_id"]},
            headers=self._login_headers(st))
        try:
            d = r.json()
        except Exception:
            raise DriveError("cloud189", "短信验证返回非 JSON")
        if int(d.get("result") or 0) != 0 or not d.get("toUrl"):
            raise DriveError("cloud189", d.get("msg") or "短信验证码错误")
        s = self._session_by_redirect(st["client"], d["toUrl"])
        self._apply_session(s)
        self._save_client_cookie(st["client"])
        self._sync_portal()
        _LOGIN.pop(str(login_id), None)
        return {"status": "ok", "account": self.login_status().get("account") or "天翼云盘"}


    def _send_sms_code(self, login_id: str) -> dict:
        st = _LOGIN.get(str(login_id))
        if not st:
            raise DriveError("cloud189", "登录已过期，请重新发起")
        h = self._login_headers(st)
        r = st["client"].post(
            f"{AUTH_URL}/api/logbox/oauth2/web/sendSmsCode.do",
            data={"version": "v2.0", "mobile": st.get("mobile_enc") or st["phone"], "appKey": APP_ID,
                  "captchaType": st.get("captcha_type") or "",
                  "captchaToken": st["entry"].get("captcha_token") or "",
                  "validateCode": st.get("captcha_validate") or ""},
            headers=h)
        try:
            d = r.json()
        except Exception:
            raise DriveError("cloud189", "发送短信返回非 JSON")
        if int(d.get("result") or 0) != 0:
            msg = str(d.get("msg") or "")
            if _need_web_verify(d.get("result"), msg):
                return {"status": "need_web_verify", "login_id": str(login_id),
                        "message": msg or "当前登录需要完成安全验证，请改用扫码登录"}
            raise DriveError("cloud189", msg or "短信发送失败")
        return {"status": "need_sms", "login_id": str(login_id),
                "mobile": _mask_phone(st["phone"])}

    def login_sms_start(self, phone: str) -> dict:
        phone = re.sub(r"\s+", "", str(phone or ""))
        if not re.fullmatch(r"1\d{10}", phone):
            raise ValueError("请输入 11 位手机号")
        client = httpx.Client(timeout=30, follow_redirects=True,
                              headers={"User-Agent": UA})
        entry = self._login_entry(client)
        finger = f"{random.randint(10 ** 9, 10 ** 10 - 1)}"
        st = {"client": client, "entry": entry, "finger": finger,
              "phone": phone, "mode": "sms", "captcha_type": "",
              "captcha_validate": "", "pub": "", "pre": "",
              "mobile_enc": phone}
        try:
            rc = client.post(f"{AUTH_URL}/api/logbox/config/encryptConf.do",
                             data={"appId": APP_ID},
                             headers={"User-Agent": UA})
            conf = rc.json()
            cdata = conf.get("data") or {}
            st["pub"] = str(cdata.get("pubKey") or "")
            st["pre"] = str(cdata.get("pre") or "")
            if st["pub"]:
                st["mobile_enc"] = st["pre"] + _rsa_hex(st["pub"], phone)
        except Exception:
            pass
        login_id = uuid.uuid4().hex
        st["created_at"] = time.time()
        _LOGIN[login_id] = st
        return self._send_sms_code(login_id)

    def login_sms_send(self, login_id: str, captcha_code: str) -> dict:
        st = _LOGIN.get(str(login_id))
        if not st:
            raise DriveError("cloud189", "登录已过期，请重新发起")
        st["captcha_type"] = "1"
        st["captcha_validate"] = str(captcha_code or "")
        return self._send_sms_code(login_id)

    def login_sms_verify(self, login_id: str, sms_code: str) -> dict:
        st = _LOGIN.get(str(login_id))
        if not st:
            raise DriveError("cloud189", "登录已过期，请重新发起")
        e = st["entry"]
        pre = st.get("pre") or ""
        pub = st.get("pub") or ""
        epd = (pre + _rsa_hex(pub, str(sms_code or ""))) if pub else str(sms_code or "")
        r = st["client"].post(
            f"{AUTH_URL}/api/logbox/oauth2/loginSubmit.do",
            data={"version": "v2.0", "apToken": "", "appKey": APP_ID,
                  "pageKey": "normal", "accountType": ACCOUNT_TYPE,
                  "userName": st.get("mobile_enc") or st["phone"], "epd": epd,
                  "captchaType": st.get("captcha_type") or "",
                  "validateCode": st.get("captcha_validate") or "",
                  "smsValidateCode": st.get("captcha_validate") or "",
                  "captchaToken": e.get("captcha_token") or "",
                  "returnUrl": RETURN_URL, "mailSuffix": "",
                  "dynamicCheck": "TRUE", "clientType": CLIENT_TYPE,
                  "cb_SaveName": "1", "isOauth2": "false", "state": "",
                  "paramId": e["param_id"]},
            headers=self._login_headers(st))
        try:
            d = r.json()
        except Exception:
            raise DriveError("cloud189", "短信登录返回非 JSON")
        if int(d.get("result") or 0) != 0 or not d.get("toUrl"):
            raise DriveError("cloud189", d.get("msg") or "短信验证码错误")
        s = self._session_by_redirect(st["client"], d["toUrl"])
        self._apply_session(s)
        self._save_client_cookie(st["client"])
        self._sync_portal()
        _LOGIN.pop(str(login_id), None)
        return {"status": "ok", "account": self.login_status().get("account") or "天翼云盘"}

    def _fetch_nickname(self) -> str:
        if not self._cookie:
            return ""
        try:
            r = self._web("/api/portal/getUserInfoForPortal.action")
            d = r.json()
            data = d.get("userExtResp") or d.get("data") or d
            for k in ("nickName", "nickname", "userName", "name"):
                v = data.get(k)
                if v:
                    return str(v).strip()
        except Exception:
            pass
        return ""

    def set_cookie(self, cookie: str) -> dict:
        ck = (cookie or "").strip().replace("Cookie:", "").strip()
        if not ck:
            raise ValueError("Cookie 不能为空")
        if "COOKIE_LOGIN_USER=" not in ck:
            ck = "COOKIE_LOGIN_USER=" + ck
        self._cookie = ck
        self._sync_portal()
        return self.login_status()

    def login_status(self) -> dict:
        if not self._session_key:
            return {"ok": False, "account": None}
        nick = self._fetch_nickname() if self._cookie else ""
        if not nick:
            nick = str(self._acct_data().get("nickname") or "").strip()
        if not nick and self._login_name:
            nick = self._login_name.split("@")[0]
        vip = None
        try:
            r = self._api("/getUserInfo.action")
            d = r.json() if hasattr(r, "json") else {}
            amt = int((d or {}).get("orderAmount") or 0)
            ext = int((d or {}).get("extPicCapacity") or 0)
            if amt >= 20 or ext > 0:
                label = "铂金VIP"
            elif amt > 0:
                label = "黄金VIP"
            else:
                label = "非会员"
            vip = {"label": label, "expire": ""}
        except Exception:
            vip = None
        return {"ok": True, "account": nick or "天翼云盘",
                "web_ready": bool(self._cookie), "vip": vip}

    def ensure_auth(self) -> None:
        if not self._session_key or not self._session_secret:
            raise AuthExpired("cloud189", "天翼云盘未登录，请扫码登录")
        if self._expire_at and time.time() > self._expire_at - 60:
            try:
                self._refresh()
            except Exception:
                pass

    def logout(self) -> None:
        self._session_key = self._session_secret = ""
        self._access = self._refresh_token = ""
        self._cookie = ""
        self._login_name = ""
        self._expire_at = 0
        config.del_drive(self.account_id or "cloud189")
        config.save()

    # ---------- 会话刷新 ----------
    def _session_by_access_token(self, token: str) -> dict:
        r = self._client.get(f"{API_URL}/getSessionForPC.action",
                             params={**_client_suffix(), "returnType": "JSON",
                                     "appId": APP_ID, "accessToken": token},
                             headers={"X-Request-ID": str(uuid.uuid4())})
        s = _parse_session(r.text)
        if s["res_code"] != 0 or not s["session_key"]:
            raise DriveError("cloud189", s["res_message"] or "会话刷新失败")
        return s

    def _refresh(self) -> bool:
        try:
            if self._access:
                s = self._session_by_access_token(self._access)
                self._apply_session(s)
                self._save()
                return True
        except Exception:
            pass
        if not self._refresh_token:
            return False
        try:
            r = self._client.post(f"{AUTH_URL}/api/oauth2/refreshToken.do",
                                  data={"clientId": APP_ID,
                                        "refreshToken": self._refresh_token,
                                        "grantType": "refresh_token",
                                        "format": "json"},
                                  headers={"Content-Type": "application/x-www-form-urlencoded;charset=UTF-8"})
            d = r.json()
            if int(d.get("result") or 0) != 0 or not d.get("accessToken"):
                return False
            self._access = str(d.get("accessToken") or "")
            self._refresh_token = str(d.get("refreshToken") or self._refresh_token)
            s = self._session_by_access_token(self._access)
            self._apply_session(s)
            self._save()
            return True
        except Exception:
            return False

    # ---------- 请求 ----------
    def _api(self, path: str, *, method: str = "GET", query=None,
             form=None, retry: bool = True) -> httpx.Response:
        self.ensure_auth()
        url = API_URL + path
        q = dict(_client_suffix())
        q.update(query or {})
        date = email.utils.formatdate(usegmt=True)
        headers = {
            "Accept": "application/json;charset=UTF-8",
            "User-Agent": UA,
            "Date": date,
            "SessionKey": self._session_key,
            "X-Request-ID": str(uuid.uuid4()),
            "Signature": _sign(self._session_secret, self._session_key,
                               method, url, date, ""),
        }
        r = self._client.request(method, url, params=q, data=form,
                                 headers=headers, timeout=90)
        if r.status_code in (401, 403) and retry and self._refresh():
            return self._api(path, method=method, query=query, form=form,
                             retry=False)
        text = r.text or ""
        if retry and re.search(r"InvalidSessionKey|userSessionBO is null|notLogin",
                               text):
            if self._refresh():
                return self._api(path, method=method, query=query, form=form,
                                 retry=False)
            raise AuthExpired("cloud189", "天翼登录态已失效，请重新扫码登录")
        if r.status_code >= 400:
            raise DriveError("cloud189", f"接口失败（HTTP {r.status_code}）{text[:120]}")
        # 天翼很多接口 HTTP 200 但 body 里 res_code 非 0；不能当成功
        try:
            body = r.json()
        except Exception:
            body = None
        if isinstance(body, dict) and body.get("res_code") not in (None, 0, "0"):
            code = str(body.get("res_code"))
            msg = str(body.get("res_message") or body.get("res_msg") or code)
            if code in ("-1001", "-1002", "-2001") or "登录" in msg:
                raise AuthExpired("cloud189", "天翼登录态已失效，请重新扫码登录")
            raise DriveError("cloud189", f"接口失败（{code}）：{msg[:120]}")
        return r

    def _web(self, path: str, *, method: str = "GET", query=None,
             form=None, referer: str = "") -> httpx.Response:
        if not self._cookie:
            raise DriveError("cloud189", "该功能需要网页 Cookie，请先在设置里补全 COOKIE_LOGIN_USER")
        url = WEB_URL + path
        q = {"noCache": f"{random.random():.16f}"}
        q.update(query or {})
        headers = {
            "Accept": "application/json;charset=UTF-8",
            "Cookie": self._cookie,
            "Referer": referer or f"{WEB_URL}/main.action",
            "User-Agent": UA,
        }
        r = self._client.request(method, url, params=q, data=form,
                                 headers=headers, timeout=60)
        text = r.text or ""
        if r.status_code in (401, 403) or re.search(
                r"InvalidSessionKey|notLogin|userSessionBO is null", text):
            raise AuthExpired("cloud189", "天翼网页 Cookie 已失效，请重新获取 COOKIE_LOGIN_USER")
        if r.status_code >= 400:
            raise DriveError("cloud189", f"网页接口失败（HTTP {r.status_code}）{text[:120]}")
        if text.lstrip().startswith("{"):
            try:
                body = json.loads(text)
            except Exception:
                body = None
            if isinstance(body, dict) and body.get("res_code") not in (None, 0, "0"):
                code = str(body.get("res_code"))
                msg = str(body.get("res_message") or body.get("res_msg") or code)
                raise DriveError("cloud189", f"网页接口失败（{code}）：{msg[:120]}")
        return r

    # ---------- 读 ----------
    @staticmethod
    def _item(x: dict, is_dir: bool, parent: str) -> dict:
        fid = str(x.get("id") or x.get("fileId") or x.get("folderId")
                  or x.get("userFileId") or "")
        return {
            "id": fid,
            "name": str(x.get("name") or x.get("fileName") or ""),
            "size": int(x.get("size") or x.get("fileSize") or 0),
            "is_dir": bool(is_dir),
            "mtime": _parse_time(x.get("lastOpTime") or x.get("lastModified")
                                 or x.get("updateDate")),
            "parent_id": str(x.get("parentId") or x.get("parentFolderId") or parent),
            "md5": str(x.get("md5") or x.get("fileMd5") or "").lower(),
        }

    def list_dir(self, folder_id: str) -> list:
        fid = _root(folder_id)
        out = []
        page = 1
        while page <= 100:
            r = self._api("/listFiles.action", query={
                "folderId": fid, "fileType": "0", "mediaAttr": "0",
                "iconOption": "5", "pageNum": str(page), "pageSize": "1000",
                "recursive": "0", "orderBy": "filename", "descending": "false",
            })
            try:
                d = r.json()
            except Exception:
                raise DriveError("cloud189", "目录列表返回非 JSON")
            ao = d.get("fileListAO") or d
            folders = ao.get("folderList") or []
            files = ao.get("fileList") or []
            for x in folders:
                out.append(self._item(x, True, fid))
            for x in files:
                out.append(self._item(x, False, fid))
            if len(folders) + len(files) < 1000:
                break
            page += 1
        return out

    def _dir_meta(self, folder_id: str) -> dict:
        fid = str(folder_id or "")
        if not fid:
            return {}
        if fid in self._dir_cache:
            return self._dir_cache[fid]
        try:
            meta = self._info(fid)
        except Exception:
            # 失败不能缓存成空字典：否则搜索路径/面包屑会长期显示不完整
            return {}
        if len(self._dir_cache) >= 2000:
            self._dir_cache.clear()
        self._dir_cache[fid] = meta
        return meta

    def _parents_of(self, parent_id: str):
        chain, cur, seen = [], str(parent_id or ""), set()
        while cur and cur != ROOT_ID and cur not in seen:
            seen.add(cur)
            m = self._dir_meta(cur)
            if not m:
                break
            chain.append({"id": cur, "name": str(m.get("name") or "")})
            cur = str(m.get("parent_id") or "")
        chain.reverse()
        return chain

    def _fill_path(self, item: dict, fallback_parent: str):
        # 搜索结果本身通常带 parentId，直接用它；只有缺失时才逐条查详情，
        # 避免 100 条结果触发 100 次 getFileInfo 导致搜索要等十几秒。
        pid = str(item.get("parent_id") or "")
        if not pid:
            try:
                meta = self._info(item["id"]) if item.get("id") else {}
            except Exception:
                meta = {}
            pid = str(meta.get("parent_id") or fallback_parent)
        parents = self._parents_of(pid)
        item["format"] = ""
        item["parent_id"] = pid
        item["parents"] = parents
        item["rel_path"] = "/" + "/".join(
            [p["name"] for p in parents] + [item["name"]])

    def search(self, keyword: str, folder_id: str = "0",
               page: int = 1, limit: int = 100,
               scope: str = "current", cursor: str = "") -> dict:
        kw = (keyword or "").strip()
        page = max(1, int(page or 1))
        limit = min(100, max(1, int(limit or 100)))
        if not kw:
            return {"items": [], "total": 0, "page": page,
                    "has_more": False, "next_cursor": ""}
        # 天翼搜索 recursive=1 会递归子目录；全盘从根 -11 开始。
        fid = ROOT_ID if scope == "all" else _root(folder_id)
        r = self._client.get(
            WEB_URL + "/api/open/file/searchFiles.action",
            params={
                "noCache": f"{random.random():.16f}",
                "folderId": fid,
                "pageSize": str(limit),
                "pageNum": str(page),
                "filename": kw,
                "recursive": "1",
                "iconOption": "5",
                "mediaType": "0",
                "orderBy": "lastOpTime",
                "descending": "true",
            },
            headers={
                "Cookie": self._cookie,
                "User-Agent": UA,
                "Accept": "application/json;charset=UTF-8",
                "Referer": f"{WEB_URL}/web/main/file/folder/{fid}",
                "sign-type": "1",
                "browser-id": uuid.uuid4().hex,
            },
            timeout=60,
        )
        try:
            d = r.json()
        except Exception:
            raise DriveError("cloud189", "搜索返回非 JSON")
        if int(d.get("res_code") or 0) != 0:
            raise DriveError("cloud189", d.get("res_message") or "搜索失败")
        out = []
        for x in (d.get("folderList") or []):
            item = self._item(x, True, fid)
            self._fill_path(item, fid)
            out.append(item)
        for x in (d.get("fileList") or []):
            item = self._item(x, False, fid)
            self._fill_path(item, fid)
            out.append(item)
        total = int(d.get("count") or len(out))
        exclude = str(folder_id or "") if scope != "all" else ""
        out = [x for x in out if str(x.get("id")) != exclude]
        return {"items": out[:limit], "total": total, "page": page,
                "has_more": page * limit < total, "next_cursor": ""}

    def _info(self, fid: str) -> dict:
        fid = str(fid)
        try:
            r = self._api("/getFileInfo.action", query={"fileId": fid})
            d = r.json()
            raw = d.get("file") or d.get("fileInfo") or d
            if isinstance(raw, dict) and self._item(raw, False, "").get("id"):
                return self._item(raw, False, "")
        except Exception:
            pass
        r = self._api("/getFolderInfo.action", query={
            "folderId": fid, "folderPath": "", "pathList": "0", "dt": "3"})
        try:
            d = r.json()
        except Exception:
            raise DriveError("cloud189", "获取文件信息失败")
        raw = d.get("folder") or d.get("fileInfo") or d
        item = self._item(raw, True, "")
        if not item.get("id"):
            raise DriveError("cloud189", "文件不存在或已删除")
        return item

    def get_download_url(self, file_id: str) -> str:
        r = self._api("/getFileDownloadUrl.action", query={
            "fileId": str(file_id), "dt": "3", "flag": "1"})
        try:
            d = r.json()
        except Exception:
            raise DriveError("cloud189", "下载地址返回非 JSON")
        url = str(d.get("fileDownloadUrl") or d.get("downloadUrl") or "")
        if not url:
            raise DriveError("cloud189", d.get("res_message") or "获取下载地址失败")
        url = url.replace("&amp;", "&")
        try:
            resp = self._client.get(url, follow_redirects=False, timeout=20)
            if 300 <= resp.status_code < 400:
                loc = resp.headers.get("location")
                if loc:
                    url = urljoin(url, loc)
        except Exception:
            pass
        return url

    def quota(self) -> dict:
        try:
            if not self._session_key:
                return {"used": None, "total": None}
            r = self._api("/portal/getUserSizeInfo.action")
            d = r.json()
            data = (d.get("cloudCapacityInfo") or d.get("familyCapacityInfo")
                    or d.get("data") or d)
            used = int(data.get("usedSize") or data.get("used") or 0)
            total = int(data.get("totalSize") or data.get("total") or 0)
            return {"used": used or None, "total": total or None}
        except Exception:
            return {"used": None, "total": None}

    # ---------- 写 ----------
    def mkdir(self, parent_id: str, name: str) -> str:
        r = self._api("/createFolder.action", method="POST", query={
            "folderName": name, "relativePath": "",
            "parentFolderId": _root(parent_id)})
        try:
            d = r.json()
        except Exception as e:
            raise DriveError("cloud189", f"创建目录返回非 JSON：{e}")
        raw = d.get("folder") or d.get("fileInfo") or d
        fid = str(raw.get("id") or raw.get("folderId") or "")
        if not fid:
            raise DriveError("cloud189", "创建目录未返回 id")
        return fid

    def rename(self, file_id: str, new_name: str) -> None:
        info = self._info(file_id)
        if info.get("is_dir"):
            self._api("/renameFolder.action", method="POST", query={
                "folderId": str(file_id), "destFolderName": new_name})
        else:
            self._api("/renameFile.action", method="POST", query={
                "fileId": str(file_id), "destFileName": new_name})

    @staticmethod
    def _task_ok(data: dict) -> bool:
        try:
            return int(data.get("taskStatus") or data.get("status") or 0) == 4
        except Exception:
            return False

    def _batch(self, ids: list, task_type: str, target_id: str = "") -> None:
        infos = []
        for fid in (ids or []):
            info = self._info(str(fid))
            infos.append({
                "fileId": str(info.get("id") or fid),
                "fileName": str(info.get("name") or ""),
                "isFolder": 1 if info.get("is_dir") else 0,
            })
        if not infos:
            return
        form = {"type": task_type, "taskInfos": json.dumps(infos, ensure_ascii=False)}
        if target_id:
            form["targetFolderId"] = str(target_id)
        r = self._api("/batch/createBatchTask.action", method="POST", form=form)
        try:
            d = r.json()
        except Exception:
            raise DriveError("cloud189", "批量任务返回非 JSON")
        task_id = str(d.get("taskId") or d.get("taskID") or "")
        if not task_id:
            raise DriveError("cloud189", d.get("res_message") or "创建批量任务失败")
        end = time.time() + 120
        while time.time() < end:
            r2 = self._api("/batch/checkBatchTask.action", method="POST",
                           form={"type": task_type, "taskId": task_id})
            try:
                d2 = r2.json()
            except Exception:
                d2 = {}
            if self._task_ok(d2):
                return
            if int(d2.get("taskStatus") or 0) not in (0, 1, 2, 3):
                raise DriveError("cloud189", f"批量任务失败（状态 {d2.get('taskStatus')}）")
            time.sleep(1.2)
        raise DriveError("cloud189", "批量任务超时")

    def move(self, ids: list, target_id: str) -> None:
        self._batch(ids, "MOVE", _root(target_id))

    def copy(self, ids: list, target_id: str) -> None:
        self._batch(ids, "COPY", _root(target_id))

    def delete(self, ids: list, parent_id: str = "0") -> None:
        self._batch(ids, "DELETE")

    def exists(self, parent_id: str, name: str):
        try:
            for x in self.list_dir(parent_id):
                if x.get("name") == name:
                    return x
        except Exception:
            return None
        return None

    # ---------- 上传（旧版单流 + 秒传） ----------
    def _md5(self, path: str) -> str:
        h = hashlib.md5()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b""):
                h.update(chunk)
        return h.hexdigest().upper()

    def probe_instant_by_hash(self, parent_id: str, name: str, size: int,
                              md5: str = "", sha1: str = "", on_hit=None):
        """凭 MD5 申请秒传（createUploadFile + commit）；命中返回文件 id。"""
        if not name or not md5:
            return None
        self.ensure_auth()
        try:
            r = self._api("/createUploadFile.action", method="POST", form={
                "parentFolderId": _root(parent_id),
                "fileName": name, "size": str(int(size)),
                "md5": str(md5).lower(),
                "opertype": "3", "flag": "1", "resumePolicy": "1", "isLog": "0",
            })
            d = r.json()
        except Exception:
            return None
        if int(d.get("fileDataExists") or 0) != 1:
            return None
        upload_file_id = str(d.get("uploadFileId") or "")
        commit_url = str(d.get("fileCommitUrl")
                        or f"{API_URL}/commitUploadFile.action")
        if not upload_file_id:
            return None
        if on_hit:
            try:
                on_hit()
            except Exception:
                pass
        try:
            cdate = email.utils.formatdate(usegmt=True)
            ch = {
                "User-Agent": UA,
                "Date": cdate,
                "SessionKey": self._session_key,
                "X-Request-ID": str(uuid.uuid4()),
                "Signature": _sign(self._session_secret, self._session_key,
                                   "POST", commit_url, cdate, ""),
            }
            if self._cookie:
                ch["Cookie"] = self._cookie
            r2 = self._client.post(commit_url, data={
                "opertype": "3", "resumePolicy": "1",
                "uploadFileId": upload_file_id, "isLog": "0",
            }, headers=ch)
            try:
                d2 = r2.json()
            except Exception:
                d2 = _flat_xml(r2.text)
            raw = d2.get("file") or d2.get("fileInfo") or d2
            if not isinstance(raw, dict):
                raw = d2
            return str(raw.get("id") or raw.get("fileId") or "") or None
        except Exception:
            return None

    def instant_probe_hint(self) -> str:
        return "天翼云盘秒传需要 MD5"

    def file_hash(self, file_id: str) -> dict:
        try:
            it = self._info(str(file_id))
        except Exception:
            return {}
        h = str(it.get("md5") or "").strip().lower()
        return {"md5": h} if len(h) == 32 else {}

    def upload(self, local_path: str, parent_id: str, on_progress=None,
               pre_md5: str = "", pre_sha1: str = "", on_bytes=None,
               before_bytes=None, allow_instant=True,
               should_cancel=None, should_abort=None, on_multipart=None,
               on_part=None, up_info: dict | None = None,
               on_stage=None) -> str:
        self.ensure_auth()
        if not local_path or not __import__("os").path.isfile(local_path):
            raise DriveError("cloud189", f"文件不存在: {local_path}")
        name = __import__("os").path.basename(local_path)
        size = __import__("os").path.getsize(local_path)
        md5 = str(pre_md5 or "").strip().upper()
        if len(md5) != 32:
            md5 = self._md5(local_path)
        r = self._api("/createUploadFile.action", method="POST", form={
            "parentFolderId": _root(parent_id),
            "fileName": name, "size": str(size), "md5": md5,
            "opertype": "3", "flag": "1", "resumePolicy": "1", "isLog": "0",
        })
        try:
            d = r.json()
        except Exception:
            raise DriveError("cloud189", "创建上传任务返回非 JSON")
        upload_file_id = str(d.get("uploadFileId") or "")
        upload_url = str(d.get("fileUploadUrl") or "")
        commit_url = str(d.get("fileCommitUrl") or f"{API_URL}/commitUploadFile.action")
        if not upload_file_id or not upload_url:
            raise DriveError("cloud189", d.get("res_message") or "创建上传任务失败")
        exists = int(d.get("fileDataExists") or 0) == 1
        if exists and up_info is not None:
            up_info["instant"] = True
        if on_stage:
            try:
                on_stage("hit" if exists else "miss")
            except Exception:
                pass
        if not exists:
            url = upload_url
            q = dict(_client_suffix())
            full = url
            date = email.utils.formatdate(usegmt=True)
            headers = {
                "User-Agent": UA,
                "ResumePolicy": "1",
                "Edrive-UploadFileId": upload_file_id,
                "Date": date,
                "SessionKey": self._session_key,
                "X-Request-ID": str(uuid.uuid4()),
                "Signature": _sign(self._session_secret, self._session_key,
                                   "PUT", url, date, ""),
            }
            done = [0]

            def gen():
                _pt = time.time()
                with open(local_path, "rb") as f:
                    while True:
                        if should_cancel and should_cancel():
                            raise DriveError("cloud189", "上传已取消")
                        if should_abort and should_abort():
                            raise DriveError("cloud189", "上传已取消")
                        chunk = f.read(1024 * 1024)
                        if not chunk:
                            break
                        done[0] += len(chunk)
                        if before_bytes:
                            before_bytes(len(chunk))
                        if on_bytes:
                            on_bytes(len(chunk))
                        if on_part:
                            try:
                                _now = time.time()
                                on_part(len(chunk), _now - _pt)
                                _pt = _now
                            except Exception:
                                pass
                        if on_progress:
                            on_progress(round(100.0 * done[0] / size, 2)
                                        if size else 100.0)
                        yield chunk

            rr = self._client.put(url, params=q, content=gen(),
                                  headers=headers, timeout=600)
            if rr.status_code >= 400:
                raise DriveError("cloud189", f"上传失败（HTTP {rr.status_code}）")
            end = time.time() + 600
            uploaded = 0
            while time.time() < end:
                st = self._api("/getUploadFileStatus.action", query={
                    "uploadFileId": upload_file_id, "resumePolicy": "1"})
                try:
                    sd = st.json()
                except Exception:
                    sd = {}
                uploaded = int(sd.get("size") or sd.get("fileSize") or 0)
                if int(sd.get("fileDataExists") or 0) == 1 or uploaded >= size:
                    break
                time.sleep(1)
        cdate = email.utils.formatdate(usegmt=True)
        ch = {
            "User-Agent": UA,
            "Date": cdate,
            "SessionKey": self._session_key,
            "X-Request-ID": str(uuid.uuid4()),
            "Signature": _sign(self._session_secret, self._session_key,
                               "POST", commit_url, cdate, ""),
        }
        if self._cookie:
            ch["Cookie"] = self._cookie
        r2 = self._client.post(commit_url, data={
            "opertype": "3", "resumePolicy": "1",
            "uploadFileId": upload_file_id, "isLog": "0",
        }, headers=ch)
        try:
            d2 = r2.json()
        except Exception:
            d2 = _flat_xml(r2.text)
        raw = d2.get("file") or d2.get("fileInfo") or d2
        if not isinstance(raw, dict):
            raw = d2
        fid = str(raw.get("id") or raw.get("fileId") or "")
        if not fid:
            raise DriveError("cloud189", "上传完成但未返回文件 id")
        return fid

    # ---------- 分享（需要网页 Cookie） ----------
    def create_share(self, file_id: str, name: str = "", expire_days: int = 0,
                     access_mode: str = "none", access_code: str = "",
                     guest_fill: bool = False, free_extract: bool = True,
                     paid: bool = False, pay_amount: float = 0,
                     resource_desc: str = "", auto_fill_code: bool = False) -> dict:
        days = int(expire_days or 0) or 2099
        public = access_mode in ("none", "public")
        path = ("/v2/createOutLinkShare.action" if public
                else "/api/open/share/createShareLink.action")
        query = {"fileId": str(file_id), "expireTime": str(days)}
        if public:
            query["withAccessCode"] = "1"
        else:
            query["shareType"] = "3"
        r = self._web(path, query=query)
        try:
            d = r.json()
        except Exception:
            raise DriveError("cloud189", "创建分享返回非 JSON")
        code = d.get("res_code")
        if code not in (None, 0, "0") and str(code).lower() not in ("success", "ok", "true"):
            raise DriveError("cloud189", d.get("res_message") or "创建分享失败")
        scope = d
        if isinstance(d.get("data"), dict):
            scope = d["data"]
        it = scope
        lst = scope.get("shareLinkList") if isinstance(scope, dict) else None
        if isinstance(lst, list) and lst:
            it = lst[0]
        if not isinstance(it, dict):
            raise DriveError("cloud189", "创建分享失败：响应缺少链接信息")
        url = str(it.get("url") or it.get("shareURL") or it.get("shareUrl")
                  or it.get("shortShareUrl") or "")
        share_id = str(it.get("shareId") or it.get("id") or "")
        pwd = str(it.get("accessCode") or it.get("access_code") or "")
        if not url and not share_id:
            raise DriveError("cloud189", "创建分享失败：响应缺少链接信息")
        return {
            "id": share_id,
            "share_code": share_id,
            "url": url,
            "access_code": pwd,
            "expire_desc": "永久" if days == 2099 else f"{days}天",
        }

    def list_my_shares(self, page: int = 1, page_size: int = 50) -> dict:
        r = self._web("/api/portal/listShares.action", query={
            "shareType": "1", "pageNum": str(max(1, int(page))),
            "pageSize": str(min(100, int(page_size)))})
        try:
            d = r.json()
        except Exception:
            raise DriveError("cloud189", "分享列表返回非 JSON")
        data = d.get("data") or d.get("shareList") or d.get("list") or []
        rows = data if isinstance(data, list) else (
            data.get("shareList") or data.get("list") or [])
        items = []
        for x in rows:
            if not isinstance(x, dict):
                continue
            sid = str(x.get("shareId") or x.get("id") or "")
            if not sid:
                continue
            url = str(x.get("accessURL") or x.get("shortShareUrl")
                      or x.get("shareUrl") or x.get("url") or "")
            if url.startswith("//"):
                url = "https:" + url
            exp = int(x.get("expireTime") or x.get("effectiveTime") or 0)
            items.append({
                "id": sid,
                "name": str(x.get("fileName") or x.get("name") or ""),
                "url": url,
                "access_code": str(x.get("accessCode") or ""),
                "expire_desc": "永久" if exp == 2099 else (f"{exp}天" if exp else "永久"),
                "created_at": _parse_time(x.get("shareTime")
                                          or x.get("createTime")),
            })
        return {"items": items, "total": len(items)}

    def cancel_shares(self, ids: list) -> dict:
        vals = [str(x) for x in (ids or []) if str(x)]
        if not vals:
            raise DriveError("cloud189", "请选择要取消的分享")
        self._web("/api/portal/cancelShare.action", query={
            "shareIdList": ",".join(vals), "ancelType": "1"})
        return {"count": len(vals)}

    def resolve_share(self, url: str, code: str = "") -> dict:
        m = re.search(r"(?:https?://)?(?:cloud\.189\.cn|h5\.cloud\.189\.cn)/[^\s]*?(?:code=)?([A-Za-z0-9]+)", str(url or ""))
        # 天翼分享链接通常是 https://cloud.189.cn/t/xxxx 或 web/share?code=xxxx
        share_code = ""
        mm = re.search(r"/t/([A-Za-z0-9]+)", str(url or ""))
        if mm:
            share_code = mm.group(1)
        else:
            q = parse_qs(urlparse(str(url or "")).query)
            share_code = (q.get("code") or q.get("shareCode") or [""])[0]
        if not share_code:
            raise DriveError("cloud189", "无法识别的天翼分享链接")
        r = self._web("/api/open/share/getShareInfoByCode.action",
                      query={"shareCode": share_code},
                      referer=f"{WEB_URL}/web/share?code={share_code}")
        try:
            d = r.json()
        except Exception:
            raise DriveError("cloud189", "分享信息返回非 JSON")
        data = d.get("data") or d
        share_id = str(data.get("shareId") or "")
        file_id = str(data.get("fileId") or "")
        code = (code or "").strip()
        need_code = int(data.get("needAccessCode") or 0) == 1
        if need_code and not code:
            raise DriveError("cloud189", "该分享需要提取码")
        if need_code and code and not share_id:
            r2 = self._web("/api/open/share/checkAccessCode.action",
                           query={"shareCode": share_code, "accessCode": code},
                           referer=f"{WEB_URL}/web/share?code={share_code}")
            try:
                d2 = r2.json()
            except Exception:
                d2 = {}
            share_id = str(d2.get("shareId") or share_id)
        if not share_id or not file_id:
            raise DriveError("cloud189", data.get("res_message") or "分享已失效或提取码错误")
        return {
            "share_code": share_code,
            "share_id": share_id,
            "file_id": file_id,
            "is_folder": bool(data.get("isFolder")),
            "share_mode": int(data.get("shareMode") or 0),
            "access_code": (code or "").strip(),
            "share_title": str(data.get("fileName") or ""),
        }

    def list_share(self, share_ctx: dict, folder_id: str = "0") -> dict:
        ctx = share_ctx or {}
        parent = str(folder_id or "0")
        if parent in ("0", ""):
            parent = str(ctx.get("file_id") or "")
        out = []
        page = 1
        while page <= 20:
            r = self._web("/api/open/share/listShareDir.action", query={
                "shareDirFileId": parent,
                "fileId": parent,
                "shareId": str(ctx.get("share_id") or ""),
                "shareMode": str(ctx.get("share_mode") or 0),
                "accessCode": str(ctx.get("access_code") or ""),
                "isFolder": "true" if ctx.get("is_folder") else "false",
                "pageNum": str(page), "pageSize": "200", "iconOption": "5",
            })
            try:
                d = r.json()
            except Exception:
                raise DriveError("cloud189", "分享目录返回非 JSON")
            data = d.get("fileListAO") or d.get("data") or d
            folders = data.get("folderList") or []
            files = data.get("fileList") or []
            for x in folders:
                it = self._item(x, True, parent)
                it["share_fid_token"] = ""
                out.append(it)
            for x in files:
                it = self._item(x, False, parent)
                it["share_fid_token"] = ""
                out.append(it)
            if len(folders) + len(files) < 200:
                break
            page += 1
        return {"folder_id": folder_id or "0", "items": out,
                "title": str(ctx.get("share_title") or "")}

    def save_share(self, share_ctx: dict, ids: list, target_id: str) -> dict:
        ctx = share_ctx or {}
        task_infos = []
        for it in (ids or []):
            if isinstance(it, dict):
                fid = it.get("fid") or it.get("id") or it.get("fileId")
                if not fid:
                    continue
                name = (it.get("name") or it.get("fileName")
                        or it.get("file_name") or "")
                is_dir = bool(it.get("is_dir") or it.get("isDir")
                              or it.get("isFolder"))
            else:
                fid, name, is_dir = it, "", False
            task_infos.append({
                "fileId": str(fid),
                "fileName": str(name or ""),
                "isFolder": 1 if is_dir else 0,
            })
        if not task_infos:
            raise DriveError("cloud189", "未选择要转存的文件")
        share_id = str(ctx.get("share_id") or "")
        infos = [x["fileId"] for x in task_infos]
        form = {
            "type": "SHARE_SAVE",
            "taskInfos": json.dumps(task_infos, ensure_ascii=False),
            "targetFolderId": _root(target_id),
            "shareId": share_id,
        }
        r = self._web("/api/open/batch/createBatchTask.action", method="POST", form=form)
        try:
            d = r.json()
        except Exception:
            raise DriveError("cloud189", "转存任务返回非 JSON")
        task_id = str(d.get("taskId") or d.get("taskID") or "")
        if not task_id:
            raise DriveError("cloud189", d.get("res_message") or "创建转存任务失败")
        target = _root(target_id)
        _before_names = [x.get("name") for x in self.list_dir(target)]
        _before_cnt = {}
        for _n in _before_names:
            _before_cnt[_n] = _before_cnt.get(_n, 0) + 1
        before = len(_before_names)
        need = [x["fileName"] for x in task_infos if x.get("fileName")]
        end = time.time() + 180
        last_msg = ""
        while time.time() < end:
            try:
                r2 = self._web("/api/open/batch/checkBatchTask.action",
                               query={"taskId": task_id})
                try:
                    d2 = r2.json()
                except Exception:
                    d2 = {}
                status = int(d2.get("taskStatus") or 0)
                success = int(d2.get("successedCount")
                              or d2.get("successCount") or 0)
                failed = int(d2.get("failedCount") or 0)
                if status == 2:
                    raise DriveError("cloud189",
                                     "转存失败：目标目录存在同名冲突")
                if failed > 0:
                    raise DriveError("cloud189",
                                     "转存部分失败：失败 %d 个" % failed)
                if status == 4 or success >= len(infos):
                    return {"ok": True, "saved": success or len(infos),
                            "target_id": target_id or "0"}
                last_msg = str(d2.get("res_message") or "")
            except Exception as e:
                last_msg = str(e)
            # 天翼 checkBatchTask 对 SHARE_SAVE 偶发 400，以目标目录实际结果为准
            try:
                names = [x.get("name") for x in self.list_dir(target)]
                # 必须和转存前快照比较：目标目录本来就有同名文件时，
                # 旧的「按名字存在即成功」会立刻假报成功。
                _now_cnt = {}
                for _n in names:
                    _now_cnt[_n] = _now_cnt.get(_n, 0) + 1
                _need_cnt = {}
                for _n in need:
                    _need_cnt[_n] = _need_cnt.get(_n, 0) + 1
                if need:
                    if all(_now_cnt.get(n, 0) >= _before_cnt.get(n, 0) + c
                           for n, c in _need_cnt.items()):
                        return {"ok": True, "saved": len(infos),
                                "target_id": target_id or "0"}
                elif len(names) >= before + len(infos):
                    return {"ok": True, "saved": len(infos),
                            "target_id": target_id or "0"}
            except Exception:
                pass
            time.sleep(1.5)
        raise DriveError("cloud189", "转存任务超时"
                         + (("：" + last_msg[:80]) if last_msg else ""))

    # ---------- 回收站（需要网页 Cookie） ----------
    def list_trash(self, page: int = 1, page_size: int = 50) -> dict:
        r = self._web("/api/portal/listRecycleBinFilesV3.action", query={
            "pageNum": str(max(1, int(page))),
            "pageSize": str(min(100, int(page_size)))})
        try:
            d = r.json()
        except Exception:
            raise DriveError("cloud189", "回收站返回非 JSON")
        data = d.get("data") or d
        rows = data.get("fileList") or data.get("list") or []
        folders = data.get("folderList") or []
        items = []
        for x, is_dir in [(y, False) for y in rows] + [(y, True) for y in folders]:
            fid = str(x.get("id") or x.get("fileId") or "")
            if not fid:
                continue
            items.append({
                "id": fid,
                "name": str(x.get("name") or x.get("fileName") or ""),
                "is_dir": is_dir,
                "size": int(x.get("size") or x.get("fileSize") or 0),
                "deleted_at": _parse_time(x.get("lastOpTime")
                                          or x.get("deleteTime")
                                          or x.get("revokeDate")),
                "parent_id": str(x.get("parentId") or x.get("srcParentId")
                                 or ROOT_ID),
            })
        return {"items": items, "total": len(items),
                "can_restore": True, "can_purge": True}

    def restore_trash(self, ids: list) -> dict:
        vals = [str(x) for x in (ids or []) if str(x)]
        if not vals:
            return {"count": 0}
        # 先查回收站元信息：文件名/是否文件夹/原父目录都不能瞎猜
        meta = {}
        page = 1
        while page <= 20 and len(meta) < len(vals):
            d = self.list_trash(page, 100)
            rows = d.get("items") or []
            for x in rows:
                if str(x.get("id")) in vals:
                    meta[str(x.get("id"))] = x
            if not rows:
                break
            page += 1
        missing = [fid for fid in vals if fid not in meta]
        if missing:
            raise DriveError("cloud189",
                             "回收站里找不到条目：%s" % "、".join(missing[:3]))
        infos = []
        for fid in vals:
            x = meta[fid]
            infos.append({"fileId": fid,
                          "fileName": str(x.get("name") or ""),
                          "isFolder": 1 if x.get("is_dir") else 0,
                          "srcParentId": str(x.get("parent_id") or ROOT_ID)})
        form = {"type": "RESTORE",
                "taskInfos": json.dumps(infos, ensure_ascii=False)}
        r = self._web("/api/open/batch/createBatchTask.action", method="POST", form=form)
        try:
            d = r.json()
        except Exception:
            raise DriveError("cloud189", "还原任务返回非 JSON")
        task_id = str(d.get("taskId") or d.get("taskID") or "")
        if not task_id:
            raise DriveError("cloud189", d.get("res_message") or "创建还原任务失败")
        end = time.time() + 120
        while time.time() < end:
            r2 = self._web("/api/open/batch/checkBatchTask.action",
                          query={"taskId": task_id, "type": "RESTORE"})
            try:
                d2 = r2.json()
            except Exception:
                d2 = {}
            if int(d2.get("taskStatus") or 0) == 4:
                return {"count": len(vals)}
            if int(d2.get("taskStatus") or 0) not in (0, 1, 2, 3):
                raise DriveError("cloud189", "还原失败")
            time.sleep(1.2)
        raise DriveError("cloud189", "还原任务超时")

    def purge_trash(self, ids: list) -> dict:
        vals = [str(x) for x in (ids or []) if str(x)]
        if not vals:
            return {"count": 0}
        meta = {}
        want = set(vals)
        for page in range(1, 6):
            if want.issubset(meta.keys()):
                break
            try:
                tr = self.list_trash(page=page, page_size=100)
            except Exception:
                break
            items = tr.get("items") or []
            for x in items:
                fid = str(x.get("id") or "")
                if fid in want:
                    meta[fid] = x
            if len(items) < 100:
                break
        tasks = []
        for fid in vals:
            it = meta.get(fid) or {}
            tasks.append({
                "fileId": fid,
                "fileName": str(it.get("name") or ""),
                "isFolder": 1 if it.get("is_dir") else 0,
                "srcParentId": str(it.get("parent_id") or ROOT_ID),
            })
        form = {"type": "CLEAR_RECYCLE",
                "taskInfos": json.dumps(tasks, ensure_ascii=False)}
        r = self._web("/api/open/batch/createBatchTask.action", method="POST", form=form)
        try:
            d = r.json()
        except Exception:
            raise DriveError("cloud189", "彻底删除任务返回非 JSON")
        task_id = str(d.get("taskId") or d.get("taskID") or "")
        if not task_id:
            raise DriveError("cloud189", d.get("res_message") or "创建彻底删除任务失败")
        end = time.time() + 90
        while time.time() < end:
            r2 = self._web("/api/open/batch/checkBatchTask.action",
                           query={"taskId": task_id, "type": "CLEAR_RECYCLE"})
            try:
                d2 = r2.json()
            except Exception:
                d2 = {}
            if int(d2.get("taskStatus") or 0) == 4:
                return {"count": len(vals)}
            if int(d2.get("taskStatus") or 0) not in (0, 1, 2, 3):
                raise DriveError("cloud189", "彻底删除失败")
            time.sleep(1.2)
        raise DriveError("cloud189", "彻底删除超时")

    def empty_trash(self) -> dict:
        self._web("/v2/emptyRecycleBin.action")
        return {"ok": True}
