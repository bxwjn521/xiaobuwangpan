"""飞牛影视：登录、媒体库列表、刷新

签名算法对齐飞牛影视前端 authx / 夸克自动保存插件 fnv.py：
sign = md5(secret + "_" + path + "_" + nonce + "_" + timestamp + "_"
           + md5(body) + "_" + api_key)
"""
from __future__ import annotations

import hashlib
import json
import os
import random
import re
import shutil
import subprocess
import threading
import time
import urllib.parse

import httpx

from . import config

DEFAULTS = {
    "base_url": "http://192.168.1.2:5666",
    "username": "",
    "password": "",
    "app_name": "trimemedia-web",
    "secret_string": "NDzZTVxnRKP8Z0jXg1VAMonaG8akvh",
    "api_key": "16CCEB3D-AB42-077D-36A1-F355324E4237",
}

_SIG_TTL = 3600
_SIG_CACHE_MAX = 8
_SIG_MAX_JS = 12
_SIG_MAX_BYTES = 3 * 1024 * 1024
_sig_cache: dict[str, tuple[float, dict]] = {}
_sig_lock = threading.Lock()

_UUID_RE = re.compile(
    r"^[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-"
    r"[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}$")
_SECRET_RE = re.compile(r"\[`([A-Za-z0-9]{16,80})`,[^\]]{0,4000}\]\.join\(`_`\)", re.S)
_BYTES_RE = re.compile(r"new Uint8Array\(\[([0-9,\s]{1,4000})\]")


def _find_secret(js: str) -> str:
    m = _SECRET_RE.search(js or "")
    return m.group(1) if m else ""


def _find_api_key(js: str) -> str:
    for bm in _BYTES_RE.finditer(js or ""):
        raw = bm.group(1).strip()
        if not raw:
            continue
        nums = []
        ok = True
        for x in re.split(r"[,\s]+", raw):
            if not x:
                continue
            try:
                nums.append(int(x))
            except ValueError:
                ok = False
                break
        if not ok or not (32 <= len(nums) <= 64):
            continue
        for key in range(256):
            cand = "".join(chr(b ^ key) for b in nums)
            if _UUID_RE.match(cand):
                return cand
    return ""


def _js_urls(html: str, base: str) -> list[str]:
    out = []
    for u in re.findall(r"""(?:src|href)=["']([^"']+\.js(?:\?[^"']*)?)["']""", html or ""):
        full = urllib.parse.urljoin(base, u)
        if full not in out:
            out.append(full)
    return out


def _fetch_limited(client, url: str) -> str:
    try:
        with client.stream("GET", url) as r:
            if r.status_code != 200:
                return ""
            chunks = []
            total = 0
            for chunk in r.iter_bytes(65536):
                total += len(chunk)
                if total > _SIG_MAX_BYTES:
                    return ""
                chunks.append(chunk)
            return b"".join(chunks).decode("utf-8", "ignore")
    except Exception:
        return ""


def extract_signature_params(base_url: str) -> dict:
    """从飞牛前端资源提取 secret_string / api_key，带大小、数量和缓存限制。"""
    base = (base_url or DEFAULTS["base_url"]).strip().rstrip("/")
    now = time.time()
    with _sig_lock:
        hit = _sig_cache.get(base)
        if hit and now - hit[0] < _SIG_TTL:
            return dict(hit[1])
    result = {"secret_string": "", "api_key": ""}
    headers = {"User-Agent": "Mozilla/5.0"}
    try:
        with httpx.Client(timeout=12, follow_redirects=True, headers=headers) as c:
            html = _fetch_limited(c, base + "/v/")
            for u in _js_urls(html, base + "/v/")[:_SIG_MAX_JS]:
                js = _fetch_limited(c, u)
                if not js:
                    continue
                sec = _find_secret(js)
                if not sec:
                    continue
                key = _find_api_key(js)
                if key:
                    result = {"secret_string": sec, "api_key": key}
                    break
    except Exception:
        pass
    # 提取失败不缓存，否则用户点「重试」一小时内都只能拿到空结果
    if result.get("secret_string") and result.get("api_key"):
        with _sig_lock:
            if len(_sig_cache) >= _SIG_CACHE_MAX:
                oldest = min(_sig_cache, key=lambda k: _sig_cache[k][0])
                _sig_cache.pop(oldest, None)
            _sig_cache[base] = (time.time(), dict(result))
    return dict(result)


