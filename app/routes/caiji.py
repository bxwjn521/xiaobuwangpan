"""视频站（苹果CMS / MacCMS 协议）聚合搜索。

站点配置存 data/caiji_sources.json。
接口：
  GET    /api/caiji/sites            站点列表
  POST   /api/caiji/sites            新增站点
  PATCH  /api/caiji/sites/{sid}      修改站点（改名/启停）
  DELETE /api/caiji/sites/{sid}      删除站点
  POST   /api/caiji/sites/import     从 sources.json URL 批量导入
  POST   /api/caiji/sites/test       测速（全部或指定）
  POST   /api/caiji/search           聚合搜索
  POST   /api/caiji/detail           拉取详情（含分线路/集数）
"""
import ipaddress
import json
import os
import re
import socket
import threading
import time
import uuid
import html as html_lib
from concurrent.futures import (ThreadPoolExecutor, as_completed,
                                TimeoutError as FutureTimeout)

import httpx
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from .. import config, db
from ..netutil import ipv4_transport

router = APIRouter()

SOURCES_FILE = str(config.DATA_DIR / "caiji_sources.json")
_LOCK = threading.RLock()

BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
DEFAULT_TIMEOUT = 12


def _clean_name(name: str) -> str:
    """去掉名称开头的 emoji / 符号（如 🎬），保留正文。"""
    raw = (name or "").strip()
    cleaned = re.sub(r"^[^\w\u4e00-\u9fff]+", "", raw).strip()
    cleaned = re.sub(r"[-·\s]+$", "", cleaned).strip()
    return cleaned or raw


# ---------- 存储 ----------
def _load() -> list:
    with _LOCK:
        if not os.path.exists(SOURCES_FILE):
            return []
        try:
            with open(SOURCES_FILE, "r", encoding="utf-8") as f:
                raw = json.load(f)
        except Exception:
            return []
        if isinstance(raw, dict):
            raw = raw.get("sources") or []
        if not isinstance(raw, list):
            return []
        out = []
        for x in raw:
            if isinstance(x, dict) and x.get("url"):
                out.append({
                    "id": str(x.get("id") or uuid.uuid4().hex[:12]),
                    "name": str(x.get("name") or "").strip() or "未命名视频站",
                    "url": str(x.get("url") or "").strip(),
                    "detail": str(x.get("detail") or "").strip(),
                    "enabled": bool(x.get("enabled", True)),
                    "latency": x.get("latency"),
                    "speed": x.get("speed"),
                    "ok": x.get("ok"),
                    "playable": x.get("playable"),
                    "fail_streak": int(x.get("fail_streak") or 0),
                    "disable_until": float(x.get("disable_until") or 0),
                    "disable_count": int(x.get("disable_count") or 0),
                    "permanent": bool(x.get("permanent")),
                })
        return out


def _save(items: list):
    with _LOCK:
        config.DATA_DIR.mkdir(parents=True, exist_ok=True)
        tmp = SOURCES_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"sources": items}, f, ensure_ascii=False, indent=2)
        os.replace(tmp, SOURCES_FILE)


def _require_public_url(url: str):
    """新增/导入的视频站地址必须是公网 http(s)，避免服务端被当成 SSRF 跳板。"""
    from urllib.parse import urlsplit
    try:
        p = urlsplit(str(url or "").strip())
        host = (p.hostname or "").strip()
    except Exception:
        host = ""
    if p.scheme not in ("http", "https") or not host:
        raise HTTPException(400, "视频站地址必须是 http/https 公网地址")
    try:
        infos = socket.getaddrinfo(host, None)
    except Exception:
        raise HTTPException(400, "视频站域名无法解析：%s" % host)
    for info in infos:
        try:
            ip = ipaddress.ip_address(info[4][0])
        except Exception:
            raise HTTPException(400, "视频站域名解析异常：%s" % host)
        if (ip.is_private or ip.is_loopback or ip.is_link_local
                or ip.is_reserved or ip.is_multicast or ip.is_unspecified):
            raise HTTPException(400, "视频站地址不能是内网/回环地址")


def _norm_url(url: str) -> str:
    """规范化 URL 以便去重：小写 scheme/host、去默认端口、去末尾斜杠。"""
    raw = (url or "").strip()
    if not raw:
        return ""
    try:
        from urllib.parse import urlsplit, urlunsplit
        p = urlsplit(raw)
        host = (p.hostname or "").lower()
        if not host:
            return raw.rstrip("/")
        netloc = host
        if p.port and p.port not in (80, 443):
            netloc = "%s:%d" % (host, p.port)
        return urlunsplit((p.scheme.lower(), netloc, p.path.rstrip("/"),
                           p.query, ""))
    except Exception:
        return raw.rstrip("/")


