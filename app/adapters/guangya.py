"""光鸭云盘适配器（手机号 + 短信验证码登录）

API 参考 OpenList drivers/guangyapan 与已安装 Skill 的接口。
"""
import base64
import email.utils
import hashlib
import hmac
import json
import logging
import os
import random
import re
import threading
import time
import urllib.parse
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

import httpx

from .base import DriveAdapter, AuthExpired, DriveError
from .. import config

_log = logging.getLogger("guangya")

ACCOUNT_BASE = "https://account.guangyapan.com"
API_BASE = "https://api.guangyapan.com"

# 光鸭风控：目录列举请求按账号限速（最小间隔）+ 遇限流全局冷却/指数退避重试
_RATE_MAX_RETRIES = 4
_LIST_MIN_INTERVAL = 0.25
_RATE_LOCK = threading.Lock()
_RATE_NEXT: dict[str, float] = {}


def _rate_acquire(aid: str, pace: float = 0.0) -> None:
    """按账号等待冷却并占用下一次请求时间片。"""
    wait = 0.0
    with _RATE_LOCK:
        now = time.time()
        base = max(now, _RATE_NEXT.get(aid, 0.0))
        wait = base - now
        _RATE_NEXT[aid] = base + max(0.0, pace)
    if wait > 0:
        time.sleep(wait)


def _rate_set_cooldown(aid: str, delay: float) -> None:
    with _RATE_LOCK:
        target = time.time() + max(0.0, delay)
        if _RATE_NEXT.get(aid, 0.0) < target:
            _RATE_NEXT[aid] = target


def _rate_delay(attempt: int, r=None) -> float:
    """优先遵守 Retry-After，否则指数退避 + 抖动：1/2/4/8 秒。"""
    if r is not None:
        ra = (r.headers.get("Retry-After") or "").strip()
        if ra:
            try:
                return max(0.5, min(30.0, float(ra)))
            except Exception:
                pass
    base = min(30.0, 1.0 * (2 ** max(0, attempt)))
    return base + random.uniform(0.1, 0.5)


def _is_rate_limit_payload(d) -> bool:
    if not isinstance(d, dict):
        return False
    msg = str(d.get("msg") or d.get("message") or "").lower()
    code = str(d.get("code") or "").strip()
    if code in ("429", "200429") or "rate_limit" in msg or "too many" in msg:
        return True
    return any(k in msg for k in ("频繁", "限流", "稍后重试", "稍后再试", "throttl"))

CLIENT_ID = "atcFkeidp8ndm9yC"
SDK_VERSION = "9.0.2"
CLIENT_VERSION = "0.0.1"

SHARE_TEMPLATE_DEFAULT = (
    "光鸭云盘用户给你分享了：{{filename}}，点击链接或复制整段内容，"
    "打开「光鸭APP」即可获取。\n链接：{{link}}"
)


def _norm_captcha_phone(phone: str) -> str:
    p = "".join(ch for ch in str(phone or "") if ch.isdigit())
    if p.startswith("86") and len(p) > 11:
        p = p[2:]
    return p


def _norm_phone(phone: str) -> str:
    p = str(phone or "").replace(" ", "").strip()
    if not p:
        return ""
    if p.startswith("+"):
        if p.startswith("+86") and len(p) > 3:
            return "+86 " + p[3:]
        return p
    digits = _norm_captcha_phone(p)
    if len(digits) == 11:
        return "+86 " + digits
    return p


def _is_ok_msg(msg: str) -> bool:
    msg = str(msg or "").strip()
    return msg == "" or msg.lower() == "success"


def _is_done_msg(msg: str) -> bool:
    msg = str(msg or "").strip().lower()
    return msg in ("上传已完成", "upload completed", "already uploaded", "秒传成功")


# 32MB 分片下 4 路并发在 NAS 上实测约 21~24MiB/s（顺序单路约 14~19MiB/s），
# 继续加并发（6/8 路）或加大分片反而更慢。
_UPLOAD_WORKERS = 4


def _part_size(size: int) -> int:
    """分片大小对齐 LitePan：大分片减少请求数，吞吐高得多。

    实测 96MB 真传（连接复用）：1MB 分片 13.4MB/s、4MB 30.7MB/s、16MB 29.4MB/s、
    32MB 27.4MB/s；分片过小主要浪费在请求开销上。
    """
    mb = 1024 * 1024
    if size <= 32 * 1024 * mb:
        return 32 * mb
    if size <= 128 * 1024 * mb:
        return 64 * mb
    return 128 * mb


def _root_id(value) -> str:
    """光鸭根目录 parentId 是空串，前端统一用 "0"，这里做归一化。"""
    s = "" if value is None else str(value)
    return "" if s in ("0", "") else s