def _apply_signature(cfg: dict) -> dict:
    if not cfg.get("secret_string"):
        cfg["secret_string"] = DEFAULTS["secret_string"]
    if not cfg.get("api_key"):
        cfg["api_key"] = DEFAULTS["api_key"]
    return cfg


API_LOGIN = "/v/api/v1/login"
API_MDB_LIST = "/v/api/v1/mdb/list"
API_MDB_SCAN = "/v/api/v1/mdb/scan/{}"
API_ITEM_LIST = "/v/api/v1/item/list"
API_ITEM_FILES = "/v/api/v1/media/itemfile/{}"
API_ITEM_DEL = "/v/api/v1/item/{}"
API_BLACK_CLEAR = "/v/api/v1/scrap/removeFromBlackByPath"
API_USER_INFO = "/v/api/v1/user/info"

# root 助手：只写飞牛 item_user_play，用于重建条目后恢复播放进度
PROGRESS_HELPER = "/usr/local/sbin/xiaobu-progress"
SUDO_BIN = shutil.which("sudo") or "/usr/bin/sudo"


def get_settings(mask: bool = False) -> dict:
    raw = (config.get_settings().get("fnos_media") or {})
    out = dict(DEFAULTS)
    out.update({k: v for k, v in raw.items() if k in DEFAULTS})
    if not out.get("secret_string"):
        out["secret_string"] = DEFAULTS["secret_string"]
    if not out.get("api_key"):
        out["api_key"] = DEFAULTS["api_key"]
    if mask:
        if out.get("password"):
            out["password"] = "******"
        sec = out.get("secret_string") or ""
        key = out.get("api_key") or ""
        out["secret_string"] = (sec[:4] + "…" + sec[-4:]) if len(sec) > 10 else ("******" if sec else "")
        out["api_key"] = (key[:4] + "…" + key[-4:]) if len(key) > 10 else ("******" if key else "")
    return out


def _merge_settings(patch: dict) -> dict:
    cur = dict(DEFAULTS)
    cur.update(config.get_settings().get("fnos_media") or {})
    for k, v in (patch or {}).items():
        if k not in DEFAULTS or v is None:
            continue
        text = str(v)
        if k == "password" and text == "******":
            continue
        if k in ("secret_string", "api_key") and ("…" in text or text == "******"):
            continue
        cur[k] = v
    return cur


def save_settings(patch: dict) -> dict:
    cur = _merge_settings(patch)
    _apply_signature(cur)
    config.update_settings({"fnos_media": cur})
    return get_settings(mask=True)


def _md5(s: str) -> str:
    return hashlib.md5(s.encode("utf-8")).hexdigest()


def _serialize(data) -> str:
    if isinstance(data, dict):
        return json.dumps(data, sort_keys=True, separators=(",", ":"),
                          ensure_ascii=False)
    if isinstance(data, str):
        return data
    return ""


def _sign(method: str, path: str, params=None, data=None, cfg=None) -> str:
    cfg = cfg or get_settings()
    secret = cfg.get("secret_string") or ""
    api_key = cfg.get("api_key") or ""
    if not secret or not api_key:
        raise ValueError("飞牛影视签名参数未配置（secret_string / api_key）")
    nonce = str(random.randint(100000, 999999))
    ts = str(int(time.time() * 1000))
    if method.upper() == "GET":
        serialized = urllib.parse.urlencode(sorted((params or {}).items())) if params else ""
    else:
        serialized = _serialize(data if data is not None else {})
    body_hash = _md5(serialized)
    raw = "_".join([secret, path, nonce, ts, body_hash, api_key])
    return f"nonce={nonce}&timestamp={ts}&sign={_md5(raw)}"