def _new_id() -> str:
    return uuid.uuid4().hex[:12]


# ---------- 源健康度（参考 LibreTV：连续失败 2 次阶梯停用） ----------
DISABLE_THRESHOLD = 2
DISABLE_LADDER = [30 * 60, 24 * 3600]   # 第 1 次 30 分钟，第 2 次 24 小时，第 3 次永久
PERMANENT_UNTIL = 4102444800            # 2100-01-01，视为永久停用


def _is_disabled(site: dict) -> bool:
    return float(site.get("disable_until") or 0) > time.time()


def _record_health(site_id: str, ok: bool):
    """更新站点健康度，返回更新后的站点（含是否刚被停用）。"""
    with _LOCK:
        items = _load()
        now = time.time()
        for s in items:
            if s["id"] != site_id:
                continue
            if ok:
                s["fail_streak"] = 0
                s["disable_until"] = 0.0
                s["permanent"] = False
                s["disable_count"] = max(0, int(s.get("disable_count") or 0) - 1)
            else:
                was_until = float(s.get("disable_until") or 0)
                # 停用期已过 → 认为上一轮已结束，重新从 1 累计
                if was_until and was_until <= now:
                    s["fail_streak"] = 1
                    s["disable_until"] = 0.0
                else:
                    s["fail_streak"] = int(s.get("fail_streak") or 0) + 1
                if s["fail_streak"] >= DISABLE_THRESHOLD and not _is_disabled(s):
                    lvl = int(s.get("disable_count") or 0) + 1
                    s["disable_count"] = lvl
                    if lvl > len(DISABLE_LADDER):
                        s["disable_until"] = float(PERMANENT_UNTIL)
                        s["permanent"] = True
                    else:
                        s["disable_until"] = now + DISABLE_LADDER[lvl - 1]
            _save(items)
            return s
    return None


# ---------- 请求 ----------
def _is_tunnel_url(url: str) -> bool:
    """判断是否为「?url=目标地址」型中转（如 pz.v88.qzz.io）。"""
    try:
        from urllib.parse import parse_qs, urlparse
        return "url" in parse_qs(urlparse(url).query)
    except Exception:
        return False


def _tunnel_target(url: str, params: dict):
    """把参数拼进中转的 url= 目标里并整体编码，返回可直接请求的完整地址。"""
    from urllib.parse import parse_qs, quote, urlencode, urlparse
    p = urlparse(url)
    qs = parse_qs(p.query, keep_blank_values=True)
    target = (qs.pop("url") or [""])[0]
    sep = "&" if "?" in target else "?"
    target_with_q = target + sep + urlencode(params)
    parts = [(k, v) for k, vals in qs.items() for v in vals]
    parts.append(("url", target_with_q))
    query = urlencode(parts, quote_via=quote, safe="")
    return "%s://%s%s?%s" % (p.scheme, p.netloc, p.path or "/", query)


def _get_json(url: str, params: dict, timeout: float = DEFAULT_TIMEOUT) -> dict:
    """拉接口并解析 JSON；对常见非标准返回做兜底，错误信息转成中文。"""
    headers = {"User-Agent": BROWSER_UA, "Accept": "application/json,*/*"}
    q = dict(params or {})
    q.setdefault("at", "json")
    with httpx.Client(timeout=timeout, follow_redirects=True, transport=ipv4_transport()) as c:
        if _is_tunnel_url(url):
            # 中转型：参数必须编码进 url= 目标，挂在外面会被中转当成自己的参数
            r = c.get(_tunnel_target(url, q), headers=headers)
        else:
            r = c.get(url, params=q, headers=headers)
        r.raise_for_status()
        txt = (r.text or "").strip()
        if not txt:
            raise ValueError("站点返回空内容")
        # 1) 标准 JSON
        try:
            return json.loads(txt)
        except Exception as e:
            pass
        # 2) 网页 / 防护页
        low = txt[:120].lower()
        if txt.startswith("<") or "<html" in low or "just a moment" in low:
            raise ValueError("站点返回了网页而不是数据（可能有防护拦截）")
        # 3) JSONP：callback({...})
        m = re.search(r"^[\w$.]+\s*\(\s*(\{.*\}|\[.*\])\s*\)\s*;?\s*$", txt, re.S)
        if m:
            try:
                return json.loads(m.group(1))
            except Exception:
                pass
        # 4) 裸 key 的 JS 对象（{code:1,msg:"ok"}）——给属性名补引号
        fixed = re.sub(r'([{,]\s*)([A-Za-z_$][\w$]*)(\s*:)', r'\1"\2"\3', txt)
        try:
            return json.loads(fixed)
        except Exception:
            pass
        # 5) 抠出第一个大括号块
        m = re.search(r"\{.*\}", txt, re.S)
        if m:
            try:
                return json.loads(m.group(0))
            except Exception:
                pass
        raise ValueError("站点返回格式异常（不是有效 JSON）")


