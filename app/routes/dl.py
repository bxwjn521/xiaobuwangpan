"""下载路由：302 直连（单文件）+ 容器代理（大文件）"""
import concurrent.futures
import re
import threading
import time

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse, Response, StreamingResponse
from urllib.parse import quote

from .. import config
from ..registry import get_adapter
from ..adapters.base import AuthExpired, DriveError

router = APIRouter()


def _err(e: Exception):
    if isinstance(e, AuthExpired):
        return HTTPException(401, detail={"code": "auth_expired",
                                          "drive": e.drive, "message": e.message})
    if isinstance(e, DriveError):
        return HTTPException(502, detail={"code": "drive_error",
                                         "drive": e.drive, "message": e.message})
    return HTTPException(500, detail={"code": "internal", "message": str(e)})


# 直连阈值：小文件交给浏览器直连 CDN（满速），大文件由容器转发
# 夸克：>100MB 浏览器 UA 取链会被拒（download file size limit），且客户端 UA
# 签发的直链只允许客户端 UA 访问（RequestDeniedByCallback），必须容器代理。
DIRECT_LIMIT = 100 * 1024 * 1024

# 播放器会连续发很多 Range 请求；缓存直链/元信息，避免每次都刷新 Cookie、调上游接口
_URL_TTL = 110
_META_TTL = 600
_URL_CACHE = {}
_META_CACHE = {}
_CACHE_LOCK = threading.Lock()


def _download_url(a, drive: str, file_id: str) -> str:
    # 同类型多账号的 file_id 可能相同，必须按账号实例隔离缓存
    key = (getattr(a, "account_id", "") or drive, file_id)
    now = time.time()
    with _CACHE_LOCK:
        ent = _URL_CACHE.get(key)
        if ent and now - ent[0] < _URL_TTL:
            return ent[1]
    if hasattr(a, "prepare_download"):
        try:
            a.prepare_download()
        except Exception:
            pass
    url = a.get_download_url(file_id)
    with _CACHE_LOCK:
        if len(_URL_CACHE) > 500:
            for k, v in list(_URL_CACHE.items()):
                if now - v[0] >= _URL_TTL:
                    _URL_CACHE.pop(k, None)
        _URL_CACHE[key] = (now, url)
    return url


def _file_meta(a, drive: str, file_id: str):
    key = (getattr(a, "account_id", "") or drive, file_id)
    now = time.time()
    with _CACHE_LOCK:
        ent = _META_CACHE.get(key)
        if ent and now - ent[0] < _META_TTL:
            return ent[1], ent[2]
    name, size = "", 0
    try:
        if hasattr(a, "get_file_name"):
            name = a.get_file_name(file_id) or ""
    except Exception:
        name = ""
    try:
        if hasattr(a, "get_file_size"):
            size = int(a.get_file_size(file_id) or 0)
    except Exception:
        size = 0
    # 失败结果（空名称/0 大小）不缓存，避免 10 分钟内一直缺文件名/大小
    if name or size > 0:
        with _CACHE_LOCK:
            if len(_META_CACHE) > 2000:
                _META_CACHE.clear()
            _META_CACHE[key] = (now, name, size)
    return name, size


@router.api_route("/{drive}/{file_id}", methods=["GET", "HEAD"])
def download_one(drive: str, file_id: str, request: Request):
    """单文件下载（浏览器下载用）"""
    return serve_file(drive, file_id, request)


