"""115 网盘适配器（Cookie / 扫码登录）

API 参考 SheltonZhu/115driver 与飞牛 pan115 应用。
"""
import base64
import email.utils
import hashlib
import hmac
import json
import logging
import os
import re
import time
import urllib.parse
import zlib

import httpx

from .base import DriveAdapter, AuthExpired, DriveError
from .. import config

_log = logging.getLogger("pan115")

UA = "Mozilla/5.0 115Browser/23.9.3.2"

API_LOGIN_CHECK = "https://passportapi.115.com/app/1.0/web/1.0/check/sso"
API_STATUS_CHECK = "https://my.115.com/?ct=guide&ac=status"
API_USER_INFO = "https://my.115.com/?ct=ajax&ac=nav"

API_FILE_LIST = "https://webapi.115.com/files"
API_FILE_SEARCH = "https://webapi.115.com/files/search"
API_DIR_ADD = "https://webapi.115.com/files/add"
API_FILE_DELETE = "https://webapi.115.com/rb/delete"
API_FILE_MOVE = "https://webapi.115.com/files/move"
API_FILE_COPY = "https://webapi.115.com/files/copy"
API_FILE_RENAME = "https://webapi.115.com/files/batch_rename"
API_FILE_INFO = "https://webapi.115.com/files/get_info"
API_CATEGORY = "https://webapi.115.com/category/get"

API_DOWNLOAD_URL = "https://proapi.115.com/app/chrome/downurl"

API_QRCODE_TOKEN = "https://qrcodeapi.115.com/api/1.0/web/1.0/token"
API_QRCODE_STATUS = "https://qrcodeapi.115.com/get/status/"
API_QRCODE_IMAGE = "https://qrcodeapi.115.com/api/1.0/web/1.0/qrcode"
API_QRCODE_LOGIN = "https://passportapi.115.com/app/1.0/web/1.0/login/qrcode"

API_SHARE_SNAP = "https://webapi.115.com/share/snap"
API_SHARE_SLIST = "https://webapi.115.com/share/slist"
API_SHARE_SEND = "https://webapi.115.com/share/send"
API_SHARE_RECEIVE = "https://webapi.115.com/share/receive"
API_SHARE_UPDATE = "https://webapi.115.com/share/updateshare"

API_RB_LIST = "https://webapi.115.com/rb"
API_RB_REVERT = "https://webapi.115.com/rb/revert"
API_RB_CLEAN = "https://webapi.115.com/rb/clean"

ROOT_ID = "0"

# ---- 115 下载参数加密（RSA + XOR）----
_RSA_N = int(
    "8686980c0f5a24c4b9d43020cd2c22703ff3f450756529058b1cf88f09b86021"
    "36477198a6e2683149659bd122c33592fdb5ad47944ad1ea4d36c6b172aad633"
    "8c3bb6ac6227502d010993ac967d1aef00f0c8e038de2e4d3bc2ec368af2e9f1"
    "0a6f1eda4f7262f136420c07c331b871bf139f74f3010e3c4fe57df3afb71683", 16)
_RSA_E = 0x10001
_RSA_LEN = (_RSA_N.bit_length() + 7) // 8

_XOR_SEED = bytes([
    0xf0, 0xe5, 0x69, 0xae, 0xbf, 0xdc, 0xbf, 0x8a,
    0x1a, 0x45, 0xe8, 0xbe, 0x7d, 0xa6, 0x73, 0xb8,
    0xde, 0x8f, 0xe7, 0xc4, 0x45, 0xda, 0x86, 0xc4,
    0x9b, 0x64, 0x8b, 0x14, 0x6a, 0xb4, 0xf1, 0xaa,
    0x38, 0x01, 0x35, 0x9e, 0x26, 0x69, 0x2c, 0x86,
    0x00, 0x6b, 0x4f, 0xa5, 0x36, 0x34, 0x62, 0xa6,
    0x2a, 0x96, 0x68, 0x18, 0xf2, 0x4a, 0xfd, 0xbd,
    0x6b, 0x97, 0x8f, 0x4d, 0x8f, 0x89, 0x13, 0xb7,
    0x6c, 0x8e, 0x93, 0xed, 0x0e, 0x0d, 0x48, 0x3e,
    0xd7, 0x2f, 0x88, 0xd8, 0xfe, 0xfe, 0x7e, 0x86,
    0x50, 0x95, 0x4f, 0xd1, 0xeb, 0x83, 0x26, 0x34,
    0xdb, 0x66, 0x7b, 0x9c, 0x7e, 0x9d, 0x7a, 0x81,
    0x32, 0xea, 0xb6, 0x33, 0xde, 0x3a, 0xa9, 0x59,
    0x34, 0x66, 0x3b, 0xaa, 0xba, 0x81, 0x60, 0x48,
    0xb9, 0xd5, 0x81, 0x9c, 0xf8, 0x6c, 0x84, 0x77,
    0xff, 0x54, 0x78, 0x26, 0x5f, 0xbe, 0xe8, 0x1e,
    0x36, 0x9f, 0x34, 0x80, 0x5c, 0x45, 0x2c, 0x9b,
    0x76, 0xd5, 0x1b, 0x8f, 0xcc, 0xc3, 0xb8, 0xf5,
])
_XOR_CLIENT = bytes([0x78, 0x06, 0xad, 0x4c, 0x33, 0x86, 0x5d, 0x18,
                     0x4c, 0x01, 0x3f, 0x46])


def _rsa_encrypt(data: bytes) -> bytes:
    out = bytearray()
    step = _RSA_LEN - 11
    for i in range(0, len(data), step):
        chunk = data[i:i + step]
        pad = os.urandom(_RSA_LEN - len(chunk) - 3)
        buf = bytes([0, 2]) + bytes((b % 0xff) + 1 for b in pad) + b"\x00" + chunk
        c = pow(int.from_bytes(buf, "big"), _RSA_E, _RSA_N)
        out += c.to_bytes(_RSA_LEN, "big")
    return bytes(out)