def _probe_playable(media_url: str, referer: str, timeout: float = 15):
    """只读 m3u8 文本判断能否播放（不下载分片）。

    返回 (ok, seg_urls, error)。这一步很轻（几百字节），失败就没必要测速。
    """
    from urllib.parse import urljoin
    headers = {"User-Agent": BROWSER_UA}
    if referer:
        headers["Referer"] = referer
    try:
        with httpx.Client(timeout=timeout, follow_redirects=True, transport=ipv4_transport()) as c:
            r = c.get(media_url, headers=headers)
            if r.status_code >= 400:
                return False, [], "HTTP %d" % r.status_code
            text = (r.text or "").lstrip()
            if not text.startswith("#EXTM3U"):
                return False, [], "返回的不是 m3u8"
            base = str(r.url)
            if "#EXT-X-STREAM-INF" in text:
                best, bw = None, -1
                cl = text.splitlines()
                for i, l in enumerate(cl):
                    if l.startswith("#EXT-X-STREAM-INF"):
                        m = re.search(r"BANDWIDTH=(\d+)", l)
                        b = int(m.group(1)) if m else 0
                        for nxt in cl[i + 1:]:
                            if nxt.strip() and not nxt.strip().startswith("#"):
                                if b >= bw:
                                    bw, best = b, nxt.strip()
                                break
                if not best:
                    return False, [], "m3u8 没有子列表"
                sub = urljoin(base, best)
                r = c.get(sub, headers=headers)
                if r.status_code >= 400:
                    return False, [], "子列表 HTTP %d" % r.status_code
                text, base = (r.text or "").lstrip(), sub
            segs = [l.strip() for l in text.splitlines()
                    if l.strip() and not l.startswith("#")]
            if not segs:
                return False, [], "m3u8 没有分片"
            urls = [x if x.startswith("http") else urljoin(base, x) for x in segs]
            return True, urls, None
    except Exception as e:
        return False, [], str(e)[:120]


def _measure_segments(segs: list, referer_url: str = "", conns: int = 8,
                      min_bytes: int = 3 * 1024 * 1024,
                      min_secs: float = 3.0) -> float:
    """多连接并发下载分片，累计满 min_bytes 或满 min_secs 即停，返回 KB/s。"""
    headers = {"User-Agent": BROWSER_UA}
    if referer_url:
        headers["Referer"] = referer_url

    stop = threading.Event()
    lock = threading.Lock()
    state = {"total": 0, "idx": 0, "err": ""}
    t0 = time.time()

    client = httpx.Client(
        timeout=httpx.Timeout(connect=3.0, read=6.0, write=6.0, pool=3.0),
        follow_redirects=True,
        limits=httpx.Limits(max_connections=conns + 4,
                            max_keepalive_connections=conns + 4),
        transport=ipv4_transport())

    def one():
        while not stop.is_set():
            with lock:
                if state["idx"] >= len(segs):
                    stop.set()
                    return
                u = segs[state["idx"]]
                state["idx"] += 1
            try:
                with client.stream("GET", u, headers=headers) as r:
                    r.raise_for_status()
                    for chunk in r.iter_bytes(16384):
                        if not chunk:
                            continue
                        with lock:
                            state["total"] += len(chunk)
                            if (state["total"] >= min_bytes
                                    or time.time() - t0 >= min_secs):
                                stop.set()
                        if stop.is_set():
                            return
            except Exception as e:
                if not state["err"]:
                    state["err"] = str(e)
                if stop.is_set():
                    return

    ex = ThreadPoolExecutor(max_workers=conns)
    for _ in range(conns):
        ex.submit(one)
    # 最多等到「3 秒样本」再多 4 秒，卡住的长连接直接掐断，不拖整体耗时
    deadline = t0 + min_secs + 4.0
    while not stop.is_set() and time.time() < deadline:
        time.sleep(0.02)
    t_end = time.time()
    stop.set()
    try:
        client.close()      # 中断仍在下载的请求
    except Exception:
        pass
    ex.shutdown(wait=False)

    dt = t_end - t0
    total = state["total"]
    if total <= 0:
        raise ValueError((state["err"] or "下载样本为空")[:120])
    if dt <= 0:
        raise ValueError("下载样本为空")
    return round(total / dt / 1024, 1)


