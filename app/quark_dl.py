"""夸克分块并发下载器。

背景（2026-12-09 实测）：aria2 连到某些夸克 CDN 边缘节点时，每个连接会被
压到约 100KB/s；40 条连接合计只有 4MB/s。而同一节点、同一条直链改用
64MB 分块 + 12 并发（普通 HTTP Range 请求）可以跑到 40~80MB/s。

所以 quark 任务不再交给 aria2，而是这里自己分块下载：
- 64MB 一块，默认 12 并发；
- 主线程按块顺序 pwrite，机械盘也是顺序写；
- 位图（<文件>.qdl.json）记录已完成块，暂停/重启后跳过，支持续传；
- 进度/速度通过回调交给 tasks，由 tasks 更新数据库。
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
import traceback
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

import httpx
from pathlib import Path

CHUNK = 64 * 1024 * 1024       # 单块大小
WORKERS = 8                    # 单任务并发（太高会触发夸克 CDN 限流/挂起）
MAX_RETRY = 3                  # 单块重试次数
MAX_CONNECTIONS = 40           # 所有夸克任务合计的并发 HTTP 请求上限
READ_TIMEOUT = 15              # 单次等待数据的最长秒数（超时即重试换连接）
CHUNK_TIMEOUT = 300            # 单块最长下载秒数，防止慢连接一直拖着
SPEED_WINDOW = 3.0             # 速度滑动窗口（秒），避免单拍 0/突发造成网速乱跳
BITMAP_SUFFIX = ".qdl.json"

_log = logging.getLogger("quark_dl")

_jobs = {}
_lock = threading.Lock()
_conn_sem = threading.BoundedSemaphore(MAX_CONNECTIONS)


def _acquire_conn(job) -> bool:
    """取全局连接名额；任务被停止时不再等待。"""
    while not job.stop.is_set():
        if _conn_sem.acquire(timeout=0.5):
            return True
    return False


class _Job:
    def __init__(self, tid, path, total, url, headers,
                 on_progress, on_done, on_error):
        self.tid = int(tid)
        self.path = str(path)
        self.total = int(total)
        self.url = url
        self.headers = dict(headers or {})
        self.on_progress = on_progress
        self.on_done = on_done
        self.on_error = on_error
        self.stop = threading.Event()
        self.thread = None
        self.client = None
        self.done_bytes = 0
        self.speed = 0.0
        # 最近几次 (时间, recv_bytes) 采样，用于滑动窗口计算平滑速度
        self.speed_hist = []
        # 实时接收字节（含正在下载的块），速度按它采样，不能按「块完成」跳增算
        self.recv_bytes = 0
        # 正在下载、尚未落盘的字节：进度 = done_bytes + inflight，
        # 不能只按「块完成」算，否则 64MB 块下完前面板会一直显示 0B/0%
        self.inflight = 0
        self.recv_lock = threading.Lock()


def _safe(cb, *args):
    if not cb:
        return
    try:
        cb(*args)
    except Exception:
        traceback.print_exc()


def _bitmap_path(path: str) -> str:
    return str(path) + BITMAP_SUFFIX


def _load_bitmap(path: str, total: int):
    """读续传位图，返回 (已完成块索引集合, 块大小)。"""
    try:
        with open(_bitmap_path(path), "r", encoding="utf-8") as f:
            d = json.load(f)
        if int(d.get("size") or 0) != int(total):
            return set(), CHUNK
        return set(int(x) for x in (d.get("done") or [])), int(d.get("chunk") or CHUNK)
    except Exception:
        return set(), CHUNK


def _save_bitmap(path: str, total: int, chunk: int, done):
    tmp = _bitmap_path(path) + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"size": int(total), "chunk": int(chunk),
                       "done": sorted(int(x) for x in done)}, f)
        os.replace(tmp, _bitmap_path(path))
    except Exception:
        pass


def _remove_bitmap(path: str):
    for p in (_bitmap_path(path), _bitmap_path(path) + ".tmp"):
        try:
            os.unlink(p)
        except OSError:
            pass


def _chunks(total: int, chunk: int):
    return [(s, min(total - 1, s + chunk - 1))
            for s in range(0, total, chunk)]


def _fetch(job: _Job, client: httpx.Client, s: int, e: int) -> bytes:
    want = e - s + 1
    last = None
    for attempt in range(MAX_RETRY):
        if job.stop.is_set():
            raise RuntimeError("cancelled")
        got = 0
        t0 = time.time()
        if not _acquire_conn(job):
            raise RuntimeError("cancelled")
        try:
            h = dict(job.headers)
            h["Range"] = f"bytes={s}-{e}"
            h["Accept-Encoding"] = "identity"
            h["Connection"] = "close"   # 每块新建连接，避免复用被 CDN 挂起的旧连接
            buf = bytearray()
            # 按网络实际到达的原始字节读取：iter_bytes(1MB) 会缓满 1MB 才吐一次，
            # 慢速/突发连接下会造成速度和进度长时间不动，再用单拍差值算速度就会闪成 0
            with client.stream("GET", job.url, headers=h) as r:
                if r.status_code not in (200, 206):
                    raise RuntimeError(f"HTTP {r.status_code}")
                for chunk in r.iter_raw():
                    if job.stop.is_set():
                        raise RuntimeError("cancelled")
                    buf += chunk
                    got += len(chunk)
                    with job.recv_lock:
                        job.recv_bytes += len(chunk)
                        job.inflight += len(chunk)
                    if time.time() - t0 > CHUNK_TIMEOUT:
                        raise RuntimeError("块下载超时")
            if len(buf) != want:
                raise RuntimeError(f"range length mismatch {len(buf)} != {want}")
            return buf
        except Exception as ex:
            last = ex
            # 本块失败/重试：把已经计入的字节退回去，避免速度虚高
            if got:
                with job.recv_lock:
                    job.recv_bytes -= got
                    job.inflight = max(0, job.inflight - got)
            if job.stop.is_set():
                raise RuntimeError("cancelled")
            _log.warning("[qdl] #%s 块 %d-%d 第 %d 次失败: %s",
                         job.tid, s, e, attempt + 1, ex)
            time.sleep(min(6.0, 1.5 ** attempt))
        finally:
            _conn_sem.release()
    raise RuntimeError(f"分块 {s}-{e} 下载失败: {last}")


def _avg_speed(job, now: float, rb: int) -> int:
    """按最近 SPEED_WINDOW 秒的接收字节增量算平均速度。

    - 单拍没有增量不会立刻归零，窗口内连续无数据才会衰减到 0；
    - 块重试回退 recv_bytes 时重置窗口，并沿用上一拍速度，避免瞬间闪 0。
    """
    hist = job.speed_hist
    if not hist:
        hist.append((now, rb))
        return 0
    if rb < hist[-1][1]:
        hist[:] = [(now, rb)]
        return int(job.speed or 0)
    hist.append((now, rb))
    cutoff = now - SPEED_WINDOW
    while len(hist) > 2 and hist[1][0] <= cutoff:
        hist.pop(0)
    t0, b0 = hist[0]
    dt = now - t0
    if dt <= 0:
        return int(job.speed or 0)
    return max(0, int((rb - b0) / dt))


def _run(job: _Job):
    path, total, chunk = job.path, job.total, CHUNK
    done_idx, saved_chunk = _load_bitmap(path, total)
    if saved_chunk and int(saved_chunk) != chunk:
        done_idx = set()          # 块大小变了，旧位图作废
    parts = _chunks(total, chunk)
    n = len(parts)
    done_idx = {i for i in done_idx if 0 <= i < n}
    job.done_bytes = sum(parts[i][1] - parts[i][0] + 1 for i in done_idx)

    fd = None
    try:
        fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o644)
        try:
            os.ftruncate(fd, total)   # 预占大小，便于断点续传
        except Exception:
            pass
        _safe(job.on_progress, job.done_bytes, 0)
        if len(done_idx) >= n:
            os.fsync(fd)
            _remove_bitmap(path)
            _safe(job.on_done, job.done_bytes)
            return

        client = httpx.Client(
            timeout=httpx.Timeout(connect=10, read=READ_TIMEOUT, write=30, pool=15),
            limits=httpx.Limits(max_connections=WORKERS + 4,
                                max_keepalive_connections=WORKERS + 4),
            follow_redirects=True,
        )
        job.client = client
        ex = ThreadPoolExecutor(max_workers=WORKERS)
        pending = {}
        next_i = 0
        last_t = time.time()
        with job.recv_lock:
            job.speed_hist = [(last_t, job.recv_bytes)]

        def submit_until():
            nonlocal next_i
            while next_i < n and len(pending) < WORKERS:
                if next_i in done_idx:
                    next_i += 1
                    continue
                f = ex.submit(_fetch, job, client,
                              parts[next_i][0], parts[next_i][1])
                pending[f] = next_i
                next_i += 1

        try:
            submit_until()
            while pending:
                if job.stop.is_set():
                    break
                ds, _ = wait(list(pending), timeout=1.0,
                             return_when=FIRST_COMPLETED)
                for f in ds:
                    idx = pending.pop(f)
                    data = f.result()      # 失败会抛出，交给外层 on_error
                    if job.stop.is_set():
                        continue
                    os.pwrite(fd, data, parts[idx][0])
                    done_idx.add(idx)
                    job.done_bytes += len(data)
                    with job.recv_lock:
                        job.inflight = max(0, job.inflight - len(data))
                    _save_bitmap(path, total, chunk, done_idx)
                    # 每完成一块都回报进度，避免大块下载时面板长时间不动
                    with job.recv_lock:
                        live = job.done_bytes + job.inflight
                    _safe(job.on_progress, live, job.speed)
                # 速度按「实际接收字节」定时采样（即使这一秒没有块完成）
                now = time.time()
                if now - last_t >= 0.8:
                    with job.recv_lock:
                        rb = job.recv_bytes
                        live = job.done_bytes + job.inflight
                    job.speed = _avg_speed(job, now, rb)
                    last_t = now
                    _safe(job.on_progress, live, job.speed)
                submit_until()
        finally:
            for f in list(pending):
                f.cancel()
            ex.shutdown(wait=False, cancel_futures=True)
            try:
                client.close()
            except Exception:
                pass
            job.client = None

        if job.stop.is_set():
            return
        if len(done_idx) >= n:
            os.fsync(fd)
            _remove_bitmap(path)
            _safe(job.on_done, job.done_bytes)
        else:
            _safe(job.on_error, "下载未完成")
    except Exception as e:
        if not job.stop.is_set():
            _safe(job.on_error, f"{type(e).__name__}: {e}")
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except Exception:
                pass
        # 线程退出后立即从活动表移除，避免 total_speed 继续统计已结束的任务
        with _lock:
            if _jobs.get(job.tid) is job:
                _jobs.pop(job.tid, None)


def start(tid, path, total, url, headers, on_progress, on_done, on_error):
    """启动（或重启）一个分块下载任务。同 id 旧任务会先被停止。"""
    tid = int(tid)
    stop(tid)
    job = _Job(tid, path, total, url, headers, on_progress, on_done, on_error)
    job.thread = threading.Thread(target=_run, args=(job,),
                                  daemon=True, name=f"qdl-{tid}")
    with _lock:
        _jobs[tid] = job
    job.thread.start()
    return job


def stop(tid, wait_sec: float = 3.0) -> bool:
    """停止任务线程；已写入的块和位图保留，供下次续传。"""
    tid = int(tid)
    with _lock:
        job = _jobs.get(tid)
    if not job:
        return False
    job.stop.set()
    c = job.client
    if c is not None:
        try:
            c.close()
        except Exception:
            pass
    if job.thread and job.thread.is_alive():
        job.thread.join(timeout=wait_sec)
    with _lock:
        if _jobs.get(tid) is job and not (job.thread and job.thread.is_alive()):
            _jobs.pop(tid, None)
    return True


def stop_all():
    with _lock:
        tids = list(_jobs.keys())
    for tid in tids:
        stop(tid)


def total_speed() -> int:
    """当前所有分块下载任务的实时速度之和（bytes/s）。"""
    with _lock:
        return sum(int(j.speed or 0) for j in _jobs.values())


def speed_map() -> dict:
    """{目标文件全路径: bytes/s}，供任务面板合并显示。"""
    with _lock:
        return {j.path: int(j.speed or 0)
                for j in _jobs.values() if int(j.speed or 0) > 0}


def cancel(tid):
    """删除任务时调用：停止线程并清掉续传位图。"""
    tid = int(tid)
    with _lock:
        job = _jobs.get(tid)
    path = job.path if job else None
    stop(tid)
    if path:
        _remove_bitmap(path)


def is_running(tid) -> bool:
    with _lock:
        job = _jobs.get(int(tid))
    return bool(job and job.thread and job.thread.is_alive()
                and not job.stop.is_set())


def is_complete(path, total) -> bool:
    """文件已完整：大小一致且没有未完成位图。"""
    try:
        p = Path(path)
        if not p.is_file() or int(p.stat().st_size) != int(total):
            return False
        return not os.path.exists(_bitmap_path(str(path)))
    except Exception:
        return False