def _rsa_decrypt(data: bytes) -> bytes:
    out = bytearray()
    for i in range(0, len(data), _RSA_LEN):
        chunk = data[i:i + _RSA_LEN]
        n = pow(int.from_bytes(chunk, "big"), _RSA_E, _RSA_N)
        raw = n.to_bytes((n.bit_length() + 7) // 8 or 0, "big")
        for j, b in enumerate(raw):
            if b == 0 and j != 0:
                out += raw[j + 1:]
                break
    return bytes(out)


def _derive_key(seed: bytes, size: int) -> bytes:
    key = bytearray(size)
    for i in range(size):
        key[i] = (seed[i] + _XOR_SEED[size * i]) & 0xff
        key[i] ^= _XOR_SEED[size * (size - i - 1)]
    return bytes(key)


def _xor_transform(data: bytes, key: bytes) -> bytes:
    data = bytearray(data)
    n, k = len(data), len(key)
    mod = n % 4
    for i in range(mod):
        data[i] ^= key[i % k]
    for i in range(mod, n):
        data[i] ^= key[(i - mod) % k]
    return bytes(data)


def encode_download_params(payload: bytes, key: bytes | None = None) -> str:
    key = key or os.urandom(16)
    tail = _xor_transform(payload, _derive_key(key, 4))
    tail = tail[::-1]
    tail = _xor_transform(tail, _XOR_CLIENT)
    return base64.b64encode(_rsa_encrypt(key + tail)).decode()


def decode_download_params(encoded: str, key: bytes) -> bytes:
    data = _rsa_decrypt(base64.b64decode(encoded))
    out = data[16:]
    out = _xor_transform(out, _derive_key(data[:16], 12))
    out = out[::-1]
    return _xor_transform(out, _derive_key(key, 4))


def _cookie_pairs(cookie: str) -> dict:
    out = {}
    for seg in (cookie or "").split(";"):
        seg = seg.strip()
        if "=" not in seg:
            continue
        k, v = seg.split("=", 1)
        out[k.strip()] = v.strip()
    return out


def _norm_cookie(cookie: str) -> str:
    d = _cookie_pairs(cookie)
    keys = [("UID", "UID"), ("CID", "CID"), ("SEID", "SEID"), ("KID", "KID")]
    parts = []
    for k, ck in keys:
        v = d.get(k) or d.get(k.lower()) or d.get(k.upper())
        if v:
            parts.append(f"{ck}={v}")
    return ";".join(parts)



# ---- 上传加密（对齐飞牛 pan115 upload.mjs）----
_UP_AES_KEY = bytes.fromhex("fb1a19d652f5aaf7bc651d0f69bf422f")
_UP_AES_IV = bytes.fromhex("69bf422f49960550a0ad44ec3446cb4c")
_UP_AES_PUBKEY = bytes.fromhex(
    "1d030e80a178dceececda377de128d8ed9ddcf55ae61ed46ea121a1cfc81")
_UP_CRC_SALT = b"^j>WD3Kr?J2gLFjD4W2y@"
_UP_MD5_SALT = b"Qclm8MGWUv59TnrR0XPg"
_UP_APP_VER = "36.2.28"
_UP_OSS_BUCKET = "fhnfile"
_UP_OSS_HOST = ".oss-cn-shenzhen.aliyuncs.com"
_UP_MIN_PART = 4 << 20
_UP_MAX_PARTS = 10000
_UP_SIMPLE_MAX = 8 << 20
_UP_OSS_SUB = {"uploads", "uploadId", "partNumber", "sequential"}


def _up_pad(data: bytes) -> bytes:
    rem = (-len(data)) & 15
    return data + bytes([rem]) * rem if rem else data


def _up_aes_encrypt(data: bytes) -> bytes:
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    enc = Cipher(algorithms.AES(_UP_AES_KEY), modes.CBC(_UP_AES_IV)).encryptor()
    return enc.update(_up_pad(data)) + enc.finalize()


def _up_aes_decrypt(data: bytes) -> bytes:
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    data = data[:len(data) & -16]
    if not data:
        raise DriveError("115", "上传响应不是有效加密数据")
    dec = Cipher(algorithms.AES(_UP_AES_KEY), modes.CBC(_UP_AES_IV)).decryptor()
    out = dec.update(data) + dec.finalize()
    if out:
        n = out[-1]
        if 0 < n < 16 and len(out) >= n and out[-n:] == bytes([n]) * n:
            out = out[:-n]
    return out


def _up_lz4_block(src: bytes, out_size: int) -> bytes:
    out = bytearray(out_size)
    ip = op = 0
    n = len(src)
    while ip < n:
        token = src[ip]; ip += 1
        lit = token >> 4
        if lit == 15:
            while ip < n:
                b = src[ip]; ip += 1; lit += b
                if b != 255:
                    break
        if lit:
            if ip + lit > n or op + lit > out_size:
                return bytes(out[:op])
            out[op:op + lit] = src[ip:ip + lit]
            ip += lit; op += lit
        if ip >= n:
            break
        if ip + 2 > n:
            break
        offset = src[ip] | (src[ip + 1] << 8); ip += 2
        if offset <= 0 or offset > op:
            break
        mlen = (token & 15) + 4
        if (token & 15) == 15:
            while ip < n:
                b = src[ip]; ip += 1; mlen += b
                if b != 255:
                    break
        m = op - offset
        for _ in range(mlen):
            if op >= out_size:
                break
            out[op] = out[m]; op += 1; m += 1
    return bytes(out[:op])


def _up_lz4_multi(src: bytes) -> bytes:
    out = bytearray()
    off = 0
    n = len(src)
    while off + 2 <= n:
        ln = src[off] | (src[off + 1] << 8)
        off += 2
        if not ln:
            break
        if off + ln > n:
            break
        out += _up_lz4_block(src[off:off + ln], 8192)
        off += ln
    return bytes(out)


def _up_decode_response(raw: bytes) -> dict:
    plain = _up_lz4_multi(_up_aes_decrypt(raw))
    return json.loads(plain.decode("utf-8"))


def _up_encode_token(ts: int) -> str:
    ts_b = (int(ts) & 0xffffffff).to_bytes(4, "little")
    head = (_UP_AES_PUBKEY[:15] + bytes([0, 115, 0, 0, 0]) + ts_b
            + _UP_AES_PUBKEY[15:] + bytes([0, 1, 0, 0, 0]))
    crc = zlib.crc32(_UP_CRC_SALT + head) & 0xffffffff
    return base64.b64encode(head + crc.to_bytes(4, "little")).decode()


def _up_sha1(s) -> str:
    if isinstance(s, str):
        s = s.encode()
    return hashlib.sha1(s).hexdigest()


def _up_make_request(payload: dict) -> tuple[str, bytes]:
    t = int(time.time())
    params = dict(payload)
    params["t"] = str(t)
    userid = str(params.get("userid") or "")
    fileid = str(params.get("fileid") or "")
    target = str(params.get("target") or "")
    sig = hashlib.sha1(
        (str(params.get("userkey") or "")
         + _up_sha1(f"{userid}{fileid}{target}0")
         + "000000").encode()).hexdigest().upper()
    params["sig"] = sig
    try:
        uid_int = int(userid)
    except Exception:
        uid_int = 0
    md5 = hashlib.md5(_UP_MD5_SALT)
    md5.update(f"{fileid}{params.get('filesize')}{params.get('sign_key') or ''}"
               f"{params.get('sign_val') or ''}{userid}{t}".encode())
    md5.update(hashlib.md5(str(uid_int).encode()).hexdigest().encode())
    md5.update(_UP_APP_VER.encode())
    params["token"] = md5.hexdigest()
    form = urllib.parse.urlencode(
        [(k, params[k]) for k in sorted(params)
         if params[k] not in (None, "")])
    return _up_encode_token(t), _up_aes_encrypt(form.encode())


def _up_oss_sign(method: str, key: str, query: dict, bucket: str,
                 headers: dict, access: str, secret: str) -> str:
    q = "&".join(
        f"{urllib.parse.quote(k)}={urllib.parse.quote(str(query[k]))}"
        for k in sorted(query or {}) if k in _UP_OSS_SUB)
    lower = {k.lower(): v for k, v in (headers or {}).items()}
    oss_headers = "\n".join(
        f"{k}:{str(lower[k]).strip()}"
        for k in sorted(lower) if k.startswith("x-oss-"))
    canonical = f"/{bucket}/{key}"
    sts = (f"{method}\n{lower.get('content-md5', '')}\n"
           f"{lower.get('content-type', '')}\n{lower.get('date', '')}\n")
    if oss_headers:
        sts += oss_headers + "\n"
    sts += canonical + (f"?{q}" if q else "")
    sig = base64.b64encode(
        hmac.new(secret.encode(), sts.encode(), hashlib.sha1).digest()).decode()
    return f"OSS {access}:{sig}"


class Pan115Adapter(DriveAdapter):
    key = "115"
    display_name = "115网盘"
    capabilities = {
        "copy": True, "move": True, "mkdir": True,
        "trash": True, "share": True, "rename": True,
    }

    def __init__(self, account_id: str | None = None):
        self.account_id = account_id or self.key
        # 下载直链会下发一个 .115cdn.net 的临时 Cookie，必须带回下载请求
        self._dl_cookie = ""
        self._dir_cache: dict = {}

    # ---------- 基础 ----------
    def _cookie(self) -> str:
        return self._acct_data().get("cookie", "") or ""

    def _headers(self, extra: dict | None = None) -> dict:
        h = {"User-Agent": UA, "Referer": "https://115.com/"}
        ck = self._cookie()
        if ck:
            h["Cookie"] = ck
        if extra:
            h.update(extra)
        return h

    def _save_cookie(self, cookie: str, account: str = "") -> None:
        d = self._acct_data()
        d["cookie"] = _norm_cookie(cookie)
        if account:
            d["account"] = account
        self._save_data(d)

    def _req(self, method: str, url: str, *, params=None, data=None,
             headers=None, timeout=30) -> dict:
        try:
            with httpx.Client(timeout=timeout, follow_redirects=True) as c:
                r = c.request(method, url, params=params, data=data,
                              headers=self._headers(headers))
        except httpx.HTTPError as e:
            raise DriveError("115", f"连接失败：{e}")
        if r.status_code in (401, 403):
            raise AuthExpired("115", "115 登录态已失效，请重新登录")
        try:
            d = r.json()
        except Exception:
            raise DriveError("115", f"返回非 JSON（HTTP {r.status_code}）")
        if not isinstance(d, dict):
            return {"data": d, "state": True}
        state = d.get("state")
        errno = d.get("errno") or d.get("errNo") or 0
        if state is False or (state is None and str(errno) not in ("0", "")):
            msg = d.get("error") or d.get("msg") or f"errno={errno}"
            if errno in (401, 990001, 10004) or "登录" in str(msg):
                raise AuthExpired("115", f"115 登录态已失效：{msg}")
            raise DriveError("115", str(msg), errno)
        return d

    def _pick(self, d: dict):
        return d.get("data") if isinstance(d.get("data"), (dict, list)) else d

    # ---------- 认证 ----------
    def _sso_check(self) -> tuple[bool, str]:
        """用 passportapi 的 check/sso 判断登录态，返回 (是否有效, 失效原因)。

        实测语义（与直觉相反，别按 state=1 判断成功）：
        - 登录有效：{"state": 0, "error": "", "data": {"user_id": ...}}
        - Cookie 被顶/过期：{"state": 1, "code": 40101038, "message": "该账号于20:10
          在115生活_网页端(设备Chrome)扫描登录..."}
        """
        if not self._cookie():
            return False, ""
        try:
            d = self._req("GET", API_LOGIN_CHECK)
        except AuthExpired:
            return False, ""
        except Exception as e:
            _log.info("115 check/sso 失败：%s", e)
            return False, ""
        if d.get("state") == 0:
            return True, ""
        return False, str(d.get("message") or d.get("error")
                          or d.get("msg") or "").strip()

    def login_status(self) -> dict:
        ok, reason = self._sso_check()
        if not ok:
            st = {"ok": False, "account": None}
            if reason:
                st["reason"] = reason
            return st
        try:
            info = {}
            try:
                info = self._user_info()
            except Exception:
                info = {}
            acc = info.get("user_name") or self._acct_data().get("account") or ""
            try:
                vipv = int(info.get("vip") or 0)
            except Exception:
                vipv = 0
            label = "VIP" if vipv >= 1 else "非会员"
            exp = "永久" if info.get("forever") else self._fmt_expire(info.get("expire"))
            return {"ok": True, "account": acc,
                    "vip": {"label": label, "expire": exp}}
        except AuthExpired:
            return {"ok": False, "account": None}
        except Exception as e:
            return {"ok": False, "account": None, "error": str(e)}

    def _user_info(self) -> dict:
        d = self._req("GET", API_USER_INFO)
        return self._pick(d) or {}

    def _user_name(self) -> str:
        return self._user_info().get("user_name") or ""

    def ensure_auth(self) -> None:
        if not self._cookie():
            raise AuthExpired("115", "115 未登录，请扫码或填写 Cookie")
        ok, reason = self._sso_check()
        if not ok:
            if reason:
                raise AuthExpired("115", f"115 登录态已失效：{reason}")
            raise AuthExpired("115", "115 登录态已失效，请重新登录")

    # ---------- 扫码 ----------
    def qrcode_start(self) -> dict:
        with httpx.Client(timeout=20, follow_redirects=True) as c:
            r = c.get(API_QRCODE_TOKEN, headers={"User-Agent": UA})
        d = r.json()
        if not d.get("state"):
            raise DriveError("115", d.get("msg") or "获取二维码失败")
        data = d.get("data") or {}
        uid = str(data.get("uid") or "")
        return {
            "uid": uid,
            "sign": str(data.get("sign") or ""),
            "time": int(data.get("time") or 0),
            "qrcode": str(data.get("qrcode") or ""),
            "image_url": f"{API_QRCODE_IMAGE}?uid={urllib.parse.quote(uid)}",
        }

    def qrcode_image(self, uid: str) -> bytes:
        with httpx.Client(timeout=20, follow_redirects=True) as c:
            r = c.get(API_QRCODE_IMAGE, params={"uid": uid},
                      headers={"User-Agent": UA})
        if r.status_code != 200:
            raise DriveError("115", "获取二维码图片失败")
        return r.content

    def qrcode_status(self, uid: str, t: int, sign: str) -> dict:
        try:
            with httpx.Client(timeout=8, follow_redirects=True) as c:
                r = c.get(API_QRCODE_STATUS, params={
                    "uid": uid, "time": t, "sign": sign, "_": int(time.time()),
                }, headers={"User-Agent": UA})
            d = r.json()
        except Exception as e:
            return {"status": -3,
                    "msg": f"115 二维码状态查询失败：{type(e).__name__}"}
        data = (d or {}).get("data") or {}
        try:
            st = int(data.get("status", 0))
        except Exception:
            st = 0
        return {"status": st, "msg": data.get("msg") or ""}

    def qrcode_login(self, uid: str) -> dict:
        with httpx.Client(timeout=20, follow_redirects=True) as c:
            r = c.post(API_QRCODE_LOGIN,
                       data={"account": uid, "app": "web"},
                       headers={"User-Agent": UA})
        d = r.json()
        if not d.get("state"):
            raise DriveError("115", d.get("msg") or "扫码登录失败")
        data = d.get("data") or {}
        ck = data.get("cookie") or {}
        cookie = ";".join(
            f"{k}={ck[k]}" for k in ("UID", "CID", "SEID", "KID") if ck.get(k))
        if not cookie:
            raise DriveError("115", "扫码登录未返回 Cookie")
        account = data.get("user_name") or ""
        self._save_cookie(cookie, account)
        return {"ok": True, "account": account, "cookie": cookie}

    def set_cookie(self, cookie: str) -> dict:
        cookie = (cookie or "").strip()
        if not cookie or "=" not in cookie:
            raise ValueError("Cookie 格式不正确")
        norm = _norm_cookie(cookie)
        pairs = _cookie_pairs(norm)
        if not pairs.get("UID") or not pairs.get("CID") or not pairs.get("SEID"):
            raise ValueError("Cookie 缺少 UID / CID / SEID")
        self._save_cookie(norm)
        return self.login_status()

    def logout(self) -> None:
        self._close_oss_http()
        config.del_drive(self.account_id or "115")
        config.save()

    # ---------- 读 ----------
    def list_dir(self, folder_id: str) -> list:
        self.ensure_auth()
        cid = str(folder_id or ROOT_ID)
        out, offset, limit = [], 0, 1150
        while True:
            d = self._req("GET", API_FILE_LIST, params={
                "aid": "1", "cid": cid, "o": "user_ptime", "asc": "0",
                "offset": str(offset), "show_dir": "1", "limit": str(limit),
                "snap": "0", "natsort": "0", "record_open_time": "1",
                "format": "json", "fc_mix": "0",
            })
            data = d.get("data") if isinstance(d.get("data"), list) else []
            count = int(d.get("count") or len(data))
            for x in data:
                out.append(self._map_item(x, cid))
            offset += limit
            if offset >= count or not data:
                break
        return out

    def _dir_info(self, folder_id: str) -> dict:
        fid = str(folder_id or "")
        if not fid or fid == "0":
            return {}
        if fid in self._dir_cache:
            return self._dir_cache[fid]
        try:
            d = self._req("GET", API_FILE_INFO, params={"file_id": fid})
            data = d.get("data") or []
            if isinstance(data, list) and data:
                meta = data[0]
            elif isinstance(data, dict):
                meta = data
            else:
                meta = {}
        except Exception:
            meta = {}
        if len(self._dir_cache) >= 2000:
            self._dir_cache.clear()
        self._dir_cache[fid] = meta
        return meta

    def _parents_of(self, parent_id: str):
        chain, cur, seen = [], str(parent_id or "0"), set()
        while cur and cur != "0" and cur not in seen:
            seen.add(cur)
            m = self._dir_info(cur)
            if not m:
                break
            chain.append({"id": cur, "name": str(m.get("n") or "")})
            cur = str(m.get("pid") or "0")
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
        offset = (page - 1) * limit
        # aid=1 正常文件区；aid=7 是回收站（旧实现误用了 7）。
        # cid=0 全盘，当前目录则传当前目录 id；该接口会递归子目录。
        cid = "0" if scope == "all" else str(folder_id or "0")
        d = self._req("GET", API_FILE_SEARCH, params={
            "aid": "1", "cid": cid, "format": "json",
            "offset": str(offset), "limit": str(limit),
            "search_value": kw, "type": "0", "count_folders": "1",
            "o": "file_name", "asc": "1",
        })
        rows = d.get("data") or []
        count = int(d.get("count") or 0)
        out = []
        for x in rows:
            item = self._map_item(x, str(folder_id or "0"))
            pid = str(item.get("parent_id") or "")
            parents = self._parents_of(pid)
            rel = "/" + "/".join([p["name"] for p in parents] + [item["name"]])
            item["parent_id"] = pid
            item["parents"] = parents
            item["rel_path"] = rel
            out.append(item)
        exclude = str(folder_id or "0") if scope != "all" else ""
        out = [x for x in out if str(x.get("id")) != exclude]
        return {
            "items": out,
            "total": count,
            "page": page,
            "has_more": offset + len(rows) < count,
            "next_cursor": "",
        }

    @staticmethod
    def _map_item(x: dict, parent: str = "") -> dict:
        fid = str(x.get("fid") or "")
        cid = str(x.get("cid") or "")
        is_dir = not fid
        name = str(x.get("n") or x.get("file_name") or "")
        size = int(x.get("s") or x.get("file_size") or 0)
        te = x.get("te") or x.get("t") or 0
        mtime = 0
        try:
            if is_dir:
                mtime = int(te)
            else:
                # 文件更新时间是 "2024-01-02 15:04"（东八区）
                import datetime
                dt = datetime.datetime.strptime(str(te), "%Y-%m-%d %H:%M")
                mtime = int(dt.replace(tzinfo=datetime.timezone(
                    datetime.timedelta(hours=8))).timestamp())
        except Exception:
            mtime = 0
        return {
            "id": fid or cid,
            "name": name,
            "size": size,
            "is_dir": is_dir,
            "mtime": mtime,
            "pick_code": str(x.get("pc") or ""),
            # 115 的目录用 pid 表示父目录；文件的父目录在 cid 字段。
            "parent_id": str((cid if not is_dir else x.get("pid")) or parent),
            "sha1": str(x.get("sha") or ""),
        }

    def get_download_url(self, file_id: str) -> str:
        self.ensure_auth()
        info = self._download_info(file_id)
        url = ((info.get("url") or {}).get("url") or "")
        if not url:
            raise DriveError("115", "未取得下载直链")
        return url

    def _download_info(self, file_id: str) -> dict:
        pick = self._pick_code(file_id)
        if not pick:
            raise DriveError("115", "文件缺少 pick_code，无法下载")
        key = os.urandom(16)
        payload = json.dumps({"pickcode": pick}, separators=(",", ":")).encode()
        encoded = encode_download_params(payload, key)
        try:
            with httpx.Client(timeout=30, follow_redirects=True) as c:
                r = c.post(API_DOWNLOAD_URL,
                           params={"t": int(time.time())},
                           data={"data": encoded},
                           headers=self._headers({"User-Agent": UA}))
        except httpx.HTTPError as e:
            raise DriveError("115", f"连接失败：{e}")
        if r.status_code in (401, 403):
            raise AuthExpired("115", "115 登录态已失效，请重新登录")
        try:
            d = r.json()
        except Exception:
            raise DriveError("115", f"下载接口返回非 JSON（HTTP {r.status_code}）")
        if not d.get("state"):
            raise DriveError("115", d.get("error") or "下载接口失败")
        # 合并直链响应下发的临时 Cookie（.115cdn.net，下载必需）
        ck = self._cookie()
        extra = []
        for item in r.headers.get_list("set-cookie"):
            head = item.split(";", 1)[0]
            if "=" in head:
                name = head.split("=", 1)[0].strip()
                if name and name not in ck:
                    extra.append(head)
        self._dl_cookie = ck + ("; " + "; ".join(extra) if extra else "")
        data = d.get("data")
        if not data:
            raise DriveError("115", "下载接口未返回数据")
        raw = decode_download_params(str(data), key)
        parsed = json.loads(raw.decode("utf-8"))
        for _, info in parsed.items():
            if int(info.get("file_size") or 0) >= 0:
                return info
        raise DriveError("115", "下载接口返回空文件")

    def _pick_code(self, file_id: str) -> str:
        fid = str(file_id or "")
        if not fid:
            return ""
        d = self._req("GET", API_FILE_INFO, params={"file_id": fid})
        data = d.get("data") or {}
        files = data if isinstance(data, list) else (data.get("files") or [])
        if files:
            return str(files[0].get("pc") or "")
        return ""

    def download_headers(self) -> dict:
        h = {"User-Agent": UA, "Referer": "https://115.com/"}
        ck = self._dl_cookie or self._cookie()
        if ck:
            h["Cookie"] = ck
        return h

    def quota(self) -> dict:
        try:
            d = self._req("GET", "https://webapi.115.com/files/index_info")
            data = self._pick(d) or {}
            space = data.get("space_info") or data.get("space") or data

            def _num(v):
                if isinstance(v, dict):
                    v = v.get("size") or v.get("total") or v.get("used")
                try:
                    n = int(v or 0)
                except Exception:
                    n = 0
                return n if n > 0 else 0

            total = _num(space.get("all_total") or space.get("total")
                         or space.get("total_size"))
            used = _num(space.get("all_use") or space.get("used")
                        or space.get("used_size"))
            return {"used": used or None, "total": total or None}
        except Exception:
            return {"used": None, "total": None}

    def exists(self, parent_id: str, name: str):
        try:
            for x in self.list_dir(str(parent_id or ROOT_ID)):
                if x.get("name") == name:
                    return x
        except Exception:
            return None
        return None

    # ---------- 写 ----------
    def mkdir(self, parent_id: str, name: str) -> str:
        self.ensure_auth()
        d = self._req("POST", API_DIR_ADD,
                      data={"pid": str(parent_id or ROOT_ID), "cname": name})
        cid = d.get("cid") or (d.get("data") or {}).get("cid")
        if not cid:
            raise DriveError("115", "新建文件夹失败")
        return str(cid)

    def delete(self, ids: list, parent_id: str = "0") -> None:
        self.ensure_auth()
        if not ids:
            return
        form = {f"fid[{i}]": str(v) for i, v in enumerate(ids)}
        self._req("POST", API_FILE_DELETE, data=form)

    def move(self, ids: list, target_id: str) -> None:
        self.ensure_auth()
        if not ids:
            return
        form = {"pid": str(target_id or ROOT_ID)}
        form.update({f"fid[{i}]": str(v) for i, v in enumerate(ids)})
        self._req("POST", API_FILE_MOVE, data=form)

    def copy(self, ids: list, target_id: str) -> None:
        self.ensure_auth()
        if not ids:
            return
        form = {"pid": str(target_id or ROOT_ID)}
        form.update({f"fid[{i}]": str(v) for i, v in enumerate(ids)})
        self._req("POST", API_FILE_COPY, data=form)

    def rename(self, file_id: str, new_name: str) -> None:
        self.ensure_auth()
        form = {"fid": str(file_id), "file_name": new_name,
                f"files_new_name[{file_id}]": new_name}
        self._req("POST", API_FILE_RENAME, data=form)

    # ---------- 分享 ----------
    def resolve_share(self, url: str, code: str = "") -> dict:
        raw = (url or "").strip()
        share_code = ""
        receive = (code or "").strip()
        if "115.com/s/" in raw or "115cdn.com/s/" in raw:
            part = raw.split("/s/", 1)[1]
            share_code = part.split("?", 1)[0].split("#", 1)[0].strip("/")
            q = urllib.parse.parse_qs(urllib.parse.urlparse(raw).query)
            if not receive:
                receive = (q.get("password") or q.get("receive_code") or [""])[0]
        else:
            share_code = raw.strip("/").split("?", 1)[0]
        if not share_code:
            raise ValueError("无法识别 115 分享链接")
        snap = self._share_snap(share_code, receive, ROOT_ID)
        data = snap.get("data") or {}
        info = data.get("shareinfo") or {}
        return {
            "share_code": share_code,
            "receive_code": receive,
            "share_title": info.get("share_title") or "",
            "items": self._map_share_items(data.get("list") or []),
        }

    def _share_snap(self, share_code: str, receive_code: str,
                    cid: str, offset: int = 0, limit: int = 200) -> dict:
        return self._req("GET", API_SHARE_SNAP, params={
            "share_code": share_code,
            "receive_code": receive_code or "",
            "cid": str(cid or ROOT_ID),
            "offset": str(offset),
            "limit": str(limit),
            "asc": "0",
            "o": "file_name",
            "format": "json",
        }, headers={
            "Referer": f"https://115cdn.com/s/{share_code}?password={receive_code or ''}&",
        })

    @staticmethod
    def _map_share_items(items: list) -> list:
        out = []
        for x in items or []:
            fid = str(x.get("fid") or x.get("file_id") or "")
            cid = str(x.get("cid") or x.get("category_id") or "")
            name = str(x.get("n") or x.get("file_name") or x.get("name") or "")
            is_dir = not fid
            out.append({
                "id": fid or cid,
                "name": name,
                "size": int(x.get("s") or x.get("file_size") or 0),
                "is_dir": is_dir,
                "mtime": 0,
                "pick_code": str(x.get("pc") or x.get("pick_code") or ""),
            })
        return out

    def list_share(self, share_ctx: dict, folder_id: str) -> list:
        code = share_ctx.get("share_code") or ""
        receive = share_ctx.get("receive_code") or ""
        out = []
        offset = 0
        for _ in range(20):
            snap = self._share_snap(code, receive, folder_id or ROOT_ID,
                                    offset=offset, limit=200)
            items = (snap.get("data") or {}).get("list") or []
            out.extend(self._map_share_items(items))
            if len(items) < 200:
                break
            offset += 200
        return out

    def save_share(self, share_ctx: dict, ids: list, target_id: str) -> dict:
        self.ensure_auth()
        if not ids:
            raise DriveError("115", "未选择要转存的文件")
        fids = []
        for it in ids:
            if isinstance(it, dict):
                fids.append(str(it.get("fid") or it.get("id") or "").strip())
            else:
                fids.append(str(it).strip())
        fids = [x for x in fids if x]
        if not fids:
            raise DriveError("115", "未选择要转存的文件")
        d = self._req("POST", API_SHARE_RECEIVE, data={
            "share_code": share_ctx.get("share_code") or "",
            "receive_code": share_ctx.get("receive_code") or "",
            "file_id": ",".join(fids),
            "cid": str(target_id or ROOT_ID),
            "format": "json",
        })
        return d

    def list_my_shares(self, page: int = 1, page_size: int = 50) -> dict:
        self.ensure_auth()
        offset = max(0, (int(page) - 1) * int(page_size))
        d = self._req("GET", API_SHARE_SLIST, params={
            "offset": str(offset), "limit": str(min(100, int(page_size))),
            "order": "create_time", "asc": "0", "show_cancel_share": "0",
        })
        rows = d.get("list") or (d.get("data") or {}).get("list") or []
        items = []
        for x in rows:
            code = str(x.get("share_code") or "")
            ex = int(x.get("share_ex_time") or 0)
            items.append({
                "id": code,
                "share_code": code,
                "name": str(x.get("share_title") or ""),
                "access_code": str(x.get("receive_code") or ""),
                "url": str(x.get("share_url") or
                           (f"https://115.com/s/{code}" if code else "")),
                "expire_desc": (time.strftime("%Y-%m-%d", time.localtime(ex))
                                if ex else "长期"),
                "state": str(x.get("share_state_text") or ""),
            })
        return {"items": items, "count": int(d.get("count") or len(items))}

    def create_share(self, file_id: str, name: str = "", expire_days: int = 0,
                     access_mode: str = "none", access_code: str = "",
                     guest_fill: bool = False, free_extract: bool = True,
                     paid: bool = False, pay_amount: float = 0,
                     resource_desc: str = "",
                     auto_fill_code: bool = False) -> dict:
        self.ensure_auth()
        ids = [x for x in str(file_id).split(",") if x.strip()]
        if not ids:
            raise ValueError("未选择要分享的文件")
        before = set()
        try:
            pre = self.list_my_shares(1, 30)
            before = {str(x.get("share_code") or "") for x in pre.get("items") or []}
        except Exception:
            pass
        form = {
            "file_ids": ",".join(ids),
            "ignore_warn": "1",
            "is_asc": "0",
            "order": "file_name",
        }
        if access_mode not in ("none", "public") and access_code:
            form["receive_code"] = str(access_code)
            form["password"] = str(access_code)
        d = self._req("POST", API_SHARE_SEND, data=form)
        if expire_days:
            # 115 创建后单独改有效期
            pass
        after = self.list_my_shares(1, 30)
        rows = after.get("items") or []
        fresh = [x for x in rows if str(x.get("share_code") or "") not in before]
        picked = fresh[0] if fresh else (rows[0] if rows else {})
        code = str(picked.get("share_code") or "")
        if not code:
            raise DriveError("115", "分享已创建，但未能定位分享码，请到「我的分享」查看")
        if expire_days:
            try:
                self._req("POST", API_SHARE_UPDATE, data={
                    "share_code": code, "share_duration": str(expire_days),
                    "format": "json",
                })
            except Exception:
                pass
        pwd = str(picked.get("access_code") or picked.get("receive_code") or "")
        url = str(picked.get("url") or f"https://115.com/s/{code}")
        return {
            "share_code": code,
            "url": url,
            "access_code": pwd,
            "receive_code": pwd,
            "expire_desc": str(picked.get("expire_desc") or ""),
            "raw": d,
        }

    def cancel_shares(self, ids: list, action: str = "delete") -> dict:
        self.ensure_auth()
        codes = [str(x) for x in (ids or []) if str(x).strip()]
        if not codes:
            return {"count": 0}
        self._req("POST", API_SHARE_UPDATE, data={
            "share_code": ",".join(codes), "action": action, "format": "json",
        })
        return {"count": len(codes)}

    # ---------- 回收站 ----------
    def list_trash(self, page: int = 1, page_size: int = 50) -> dict:
        self.ensure_auth()
        offset = max(0, (int(page) - 1) * int(page_size))
        d = self._req("GET", API_RB_LIST, params={
            "aid": "1", "cid": ROOT_ID, "offset": str(offset),
            "limit": str(min(100, int(page_size))), "format": "json",
        })
        rows = d.get("data") if isinstance(d.get("data"), list) else []
        items = [{
            "id": str(x.get("id") or ""),
            "name": str(x.get("file_name") or ""),
            "size": int(x.get("file_size") or 0),
            "parent_id": str(x.get("cid") or ""),
            "parent_name": str(x.get("parent_name") or ""),
            "deleted_at": int(x.get("dtime") or 0),
        } for x in rows]
        return {"items": items, "count": int(d.get("count") or len(items)),
                "can_restore": True, "can_purge": True}

    def restore_trash(self, ids: list) -> dict:
        self.ensure_auth()
        form = {f"rid[{i}]": str(v) for i, v in enumerate(ids or [])}
        if form:
            self._req("POST", API_RB_REVERT, data=form)
        return {"count": len(ids or [])}

    def purge_trash(self, ids: list) -> dict:
        self.ensure_auth()
        form = {f"rid[{i}]": str(v) for i, v in enumerate(ids or [])}
        if not form:
            return {"count": 0}
        self._req("POST", API_RB_CLEAN, data=form)
        return {"count": len(ids or [])}

    def empty_trash(self) -> dict:
        self.ensure_auth()
        try:
            self._req("POST", API_RB_CLEAN, data={})
        except DriveError:
            # 需要安全密钥时退化为逐项删除；每轮都取第 1 页直到清空
            for _ in range(2000):
                rows = self.list_trash(1, 100).get("items") or []
                if not rows:
                    break
                self.purge_trash([x["id"] for x in rows])
        return {"ok": True}

    # ---------- 上传 ----------
    def _upload_info(self) -> dict:
        r = httpx.post("https://proapi.115.com/app/uploadinfo",
                       headers={"Cookie": self._cookie(),
                                "User-Agent": "Mozilla/5.0"},
                       timeout=30)
        d = r.json()
        if not d.get("state") or not d.get("userkey"):
            if r.status_code in (401, 403) or "登录" in str(d.get("error") or ""):
                raise AuthExpired("115", "115 登录态已失效，请重新登录")
            raise DriveError("115", d.get("error") or "获取上传信息失败")
        return {
            "user_id": str(d.get("user_id") or ""),
            "userkey": str(d.get("userkey") or ""),
            "size_limit": int(d.get("size_limit") or 0),
        }

    def _upload_token(self) -> dict:
        r = httpx.get("https://uplb.115.com/3.0/gettoken.php",
                      headers={"Cookie": self._cookie(),
                               "User-Agent": "Mozilla/5.0"},
                      timeout=30)
        d = r.json()
        token = {
            "access_key_id": d.get("AccessKeyId") or d.get("accessKeyId") or "",
            "access_key_secret": d.get("AccessKeySecret") or d.get("accessKeySecret") or "",
            "security_token": d.get("SecurityToken") or d.get("securityToken") or "",
        }
        if not token["access_key_id"] or not token["security_token"]:
            raise DriveError("115", "获取 OSS 上传令牌失败")
        return token

    def _upload_init(self, path: str, sha1: str, filename: str,
                     parent_cid: str, info: dict, size: int) -> dict:
        target = f"U_1_{parent_cid or ROOT_ID}"
        sign_key = sign_val = ""
        for _attempt in range(3):
            payload = {
                "appid": "0",
                "appversion": _UP_APP_VER,
                "userid": info["user_id"],
                "userkey": info["userkey"],
                "topupload": "true",
                "fileid": sha1,
                "filename": filename,
                "filesize": str(size),
                "target": target,
                "path": "",
            }
            if sign_key:
                payload["sign_key"] = sign_key
                payload["sign_val"] = sign_val
            k_ec, body = _up_make_request(payload)
            r = httpx.post(
                "https://uplb.115.com/4.0/initupload.php",
                params={"k_ec": k_ec}, content=body,
                headers={
                    "Content-Type": "application/x-www-form-urlencoded",
                    "User-Agent": f"Mozilla/5.0 115disk/{_UP_APP_VER}",
                    "Cookie": self._cookie(),
                }, timeout=120)
            if r.status_code in (401, 403):
                raise AuthExpired("115", "115 登录态已失效，请重新登录")
            try:
                resp = _up_decode_response(r.content)
            except Exception:
                text = r.text.strip()
                if text.startswith("{"):
                    try:
                        d = json.loads(text)
                        raise DriveError("115", d.get("message") or d.get("statusmsg")
                                         or "上传初始化失败")
                    except DriveError:
                        raise
                raise DriveError("115", "上传初始化响应解密失败（协议可能已变更）")
            status = int(resp.get("status") or 0)
            data = resp.get("data") or {}
            if status == 2:
                return {"reuse": True,
                        "pickcode": resp.get("pickcode") or data.get("pickcode") or ""}
            if status == 7:
                check = str(resp.get("sign_check") or data.get("sign_check") or "")
                sign_key = str(resp.get("sign_key") or data.get("sign_key") or "")
                m = re.match(r"(\d+)-(\d+)", check)
                if not m or not sign_key:
                    raise DriveError("115", "秒传校验参数缺失")
                start, end = int(m.group(1)), int(m.group(2))
                if end >= size:
                    raise DriveError("115", "秒传校验区间超出文件大小")
                with open(path, "rb") as f:
                    f.seek(start)
                    sign_val = hashlib.sha1(f.read(end - start + 1)).hexdigest().upper()
                continue
            if status == 1:
                bucket = resp.get("bucket") or data.get("bucket")
                obj = resp.get("object") or data.get("object")
                if not bucket or not obj:
                    raise DriveError("115", "上传初始化未返回 OSS 对象")
                return {
                    "reuse": False,
                    "pickcode": resp.get("pickcode") or data.get("pickcode") or "",
                    "bucket": bucket,
                    "object": obj,
                    "callback": resp.get("callback") or data.get("callback"),
                }
            raise DriveError("115", f"上传初始化失败（status {status}）"
                             f"{resp.get('message') or resp.get('statusmsg') or ''}")
        raise DriveError("115", "秒传校验失败，请重试")

    @staticmethod
    def _oss_url(bucket: str, key: str, query: dict | None = None) -> str:
        path = "/".join(urllib.parse.quote(x) for x in key.split("/"))
        url = f"http://{bucket}{_UP_OSS_HOST}/{path}"
        if query:
            url += "?" + urllib.parse.urlencode(query)
        return url

    def _oss_request(self, method: str, bucket: str, key: str, token: dict,
                     query: dict | None = None, headers: dict | None = None,
                     body: bytes | None = None, timeout: float = 300):
        headers = dict(headers or {})
        headers.setdefault("date", email.utils.formatdate(usegmt=True))
        headers["x-oss-security-token"] = token["security_token"]
        headers["authorization"] = _up_oss_sign(
            method, key, query or {}, bucket, headers,
            token["access_key_id"], token["access_key_secret"])
        return self._oss_http().request(method, self._oss_url(bucket, key, query),
                                        headers=headers, content=body,
                                        timeout=timeout)

    def _oss_http(self) -> httpx.Client:
        """OSS 上传用的长连接客户端。

        原来每个分片都 httpx.request() 新建 TCP 连接（115 的 OSS 还是 http），
        连接开销吃掉了大部分吞吐；复用后与光鸭一样能提升数倍。
        """
        c = getattr(self, "_oss_client", None)
        if c is None:
            c = httpx.Client(
                timeout=httpx.Timeout(300.0),
                limits=httpx.Limits(max_keepalive_connections=16,
                                    max_connections=16,
                                    keepalive_expiry=120.0),
            )
            self._oss_client = c
        return c

    def _close_oss_http(self) -> None:
        c = getattr(self, "_oss_client", None)
        if c is not None:
            try:
                c.close()
            except Exception:
                pass
            self._oss_client = None

    @staticmethod
    def _callback_headers(callback) -> dict:
        h = {}
        cb = callback if isinstance(callback, dict) else None
        if not cb:
            return h
        if cb.get("callback"):
            h["x-oss-callback"] = base64.b64encode(
                str(cb["callback"]).encode()).decode()
        if cb.get("callback_var"):
            h["x-oss-callback-var"] = base64.b64encode(
                str(cb["callback_var"]).encode()).decode()
        return h

    @staticmethod
    def _xml_value(xml: str, tag: str) -> str:
        m = re.search(rf"<{tag}>([^<]*)</{tag}>", xml or "")
        return m.group(1) if m else ""

    def _existing_part_etag(self, bucket, obj, token, upload_id, n) -> str:
        """顺序分片重试时，服务端可能已收到上一份；ListParts 拿回 ETag。"""
        try:
            r = self._oss_request("GET", bucket, obj, token,
                                  query={"uploadId": upload_id})
            if r.status_code >= 300:
                return ""
            m = re.search(
                r"<Part>.*?<PartNumber>%d</PartNumber>.*?<ETag>(.*?)</ETag>.*?</Part>"
                % int(n), r.text or "", re.S)
            return m.group(1).strip() if m else ""
        except Exception:
            return ""

    def _find_fid_by_sha1(self, parent_id: str, sha1: str) -> str:
        for _ in range(15):
            try:
                for x in self.list_dir(parent_id):
                    if str(x.get("sha1") or "").upper() == sha1.upper():
                        return str(x.get("id") or "")
            except Exception:
                pass
            time.sleep(1)
        return ""

    def probe_instant_by_hash(self, parent_id: str, name: str, size: int,
                              md5: str = "", sha1: str = "", on_hit=None):
        """凭 SHA1 申请秒传；命中返回文件 id，未命中返回 None。"""
        if not name or not sha1 or len(str(sha1)) != 40:
            return None
        self.ensure_auth()
        parent = str(parent_id or ROOT_ID)
        try:
            info = self._upload_info()
            if info.get("size_limit") and int(size) > int(info["size_limit"]):
                return None
            init = self._upload_init("", str(sha1).upper(), name, parent,
                                     info, int(size))
        except Exception:
            # status=7 需要本地文件做区间校验，跨盘场景直接降级中转
            return None
        if not init.get("reuse"):
            return None
        if on_hit:
            try:
                on_hit()
            except Exception:
                pass
        try:
            return self._find_fid_by_sha1(parent, str(sha1).upper()) or None
        except Exception:
            return None

    def instant_probe_hint(self) -> str:
        return "115 网盘秒传需要 SHA1"

    def file_hash(self, file_id: str) -> dict:
        """115 文件信息接口可能返回 sha1；拿不到就返回空。"""
        try:
            d = self._req("GET", API_FILE_INFO,
                          params={"file_id": str(file_id)})
        except Exception:
            return {}
        data = d.get("data")
        item = None
        if isinstance(data, list) and data:
            item = data[0]
        elif isinstance(data, dict):
            item = data
        if not isinstance(item, dict):
            return {}
        sha = str(item.get("sha") or item.get("sha1") or "").strip().lower()
        return {"sha1": sha} if len(sha) == 40 else {}

    def upload(self, local_path: str, parent_id: str, on_progress=None,
               pre_md5: str = "", pre_sha1: str = "", on_bytes=None,
               before_bytes=None, allow_instant: bool = True,
               should_cancel=None, on_multipart=None, should_abort=None,
               on_part=None, up_info: dict | None = None,
               on_stage=None) -> str:
        from pathlib import Path

        self.ensure_auth()
        path = Path(local_path)
        if not path.is_file():
            raise DriveError("115", f"文件不存在: {local_path}")
        total = path.stat().st_size
        filename = path.name
        parent = str(parent_id or ROOT_ID)

        def _check_cancel():
            if should_cancel and should_cancel():
                raise DriveError("115", "上传已取消")

        _check_cancel()
        if pre_sha1 and len(pre_sha1) == 40:
            sha1 = pre_sha1.upper()
        else:
            h = hashlib.sha1()
            done = 0
            with open(path, "rb") as f:
                while True:
                    buf = f.read(8 << 20)
                    if not buf:
                        break
                    h.update(buf)
                    done += len(buf)
                    if on_progress and total > 0:
                        on_progress(round(5.0 * done / total, 2))
            sha1 = h.hexdigest().upper()

        info = self._upload_info()
        if info.get("size_limit") and total > int(info["size_limit"]):
            raise DriveError("115", "文件超过当前账号单文件上传上限")
        init = self._upload_init(str(path), sha1, filename, parent, info, total)
        if init.get("reuse"):
            if not allow_instant:
                raise DriveError("115", "115 返回秒传，当前已禁用秒传")
            if on_stage:
                try:
                    on_stage("hit")
                except Exception:
                    pass
            if up_info is not None:
                up_info["instant"] = True
            if on_progress:
                on_progress(100.0)
            fid = self._find_fid_by_sha1(parent, sha1)
            if not fid:
                raise DriveError("115", "秒传命中但找不到目标文件 id")
            return fid
        if on_stage:
            try:
                on_stage("miss")
            except Exception:
                pass

        bucket = init.get("bucket") or _UP_OSS_BUCKET
        obj = init["object"]
        callback = init.get("callback")
        token = self._upload_token()
        cb_headers = self._callback_headers(callback)
        loaded = 0

        if total <= _UP_SIMPLE_MAX:
            _check_cancel()
            body = path.read_bytes()
            if before_bytes:
                before_bytes(len(body))
            t0 = time.time()
            r = None
            last_err = ""
            for _try in range(3):
                try:
                    r = self._oss_request("PUT", bucket, obj, token,
                                          headers=cb_headers, body=body)
                    if r.status_code < 300:
                        break
                    last_err = f"HTTP {r.status_code} {r.text[:80]}"
                except Exception as e:
                    last_err = str(e)
                if _try < 2:
                    time.sleep(0.6 * (_try + 1))
            if r is None or r.status_code >= 300:
                raise DriveError("115", f"OSS 上传失败：{last_err}")
            if on_part:
                on_part(len(body), time.time() - t0)
            loaded = total
            if on_progress:
                on_progress(100.0)
        else:
            part_size = max(_UP_MIN_PART, 1 << max(0, (max(1, (total + _UP_MAX_PARTS - 1) // _UP_MAX_PARTS) - 1).bit_length()))
            r = self._oss_request("POST", bucket, obj, token,
                                  query={"uploads": "1", "sequential": "1"})
            if r.status_code >= 300:
                raise DriveError("115", f"OSS 初始化分片失败（HTTP {r.status_code}）"
                                 f"{r.text[:120]}")
            upload_id = self._xml_value(r.text, "UploadId")
            if not upload_id:
                raise DriveError("115", "OSS 未返回 UploadId")
            mp_state = {"type": "115", "bucket": bucket, "object": obj,
                        "upload_id": upload_id, "part_size": part_size,
                        "parts": {}}
            parts = []
            total_parts = max(1, (total + part_size - 1) // part_size)
            with open(path, "rb") as f:
                for n in range(1, total_parts + 1):
                    _check_cancel()
                    start = (n - 1) * part_size
                    length = min(part_size, total - start)
                    f.seek(start)
                    buf = f.read(length)
                    if before_bytes:
                        before_bytes(len(buf))
                    _check_cancel()
                    last = None
                    for attempt in range(3):
                        try:
                            t0 = time.time()
                            rr = self._oss_request(
                                "PUT", bucket, obj, token,
                                query={"uploadId": upload_id,
                                       "partNumber": str(n)},
                                body=buf)
                            if rr.status_code >= 300:
                                # 顺序分片不允许覆盖已上传的分片；上一次请求
                                # 超时但服务端已落盘时，重试会得到 409。
                                if rr.status_code == 409 and (
                                        "PartAlreadyExist" in (rr.text or "")
                                        or "PartNotSequential" in (rr.text or "")):
                                    etag = self._existing_part_etag(
                                        bucket, obj, token, upload_id, n)
                                    if etag:
                                        if on_part:
                                            on_part(len(buf), time.time() - t0)
                                        parts.append({"part": n, "etag": etag})
                                        last = None
                                        break
                                raise DriveError("115",
                                                 f"OSS 分片 {n} 失败（HTTP {rr.status_code}）")
                            etag = rr.headers.get("etag") or (
                                '"' + hashlib.md5(buf).hexdigest().upper() + '"')
                            if on_part:
                                on_part(len(buf), time.time() - t0)
                            last = None
                            parts.append({"part": n, "etag": etag})
                            break
                        except Exception as e:
                            last = e
                            if attempt < 2:
                                time.sleep(300 * 2 ** attempt / 1000.0)
                    if last is not None:
                        raise last
                    loaded += len(buf)
                    mp_state["parts"][str(n)] = True
                    if on_progress and total > 0:
                        on_progress(round(100.0 * loaded / total, 2))
            _check_cancel()
            xml = ('<?xml version="1.0" encoding="utf-8"?><CompleteMultipartUpload>'
                   + "".join(
                       f"<Part><PartNumber>{x['part']}</PartNumber>"
                       f"<ETag>{x['etag']}</ETag></Part>"
                       for x in sorted(parts, key=lambda y: y["part"]))
                   + "</CompleteMultipartUpload>")
            hdrs = {"content-type": "text/xml"}
            hdrs.update(cb_headers)
            r = self._oss_request("POST", bucket, obj, token,
                                  query={"uploadId": upload_id},
                                  headers=hdrs, body=xml.encode())
            if r.status_code >= 300:
                raise DriveError("115", f"OSS 合并分片失败（HTTP {r.status_code}）"
                                 f"{r.text[:120]}")
            try:
                parsed = json.loads(r.text)
                if parsed.get("state") is False:
                    raise DriveError("115", parsed.get("message") or "上传完成回调失败")
            except json.JSONDecodeError:
                pass
            if on_progress:
                on_progress(100.0)

        fid = self._find_fid_by_sha1(parent, sha1)
        if not fid:
            raise DriveError("115", "上传完成但未在目录中找到文件")
        return fid