def _probe_episode(site: dict, vod_id: str, line_name: str,
                   episode_index: int) -> dict:
    """用这部剧真实选中的线路/集测速，与站点样本测速互不影响。"""
    from ..caiji_runner import resolve_media_url
    res = {"ok": False, "speed": None, "playable": None, "error": None}
    try:
        data = _get_json(site["url"], {"ac": "detail", "ids": vod_id}, timeout=8)
        lst = data.get("list") or []
        if not lst:
            raise ValueError("视频站没有返回该资源")
        it = lst[0]
        lines = _parse_play(it.get("vod_play_from") or "",
                            it.get("vod_play_url") or "")
        if not lines:
            raise ValueError("该资源没有可用播放线路")
        chosen = None
        for ln in lines:
            if line_name and ln["name"] == line_name:
                chosen = ln
                break
        if chosen is None:
            chosen = lines[0]
        eps = chosen.get("episodes") or []
        if not eps:
            raise ValueError("该线路没有剧集")
        idx = max(0, min(int(episode_index or 1) - 1, len(eps) - 1))
        ep = eps[idx]
        media = resolve_media_url(ep.get("url") or "", timeout=5)
        ok, segs, perr = _probe_playable(media, ep.get("url") or "", timeout=5)
        if not ok:
            raise ValueError("无法播放：%s" % (perr or "未知"))
        res["playable"] = True
        if not segs:
            raise ValueError("m3u8 没有分片")
        res["speed"] = _measure_segments(segs, ep.get("url") or "")
        res["ok"] = True
    except Exception as e:
        res["error"] = str(e)[:160]
    return res


# 测速阶段（供前端显示：连通性 → 播放性 → 下载速度）
_TEST_STAGES = {}
_TEST_STAGES_LOCK = threading.Lock()


def _set_stage(sid, stage):
    """记录某个站当前测速阶段；stage=None 表示结束并清除。"""
    if not sid:
        return
    key = str(sid)
    with _TEST_STAGES_LOCK:
        if stage:
            _TEST_STAGES[key] = stage
        else:
            _TEST_STAGES.pop(key, None)


def _deadline(fn, seconds, *args, **kwargs):
    """给整个阶段加硬性总时长（DNS 解析、多 IP 重连不受 httpx timeout 控制）。"""
    ex = ThreadPoolExecutor(max_workers=1)
    fut = ex.submit(fn, *args, **kwargs)
    try:
        return fut.result(timeout=seconds)
    except FutureTimeout:
        raise ValueError("超时：%d 秒内没有响应" % int(seconds))
    finally:
        ex.shutdown(wait=False)


def _speed_test(site: dict, timeout: float = 12, conns: int = 8,
                min_bytes: int = 3 * 1024 * 1024,
                min_secs: float = 3.0) -> dict:
    """按「连通性 → 播放性 → 下载速度」三阶段测速。

    - 连通性：视频站接口能否正常返回数据（5 秒超时）
    - 播放性：解析出的 m3u8 能否读取并解析出分片（5 秒超时）
    - 下载速度：8 连接并发下载，累计满 3MB 或满 3 秒即停

    前两阶段失败直接返回，不进入下载测试，避免无谓等待。
    """
    sid = site.get("id")
    _set_stage(sid, "connect")
    try:
        return _speed_test_inner(site, timeout, conns, min_bytes, min_secs)
    finally:
        _set_stage(sid, None)


def _speed_test_inner(site: dict, timeout: float, conns: int,
                      min_bytes: int, min_secs: float) -> dict:
    url = (site.get("url") or "").strip()
    sid = site.get("id")
    res = {"id": sid, "ok": False, "speed": None,
           "playable": None, "error": None, "stage": "connect"}
    if not url:
        res["error"] = "地址为空"
        return res
    from ..caiji_runner import resolve_media_url
    try:
        # ---------- 阶段 1：连通性（能拿到站点数据）+ 拿到播放地址 ----------
        # 优先一步拿详情（苹果CMS 支持 ac=detail&pg=1），失败再回退 list + detail
        def _load_entry():
            it = None
            try:
                dd = _get_json(url, {"ac": "detail", "pg": 1}, timeout=5)
                first = (dd.get("list") or [None])[0] or {}
                if (first.get("vod_play_url") or "").strip():
                    it = first
            except Exception:
                it = None
            if it is None:
                data = _get_json(url, {"ac": "list", "pg": 1}, timeout=5)
                lst = data.get("list") or []
                if not lst:
                    d2 = _get_json(url, {"ac": "videolist", "wd": "电影", "pg": 1},
                                   timeout=5)
                    lst = d2.get("list") or []
                if not lst:
                    raise ValueError("站点没有可测速的资源")
                vid = lst[0].get("vod_id") or lst[0].get("id")
                dd = _get_json(url, {"ac": "detail", "ids": vid}, timeout=5)
                it = (dd.get("list") or [None])[0] or {}
            return it

        it = _deadline(_load_entry, 6)

        lines = _parse_play(it.get("vod_play_from") or "",
                            it.get("vod_play_url") or "")
        if not lines or not lines[0]["episodes"]:
            raise ValueError("没有可用播放线路")

        # ---------- 阶段 2：播放性（只读 m3u8 文本，确认可播放） ----------
        res["stage"] = "playable"
        _set_stage(sid, "playable")
        ep = lines[0]["episodes"][0]

        def _probe():
            media = resolve_media_url(ep.get("url") or "", timeout=4)
            return _probe_playable(media, ep.get("url") or "", timeout=4)

        ok, segs, perr = _deadline(_probe, 6)
        if not ok:
            res["error"] = "无法播放：%s" % (perr or "未知")
            res["playable"] = False
            return res
        res["playable"] = True
        if not segs:
            raise ValueError("m3u8 没有分片")

        # ---------- 阶段 3：下载速度 ----------
        res["stage"] = "download"
        _set_stage(sid, "download")

        # 阶段 2：多连接并发下载，累计满 3MB 或满 3 秒即停（不再固定下 8 个分片）
        res["speed"] = _measure_segments(segs, ep.get("url") or "", conns,
                                         min_bytes, min_secs)
        res["ok"] = True
    except Exception as e:
        res["error"] = str(e)[:160]
    return res