def _request(method: str, path: str, params=None, data=None, token=None,
             cfg=None) -> dict:
    cfg = cfg or get_settings()
    base = (cfg.get("base_url") or DEFAULTS["base_url"]).rstrip("/")
    headers = {
        "Content-Type": "application/json",
        "authx": _sign(method, path, params, data, cfg),
        "Accept": "application/json",
    }
    if token:
        headers["Authorization"] = token
    url = base + path
    try:
        with httpx.Client(timeout=25, follow_redirects=True) as c:
            if method.upper() == "GET":
                r = c.get(url, params=params, headers=headers)
            else:
                body = json.dumps(data if data is not None else {},
                                  sort_keys=True, separators=(",", ":"),
                                  ensure_ascii=False)
                if method.upper() == "DELETE":
                    r = c.request("DELETE", url,
                                  content=body.encode("utf-8"),
                                  headers=headers)
                else:
                    r = c.post(url, content=body.encode("utf-8"),
                               headers=headers)
    except httpx.HTTPError as e:
        raise RuntimeError(f"飞牛影视连接失败：{e}")
    try:
        d = r.json()
    except Exception:
        raise RuntimeError(f"飞牛影视返回非 JSON（HTTP {r.status_code}）")
    code = d.get("code")
    if code == 0:
        return d.get("data") or {}
    msg = d.get("msg") or ""
    if code == -2:
        raise RuntimeError(f"飞牛影视认证失败：{msg or code}")
    # 错误码必须进消息：refresh_library 靠 "-14" 判断「重复扫描」
    raise RuntimeError(f"飞牛影视接口失败（{code}）：{msg}")


def login(cfg=None) -> str:
    cfg = _apply_signature(dict(cfg or get_settings()))
    if not cfg.get("username") or not cfg.get("password"):
        raise ValueError("请先填写飞牛影视用户名和密码")
    payload = {
        "username": cfg.get("username"),
        "password": cfg.get("password"),
        "app_name": cfg.get("app_name") or DEFAULTS["app_name"],
    }
    d = _request("POST", API_LOGIN, data=payload, cfg=cfg)
    token = (d or {}).get("token") or ""
    if not token:
        raise RuntimeError("飞牛影视登录失败：未返回 token")
    return token


def is_configured() -> bool:
    cfg = get_settings()
    return bool(
        (cfg.get("username") or "").strip()
        and (cfg.get("password") or "").strip()
        and (cfg.get("secret_string") or "").strip()
        and (cfg.get("api_key") or "").strip()
    )


def list_libraries(token=None, cfg=None) -> list:
    token = token or login(cfg)
    d = _request("GET", API_MDB_LIST, token=token, cfg=cfg)
    out = []
    for x in (d or []):
        out.append({
            "guid": x.get("guid") or "",
            "name": x.get("name") or "",
            "category": x.get("category") or "",
            "dir_list": x.get("dir_list") or [],
            "last_update_time": x.get("last_update_time") or 0,
        })
    return out


def _login_with_signature(cfg: dict) -> tuple[str, list, str]:
    """先用当前签名（已保存或内置）登录并读库；失败再从前端提取并重试。"""
    _apply_signature(cfg)
    try:
        token = login(cfg)
        return token, list_libraries(token, cfg), "builtin"
    except Exception:
        found = extract_signature_params(cfg.get("base_url") or "")
        if not (found.get("secret_string") and found.get("api_key")):
            raise
        cfg["secret_string"] = found["secret_string"]
        cfg["api_key"] = found["api_key"]
        token = login(cfg)
        return token, list_libraries(token, cfg), "extracted"


def test_login(patch: dict | None = None) -> dict:
    cfg = _merge_settings(patch or {})
    token, libs, source = _login_with_signature(cfg)
    config.update_settings({"fnos_media": {k: cfg.get(k) for k in DEFAULTS}})
    # 提取到的签名已经 update_settings 持久化；不要改写模块级 DEFAULTS（全局共享且有并发风险）
    return {"ok": True, "libraries": libs, "signature_source": source}


_SEASON_DIR_RE = re.compile(
    r"(?i)^(?:s\d{1,2}|season[\s._-]*\d{1,2}"
    r"|第\s*[0-9零〇一二两三四五六七八九十百]+\s*[季部]|(?:19|20)\d{2})$")
_SEASON_SUFFIX_RE = re.compile(
    r"(?i)(?:^|[\s._-])s\d{1,2}(?:[\s._-]*e\d+)?$")


def _is_season_dir(name: str) -> bool:
    t = str(name or "").strip()
    return bool(t and (_SEASON_DIR_RE.match(t) or _SEASON_SUFFIX_RE.search(t)))