class GuangYaAdapter(DriveAdapter):
    key = "guangya"
    display_name = "光鸭云盘"
    capabilities = {
        "copy": True, "move": True, "mkdir": True,
        "trash": True, "share": True, "rename": True,
    }

    def __init__(self, account_id: str | None = None):
        self.account_id = account_id or self.key
        self._file_cache: dict = {}
        self._on_account_bound()
        if not self._device_id:
            self._device_id = os.urandom(16).hex()
            self._device_sign = "wdi10." + self._device_id
            self._save()

    def _on_account_bound(self) -> None:
        self._assets_cache = None
        self._assets_ts = 0.0
        d = self._acct_data()
        self._device_id = d.get("device_id") or ""
        self._device_sign = d.get("device_sign") or ""
        self._access = d.get("access_token") or ""
        self._refresh = d.get("refresh_token") or ""
        self._expire_at = float(d.get("expire_at") or 0)
        self._account = d.get("account") or ""
        self._nickname = d.get("nickname") or ""
        self._phone = d.get("phone") or ""

    # ---------- 持久化 ----------
    def _save(self, **kw) -> None:
        d = self._acct_data()
        d.update({
            "device_id": self._device_id,
            "device_sign": self._device_sign,
            "access_token": self._access,
            "refresh_token": self._refresh,
            "expire_at": self._expire_at,
            "account": self._account,
            "nickname": self._nickname,
            "phone": self._phone,
        })
        d.update(kw)
        self._save_data(d)

    def _headers_account(self) -> dict:
        return {
            "Accept": "application/json, text/plain, */*",
            "Content-Type": "application/json",
            "X-Device-Model": "chrome%2F147.0.0.0",
            "X-Device-Name": "PC-Chrome",
            "X-Device-Sign": self._device_sign,
            "X-Net-Work-Type": "NONE",
            "X-OS-Version": "MacIntel",
            "X-Platform-Version": "1",
            "X-Protocol-Version": "301",
            "X-Provider-Name": "NONE",
            "X-SDK-Version": SDK_VERSION,
            "X-Client-Id": CLIENT_ID,
            "X-Client-Version": CLIENT_VERSION,
            "X-Device-Id": self._device_id,
        }

    def _headers_api(self) -> dict:
        h = {
            "Accept": "application/json, text/plain, */*",
            "Content-Type": "application/json",
            "Did": self._device_id,
            "Dt": "4",
        }
        if self._access:
            h["Authorization"] = "Bearer " + self._access
        return h

    # ---------- 登录 ----------
    def send_code(self, phone: str) -> dict:
        phone_e164 = _norm_phone(phone)
        if not phone_e164:
            raise ValueError("请填写手机号")
        headers = self._headers_account()
        captcha = ""
        try:
            r = httpx.post(ACCOUNT_BASE + "/v1/shield/captcha/init",
                           json={
                               "client_id": CLIENT_ID,
                               "action": "POST:/v1/auth/verification",
                               "device_id": self._device_id,
                               "meta": {
                                   "username": _norm_captcha_phone(phone),
                                   "phone_number": _norm_captcha_phone(phone),
                                   "VERIFICATION_PHONE": _norm_captcha_phone(phone),
                               },
                           }, headers=headers, timeout=25)
            if r.status_code == 200:
                captcha = (r.json() or {}).get("captcha_token") or ""
        except Exception:
            captcha = ""
        if captcha:
            headers = dict(headers, **{"X-Captcha-Token": captcha})
        r = httpx.post(ACCOUNT_BASE + "/v1/auth/verification",
                       json={"phone_number": phone_e164, "target": "ANY",
                             "client_id": CLIENT_ID},
                       headers=headers, timeout=25)
        try:
            d = r.json()
        except Exception:
            raise DriveError("guangya", f"发送验证码失败（HTTP {r.status_code}）")
        if d.get("error") or not d.get("verification_id"):
            raise DriveError("guangya", d.get("error_description") or d.get("error")
                             or "发送验证码失败")
        vid = str(d.get("verification_id"))
        self._save(pending_phone=phone_e164, pending_verification_id=vid)
        return {"ok": True}

    def login(self, phone: str, code: str) -> dict:
        phone_e164 = _norm_phone(phone)
        code = str(code or "").strip()
        if not phone_e164 or not code:
            raise ValueError("手机号和验证码都要填")
        d = self._acct_data()
        vid = str(d.get("pending_verification_id") or "")
        if not vid:
            self.send_code(phone)
            vid = str(self._acct_data().get("pending_verification_id") or "")
        headers = self._headers_account()
        r = httpx.post(ACCOUNT_BASE + "/v1/auth/verification/verify",
                       json={"verification_id": vid, "verification_code": code,
                             "client_id": CLIENT_ID},
                       headers=headers, timeout=25)
        try:
            v = r.json()
        except Exception:
            raise DriveError("guangya", f"验证码校验失败（HTTP {r.status_code}）")
        if v.get("error") or not v.get("verification_token"):
            raise DriveError("guangya", v.get("error_description") or v.get("error")
                             or "验证码错误")
        r = httpx.post(ACCOUNT_BASE + "/v1/auth/signin",
                       json={"verification_code": code,
                             "verification_token": v.get("verification_token"),
                             "username": phone_e164, "client_id": CLIENT_ID},
                       headers=headers, timeout=25)
        try:
            t = r.json()
        except Exception:
            raise DriveError("guangya", f"登录失败（HTTP {r.status_code}）")
        if t.get("error") or not t.get("access_token"):
            raise DriveError("guangya", t.get("error_description") or t.get("error")
                             or "登录失败")
        self._access = str(t.get("access_token") or "")
        self._refresh = str(t.get("refresh_token") or "")
        self._expire_at = time.time() + float(t.get("expires_in") or 0)
        self._account = str(t.get("sub") or phone_e164)
        self._phone = phone_e164
        self._save(pending_phone="", pending_verification_id="", phone=phone_e164)
        st = self.login_status()
        return {"ok": True, "account": st.get("account") or self._account}

    def _refresh_token(self) -> bool:
        if not self._refresh:
            return False
        try:
            r = httpx.post(ACCOUNT_BASE + "/v1/auth/token",
                           json={"client_id": CLIENT_ID,
                                 "grant_type": "refresh_token",
                                 "refresh_token": self._refresh},
                           headers=self._headers_account(), timeout=25)
            d = r.json()
            if not d.get("access_token"):
                return False
            self._access = str(d.get("access_token") or "")
            if d.get("refresh_token"):
                self._refresh = str(d.get("refresh_token"))
            self._expire_at = time.time() + float(d.get("expires_in") or 0)
            self._save()
            return True
        except Exception:
            return False

    def login_status(self) -> dict:
        if not self._access:
            return {"ok": False, "account": None, "phone": self._phone}
        try:
            r = httpx.get(ACCOUNT_BASE + "/v1/user/me",
                          headers={"Authorization": "Bearer " + self._access},
                          timeout=20)
            if r.status_code == 200:
                d = r.json() or {}
                sub = d.get("sub") or ""
                name = str(d.get("name") or d.get("nickname")
                           or d.get("nickName") or "").strip()
                if sub:
                    self._account = str(sub)
                if name and name != self._nickname:
                    self._nickname = name
                    self._save()
                if sub:
                    vip = None
                    try:
                        assets = self._assets_info()
                        sv = int(assets.get("svipStatus") or 0)
                        vi = int(assets.get("vipStatus") or 0)
                        label = "VIP" if (vi == 2 or sv == 2) else "非会员"
                        vip = {"label": label,
                               "expire": self._fmt_expire(assets.get("vipExpireTime"))}
                    except Exception:
                        vip = None
                    return {"ok": True, "account": self._nickname or self._account,
                            "phone": self._phone, "vip": vip}
            if r.status_code in (401, 403) and self._refresh_token():
                return self.login_status()
            return {"ok": False, "account": None, "phone": self._phone}
        except Exception as e:
            return {"ok": False, "account": None, "phone": self._phone, "error": str(e)}

    def ensure_auth(self) -> None:
        if not self._access:
            raise AuthExpired("guangya", "光鸭未登录，请用手机号验证码登录")
        if self._expire_at and time.time() > self._expire_at - 60:
            self._refresh_token()

    def logout(self) -> None:
        self._close_oss_http()
        self._access = self._refresh = ""
        self._account = ""
        self._nickname = ""
        self._expire_at = 0
        config.del_drive(self.account_id or "guangya")
        config.save()

    def _close_oss_http(self) -> None:
        c = getattr(self, "_oss_client", None)
        if c is not None:
            try:
                c.close()
            except Exception:
                pass
            self._oss_client = None

    # ---------- API ----------
    def _post_api(self, path: str, body: dict | None = None,
                  pace: float = 0.0) -> dict:
        self.ensure_auth()
        aid = str(self.account_id or self.key)
        auth_tries = 0
        rate_tries = 0
        while True:
            _rate_acquire(aid, pace)
            r = None
            for _net in range(3):
                try:
                    r = httpx.post(API_BASE + path, json=body or {},
                                   headers=self._headers_api(), timeout=60)
                    break
                except httpx.HTTPError as e:
                    # 网络抖动不该直接让「已传完的文件」失败，重试几次
                    if _net >= 2:
                        raise DriveError("guangya", f"连接失败：{e}")
                    time.sleep(0.8 * (_net + 1))
            if r is None:
                raise DriveError("guangya", "连接失败：未拿到响应")
            if r.status_code in (401, 403) and auth_tries == 0 and self._refresh_token():
                auth_tries += 1
                continue
            if r.status_code in (401, 403):
                raise AuthExpired("guangya", "光鸭登录态已失效，请重新登录")
            parsed = False
            try:
                d = r.json() or {}
                parsed = True
            except Exception:
                d = {}
            if r.status_code == 429 or (parsed and _is_rate_limit_payload(d)):
                if rate_tries < _RATE_MAX_RETRIES:
                    delay = _rate_delay(rate_tries, r)
                    _rate_set_cooldown(aid, delay)
                    _log.warning("光鸭限流 path=%s attempt=%s wait=%.1fs msg=%s",
                                 path, rate_tries + 1, delay,
                                 d.get("msg") or d.get("message") or r.status_code)
                    rate_tries += 1
                    continue
                msg = d.get("msg") or d.get("message")
                if r.status_code == 429:
                    raise DriveError("guangya", msg or "操作过于频繁，请稍后重试", 429)
                return d
            if r.status_code >= 400:
                raise DriveError("guangya", f"接口失败（HTTP {r.status_code}）"
                                 f"{r.text[:120]}")
            if not parsed:
                raise DriveError("guangya", "接口返回非 JSON")
            return d

    def _wait_task(self, task_id: str, timeout: float = 60.0) -> None:
        if not task_id:
            return
        end = time.time() + timeout
        while time.time() < end:
            d = self._post_api("/nd.bizuserres.s/v1/get_task_status",
                               {"taskId": task_id})
            if not _is_ok_msg(d.get("msg")):
                raise DriveError("guangya", d.get("msg") or "任务失败")
            status = int((d.get("data") or {}).get("status") or 0)
            if status == 2:
                return
            if status in (-1, 3):
                raise DriveError("guangya", f"任务失败（status={status}）")
            time.sleep(0.3)
        raise DriveError("guangya", "任务超时")

    # ---------- 读 ----------
    def list_dir(self, folder_id: str) -> list:
        parent = _root_id(folder_id)
        page = 0
        page_size = 100
        out = []
        while page < 10000:
            d = self._post_api("/userres/v1/file/get_file_list", {
                "parentId": parent,
                "page": page,
                "pageSize": page_size,
                "orderBy": 3,
                "sortType": 1,
            }, pace=_LIST_MIN_INTERVAL)
            msg = d.get("msg")
            if not _is_ok_msg(msg) and str(d.get("code") or 0) != 0:
                raise DriveError("guangya", msg or "读取目录失败")
            data = d.get("data") or {}
            rows = data.get("list") or []
            for x in rows:
                res_type = int(x.get("resType") or 0)
                out.append({
                    "id": str(x.get("fileId") or ""),
                    "name": str(x.get("fileName") or ""),
                    "size": int(x.get("fileSize") or 0),
                    "is_dir": res_type == 2,
                    "mtime": int(x.get("utime") or x.get("ctime") or 0),
                    "parent_id": str(x.get("parentId") or parent),
                })
            total = int(data.get("total") or 0)
            if len(rows) < page_size:
                break
            if total and len(out) >= total:
                break
            page += 1
        return out

    def _file_detail(self, file_id: str) -> dict:
        fid = str(file_id or "")
        if not fid:
            return {}
        if fid in self._file_cache:
            return self._file_cache[fid]
        try:
            d = self._post_api("/userres/v1/file/get_file_detail", {"fileId": fid})
            fi = (d.get("data") or {}).get("fileInfo") or {}
        except Exception:
            return {}
        if fi:
            if len(self._file_cache) >= 2000:
                self._file_cache.clear()
            self._file_cache[fid] = fi
        return fi

    def _parents_of(self, file_id: str):
        fi = self._file_detail(file_id)
        full = str(fi.get("fullParentIds") or "")
        ids = [x for x in full.split("/") if x]
        parents = []
        for cid in ids:
            m = self._file_detail(cid)
            parents.append({"id": cid, "name": str(m.get("fileName") or "")})
        return parents

    def search(self, keyword: str, folder_id: str = "0",
               page: int = 1, limit: int = 100,
               scope: str = "current", cursor: str = "") -> dict:
        kw = (keyword or "").strip()
        page = max(1, int(page or 1))
        limit = min(100, max(1, int(limit or 100)))
        if not kw:
            return {"items": [], "total": 0, "page": page,
                    "has_more": False, "next_cursor": ""}
        # 光鸭搜索接口会递归子目录；全盘传根目录（空串），当前传当前目录 id。
        parent_id = "0" if scope == "all" else folder_id
        d = self._post_api("/userres/v1/file/search_files", {
            "name": kw, "page": page - 1, "pageSize": limit, "fileTypes": [],
            "parentId": _root_id(parent_id),
        })
        msg = d.get("msg")
        if not _is_ok_msg(msg) and str(d.get("code") or 0) != 0:
            raise DriveError("guangya", msg or "搜索失败")
        data = d.get("data") or {}
        rows = data.get("list") or []
        total = int(data.get("total") or len(rows))
        out = []
        for x in rows:
            fid = str(x.get("fileId") or "")
            if not fid:
                continue
            name = str(x.get("fileName") or "")
            # 搜索接口本身带 parentId / fullParentIds，直接拼父链；
            # 缺失时才退回逐条查详情。父目录详情有缓存，不会每条都请求。
            pid = str(x.get("parentId") or "")
            full = str(x.get("fullParentIds") or "")
            if full:
                parents = [
                    {"id": cid,
                     "name": str(self._file_detail(cid).get("fileName") or "")}
                    for cid in full.split("/") if cid
                ]
            else:
                parents = self._parents_of(fid)
            if not pid and parents:
                pid = str(parents[-1].get("id") or "")
            rel = "/" + "/".join([p["name"] for p in parents] + [name])
            out.append({
                "id": fid,
                "name": name,
                "size": int(x.get("fileSize") or 0),
                "is_dir": int(x.get("resType") or 0) == 2,
                "mtime": int(x.get("utime") or x.get("ctime") or 0),
                "format": "",
                "parent_id": pid,
                "rel_path": rel,
                "parents": parents,
            })
        exclude = str(folder_id or "") if scope != "all" else ""
        out = [x for x in out if str(x.get("id")) != exclude]
        return {"items": out, "total": total, "page": page,
                "has_more": len(rows) >= limit, "next_cursor": ""}

    def get_download_url(self, file_id: str) -> str:
        d = self._post_api("/nd.bizuserres.s/v1/get_res_download_url",
                           {"fileId": str(file_id)})
        data = d.get("data") or {}
        url = str(data.get("signedURL") or data.get("downloadUrl") or "").strip()
        if not url:
            raise DriveError("guangya", d.get("msg") or "未取得下载直链")
        return url

    def _assets_info(self) -> dict:
        now = time.time()
        if self._assets_cache is not None and now - self._assets_ts < 30:
            return self._assets_cache
        d = self._post_api("/nd.bizassets.s/v1/get_assets", None)
        data = d.get("data") or {}
        self._assets_cache = data
        self._assets_ts = now
        return data

    def quota(self) -> dict:
        try:
            data = self._assets_info()
            total = int(data.get("totalSpaceSize") or 0)
            used = int(data.get("usedSpaceSize") or 0)
            return {"used": used or None, "total": total or None}
        except Exception:
            return {"used": None, "total": None}

    def exists(self, parent_id: str, name: str):
        try:
            for x in self.list_dir(parent_id):
                if x.get("name") == name:
                    return x
        except Exception:
            return None
        return None

    # ---------- 写 ----------
    def mkdir(self, parent_id: str, name: str) -> str:
        d = self._post_api("/nd.bizuserres.s/v1/file/create_dir",
                           {"parentId": _root_id(parent_id), "dirName": name})
        if not _is_ok_msg(d.get("msg")):
            raise DriveError("guangya", d.get("msg") or "新建文件夹失败")
        return str((d.get("data") or {}).get("fileId") or "")

    def delete(self, ids: list, parent_id: str = "0") -> None:
        if not ids:
            return
        d = self._post_api("/nd.bizuserres.s/v1/file/delete_file",
                           {"fileIds": [str(x) for x in ids]})
        if not _is_ok_msg(d.get("msg")):
            raise DriveError("guangya", d.get("msg") or "删除失败")
        self._wait_task(str((d.get("data") or {}).get("taskId") or ""))

    def move(self, ids: list, target_id: str) -> None:
        if not ids:
            return
        d = self._post_api("/nd.bizuserres.s/v1/file/move_file",
                           {"fileIds": [str(x) for x in ids],
                            "parentId": _root_id(target_id)})
        if not _is_ok_msg(d.get("msg")):
            raise DriveError("guangya", d.get("msg") or "移动失败")
        self._wait_task(str((d.get("data") or {}).get("taskId") or ""))

    def copy(self, ids: list, target_id: str) -> None:
        if not ids:
            return
        d = self._post_api("/nd.bizuserres.s/v1/file/copy_file",
                           {"fileIds": [str(x) for x in ids],
                            "parentId": _root_id(target_id)})
        if not _is_ok_msg(d.get("msg")):
            raise DriveError("guangya", d.get("msg") or "复制失败")
        self._wait_task(str((d.get("data") or {}).get("taskId") or ""))

    def rename(self, file_id: str, new_name: str) -> None:
        d = self._post_api("/nd.bizuserres.s/v1/file/rename",
                           {"fileId": str(file_id), "newName": new_name})
        if not _is_ok_msg(d.get("msg")):
            raise DriveError("guangya", d.get("msg") or "重命名失败")

    # ---------- 我的分享 ----------
    def list_my_shares(self, page: int = 1, page_size: int = 50) -> dict:
        self.ensure_auth()
        p = max(1, int(page or 1))
        n = min(100, max(1, int(page_size or 50)))
        d = self._post_api("/userres/v1/get_share_list", {
            "page": p - 1, "pageSize": n, "orderType": 1, "sortType": 1,
        })
        if not _is_ok_msg(d.get("msg")) and int(d.get("code") or 0) != 0:
            raise DriveError("guangya", d.get("msg") or "读取分享列表失败")
        data = d.get("data") or {}
        rows = data.get("list") or []
        items = []
        for x in rows:
            left = int(x.get("leftTime") if x.get("leftTime") is not None else -1)
            st = int(x.get("shareStatus") or 0)
            if st == 2:
                expire = "已过期"
            elif left < 0:
                expire = "永久"
            elif left >= 86400:
                expire = f"{left // 86400}天"
            else:
                expire = f"{max(1, left // 3600)}小时"
            items.append({
                "id": str(x.get("id") or ""),
                "name": str(x.get("title") or ""),
                "url": str(x.get("shareUrl") or ""),
                "access_code": str(x.get("code") or ""),
                "expire_desc": expire,
                "created_at": int(x.get("createTime") or 0),
                "state": {1: "正常", 2: "已过期", 3: "已删除",
                          4: "已封禁"}.get(st, "未知"),
            })
        total = int(data.get("total") or len(items))
        return {"items": items, "total": total, "page": p, "page_size": n,
                "has_more": len(rows) >= n}

    def create_share(self, file_id: str, name: str = "", expire_days: int = 0,
                     access_mode: str = "none", access_code: str = "",
                     guest_fill: bool = False, free_extract: bool = True,
                     paid: bool = False, pay_amount: float = 0,
                     resource_desc: str = "",
                     auto_fill_code: bool = False) -> dict:
        self.ensure_auth()
        ids = [x for x in str(file_id).split(",") if x.strip()]
        if not ids:
            raise DriveError("guangya", "未选择要分享的文件")
        days = int(expire_days or 0)
        secs = days * 86400 if days > 0 else 0
        stype = 0
        code = ""
        if access_mode == "random":
            stype = 1
        elif access_mode == "custom":
            pwd = (access_code or "").strip()
            if len(pwd) != 4:
                raise DriveError("guangya", "光鸭自定义提取码需为 4 位")
            stype = 2
            code = pwd
        d = self._post_api("/userres/v1/share_file", {
            "fileIds": ids,
            "title": (name or "")[:100],
            "validateDuration": secs,
            "shareType": stype,
            "code": code,
            "autoFillCode": bool(auto_fill_code) if stype == 1 else False,
            "downloadType": 1,
            "maxRestoreCount": 0,
        })
        rc = int(d.get("code") or 0)
        if not _is_ok_msg(d.get("msg")) or rc != 0:
            raise DriveError("guangya", d.get("msg") or "创建分享失败", rc)
        data = d.get("data") or {}
        url = str(data.get("shareUrl") or "")
        if not url:
            raise DriveError("guangya", "分享已创建但未返回链接")
        share_id = str(data.get("shareId") or "")
        pwd = code
        if stype == 1:
            try:
                for it in (self.list_my_shares(1, 30).get("items") or []):
                    if it.get("url") == url:
                        pwd = str(it.get("access_code") or "")
                        break
            except Exception:
                pass
        return {
            "id": share_id,
            "share_code": share_id,
            "url": url,
            "access_code": pwd,
            "expire_desc": "永久" if days <= 0 else f"{days}天",
        }

    def get_share_template(self) -> dict:
        self.ensure_auth()
        d = self._post_api("/misc/v1/get_share_template", {})
        if not _is_ok_msg(d.get("msg")) and int(d.get("code") or 0) != 0:
            raise DriveError("guangya", d.get("msg") or "读取分享模板失败")
        tpl = str((d.get("data") or {}).get("shareTemplate") or "")
        return {"template": tpl or SHARE_TEMPLATE_DEFAULT,
                "default": SHARE_TEMPLATE_DEFAULT}

    def set_share_template(self, template: str) -> dict:
        self.ensure_auth()
        tpl = str(template or "").strip()
        if not tpl:
            raise DriveError("guangya", "模板内容不能为空")
        if len(tpl) > 256:
            raise DriveError("guangya", "模板内容超长，最多 256 个字符")
        if "{{link}}" not in tpl:
            raise DriveError("guangya", "模板需包含链接变量")
        d = self._post_api("/misc/v1/set_share_template", {"shareTemplate": tpl})
        if not _is_ok_msg(d.get("msg")) and int(d.get("code") or 0) != 0:
            raise DriveError("guangya", d.get("msg") or "保存模板失败")
        return {"ok": True, "template": tpl}

    def cancel_shares(self, ids: list, action: str = "delete") -> dict:
        self.ensure_auth()
        vals = [str(x) for x in (ids or []) if str(x).strip()]
        if not vals:
            raise DriveError("guangya", "请选择要取消的分享")
        d = self._post_api("/userres/v1/delete_share", {"ids": vals})
        if not _is_ok_msg(d.get("msg")):
            raise DriveError("guangya", d.get("msg") or "取消分享失败")
        return {"count": len(vals)}

    # ---------- 回收站 ----------
    def list_trash(self, page: int = 1, page_size: int = 50) -> dict:
        self.ensure_auth()
        p = max(1, int(page or 1))
        n = min(100, max(1, int(page_size or 50)))
        d = self._post_api("/userres/v1/file/get_file_list", {
            "parentId": "", "page": p - 1, "pageSize": n,
            "dirType": 4, "orderBy": 12, "sortType": 1,
        })
        if not _is_ok_msg(d.get("msg")) and int(d.get("code") or 0) != 0:
            raise DriveError("guangya", d.get("msg") or "读取回收站失败")
        data = d.get("data") or {}
        items = [{
            "id": str(x.get("fileId") or ""),
            "name": str(x.get("fileName") or ""),
            "is_dir": int(x.get("resType") or 0) == 2,
            "size": int(x.get("fileSize") or 0),
            "deleted_at": int(x.get("utime") or 0),
        } for x in (data.get("list") or [])]
        total = int(data.get("total") or len(items))
        return {"items": items, "total": total, "page": p, "page_size": n,
                "has_more": len(items) >= n, "can_restore": True,
                "can_purge": True}

    def restore_trash(self, ids: list) -> dict:
        self.ensure_auth()
        vals = [str(x) for x in (ids or []) if str(x).strip()]
        if not vals:
            return {"count": 0}
        d = self._post_api("/userres/v1/file/recycle_file", {"fileIds": vals})
        if not _is_ok_msg(d.get("msg")):
            raise DriveError("guangya", d.get("msg") or "还原失败")
        self._wait_task(str((d.get("data") or {}).get("taskId") or ""))
        return {"count": len(vals)}

    def purge_trash(self, ids: list) -> dict:
        self.ensure_auth()
        vals = [str(x) for x in (ids or []) if str(x).strip()]
        if not vals:
            return {"count": 0}
        d = self._post_api("/userres/v1/file/delete_file", {"fileIds": vals})
        if not _is_ok_msg(d.get("msg")):
            raise DriveError("guangya", d.get("msg") or "彻底删除失败")
        self._wait_task(str((d.get("data") or {}).get("taskId") or ""))
        return {"count": len(vals)}

    def empty_trash(self) -> dict:
        self.ensure_auth()
        d = self._post_api("/userres/v1/file/clear_recycle_bin", {})
        if not _is_ok_msg(d.get("msg")):
            raise DriveError("guangya", d.get("msg") or "清空回收站失败")
        self._wait_task(str((d.get("data") or {}).get("taskId") or ""))
        return {"ok": True}

    # ---------- 分享链接解析 / 浏览 / 转存 ----------
    def resolve_share(self, url: str, code: str = "") -> dict:
        self.ensure_auth()
        m = re.search(r"/s/([^/?#]+)", str(url or ""))
        if not m:
            raise DriveError("guangya", "无法识别的光鸭分享链接")
        share_id = m.group(1)
        pwd = (code or "").strip()
        d = self._post_api("/userres/v1/get_share_access_token",
                           {"shareId": share_id, "code": pwd})
        rc = int(d.get("code") or 0)
        if rc in (200, 201, 202):
            raise DriveError("guangya", d.get("msg") or "分享已失效", rc)
        if rc in (203, 209):
            raise DriveError("guangya", d.get("msg") or "提取码错误", rc)
        if not _is_ok_msg(d.get("msg")) and rc != 0:
            raise DriveError("guangya", d.get("msg") or "解析分享失败", rc)
        access = str((d.get("data") or {}).get("accessToken") or "")
        if not access:
            raise DriveError("guangya", "解析分享失败：未取得访问凭证")
        title = ""
        user_id = ""
        total_num = 0
        total_size = 0
        left = None
        try:
            s = self._post_api("/userres/v1/get_share_summary",
                               {"shareId": share_id, "needFileNum": False})
            sd = s.get("data") or {}
            title = str(sd.get("title") or "")
            user_id = str(sd.get("userId") or "")
            total_num = int(sd.get("totalFileNum") or 0)
            total_size = int(sd.get("totalFileSize") or 0)
            left = sd.get("leftTime")
        except Exception:
            pass
        q = urllib.parse.urlparse(str(url or "")).query
        share_code = (urllib.parse.parse_qs(q).get("shareCode") or [""])[0]
        return {
            "drive": "guangya",
            "share_id": share_id,
            "access_token": access,
            "share_code": share_code,
            "code": pwd,
            "title": title,
            "user_id": user_id,
            "total_file_num": total_num,
            "total_file_size": total_size,
            "left_time": left,
            "share_url": url,
        }

    def list_share(self, share_ctx: dict, folder_id: str = "0") -> dict:
        self.ensure_auth()
        access = str(share_ctx.get("access_token") or "")
        if not access:
            raise DriveError("guangya", "分享上下文已失效，请重新解析链接")
        parent = str(folder_id or "0")
        parent = "" if parent in ("0", "") else parent
        out = []
        cursor = 0
        seen = set()
        while True:
            body = {"accessToken": access, "cursor": cursor,
                    "pageSize": 100, "orderBy": 0, "sortType": 0}
            if parent:
                body["parentId"] = parent
            d = self._post_api("/userres/v1/get_share_page_files_list", body)
            rc = int(d.get("code") or 0)
            if rc in (200, 201, 202):
                raise DriveError("guangya", d.get("msg") or "分享已失效", rc)
            if not _is_ok_msg(d.get("msg")) and rc != 0:
                raise DriveError("guangya", d.get("msg") or "读取分享目录失败", rc)
            data = d.get("data") or {}
            rows = data.get("list") or []
            for x in rows:
                out.append({
                    "id": str(x.get("fileId") or ""),
                    "name": str(x.get("fileName") or ""),
                    "size": int(x.get("fileSize") or 0),
                    "is_dir": int(x.get("resType") or 0) == 2,
                    "mtime": int(x.get("utime") or x.get("ctime") or 0),
                    "share_fid_token": "",
                })
            total = int(data.get("total") or 0)
            if not rows:
                break
            if total and len(out) >= total:
                break
            nxt = data.get("cursor")
            if nxt in (None, "", cursor) or nxt in seen:
                break
            seen.add(nxt)
            cursor = nxt
            if len(rows) < 100 or len(seen) > 1000:
                break
        return {"folder_id": folder_id or "0", "items": out,
                "title": str(share_ctx.get("title") or "")}

    def save_share(self, share_ctx: dict, ids: list, target_id: str = "0") -> dict:
        self.ensure_auth()
        access = str(share_ctx.get("access_token") or "")
        if not access:
            raise DriveError("guangya", "分享上下文已失效，请重新解析链接")
        file_ids = []
        for it in (ids or []):
            f = (it.get("fid") or it.get("id")) if isinstance(it, dict) else it
            if f:
                file_ids.append(str(f))
        if not file_ids:
            raise DriveError("guangya", "没有可转存的分享内容")
        target = "" if str(target_id) in ("0", "") else str(target_id)
        d = self._post_api("/userres/v1/restore_share", {
            "accessToken": access,
            "fileIds": file_ids,
            "parentId": target,
            "shareCode": str(share_ctx.get("share_code") or ""),
        })
        rc = int(d.get("code") or 0)
        if rc == 204:
            raise DriveError("guangya", "不能转存当前账号自己创建的分享", rc)
        if not _is_ok_msg(d.get("msg")) and rc != 0:
            raise DriveError("guangya", d.get("msg") or "转存失败", rc)
        data = d.get("data") or {}
        task_id = str(data.get("taskId") or "")
        if task_id:
            self._wait_task(task_id)
        return {"ok": True, "saved": len(file_ids), "target_id": target_id or "0"}

    # ---------- 上传 ----------
    def _upload_token(self, parent_id: str, name: str, size: int,
                      md5: str) -> dict:
        res = {"fileSize": size}
        if md5:
            res["md5"] = md5
        d = self._post_api("/nd.bizuserres.s/v1/get_res_center_token", {
            "capacity": 2, "name": name,
            "parentId": _root_id(parent_id), "res": res,
        })
        code = int(d.get("code") or 0)
        msg = str(d.get("msg") or "")
        data = d.get("data") or {}
        if not _is_ok_msg(msg) and code != 156 and not _is_done_msg(msg):
            raise DriveError("guangya", msg or "获取上传令牌失败")
        if not data.get("taskId"):
            raise DriveError("guangya", "上传令牌缺少 taskId")
        done = code == 156 or _is_done_msg(msg)
        creds = data.get("creds") or {}
        token = {
            "task_id": str(data.get("taskId") or ""),
            "done": done,
            "object": str(data.get("objectPath") or ""),
            "bucket": str(data.get("bucketName") or ""),
            "endpoint": str(data.get("endPoint") or data.get("fullEndPoint") or ""),
            "full_endpoint": str(data.get("fullEndPoint") or ""),
            "access": str(data.get("accessKeyID") or creds.get("accessKeyID") or ""),
            "secret": str(data.get("secretAccessKey") or creds.get("secretAccessKey") or ""),
            "session": str(data.get("sessionToken") or creds.get("sessionToken") or ""),
            "callback_var": str(data.get("callbackVar") or ""),
        }
        return token

    @staticmethod
    def _oss_base(bucket: str, endpoint: str, full: str = "") -> str:
        ep = (full or endpoint or "").strip()
        if not ep:
            return ""
        if not ep.startswith("http"):
            ep = "https://" + ep
        u = urllib.parse.urlparse(ep)
        host = u.hostname or ""
        if bucket and host.startswith(bucket + "."):
            host = host[len(bucket) + 1:]
        if not host:
            return ""
        host = f"{bucket}.{host}" if bucket else host
        return f"https://{host}"

    @staticmethod
    def _oss_sign(method: str, key: str, query: dict, bucket: str,
                  headers: dict, access: str, secret: str) -> str:
        sub = {"uploads", "uploadId", "partNumber", "sequential"}
        q = "&".join(
            f"{urllib.parse.quote(k)}={urllib.parse.quote(str(query[k]))}"
            for k in sorted(query or {}) if k in sub)
        lower = {k.lower(): v for k, v in (headers or {}).items()}
        oss_headers = "\n".join(
            f"{k}:{str(lower[k]).strip()}"
            for k in sorted(lower) if k.startswith("x-oss-"))
        sts = (f"{method}\n{lower.get('content-md5', '')}\n"
               f"{lower.get('content-type', '')}\n{lower.get('date', '')}\n")
        if oss_headers:
            sts += oss_headers + "\n"
        sts += f"/{bucket}/{key}" + (f"?{q}" if q else "")
        sig = base64.b64encode(
            hmac.new(secret.encode(), sts.encode(), hashlib.sha1).digest()).decode()
        return f"OSS {access}:{sig}"

    def _oss_request(self, token: dict, method: str, key: str,
                     query: dict | None = None, headers: dict | None = None,
                     body: bytes | None = None, timeout: float = 300):
        base = self._oss_base(token["bucket"], token["endpoint"],
                              token["full_endpoint"])
        path = "/".join(urllib.parse.quote(x) for x in key.split("/"))
        url = base + "/" + path
        if query:
            url += "?" + urllib.parse.urlencode(query)
        headers = dict(headers or {})
        headers.setdefault("date", email.utils.formatdate(usegmt=True))
        if token.get("session"):
            headers["x-oss-security-token"] = token["session"]
        headers["authorization"] = self._oss_sign(
            method, key, query or {}, token["bucket"], headers,
            token["access"], token["secret"])
        return self._oss_http().request(method, url, headers=headers,
                                        content=body, timeout=timeout)

    def _oss_http(self) -> httpx.Client:
        """OSS 上传用的长连接客户端。

        原来每传一个分片就 httpx.request() 新建连接（TCP+TLS 握手），
        1MB 分片时实测只有 1.4~1.8MB/s；复用连接后同条件 13.4MB/s。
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

    @staticmethod
    def _xml_value(xml: str, tag: str) -> str:
        m = re.search(rf"<{tag}>([^<]*)</{tag}>", xml or "")
        return m.group(1) if m else ""

    def _existing_part_etag(self, token, upload_id, n) -> str:
        """顺序分片重试时，服务端可能已收到上一份；ListParts 拿回 ETag。"""
        try:
            r = self._oss_request(token, "GET", token["object"],
                                  query={"uploadId": upload_id})
            if r.status_code >= 300:
                return ""
            m = re.search(
                r"<Part>.*?<PartNumber>%d</PartNumber>.*?<ETag>(.*?)</ETag>.*?</Part>"
                % int(n), r.text or "", re.S)
            return m.group(1).strip() if m else ""
        except Exception:
            return ""

    def _wait_upload_file(self, task_id: str, timeout: float = 300.0) -> str:
        end = time.time() + timeout
        while time.time() < end:
            try:
                d = self._post_api(
                    "/nd.bizuserres.s/v1/file/get_info_by_task_id",
                    {"taskId": task_id})
            except DriveError as e:
                # 分片已经全部传完，只是查询任务结果时网络抖动：
                # 继续等到超时，不要把整个文件判失败（否则 6GB 要重传）
                if "连接失败" in str(e):
                    time.sleep(1.0)
                    continue
                raise
            data = d.get("data") or {}
            fid = str(data.get("fileId") or "")
            if fid:
                return fid
            code = int(d.get("code") or 0)
            if code not in (0, 145, 146, 147, 155, 163):
                if d.get("msg"):
                    raise DriveError("guangya", d.get("msg"))
            time.sleep(0.5)
        raise DriveError("guangya", "上传任务超时")

    def probe_instant_by_hash(self, parent_id: str, name: str, size: int,
                              md5: str = "", sha1: str = "", on_hit=None):
        """凭 MD5 申请秒传；命中返回文件 id，未命中返回 None。"""
        if not name or not md5:
            return None
        self.ensure_auth()
        try:
            token = self._upload_token(str(parent_id or ""), name, int(size),
                                       str(md5).lower())
        except Exception:
            return None
        if not token.get("done"):
            return None
        if on_hit:
            try:
                on_hit()
            except Exception:
                pass
        try:
            return self._wait_upload_file(token["task_id"]) or None
        except Exception:
            return None

    def instant_probe_hint(self) -> str:
        return "光鸭云盘秒传需要 MD5"

    def file_hash(self, file_id: str) -> dict:
        """光鸭文件详情同时带 md5 和 gcid（SHA1），两个都返回。

        之前只返回 gcid(sha1)，导致「光鸭 → 123/189/光鸭」被判成不能秒传，
        实际上光鸭详情里有 MD5，光鸭自己秒传也只认 MD5。
        """
        fi = self._file_detail(file_id) or {}
        out = {}
        md5 = str(fi.get("md5") or "").strip().lower()
        if len(md5) == 32 and all(c in "0123456789abcdef" for c in md5):
            out["md5"] = md5
        gcid = str(fi.get("gcid") or "").strip().lower()
        if len(gcid) == 40 and all(c in "0123456789abcdef" for c in gcid):
            out["sha1"] = gcid
        return out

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
            raise DriveError("guangya", f"文件不存在: {local_path}")
        total = path.stat().st_size
        filename = path.name
        parent = str(parent_id or "")

        def _check_cancel():
            if should_cancel and should_cancel():
                raise DriveError("guangya", "上传已取消")

        _check_cancel()
        if pre_md5 and len(pre_md5) == 32:
            md5 = pre_md5.lower()
        else:
            h = hashlib.md5()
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
            md5 = h.hexdigest().lower()

        token = self._upload_token(parent, filename, total, md5)
        if token["done"]:
            if not allow_instant:
                raise DriveError("guangya", "光鸭返回秒传，当前已禁用秒传")
            if on_stage:
                try:
                    on_stage("hit")
                except Exception:
                    pass
            if up_info is not None:
                up_info["instant"] = True
            if on_progress:
                on_progress(100.0)
            return self._wait_upload_file(token["task_id"])

        if not (token["bucket"] and token["object"] and token["access"]):
            raise DriveError("guangya", "上传令牌不完整")
        if on_stage:
            try:
                on_stage("miss")
            except Exception:
                pass

        if total == 0:
            r = self._oss_request(token, "PUT", token["object"], body=b"")
            if r.status_code >= 300:
                raise DriveError("guangya", f"OSS 上传失败（HTTP {r.status_code}）")
            return self._wait_upload_file(token["task_id"])

        part_size = _part_size(total)
        # 不带 sequential=1：光鸭 OSS 允许并发/乱序上传分片
        # （带 sequential=1 时并发分片会返回 409 PartNotSequential）。
        r = self._oss_request(token, "POST", token["object"],
                              query={"uploads": "1"})
        if r.status_code >= 300:
            raise DriveError("guangya", f"OSS 初始化分片失败（HTTP {r.status_code}）"
                             f"{r.text[:120]}")
        upload_id = self._xml_value(r.text, "UploadId")
        if not upload_id:
            raise DriveError("guangya", "OSS 未返回 UploadId")
        mp_state = {"type": "guangya", "bucket": token["bucket"],
                    "object": token["object"], "upload_id": upload_id,
                    "part_size": part_size, "parts": {}}
        parts = []
        loaded = 0
        done = {}
        total_parts = max(1, (total + part_size - 1) // part_size)

        class _NeedSequential(Exception):
            pass

        def _put_part(n: int, sequential: bool = False):
            _check_cancel()
            start = (n - 1) * part_size
            length = min(part_size, total - start)
            with open(path, "rb") as ff:
                ff.seek(start)
                buf = ff.read(length)
            if before_bytes:
                before_bytes(len(buf))
            _check_cancel()
            last = None
            for attempt in range(3):
                try:
                    t0 = time.time()
                    rr = self._oss_request(
                        token, "PUT", token["object"],
                        query={"partNumber": str(n), "uploadId": upload_id},
                        body=buf)
                    if rr.status_code >= 300:
                        body = rr.text or ""
                        if rr.status_code == 409 and (
                                "PartAlreadyExist" in body
                                or "PartNotSequential" in body):
                            if "PartNotSequential" in body and not sequential:
                                raise _NeedSequential()
                            etag = self._existing_part_etag(token, upload_id, n)
                            if etag:
                                return n, len(buf), etag, time.time() - t0
                        raise DriveError(
                            "guangya",
                            f"OSS 分片 {n} 失败（HTTP {rr.status_code}）"
                            f"{body[:80]}")
                    etag = rr.headers.get("etag") or (
                        '"' + hashlib.md5(buf).hexdigest().upper() + '"')
                    return n, len(buf), etag, time.time() - t0
                except _NeedSequential:
                    raise
                except Exception as e:
                    last = e
                    if attempt < 2:
                        time.sleep(0.3 * 2 ** attempt)
            raise last

        def _record(n, nbytes, etag, dur):
            nonlocal loaded
            done[n] = etag
            loaded += nbytes
            mp_state["parts"][str(n)] = True
            if on_part:
                on_part(nbytes, dur)
            if on_progress and total > 0:
                on_progress(round(100.0 * loaded / total, 2))

        def _run_parallel() -> bool:
            workers = min(_UPLOAD_WORKERS, total_parts)
            ex = ThreadPoolExecutor(max_workers=workers,
                                    thread_name_prefix="guangya-up")
            inflight = {}
            nxt = 1
            failed = None
            try:
                while len(done) < total_parts:
                    _check_cancel()
                    while nxt <= total_parts and len(inflight) < workers:
                        fut = ex.submit(_put_part, nxt, False)
                        inflight[fut] = nxt
                        nxt += 1
                    if not inflight:
                        break
                    finished, _ = wait(inflight,
                                       return_when=FIRST_COMPLETED)
                    for fut in finished:
                        inflight.pop(fut, None)
                        try:
                            _record(*fut.result())
                        except _NeedSequential:
                            failed = "sequential"
                            break
                        except Exception as e:
                            failed = ("cancel"
                                      if (should_cancel and should_cancel())
                                      else e)
                            break
                    if failed is not None:
                        break
            finally:
                for fut in list(inflight):
                    fut.cancel()
                ex.shutdown(wait=True)
            if failed == "cancel" or (
                    should_cancel and should_cancel()):
                raise DriveError("guangya", "上传已取消")
            return failed is None and len(done) >= total_parts

        if not _run_parallel():
            # 并发受限或分片重试耗尽：回退顺序补齐未完成的分片，
            # 已完成的分片不会重传。
            _log.warning("光鸭并发分片失败，回退顺序上传：%s", filename)
            _check_cancel()
            for n in range(1, total_parts + 1):
                if n in done:
                    continue
                _check_cancel()
                _record(*_put_part(n, True))

        parts = [{"part": n, "etag": done[n]} for n in sorted(done)]
        _check_cancel()
        xml = ('<?xml version="1.0" encoding="utf-8"?><CompleteMultipartUpload>'
               + "".join(
                   f"<Part><PartNumber>{x['part']}</PartNumber>"
                   f"<ETag>{x['etag']}</ETag></Part>"
                   for x in sorted(parts, key=lambda y: y["part"]))
               + "</CompleteMultipartUpload>")
        rr = self._oss_request(token, "POST", token["object"],
                               query={"uploadId": upload_id},
                               headers={"content-type": "text/xml"},
                               body=xml.encode())
        if rr.status_code >= 300:
            raise DriveError("guangya", f"OSS 合并分片失败（HTTP {rr.status_code}）"
                             f"{rr.text[:120]}")
        if on_progress:
            on_progress(100.0)
        return self._wait_upload_file(token["task_id"])