# ---------- 数据解析 ----------
def _split_multi(text: str) -> list:
    return [x for x in (text or "").split("$$$")]


def _parse_play(vod_play_from: str, vod_play_url: str, vod_name: str = "") -> list:
    """把 play_from/play_url 解析成线路列表：
    [{name: "m3u8", episodes: [{name, url, index}]}]
    """
    froms = [x.strip() for x in _split_multi(vod_play_from)]
    urls = _split_multi(vod_play_url)
    lines = []
    for i, raw in enumerate(urls):
        seg_name = froms[i].strip() if i < len(froms) else "线路%d" % (i + 1)
        eps = []
        for j, part in enumerate(raw.split("#")):
            part = part.strip()
            if not part:
                continue
            if "$" in part:
                ep_name, ep_url = part.split("$", 1)
            else:
                ep_name, ep_url = "第%d集" % (j + 1), part
            ep_name = ep_name.strip() or ("第%d集" % (j + 1))
            ep_url = ep_url.strip()
            if not ep_url:
                continue
            eps.append({"name": ep_name, "url": ep_url, "index": len(eps) + 1})
        if eps:
            lines.append({"name": seg_name or ("线路%d" % (i + 1)), "episodes": eps})
    return lines


def _pick(d: dict, *keys, default=""):
    for k in keys:
        v = d.get(k)
        if v not in (None, ""):
            return v
    return default


def _plain_text(raw) -> str:
    """把视频站简介里的 HTML 转成纯文本（保留段落换行）。"""
    s = str(raw or "")
    s = re.sub(r"(?i)<br\s*/?>", "\n", s)
    s = re.sub(r"(?i)</p\s*>", "\n", s)
    s = re.sub(r"<[^>]*>", "", s)
    s = html_lib.unescape(s)
    s = re.sub(r"[ \t]+\n", "\n", s)
    s = re.sub(r"\n{3,}", "\n\n", s)
    return s.strip()


def _norm_item(site: dict, it: dict) -> dict:
    name = str(_pick(it, "vod_name", "name"))
    remarks = str(_pick(it, "vod_remarks", "remarks"))
    content = _plain_text(_pick(it, "vod_content", "des", "content"))
    return {
        "site_id": site["id"],
        "site_name": site["name"],
        "vod_id": str(_pick(it, "vod_id", "id")),
        "name": name,
        "pic": str(_pick(it, "vod_pic", "pic")),
        "remarks": remarks,
        "type": str(_pick(it, "type_name", "type")),
        "year": str(_pick(it, "vod_year", "year")),
        "area": str(_pick(it, "vod_area", "area")),
        "lang": str(_pick(it, "vod_lang", "lang")),
        "actor": str(_pick(it, "vod_actor", "actor")),
        "director": str(_pick(it, "vod_director", "director")),
        "content": content,
        "updated_at": str(_pick(it, "vod_time", "last", "updated_at")),
    }


# ---------- 请求体 ----------
class SiteBody(BaseModel):
    name: str = ""
    url: str = ""
    detail: str = ""
    enabled: bool = True


class ImportBody(BaseModel):
    url: str = ""
    json_text: str = ""


class TestBody(BaseModel):
    ids: list | None = None


class SearchBody(BaseModel):
    kw: str
    site_ids: list | None = None


class DetailBody(BaseModel):
    site_id: str
    vod_id: str


