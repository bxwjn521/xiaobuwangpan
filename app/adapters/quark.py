"""夸克网盘适配器（私有 API，cookie 方式）"""
import http.cookiejar
import json
import logging
import re
import threading
import time
import urllib.parse
import urllib.request

import httpx

from .base import DriveAdapter, AuthExpired, DriveError, ResumeInvalid
from .. import config

_log = logging.getLogger("quark")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")

CLIENT_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
             "(KHTML, like Gecko) quark-cloud-drive/3.14.2 Chrome/112.0.5615.165 "
             "Electron/24.1.3.8 Safari/537.36 Channel/pckk_other_ch")

API = "https://drive-pc.quark.cn/1/clouddrive"
BASE_PARAMS = {"pr": "ucpro", "fr": "pc", "uc_param_str": ""}

# 只重试「连接阶段」失败（请求还没发出去，重试不会重复转存）；
# 读超时可能服务端已提交成功，不重试，避免重复保存。
_RETRYABLE_CONNECT = (httpx.ConnectTimeout, httpx.ConnectError)
_RETRY_WAITS = (1, 2, 4)


def _request_with_retry(fn, what: str):
    for attempt in range(len(_RETRY_WAITS) + 1):
        try:
            return fn()
        except _RETRYABLE_CONNECT as e:
            if attempt >= len(_RETRY_WAITS):
                raise
            wait = _RETRY_WAITS[attempt]
            _log.warning("quark %s 连接失败，%d 秒后第 %d 次重试：%s",
                         what, wait, attempt + 1, e)
            time.sleep(wait)


def share_list_has_content(items) -> bool:
    """分享某一层列表里是否有真实内容。

    夸克分享根目录经常只放一个空文件夹，分享状态正常但转存不出任何文件。
    """
    for x in items or []:
        if int(x.get("size") or 0) > 0:
            return True
        inc = x.get("include_items")
        if inc is None:
            return True          # 没有子项计数，保守视为有内容
        if int(inc) > 0:
            return True
    return False