def _under(path: str, root: str) -> bool:
    p = str(path or "").rstrip("/")
    r = str(root or "").rstrip("/")
    return bool(p and r and (p == r or p.startswith(r + "/")))


def resolve_dir_list(local_target: str, library: dict) -> list:
    """返回要交给飞牛扫描的目录列表。

    如果落盘目录是季目录（S01/第1季/Season 1/年份），扫描范围提升到剧根，
    这样剧根的 tvshow.nfo、poster.jpg、fanart.jpg 和季目录里的集级文件都会更新；
    但不会提升到媒体库根本身，避免变成整库扫描。
    """
    if not local_target or not library:
        return []
    target = os.path.realpath(os.path.expanduser(local_target))
    roots = [os.path.realpath(os.path.expanduser(x)) for x in (library.get("dir_list") or []) if x]
    for root in roots:
        if not _under(target, root):
            continue
        root_norm = root.rstrip("/")
        scan = target
        if _is_season_dir(os.path.basename(target.rstrip("/"))):
            parent = os.path.dirname(target.rstrip("/"))
            if parent and parent != root_norm and _under(parent, root_norm):
                scan = parent
        return [scan.rstrip("/") + "/"]
    return []


def refresh_library(guid: str, local_target: str = "", library: dict | None = None,
                    cfg=None) -> dict:
    if not guid:
        raise ValueError("未选择媒体库")
    cfg = cfg or get_settings()
    token = login(cfg)
    lib = library or {}
    if not lib and local_target:
        try:
            for x in list_libraries(token, cfg):
                if x.get("guid") == guid:
                    lib = x
                    break
        except Exception as e:
            raise RuntimeError(f"读取媒体库列表失败：{e}")
    dirs = resolve_dir_list(local_target, lib) if local_target else []
    if local_target and not dirs:
        # 落盘目录不在该媒体库的根目录内：不扫整库，直接报错让调用方跳过刷新
        raise ValueError(
            "文件落盘路径不在飞牛库中，刷新飞牛影视库失败，"
            "请更改下载路径或将其添加到飞牛库媒体文件夹中")
    payload = {"dir_list": dirs} if dirs else {}
    path = API_MDB_SCAN.format(guid)
    try:
        d = _request("POST", path, data=payload, token=token, cfg=cfg)
        return {"ok": True, "dir_list": dirs, "data": d}
    except RuntimeError as e:
        if "-14" not in str(e) and "重复" not in str(e):
            raise
        _request("POST", "/v/api/v1/task/stop",
                 data={"guid": guid, "type": "TaskItemScrap"},
                 token=token, cfg=cfg)
        d = _request("POST", path, data=payload, token=token, cfg=cfg)
        return {"ok": True, "dir_list": dirs, "data": d, "restarted": True}


# ---------- 按本地 NFO 精准重建已入库条目 ----------
#
# 飞牛只在新文件入库时读本地 NFO：已经入库的条目，即使 tvshow.nfo /
# SxxEyy.nfo 改了，scan 也不会重读，repeat 的 rescrap 又走在线刮削。
# 所以「更新追溯过往集数」写完 NFO 后，必须把对应条目删掉（保留文件）、
# 清掉路径黑名单，再让飞牛重新扫描，它才会按最新 NFO 重建。


def delete_item(guid: str, token: str = "", cfg: dict | None = None) -> dict:
    """删除飞牛影视条目，不删视频文件（delete_file=0）。"""
    cfg = cfg or get_settings()
    token = token or login(cfg)
    return _request("DELETE", API_ITEM_DEL.format(str(guid or "").strip()),
                    data={"delete_file": 0}, token=token, cfg=cfg)


def clear_black_path(mdb_guid: str, path: str, token: str = "",
                     cfg: dict | None = None) -> dict:
    """把文件从飞牛刮削黑名单里移除，否则重新扫描会被直接跳过。"""
    cfg = cfg or get_settings()
    token = token or login(cfg)
    return _request("POST", API_BLACK_CLEAR,
                    data={"mdb_guid": str(mdb_guid or "").strip(),
                          "path": str(path or "")},
                    token=token, cfg=cfg)


def item_files(guid: str, token: str = "", cfg: dict | None = None) -> list:
    """读取某个剧/季/条目的本地文件列表（含 file_path / item_guid）。"""
    cfg = cfg or get_settings()
    token = token or login(cfg)
    d = _request("GET", API_ITEM_FILES.format(str(guid or "").strip()),
                 token=token, cfg=cfg)
    return d if isinstance(d, list) else []