class ProbeBody(BaseModel):
    site_id: str
    vod_id: str
    line_name: str = ""
    episode_index: int = 1


# ---------- 接口 ----------
@router.get("/sites")
def list_sites():
    items = _load()
    return {"ok": True, "sites": items}


@router.post("/sites")
def add_site(body: SiteBody):
    name = (body.name or "").strip()
    url = _norm_url(body.url)
    if not url:
        raise HTTPException(400, "视频站地址不能为空")
    _require_public_url(url)
    with _LOCK:
        items = _load()
        nm = _clean_name(name or url)
        if any(_norm_url(x["url"]) == url or _clean_name(x["name"]) == nm
               for x in items):
            raise HTTPException(400, "该视频站已存在（名称或地址重复）")
        site = {
            "id": _new_id(),
            "name": nm,
            "url": url,
            "detail": (body.detail or "").strip(),
            "enabled": bool(body.enabled),
            "latency": None,
            "ok": None,
        }
        items.append(site)
        _save(items)
    return {"ok": True, "site": site}


@router.patch("/sites/{sid}")
def update_site(sid: str, body: SiteBody):
    with _LOCK:
        items = _load()
        for s in items:
            if s["id"] == sid:
                old_url = s["url"]
                if body.name.strip():
                    s["name"] = body.name.strip()
                if body.url.strip():
                    _new_url = _norm_url(body.url)
                    if _new_url != old_url:
                        _require_public_url(_new_url)
                    s["url"] = _new_url
                _set = getattr(body, "model_fields_set", set())
                if "detail" in _set:
                    s["detail"] = (body.detail or "").strip()
                if "enabled" in _set:
                    s["enabled"] = bool(body.enabled)
                url_changed = s["url"] != old_url
                # 只有地址变了才清零健康度；单纯改名不应该影响失败计数/停用状态
                if url_changed or s.get("disable_until"):
                    s["fail_streak"] = 0
                    s["disable_until"] = 0.0
                    s["disable_count"] = 0
                    s["permanent"] = False
                _save(items)
                return {"ok": True, "site": s}
    raise HTTPException(404, "视频站不存在")


@router.delete("/sites/{sid}")
def delete_site(sid: str):
    used = [t for t in db.list_caiji_tasks()
            if str(t.get("site_id") or "") == str(sid)]
    if used:
        raise HTTPException(409, "还有 %d 个采集任务引用该视频站，请先修改或删除任务" % len(used))
    with _LOCK:
        items = _load()
        left = [s for s in items if s["id"] != sid]
        if len(left) == len(items):
            raise HTTPException(404, "视频站不存在")
        _save(left)
    return {"ok": True}


def _fetch_subscription(url: str) -> dict | list:
    """拉订阅 JSON：GitHub raw 常抽风，给 2 次重试和更宽的超时。"""
    headers = {"User-Agent": BROWSER_UA, "Accept": "application/json,*/*"}
    last = None
    for i in range(2):
        try:
            with httpx.Client(timeout=httpx.Timeout(60.0, connect=20.0), transport=ipv4_transport(),
                              follow_redirects=True) as c:
                r = c.get(url, headers=headers)
                r.raise_for_status()
                return r.json()
        except Exception as e:
            last = e
            if i == 0:
                time.sleep(1.5)
    raise last or ValueError("订阅拉取失败")


def _probe_cdn_host(site: dict):
    """探测该站第一条资源的播放域名（只取 2 个接口请求，不下载视频）。"""
    from urllib.parse import urlparse
    try:
        d = _get_json(site["url"], {"ac": "list", "pg": 1}, timeout=8)
        lst = d.get("list") or []
        if not lst:
            return None
        vod = lst[0]
        vid = vod.get("vod_id") or vod.get("id")
        if not vid:
            return None
        d2 = _get_json(site["url"], {"ac": "detail", "ids": vid}, timeout=8)
        it = (d2.get("list") or [{}])[0]
        lines = _parse_play(it.get("vod_play_from") or "",
                            it.get("vod_play_url") or "")
        if not lines or not lines[0]["episodes"]:
            return None
        return urlparse(lines[0]["episodes"][0]["url"]).hostname
    except Exception:
        return None


