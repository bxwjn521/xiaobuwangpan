"""123 网盘适配器（账号密码换 token）"""
import logging
import random
import threading
import time

import httpx

from .base import DriveAdapter, AuthExpired, DriveError, ResumeInvalid
from .. import config

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")

LOGIN_API = "https://login.123pan.com/api"
BIZ_API = "https://yun.123pan.com/b/api"
SEARCH_BASE = "https://api.123278.com"
ORIGIN = "https://yun.123pan.com"
REFERER = "https://yun.123pan.com/"
APP_ID = "adefghlmyijnopkqrstubcvwsz"
PLATFORM = "web"
APP_VERSION = "3"
SIGN_TABLE = "adefghlmyijnopkqrstubcvwsz"
RATE_RETRY_MAX = 3
RATE_RETRY_BASE = 1.0

_log = logging.getLogger("pan123")
_rate_status = {"until": 0.0, "attempt": 0, "path": ""}
_rate_status_lock = threading.Lock()


def rate_limit_status():
    """当前 123 限流等待状态（供任务进度弹窗显示）。"""
    with _rate_status_lock:
        st = dict(_rate_status)
    if st.get("until", 0) > time.time() - 2:
        return st
    return None


class Pan123Adapter(DriveAdapter):
    key = "pan123"
    display_name = "123 网盘"
    capabilities = {
        "copy": True, "move": True, "mkdir": True,
        # 123 的 /file/trash 返回 code:0 但实际不生效，标记为不支持
        "trash": True, "share": True, "rename": True,
    }

    def __init__(self, account_id: str | None = None):
        self._lock = threading.RLock()
        self._dir_cache = {}
        self.account_id = account_id or self.key
        self._on_account_bound()

    def _on_account_bound(self) -> None:
        d = self._acct_data()
        self._tok = d.get("token", "") or ""
        self._exp = float(d.get("expire_at", 0) or 0)
        self._creds = d

    # ---------- 内部 ----------
    def _headers(self) -> dict:
        h = {
            "Accept": "application/json, text/plain, */*",
            "Origin": ORIGIN,
            "Referer": REFERER,
            "User-Agent": UA,
            "platform": PLATFORM,
            "app-version": APP_VERSION,
        }
        if self._tok:
            h["authorization"] = f"Bearer {self._tok}"
        return h

    @staticmethod
    def _sign_path(path: str) -> tuple:
        """123 接口路径签名：返回 (参数名, 参数值)"""
        import random
        import zlib
        from datetime import datetime, timezone, timedelta

        random_text = str(int(round(random.random() * 10000000)))
        now_cst = datetime.now(timezone.utc) + timedelta(hours=8)
        timestamp = str(int(now_cst.timestamp()))
        now_text = now_cst.strftime("%Y%m%d%H%M")
        mapped = "".join(SIGN_TABLE[int(ch)] for ch in now_text if ch.isdigit())
        sign_seed = str(zlib.crc32(mapped.encode("utf-8")) & 0xFFFFFFFF)

        raw = "|".join([timestamp, random_text, str(path or ""),
                        PLATFORM, APP_VERSION, sign_seed])
        payload_sign = str(zlib.crc32(raw.encode("utf-8")) & 0xFFFFFFFF)
        return sign_seed, f"{timestamp}-{random_text}-{payload_sign}"

    def _save(self, token: str, expire_at: float, account: str = ""):
        with self._lock:
            self._tok = token
            self._exp = expire_at
            data = dict(self._creds)
            data.update({"token": token, "expire_at": expire_at})
            if account:
                data["account"] = account
            self._creds = data
            self._save_data(data)

    def _login(self) -> None:
        """用账号密码换 token"""
        passport = (self._creds.get("passport") or "").strip()
        password = self._creds.get("password") or ""
        if not passport or not password:
            raise AuthExpired("pan123", "未配置账号密码，请先在设置中填写")

        if "@" in passport:
            payload = {"mail": passport, "password": password, "type": 2}
        else:
            payload = {"passport": passport, "password": password, "remember": True}

        try:
            with httpx.Client(timeout=25) as c:
                r = c.post(f"{LOGIN_API}/user/sign_in", json=payload, headers={
                    "User-Agent": UA,
                    "Origin": "https://www.123pan.com",
                    "Referer": "https://www.123pan.com/",
                    "Content-Type": "application/json",
                })
        except httpx.HTTPError as e:
            raise DriveError("pan123", f"登录请求失败: {e}")

        try:
            d = r.json()
        except Exception:
            raise DriveError("pan123", f"登录返回非 JSON (HTTP {r.status_code})")

        if d.get("code") not in (0, 200):
            msg = d.get("message") or d.get("msg") or "登录失败"
            raise AuthExpired("pan123", msg)

        data = d.get("data") or {}
        token = (data.get("token") or data.get("Token")
                 or data.get("accessToken") or data.get("access_token") or "")
        if not token:
            raise AuthExpired("pan123", "登录成功但未取得 token")

        # expire 可能是：ISO 时间字符串 / 绝对秒 / 绝对毫秒 / 相对秒数
        raw = data.get("expire") or data.get("Expire") or data.get("expires_in")
        expire_at = self._parse_expire(raw)
        self._save(token, expire_at, account=passport)

    @staticmethod
    def _parse_expire(raw) -> float:
        if raw is None or raw == "":
            return time.time() + 86400
        # 1) ISO 8601 字符串，如 "2027-02-03T16:28:53+08:00"
        if isinstance(raw, str) and not raw.isdigit():
            s = raw.strip().replace("Z", "+00:00")
            try:
                from datetime import datetime
                return datetime.fromisoformat(s).timestamp()
            except Exception:
                return time.time() + 86400
        # 2) 数字
        try:
            n = float(raw)
        except (TypeError, ValueError):
            return time.time() + 86400
        if n > 1e12:      # 毫秒时间戳
            return n / 1000.0
        if n > 1e9:       # 秒时间戳
            return n
        return time.time() + n    # 相对秒数

    def ensure_auth(self) -> None:
        if not self._creds.get("passport"):
            raise AuthExpired("pan123", "未配置 123 网盘账号")
        # 提前 5 分钟续期（提前 1 小时会在最后 1 小时里每个请求都重登）
        if self._tok and self._exp and time.time() < self._exp - 300:
            return
        self._login()

    @staticmethod
    def _retry_after_seconds(value) -> float | None:
        if not value:
            return None
        try:
            return max(0.0, float(value))
        except Exception:
            pass
        try:
            from datetime import datetime, timezone
            from email.utils import parsedate_to_datetime
            dt = parsedate_to_datetime(str(value))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return max(0.0, (dt - datetime.now(timezone.utc)).total_seconds())
        except Exception:
            return None

    @classmethod
    def _rate_limit_wait(cls, attempt: int, r=None) -> float:
        wait = None
        if r is not None:
            try:
                wait = cls._retry_after_seconds(r.headers.get("retry-after"))
            except Exception:
                wait = None
        if wait is None:
            wait = RATE_RETRY_BASE * (2 ** attempt) + random.uniform(0, 0.5)
        return min(max(wait, 0.2), 60.0)

    def _request(self, method: str, path: str, params: dict | None = None,
                 body: dict | None = None, retry: bool = True,
                 headers: dict | None = None, rate_retry: int = 0,
                 base: str | None = None) -> dict:
        self.ensure_auth()
        url = f"{base or BIZ_API}{path}"
        attempt = max(0, int(rate_retry or 0))
        while True:
            # 路径签名：每次重试都重新生成，避免时间戳过期
            q = dict(params or {})
            try:
                name, val = self._sign_path(path)
                q[name] = val
            except Exception:
                pass
            try:
                with httpx.Client(timeout=30, follow_redirects=True) as c:
                    hd = self._headers()
                    if headers:
                        hd.update(headers)
                    if method == "GET":
                        r = c.get(url, params=q or {}, headers=hd)
                    else:
                        r = c.post(url, params=q or {}, json=body or {}, headers=hd)
            except httpx.HTTPError as e:
                raise DriveError("pan123", f"网络错误: {e}")

            if r.status_code == 429:
                if attempt < RATE_RETRY_MAX:
                    wait = self._rate_limit_wait(attempt, r)
                    with _rate_status_lock:
                        _rate_status.update({
                            "until": time.time() + wait,
                            "attempt": attempt + 1,
                            "path": path,
                        })
                    _log.warning("123 限流 task path=%s attempt=%s wait=%.1fs",
                                 path, attempt + 1, wait)
                    time.sleep(wait)
                    attempt += 1
                    continue
                raise DriveError("pan123", "请求过于频繁，请稍后重试", code=429)

            try:
                d = r.json()
            except Exception:
                raise DriveError("pan123", f"返回非 JSON (HTTP {r.status_code})")

            code = d.get("code")
            if code in (0, 200):
                return d.get("data") or {}

            msg = d.get("message") or d.get("msg") or f"code={code}"
            _low = str(msg).lower()
            if (code in (401, 5113) or "token" in _low
                    or "session_expired" in _low or "登录" in str(msg)
                    or "auth" in _low):
                if retry:                   # token 失效/会话过期 → 重登一次
                    self._login()
                    return self._request(method, path, params, body,
                                         retry=False, headers=headers,
                                         rate_retry=attempt, base=base)
                raise AuthExpired("pan123", f"登录态失效: {msg}")
            if code == 429 or "频繁" in str(msg) or "限流" in str(msg) or "稍后" in str(msg):
                if attempt < RATE_RETRY_MAX:
                    wait = self._rate_limit_wait(attempt, r)
                    with _rate_status_lock:
                        _rate_status.update({
                            "until": time.time() + wait,
                            "attempt": attempt + 1,
                            "path": path,
                        })
                    _log.warning("123 限流 code=%s msg=%s attempt=%s wait=%.1fs",
                                 code, msg, attempt + 1, wait)
                    time.sleep(wait)
                    attempt += 1
                    continue
                raise DriveError("pan123", msg or "请求过于频繁，请稍后重试", code=code or 429)
            raise DriveError("pan123", msg, code=code)

    # ---------- 认证 ----------
    def login_status(self) -> dict:
        if not self._creds.get("passport"):
            return {"ok": False, "account": None, "reason": "未配置账号"}
        try:
            d = self._request("GET", "/user/info")
            nick = d.get("Nickname") or d.get("nickname") or self._creds.get("account")
            try:
                lvl = int(d.get("VipLevel") or 0)
            except Exception:
                lvl = 0
            is_vip = bool(d.get("Vip")) or lvl >= 1
            label = "SVIP" if lvl >= 2 else ("VIP" if is_vip else "非会员")
            return {"ok": True, "account": nick,
                    "vip": {"label": label, "expire": str(d.get("VipExpire") or "")}}
        except AuthExpired as e:
            return {"ok": False, "account": None, "reason": e.message}
        except Exception as e:
            return {"ok": False, "account": None, "reason": str(e)}

    def set_credentials(self, passport: str, password: str) -> dict:
        with self._lock:
            self._creds = {"passport": passport.strip(), "password": password,
                           "token": "", "expire_at": 0}
            self._save_data(self._creds)
            self._tok, self._exp = "", 0
        self._login()
        return self.login_status()

    def logout(self) -> None:
        with self._lock:
            self._creds = {}
            self._tok, self._exp = "", 0
        config.del_drive(self.account_id or "pan123")

    # ---------- 读 ----------
    def list_dir(self, folder_id: str) -> list:
        fid = int(folder_id or 0)
        out, page = [], 1
        while True:
            d = self._request("GET", "/file/list/new", params={
                "driveId": 0, "limit": 100, "next": 0, "orderBy": "file_name",
                "orderDirection": "asc", "parentFileId": fid,
                "parentFileIdPath": "", "trashed": "false", "SearchData": "",
                "Page": page, "OnlyLookAbnormalFile": 0, "event": "homeListPc",
            })
            if d.get("Expired") is True or d.get("expired") is True:
                raise DriveError("pan123", "分享已失效或已取消")
            lst = d.get("InfoList") or d.get("infoList") or []
            for x in lst:
                out.append({
                    "id": str(x.get("FileId") or x.get("fileId")),
                    "name": x.get("FileName") or x.get("fileName") or "",
                    "size": int(x.get("Size") or 0),
                    "is_dir": int(x.get("Type") or 0) == 1,
                    "mtime": self._to_ms(x.get("UpdateAt") or x.get("CreateAt")),
                    "format": "",
                    "direct_link": int(x.get("DirectLink") or 0),
                    "md5": str(x.get("Etag") or "").lower(),
                })
            total = int(d.get("Total") or 0)
            if len(out) >= total or not lst:
                break
            page += 1
            if page > 100:
                break
        return out

    # ---------- 搜索 ----------
    def _dir_meta(self, folder_id: str) -> dict:
        """查询目录信息（名称/父目录），带缓存，供搜索结果构造路径。

        注意：旧实现调用的 /api/file/detail 对所有目录都返回
        “不存在的文件”，导致搜索结果只剩文件名、没有父级路径。
        这里改用 /file/info（_file_meta 已在下载链路使用），
        实测能返回 FileName / ParentFileId / Type。
        """
        fid = str(folder_id or "0")
        if fid in self._dir_cache:
            return self._dir_cache[fid]
        try:
            meta = self._file_meta(fid)
        except Exception:
            return {}
        if meta:
            if len(self._dir_cache) >= 2000:
                self._dir_cache.clear()
            self._dir_cache[fid] = meta
        return meta

    def _rel_path(self, parent_id: str, stop_id: str, name: str):
        """从结果父目录向上走到当前目录，返回相对链和相对路径。"""
        chain, cur, seen = [], str(parent_id or "0"), set()
        stop = str(stop_id or "0")
        while cur and cur != stop and cur != "0" and cur not in seen:
            seen.add(cur)
            meta = self._dir_meta(cur)
            if not meta:
                break
            chain.append({
                "id": cur,
                "name": meta.get("FileName") or meta.get("fileName") or "",
                "parent_id": str(meta.get("ParentFileId")
                                 or meta.get("parentFileId") or "0"),
            })
            cur = chain[-1]["parent_id"]
        chain.reverse()
        rel = "/" + "/".join([c["name"] for c in chain if c["name"]] + [name])
        return chain, rel

    def search(self, keyword: str, folder_id: str = "0",
               page: int = 1, limit: int = 100,
               scope: str = "current", cursor: str = "") -> dict:
        kw = (keyword or "").strip()
        page = max(1, int(page or 1))
        limit = min(100, max(1, int(limit or 100)))
        if not kw:
            return {"items": [], "total": 0, "page": page,
                    "has_more": False, "next_cursor": ""}
        # 123 的根目录搜索本身就是全盘；当前目录搜索会递归子目录。
        fid = 0 if scope == "all" else int(folder_id or 0)
        d = self._request(
            "GET", "/api/file/list/new", base=SEARCH_BASE,
            params={
                "driveId": 0, "limit": limit, "next": 0,
                "orderBy": "file_name", "orderDirection": "asc",
                "parentFileId": fid, "parentFileIdPath": "",
                "trashed": "false", "SearchData": kw, "Page": page,
                "OnlyLookAbnormalFile": 0, "event": "homeListPc",
            })
        lst = d.get("InfoList") or d.get("infoList") or []
        total = int(d.get("Total") or 0)
        out = []
        for x in lst:
            file_id = str(x.get("FileId") or x.get("fileId") or "")
            if not file_id:
                continue
            name = x.get("FileName") or x.get("fileName") or ""
            pid = str(x.get("ParentFileId") or x.get("parentFileId") or "0")
            # 路径统一从根目录构造，前端搜索结果的路径列直接显示 rel_path。
            parents, rel = self._rel_path(pid, "0", name)
            out.append({
                "id": file_id,
                "name": name,
                "size": int(x.get("Size") or 0),
                "is_dir": int(x.get("Type") or 0) == 1,
                "mtime": self._to_ms(x.get("UpdateAt") or x.get("CreateAt")),
                "format": "",
                "direct_link": int(x.get("DirectLink") or 0),
                "parent_id": pid,
                "rel_path": rel,
                "parents": parents,
            })
        exclude = str(folder_id or "") if scope != "all" else ""
        out = [x for x in out if str(x.get("id")) != exclude]
        return {
            "items": out,
            "total": total,
            "page": page,
            "has_more": page * limit < total and bool(lst),
            "next_cursor": "",
        }

    @staticmethod
    def _to_ms(raw) -> int:
        """把 ISO 字符串 / 秒 / 毫秒统一成毫秒时间戳"""
        if raw is None or raw == "":
            return 0
        if isinstance(raw, str) and not raw.isdigit():
            try:
                from datetime import datetime
                return int(datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp() * 1000)
            except Exception:
                return 0
        try:
            n = float(raw)
        except (TypeError, ValueError):
            return 0
        return int(n * 1000) if n < 1e12 else int(n)

    def _file_meta(self, file_id: str) -> dict:
        """取文件详情：etag / s3KeyFlag / 名字 / 大小（下载接口需要）"""
        d = self._request("POST", "/file/info",
                           body={"fileIdList": [{"FileId": str(file_id)}]})
        lst = d.get("InfoList") or d.get("infoList") or []
        return lst[0] if lst else {}

    def get_download_url(self, file_id: str) -> str:
        """对齐 T3FAP：先查文件详情拿 etag/S3KeyFlag，再用 POST + platform=android 取链"""
        meta = self._file_meta(file_id)
        if not meta:
            raise DriveError("pan123", "文件不存在或已删除")

        extra = meta.get("extra") or {}
        etag = meta.get("Etag") or extra.get("etag") or meta.get("etag") or ""
        s3flag = (meta.get("S3KeyFlag") or extra.get("s3_key_flag")
                  or extra.get("s3KeyFlag") or "")
        name = meta.get("FileName") or meta.get("fileName") or ""
        size = int(meta.get("Size") or 0)

        body = {
            "driveId": 0,
            "etag": etag,
            "fileId": int(file_id) if str(file_id).isdigit() else file_id,
            "fileName": name,
            "s3KeyFlag": s3flag,
            "size": size,
            "type": 0,
        }
        headers = {"platform": "android"}
        d = self._request("POST", "/file/download_info", body=body, headers=headers)

        url = (d.get("DownloadUrl") or d.get("downloadUrl")
               or d.get("URL") or d.get("url") or "")
        if not url:
            urls = d.get("DownloadUrlList") or []
            if isinstance(urls, list) and urls:
                first = urls[0]
                url = first.get("Url") or first.get("url") or "" if isinstance(first, dict) else str(first)
        if not url:
            raise DriveError("pan123", "123 网盘未返回可用下载链接")
        return url

    def get_file_name(self, file_id: str) -> str:
        try:
            meta = self._file_meta(file_id)
            return meta.get("FileName") or meta.get("fileName") or ""
        except Exception:
            return ""

    def get_file_size(self, file_id: str) -> int:
        """取文件大小（字节）"""
        try:
            meta = self._file_meta(file_id)
            return int(meta.get("Size") or 0)
        except Exception:
            return 0

    def download_user_agent(self) -> str:
        return UA

    def download_headers(self) -> dict:
        return {}


    # ---------- 写操作（P9） ----------
    def exists(self, parent_id: str, name: str):
        """同名检查；上传父目录/空目录复用已有项，避免重复创建「电影(1)」。"""
        try:
            for it in self.list_dir(parent_id or "0"):
                if it.get("name") == name:
                    return it
        except Exception:
            return None
        return None

    def mkdir(self, parent_id: str, name: str) -> str:
        """123 没有独立建目录接口：借 upload_request 传 size=0 + event=newCreateFolder

        真实返回结构（实测）：
          data.FileId      = 0        # 占位，不要读这里
          data.Info.FileId = 57379650 # 新目录 ID
        """
        nm = (name or "").strip()
        if not nm:
            raise DriveError("pan123", "目录名称不能为空")
        d = self._request("POST", "/file/upload_request", body={
            "driveId": 0,
            "etag": "",
            "fileName": nm,
            "parentFileId": int(parent_id or 0),
            "size": 0,
            "type": 1,
            "duplicate": 1,
            "NotReuse": True,
            "event": "newCreateFolder",
            "operateType": 1,
        })
        info = d.get("Info") or d.get("info") or {}
        fid = info.get("FileId") or info.get("fileId")
        if not fid:
            # 兜底：部分返回可能嵌一层 FileInfo
            fi = info.get("FileInfo") or info.get("fileInfo") or {}
            fid = fi.get("FileId") or fi.get("fileId")
        if not fid:
            fid = d.get("FileId") or 0
        if not fid:
            raise DriveError("pan123", "创建文件夹失败：未返回 FileId")
        return str(fid)

    def rename(self, file_id: str, new_name: str) -> None:
        nm = (new_name or "").strip()
        if not nm:
            raise DriveError("pan123", "名称不能为空")
        self._request("POST", "/file/rename", body={
            "driveId": 0,
            "fileId": int(file_id),
            "fileName": nm,
        })

    def move(self, ids: list, target_id: str) -> dict:
        """移动（123 网页版叫「移动」）

        关键：fileIdList 必须是对象数组 [{"FileId": id}]，parentFileId 是目标目录。

        逐个提交并收集结果，避免「一个失败导致前面已移动的却报整体失败」。
        返回 {"moved": n, "failed": [{id, error}]}
        """
        moved, failed = 0, []
        for x in ids:
            try:
                fid = int(x)
            except (TypeError, ValueError):
                failed.append({"id": str(x), "error": "非法 ID"})
                continue
            try:
                self._request("POST", "/file/mod_pid", body={
                    "fileIdList": [{"FileId": fid}],
                    "parentFileId": int(target_id or 0),
                })
                moved += 1
            except Exception as e:
                failed.append({"id": str(fid), "error": str(e)})
        if moved == 0 and failed:
            raise DriveError("pan123", failed[0]["error"])
        return {"moved": moved, "failed": failed}

    def copy(self, ids: list, target_id: str) -> dict:
        """复制（实测：路径必须带 /restful/goapi/v1 前缀）

        网页版真实请求：
          POST https://api.123278.com/b/api/restful/goapi/v1/file/copy/async
          body: {fileList:[7字段对象], targetFileId}

        逐个提交并收集结果。返回 {"copied": n, "failed": [{id, error}]}
        """
        copied, failed = 0, []
        for x in ids:
            try:
                fid = int(x)
            except (TypeError, ValueError):
                failed.append({"id": str(x), "error": "非法 ID"})
                continue
            try:
                meta = self._file_meta(str(fid)) or {}
            except Exception:
                meta = {}
            item = {
                "fileId": fid,
                "size": int(meta.get("Size") or meta.get("size") or 0),
                "etag": str(meta.get("Etag") or meta.get("etag") or "").lower(),
                "type": int(meta.get("Type") or meta.get("type") or 0),
                "parentFileId": int(meta.get("ParentFileId") or meta.get("parentFileId") or 0),
                "fileName": meta.get("FileName") or meta.get("fileName") or "",
                "driveId": 0,
            }
            try:
                d = self._request("POST", "/restful/goapi/v1/file/copy/async", body={
                    "fileList": [item],
                    "targetFileId": int(target_id or 0),
                })
                task_id = (d or {}).get("taskId") or (d or {}).get("task_id") or ""
                if task_id:
                    _sz = int(item.get("size") or 0)
                    _to = max(30.0, min(1800.0, _sz / (5 * 1024 * 1024)))
                    if not self._wait_copy_task(str(task_id), timeout=_to):
                        raise DriveError("pan123", "复制任务失败或超时")
                copied += 1
            except Exception as e:
                failed.append({"id": str(fid), "error": str(e)})
        if copied == 0 and failed:
            raise DriveError("pan123", failed[0]["error"])
        return {"copied": copied, "failed": failed}

    def _wait_copy_task(self, task_id: str, timeout: float = 30.0) -> bool:
        """等复制任务完成（GET，不是 POST）"""
        import time as _t
        deadline = _t.time() + timeout
        while _t.time() < deadline:
            try:
                d = self._request("GET", "/restful/goapi/v1/file/copy/task",
                                  params={"taskId": task_id})
            except Exception:
                return False
            st = d.get("status") if isinstance(d, dict) else None
            if st in (2, "2", "success", "done"):
                return True
            if st in (3, "3", "failed", "error"):
                return False
            _t.sleep(0.5)
        return False

    def delete(self, ids: list, parent_id: str = "0") -> None:
        """进回收站（123 不需要 parent_id，保留参数以统一接口）

        实测关键：fileTrashInfoList 必须是对象数组 [{"FileId": id}]，
        传纯数字数组时 123 返回 code:0 但实际不删除（静默忽略）。
        """
        id_list = []
        for x in ids:
            try:
                id_list.append(int(x))
            except (TypeError, ValueError):
                continue
        if not id_list:
            raise DriveError("pan123", "没有可删除的文件")
        self._request("POST", "/file/trash", body={
            "fileTrashInfoList": [{"FileId": fid} for fid in id_list],
            "driveId": 0,
            "event": "intoRecycle",
            "operation": True,
        })

    # ---------- 123 直链空间 ----------
    def enable_direct_link(self, file_id: str) -> dict:
        self._request("POST", "/cdn-link/enable", body={"fileID": int(file_id)})
        return {"ok": True}

    def disable_direct_link(self, file_id: str) -> dict:
        self._request("POST", "/cdn-link/disable", body={"fileID": int(file_id)})
        return {"ok": True}

    def direct_link_info(self) -> dict:
        return self._request("GET", "/cdn-link/my-info")

    def list_direct_links(self, page: int = 1, page_size: int = 100) -> dict:
        self.ensure_auth()
        p = max(1, int(page or 1))
        n = min(100, max(1, int(page_size or 100)))
        d = self._request("GET", "/file/list/new", params={
            "driveId": 0, "limit": n, "next": 0, "orderBy": "update_time",
            "orderDirection": "desc", "parentFileId": 0, "trashed": "false",
            "SearchData": "", "Page": p, "OnlyLookAbnormalFile": 0,
            "inDirectSpace": True, "fileAttributes": [1],
        })
        raw = d.get("InfoList") or []
        by_id = {}
        ids = []
        for x in raw:
            fid = x.get("FileId") or x.get("fileId")
            if not fid:
                continue
            ids.append(str(fid))
            by_id[str(fid)] = x
        links = {}
        if ids:
            for x in (self.get_direct_links(ids, 1).get("items") or []):
                fid = str(x.get("fileId") or "")
                if fid and x.get("url"):
                    links[fid] = x
        items = []
        for fid, link in links.items():
            x = by_id.get(fid) or {}
            items.append({
                "id": fid, "name": link.get("fileName") or x.get("FileName") or "",
                "size": int(x.get("Size") or 0), "url": link.get("url") or "",
            })
        total = int(d.get("Total") or len(raw))
        return {"items": items, "total": total, "page": p, "page_size": n,
                "has_more": p * n < total}

    def get_direct_links(self, ids: list, link_type: int = 1) -> dict:
        vals = []
        for x in (ids or []):
            try:
                vals.append(int(x))
            except (TypeError, ValueError):
                continue
        if not vals:
            raise DriveError("pan123", "请选择文件")
        d = self._request("POST", "/restful/goapi/v1/cdnLink/links", body={
            "fileIds": vals, "linkType": int(link_type),
        })
        return {"items": d.get("list") or [], "link_type": int(link_type)}

    # ---------- 我的分享 ----------
    def list_my_shares(self, page: int = 1, page_size: int = 50) -> dict:
        self.ensure_auth()
        n = min(100, max(1, int(page_size or 50)))
        p = max(1, int(page or 1))
        d = self._request("GET", "/share/list", params={
            "driveId": 0, "limit": n, "next": (p - 1) * n,
            "orderBy": "fileId", "orderDirection": "desc",
            "SearchData": "", "event": "shareListFile", "operateType": 1,
        })
        raw = d.get("ShareList") or d.get("shareList") or d.get("InfoList") or []
        items = []
        for x in raw:
            sid = x.get("ShareId") or x.get("shareId")
            key = x.get("ShareKey") or x.get("shareKey") or ""
            if not sid and not key:
                continue
            pwd = x.get("SharePwd") or x.get("sharePwd") or ""
            link = x.get("ShareUrl") or x.get("shareUrl") or ""
            if not link and key:
                link = "https://www.123pan.com/s/" + str(key) + (("?pwd=" + pwd) if pwd else "")
            items.append({
                "id": str(sid or key), "name": x.get("ShareName") or x.get("shareName") or "",
                "url": link, "access_code": pwd,
                "target_id": str(x.get("FileIdList") or x.get("fileIdList") or x.get("FileId") or x.get("fileId") or ""),
                "expire_desc": x.get("Expiration") or x.get("expiration") or "永久",
                "created_at": self._to_ms(x.get("CreateAt") or x.get("createAt")),
                "state": "正常",
            })
        total = int(d.get("Total") or d.get("total") or len(items))
        return {"items": items, "total": total, "page": p, "page_size": n, "has_more": p * n < total}

    def create_share(self, file_id: str, name: str = "", expire_days: int = 0,
                     access_mode: str = "none", access_code: str = "",
                     guest_fill: bool = False, free_extract: bool = True,
                     paid: bool = False, pay_amount: float = 0,
                     resource_desc: str = "",
                     auto_fill_code: bool = False) -> dict:
        import datetime
        self.ensure_auth()
        days = int(expire_days or 0)
        if days > 0:
            d = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=days)
            exp = (d + datetime.timedelta(hours=8)).strftime("%Y-%m-%dT%H:%M:%S+08:00")
        else:
            exp = "2099-12-12T08:00:00+08:00"
        mode = access_mode if access_mode in ("none", "random", "custom") else "none"
        pwd = ""
        if mode == "random":
            import random, string
            pwd = "".join(random.choice(string.ascii_lowercase + string.digits) for _ in range(4))
        elif mode == "custom":
            pwd = (access_code or "").strip()
            if not (4 <= len(pwd) <= 8 and pwd.isalnum()):
                raise DriveError("pan123", "自定义提取码需为 4-8 位字母或数字")
        if paid:
            if not (1 <= float(pay_amount or 0) <= 9999):
                raise DriveError("pan123", "付费金额范围 1-9999 元")
            if not (resource_desc or "").strip():
                raise DriveError("pan123", "付费分享需要填写资源描述")
        body = {
            "driveId": 0, "expiration": exp,
            "fileIdList": str(int(file_id)), "shareName": (name or "123云盘分享")[:100],
            "sharePwd": pwd, "event": "shareCreate", "fileNum": 1,
            "renameVisible": False, "shareModality": 4, "operatePlace": 2,
            "trafficLimitSwitch": 1, "trafficLimit": 0,
            "trafficSwitch": 1 if free_extract else 0,
            "fillPwdSwitch": 1 if guest_fill else 0,
        }
        if paid:
            body.update({"isPayShare": True, "payAmount": int(round(float(pay_amount) * 100)),
                         "resourceDesc": resource_desc[:200]})
        path = "/restful/goapi/v1/share/content/payment/create" if paid else "/share/create"
        d = self._request("POST", path, body=body)
        key = d.get("ShareKey") or d.get("shareKey") or ""
        if not key:
            raise DriveError("pan123", "创建分享失败：未返回分享码")
        pwd2 = d.get("SharePwd") or d.get("sharePwd") or pwd
        raw_url = d.get("ShareUrl") or d.get("shareUrl") or ""
        base = raw_url or ("https://www.123pan.com/s/" + str(key))
        if base:
            from urllib.parse import urlsplit, parse_qsl, urlencode, urlunsplit
            parts = urlsplit(base)
            q = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
                 if k.lower() != "pwd"]
            include_pwd = bool(pwd2) and (bool(auto_fill_code) if mode == "random" else True)
            if include_pwd:
                q.append(("pwd", str(pwd2)))
            base = urlunsplit((parts.scheme, parts.netloc, parts.path,
                               urlencode(q), parts.fragment))
        return {"id": str(d.get("ShareId") or d.get("shareId") or key),
                "url": base,
                "access_code": pwd2, "expire_desc": (str(days) + "天") if days > 0 else "永久"}

    def cancel_shares(self, ids: list) -> dict:
        self.ensure_auth()
        vals = [str(x) for x in (ids or []) if str(x)]
        if not vals:
            raise DriveError("pan123", "请选择要取消的分享")
        self._request("POST", "/share/delete", body={
            "driveId": 0,
            "shareInfoList": [{"shareId": (int(v) if v.isdigit() else v)} for v in vals],
            "isPayShare": 0, "event": "shareCancel", "operatePlace": 2,
        })
        return {"count": len(vals)}

    # ---------- 回收站 ----------
    def list_trash(self, page: int = 1, page_size: int = 60) -> dict:
        self.ensure_auth()
        p = max(1, int(page or 1))
        n = min(100, max(1, int(page_size or 60)))
        d = self._request("GET", "/file/list/new", params={
            "driveId": 0, "limit": n, "next": 0, "orderBy": "file_id",
            "orderDirection": "desc", "parentFileId": 0,
            "trashed": "true", "SearchData": "", "Page": p,
            "OnlyLookAbnormalFile": 0,
        })
        items = []
        for x in (d.get("InfoList") or d.get("infoList") or d.get("list") or []):
            if not isinstance(x, dict):
                continue
            raw = x.get("FileId") if x.get("FileId") is not None else x.get("fileId")
            if raw is None or raw == "":
                continue
            items.append({
                "id": str(raw),
                "name": x.get("FileName") or x.get("fileName") or "",
                "is_dir": int(x.get("Type") or x.get("type") or 0) == 1,
                "size": int(x.get("Size") or x.get("size") or 0),
                "deleted_at": self._to_ms(x.get("DeleteAt") or x.get("UpdateAt")),
            })
        total = int(d.get("Total") or d.get("total") or len(items))
        return {"items": items, "total": total, "page": p, "page_size": n,
                "has_more": p * n < total, "can_restore": True}

    def restore_trash(self, ids: list) -> dict:
        self.ensure_auth()
        rids = []
        for x in (ids or []):
            try:
                rids.append(int(x))
            except (TypeError, ValueError):
                continue
        if not rids:
            raise DriveError("pan123", "请选择要还原的项目")
        self._request("POST", "/file/trash", body={
            "driveId": 0,
            "fileTrashInfoList": [{"FileId": i} for i in rids],
            "operation": False,
            "event": "restoreRecycle",
        })
        return {"count": len(rids)}

    def purge_trash(self, ids: list) -> dict:
        self.ensure_auth()
        rids = []
        for x in (ids or []):
            try:
                rids.append(int(x))
            except (TypeError, ValueError):
                continue
        if not rids:
            raise DriveError("pan123", "请选择要彻底删除的项目")
        self._request("POST", "/file/delete", body={
            "fileIdList": [{"fileId": i} for i in rids],
            "event": "recycleDelete", "operatePlace": 1, "RequestSource": None,
        })
        return {"count": len(rids)}

    def empty_trash(self) -> dict:
        total = 0
        # 删除后条目会前移，必须每次重新取第 1 页
        for _ in range(2000):
            d = self.list_trash(1, 100)
            ids = [x["id"] for x in d.get("items") or []]
            if not ids:
                break
            total += self.purge_trash(ids).get("count", 0)
        return {"count": total}

    def _share_params(self, share_key: str, folder_id: str = "0",
                      next_cursor=None, page: int = 1,
                      share_pwd: str = "") -> dict:
        p = {
            "driveId": 0, "shareKey": share_key,
            "parentFileId": int(folder_id or 0),
            "limit": 200,
            "next": 0 if next_cursor in (None, "") else int(next_cursor),
            "page": int(page or 1),
            "orderBy": "file_name", "orderDirection": "asc",
            "event": "shareView", "SearchData": "", "trashed": "false",
            "OnlyLookAbnormalFile": 0, "parentFileIdPath": "",
        }
        if share_pwd:
            p["SharePwd"] = share_pwd
        return p

    def resolve_share(self, url: str, code: str = "") -> dict:
        import re
        from urllib.parse import urlparse
        self.ensure_auth()
        url = url or ""
        m = re.search(r"[?&]shareKey=([A-Za-z0-9_-]+)", url)
        if not m:
            m = re.search(r"/s/([A-Za-z0-9_-]+)", url)
        if not m:
            m = re.search(r"/123pan/(?!s/)([A-Za-z0-9_-]+)", url)
        if not m and "share.123pan.cn" in url:
            seg = [x for x in urlparse(url).path.split("/") if x]
            if seg:
                m = re.match(r"([A-Za-z0-9_-]+)$", seg[-1])
        if not m:
            raise DriveError("pan123", "123 分享链接无效")
        share_key = m.group(1)
        d = self._request("GET", "/share/get",
                          params=self._share_params(share_key, "0",
                                                    share_pwd=(code or "").strip()))
        if d is None:
            raise DriveError("pan123", "解析分享链接失败")
        if d.get("Expired") is True or d.get("expired") is True:
            raise DriveError("pan123", "分享已失效或已取消")
        return {
            "drive": "pan123",
            "share_key": share_key,
            "share_id": str(d.get("ShareId") or d.get("shareId") or ""),
            "stoken": str(d.get("ShareToken") or d.get("shareToken") or ""),
            "passcode": (code or "").strip(),
            "share_url": url,
            "current_level": 0,
        }

    def list_share(self, share_ctx: dict, folder_id: str = "0") -> dict:
        self.ensure_auth()
        fid = str(folder_id or "0")
        key = share_ctx.get("share_key") or ""
        if not key:
            raise DriveError("pan123", "分享上下文缺少 share_key")
        out, nxt, page = [], None, 1
        while True:
            d = self._request("GET", "/share/get",
                              params=self._share_params(
                                  key, fid, nxt, page,
                                  share_pwd=share_ctx.get("passcode") or ""))
            lst = d.get("InfoList") or d.get("infoList") or []
            for x in lst:
                out.append({
                    "id": str(x.get("FileId") or x.get("fileId")),
                    "name": x.get("FileName") or x.get("fileName") or "",
                    "size": int(x.get("Size") or 0),
                    "is_dir": int(x.get("Type") or 0) == 1,
                    "mtime": self._to_ms(x.get("UpdateAt") or x.get("CreateAt")),
                    "etag": x.get("Etag") or x.get("etag") or "",
                    "type": int(x.get("Type") or x.get("type") or 0),
                    "share_fid_token": x.get("FileId") or x.get("fileId") or "",
                })
            nxt = d.get("Next")
            # 123 分享接口：还有下一页时 Next 返回空字符串 ""，最后一页返回 "-1"。
            # 把 "" 当结束会在 200 条处静默截断（大文件夹/剧集少文件）。
            if nxt in (None, -1, "-1") or not lst:
                break
            if page >= 100:
                print("[pan123] 分享目录超过 100 页，已截断: %s" % fid,
                      flush=True)
                break
            page += 1
        return {"folder_id": fid, "items": out, "title": ""}

    def save_share(self, share_ctx: dict, ids: list, target_id: str = "0") -> dict:
        """网页端转存：/restful/goapi/v1/file/copy/save

        参数对齐 123 网页端 transfer-save 弹窗：
          fileList: [{fileID,size,etag,type,parentFileID,fileName,driveID}]
          shareKey / sharePwd / currentLevel / superAdmin
        返回 taskID 和 fileIds（新文件 ID），随后用 query_task 轮询完成。
        """
        self.ensure_auth()
        if not ids:
            raise DriveError("pan123", "没有可转存的分享内容")
        target = int(target_id or 0)
        file_list = []
        for it in ids:
            if not isinstance(it, dict):
                raise DriveError("pan123", "转存参数必须是对象")
            fid = it.get("fid") or it.get("id")
            if not fid:
                continue
            file_list.append({
                "fileID": int(fid),
                "size": int(it.get("size") or 0),
                "etag": it.get("etag") or "",
                "type": int(it.get("type") or 0),
                "parentFileID": target,
                "fileName": it.get("name") or "",
                "driveID": 0,
            })
        if not file_list:
            raise DriveError("pan123", "分享条目缺少文件 ID")
        pwd = share_ctx.get("passcode") or None
        body = {
            "fileList": file_list,
            "shareKey": share_ctx.get("share_key") or "",
            "sharePwd": pwd,
            "currentLevel": int(share_ctx.get("current_level") or 0),
            "superAdmin": None,
        }
        d = self._request("POST", "/restful/goapi/v1/file/copy/save", body=body)
        tid = d.get("taskID") or d.get("taskId")
        file_ids = d.get("fileIds") or d.get("file_ids") or []
        if tid:
            self.query_task(str(tid), timeout=600)
        return {
            "ok": True,
            "saved": len(file_list),
            "task_id": str(tid) if tid else "",
            "file_ids": [str(x) for x in file_ids],
            "target_id": target_id or "0",
        }

    def query_task(self, task_id: str, timeout: float = 600.0) -> dict:
        """轮询 123 网页端转存任务，status=2 成功，status=3 失败。"""
        import time as _t
        deadline = _t.time() + timeout
        while _t.time() < deadline:
            d = self._request("GET", "/restful/goapi/v1/file/copy/save/get",
                              params={"taskID": str(task_id)})
            status = d.get("status")
            if status == 2:
                return d
            if status == 3:
                raise DriveError("pan123", d.get("reason") or "转存任务失败")
            _t.sleep(1.0)
        raise DriveError("pan123", f"等待转存任务超时: {task_id}")

    # ---------- 上传（对齐 123 网页版：64MB 分片、现取预签名、并发分片） ----------
    UPLOAD_BLOCK_SIZE = 64 * 1024 * 1024   # 64MB（优先用服务端返回的 SliceSize）
    UPLOAD_WORKERS = 4                     # 单文件并发分片数
    PRESIGN_BATCH = 10                     # 兼容旧状态字段
    UPLOAD_TIMEOUT_MS = 60000              # API 超时
    PUT_TIMEOUT = 600                      # 分片 PUT 超时（10 分钟）

    def _s3_put_parts(self, *, path, total: int, part_size: int,
                      part_count: int, bucket: str, key: str,
                      upload_id: str, storage_node: str,
                      done_parts: set, mp_state: dict,
                      on_progress=None, before_bytes=None,
                      should_cancel=None, on_multipart=None,
                      on_part=None) -> None:
        """按片现取预签名并并发 PUT（与网页版一致的分片上传流程）。

        - 预签名 URL 只在分片即将上传时申请，避免 X-Amz-Expires=600 过期；
        - 默认 4 路并发 PUT，失败重试并刷新预签名；重试耗尽回退顺序补齐；
        - done_parts 原地更新，mp_state 持久化状态通过 on_multipart 回调。
        """
        import httpx
        from concurrent.futures import (FIRST_COMPLETED, ThreadPoolExecutor,
                                        wait)

        def _check_cancel():
            if should_cancel and should_cancel():
                raise DriveError("pan123", "上传已取消")

        urls = {}
        url_lock = threading.Lock()

        def _get_url(part):
            part = int(part)
            with url_lock:
                u = urls.get(part)
            if u:
                return u
            if part_count <= 1:
                d = self._request("POST", "/file/s3_upload_object/auth", body={
                    "StorageNode": storage_node, "bucket": bucket, "key": key,
                    "partNumberStart": 1, "partNumberEnd": 2,
                    "uploadId": upload_id,
                })
            else:
                d = self._request("POST", "/file/s3_repare_upload_parts_batch", body={
                    "bucket": bucket, "key": key,
                    "partNumberStart": part, "partNumberEnd": part + 1,
                    "uploadId": upload_id, "StorageNode": storage_node,
                })
            got = d.get("presignedUrls") or d.get("PresignedURLs") or {}
            u = got.get(str(part)) or got.get(part)
            if not u:
                raise DriveError("pan123", f"获取分片 {part} 预签名地址失败")
            with url_lock:
                urls[part] = u
            return u

        def _invalidate_url(part):
            with url_lock:
                urls.pop(int(part), None)

        limits = httpx.Limits(max_connections=max(4, self.UPLOAD_WORKERS + 2),
                              max_keepalive_connections=max(4, self.UPLOAD_WORKERS + 2),
                              keepalive_expiry=60.0)
        client = httpx.Client(limits=limits, timeout=self.PUT_TIMEOUT,
                              follow_redirects=True)

        def _put_one(part):
            _check_cancel()
            start = (part - 1) * part_size
            end = min(total, start + part_size)
            with open(path, "rb") as ff:
                ff.seek(start)
                buf = ff.read(end - start)
            if before_bytes:
                before_bytes(len(buf))
            _check_cancel()
            last = None
            for attempt in range(3):
                try:
                    _check_cancel()
                    url = _get_url(part)
                    _t0 = time.time()
                    res = client.put(
                        url, content=buf,
                        headers={"Content-Length": str(len(buf))})
                    elapsed = time.time() - _t0
                    if 200 <= res.status_code < 300:
                        return part, len(buf), elapsed
                    body = ""
                    try:
                        body = (res.text or "")[:200]
                    except Exception:
                        pass
                    if res.status_code in (401, 403):
                        _invalidate_url(part)
                    raise DriveError(
                        "pan123",
                        f"分片上传失败（HTTP {res.status_code}）{body}")
                except Exception as e:
                    last = e
                    if should_cancel and should_cancel():
                        raise DriveError("pan123", "上传已取消")
                    if attempt < 2:
                        time.sleep(0.5 * (2 ** attempt))
            raise last

        done_bytes = 0
        for n in sorted(done_parts):
            done_bytes += max(0, min(part_size, total - (n - 1) * part_size))

        def _record(part, nbytes, elapsed):
            nonlocal done_bytes
            if part in done_parts:
                return
            done_parts.add(part)
            done_bytes += nbytes
            try:
                mp_state.setdefault("parts", {})[str(part)] = True
            except Exception:
                pass
            if on_multipart:
                try:
                    on_multipart(mp_state)
                except Exception:
                    pass
            if on_part:
                try:
                    on_part(nbytes, elapsed)
                except Exception:
                    pass
            if on_progress and total > 0:
                on_progress(round(100.0 * min(done_bytes, total) / total, 2))

        todo = [n for n in range(1, part_count + 1) if n not in done_parts]
        try:
            if not todo:
                return
            workers = min(self.UPLOAD_WORKERS, len(todo))
            if workers <= 1:
                for part in todo:
                    _check_cancel()
                    _record(*_put_one(part))
                return
            ex = ThreadPoolExecutor(max_workers=workers,
                                    thread_name_prefix="pan123-up")
            inflight = {}
            it = iter(todo)
            failed = None
            try:
                while True:
                    _check_cancel()
                    while len(inflight) < workers:
                        try:
                            part = next(it)
                        except StopIteration:
                            break
                        inflight[ex.submit(_put_one, part)] = part
                    if not inflight:
                        break
                    finished, _ = wait(inflight,
                                       return_when=FIRST_COMPLETED)
                    for fut in finished:
                        inflight.pop(fut, None)
                        try:
                            _record(*fut.result())
                        except Exception as e:
                            failed = e
                            break
                    if failed is not None:
                        break
            finally:
                for fut in list(inflight):
                    fut.cancel()
                ex.shutdown(wait=True)
            if failed is not None:
                if should_cancel and should_cancel():
                    raise DriveError("pan123", "上传已取消")
                # 并发失败：回退顺序补齐未完成分片，已完成分片不重传
                _log.warning("123 并发分片失败，回退顺序上传：%s",
                             path.rsplit("/", 1)[-1])
                for part in range(1, part_count + 1):
                    if part in done_parts:
                        continue
                    _check_cancel()
                    _record(*_put_one(part))
        finally:
            try:
                client.close()
            except Exception:
                pass

    def resume_upload(self, state, local_path: str, on_progress=None,
                      on_bytes=None, before_bytes=None, should_cancel=None,
                      should_abort=None, on_multipart=None, on_part=None) -> str:
        """从持久化的 123 S3 上传会话继续。"""
        import httpx
        from pathlib import Path

        path = Path(local_path)
        if not path.is_file():
            raise ResumeInvalid("源文件不存在")
        size = path.stat().st_size
        if int(state.get("size") or -1) != size or state.get("mtime_ns") != path.stat().st_mtime_ns:
            raise ResumeInvalid("源文件已变化")
        bucket = state.get("bucket") or ""
        key = state.get("key") or ""
        upload_id = state.get("upload_id") or ""
        storage_node = state.get("storage_node") or ""
        file_id = state.get("file_id") or ""
        if not (bucket and key and upload_id and file_id):
            raise ResumeInvalid("缺少 123 上传会话")
        total = int(state.get("size") or 0)
        part_size = int(state.get("part_size") or self.UPLOAD_BLOCK_SIZE)
        part_count = int(state.get("part_count") or max(1, (total + part_size - 1) // part_size))
        is_multipart = part_count > 1
        parts = {int(k) for k in (state.get("parts") or {}).keys()}

        def _check_cancel():
            if should_cancel and should_cancel():
                raise DriveError("pan123", "上传已取消")

        _check_cancel()
        state.setdefault("parts", {})
        self._s3_put_parts(
            path=str(path), total=total, part_size=part_size,
            part_count=part_count, bucket=str(bucket), key=str(key),
            upload_id=str(upload_id), storage_node=str(storage_node),
            done_parts=parts, mp_state=state,
            on_progress=on_progress, before_bytes=before_bytes,
            should_cancel=should_cancel, on_multipart=on_multipart,
            on_part=on_part)
        if len(parts) != part_count:
            raise DriveError("pan123", "续传分片不完整")
        _check_cancel()
        comp = self._request("POST", "/file/upload_complete/v2", body={
            "StorageNode": storage_node, "bucket": bucket, "fileId": file_id,
            "fileSize": total, "isMultipart": is_multipart,
            "key": key, "uploadId": upload_id})
        if on_multipart:
            try:
                on_multipart(None)
            except Exception:
                pass
        if on_progress:
            on_progress(100.0)
        _fi = (comp or {}).get("file_info") or (comp or {}).get("Info") or {}
        _real = _fi.get("FileId") or _fi.get("fileId") or (comp or {}).get("FileId") or file_id
        return str(_real)

    def probe_instant(self, local_path: str, parent_id: str,
                      md5: str = "", sha1: str = ""):
        """只申请上传并判断 Reuse，不传分片。"""
        from pathlib import Path

        self.ensure_auth()
        path = Path(local_path)
        if not path.is_file() or not md5:
            return None
        return self.probe_instant_by_hash(parent_id, path.name,
                                          path.stat().st_size, md5, sha1)

    def probe_instant_by_hash(self, parent_id: str, name: str, size: int,
                              md5: str = "", sha1: str = "", on_hit=None):
        """凭 MD5 申请秒传；命中返回文件 id，未命中返回 None。

        注：LitePan 里的 SHA1 秒传走的是 123 开放平台接口
        （open-api.123pan.com + Bearer token），我们用的是网页接口
        （yun.123pan.com/b/api），没有 sha1_reuse（实测 HTTP 404），
        所以只能支持 MD5。
        """
        if not name or not md5:
            return None
        self.ensure_auth()
        body = {
            "driveId": 0,
            "etag": str(md5).lower(),
            "fileName": name,
            "parentFileId": int(parent_id or 0),
            "size": int(size),
            "type": 0,
            "duplicate": 0,
        }
        try:
            data = self._request("POST", "/file/upload_request", body=body)
        except DriveError as e:
            if getattr(e, "code", None) == 5060 or "5060" in str(e):
                body["duplicate"] = 2
                try:
                    data = self._request("POST", "/file/upload_request", body=body)
                except Exception:
                    return None
            else:
                return None
        except Exception:
            return None
        info = data.get("Info") or data.get("info") or {}
        info_id = info.get("FileId") or info.get("fileId")
        file_id = (info_id or data.get("FileId") or data.get("fileId"))
        if data.get("Reuse") is True or data.get("reuse") is True:
            if file_id is not None and on_hit:
                try:
                    on_hit()
                except Exception:
                    pass
            return str(file_id) if file_id is not None else None
        # 没有 UploadId 且不是 Reuse，可能是 S3 直传模式（AccessKeyId/SecretAccessKey），
        # 文件其实并未上传，不能当作秒传命中。
        return None

    def instant_probe_hint(self) -> str:
        return "123 网盘秒传需要 MD5"

    def upload(self, local_path: str, parent_id: str, on_progress=None,
               pre_md5: str = "", pre_sha1: str = "", on_bytes=None,
               before_bytes=None, allow_instant: bool = True,
               should_cancel=None, on_multipart=None, should_abort=None, on_part=None,
               up_info: dict | None = None, on_stage=None) -> str:
        """上传本地文件到 123 网盘

        对齐 123 网页版上传流程：
          1) md5File             流式算整个文件的 MD5
          2) /file/upload_request  duplicate=0，遇 5060 重名改 duplicate=2 重试
          3) Reuse=true           秒传结束
          4) 按服务端 SliceSize（通常 64MB）切分片
          5) 每片上传前现取预签名地址（URL 有效期 600 秒），4 路并发 PUT
          6) /file/upload_complete/v2 合并
        """
        import hashlib
        from pathlib import Path

        import httpx

        self.ensure_auth()
        path = Path(local_path)
        if not path.is_file():
            raise DriveError("pan123", f"文件不存在: {local_path}")

        total = path.stat().st_size
        filename = path.name

        def _check_cancel():
            if should_cancel and should_cancel():
                raise DriveError("pan123", "上传已取消")
        _check_cancel()

        # 1) MD5：使用真实哈希，命中则走服务端秒传
        if pre_md5:
            etag = pre_md5
        else:
            h = hashlib.md5()
            _CH = 8 * 1024 * 1024
            _done = 0
            with open(path, "rb") as f:
                while True:
                    buf = f.read(_CH)
                    if not buf:
                        break
                    h.update(buf)
                    _done += len(buf)
                    if on_progress and total > 0:
                        on_progress(round(15.0 * _done / total, 2))
            etag = h.hexdigest()

        base_body = {
            "driveId": 0,
            "etag": etag,
            "fileName": filename,
            "parentFileId": int(parent_id or 0),
            "size": total,
            "type": 0,
        }

        # 2) 申请上传：duplicate=0，遇 5060 改 duplicate=2
        try:
            data = self._request("POST", "/file/upload_request",
                                 body={**base_body, "duplicate": 0})
        except DriveError as e:
            if getattr(e, "code", None) == 5060 or "5060" in str(e):
                data = self._request("POST", "/file/upload_request",
                                     body={**base_body, "duplicate": 2})
            else:
                raise

        _info0 = data.get("Info") or data.get("info") or {}
        _info_fid = _info0.get("FileId") or _info0.get("fileId")
        file_id = (_info_fid or data.get("FileId") or data.get("fileId")
                   or _info0.get("FileId"))

        # 3) 秒传
        if data.get("Reuse") is True or data.get("reuse") is True:
            if not allow_instant:
                raise DriveError("pan123", "123 网盘返回秒传，当前已禁用秒传")
            real_fid = _info_fid or file_id
            if real_fid is None:
                raise DriveError("pan123", "秒传成功但未返回文件 ID")
            if on_stage:
                try:
                    on_stage("hit")
                except Exception:
                    pass
            if up_info is not None:
                up_info["instant"] = True
            if on_progress:
                on_progress(100.0)
            print(f"[pan123] 秒传命中 {filename} size={total} -> {real_fid}", flush=True)
            return str(real_fid)

        bucket = data.get("Bucket")
        key = data.get("Key")
        upload_id = data.get("UploadId")
        storage_node = data.get("StorageNode")

        # Bucket/Key/UploadId 缺失：只有 Reuse=true 才算秒传（上面已处理）。
        # 若返回了 S3 直传凭证（AccessKeyId/SecretAccessKey/EndPoint），说明服务端
        # 选择了直传模式，当前实现不支持，必须明确失败，不能假报上传成功。
        if not bucket or not key or not upload_id:
            if (data.get("AccessKeyId") or data.get("SecretAccessKey")
                    or data.get("EndPoint") or data.get("endPoint")):
                raise DriveError("pan123",
                                 "123 网盘返回 S3 直传模式，当前版本暂不支持")
            raise DriveError("pan123",
                             "123 网盘上传申请未返回分片会话（缺少 UploadId）")
        if on_stage:
            try:
                on_stage("miss")
            except Exception:
                pass

        # 4) 分片大小优先采用服务端 SliceSize（网页版实测 64MB）
        slice_raw = data.get("SliceSize") or data.get("sliceSize") or 0
        try:
            slice_size = int(slice_raw)
        except Exception:
            slice_size = 0
        part_size = (slice_size if slice_size >= 5 * 1024 * 1024
                     else self.UPLOAD_BLOCK_SIZE)
        part_count = max(1, (total + part_size - 1) // part_size)
        is_multipart = part_count > 1
        mp_state = {
            "type": "pan123",
            "data": data,
            "file_id": str(file_id or ""),
            "bucket": bucket, "key": key, "upload_id": upload_id,
            "storage_node": storage_node,
            "part_size": part_size, "part_count": part_count,
            "parts": {}, "size": total,
            "mtime_ns": path.stat().st_mtime_ns,
        }
        if on_multipart:
            try:
                on_multipart(mp_state)
            except Exception:
                pass

        # 5) 现取预签名 + 并发 PUT
        done_parts = set()
        self._s3_put_parts(
            path=str(path), total=total, part_size=part_size,
            part_count=part_count, bucket=str(bucket), key=str(key),
            upload_id=str(upload_id), storage_node=str(storage_node),
            done_parts=done_parts, mp_state=mp_state,
            on_progress=on_progress, before_bytes=before_bytes,
            should_cancel=should_cancel, on_multipart=on_multipart,
            on_part=on_part)
        if len(done_parts) != part_count:
            raise DriveError("pan123", "分片上传不完整")

        # 6) 完成
        _check_cancel()
        comp = self._request("POST", "/file/upload_complete/v2", body={
            "StorageNode": storage_node,
            "bucket": bucket,
            "fileId": file_id,
            "fileSize": total,
            "isMultipart": is_multipart,
            "key": key,
            "uploadId": upload_id,
        })
        if on_progress:
            on_progress(100.0)
        if on_multipart:
            try:
                on_multipart(None)
            except Exception:
                pass
        _fi = (comp or {}).get("file_info") or (comp or {}).get("Info") or {}
        _real = _fi.get("FileId") or _fi.get("fileId") or (comp or {}).get("FileId") or file_id
        return str(_real)


    def quota(self) -> dict:
        try:
            d = self._request("GET", "/user/info")
            # 0 是合法值（空网盘），不能用 `x or y` 判断，否则 0 会被当成缺失
            used = d.get("SpaceUsed")
            if used is None:
                used = d.get("spaceUsed")
            if used is None:
                return {"used": None, "total": None}
            permanent = d.get("SpacePermanent")
            if permanent is None:
                permanent = d.get("spacePermanent")
            temp = d.get("SpaceTemp")
            if temp is None:
                temp = d.get("spaceTemp") or 0
            # 总容量 = 永久空间 + 临时空间
            total = int(permanent or 0) + int(temp or 0)
            return {"used": int(used), "total": total or None}
        except Exception:
            return {"used": None, "total": None}