def scan_dirs(guid: str, dirs: list, token: str = "",
              cfg: dict | None = None, retries: int = 3) -> dict:
    """一次扫描多个目录。飞牛同一媒体库只允许一个扫描任务，
    遇到「重复」时等待后重试，不打断正在跑的扫描。"""
    cfg = cfg or get_settings()
    token = token or login(cfg)
    clean = []
    for d in dirs or []:
        t = str(d or "").strip().rstrip("/")
        if t and t not in clean:
            clean.append(t + "/")
    if not clean:
        return {}
    path = API_MDB_SCAN.format(guid)
    last = None
    for i in range(max(1, retries)):
        try:
            return {"ok": True, "dir_list": clean,
                    "data": _request("POST", path, data={"dir_list": clean},
                                     token=token, cfg=cfg)}
        except RuntimeError as e:
            last = e
            if "-14" not in str(e) and "重复" not in str(e):
                raise
            if i + 1 >= retries:
                raise
            time.sleep(5)
    if last:
        raise last
    return {}


def _item_list_all(token: str, cfg: dict, mdb_guid: str,
                   page_size: int = 2000) -> list:
    out = []
    page = 1
    while page <= 30:
        d = _request("POST", API_ITEM_LIST,
                     data={"page": page, "page_size": page_size,
                           "mdb_guid": mdb_guid},
                     token=token, cfg=cfg) or {}
        rows = d.get("list") or []
        out.extend(rows)
        total = int(d.get("total") or 0)
        if not rows or len(out) >= total:
            break
        page += 1
    return out


def _show_root_of(path: str) -> str:
    """本地文件 → 剧根目录：季目录（S01/Season 1/第1季）则再往上一层。"""
    p = os.path.realpath(os.path.expanduser(str(path or "")))
    parent = os.path.dirname(p)
    if _is_season_dir(os.path.basename(parent)):
        return os.path.dirname(parent)
    return parent


def _show_candidates(rows: list, show_root: str, tmdb_id: int = 0,
                     title: str = "") -> list:
    name = str(title or os.path.basename(str(show_root).rstrip("/")) or "").strip()
    out = []
    if int(tmdb_id or 0) > 0:
        want = "tt%d" % int(tmdb_id)
        out = [x for x in rows
               if str(x.get("type") or "") == "TV"
               and str(x.get("trim_id") or "") == want]
    if not out and name:
        for x in rows:
            if str(x.get("type") or "") != "TV":
                continue
            t = str(x.get("title") or "").strip()
            if t and (t == name or t in name or name in t):
                out.append(x)
    return out


def _pick_show(rows: list, show_root: str, token: str, cfg: dict,
               tmdb_id: int = 0, title: str = "") -> dict | None:
    """确认候选剧条目真的包含该目录下的文件，避免同名误删。"""
    for cand in _show_candidates(rows, show_root, tmdb_id, title):
        guid = str(cand.get("guid") or "")
        if not guid:
            continue
        for r in item_files(guid, token, cfg):
            if _under(str(r.get("file_path") or ""), show_root):
                return cand
    return None


def _user_guid(token: str, cfg: dict) -> str:
    try:
        d = _request("GET", API_USER_INFO, token=token, cfg=cfg) or {}
        return str(d.get("guid") or "")
    except Exception:
        return ""


def _progress_from_rows(rows: list) -> dict:
    """item/list 行 → {item_guid: (ts, watched)}，只保留有进度的集。"""
    out = {}
    for x in rows or []:
        g = str(x.get("guid") or "")
        if not g:
            continue
        try:
            ts = int(x.get("ts") or 0)
        except (TypeError, ValueError):
            ts = 0
        try:
            w = int(x.get("watched") or 0)
        except (TypeError, ValueError):
            w = 0
        if ts > 0 or w > 0:
            out[g] = (ts, w)
    return out