@router.get("/direct-rules")
def direct_rules(probe: int = 0):
    """生成 OpenClash/Clash 直连规则（DOMAIN-SUFFIX,...,DIRECT）。

    probe=1 时额外探测每站播放 CDN 域名（每站 2 个接口请求，3 并发）。
    """
    from urllib.parse import urlparse
    sites = [s for s in _load() if s.get("enabled", True)]
    api_hosts = []
    for s in sites:
        h = urlparse(s.get("url") or "").hostname
        if h and h not in api_hosts:
            api_hosts.append(h)

    cdn_hosts = []
    if probe:
        def _one(site):
            return _probe_cdn_host(site)
        with ThreadPoolExecutor(max_workers=3) as ex:
            for h in ex.map(_one, sites):
                if h and h not in cdn_hosts:
                    cdn_hosts.append(h)

    lines = ["# ===== 视频站接口 ====="]
    lines += ["- DOMAIN-SUFFIX,%s,DIRECT" % h for h in sorted(api_hosts)]
    if cdn_hosts:
        lines += ["", "# ===== 播放 CDN（流量大头） ====="]
        lines += ["- DOMAIN-SUFFIX,%s,DIRECT" % h for h in sorted(cdn_hosts)]
    return {"ok": True, "text": "\n".join(lines),
            "api_count": len(api_hosts), "cdn_count": len(cdn_hosts)}


@router.post("/sites/{sid}/reset")
def reset_site_health(sid: str):
    """手动恢复被自动停用的站点。"""
    with _LOCK:
        items = _load()
        for s in items:
            if s["id"] == sid:
                s["fail_streak"] = 0
                s["disable_until"] = 0.0
                s["disable_count"] = 0
                s["permanent"] = False
                _save(items)
                return {"ok": True, "site": s}
    raise HTTPException(404, "视频站不存在")


@router.delete("/sites")
def clear_sites():
    """清空全部视频站（前端需二次确认，建议先导出备份）。"""
    if db.list_caiji_tasks():
        raise HTTPException(409, "还有采集任务存在，不能清空全部视频站")
    with _LOCK:
        n = len(_load())
        _save([])
    return {"ok": True, "cleared": n}


@router.post("/sites/import")
def import_sites(body: ImportBody):
    text = (body.json_text or "").strip()
    url = (body.url or "").strip()
    if text:
        # 直接粘贴 JSON：不依赖服务器能不能访问外网
        try:
            raw = json.loads(text)
        except Exception as e:
            raise HTTPException(400, "粘贴的内容不是合法 JSON：%s" % str(e)[:120])
    elif url:
        _require_public_url(url)
        try:
            raw = _fetch_subscription(url)
        except Exception as e:
            raise HTTPException(400, "订阅拉取失败：%s" % str(e)[:160])
    else:
        raise HTTPException(400, "请填写订阅地址，或直接粘贴 JSON 内容")
    src = raw.get("sources") if isinstance(raw, dict) else raw
    if not isinstance(src, list):
        raise HTTPException(400, "订阅结构不正确，缺少 sources 数组")
    added, skipped = [], 0
    with _LOCK:
        items = _load()
        existing_urls = {_norm_url(x["url"]) for x in items}
        existing_names = {_clean_name(x["name"]) for x in items}
        for x in src:
            if not isinstance(x, dict):
                continue
            u = _norm_url(x.get("url") or "")
            nm = _clean_name(x.get("name") or u)
            # 名称或链接任一与已有站点相同，都算重复
            if not u or u in existing_urls or nm in existing_names:
                skipped += 1
                continue
            try:
                _require_public_url(u)
            except HTTPException:
                skipped += 1
                continue
            site = {
                "id": _new_id(),
                "name": nm,
                "url": u,
                "detail": (x.get("detail") or "").strip(),
                "enabled": True,
                "latency": None,
                "speed": None,
                "ok": None,
            }
            if x.get("isAdult"):
                site["adult"] = True
            items.append(site)
            existing_urls.add(u)
            existing_names.add(nm)
            added.append(site)
        _save(items)
    return {"ok": True, "added": len(added), "skipped": skipped, "sites": added}


@router.get("/sites/test/stage")
def test_stages():
    """当前正在测速的站点所处阶段，供前端显示（connect/playable/download）。"""
    with _TEST_STAGES_LOCK:
        return {"ok": True, "stages": dict(_TEST_STAGES)}


@router.post("/sites/test")
def test_sites(body: TestBody):
    sites = _load()
    if body.ids:
        wanted = set(str(x) for x in body.ids)
        sites = [s for s in sites if s["id"] in wanted]
    if not sites:
        return {"ok": True, "results": []}
    results = []
    def _run(site):
        r = _speed_test(site)
        # 只有「下载阶段」失败才重试（偶发 TLS/连接抖动）；
        # 连通性/播放性失败重试也没用，直接判失败，省掉无谓等待。
        if not r["ok"] and r.get("stage") == "download":
            time.sleep(1)
            r2 = _speed_test(site, timeout=10)
            if r2["ok"]:
                return r2
            r["error"] = r2.get("error") or r.get("error")
        return r

    # 逐个串行测：并行会互相抢带宽，测出的数值会明显偏低
    results = [_run(s) for s in sites]
    for r in results:
        _record_health(r["id"], bool(r["ok"]))
    with _LOCK:
        items = _load()
        by_id = {r["id"]: r for r in results}
        for s in items:
            r = by_id.get(s["id"])
            if r:
                s["speed"] = r["speed"]
                s["ok"] = r["ok"]
                s["playable"] = r.get("playable")
        _save(items)
    results.sort(key=lambda x: (not x["ok"], -(x["speed"] or 0)))
    return {"ok": True, "results": results}


