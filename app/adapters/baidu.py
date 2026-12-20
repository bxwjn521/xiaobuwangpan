"""百度网盘适配器（OAuth access_token / refresh_token）

- refresh_token 通过 api.oplist.org/baiduyun/renewapi 自动续期
- 文件操作走百度 xpan / PCS 官方接口
"""
import base64
import json
import re
import logging
import time
import urllib.parse

import httpx

from .base import DriveAdapter, AuthExpired, DriveError
from .. import config

_log = logging.getLogger("baidu")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")

PAN = "https://pan.baidu.com"
XPAN = "https://pan.baidu.com/rest/2.0/xpan"
RENEW_API = "https://api.oplist.org/baiduyun/renewapi"
APP_ID = "250528"
ROOT = "/"


class BaiduAdapter(DriveAdapter):
    key = "baidu"
    display_name = "百度网盘"
    capabilities = {
        "copy": True, "move": True, "mkdir": True,
        "trash": True, "share": True, "rename": True,
    }

    def __init__(self, account_id: str | None = None):
        self.account_id = account_id or self.key
        self._vip_type = None
        self._pending = {}
        self._qr_cookies = ""
        self._bdstoken = ""
        self._bdstoken_at = 0.0
        self._path_cache: dict = {}
        self._list_cache: dict = {}
        self._search_cache: dict = {}
        self._on_account_bound()

    def _on_account_bound(self) -> None:
        d = self._acct_data()
        self._access = d.get("access_token") or ""
        self._refresh = d.get("refresh_token") or ""
        self._account = d.get("account") or ""
        self._expire_at = float(d.get("expire_at") or 0)
        self._cookie = d.get("cookie") or ""

    # ---------- 持久化 ----------
    def _save(self, **kw) -> None:
        d = self._acct_data()
        d.update({
            "access_token": self._access,
            "refresh_token": self._refresh,
            "account": self._account,
            "expire_at": self._expire_at,
            "cookie": self._cookie,
        })
        d.update(kw)
        self._save_data(d)

    def set_tokens(self, access_token: str, refresh_token: str) -> dict:
        access_token = (access_token or "").strip()
        refresh_token = (refresh_token or "").strip()
        if not refresh_token:
            raise ValueError("refresh_token 不能为空")
        self._access = access_token
        self._refresh = refresh_token
        self._expire_at = 0
        self._save()
        st = self.login_status()
        if not st.get("ok") and self._refresh_token():
            st = self.login_status()
        if not st.get("ok"):
            raise DriveError("baidu", st.get("error") or "百度 token 验证失败")
        return st

    # ---------- 网页扫码登录（分享/回收站用） ----------
    def qrcode_start(self) -> dict:
        import uuid
        gid = uuid.uuid4().hex.upper()
        with httpx.Client(timeout=20, follow_redirects=True,
                          headers={"User-Agent": UA}) as c:
            r = c.get("https://passport.baidu.com/v2/api/getqrcode",
                      params={"lp": "pc", "qrloginfrom": "pc", "gid": gid})
            self._qr_cookies = "; ".join(f"{k}={v}" for k, v in c.cookies.items())
        d = r.json()
        sign = str(d.get("sign") or "")
        img = str(d.get("imgurl") or "")
        if img and not img.startswith("http"):
            img = "https://" + img
        if not sign:
            raise DriveError("baidu", d.get("errmsg") or "获取百度二维码失败")
        self._pending = {"sign": sign, "gid": gid}
        return {"sign": sign, "gid": gid, "image_url": img}

    def qrcode_image(self, sign: str) -> bytes:
        r = httpx.get("https://passport.baidu.com/v2/api/qrcode",
                      params={"sign": sign, "lp": "pc", "qrloginfrom": "pc"},
                      headers={"User-Agent": UA}, timeout=20)
        if r.status_code != 200:
            raise DriveError("baidu", "获取百度二维码图片失败")
        return r.content

    def qrcode_poll(self, sign: str, gid: str) -> dict:
        try:
            hh = {"User-Agent": UA, "Referer": "https://pan.baidu.com/"}
            if self._qr_cookies:
                hh["Cookie"] = self._qr_cookies
            r = httpx.get("https://passport.baidu.com/channel/unicast",
                          params={"channel_id": sign, "tpl": "netdisk",
                                  "gid": gid, "_sdkFrom": "1",
                                  "apiver": "v3",
                                  "tt": int(time.time() * 1000),
                                  "_": int(time.time() * 1000)},
                          headers=hh, timeout=15)
        except httpx.TimeoutException:
            return {"status": 0}
        except httpx.HTTPError as e:
            raise DriveError("baidu", f"轮询失败：{e}")
        try:
            d = r.json()
        except Exception:
            return {"status": 0}
        if d.get("errno") not in (0, "0", None):
            return {"status": 0}
        cv = d.get("channel_v")
        if isinstance(cv, str):
            try:
                cv = json.loads(cv)
            except Exception:
                cv = {}
        cv = cv or {}
        st = int(cv.get("status") or 0)
        v = str(cv.get("v") or "")
        u = str(cv.get("u") or "")
        # 百度语义：status=1 已扫码待确认；status=0 且带 v 表示已确认
        if st == 1:
            return {"status": 1}
        if st == 0 and v:
            return {"status": 2, "v": v, "u": u}
        return {"status": 0}

    def qrcode_login(self, sign: str, gid: str, v: str = "", u: str = "") -> dict:
        if not v:
            raise DriveError("baidu", "缺少扫码登录凭证，请重新扫码")
        try:
            hh = {"User-Agent": UA, "Referer": "https://pan.baidu.com/"}
            uu = u or "https://pan.baidu.com/disk/home"
            with httpx.Client(timeout=30, follow_redirects=True, headers=hh) as c:
                # 把 getqrcode 会话的 BAIDUID 放进 Cookie jar，后续让 jar 自动管理
                for seg in (self._qr_cookies or "").split(";"):
                    if "=" in seg:
                        k2, v2 = seg.split("=", 1)
                        k2, v2 = k2.strip(), v2.strip()
                        if k2 and v2:
                            c.cookies.set(k2, v2, domain=".baidu.com")
                r = c.get("https://passport.baidu.com/v2/api/bdusslogin", params={
                    "tt": int(time.time() * 1000),
                    "bduss": v,
                    "u": urllib.parse.quote(uu, safe=""),
                    "qrcode": "1",
                    "tpl": "netdisk",
                    "callback": "cb",
                })
                print("[baidu] bdusslogin", len(v), "http",
                      r.status_code, flush=True)
                snap1 = {ck.name: ck.value for ck in c.cookies.jar if ck.value}
                try:
                    txt = (r.text or "").strip()
                    if txt.startswith("cb(") and txt.endswith(")"):
                        txt = txt[3:-1]
                    jd = json.loads(txt)
                    dd = jd.get("data") or {}
                    target = dd.get("u") or dd.get("gotourl") or ""
                    if target.startswith("/"):
                        target = "https://pan.baidu.com" + target
                    if target:
                        c.get(target)
                        print("[baidu] followed redirect", flush=True)
                except Exception as e:
                    print("[baidu] follow err", e, flush=True)
                try:
                    c.get("https://pan.baidu.com/disk/home")
                except Exception:
                    pass
                merged = {}
                raw = self._qr_cookies
                snap2 = {ck.name: ck.value for ck in c.cookies.jar if ck.value}
                for src in (snap1, snap2):
                    raw += "; " + "; ".join(f"{k}={v2}" for k, v2 in src.items())
                for seg in raw.split(";"):
                    if "=" not in seg:
                        continue
                    k2, v2 = seg.split("=", 1)
                    k2, v2 = k2.strip(), v2.strip()
                    if k2 and v2:
                        merged[k2] = v2
                print("[baidu] pan cookies merged", flush=True)
                ck = "; ".join(f"{k2}={v2}" for k2, v2 in merged.items())
        except Exception as e:
            import traceback
            traceback.print_exc()
            print("[baidu] qrcode_login error:", repr(e), flush=True)
            raise DriveError("baidu", f"扫码登录失败：{e}")
        if "BDUSS" not in ck:
            raise DriveError("baidu", "扫码登录未拿到 BDUSS，请重试")
        self._cookie = ck
        self._bdstoken = ""
        self._bdstoken_at = 0
        self._save()
        return {"ok": True, "web_ready": True}

    def set_cookie(self, cookie: str) -> dict:
        cookie = (cookie or "").strip()
        if not cookie or "BDUSS" not in cookie:
            raise ValueError("Cookie 缺少 BDUSS")
        self._cookie = cookie
        self._bdstoken = ""
        self._bdstoken_at = 0
        self._save()
        return {"ok": True, "web_ready": True}

    def logout(self) -> None:
        self._access = self._refresh = self._account = ""
        self._cookie = ""
        self._bdstoken = ""
        self._bdstoken_at = 0
        self._expire_at = 0
        config.del_drive(self.account_id or "baidu")
        config.save()

    # ---------- 认证 ----------
    def _refresh_token(self) -> bool:
        if not self._refresh:
            return False
        try:
            r = httpx.get(RENEW_API, params={
                "refresh_ui": self._refresh,
                "server_use": "true",
                "driver_txt": "baiduyun_go",
            }, timeout=30)
            d = r.json()
            access = d.get("access_token") or ""
            refresh = d.get("refresh_token") or ""
            if not access:
                return False
            self._access = access
            if refresh:
                self._refresh = refresh
            self._expire_at = time.time() + 3600
            self._save()
            return True
        except Exception as e:
            _log.warning("baidu refresh failed: %s", e)
            return False

    def login_status(self) -> dict:
        if not self._refresh and not self._access:
            return {"ok": False, "account": None}
        try:
            d = self._api("GET", "/nas", params={"method": "uinfo"})
            name = d.get("baidu_name") or d.get("netdisk_name") or self._account
            if name:
                self._account = str(name)
                self._save()
            try:
                vt = int((d or {}).get("vip_type") or 0)
            except Exception:
                vt = 0
            label = "SVIP" if vt >= 2 else ("VIP" if vt == 1 else "非会员")
            return {"ok": True, "account": self._account or None,
                    "web_ready": bool(self._cookie),
                    "vip": {"label": label, "expire": ""}}
        except AuthExpired:
            return {"ok": False, "account": None}
        except Exception as e:
            return {"ok": False, "account": None, "error": str(e)}

    def ensure_auth(self) -> None:
        if not self._access and not self._refresh:
            raise AuthExpired("baidu", "百度未登录，请填写 access_token / refresh_token")
        if not self._access or (self._expire_at and time.time() > self._expire_at - 120):
            if not self._refresh_token():
                raise AuthExpired("baidu", "百度 token 已失效，请重新授权")

    def _api(self, method: str, path: str, *, params=None, data=None,
             timeout=60, _retry=True) -> dict:
        if not self._access:
            if not self._refresh_token():
                raise AuthExpired("baidu", "百度未登录，请填写 token")
        p = dict(params or {})
        p["access_token"] = self._access
        try:
            with httpx.Client(timeout=timeout, follow_redirects=True) as c:
                if method.upper() == "GET":
                    r = c.get(XPAN + path, params=p,
                              headers={"User-Agent": UA})
                else:
                    r = c.post(XPAN + path, params=p, data=data,
                               headers={"User-Agent": UA})
        except httpx.HTTPError as e:
            raise DriveError("baidu", f"连接失败：{e}")
        if r.status_code in (401, 403):
            if _retry and self._refresh_token():
                return self._api(method, path, params=params, data=data,
                                 timeout=timeout, _retry=False)
            raise AuthExpired("baidu", "百度登录态已失效，请重新授权")
        try:
            d = r.json()
        except Exception:
            raise DriveError("baidu", f"返回非 JSON（HTTP {r.status_code}）")
        errno = d.get("errno")
        # 2 是参数错误，不是登录失效；20016/20017 才是 token 过期
        if errno in (-6, 111, 20016, 20017):
            if _retry and self._refresh_token():
                return self._api(method, path, params=params, data=data,
                                 timeout=timeout, _retry=False)
            raise AuthExpired("baidu", f"百度登录态已失效：errno={errno}")
        if errno not in (None, 0, "0"):
            raise DriveError("baidu", d.get("show_msg") or d.get("error_msg")
                             or f"errno={errno}", errno)
        return d

    # ---------- 路径 ----------
    def _path_of(self, file_id: str, strict: bool = False) -> str:
        fid = str(file_id or "")
        if fid.startswith("/"):
            return fid
        if not fid or not fid.isdigit():
            if strict:
                raise DriveError("baidu", "无法定位文件路径，可能已被删除")
            return ROOT
        d = self._api("GET", "/multimedia", params={
            "method": "filemetas", "fsids": f"[{fid}]", "dlink": "0",
            "thumb": "0", "path": "1",
        })
        info = d.get("info") or (d.get("list") or [])
        if info:
            return str(info[0].get("path") or ROOT)
        if strict:
            raise DriveError("baidu", "无法定位文件路径，可能已被删除")
        return ROOT

    def _dir_path(self, folder_id: str) -> str:
        p = self._path_of(folder_id)
        return p if p.startswith("/") else "/" + p

    # ---------- 读 ----------
    def list_dir(self, folder_id: str) -> list:
        path = self._dir_path(folder_id)
        out = []
        start = 0
        limit = 1000
        while True:
            d = self._api("GET", "/file", params={
                "method": "list", "dir": path, "start": start,
                "limit": limit, "order": "name", "desc": "0",
                "web": "1", "app_id": APP_ID,
            })
            rows = d.get("list") or []
            for x in rows:
                out.append({
                    "id": str(x.get("fs_id") or ""),
                    "name": str(x.get("server_filename") or ""),
                    "size": int(x.get("size") or 0),
                    "is_dir": int(x.get("isdir") or 0) == 1,
                    "mtime": int(x.get("server_mtime") or 0),
                    "parent_id": path,
                    "path": str(x.get("path") or ""),
                    "md5": str(x.get("md5") or "").lower(),
                })
            if len(rows) < limit:
                break
            start += limit
        return out

    def _list_cached(self, folder_id: str):
        key = str(folder_id or "0")
        if key in self._list_cache:
            return self._list_cache[key]
        items = self.list_dir(folder_id)
        if len(self._list_cache) >= 2000:
            self._list_cache.clear()
        self._list_cache[key] = items
        return items

    def _resolve_path_parents(self, path: str):
        """把 /a/b/c 解析成完整目录链 [{id,name},...]（包含 c）。"""
        parts = [p for p in str(path or "").split("/") if p]
        if not parts:
            return []
        parents, cur_id = [], "0"
        for name in parts:
            key = (cur_id, name)
            fid = self._path_cache.get(key)
            if fid is None:
                fid = ""
                try:
                    for x in self._list_cached(cur_id):
                        if x.get("is_dir") and x.get("name") == name:
                            fid = x.get("id") or ""
                            break
                except Exception:
                    fid = ""
                if len(self._path_cache) >= 2000:
                    self._path_cache.clear()
                self._path_cache[key] = fid
            if not fid:
                break
            parents.append({"id": fid, "name": name})
            cur_id = fid
        return parents

    def resolve_path(self, path: str) -> dict:
        return {"parents": self._resolve_path_parents(path)}

    def search(self, keyword: str, folder_id: str = "0",
               page: int = 1, limit: int = 100,
               scope: str = "current", cursor: str = "") -> dict:
        kw = (keyword or "").strip()
        page = max(1, int(page or 1))
        limit = min(100, max(1, int(limit or 100)))
        if not kw:
            return {"items": [], "total": 0, "page": page,
                    "has_more": False, "next_cursor": ""}
        if not self._cookie:
            raise DriveError("baidu", "百度搜索需要网页 Cookie，请先扫码登录")
        # 百度的 dir 参数会递归子目录；"/" 即全盘。
        dir_path = "/" if scope == "all" else (self._dir_path(folder_id) or "/")
        # 百度 /api/search 的 page 参数实际不生效：num=5 时每页都返回
        # 同样的前 5 条。这里一次取足够多（1000）后在服务端切片分页。
        cache_key = (kw, dir_path)
        cached = self._search_cache.get(cache_key)
        now = time.time()
        if not cached or now - cached[0] > 30:
            d = self._web("GET", "/api/search", params={
                "clienttype": "0", "app_id": APP_ID, "web": "1",
                "order": "time", "desc": "1", "showempty": "0",
                "page": "1", "num": "1000", "key": kw, "dir": dir_path,
            })
            all_rows = d.get("list") or []
            total = int(d.get("display_count") or len(all_rows))
            cached = (now, all_rows, total)
            self._search_cache[cache_key] = cached
        _, all_rows, total = cached
        start = (page - 1) * limit
        rows = all_rows[start:start + limit]
        out = []
        for x in rows:
            path = str(x.get("path") or "")
            if not path:
                continue
            out.append({
                "id": str(x.get("fs_id") or ""),
                "name": str(x.get("server_filename") or ""),
                "path": str(x.get("path") or ""),
                "size": int(x.get("size") or 0),
                "is_dir": int(x.get("isdir") or 0) == 1,
                "mtime": int(x.get("server_mtime") or 0),
                "format": "",
                "parent_id": path.rsplit("/", 1)[0] or "/",
                "rel_path": path,
                "parents": [],
            })
        exclude = str(folder_id or "0") if scope != "all" else ""
        out = [x for x in out if str(x.get("id")) != exclude]
        return {
            "items": out,
            "total": total,
            "page": page,
            "has_more": start + limit < len(all_rows),
            "next_cursor": "",
        }

    def get_download_url(self, file_id: str) -> str:
        fid = str(file_id or "")
        if not fid.isdigit():
            raise DriveError("baidu", "文件 ID 无效")
        d = self._api("GET", "/multimedia", params={
            "method": "filemetas", "fsids": f"[{fid}]", "dlink": "1",
        })
        info = d.get("info") or d.get("list") or []
        if not info:
            raise DriveError("baidu", "未取得文件信息")
        url = info[0].get("dlink") or ""
        if not url:
            raise DriveError("baidu", "百度未返回下载直链")
        url = str(url)
        if "access_token=" not in url and self._access:
            url += ("&" if "?" in url else "?") + "access_token=" + self._access
        return url

    def download_headers(self) -> dict:
        # 百度 CDN 只认客户端 UA，普通浏览器 UA 会 403（31326）
        return {"User-Agent": "pan.baidu.com", "Referer": "https://pan.baidu.com/"}

    def quota(self) -> dict:
        try:
            self.ensure_auth()
            r = httpx.get("https://pan.baidu.com/api/quota", params={
                "checkfree": "1", "checkexpire": "1",
                "access_token": self._access,
            }, headers={"User-Agent": UA}, timeout=30)
            d = r.json()
            if d.get("errno") in (None, 0, "0"):
                return {"used": int(d.get("used") or 0) or None,
                        "total": int(d.get("total") or 0) or None}
            return {"used": None, "total": None}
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

    def _manage(self, opera: str, filelist) -> None:
        self._api("POST", "/file", params={
            "method": "filemanager", "opera": opera,
        }, data={
            "async": "0",
            "filelist": json.dumps(filelist, ensure_ascii=False),
            "ondup": "fail",
        })

    # ---------- 写 ----------
    def mkdir(self, parent_id: str, name: str) -> str:
        parent = self._dir_path(parent_id).rstrip("/")
        path = parent + "/" + name
        self._api("POST", "/file", params={"method": "create"},
                  data={"path": path, "isdir": "1", "block_list": "[]",
                        "size": "0", "rtype": "3"})
        return path

    def delete(self, ids: list, parent_id: str = "/") -> None:
        if not ids:
            return
        files = [self._path_of(x, strict=True) for x in ids]
        self._manage("delete", files)

    def move(self, ids: list, target_id: str) -> None:
        self._filemanager("move", ids, target_id)

    def copy(self, ids: list, target_id: str) -> None:
        self._filemanager("copy", ids, target_id)

    def _filemanager(self, opera: str, ids: list, target_id: str) -> None:
        if not ids:
            return
        dest = self._dir_path(target_id)
        files = []
        for fid in ids:
            path = self._path_of(fid, strict=True)
            files.append({"path": path, "dest": dest,
                          "newname": path.rstrip("/").split("/")[-1]})
        self._manage(opera, files)

    def rename(self, file_id: str, new_name: str) -> None:
        path = self._path_of(file_id, strict=True)
        self._manage("rename", [{"path": path, "newname": new_name}])


    # ---------- 网页端分享 / 回收站（Cookie + bdstoken） ----------
    def _web_headers(self) -> dict:
        if not self._cookie:
            raise AuthExpired("baidu", "分享/回收站需要先扫描登录百度网页版")
        return {"User-Agent": UA, "Referer": "https://pan.baidu.com/disk/main",
                "Cookie": self._cookie}

    def _get_bdstoken(self) -> str:
        now = time.time()
        if self._bdstoken and now - self._bdstoken_at < 1800:
            return self._bdstoken
        token = ""
        try:
            r = httpx.get("https://pan.baidu.com/api/loginStatus", params={
                "clienttype": "0", "app_id": APP_ID, "web": "1",
            }, headers=self._web_headers(), timeout=30)
            d = r.json()
            info = d.get("login_info") or {}
            if int(d.get("errno") or 0) == 0:
                token = str(info.get("bdstoken") or "")
        except Exception:
            token = ""
        if not token:
            try:
                r = httpx.get("https://pan.baidu.com/api/gettemplatevariable",
                              params={"clienttype": "0", "app_id": APP_ID,
                                      "web": "1",
                                      "fields": json.dumps(["bdstoken"])},
                              headers=self._web_headers(), timeout=30)
                d = r.json()
                token = str((d.get("result") or {}).get("bdstoken") or "")
            except Exception:
                token = ""
        if not token:
            raise AuthExpired("baidu", "百度网页登录态已失效，请重新扫描登录")
        self._bdstoken = token
        self._bdstoken_at = now
        return token

    def _web(self, method: str, path: str, params=None, data=None) -> dict:
        p = {"channel": "chunlei", "web": "1", "app_id": APP_ID,
             "clienttype": "0", "bdstoken": self._get_bdstoken()}
        p.update(params or {})
        try:
            with httpx.Client(timeout=30, follow_redirects=True) as c:
                if method.upper() == "GET":
                    r = c.get("https://pan.baidu.com" + path, params=p,
                              headers=self._web_headers())
                else:
                    r = c.post("https://pan.baidu.com" + path, params=p,
                               data=data, headers=self._web_headers())
        except httpx.HTTPError as e:
            raise DriveError("baidu", f"连接失败：{e}")
        try:
            d = r.json()
        except Exception:
            raise DriveError("baidu", f"返回非 JSON（HTTP {r.status_code}）")
        errno = d.get("errno")
        if errno not in (None, 0, "0"):
            if errno == -6 or str(errno) == "-6":
                raise AuthExpired("baidu", "百度网页登录态已失效，请重新扫描登录")
            if errno == 132 or d.get("authwidget"):
                raise DriveError(
                    "baidu",
                    "百度要求安全验证：请先打开百度网盘网页端或客户端，完成一次验证后再试",
                    132)
            raise DriveError("baidu", d.get("show_msg") or d.get("errmsg")
                             or d.get("error_msg") or f"errno={errno}", errno)
        return d

    def list_my_shares(self, page: int = 1, page_size: int = 50) -> dict:
        d = self._web("GET", "/share/record", params={
            "page": str(max(1, int(page))), "num": str(min(100, int(page_size))),
            "order": "time", "desc": "1",
        })
        rows = d.get("list") or []
        items = []
        for x in rows:
            sid = x.get("shareId")
            short = str(x.get("shorturl") or "")
            exp = int(x.get("expiredTime") or 0)
            exp_type = int(x.get("expiredType") or 0)
            if exp_type in (-1, 0) or exp == 0:
                exp_desc = "长期"
            else:
                try:
                    exp_desc = time.strftime("%Y-%m-%d", time.localtime(exp))
                except Exception:
                    exp_desc = ""
            items.append({
                "id": str(sid or short),
                "share_code": str(sid or short),
                "name": str(x.get("name") or ""),
                "access_code": str(x.get("passwd") or ""),
                "url": str(x.get("shortlink")
                           or (f"https://pan.baidu.com/s/{short}" if short else "")),
                "expire_desc": exp_desc,
                "state": str(x.get("typicalPath") or x.get("status") or ""),
            })
        return {"items": items, "count": int(d.get("count") or len(items))}


    def _share_sign(self) -> tuple[str, str]:
        d = self._web("GET", "/api/gettemplatevariable", params={
            "fields": json.dumps(["sign1", "sign2", "sign3", "timestamp"]),
        })
        res = d.get("result") or {}
        sign1 = str(res.get("sign1") or "")
        sign3 = str(res.get("sign3") or "")
        ts = str(res.get("timestamp") or "")
        if not sign1 or not sign3:
            raise DriveError("baidu", "获取分享签名失败")

        def _rc4(key: str, data: str) -> str:
            box = list(range(256))
            k = [ord(key[i % len(key)]) for i in range(256)]
            j = 0
            for i in range(256):
                j = (j + box[i] + k[i]) % 256
                box[i], box[j] = box[j], box[i]
            i = j = 0
            out = []
            for ch in data:
                i = (i + 1) % 256
                j = (j + box[i]) % 256
                box[i], box[j] = box[j], box[i]
                out.append(chr(ord(ch) ^ box[(box[i] + box[j]) % 256]))
            return "".join(out)

        raw = _rc4(sign3, sign1)
        sign = base64.b64encode(bytes(ord(c) & 0xff for c in raw)).decode()
        return sign, ts

    def create_share(self, file_id: str, name: str = "", expire_days: int = 0,
                     access_mode: str = "none", access_code: str = "",
                     guest_fill: bool = False, free_extract: bool = True,
                     paid: bool = False, pay_amount: float = 0,
                     resource_desc: str = "",
                     auto_fill_code: bool = False) -> dict:
        fids = [int(x) for x in str(file_id).split(",") if x.strip().isdigit()]
        if not fids:
            raise ValueError("分享文件 ID 无效")
        period = 0 if not expire_days else int(expire_days)
        import random
        import string
        if access_mode == "none":
            pwd = ""            # 用户明确选「无提取码」：不要强行生成随机码
        elif access_mode == "custom" and access_code:
            pwd = str(access_code)
        else:
            pwd = "".join(random.choices(string.ascii_lowercase + string.digits, k=4))
        sign, ts = self._share_sign()
        d = self._web("POST", "/share/pset",
                      params={"sign": sign, "timestamp": ts},
                      data={
                          "fid_list": json.dumps(fids), "period": str(period),
                          "pwd": pwd, "schannel": "4", "channel_list": "[]",
                          "public": "0", "shorturl": "1",
                          "eflag_disable": "true",
                      })
        link = str(d.get("link") or d.get("shorturl") or "")
        sid = str(d.get("shareid") or d.get("shareId") or "")
        return {
            "share_code": sid,
            "url": link,
            "access_code": pwd,
            "receive_code": pwd,
            "expire_desc": ("长期" if not period else f"{period} 天"),
            "raw": d,
        }

    def cancel_shares(self, ids: list, action: str = "delete") -> dict:
        vals = [str(x) for x in (ids or []) if str(x).strip()]
        if not vals:
            return {"count": 0}
        nums = []
        for x in vals:
            if str(x).isdigit():
                nums.append(int(x))
        payload = json.dumps(nums if nums else vals)
        self._web("POST", "/share/cancel", data={"shareid_list": payload})
        return {"count": len(vals)}

    def list_trash(self, page: int = 1, page_size: int = 50) -> dict:
        d = self._web("GET", "/api/recycle/list", params={
            "action": "list", "page": str(max(1, int(page))),
            "num": str(min(100, int(page_size))),
        })
        rows = d.get("list") or []
        items = [{
            "id": str(x.get("fs_id") or ""),
            "name": str(x.get("server_filename") or ""),
            "size": int(x.get("size") or 0),
            "parent_id": "",
            "parent_name": "",
            "deleted_at": int(x.get("server_ctime")
                              or x.get("server_mtime")
                              or x.get("ctime") or 0),
        } for x in rows]
        return {"items": items, "count": len(items),
                "can_restore": True, "can_purge": True}

    def restore_trash(self, ids: list) -> dict:
        vals = [int(x) for x in (ids or []) if str(x).isdigit()]
        if vals:
            self._web("POST", "/api/recycle/restore", data={
                "action": "restore", "fidlist": json.dumps(vals)})
        return {"count": len(vals)}

    def purge_trash(self, ids: list) -> dict:
        vals = [int(x) for x in (ids or []) if str(x).isdigit()]
        if vals:
            self._web("POST", "/api/recycle/delete", data={
                "action": "delete", "fidlist": json.dumps(vals)})
        return {"count": len(vals)}

    def empty_trash(self) -> dict:
        self._web("POST", "/api/recycle/clear", data={"action": "clear"})
        return {"ok": True}

    # ---------- 上传 ----------

    # ---------- 分享链接：解析 / 浏览 / 转存 ----------
    @staticmethod
    def _parse_share_url(url: str, code: str = "") -> dict:
        raw = (url or "").strip()
        m = re.search(r"/s/([A-Za-z0-9_-]+)", raw)
        if not m:
            raise ValueError("无法识别百度分享链接")
        shorturl = m.group(1)
        surl = shorturl[1:] if shorturl.startswith("1") else shorturl
        pwd = (code or "").strip()
        if not pwd:
            q = urllib.parse.parse_qs(urllib.parse.urlparse(raw).query)
            pwd = (q.get("pwd") or q.get("password") or [""])[0]
        return {"shorturl": shorturl, "surl": surl, "receive_code": pwd}

    def _share_verify(self, surl: str, pwd: str) -> str:
        r = httpx.post("https://pan.baidu.com/share/verify", params={
            "surl": surl, "t": int(time.time() * 1000),
            "channel": "chunlei", "web": "1", "app_id": APP_ID,
            "clienttype": "0",
        }, data={"pwd": pwd or "", "vcode": "", "vcode_str": ""},
            headers={"User-Agent": UA, "Referer": "https://pan.baidu.com/",
                     "Cookie": self._cookie}, timeout=30)
        try:
            d = r.json()
        except Exception:
            raise DriveError("baidu", "分享验证返回非 JSON")
        if d.get("errno") not in (None, 0, "0"):
            raise DriveError("baidu", d.get("show_msg") or "提取码错误", d.get("errno"))
        sekey = ""
        for ck in r.headers.get_list("set-cookie"):
            head = ck.split(";", 1)[0]
            if head.startswith("BDCLND="):
                sekey = head.split("=", 1)[1]
        if not sekey:
            sekey = str(d.get("randsk") or "")
        return sekey

    def resolve_share(self, url: str, code: str = "") -> dict:
        info = self._parse_share_url(url, code)
        shorturl = info["shorturl"]
        surl = info["surl"]
        pwd = info["receive_code"]
        r = httpx.get("https://pan.baidu.com/s/" + shorturl, params={
            "pwd": pwd} if pwd else None,
            headers={"User-Agent": UA, "Cookie": self._cookie},
            timeout=30, follow_redirects=True)
        html = r.text or ""
        m_id = re.search(r'"?shareid"?\s*:\s*"?(\d+)"?', html)
        m_uk = re.search(r'"?share_uk"?\s*:\s*"?(\d+)"?', html)
        if not m_id or not m_uk:
            raise DriveError("baidu", "分享链接已失效或无法解析")
        share_id = m_id.group(1)
        share_uk = m_uk.group(1)
        sekey = ""
        if pwd:
            sekey = self._share_verify(surl, pwd)
        ctx = {
            "surl": surl, "receive_code": pwd, "share_id": share_id,
            "share_uk": share_uk, "sekey": sekey,
            "sekey_dec": urllib.parse.unquote(sekey),
        }
        ctx["items"] = self.list_share(ctx, "")
        return ctx

    def _share_path_of(self, ctx: dict, fs_id: str) -> str:
        """把子目录 fs_id 解析成分享内的绝对路径（百度 dir 参数只认路径）。"""
        fs_id = str(fs_id or "")
        if not fs_id:
            return ""
        cache = ctx.setdefault("_path_cache", {})
        if fs_id in cache:
            return cache[fs_id]

        def walk(path):
            try:
                items = self.list_share(ctx, path)
            except Exception:
                return ""
            for it in items:
                iid = str(it.get("id") or "")
                ipath = str(it.get("path") or "")
                if iid:
                    cache[iid] = ipath
                if iid == fs_id:
                    return ipath
                if it.get("is_dir"):
                    p = walk(ipath or (path.rstrip("/") + "/" + (it.get("name") or "")))
                    if p:
                        return p
            return ""

        return walk("/")

    def list_share(self, share_ctx: dict, folder_id: str) -> list:
        ctx = share_ctx or {}
        share_id = str(ctx.get("share_id") or "")
        share_uk = str(ctx.get("share_uk") or "")
        sekey = str(ctx.get("sekey_dec") if ctx.get("sekey_dec") is not None else (ctx.get("sekey") or ""))
        sekey_raw = str(ctx.get("sekey") or "")
        if not share_id or not share_uk:
            raise DriveError("baidu", "分享上下文缺少 shareid/uk")
        folder = str(folder_id or "")
        root = folder in ("", "0", "/")
        if not root and not folder.startswith("/"):
            folder = self._share_path_of(ctx, folder) or folder
        params = {
            "is_from_web": "1", "sekey": sekey, "uk": share_uk,
            "shareid": share_id, "order": "name", "desc": "0",
            "showempty": "0", "view_mode": "1", "web": "1",
            "dir": "/" if root else folder, "page": "1", "num": "1000",
        }
        if root:
            params["root"] = "1"
        hh = {"User-Agent": UA, "Referer": "https://pan.baidu.com/",
              "Cookie": self._cookie}
        if sekey_raw:
            hh["Cookie"] += "; BDCLND=" + sekey_raw
        r = httpx.get("https://pan.baidu.com/share/list", params=params,
                      headers=hh, timeout=30, follow_redirects=True)
        try:
            d = r.json()
        except Exception:
            raise DriveError("baidu", "分享列表返回非 JSON")
        if d.get("errno") not in (None, 0, "0"):
            raise DriveError("baidu", d.get("show_msg") or "分享列表获取失败",
                             d.get("errno"))
        out = []
        for x in d.get("list") or []:
            out.append({
                "id": str(x.get("fs_id") or ""),
                "name": str(x.get("server_filename") or ""),
                "size": int(x.get("size") or 0),
                "is_dir": int(x.get("isdir") or 0) == 1,
                "mtime": int(x.get("server_mtime") or 0),
                "path": str(x.get("path") or ""),
            })
        return out

    def save_share(self, share_ctx: dict, ids: list, target_id: str) -> dict:
        ctx = share_ctx or {}
        share_id = str(ctx.get("share_id") or "")
        share_uk = str(ctx.get("share_uk") or "")
        sekey = str(ctx.get("sekey_dec") if ctx.get("sekey_dec") is not None else (ctx.get("sekey") or ""))
        sekey_raw = str(ctx.get("sekey") or "")
        if not share_id or not share_uk:
            raise DriveError("baidu", "分享上下文缺少 shareid/uk")
        if not ids:
            raise DriveError("baidu", "未选择要转存的文件")
        target = str(target_id or "/")
        if not target.startswith("/"):
            target = self._dir_path(target)
        self.ensure_auth()
        params = {
            "shareid": share_id, "from": share_uk, "sekey": sekey,
            "ondup": "newcopy", "async": "1", "channel": "chunlei",
            "web": "1", "app_id": APP_ID, "clienttype": "0",
            "bdstoken": self._get_bdstoken(),
        }
        hh = {"User-Agent": UA, "Referer": "https://pan.baidu.com/",
              "Cookie": self._cookie}
        if sekey_raw:
            hh["Cookie"] += "; BDCLND=" + sekey_raw
        def _fid(x):
            if isinstance(x, dict):
                return str(x.get("fid") or x.get("id") or "")
            return str(x)
        fids = [int(f) for f in (_fid(x) for x in ids) if f.isdigit()]
        r = httpx.post("https://pan.baidu.com/share/transfer", params=params,
                       data={"fsidlist": json.dumps(fids),
                             "path": target},
                       headers=hh, timeout=60, follow_redirects=True)
        try:
            d = r.json()
        except Exception:
            raise DriveError("baidu", "转存返回非 JSON")
        if d.get("errno") not in (None, 0, "0"):
            raise DriveError("baidu", d.get("show_msg") or "转存失败",
                             d.get("errno"))
        return {"ok": True, "count": len(ids), "raw": d}

    def _vip_type_value(self) -> int:
        if self._vip_type is None:
            try:
                d = self._api("GET", "/nas", params={"method": "uinfo"})
                self._vip_type = int(d.get("vip_type") or 0)
            except Exception:
                self._vip_type = 0
        return self._vip_type

    def _precreate(self, path: str, size: int, block_list: str,
                   content_md5: str, slice_md5: str) -> dict:
        data = {
            "path": path, "size": str(size), "isdir": "0",
            "autoinit": "1", "rtype": "3", "block_list": block_list,
        }
        if content_md5 and slice_md5:
            data["content-md5"] = content_md5
            data["slice-md5"] = slice_md5
        return self._api("POST", "/file", params={"method": "precreate"},
                         data=data)

    def _locate_upload(self, path: str, uploadid: str) -> str:
        try:
            r = httpx.get("https://d.pcs.baidu.com/rest/2.0/pcs/file", params={
                "method": "locateupload", "appid": APP_ID, "path": path,
                "uploadid": uploadid, "upload_version": "2.0",
            }, headers={"User-Agent": UA}, timeout=30)
            d = r.json()
            servers = d.get("servers") or d.get("bak_servers") or []
            if servers:
                u = servers[0].get("server") or ""
                if u:
                    return str(u)
        except Exception:
            pass
        return "https://d.pcs.baidu.com"

    def _upload_slice(self, upload_url: str, path: str, uploadid: str,
                      partseq: int, filename: str, data: bytes) -> None:
        url = upload_url.rstrip("/") + "/rest/2.0/pcs/superfile2"
        params = {
            "method": "upload", "access_token": self._access,
            "type": "tmpfile", "path": path, "uploadid": uploadid,
            "partseq": str(partseq),
        }
        r = httpx.post(url, params=params,
                       files={"file": (filename, data)},
                       headers={"User-Agent": UA}, timeout=180)
        try:
            d = r.json()
        except Exception:
            raise DriveError("baidu", f"分片上传返回非 JSON（HTTP {r.status_code}）")
        if d.get("error_code") or d.get("errno"):
            raise DriveError("baidu", d.get("error_msg") or f"分片 {partseq} 上传失败")

    def instant_probe_hint(self) -> str:
        return "百度网盘秒传需要首 256KB 分片 MD5，必须读取本地文件"

    def upload(self, local_path: str, parent_id: str, on_progress=None,
               pre_md5: str = "", pre_sha1: str = "", on_bytes=None,
               before_bytes=None, allow_instant: bool = True,
               should_cancel=None, on_multipart=None, should_abort=None,
               on_part=None, up_info: dict | None = None,
               on_stage=None) -> str:
        import hashlib
        from pathlib import Path

        self.ensure_auth()
        path = Path(local_path)
        if not path.is_file():
            raise DriveError("baidu", f"文件不存在: {local_path}")
        total = path.stat().st_size
        if total < 1:
            raise DriveError("baidu", "百度网盘不允许上传空文件")
        if total > 4 * 1024 ** 3 and self._vip_type_value() == 0:
            raise DriveError(
                "baidu",
                f"百度非会员单文件上限 4G，当前文件 {total / 1024 ** 3:.2f} GB，"
                "请开通百度网盘会员后再上传")
        filename = path.name

        def _check_cancel():
            if should_cancel and should_cancel():
                raise DriveError("baidu", "上传已取消")

        _check_cancel()
        # 非会员固定 4MB 分片
        slice_size = 4 * 1024 * 1024
        block_list = []
        file_md5 = hashlib.md5()
        first_md5 = hashlib.md5()
        read_bytes = 0
        first_limit = 256 * 1024
        with open(path, "rb") as f:
            while True:
                buf = f.read(slice_size)
                if not buf:
                    break
                block_list.append(hashlib.md5(buf).hexdigest())
                file_md5.update(buf)
                if read_bytes < first_limit:
                    take = min(first_limit - read_bytes, len(buf))
                    first_md5.update(buf[:take])
                read_bytes += len(buf)
                if on_progress and total > 0:
                    on_progress(round(5.0 * read_bytes / total, 2))
        content_md5 = file_md5.hexdigest()
        slice_md5 = first_md5.hexdigest()
        block_json = json.dumps(block_list)

        parent = self._dir_path(parent_id).rstrip("/")
        target = parent + "/" + filename
        pre = self._precreate(target, total, block_json, content_md5, slice_md5)
        if int(pre.get("return_type") or 0) == 2:
            if not allow_instant:
                raise DriveError("baidu", "百度返回秒传，当前已禁用秒传")
            if on_stage:
                try:
                    on_stage("hit")
                except Exception:
                    pass
            if up_info is not None:
                up_info["instant"] = True
            info = pre.get("info") or {}
            fid = info.get("fs_id") or info.get("fsId") or pre.get("fs_id")
            if not fid:
                # 不能按文件名回查：目标目录可能已有同名旧文件，会拿到旧 id
                raise DriveError("baidu", "秒传命中但未返回 fs_id，无法确认文件")
            if on_progress:
                on_progress(100.0)
            return str(fid)

        uploadid = str(pre.get("uploadid") or "")
        if not uploadid:
            raise DriveError("baidu", pre.get("show_msg") or "预上传失败，未返回 uploadid")
        if on_stage:
            try:
                on_stage("miss")
            except Exception:
                pass
        parts = pre.get("block_list")
        if not isinstance(parts, list):
            parts = list(range(len(block_list)))
        upload_url = self._locate_upload(target, uploadid)

        loaded = 0
        with open(path, "rb") as f:
            for i, partseq in enumerate(parts):
                _check_cancel()
                try:
                    partseq = int(partseq)
                except Exception:
                    continue
                if partseq < 0:
                    continue
                start = partseq * slice_size
                f.seek(start)
                buf = f.read(min(slice_size, total - start))
                if before_bytes:
                    before_bytes(len(buf))
                _check_cancel()
                last = None
                for attempt in range(3):
                    try:
                        t0 = time.time()
                        self._upload_slice(upload_url, target, uploadid,
                                           partseq, filename, buf)
                        if on_part:
                            on_part(len(buf), time.time() - t0)
                        last = None
                        break
                    except Exception as e:
                        last = e
                        if attempt < 2:
                            time.sleep(0.5 * 2 ** attempt)
                if last is not None:
                    raise last
                loaded += len(buf)
                if on_progress and total > 0:
                    on_progress(round(95.0 * loaded / total, 2))

        _check_cancel()
        d = self._api("POST", "/file", params={"method": "create"}, data={
            "path": target, "size": str(total), "isdir": "0", "rtype": "3",
            "uploadid": uploadid, "block_list": block_json,
        })
        info = d.get("info") or {}
        fid = info.get("fs_id") or info.get("fsId") or d.get("fs_id")
        if not fid:
            raise DriveError("baidu", d.get("show_msg") or "创建文件失败")
        if on_progress:
            on_progress(100.0)
        return str(fid)