def _play_info(token: str, cfg: dict, item_guid: str) -> dict:
    """读取单条目的完整播放信息（含上次的 video/audio/subtitle 流选择）。"""
    try:
        d = _request("POST", "/v/api/v1/play/info",
                     data={"item_guid": str(item_guid or "").strip()},
                     token=token, cfg=cfg)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _season_progress(token: str, cfg: dict, show_guid: str,
                     need_seasons: set | None = None) -> dict:
    """按季读取集的观看进度 → {(season, episode): (ts, watched)}。

    飞牛的 item/list 只有指定 parent_guid 才会返回 Episode，
    全库列表只有顶层条目。
    """
    out = {}
    d = _request("POST", API_ITEM_LIST,
                 data={"page": 1, "page_size": 200, "parent_guid": show_guid},
                 token=token, cfg=cfg) or {}
    for s in d.get("list") or []:
        if str(s.get("type") or "") != "Season":
            continue
        try:
            no = int(s.get("season_number") or 0)
        except (TypeError, ValueError):
            continue
        if need_seasons and no not in need_seasons:
            continue
        sd = _request("POST", API_ITEM_LIST,
                      data={"page": 1, "page_size": 500,
                            "parent_guid": str(s.get("guid") or "")},
                      token=token, cfg=cfg) or {}
        for e in sd.get("list") or []:
            if str(e.get("type") or "") != "Episode":
                continue
            try:
                ep = int(e.get("episode_number") or 0)
            except (TypeError, ValueError):
                continue
            try:
                ts = int(e.get("ts") or 0)
            except (TypeError, ValueError):
                ts = 0
            try:
                w = int(e.get("watched") or 0)
            except (TypeError, ValueError):
                w = 0
            if ts or w:
                out[(no, ep)] = (ts, w)
    return out


def _write_progress(rows: list, token: str, cfg: dict) -> tuple[bool, str]:
    """调 root 助手写回完整进度；失败时退回 API（只能保留已看/未看）。"""
    rows = [r for r in (rows or [])
            if r.get("item_guid") and r.get("user_guid")]
    if not rows:
        return True, ""
    err = ""
    try:
        p = subprocess.run(
            [SUDO_BIN, "-n", PROGRESS_HELPER],
            input=json.dumps({"rows": rows}, ensure_ascii=False),
            capture_output=True, text=True, timeout=90)
        if p.returncode == 0:
            return True, ""
        err = ((p.stdout or "") + (p.stderr or "")).strip()[:200]
    except Exception as e:
        err = str(e)[:200]
    ok = 0
    for r in rows:
        try:
            _request("POST", "/v/api/v1/item/watched",
                     data={"item_guid": r["item_guid"],
                           "watched": int(r.get("watched") or 0)},
                     token=token, cfg=cfg)
            ok += 1
        except Exception:
            pass
    return (ok > 0), (err + "（已回退 API，仅保留已看状态）").strip()


def restore_progress(progress: list, timeout: int = 180,
                     cfg: dict | None = None) -> dict:
    """扫描完成后，把播放进度嫁接到重建出来的新条目上。

    progress: [{show_guid, items:[{season, episode, ts, watched, media_guid}]}]
    轮询 item_files 直到新条目出现（最多 timeout 秒），按季+集号匹配。
    """
    cfg = cfg or get_settings()
    token = login(cfg)
    user_guid = _user_guid(token, cfg)
    restored, skipped, errors = 0, 0, []
    if not user_guid:
        return {"ok": False, "restored": 0, "skipped": 0,
                "error": "无法获取飞牛用户信息"}
    for grp in progress or []:
        show_guid = str(grp.get("show_guid") or "")
        items = [x for x in (grp.get("items") or []) if x]
        if not show_guid or not items:
            continue
        deadline = time.time() + max(10, int(timeout))
        got = {}
        while True:
            got = {}
            for r in item_files(show_guid, token, cfg):
                try:
                    key = (int(r.get("season_number") or 0),
                           int(r.get("episode_number") or 0))
                except (TypeError, ValueError):
                    continue
                got.setdefault(key, r)
            if all((int(s.get("season") or 0),
                    int(s.get("episode") or 0)) in got for s in items):
                break
            if time.time() >= deadline:
                break
            time.sleep(5)
        out = []
        for s in items:
            r = got.get((int(s.get("season") or 0),
                         int(s.get("episode") or 0)))
            if not r:
                skipped += 1
                continue
            out.append({"item_guid": str(r.get("item_guid") or ""),
                        "user_guid": user_guid,
                        "ts": int(s.get("ts") or 0),
                        "watched": int(s.get("watched") or 0),
                        "media_guid": str(r.get("media_guid") or ""),
                        "video_guid": str(s.get("video_guid") or ""),
                        "audio_guid": str(s.get("audio_guid") or ""),
                        "subtitle_guid": str(s.get("subtitle_guid") or ""),
                        "direct_link_audio_index":
                            s.get("direct_link_audio_index", -1),
                        "resolution": str(s.get("resolution") or ""),
                        "bitrate": int(s.get("bitrate") or 0)})
        ok, err = _write_progress(out, token, cfg)
        restored += len(out) if ok else 0
        if err:
            errors.append(err)
    return {"ok": not errors, "restored": restored, "skipped": skipped,
            "error": "；".join(errors)[:300]}


