"""匹配阶段元数据补全：后台把本地各季的季/集快照写进 scrape_meta。

第 4 步预览是纯本地的；进入预览前如果发现某些作品还没落库，
先把它们排队补齐（有进度），再渲染。前三步已经拉过的数据会命中
`scrape_tmdb.season_meta` 的 30 分钟内存缓存，通常只花写库时间。
"""
from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor

from . import scrape_cache, scrape_meta

_LOCK = threading.RLock()
_QUEUE: list = []
_SEEN: set = set()
_ACTIVE = 0
_STATE = {
    "running": False, "total": 0, "done": 0, "failed": 0,
    "current": "", "started": 0.0, "finished": 0.0, "errors": [],
}
_POOL: ThreadPoolExecutor | None = None
_WORKERS = 3


def _key(it: dict):
    return (str(it.get("path") or ""), int(it.get("tmdb_id") or 0))


def snapshot() -> dict:
    with _LOCK:
        st = dict(_STATE)
        st["errors"] = list(st.get("errors") or [])[-5:]
        st["queued"] = len(_QUEUE)
        st["active"] = _ACTIVE
        done = int(st.get("done") or 0) + int(st.get("failed") or 0)
        total = int(st.get("total") or 0)
        if total and (st.get("running") or _ACTIVE):
            cur = str(st.get("current") or "").strip()
            st["text"] = "季集与图片补齐 %d/%d%s" % (
                min(done, total), total, (" · " + cur) if cur else "")
        elif total:
            st["text"] = "季集与图片已补齐 %d 部" % int(st.get("done") or 0)
        else:
            st["text"] = ""
        return st


def _finish_locked():
    if not _QUEUE and _ACTIVE <= 0:
        _STATE["running"] = False
        _STATE["finished"] = time.time()


def _ensure_pool():
    """保证有存活 worker；worker 在队列空时会退出，新一轮要重新提交。"""
    global _POOL
    with _LOCK:
        if _POOL is None:
            _POOL = ThreadPoolExecutor(max_workers=_WORKERS,
                                       thread_name_prefix="scrape-prefetch")
        if _ACTIVE <= 0:
            for _ in range(_WORKERS):
                _POOL.submit(_worker)


def _worker():
    global _ACTIVE
    while True:
        with _LOCK:
            if not _QUEUE:
                _finish_locked()
                return
            it = _QUEUE.pop(0)
            _ACTIVE += 1
            _STATE["current"] = str(it.get("name") or it.get("path") or "")
            name = _STATE["current"]
        ok = False
        try:
            row = scrape_meta.ensure_episodes(it, it.get("source_type") or "local",
                                              it.get("drive") or "",
                                              it.get("source_id") or "0")
            if row:
                # 匹配阶段把海报/季图/集图一起落到本地缓存
                scrape_cache.ensure(row)
            ok = True
        except Exception as e:
            with _LOCK:
                _STATE["errors"].append("%s：%s" % (name, e))
        with _LOCK:
            _ACTIVE -= 1
            if ok:
                _STATE["done"] += 1
            else:
                _STATE["failed"] += 1
            _finish_locked()


def enqueue(items: list | None) -> int:
    """把还缺集数据的作品加入补全队列，返回本次新增数量。"""
    added = 0
    with _LOCK:
        if not _STATE["running"] and not _QUEUE and _ACTIVE <= 0:
            _STATE.update({"total": 0, "done": 0, "failed": 0,
                           "current": "", "errors": [],
                           "started": 0.0, "finished": 0.0})
            _SEEN.clear()
        for it in items or []:
            key = _key(it)
            if not key[1] or key in _SEEN:
                continue
            try:
                row = scrape_meta.get(
                    it.get("path") or "", it.get("source_type") or "local",
                    it.get("drive") or "", it.get("source_id") or "0")
                if row and int(row.get("tmdb_id") or 0) != int(it.get("tmdb_id") or 0):
                    row = None
                # 缺季集数据或还没缓存图片的都要进队列
                if not scrape_meta.needs_episodes(it) and not (
                        row and scrape_cache.needs_images(row)):
                    continue
            except Exception:
                continue
            _SEEN.add(key)
            _QUEUE.append(it)
            added += 1
        if added:
            _STATE["total"] = int(_STATE.get("total") or 0) + added
            _STATE["running"] = True
            if not _STATE["started"]:
                _STATE["started"] = time.time()
            _STATE["finished"] = 0.0
            _ensure_pool()
    return added