@router.post("/search")
def search(body: SearchBody):
    kw = (body.kw or "").strip()
    if not kw:
        raise HTTPException(400, "请输入关键词")
    all_sites = [s for s in _load() if s.get("enabled", True)]
    if body.site_ids:
        wanted = set(str(x) for x in body.site_ids)
        all_sites = [s for s in all_sites if s["id"] in wanted]
        sites = all_sites          # 手动指定站点时不做停用过滤
    else:
        sites = [s for s in all_sites if not _is_disabled(s)]
    if not sites:
        return {"ok": True, "kw": kw, "items": [], "sites": []}

    def _search_one(site):
        t0 = time.time()
        try:
            data = _get_json(site["url"], {"ac": "videolist", "wd": kw, "pg": 1})
            code = data.get("code")
            if code not in (1, "1", None) and not data.get("list"):
                raise ValueError(str(data.get("msg") or ("视频站返回 code=%s" % code))[:120])
            lst = data.get("list") or []
            if not isinstance(lst, list):
                lst = []
            items = [_norm_item(site, it) for it in lst if isinstance(it, dict)]
            return {
                "site_id": site["id"], "site_name": site["name"],
                "ok": True, "count": len(items), "items": items,
                "latency": int((time.time() - t0) * 1000), "error": None,
            }
        except Exception as e:
            return {
                "site_id": site["id"], "site_name": site["name"],
                "ok": False, "count": 0, "items": [],
                "latency": int((time.time() - t0) * 1000), "error": str(e)[:160],
            }

    site_stats = []
    all_items = []
    with ThreadPoolExecutor(max_workers=min(8, len(sites))) as ex:
        futs = [ex.submit(_search_one, s) for s in sites]
        for fut in as_completed(futs):
            r = fut.result()
            site_stats.append({k: r[k] for k in
                               ("site_id", "site_name", "ok", "count", "latency", "error")})
            all_items.extend(r["items"])
    for st in site_stats:
        upd = _record_health(st["site_id"], bool(st["ok"]))
        if upd:
            st["disable_until"] = upd.get("disable_until") or 0
            st["permanent"] = bool(upd.get("permanent"))
    disabled_cnt = 0
    if not body.site_ids:
        disabled_cnt = sum(1 for s in all_sites if _is_disabled(s))
    return {"ok": True, "kw": kw, "items": all_items, "sites": site_stats,
            "disabled": disabled_cnt}


@router.post("/detail")
def detail(body: DetailBody):
    sites = _load()
    site = next((s for s in sites if s["id"] == body.site_id), None)
    if not site:
        raise HTTPException(404, "视频站不存在")
    try:
        data = _get_json(site["url"], {"ac": "detail", "ids": body.vod_id})
    except Exception as e:
        raise HTTPException(502, "详情拉取失败：%s" % str(e)[:160])
    lst = data.get("list") or []
    if not lst:
        raise HTTPException(404, "未找到该资源")
    it = lst[0]
    base = _norm_item(site, it)
    lines = _parse_play(it.get("vod_play_from") or "", it.get("vod_play_url") or "",
                        base["name"])
    total_eps = max((len(l["episodes"]) for l in lines), default=0)
    base.update({
        "lines": lines,
        "line_count": len(lines),
        "episodes": total_eps,
        "is_movie": total_eps <= 1,
    })
    return {"ok": True, "item": base}


@router.post("/probe")
def probe(body: ProbeBody):
    """用这部剧的指定线路/集实测下载速度（创建任务前调用）。

    结果写回站点列表的 speed/ok/playable，但不计入坏站淘汰，
    避免因为某一集失效就把整个站停用。
    """
    sites = _load()
    site = next((s for s in sites if s["id"] == body.site_id), None)
    if not site:
        raise HTTPException(404, "视频站不存在")
    r = _probe_episode(site, body.vod_id, body.line_name, body.episode_index)
    with _LOCK:
        items = _load()
        s2 = next((s for s in items if s["id"] == body.site_id), None)
        if s2 is not None:
            s2["speed"] = r.get("speed")
            s2["ok"] = bool(r.get("ok"))
            s2["playable"] = r.get("playable")
            _save(items)
    return {"ok": bool(r.get("ok")), "speed": r.get("speed"),
            "error": r.get("error")}