def serve_file(drive: str, file_id: str, request: Request):
    """单文件输出

    - <= 100MB：302 直连 CDN，浏览器满速下载/播放，中断后重试自动取新链
    - >  100MB：容器代理转发（用客户端 UA 拉取，带 Range 断点续传）
    """
    try:
        a = get_adapter(drive)
    except KeyError:
        raise HTTPException(404, detail={"code": "unknown_drive", "message": drive})

    # 播放器普遍先发 HEAD 探测大小/类型，必须支持（否则部分客户端直接判定无法播放）
    if request.method == "HEAD":
        return _head_response(a, drive, file_id)

    # 判断文件大小（带缓存）
    _name, size = _file_meta(a, drive, file_id)

    # 123 的 CDN 直链浏览器可直接访问，所有大小都 302。
    # 夸克 >100MB 时浏览器 UA 取链会被拒，客户端 UA 链接又限制 UA，只能代理。
    if config.resolve_type(drive) == "pan123" or (size and size <= DIRECT_LIMIT):
        try:
            url = a.get_download_url(file_id)
        except Exception as e:
            raise _err(e)
        return RedirectResponse(url, status_code=302)

    # 大文件 → 容器代理转发
    return _proxy_stream(a, file_id, request, size)


def _head_response(a, drive: str, file_id: str):
    """HEAD：只返回大小/类型/Accept-Ranges，不代理内容。"""
    import mimetypes
    fname, size = _file_meta(a, drive, file_id)
    ctype = mimetypes.guess_type(fname)[0] if fname else None
    if not size:
        try:
            url = a.get_download_url(file_id)
            with httpx.Client(timeout=20, follow_redirects=True) as c:
                probe = c.head(url)
                size = int(probe.headers.get("content-length") or 0)
                ctype = ctype or probe.headers.get("content-type")
        except Exception:
            pass
    if not size and not fname:
        return Response(status_code=404)
    headers = {"Accept-Ranges": "bytes"}
    if size:
        headers["Content-Length"] = str(size)
    headers["Content-Type"] = ctype or "application/octet-stream"
    return Response(status_code=200, headers=headers)