class QuarkAdapter(DriveAdapter):
    key = "quark"
    display_name = "夸克网盘"
    capabilities = {
        "copy": True, "move": True, "mkdir": True,
        "trash": True, "share": True, "rename": True,
    }

    def __init__(self, account_id: str | None = None):
        self.account_id = account_id or self.key
        # {qr_token: request_id} 扫码会话登记
        self._scan_sessions: dict = {}
        self._dir_cache: dict = {}
        # 认证检查短时缓存：递归扫描分享时每个目录都会 ensure_auth，
        # 不缓存会成倍多打 /member 请求，深层分享会明显变慢。
        self._auth_ok_at = 0.0
        self._auth_lock = threading.Lock()

    # ---------- 内部 ----------
    def _cookie(self) -> str:
        return self._acct_data().get("cookie", "") or ""

    # ---------- __puus 续期 ----------
    # 夸克每次 API 响应都会回写 __puus（CDN 下载回调校验必需），
    # 缺失即报 "require login [auth miss]" / 412。这里按 OpenList 的做法
    # 捕获 Set-Cookie 并持久化，保持 cookie 最新。
    def _absorb_puus(self, r) -> None:
        try:
            raw = r.headers.get_list("set-cookie") or []
        except Exception:
            raw = []
        puus = ""
        for c in raw:
            head = c.split(";", 1)[0]
            if "=" not in head:
                continue
            k, v = head.split("=", 1)
            if k.strip() == "__puus" and v.strip():
                puus = v.strip()
        if not puus:
            return
        ck = self._cookie()
        parts, found = [], False
        for seg in ck.split(";"):
            seg = seg.strip()
            if not seg:
                continue
            if seg.split("=", 1)[0].strip() == "__puus":
                parts.append("__puus=" + puus)
                found = True
            else:
                parts.append(seg)
        if not found:
            parts.append("__puus=" + puus)
        new_ck = "; ".join(parts)
        if new_ck == ck:
            return
        try:
            d = self._acct_data()
            d["cookie"] = new_ck
            self._save_data(d)
            _log.debug("quark __puus 已更新并保存")
        except Exception as e:
            _log.warning("quark __puus 保存失败: %s", e)

    def _refresh_cookie(self) -> str:
        """强制打一次 API 刷新 __puus（下载前保险）

        30 秒内已刷新过则直接复用，避免每次下载都多打一次 API。
        """
        now = time.time()
        if now - getattr(self, "_last_refresh", 0) < 30:
            return self._cookie()
        try:
            self._req("GET", "/config")
            self._last_refresh = time.time()
        except Exception as e:
            _log.warning("quark 刷新 __puus 失败: %s", e)
        return self._cookie()

    def _fresh_cookie(self) -> str:
        """取一份带 __puus 的 cookie；缺失时先打一次 API 补上"""
        ck = self._cookie()
        if not ck:
            return ""
        names = [x.split("=", 1)[0].strip() for x in ck.split(";") if "=" in x]
        if "__puus" in names:
            return ck
        try:
            self._req("GET", "/config")
        except Exception as e:
            _log.warning("quark 补 __puus 失败: %s", e)
        return self._cookie()

    # CDN 下载前统一入口：先确保 cookie 是最新的
    def prepare_download(self) -> None:
        """下载前调用：强制刷新一次 __puus，再签发直链"""
        self.ensure_auth()
        self._refresh_cookie()

    def _headers(self) -> dict:
        h = {
            "User-Agent": UA,
            "Origin": "https://pan.quark.cn",
            "Referer": "https://pan.quark.cn/",
            "Accept": "application/json, text/plain, */*",
        }
        ck = self._cookie()
        if ck:
            h["Cookie"] = ck
        return h

    def _req(self, method: str, path: str, params: dict | None = None,
             json_body: dict | None = None) -> dict:
        p = dict(BASE_PARAMS)
        if params:
            p.update(params)
        url = f"{API}{path}"

        def _do():
            # 连接阶段单独设短超时：默认 25s 的连接超时会让分享扫描在
            # 网络抖动时直接“卡住”半分钟。读取仍保留 25s，避免大响应被截断。
            with httpx.Client(timeout=httpx.Timeout(25.0, connect=5.0),
                              follow_redirects=True) as c:
                if method == "GET":
                    return c.get(url, params=p, headers=self._headers())
                return c.post(url, params=p, json=json_body or {},
                              headers={**self._headers(),
                                       "Content-Type": "application/json"})

        try:
            r = _request_with_retry(_do, f"{method} {path}")
        except httpx.HTTPError as e:
            raise DriveError("quark", f"网络错误: {e}")

        try:
            data = r.json()
        except Exception:
            raise DriveError("quark", f"返回非 JSON (HTTP {r.status_code})")

        self._absorb_puus(r)

        code = data.get("code")
        if code == 0:
            return data.get("data") or {}

        msg = data.get("message") or f"code={code}"
        # 31001 / 401 / 未登录类，统一按登录失效处理
        if code in (31001, 401) or "登录" in str(msg) or "login" in str(msg).lower():
            raise AuthExpired("quark", f"登录态失效: {msg}")
        raise DriveError("quark", msg, code=code)

    def _req_client(self, method: str, path: str, params: dict | None = None,
                    json_body: dict | None = None) -> dict:
        """用夸克客户端 UA 请求（大文件下载需要）"""
        import httpx as _hx
        p = dict(BASE_PARAMS)
        if params:
            p.update(params)
        url = f"{API}{path}"
        headers = self._headers()
        headers["User-Agent"] = CLIENT_UA

        def _do():
            with _hx.Client(timeout=30, follow_redirects=True) as c:
                if method == "GET":
                    return c.get(url, params=p, headers=headers)
                return c.post(url, params=p, json=json_body or {},
                              headers=headers)

        try:
            r = _request_with_retry(_do, f"{method} {path}")
        except _hx.HTTPError as e:
            raise DriveError("quark", f"网络错误: {e}")

        try:
            data = r.json()
        except Exception:
            raise DriveError("quark", f"返回非 JSON (HTTP {r.status_code})")

        self._absorb_puus(r)

        code = data.get("code")
        if code == 0:
            out = data.get("data")
            return out if out is not None else {}

        msg = data.get("message") or f"code={code}"
        if code in (31001, 401):
            raise AuthExpired("quark", f"登录态失效: {msg}")
        raise DriveError("quark", msg, code=code)

    # ---------- 认证 ----------
    def _fetch_nickname(self) -> str:
        ck = self._cookie()
        if not ck:
            return ""
        try:
            r = httpx.get("https://pan.quark.cn/account/info",
                          headers={"User-Agent": UA, "Cookie": ck,
                                   "Accept": "application/json, text/plain, */*"},
                          timeout=20, follow_redirects=True)
            d = r.json() or {}
            data = d.get("data") if isinstance(d.get("data"), dict) else d
            for k in ("nickname", "nick_name", "name"):
                v = data.get(k)
                if v:
                    return str(v).strip()
        except Exception:
            return ""
        return ""

    def login_status(self) -> dict:
        ck = self._cookie()
        if not ck:
            return {"ok": False, "account": None, "reason": "未登录"}
        try:
            d = self._req("GET", "/member")
            mt = str((d or {}).get("member_type") or "").upper()
            label = {"VIP": "VIP", "SUPER_VIP": "SVIP", "Z_VIP": "SVIP+",
                     "EXP_SVIP": "88VIP", "MINI_VIP": "迷你VIP"}.get(mt, "非会员")
            exp = (d or {}).get("super_vip_exp_at") or (d or {}).get("exp_svip_exp_at")
            return {"ok": True, "account": self._fetch_nickname() or "夸克账号",
                    "vip": {"label": label, "expire": self._fmt_expire(exp)}}
        except AuthExpired:
            return {"ok": False, "account": None, "reason": "登录已失效"}
        except Exception as e:
            return {"ok": False, "account": None, "reason": str(e)}

    def ensure_auth(self) -> None:
        if not self._cookie():
            raise AuthExpired("quark", "未登录，请先扫码登录")
        now = time.time()
        if now - getattr(self, "_auth_ok_at", 0) < 60:
            return
        with self._auth_lock:
            now = time.time()
            if now - getattr(self, "_auth_ok_at", 0) < 60:
                return
            try:
                self._req("GET", "/member")
                self._auth_ok_at = time.time()
            except AuthExpired:
                self._auth_ok_at = 0.0
                raise AuthExpired("quark", "登录已失效，请重新扫码")

    def set_cookie(self, cookie: str, account: str | None = None) -> None:
        d = self._acct_data()
        d["cookie"] = cookie
        d["account"] = account
        self._save_data(d)

    # ---------- 扫码登录（对齐 T3FAP drive.quark 实现）----------
    def create_qrcode(self) -> dict:
        """启动扫码登录：返回二维码 token / 扫码地址 / 图片地址。

        对齐 T3FAP：POST https://quark.uuxiao.cn/api/mini/generate
        该接口毫秒级返回，无需外部二维码生成服务。
        """
        req = urllib.request.Request(
            "https://quark.uuxiao.cn/api/mini/generate",
            headers={"User-Agent": UA},
        )
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
        except Exception as e:
            raise DriveError("quark", f"启动扫码登录失败：{e}")

        data = payload.get("data") or payload
        token = str(data.get("token") or "")
        request_id = str(data.get("request_id") or data.get("requestId") or "")
        if not token or not request_id:
            raise DriveError("quark", "扫码登录初始化失败，缺少 token 或 request_id")

        login_url = (
                "https://su.quark.cn/4_eMHBJ?token=" + urllib.parse.quote(token)
            + "&client_id=532&ssb=weblogin&uc_param_str="
            + "&uc_biz_str=S%3Acustom%7COPT%3ASAREA%400%7COPT%3AIMM%401"
        )
        qr_image = "https://quark.uuxiao.cn/qrcode/build?text=" + urllib.parse.quote(login_url)

        # 会话登记（request_id 必须保留，轮询时要带上）
        self._scan_sessions[token] = request_id
        return {
            "qr_token": token,
            "request_id": request_id,
            "login_url": login_url,
            "qr_image": qr_image,
            "status": "waiting",
            "message": "请使用夸克 App 扫码并在手机端确认登录。",
        }

    def poll_qrcode(self, qr_token: str) -> dict:
        """查询扫码状态：waiting / scanned / confirmed / expired / canceled"""
        request_id = self._scan_sessions.get(qr_token)
        if request_id is None:
            return {"status": "expired", "message": "扫码会话不存在，可能已过期。"}

        url = (
            "https://uop.quark.cn/cas/ajax/getServiceTicketByQrcodeToken?"
            + urllib.parse.urlencode({
                "client_id": "532",
                "v": "1.2",
                "token": qr_token,
                "request_id": request_id,
            })
        )
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
        except Exception as e:
            raise DriveError("quark", f"查询扫码状态失败：{e}")

        st = payload.get("status")
        members = (payload.get("data") or {}).get("members") or {}
        service_ticket = members.get("service_ticket") or ""

        if st == 2000000 and service_ticket:
            _log.warning("QUARK got service_ticket, exchanging...")
            cookie = self._exchange_ticket_for_cookie(service_ticket)
            if not cookie:
                _log.error("QUARK cookie exchange FAILED (empty)")
                return {"status": "waiting", "message": "扫码成功，但未获取到可用的 Cookie。"}
            _log.warning("QUARK cookie OK, len=%s", len(cookie))
            acct = self.login_status()
            self._scan_sessions.pop(qr_token, None)
            return {
                "status": "confirmed",
                "account": acct.get("account"),
                "message": "扫码登录成功。",
            }

        msg = str(payload.get("message") or payload.get("msg") or "")
        low = msg.lower()
        if "expired" in low or st in (50004005, 50004006):
            self._scan_sessions.pop(qr_token, None)
            return {"status": "expired", "message": "二维码已失效，请重新获取。"}
        if "cancel" in low or st in (50004007, 50004008):
            self._scan_sessions.pop(qr_token, None)
            return {"status": "canceled", "message": "扫码已取消。"}
        return {"status": "waiting", "raw_status": st, "message": msg or "等待扫码或手机端确认。"}

    def _exchange_ticket_for_cookie(self, service_ticket: str) -> str | None:
        """用 service_ticket 换取登录 cookie（带超时保护，绝不无限挂起）。

        对齐 T3FAP：参数是 st + lw=scan，用 CookieJar 走完整跳转。
        """
        import threading

        result = {"cookie": None, "names": [], "error": None}

        def _worker():
            try:
                jar = http.cookiejar.CookieJar()
                opener = urllib.request.build_opener(
                    urllib.request.HTTPCookieProcessor(jar)
                )
                url = (
                    "https://pan.quark.cn/account/info?"
                    + urllib.parse.urlencode({"st": service_ticket, "lw": "scan"})
                )
                req = urllib.request.Request(
                    url,
                    headers={"User-Agent": UA, "Referer": "https://pan.quark.cn/"},
                )
                with opener.open(req, timeout=12) as resp:
                    resp.read()
                result["names"] = [c.name for c in jar]
                result["cookie"] = "; ".join(f"{c.name}={c.value}" for c in jar)
            except Exception as e:
                result["error"] = f"{type(e).__name__}: {e}"

        th = threading.Thread(target=_worker, daemon=True)
        th.start()
        th.join(timeout=15)

        if th.is_alive():
            _log.error("QUARK cookie exchange TIMEOUT (>15s)")
            return None
        if result["error"]:
            _log.error("QUARK cookie exchange error: %s", result["error"])
            return None

        _log.warning("QUARK cookie jar: %s", result["names"])
        cookie = result["cookie"]
        if not cookie:
            return None

        # 立刻验证这套 cookie 是否真的可用
        ok = False
        try:
            status = self._verify_cookie(cookie)
            _log.warning("QUARK cookie verify: %s", status)
            ok = bool(status.get("ok"))
        except Exception as e:
            _log.error("QUARK cookie verify error: %s", e)

        if not ok:
            return None
        self.set_cookie(cookie)
        return cookie

    def _verify_cookie(self, cookie: str) -> dict:
        """用给定 cookie 调 member 接口，确认登录态真实可用"""
        try:
            with httpx.Client(timeout=12) as c:
                r = c.get(
                    f"{API}/member",
                    params=dict(BASE_PARAMS),
                    headers={
                        "User-Agent": UA,
                        "Cookie": cookie,
                        "Origin": "https://pan.quark.cn",
                        "Referer": "https://pan.quark.cn/",
                    },
                )
            d = r.json()
            if d.get("code") == 0:
                data = d.get("data") or {}
                return {"ok": True, "account": data.get("nickname") or data.get("nick_name")}
            return {"ok": False, "code": d.get("code"), "message": d.get("message")}
        except Exception as e:
            return {"ok": False, "message": str(e)}

    # ---------- 读 ----------
    def list_dir(self, folder_id: str) -> list:
        self.ensure_auth()
        fid = folder_id or "0"
        out = []
        page = 1
        page_size = 100
        while True:
            d = self._req("GET", "/file/sort", params={
                "pdir_fid": fid,
                "_page": page,
                "_size": page_size,
                "_fetch_total": 1,
                "_sort": "file_type:asc,file_name:asc",
            })
            lst = d.get("list") or []
            for x in lst:
                out.append({
                    "id": x.get("fid"),
                    "name": x.get("file_name"),
                    "size": int(x.get("size") or 0),
                    "is_dir": bool(x.get("dir")),
                    "mtime": int(x.get("updated_at") or 0),
                    "format": x.get("format_type") or "",
                })
            # 与分享目录同理：/file/sort 现在也不返回 metadata._total，
            # 不能再拿 total 判断结束，否则超过一页的目录会被截断。
            meta = d.get("metadata") or {}
            total = int(meta.get("_total") or 0)
            if not lst:
                break
            if total and len(out) >= total:
                break
            if len(lst) < page_size:
                break
            if page >= 100:
                _log.warning("quark 目录超过 100 页，已截断: %s", fid)
                break
            page += 1
        return out

    # ---------- 搜索 ----------
    def _dir_meta(self, folder_id: str) -> dict:
        fid = str(folder_id or "0")
        if fid in self._dir_cache:
            return self._dir_cache[fid]
        try:
            d = self._req("GET", "/file/info", params={"fid": fid})
        except Exception:
            return {}
        meta = d if isinstance(d, dict) else {}
        if meta:
            if len(self._dir_cache) >= 2000:
                self._dir_cache.clear()
            self._dir_cache[fid] = meta
        return meta

    def _rel_path(self, parent_id: str, stop_id: str, name: str):
        chain, cur, seen = [], str(parent_id or "0"), set()
        stop = str(stop_id or "0")
        while cur and cur != stop and cur != "0" and cur not in seen:
            seen.add(cur)
            meta = self._dir_meta(cur)
            if not meta:
                break
            chain.append({
                "id": cur,
                "name": meta.get("file_name") or "",
                "parent_id": str(meta.get("pdir_fid") or "0"),
            })
            cur = chain[-1]["parent_id"]
        chain.reverse()
        rel = "/" + "/".join([c["name"] for c in chain if c["name"]] + [name])
        return chain, rel

    def _search_raw(self, kw: str, page: int, limit: int) -> dict:
        return self._req("GET", "/file/search", params={
            "pr": "ucpro", "fr": "pc", "uc_param_str": "",
            "q": kw, "_page": page, "_size": limit, "_fetch_total": 1,
            "_sort": "file_type:asc,updated_at:desc",
        })

    @staticmethod
    def _search_item(x: dict) -> dict | None:
        fid = x.get("fid")
        if not fid:
            return None
        return {
            "id": str(fid),
            "name": x.get("file_name") or "",
            "size": int(x.get("size") or 0),
            "is_dir": bool(x.get("dir")),
            "mtime": int(x.get("l_updated_at") or x.get("updated_at") or 0),
            "format": x.get("format_type") or "",
            "parent_id": str(x.get("pdir_fid") or "0"),
            "rel_path": "",
            "parents": [],
        }

    def search(self, keyword: str, folder_id: str = "0",
               page: int = 1, limit: int = 100,
               scope: str = "current", cursor: str = "") -> dict:
        kw = (keyword or "").strip()
        page = max(1, int(page or 1))
        limit = min(100, max(1, int(limit or 100)))
        if not kw:
            return {"items": [], "total": 0, "page": page,
                    "has_more": False, "next_cursor": ""}
        current = str(folder_id or "0")

        # 夸克接口只有全盘搜索，没有目录参数。
        if scope == "all":
            d = self._search_raw(kw, page, limit)
            lst = d.get("list") or []
            out = []
            for x in lst:
                item = self._search_item(x)
                if not item:
                    continue
                parents, rel = self._rel_path(item["parent_id"], "0",
                                              item["name"])
                item["parents"] = parents
                item["rel_path"] = rel
                if str(item["id"]) == current:
                    continue
                out.append(item)
            return {
                "items": out,
                "total": len(out),
                "page": page,
                "has_more": len(lst) >= limit,
                "next_cursor": "",
            }

        # 当前目录：接口只能全盘，后端按父链过滤。最多连续拉 3 页原始结果，
        # 避免当前目录结果稀疏时一次请求拖太久；返回 next_cursor 记录原始页码。
        start_page = int(cursor) if str(cursor or "").isdigit() else page
        raw_page = max(1, start_page)
        out, scanned, has_more = [], 0, False
        while scanned < 3:
            d = self._search_raw(kw, raw_page, limit)
            lst = d.get("list") or []
            for x in lst:
                item = self._search_item(x)
                if not item:
                    continue
                pid = item["parent_id"]
                parents, rel = self._rel_path(pid, "0", item["name"])
                if current not in ("", "0"):
                    in_scope = (pid == current or
                                any(str(p.get("id")) == current
                                    for p in parents))
                    if not in_scope:
                        continue
                if str(item["id"]) == current:
                    continue
                item["parents"] = parents
                item["rel_path"] = rel
                out.append(item)
            scanned += 1
            raw_page += 1
            has_more = len(lst) >= limit
            if not has_more:
                break

        return {
            "items": out,
            "total": len(out),
            "page": page,
            "has_more": has_more,
            "next_cursor": str(raw_page) if has_more else "",
        }

    def get_download_url(self, file_id: str) -> str:
        """夸克取直链。

        /file/download 返回的 data 可能是 list（直接给 URL 列表），
        也可能是 dict（含 download_url 字段），两种都要兼容。
        """
        self.ensure_auth()
        # 大文件必须用夸克客户端 UA，否则服务端返回 download file size limit
        d = self._req_client("POST", "/file/download", json_body={"fids": [file_id]})

        # 结构：[{fid, file_name, size, download_url, ...}, ...]
        items = d if isinstance(d, list) else []
        if not items and isinstance(d, dict):
            items = d.get("download_url") or d.get("download_urls") or []
            if isinstance(items, str):
                return items

        if not items:
            raise DriveError("quark", "未取得下载直链")

        first = items[0]
        if isinstance(first, str):
            return first
        url = (first.get("download_url") or first.get("downloadUrl")
               or first.get("url") or "")
        if not url:
            raise DriveError("quark", "未取得下载直链")
        return url

    def get_file_name(self, file_id: str) -> str:
        """取文件名（代理由此设置 Content-Disposition，保证存盘带后缀）"""
        try:
            d = self._req("GET", "/file/info", params={"fid": file_id})
            return d.get("file_name") or ""
        except Exception:
            return ""

    def get_file_size(self, file_id: str) -> int:
        """取文件大小（字节），用于判断走直连还是容器转发"""
        try:
            d = self._req("GET", "/file/info", params={"fid": file_id})
            return int(d.get("size") or 0)
        except Exception:
            return 0

    def download_user_agent(self) -> str:
        """读 CDN 时必须用的客户端 UA"""
        return CLIENT_UA

    def download_headers(self) -> dict:
        """读 CDN 时需要的附加头（对齐 T3FAP）

        CDN 校验三件套：Cookie + Referer（不带末尾斜杠）+ 客户端 UA。
        缺任一都会返回 412 Precondition Failed。
        """
        h = {}
        # 必须用带 __puus 的最新 cookie，否则 CDN 回调校验报 auth miss
        ck = self._fresh_cookie()
        if ck:
            h["Cookie"] = ck
        h["Referer"] = "https://pan.quark.cn"
        return h


    # ---------- 写操作（P9） ----------
    def mkdir(self, parent_id: str, name: str) -> str:
        self.ensure_auth()
        d = self._req("POST", "/file", json_body={
            "pdir_fid": parent_id or "0",
            "file_name": name,
            "dir_path": "",
            "dir_init_lock": False,
        })
        # 夸克新建目录返回：{"finish": true, "fid": "..."}；fid 在顶层
        fid = d.get("fid") or d.get("id")
        if not fid:
            item = d.get("item") or {}
            fid = item.get("fid") or item.get("id")
        if not fid:
            raise DriveError("quark", "创建文件夹失败：未返回 fid")
        return str(fid)

    def rename(self, file_id: str, new_name: str) -> None:
        self.ensure_auth()
        self._req("POST", "/file/rename", json_body={
            "fid": file_id,
            "file_name": new_name,
        })

    def move(self, ids: list, target_id: str) -> None:
        """移动到目标目录

        关键：字段名是 filelist（不是 file_ids），对齐 T3FAP。
        传 file_ids 时夸克不认，会当成"未指定"，可能误操作整个目录。
        """
        self.ensure_auth()
        if not ids:
            raise DriveError("quark", "没有可移动的文件")
        d = self._req("POST", "/file/move", json_body={
            "action_type": 1,
            "exclude_fids": [],
            "filelist": list(ids),
            "to_pdir_fid": target_id or "0",
        })
        task_id = (d or {}).get("task_id")
        if task_id:
            self._wait_task(str(task_id))

    def copy(self, ids: list, target_id: str) -> None:
        """复制到目标目录（字段名同样是 filelist）"""
        self.ensure_auth()
        if not ids:
            raise DriveError("quark", "没有可复制的文件")
        d = self._req("POST", "/file/copy", json_body={
            "action_type": 1,
            "exclude_fids": [],
            "filelist": list(ids),
            "to_pdir_fid": target_id or "0",
        })
        task_id = (d or {}).get("task_id")
        if task_id:
            self._wait_task(str(task_id))

    def delete(self, ids: list, parent_id: str = "0") -> None:
        """进回收站，不做物理删除

        参数名必须是 filelist（不是 file_ids）！传 file_ids 时夸克不认，
        会当成"未指定要删哪些"，把整个目录下的内容一起删掉。
        parent_id 保留在签名里以统一接口，夸克删除不需要它。
        """
        self.ensure_auth()
        if not ids:
            raise DriveError("quark", "没有可删除的文件")
        d = self._req("POST", "/file/delete", json_body={
            "action_type": 2,
            "filelist": list(ids),
            "exclude_fids": [],
        })
        # 删除是异步任务，等它完成再返回，避免前端刷新时还看到文件
        task_id = (d or {}).get("task_id")
        if task_id:
            self._wait_task(str(task_id))

    # ---------- 我的分享 ----------
    def list_my_shares(self, page: int = 1, page_size: int = 50) -> dict:
        self.ensure_auth()
        n = min(100, max(1, int(page_size or 50)))
        p = max(1, int(page or 1))
        d = self._req("GET", "/share/mypage/detail", params={
            "_page": str(p), "_size": str(n), "_order_field": "created_at",
            "_order_type": "desc", "_fetch_total": "1", "_fetch_notify_follow": "1",
            "_filter": "all", "_share_type": "0,1",
        })
        items = []
        for x in (d.get("list") or []):
            sid = str(x.get("share_id") or "")
            pwd = str(x.get("pwd_id") or "")
            url = x.get("share_url") or (("https://pan.quark.cn/s/" + pwd) if pwd else "")
            if not sid and not url:
                continue
            items.append({
                "id": sid or pwd, "name": x.get("title") or x.get("first_file_name") or "",
                "url": url, "access_code": x.get("passcode") or "",
                "target_id": str(x.get("first_fid") or (x.get("first_file") or {}).get("fid") or ""),
                "expire_desc": "永久" if int(x.get("expired_type") or 1) == 1 else ("有效期类型 " + str(x.get("expired_type"))),
                "created_at": int(x.get("created_at") or x.get("updated_at") or 0),
                "state": "正常",
            })
        meta = d.get("metadata") or {}
        total = int(meta.get("_total") or meta.get("total") or len(items))
        return {"items": items, "total": total, "page": p, "page_size": n, "has_more": p * n < total}

    def create_share(self, file_id: str, name: str = "", expire_days: int = 0,
                     access_mode: str = "none", access_code: str = "",
                     guest_fill: bool = False, free_extract: bool = True,
                     paid: bool = False, pay_amount: float = 0,
                     resource_desc: str = "",
                     auto_fill_code: bool = False) -> dict:
        if paid:
            raise DriveError("quark", "夸克暂不支持付费提取分享")
        self.ensure_auth()
        import random, string
        days = int(expire_days or 0)
        exp_type = 1 if days <= 0 else (2 if days <= 1 else (3 if days <= 7 else (4 if days <= 30 else (5 if days <= 60 else (6 if days <= 100 else 7)))))
        pwd = (access_code or "").strip()
        if access_mode == "random" and not pwd:
            pwd = "".join(random.choice(string.ascii_lowercase + string.digits) for _ in range(4))
        body = {"fid_list": [str(file_id)], "title": (name or "")[:100],
                "url_type": 2 if access_mode != "none" else 1, "expired_type": exp_type}
        if pwd:
            body["passcode"] = pwd
        d = self._req("POST", "/share", json_body=body)
        share_id = str(d.get("share_id") or "")
        task_id = str(d.get("task_id") or "")
        if task_id and not share_id:
            import time as _t
            deadline = _t.time() + 20
            while _t.time() < deadline:
                t = self._req("GET", "/task", params={"task_id": task_id, "retry_index": 0})
                if t.get("status") == 2:
                    share_id = str(t.get("share_id") or "")
                    break
                if t.get("status") == 3:
                    raise DriveError("quark", t.get("message") or "创建分享失败")
                _t.sleep(0.4)
        if not share_id:
            raise DriveError("quark", "创建分享失败：未返回分享 ID")
        # 从我的分享列表补取 share_url / passcode
        for item in (self.list_my_shares(1, 20).get("items") or []):
            if str(item.get("id")) == share_id or (name and item.get("name") == name):
                return {"id": share_id, "url": item.get("url") or "",
                        "access_code": item.get("access_code") or pwd,
                        "expire_desc": "永久" if days <= 0 else (str(days) + "天")}
        raise DriveError("quark", "分享已创建但未取得链接，请到分享页刷新查看")

    def cancel_shares(self, ids: list) -> dict:
        self.ensure_auth()
        vals = [str(x) for x in (ids or []) if str(x)]
        if not vals:
            raise DriveError("quark", "请选择要取消的分享")
        self._req("POST", "/share/delete", json_body={"share_ids": vals})
        return {"count": len(vals)}

    # ---------- 回收站 ----------
    def list_trash(self, page: int = 1, page_size: int = 50) -> dict:
        self.ensure_auth()
        p = max(1, int(page or 1))
        n = min(100, max(1, int(page_size or 50)))
        d = self._req("GET", "/file/recycle/list", params={
            "_page": str(p), "_size": str(n), "_fetch_total": "1",
            "_sort": "deleted_at:desc",
        })
        items = []
        for x in (d.get("list") or []):
            if not isinstance(x, dict):
                continue
            fid = x.get("fid") or ""
            rid = x.get("record_id") or ""
            if not fid and not rid:
                continue
            items.append({
                "id": str(rid or fid),
                "fid": str(fid),
                "name": x.get("file_name") or "",
                "is_dir": bool(x.get("dir") is True or x.get("file_type") == 0),
                "size": int(x.get("size") or 0),
                "deleted_at": int(x.get("deleted_at") or x.get("updated_at") or 0),
            })
        meta = d.get("metadata") or {}
        total = int(meta.get("total") or len(items))
        return {"items": items, "total": total, "page": p, "page_size": n,
                "has_more": len(items) >= n, "can_restore": False}

    def restore_trash(self, ids: list) -> dict:
        raise NotImplementedError("夸克暂不支持回收站还原")

    def purge_trash(self, ids: list) -> dict:
        self.ensure_auth()
        rids = [str(x) for x in (ids or []) if str(x)]
        if not rids:
            raise DriveError("quark", "请选择要彻底删除的项目")
        self._req("POST", "/file/recycle/remove", json_body={
            "select_mode": 2, "record_list": rids,
        })
        return {"count": len(rids)}

    def empty_trash(self) -> dict:
        total = 0
        # 删除后条目会前移，必须每次重新取第 1 页，不能边删边翻页
        for _ in range(2000):
            d = self.list_trash(1, 100)
            ids = [x["id"] for x in d.get("items") or []]
            if not ids:
                break
            total += self.purge_trash(ids).get("count", 0)
        return {"count": total}

    def _wait_task(self, task_id: str, timeout: float = 60.0) -> bool:
        """轮询夸克异步任务直到完成"""
        import time as _t
        deadline = _t.time() + timeout
        while _t.time() < deadline:
            try:
                d = self._req("GET", "/task", params={"task_id": task_id,
                                                      "retry_index": 0})
            except Exception as e:
                raise DriveError("quark", f"查询异步任务失败：{e}")
            status = d.get("status")
            if status == 2:          # 已完成
                return True
            if status == 3:          # 失败
                msg = d.get("message") or "任务失败"
                raise DriveError("quark", f"任务失败: {msg}")
            _t.sleep(0.4)
        raise DriveError("quark", "异步任务超时，请稍后刷新确认结果")

    def wait_task(self, task_id: str, timeout: float = 60.0) -> bool:
        return self._wait_task(str(task_id), timeout=timeout)

    def query_task(self, task_id: str, timeout: float = 600.0) -> dict:
        """轮询异步任务，返回 data（含 save_as.save_as_top_fids）。

        对齐 T3FAP：save_as_top_fids 的顺序与本次提交的 fid_list 一致。
        """
        import time as _t
        retry = 0
        deadline = _t.time() + timeout
        while _t.time() < deadline:
            d = self._req("GET", "/task", params={"task_id": str(task_id),
                                                  "retry_index": retry})
            status = d.get("status")
            if status == 2:
                return d
            if status == 3:
                raise DriveError("quark", f"任务失败: {d.get('message') or ''}")
            retry += 1
            _t.sleep(0.5)
        raise DriveError("quark", f"等待任务超时: {task_id}")

    # ---------------- 云解压（archive） ----------------
    def archive_right_times(self, fid: str) -> dict:
        """查指定压缩包还能不能解压（今日次数/会员权限）。"""
        return self._req("GET", "/archive/right_times",
                         params={"fid": str(fid)})

    def preview_archive(self, fid: str, pwd: str = "", page: int = 1,
                        size: int = 100) -> dict:
        """读压缩包内文件清单（单页）。"""
        return self._req("POST", "/archive/preview_tree", json_body={
            "fid": str(fid), "path_no": "0", "pwd": pwd or "",
            "remember_pwd": False,
            "_page": str(int(page)), "_size": int(size)})

    def preview_archive_all(self, fid: str, pwd: str = "",
                            max_files: int = 5000) -> dict:
        """翻页读完整包内清单，返回 {files, total, archive_id}。"""
        files = []
        total = 0
        archive_id = ""
        page = 1
        size = 100
        while len(files) < max_files:
            d = self.preview_archive(fid, pwd, page, size) or {}
            archive_id = d.get("archive_id") or archive_id
            try:
                total = int(d.get("total_file_count") or 0) or total
            except Exception:
                pass
            part = d.get("file_list") or []
            if not part:
                break
            files.extend(part)
            if total and len(files) >= total:
                break
            if len(part) < size:
                break
            page += 1
        return {"files": files[:max_files], "total": total,
                "archive_id": archive_id}

    def unarchive(self, fid: str, to_pdir_fid: str, pwd: str = "",
                  path_no_list=None) -> str:
        """提交云解压到指定目录，返回 task_id。"""
        pn = list(path_no_list or ["0"])
        d = self._req("POST", "/archive/unarchive", json_body={
            "fid": str(fid), "pwd": pwd or "", "select_mode": 2,
            "path_no_list": pn, "curr_path_no": str(pn[0]),
            "remember_pwd": False, "conflict_mode": 3, "suffix_type": 0,
            "to_pdir_fid": str(to_pdir_fid)})
        tid = str((d or {}).get("task_id") or "")
        if not tid:
            raise DriveError("quark", "解压任务提交失败：未返回 task_id")
        return tid

    def wait_archive_task(self, task_id: str, timeout: float = 1800.0,
                          on_progress=None) -> dict:
        """轮询解压任务，返回最终 data（含 unarchive_result）。

        解压大包是分钟级任务，所以单独写一个带进度回调的版本，
        而不复用 query_task（它没有中间进度）。
        """
        import time as _t
        retry = 0
        deadline = _t.time() + timeout
        while _t.time() < deadline:
            d = self._req("GET", "/task", params={
                "task_id": str(task_id), "retry_index": retry})
            status = d.get("status")
            if status == 2:
                return d
            if status == 3:
                raise DriveError(
                    "quark", "解压任务失败：%s" % (d.get("message") or ""))
            if on_progress:
                try:
                    on_progress(int(d.get("progress") or 0))
                except Exception:
                    pass
            retry += 1
            _t.sleep(1.0)
        raise DriveError(
            "quark", "解压任务超时（%.0f 分钟），请稍后在网盘确认"
            % (timeout / 60))

    @staticmethod
    def parse_share_url(url: str) -> str:
        """从分享链接提取 pwd_id（分享 ID）"""
        import re
        m = re.search(r"/s/([A-Za-z0-9_-]+)", url or "")
        if not m:
            raise DriveError("quark", "夸克分享链接无效")
        return m.group(1)

    def resolve_share(self, url: str, code: str = "") -> dict:
        """解析分享链接 + 提取码，返回 share_ctx"""
        self.ensure_auth()
        pwd_id = self.parse_share_url(url)
        passcode = (code or "").strip().upper()
        d = self._req("POST", "/share/sharepage/token", json_body={
            "pwd_id": pwd_id,
            "passcode": passcode,
        })
        stoken = d.get("stoken") or ""
        if not stoken:
            raise DriveError("quark", "解析分享链接失败：未返回 stoken（提取码可能错误）")
        self._ensure_share_available(pwd_id, stoken)
        return {
            "drive": "quark",
            "pwd_id": pwd_id,
            "stoken": stoken,
            "passcode": passcode,
            "share_url": url,
        }

    def _ensure_share_available(self, pwd_id: str, stoken: str):
        """token 只能证明分享 ID 还存在：内容被屏蔽/和谐/删除时仍会返回 token。

        转存前先查一次 detail 的分享状态，避免把已失效的分享当成可用，
        导致任务扫到 0 个文件却不报「分享失效」。
        """
        try:
            d = self._req("GET", "/share/sharepage/detail", params={
                "pwd_id": pwd_id,
                "stoken": stoken,
                "pdir_fid": "0",
                "force": 0,
                "fid_token": "",
                "_page": 1,
                "_size": 50,
                "_fetch_banner": 0,
                "_fetch_share": 1,
                "_fetch_total": 1,
                "_sort": "file_type:asc,updated_at:desc",
                "_is_hl": 0,
                "ver": 2,
            })
        except AuthExpired:
            raise
        except DriveError as e:
            msg = str(e)
            # detail 对已失效分享常回「文件不存在」/「分享不存在」等，统一成分享失效
            if any(k in msg for k in ("不存在", "分享", "无效", "删除")):
                raise DriveError("quark", f"分享已失效或不可访问：{msg}")
            raise
        share = d.get("share") or {}
        status = share.get("status")
        if status not in (None, 1):
            raise DriveError("quark", f"分享已被屏蔽或删除（status={status}）")
        if not (d.get("list") or []):
            raise DriveError("quark", "分享内容为空或已被删除")
        if not share_list_has_content(d.get("list")):
            raise DriveError("quark", "分享内容为空（只有空文件夹）")

    def list_share(self, share_ctx: dict, folder_id: str = "0") -> dict:
        """浏览分享目录（分页，对齐 T3FAP get_detail）"""
        self.ensure_auth()
        pwd_id = share_ctx.get("pwd_id") or ""
        stoken = share_ctx.get("stoken") or ""
        fid = folder_id or "0"
        items = []
        title = ""
        page = 1
        page_size = 50
        while True:
            d = self._req("GET", "/share/sharepage/detail", params={
                "pwd_id": pwd_id,
                "stoken": stoken,
                "pdir_fid": fid,
                "force": 0,
                "fid_token": "",
                "_page": page,
                "_size": page_size,
                "_fetch_banner": 0,
                "_fetch_share": 0,
                "_fetch_total": 1,
                "_sort": "file_type:asc,updated_at:desc",
                "_is_hl": 0,
                "ver": 2,
            })
            share = d.get("share")
            if isinstance(share, dict) and not title:
                title = share.get("title") or ""
            lst = d.get("list") or []
            for x in lst:
                items.append({
                    "id": x.get("fid"),
                    "name": x.get("file_name") or "",
                    "size": int(x.get("size") or 0),
                    "is_dir": bool(x.get("dir")),
                    "mtime": int(x.get("updated_at") or 0),
                    "share_fid_token": x.get("share_fid_token") or "",
                })
            # 夸克新版分享接口已不再返回 metadata._total（值为 0/缺失），
            # 旧逻辑 len(items) >= total 会在第一页就成立，导致 50 条截断。
            # 改为按「本页是否满页」判断是否还有下一页，total 只作为可选优化。
            meta = d.get("metadata") or {}
            total = int(meta.get("_total") or 0)
            if not lst:
                break
            if total and len(items) >= total:
                break
            if len(lst) < page_size:
                break
            if page >= 100:
                _log.warning("quark 分享目录超过 100 页，已截断: %s", fid)
                break
            page += 1
        return {"folder_id": fid, "items": items, "title": title}

    def save_share(self, share_ctx: dict, ids: list, target_id: str = "0") -> dict:
        """转存分享内容到自己的网盘

        ids: [{"fid":..., "share_fid_token":...}]
        """
        self.ensure_auth()
        if not ids:
            raise DriveError("quark", "没有可转存的分享内容")
        fids, tokens = [], []
        for it in ids:
            if isinstance(it, dict):
                f = it.get("fid") or it.get("id")
                tok = it.get("share_fid_token") or ""
            else:
                f, tok = it, ""
            if not f or not tok:
                raise DriveError("quark", "分享条目缺少 fid 或 share_fid_token")
            fids.append(f)
            tokens.append(tok)
        d = self._req("POST", "/share/sharepage/save", json_body={
            "fid_list": fids,
            "fid_token_list": tokens,
            "to_pdir_fid": target_id or "0",
            "pwd_id": share_ctx.get("pwd_id") or "",
            "stoken": share_ctx.get("stoken") or "",
            "pdir_fid": "0",
            "scene": "link",
        })
        task_id = d.get("task_id") or ""
        return {"ok": True, "task_id": task_id,
                "saved": len(fids), "target_id": target_id or "0"}


    # ---------- 上传（P8） ----------
    OSS_UA = "aliyun-sdk-js/1.0.0 Chrome 144.0.0.0 on Windows 10 64-bit"
    PART_DEFAULT = 4194304
    PARALLEL_PIECES = 1       # 分片 PUT 必须按 partNumber 顺序（服务端校验）
    AUTH_PREFETCH = 3         # 签名预取流水线深度
    # 分片大小：0 = 用服务端 pre.metadata.part_size（当前实测 10MB）
    # 想实验不同分片时改成字节数，例如 20MB=20971520、32MB=33554432
    # 实测 32MB 相比 10MB 只快 3%（21.63 vs 20.96 MB/s），默认不启用
    FORCE_PART_SIZE = 0

    def _oss_canonical(self, method, md5, ctype, date, oss_headers, resource):
        """OSS V1 签名待签串：所有 x-oss-* 头按字典序"""
        lines = [method.upper(), md5 or "", ctype or "", date]
        for k in sorted(oss_headers):
            lines.append(k + ":" + str(oss_headers[k]).strip())
        lines.append(resource)
        return "\n".join(lines)

    def _upload_auth(self, pre: dict, auth_meta: str) -> str:
        d = self._req("POST", "/file/upload/auth", json_body={
            "auth_info": str(pre.get("auth_info") or ""),
            "auth_meta": auth_meta,
            "task_id": str(pre.get("task_id") or ""),
        })
        key = d.get("auth_key") or ""
        if not key:
            raise DriveError("quark", "夸克上传未返回 auth_key")
        return key

    def _abort_multipart(self, pre: dict, mime: str):
        """取消/失败时主动终止夸克上传任务，清理未完成的 multipart 分片。"""
        import httpx
        from email.utils import formatdate
        task_id = str(pre.get("task_id") or "")
        if task_id:
            # 夸克自己的 abort 接口比 OSS DELETE 签名可靠，优先使用。
            self._req("POST", "/file/upload/abort",
                      json_body={"task_id": task_id})
            print(f"[quark] 已终止未完成上传 task={task_id[:12]}", flush=True)
            return
        obj = str(pre.get("obj_key") or "")
        bucket = str(pre.get("bucket") or "")
        upid = str(pre.get("upload_id") or "")
        upload_url = str(pre.get("upload_url") or "")
        if not (obj and bucket and upid and upload_url):
            return
        host = upload_url[7:] if upload_url.startswith("http://") else upload_url[8:]
        url = "https://" + bucket + "." + host.rstrip("/") + "/" + obj
        t = formatdate(usegmt=True)
        auth_meta = ("DELETE\n\n\n" + t +
                     "\nx-oss-date:" + t +
                     "\nx-oss-user-agent:" + self.OSS_UA +
                     "\n/" + bucket + "/" + obj + "?uploadId=" + upid)
        key = self._upload_auth(pre, auth_meta)
        r = httpx.delete(url + "?uploadId=" + upid, headers={
            "Authorization": key,
            "Referer": "https://pan.quark.cn/",
            "x-oss-date": t,
            "x-oss-user-agent": self.OSS_UA,
        }, timeout=15)
        if r.status_code not in (200, 204, 404):
            raise DriveError("quark",
                             f"AbortMultipart 失败: HTTP {r.status_code} {r.text[:300]}")
        print(f"[quark] 已清理未完成分片 {obj} uploadId={upid[:12]}", flush=True)

    def abort_multipart_state(self, state: dict):
        """启动清理：用持久化的 pre 信息重试 Abort。"""
        if not isinstance(state, dict):
            return
        pre = {
            "obj_key": state.get("obj_key") or "",
            "bucket": state.get("bucket") or "",
            "upload_id": state.get("upload_id") or "",
            "upload_url": state.get("upload_url") or "",
            "task_id": state.get("task_id") or "",
            "auth_info": state.get("auth_info") or "",
        }
        self._abort_multipart(pre, state.get("mime") or "application/octet-stream")

    def resume_upload(self, state, local_path: str, on_progress=None,
                      on_bytes=None, before_bytes=None, should_cancel=None,
                      should_abort=None, on_multipart=None, on_part=None) -> str:
        """从持久化的 multipart 状态继续上传（暂停/进程重启后）。"""
        import base64
        import hashlib
        import json as _json
        import mimetypes
        import time as _t
        from email.utils import formatdate
        from pathlib import Path
        import httpx

        path = Path(local_path)
        if not path.is_file():
            raise ResumeInvalid("源文件不存在")
        size = path.stat().st_size
        mtime_ns = path.stat().st_mtime_ns
        pre = (state or {}).get("pre") or {}
        if not isinstance(pre, dict) or not pre.get("task_id") or not pre.get("upload_id"):
            raise ResumeInvalid("缺少 multipart 会话")
        if int(state.get("size") or -1) != size or state.get("mtime_ns") != mtime_ns:
            try:
                self._abort_multipart(pre, state.get("mime") or "application/octet-stream")
            except Exception:
                pass
            if on_multipart:
                on_multipart(None)
            raise ResumeInvalid("源文件已变化")

        obj = str(pre.get("obj_key") or "")
        bucket = str(pre.get("bucket") or "")
        upid = str(pre.get("upload_id") or "")
        upload_url = str(pre.get("upload_url") or "")
        if not (obj and bucket and upid and upload_url):
            raise ResumeInvalid("缺少 OSS 信息")
        mime = state.get("mime") or mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        part_size = int(state.get("part_size") or self.PART_DEFAULT)
        nums = max(1, int(state.get("nums") or ((size + part_size - 1) // part_size)))
        host = upload_url[7:] if upload_url.startswith("http://") else upload_url[8:]
        obj_url = "https://" + bucket + "." + host.rstrip("/") + "/" + obj
        etag_map = {int(k): str(v) for k, v in (state.get("parts") or {}).items()}
        etag_map = {k: v for k, v in etag_map.items() if 1 <= k <= nums and v}

        _abort_done = [False]
        def _clear_mp():
            if on_multipart:
                try:
                    on_multipart(None)
                except Exception:
                    pass
        def _check_cancel():
            if should_cancel and should_cancel():
                if should_abort and should_abort() and not _abort_done[0]:
                    _abort_done[0] = True
                    try:
                        self._abort_multipart(pre, mime)
                    except Exception:
                        pass
                    _clear_mp()
                raise DriveError("quark", "上传已取消")
        def _abort_now():
            if _abort_done[0]:
                return
            _abort_done[0] = True
            ok = False
            try:
                self._abort_multipart(pre, mime)
                ok = True
            except Exception as e:
                print(f"[quark] AbortMultipart 失败: {e}", flush=True)
            if ok:
                _clear_mp()

        state["parts"] = etag_map
        if on_multipart:
            try:
                on_multipart(state)
            except Exception:
                pass
        client = httpx.Client(limits=httpx.Limits(max_connections=4,
                                                   max_keepalive_connections=4),
                              timeout=300)
        try:
            _check_cancel()
            done = len(etag_map)
            if on_progress and nums:
                on_progress(round(20.0 + 75.0 * done / nums, 2))
            for i in range(1, nums + 1):
                if i in etag_map:
                    continue
                _check_cancel()
                last = None
                etag = ""
                for attempt in range(3):
                    try:
                        _check_cancel()
                        t = formatdate(usegmt=True)
                        auth_meta = ("PUT\n\n" + mime + "\n" + t +
                                     "\nx-oss-date:" + t +
                                     "\nx-oss-user-agent:" + self.OSS_UA +
                                     "\n/" + bucket + "/" + obj +
                                     "?partNumber=" + str(i) + "&uploadId=" + upid)
                        key = self._upload_auth(pre, auth_meta)
                        with open(path, "rb") as pf:
                            pf.seek((i - 1) * part_size)
                            chunk = pf.read(part_size)
                        if before_bytes:
                            before_bytes(len(chunk))
                        _check_cancel()
                        _t0 = _t.time()
                        rr = client.put(
                            obj_url + "?partNumber=" + str(i) + "&uploadId=" + upid,
                            content=chunk,
                            headers={
                                "Authorization": key,
                                "Content-Type": mime,
                                "Referer": "https://pan.quark.cn/",
                                "x-oss-date": t,
                                "x-oss-user-agent": self.OSS_UA,
                            })
                        _elapsed = _t.time() - _t0
                        if rr.status_code != 200:
                            raise DriveError("quark",
                                             f"上传分片 {i} 失败: HTTP {rr.status_code}")
                        if on_part:
                            try:
                                on_part(len(chunk), _elapsed)
                            except Exception:
                                pass
                        etag = (rr.headers.get("etag") or "").strip(chr(34))
                        break
                    except Exception as e:
                        last = e
                        if attempt < 2:
                            _t.sleep(attempt + 1)
                if not etag:
                    raise last or DriveError("quark", f"上传分片 {i} 失败")
                etag_map[i] = etag
                state["parts"] = etag_map
                if on_multipart:
                    try:
                        on_multipart(state)
                    except Exception:
                        pass
                done = len(etag_map)
                if on_progress:
                    on_progress(round(20.0 + 75.0 * done / nums, 2))
            if len(etag_map) != nums:
                raise DriveError("quark", "续传分片不完整")
            _check_cancel()
            body = ('<?xml version="1.0" encoding="UTF-8"?>\n<CompleteMultipartUpload>\n' +
                    "".join("<Part>\n<PartNumber>" + str(i + 1) + "</PartNumber>\n<ETag>" +
                            etag_map[i + 1] + "</ETag>\n</Part>\n" for i in range(nums)) +
                    "</CompleteMultipartUpload>")
            cmd5 = base64.b64encode(hashlib.md5(body.encode()).digest()).decode()
            cb = base64.b64encode(_json.dumps(pre.get("callback") or {},
                                              ensure_ascii=False).encode()).decode()
            t2 = formatdate(usegmt=True)
            am2 = ("POST\n" + cmd5 + "\napplication/xml\n" + t2 +
                   "\nx-oss-callback:" + cb +
                   "\nx-oss-date:" + t2 +
                   "\nx-oss-user-agent:" + self.OSS_UA +
                   "\n/" + bucket + "/" + obj + "?uploadId=" + upid)
            key2 = self._upload_auth(pre, am2)
            r2 = httpx.post(obj_url + "?uploadId=" + upid, content=body.encode(),
                            headers={"Authorization": key2, "Content-MD5": cmd5,
                                     "Content-Type": "application/xml",
                                     "Referer": "https://pan.quark.cn/",
                                     "x-oss-callback": cb, "x-oss-date": t2,
                                     "x-oss-user-agent": self.OSS_UA},
                            timeout=300)
            if r2.status_code != 200:
                raise DriveError("quark", f"完成分片失败: HTTP {r2.status_code} {r2.text[:200]}")
            _check_cancel()
            fd = self._req("POST", "/file/upload/finish", json_body={
                "obj_key": obj, "task_id": str(pre.get("task_id") or "")})
            _t.sleep(1.0)
            fid = ""
            fin = (fd or {}).get("finish")
            if isinstance(fin, dict):
                fid = str(fin.get("fid") or "")
            if not fid:
                fid = str((fd or {}).get("fid") or "")
            if not fid:
                try:
                    for it in self.list_dir(pre.get("pdir_fid") or "0"):
                        if it.get("name") == path.name:
                            fid = str(it.get("id") or "")
                            break
                except Exception:
                    pass
            if not fid:
                raise DriveError("quark", "上传完成但未返回 fid")
            _abort_done[0] = True
            _clear_mp()
            if on_progress:
                on_progress(100.0)
            return fid
        except Exception:
            if should_abort and should_abort():
                _abort_now()
            raise
        finally:
            try:
                client.close()
            except Exception:
                pass

    def probe_instant(self, local_path: str, parent_id: str,
                      md5: str = "", sha1: str = ""):
        """只执行 pre + update/hash 判断秒传，不传文件数据。"""
        from pathlib import Path

        path = Path(local_path)
        if not path.is_file() or not md5 or not sha1:
            return None
        return self.probe_instant_by_hash(parent_id, path.name,
                                          path.stat().st_size, md5, sha1)

    def probe_instant_by_hash(self, parent_id: str, name: str, size: int,
                              md5: str = "", sha1: str = "", on_hit=None):
        """凭 MD5 + SHA1 直接申请秒传；夸克两者缺一不可。"""
        import mimetypes
        import time as _t

        if not name or not md5 or not sha1:
            return None
        self.ensure_auth()
        mime = mimetypes.guess_type(name)[0] or "application/octet-stream"
        now_ms = int(_t.time() * 1000)
        try:
            pre = self._req("POST", "/file/upload/pre", json_body={
                "ccp_hash_update": True,
                "dir_name": "",
                "file_name": name,
                "format_type": mime,
                "l_created_at": now_ms,
                "l_updated_at": now_ms,
                "pdir_fid": parent_id or "0",
                "size": int(size),
            })
        except Exception:
            return None
        if pre.get("finish") and pre.get("fid"):
            if on_hit:
                try:
                    on_hit()
                except Exception:
                    pass
            return str(pre["fid"])
        task_id = str(pre.get("task_id") or "")
        if not task_id:
            return None
        try:
            hd = self._req("POST", "/file/update/hash", json_body={
                "md5": md5, "sha1": sha1, "task_id": task_id})
        except Exception:
            return None
        hd = hd or {}
        if hd.get("finish"):
            fid = hd.get("fid")
            if isinstance(fid, dict):
                fid = fid.get("fid")
            if fid and on_hit:
                try:
                    on_hit()
                except Exception:
                    pass
            return str(fid or "") or None
        return None

    def instant_probe_hint(self) -> str:
        return "夸克秒传需要 MD5 + SHA1"

    def file_hash(self, file_id: str) -> dict:
        """夸克没有 hash 接口；直链 ETag 仅在单分片（-1）时等于整文件 MD5。"""
        try:
            url = self.get_download_url(file_id)
            if not url:
                return {}
            headers = dict(self.download_headers() or {})
            headers["Range"] = "bytes=0-0"
            # 必须用 stream：CDN 忽略 Range 时不会把整个文件读进内存
            with httpx.stream("GET", url, headers=headers, timeout=30,
                              follow_redirects=True) as r:
                etag = str(r.headers.get("etag") or "").strip().strip('"')
            m = re.match(r"^([0-9a-fA-F]{32})-1$", etag)
            if m:
                return {"md5": m.group(1).lower()}
        except Exception:
            return {}
        return {}

    def upload(self, local_path: str, parent_id: str, on_progress=None,
               pre_md5: str = "", pre_sha1: str = "", on_bytes=None,
               before_bytes=None, allow_instant: bool = True,
               should_cancel=None, on_multipart=None, should_abort=None, on_part=None,
               up_info: dict | None = None, on_stage=None) -> str:
        """上传本地文件到夸克

        流程（对齐 OpenList quark_uc 驱动，实测可用）：
          1) pre      POST /file/upload/pre      → task_id / obj_key / upload_id / callback
          2) hash     POST /file/update/hash     → 命中秒传则直接结束
          3) 分片 PUT OSS（每片先换 auth_key）
          4) commit   OSS CompleteMultipartUpload（带 x-oss-callback）
          5) finish   POST /file/upload/finish   → 文件才真正出现在网盘
        """
        import base64
        import hashlib
        import json as _json
        import mimetypes
        from email.utils import formatdate
        from pathlib import Path

        self.ensure_auth()
        path = Path(local_path)
        if not path.is_file():
            raise DriveError("quark", f"文件不存在: {local_path}")

        size = path.stat().st_size
        name = path.name
        mime = mimetypes.guess_type(name)[0] or "application/octet-stream"

        _abort_ref = [None]
        def _check_cancel():
            if should_cancel and should_cancel():
                if should_abort and should_abort() and _abort_ref[0]:
                    try:
                        _abort_ref[0]()
                    except Exception:
                        pass
                raise DriveError("quark", "上传已取消")

        if size <= 0:
            raise DriveError("quark", "夸克不支持 0 字节文件")
        _check_cancel()

        # 哈希优先用预计算值（哈希池已算好），否则现场算
        if pre_md5 and pre_sha1:
            md5 = pre_md5
            sha1 = pre_sha1
        else:
            _md5 = hashlib.md5()
            _sha1 = hashlib.sha1()
            _CH = 8 * 1024 * 1024
            _done = 0
            with open(path, "rb") as _f:
                while True:
                    _buf = _f.read(_CH)
                    if not _buf:
                        break
                    _md5.update(_buf)
                    _sha1.update(_buf)
                    _done += len(_buf)
                    if on_progress and size > 0:
                        on_progress(round(20.0 * _done / size, 2))
            md5 = _md5.hexdigest()
            sha1 = _sha1.hexdigest()

        # 1) pre（format_type 传 MIME，不是扩展名）
        import time as _t
        now_ms = int(_t.time() * 1000)
        pre = self._req("POST", "/file/upload/pre", json_body={
            "ccp_hash_update": True,
            "dir_name": "",
            "file_name": name,
            "format_type": mime,
            "l_created_at": now_ms,
            "l_updated_at": now_ms,
            "pdir_fid": parent_id or "0",
            "size": size,
        })

        # pre 直接 finish（老路径秒传）
        if pre.get("finish") and pre.get("fid"):
            if not allow_instant:
                raise DriveError("quark", "服务端要求秒传，当前已禁用秒传")
            if on_stage:
                try:
                    on_stage("hit")
                except Exception:
                    pass
            if up_info is not None:
                up_info["instant"] = True
            if on_progress:
                on_progress(100.0)
            return str(pre["fid"])

        task_id = str(pre.get("task_id") or "")
        if not task_id:
            raise DriveError("quark", "上传预处理未返回 task_id")

        # 2) hash —— 必须在分片之前，命中即秒传
        # 实测返回：{"finish": true, "fid": "...", "obj_key": "..."}  ← fid 在顶层，finish 是布尔
        # 用户关闭秒传时跳过整个 hash 阶段，继续走真实分片上传。
        # 无论是否允许秒传，都必须先调 update/hash 让服务端登记 task_id 的哈希状态；
        # 否则后面的 CompleteMultipartUpload callback 会报 CallbackFailed。
        # 禁用秒传时：命中 finish 也不返回，继续真实分片上传。
        _check_cancel()
        try:
            hd = self._req("POST", "/file/update/hash", json_body={
                "md5": md5, "sha1": sha1, "task_id": task_id})
            hd = hd or {}
            if hd.get("finish"):
                _fid = hd.get("fid")
                if isinstance(_fid, dict):
                    _fid = _fid.get("fid")
                _fid = str(_fid or "")
                if _fid and allow_instant:
                    if on_stage:
                        try:
                            on_stage("hit")
                        except Exception:
                            pass
                    if up_info is not None:
                        up_info["instant"] = True
                    if on_progress:
                        on_progress(100.0)
                    print(f"[quark] 秒传命中 {name} size={size} -> {_fid}", flush=True)
                    return _fid
                if _fid and not allow_instant:
                    print(f"[quark] 秒传命中但已禁用，继续分片 {name}", flush=True)
        except Exception as e:
            # 不登记 hash 会导致 Complete 回调失败，整文件流量白费；直接失败让调度器重试
            raise DriveError("quark", f"更新上传 hash 失败：{e}")
        if on_stage:
            try:
                on_stage("miss")
            except Exception:
                pass

        # 3) 分片
        # 分片大小在 metadata 里（实测 10MB），不是顶层
        _meta = pre.get("metadata") or {}
        part_size = int(_meta.get("part_size") or pre.get("part_size") or self.PART_DEFAULT)
        if part_size <= 0:
            part_size = self.PART_DEFAULT
        # 临时试验：强制放大分片，看能否降低 RTT 占比
        if self.FORCE_PART_SIZE > 0 and size > self.FORCE_PART_SIZE:
            part_size = self.FORCE_PART_SIZE
        nums = max(1, (size + part_size - 1) // part_size)

        obj = str(pre.get("obj_key") or "")
        bucket = str(pre.get("bucket") or "")
        upid = str(pre.get("upload_id") or "")
        upload_url = str(pre.get("upload_url") or "")
        host = upload_url[7:] if upload_url.startswith("http://") else upload_url[8:]
        obj_url = "https://" + bucket + "." + host.rstrip("/") + "/" + obj

        _abort_done = [False]
        etag_map = {}
        mp_state = {
            "type": "quark", "pre": pre, "parts": etag_map,
            "part_size": part_size, "nums": nums, "size": size,
            "mtime_ns": path.stat().st_mtime_ns, "mime": mime,
        }
        def _clear_mp():
            if on_multipart:
                try:
                    on_multipart(None)
                except Exception:
                    pass
        def _abort_now():
            if _abort_done[0]:
                return
            _abort_done[0] = True
            ok = False
            try:
                self._abort_multipart(pre, mime)
                ok = True
            except Exception as e:
                print(f"[quark] AbortMultipart 失败: {e}", flush=True)
            if ok:
                _clear_mp()
        _abort_ref[0] = _abort_now
        if on_multipart:
            try:
                on_multipart(mp_state)
            except Exception:
                pass

        # 分片上传：签名流水线（预取 auth_key）+ 严格按 partNumber 顺序 PUT
        # 实测官方网页端也是串行 PUT，靠提前备好签名省掉每片的等待
        import httpx as _hx
        from concurrent.futures import ThreadPoolExecutor
        import collections
        import threading as _th

        _done = [0]
        _lk = _th.Lock()
        _limits = _hx.Limits(max_connections=self.AUTH_PREFETCH + 4,
                             max_keepalive_connections=self.AUTH_PREFETCH + 4,
                             keepalive_expiry=60.0)
        _client = _hx.Client(limits=_limits, timeout=300)

        def _make_auth_meta(i, t):
            return ("PUT\n\n" + mime + "\n" + t +
                    "\nx-oss-date:" + t +
                    "\nx-oss-user-agent:" + self.OSS_UA +
                    "\n/" + bucket + "/" + obj +
                    "?partNumber=" + str(i) + "&uploadId=" + upid)

        def _fetch_key(i):
            t = formatdate(usegmt=True)
            return i, t, self._upload_auth(pre, _make_auth_meta(i, t))

        def _put_part(i, t, key):
            # 对齐 OpenList：单分片最多重试 3 次，指数退避；
            # 重试时重新换 auth_key，避免旧签名过期/一次性失效。
            last_err = None
            for attempt in range(3):
                try:
                    _check_cancel()
                    if attempt:
                        _i, t, key = _fetch_key(i)
                    with open(path, "rb") as _pf:
                        _pf.seek((i - 1) * part_size)
                        chunk = _pf.read(part_size)
                    if before_bytes:
                        before_bytes(len(chunk))
                    _check_cancel()
                    hdrs = {}
                    hdrs["Author" + "ization"] = key
                    hdrs["Content-Type"] = mime
                    hdrs["Referer"] = "https://pan.quark.cn/"
                    hdrs["x-oss-date"] = t
                    hdrs["x-oss-user-agent"] = self.OSS_UA
                    _t0 = _t.time()
                    rr = _client.put(
                        obj_url + "?partNumber=" + str(i) + "&uploadId=" + upid,
                        content=chunk, headers=hdrs)
                    _elapsed = _t.time() - _t0
                    if rr.status_code != 200:
                        raise DriveError("quark",
                                         f"上传分片 {i} 失败: HTTP {rr.status_code}")
                    if on_part:
                        try:
                            on_part(len(chunk), _elapsed)
                        except Exception:
                            pass
                    return (rr.headers.get("etag") or "").strip(chr(34))
                except Exception as e:
                    last_err = e
                    if attempt < 2:
                        _t.sleep(attempt + 1)
            raise last_err

        try:
            _pool = ThreadPoolExecutor(max_workers=self.AUTH_PREFETCH)
            _pending = collections.deque()
            try:
                for k in range(1, min(nums, self.AUTH_PREFETCH) + 1):
                    _pending.append(_pool.submit(_fetch_key, k))

                for i in range(1, nums + 1):
                    _check_cancel()
                    _fi, _ft, _key = _pending.popleft().result()
                    # 边传边继续预取后面的签名
                    _nxt = i + self.AUTH_PREFETCH
                    if _nxt <= nums:
                        _pending.append(_pool.submit(_fetch_key, _nxt))

                    etag_map[_fi] = _put_part(_fi, _ft, _key)
                    if on_multipart:
                        try:
                            mp_state["parts"] = etag_map
                            on_multipart(mp_state)
                        except Exception:
                            pass
                    with _lk:
                        _done[0] += 1
                        if on_progress:
                            on_progress(round(20.0 + 75.0 * _done[0] / nums, 2))
            finally:
                _pool.shutdown(wait=False)
                try:
                    _client.close()
                except Exception:
                    pass

            etags = [etag_map[i] for i in range(1, nums + 1)]
            _check_cancel()

            # 4) commit
            body = ('<?xml version="1.0" encoding="UTF-8"?>\n<CompleteMultipartUpload>\n' +
                    "".join("<Part>\n<PartNumber>" + str(i + 1) + "</PartNumber>\n<ETag>" + e +
                            "</ETag>\n</Part>\n" for i, e in enumerate(etags)) +
                    "</CompleteMultipartUpload>")
            cmd5 = base64.b64encode(hashlib.md5(body.encode()).digest()).decode()
            cb = base64.b64encode(
                _json.dumps(pre.get("callback") or {}, ensure_ascii=False).encode()
            ).decode()
            t2 = formatdate(usegmt=True)
            am2 = ("POST\n" + cmd5 + "\napplication/xml\n" + t2 +
                   "\nx-oss-callback:" + cb +
                   "\nx-oss-date:" + t2 +
                   "\nx-oss-user-agent:" + self.OSS_UA +
                   "\n/" + bucket + "/" + obj + "?uploadId=" + upid)
            key2 = self._upload_auth(pre, am2)
            import httpx as _hx2
            r2 = _hx2.post(obj_url + "?uploadId=" + upid, content=body.encode(),
                           headers={"Authorization": key2, "Content-MD5": cmd5,
                                    "Content-Type": "application/xml",
                                    "Referer": "https://pan.quark.cn/",
                                    "x-oss-callback": cb, "x-oss-date": t2,
                                    "x-oss-user-agent": self.OSS_UA},
                           timeout=300)
            if r2.status_code != 200:
                raise DriveError("quark", f"完成分片失败: HTTP {r2.status_code} {r2.text[:200]}")

            # 5) finish —— 文件真正落库
            _check_cancel()
            fd = self._req("POST", "/file/upload/finish", json_body={
                "obj_key": obj, "task_id": task_id})
            _t.sleep(1.0)

            fid = ""
            fin = (fd or {}).get("finish")
            if isinstance(fin, dict):
                fid = str(fin.get("fid") or "")
            if not fid:
                fid = str((fd or {}).get("fid") or "")
            if not fid:
                try:
                    for it in self.list_dir(parent_id or "0"):
                        if it.get("name") == name:
                            fid = str(it.get("id") or "")
                            break
                except Exception:
                    pass
            if not fid:
                raise DriveError("quark", "上传完成但未返回 fid")

            if on_progress:
                on_progress(100.0)
            _abort_done[0] = True
            _clear_mp()
            return fid
        except Exception:
            if should_abort and should_abort():
                _abort_now()
            raise

    def exists(self, parent_id: str, name: str):
        """同名检查"""
        try:
            for it in self.list_dir(parent_id or "0"):
                if it.get("name") == name:
                    return it
        except Exception:
            return None
        return None

    def quota(self) -> dict:
        try:
            self.ensure_auth()
            d = self._req("GET", "/member")
            return {
                "used": d.get("use_capacity"),
                "total": d.get("total_capacity"),
            }
        except Exception:
            return {"used": None, "total": None}