def rebuild_items(mdb_guid: str, paths: list, tmdb_id: int = 0,
                  title: str = "", cfg: dict | None = None) -> dict:
    """按本地文件路径重建飞牛条目（保留视频文件）。

    删除命中条目并清掉路径黑名单；返回的 scanned 是需要在飞牛里重新
    扫描的剧根目录（由调用方用 scan_dirs 扫描）。找不到剧或条目时跳过，
    不会误删其它作品。调用方负责把结果写进任务日志。

    删除前会记录这些集的观看进度，重建完成后再由 restore_progress 写回。
    """
    mdb_guid = str(mdb_guid or "").strip()
    todo, seen = [], set()
    for p in paths or []:
        q = str(p or "").strip()
        if q and q not in seen:
            seen.add(q)
            todo.append(q)
    if not mdb_guid or not todo:
        return {"ok": True, "deleted": 0, "scanned": [], "skipped": [],
                "progress": []}
    cfg = cfg or get_settings()
    token = login(cfg)
    rows = _item_list_all(token, cfg, mdb_guid)
    by_root = {}
    for p in todo:
        by_root.setdefault(_show_root_of(p), []).append(p)
    deleted, scanned, skipped = 0, [], []
    saved_by_show = {}
    for root, plist in by_root.items():
        show = _pick_show(rows, root, token, cfg, tmdb_id, title)
        if not show:
            skipped.extend(plist)
            continue
        show_guid = str(show.get("guid") or "")
        want = set(plist)
        guids, files_by_guid = [], {}
        for r in item_files(show_guid, token, cfg):
            if str(r.get("file_path") or "") in want:
                g = str(r.get("item_guid") or "")
                if g:
                    files_by_guid[g] = r
                    if g not in guids:
                        guids.append(g)
        # 删除前保存进度（飞牛删除条目会级联删播放记录）
        need = set()
        for g in guids:
            fr = files_by_guid.get(g) or {}
            need.add(int(fr.get("season_number") or 0))
        prog = _season_progress(token, cfg, show_guid, need) if guids else {}
        for g in guids:
            fr = files_by_guid.get(g) or {}
            key = (int(fr.get("season_number") or 0),
                   int(fr.get("episode_number") or 0))
            pr = prog.get(key)
            if not pr:
                continue
            # 续播除了 ts，还需要上次的流选择；play/info 能拿到这些字段
            pi = _play_info(token, cfg, g)
            saved_by_show.setdefault(show_guid, []).append({
                "season": key[0], "episode": key[1],
                "ts": int(pr[0]), "watched": int(pr[1]),
                "video_guid": str(pi.get("video_guid") or ""),
                "audio_guid": str(pi.get("audio_guid") or ""),
                "subtitle_guid": str(pi.get("subtitle_guid") or ""),
                "direct_link_audio_index": pi.get("direct_link_audio_index", -1),
                "resolution": str(pi.get("resolution") or ""),
                "bitrate": int(pi.get("bitrate") or 0),
            })
        for g in guids:
            try:
                delete_item(g, token, cfg)
                deleted += 1
            except Exception:
                skipped.append(g)
        for p in plist:
            try:
                clear_black_path(mdb_guid, p, token, cfg)
            except Exception:
                pass
        scanned.append(root)
    progress = [{"show_guid": k, "items": v}
                for k, v in saved_by_show.items() if v]
    return {"ok": True, "deleted": deleted, "scanned": scanned,
            "skipped": skipped, "progress": progress}