def _proxy_stream(a, file_id: str, request: Request, known_size: int = 0):
    """容器代理：用客户端 UA 取链并拉流，把 Range / 206 原样透传给浏览器"""
    drive = getattr(a, "key", "") or ""
    try:
        url = _download_url(a, drive, file_id)
    except Exception as e:
        raise _err(e)

    # 对齐 T3FAP：CDN 需要 Cookie + Referer(不带斜杠) + 客户端 UA 三者齐备
    fwd_headers = {}
    ua = a.download_user_agent() if hasattr(a, "download_user_agent") else None
    if ua:
        fwd_headers["User-Agent"] = ua
    for extra in (a.download_headers() if hasattr(a, "download_headers") else {}).items():
        fwd_headers[extra[0]] = extra[1]

    rng = request.headers.get("range")
    if rng:
        fwd_headers["Range"] = rng

    def _fetch_range(start, end, client=None):
        h = dict(fwd_headers)
        h["Range"] = f"bytes={start}-{end}"
        h["Accept-Encoding"] = "identity"
        own = client is None
        c = client or httpx.Client(timeout=30, follow_redirects=True)
        try:
            last = None
            for attempt in range(3):
                try:
                    r = c.get(url, headers=h)
                    if r.status_code not in (200, 206):
                        raise RuntimeError(f"range HTTP {r.status_code}")
                    if len(r.content) != end - start + 1:
                        raise RuntimeError("range length mismatch")
                    return r.content
                except Exception as e:
                    last = e
                    if attempt < 2:
                        time.sleep(0.3 * (attempt + 1))
            raise last
        finally:
            if own:
                c.close()

    def _agg(total_start, total_end, workers, chunk, window=None):
        ranges = [(s, min(total_end, s + chunk - 1))
                  for s in range(total_start, total_end + 1, chunk)]
        window = max(workers, int(window or workers))
        timeout = httpx.Timeout(30, connect=10, read=20)
        limits = httpx.Limits(max_connections=workers + 4,
                              max_keepalive_connections=workers + 4)
        with httpx.Client(timeout=timeout, follow_redirects=True,
                          limits=limits) as client:
            ex = concurrent.futures.ThreadPoolExecutor(max_workers=workers)
            pending = {}
            try:
                next_i = 0
                # 预取窗口可以大于并发数：某条连接偶发变慢时，其余连接继续
                # 往后预取，避免顺序输出被单条慢连接卡住整条流水线。
                while next_i < min(window, len(ranges)):
                    a0, b0 = ranges[next_i]
                    pending[next_i] = ex.submit(_fetch_range, a0, b0, client)
                    next_i += 1
                for i in range(len(ranges)):
                    fut = pending.pop(i)
                    yield fut.result()
                    while next_i < len(ranges) and len(pending) < window:
                        a0, b0 = ranges[next_i]
                        pending[next_i] = ex.submit(_fetch_range, a0, b0, client)
                        next_i += 1
            finally:
                for _f in pending.values():
                    _f.cancel()
                ex.shutdown(wait=False, cancel_futures=True)

    def gen_agg(total, workers=24, chunk=1024 * 1024, window=None):
        return _agg(0, total - 1, workers, chunk, window)

    def gen_range_agg(start, end, workers=24, chunk=1024 * 1024, window=None):
        """按客户端请求的范围分段并发拉取（夸克/光鸭单连接会被 CDN 限速）。"""
        return _agg(start, end, workers, chunk, window)

    def gen():
        with httpx.Client(timeout=httpx.Timeout(connect=10, read=120,
                                                write=60, pool=10),
                          follow_redirects=True) as c:
            with c.stream("GET", url, headers=fwd_headers) as r:
                for chunk in r.iter_bytes(1024 * 1024):
                    if chunk:
                        yield chunk

    # 快路径：已知文件大小且客户端带 Range → 直接回 206，不再探测上游（减少起播延迟）
    if known_size and rng:
        m = re.match(r"bytes=(\d+)-(\d*)", str(rng).strip())
        if m:
            try:
                start = int(m.group(1))
                end = int(m.group(2)) if m.group(2) else int(known_size) - 1
                end = min(end, int(known_size) - 1)
            except Exception:
                start = end = None
            if start is not None and 0 <= start <= end:
                fname, _sz = _file_meta(a, drive, file_id)
                import mimetypes
                ctype = mimetypes.guess_type(fname)[0] if fname else None
                hs = {
                    "Accept-Ranges": "bytes",
                    "Content-Range": f"bytes {start}-{end}/{int(known_size)}",
                    "Content-Length": str(end - start + 1),
                    "Content-Type": ctype or "application/octet-stream",
                }
                if fname:
                    hs["Content-Disposition"] = "attachment; filename*=UTF-8''" + quote(fname)
                key0 = getattr(a, "key", "") or ""
                if key0 in ("quark", "guangya") and (end - start + 1) >= 2 * 1024 * 1024:
                    if key0 == "quark":
                        body0 = gen_range_agg(start, end)
                    else:
                        body0 = gen_range_agg(start, end, workers=6,
                                              chunk=16 * 1024 * 1024, window=8)
                else:
                    body0 = gen()
                return StreamingResponse(body0, status_code=206, headers=hs,
                                         media_type=hs["Content-Type"])

    # 文件名：优先用适配器查到的名字，保证浏览器存盘带后缀
    filename, _sz2 = _file_meta(a, drive, file_id)

    # 先探一次头，拿到状态码/长度，保证能在发响应头前决定
    head_status = 200
    out_headers = {"Accept-Ranges": "bytes"}
    try:
        with httpx.Client(timeout=30, follow_redirects=True) as c:
            probe = c.head(url, headers=fwd_headers)
            if probe.status_code in (200, 206):
                head_status = probe.status_code
                for k in ("Content-Length", "Content-Range", "Content-Type"):
                    v = probe.headers.get(k)
                    if v:
                        out_headers[k] = v
                cd = probe.headers.get("content-disposition")
                if cd and filename:
                    out_headers["Content-Disposition"] = cd
                elif cd:
                    out_headers["Content-Disposition"] = cd
            else:
                head_status = 200
    except Exception:
        pass

    if "Content-Disposition" not in out_headers and filename:
        out_headers["Content-Disposition"] = (
            "attachment; filename*=UTF-8''" + quote(filename)
        )

    out_headers.setdefault("Content-Type", "application/octet-stream")
    total = int(known_size or 0)
    try:
        total = int(out_headers.get("Content-Length") or total or 0)
    except Exception:
        pass
    # 客户端带 Range 时，部分 CDN（如阿里云盘）的 HEAD 不支持 Range，
    # 上面 probe 会返回 200。这里用一次 GET Range 探测真实支持情况，
    # 支持则改成 206 + Content-Range，保证浏览器拖动/断点续传正常。
    if rng and total > 0 and head_status != 206:
        m = re.match(r"bytes=(\d*)-(\d*)", rng.strip())
        if m:
            try:
                start = int(m.group(1) or 0)
                end = int(m.group(2)) if m.group(2) else total - 1
                end = min(end, total - 1)
            except Exception:
                start, end = -1, -1
            if 0 <= start <= end:
                try:
                    ph = dict(fwd_headers)
                    ph["Range"] = f"bytes={start}-{end}"
                    ph["Accept-Encoding"] = "identity"
                    with httpx.Client(timeout=20, follow_redirects=True) as pc:
                        with pc.stream("GET", url, headers=ph) as pr:
                            if pr.status_code == 206:
                                cr = pr.headers.get("content-range") or ""
                                cm = re.match(
                                    r"bytes\s+(\d+)-(\d+)/(\d+|\*)", cr)
                                if cm:
                                    out_headers["Content-Range"] = cr
                                    out_headers["Content-Length"] = str(
                                        int(cm.group(2)) - int(cm.group(1)) + 1)
                                    if cm.group(3).isdigit():
                                        total = int(cm.group(3))
                                else:
                                    out_headers["Content-Range"] = (
                                        f"bytes {start}-{end}/{total}")
                                    out_headers["Content-Length"] = str(
                                        end - start + 1)
                                out_headers["Accept-Ranges"] = "bytes"
                                head_status = 206
                except Exception:
                    pass

    # 解析客户端请求的范围（bytes=start-end / bytes=start-）
    range_start = range_end = None
    if rng:
        m = re.match(r"bytes=(\d+)-(\d*)", rng.strip())
        if m:
            try:
                range_start = int(m.group(1))
                range_end = int(m.group(2)) if m.group(2) else (total - 1 if total else None)
            except Exception:
                range_start = range_end = None

    if range_start is not None and total > 0 and range_start >= total:
        return Response(status_code=416, headers={
            "Content-Range": f"bytes */{total}",
            "Accept-Ranges": "bytes",
        })
    if range_start is not None and range_end is not None and total > 0:
        range_end = min(range_end, total - 1)
        out_headers["Content-Range"] = f"bytes {range_start}-{range_end}/{total}"
        out_headers["Content-Length"] = str(range_end - range_start + 1)
        head_status = 206

    # 夸克/光鸭单连接会被 CDN 限速：整文件、以及较大的 Range 请求都改多段并发。
    # 光鸭单次 Range 请求有约 0.4s 首字节延迟，必须用大分片摊薄；
    # 实测 6 路 × 16MB 分片（预取 8 块）最稳，约 75~90MB/s。
    key = getattr(a, "key", "") or ""
    multi_cdn = key in ("quark", "guangya")
    agg_workers = 24 if key == "quark" else 6
    agg_chunk = 1024 * 1024 if key == "quark" else 16 * 1024 * 1024
    agg_window = 24 if key == "quark" else 8
    agg_range = bool(
        multi_cdn and range_start is not None and range_end is not None
        and (range_end - range_start + 1) >= 2 * 1024 * 1024
    )
    if agg_range:
        body = gen_range_agg(range_start, range_end, workers=agg_workers,
                             chunk=agg_chunk, window=agg_window)
    elif multi_cdn and not rng and total > DIRECT_LIMIT:
        body = gen_agg(total, workers=agg_workers, chunk=agg_chunk,
                       window=agg_window)
    else:
        body = gen()
    return StreamingResponse(
        body,
        status_code=head_status,
        headers=out_headers,
        media_type=out_headers.get("Content-Type"),
    )
