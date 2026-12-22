"""跨盘转存任务：文件管理器右键创建，全局串行执行。

任务 = 一个选中的文件或文件夹；文件层逐条记录，执行时先秒传、失败中转。
"""
from __future__ import annotations

import os
import re
import shutil
import threading
import time
import traceback
from pathlib import Path

import httpx

from . import config, db
from .cross_transfer import (cache_root, _norm_hash, _resolve_target_dir,
                             _safe_name)
from .registry import get_adapter

_stop = threading.Event()
_wake = threading.Event()
_thread: threading.Thread | None = None
_deleted: set[int] = set()
_lock = threading.Lock()

# 扫描上限：文件/目录基本放开，只保留层级保护
MAX_SCAN_FILES = 200000
MAX_SCAN_DIRS = 50000
MAX_SCAN_DEPTH = 40
SCAN_CONCURRENCY = 6


# ---------- 配置 ----------
def _get_limit_mb(key: str) -> int:
    try:
        v = db.get_setting(key, None)
        if v is None:
            # 兼容旧版单一限速字段
            return int(db.get_setting("cross_limit_mb", 0) or 0)
        return max(0, int(v or 0))
    except Exception:
        return 0


def down_limit_mb() -> int:
    return _get_limit_mb("cross_down_limit_mb")


def up_limit_mb() -> int:
    return _get_limit_mb("cross_up_limit_mb")


def limit_mb() -> int:
    """兼容旧接口：返回下载限速。"""
    return down_limit_mb()


def set_limits(down=None, up=None) -> dict:
    if down is not None:
        try:
            db.set_setting("cross_down_limit_mb", max(0, int(down or 0)))
        except Exception:
            pass
    if up is not None:
        try:
            db.set_setting("cross_up_limit_mb", max(0, int(up or 0)))
        except Exception:
            pass
    return {"cross_down_limit_mb": down_limit_mb(),
            "cross_up_limit_mb": up_limit_mb()}


def set_limit_mb(v) -> int:
    """兼容旧接口：同时设置下载和上传限速。"""
    try:
        n = max(0, int(v or 0))
    except Exception:
        n = 0
    set_limits(down=n, up=n)
    return n


def _limit_bps(kind: str = "down") -> int:
    mb = down_limit_mb() if kind == "down" else up_limit_mb()
    return mb * 1024 * 1024


_rate_lock_down = threading.Lock()
_rate_next_down = [0.0]
_rate_lock_up = threading.Lock()
_rate_next_up = [0.0]


# ---------- 实时上下行速度 ----------
_NET_WINDOW = 3.0
_net_lock = threading.Lock()
_net_events = {"down": [], "up": []}


def _net_add(kind: str, nbytes: int):
    if nbytes <= 0:
        return
    now = time.time()
    cutoff = now - _NET_WINDOW
    with _net_lock:
        arr = [e for e in _net_events[kind] if e[0] >= cutoff]
        arr.append((now, nbytes))
        _net_events[kind] = arr


def net_speed() -> dict:
    now = time.time()
    cutoff = now - _NET_WINDOW
    with _net_lock:
        out = {}
        for kind in ("down", "up"):
            arr = [e for e in _net_events[kind] if e[0] >= cutoff]
            _net_events[kind] = arr
            out[kind] = sum(b for _, b in arr) / _NET_WINDOW
    return out


def _throttle_bps(nbytes: int, kind: str = "down"):
    """跨盘下载/上传限速（各自独立的简化令牌桶）。"""
    bps = _limit_bps(kind)
    if bps <= 0 or nbytes <= 0:
        return
    if kind == "up":
        lock, nxt = _rate_lock_up, _rate_next_up
    else:
        lock, nxt = _rate_lock_down, _rate_next_down
    with lock:
        now = time.time()
        nxt[0] = max(nxt[0], now) + float(nbytes) / bps
        wait = nxt[0] - now
    if wait > 0:
        time.sleep(min(wait, 1.0))


# ---------- 枚举 ----------
def enumerate_source(adapter, folder_id, prefix="", depth=0):
    """递归枚举文件夹；空目录也生成一条 is_dir 记录。"""
    if depth > 40:
        return []
    out = []
    for x in adapter.list_dir(str(folder_id)):
        name = str(x.get("name") or "").strip()
        if not name:
            continue
        rel = (prefix + "/" + name) if prefix else name
        if x.get("is_dir"):
            sub = enumerate_source(adapter, x.get("id"), rel, depth + 1)
            if not sub:
                out.append({"source_file_id": str(x.get("id") or ""),
                            "rel_path": rel, "name": name, "size": 0,
                            "is_dir": True})
            out.extend(sub)
        else:
            out.append({
                "source_file_id": str(x.get("id") or ""),
                "rel_path": rel,
                "name": name,
                "size": int(x.get("size") or 0),
                "is_dir": False,
                "md5": _norm_hash(x.get("md5"), 32),
                "sha1": _norm_hash(x.get("sha1"), 40),
            })
    return out


def _hash_for(adapter, item, need_md5, need_sha1):
    md5 = _norm_hash(item.get("md5"), 32)
    sha1 = _norm_hash(item.get("sha1"), 40)
    if (need_md5 and not md5) or (need_sha1 and not sha1):
        try:
            h = adapter.file_hash(str(item.get("id") or "")) or {}
        except Exception:
            h = {}
        if need_md5 and not md5:
            md5 = _norm_hash(h.get("md5"), 32)
        if need_sha1 and not sha1:
            sha1 = _norm_hash(h.get("sha1"), 40)
    return md5, sha1


def _split_path_parts(value) -> list[str]:
    raw = str(value or "").replace("\\", "/")
    return [p for p in raw.split("/") if p and p not in (".", "..")]


def _source_parts_for_file(task: dict, f: dict) -> list[str]:
    """文件在来源网盘中的完整路径段（相对网盘根）。"""
    parts = _split_path_parts(task.get("source_parent_path"))
    name = str(f.get("name") or "")
    if int(task.get("is_dir") or 0):
        parts.extend(_split_path_parts(task.get("name")))
        rel_parts = _split_path_parts(f.get("rel_path") or name)
        if rel_parts:
            parts.extend(rel_parts)
        elif name:
            parts.append(name)
    elif name:
        parts.append(name)
    return parts


def _local_name_index(root: Path, cache: dict) -> dict:
    """所选本地目录的文件名索引（懒加载，全目录搜索兜底用）。"""
    idx = cache.get("name_index")
    if idx is not None:
        return idx
    idx = {}
    try:
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = sorted(d for d in dirnames
                                 if not d.startswith("."))
            base = Path(dirpath)
            for fn in filenames:
                if fn.startswith("."):
                    continue
                idx.setdefault(fn, []).append(base / fn)
            if len(idx) > 200000:
                break
    except Exception:
        pass
    cache["name_index"] = idx
    return idx


def _find_local_source(task: dict, f: dict, local_dir: str, cache: dict):
    """在所选本地目录查找同名文件。

    顺序：本地目录 + 网盘完整路径精确对应 → 去掉网盘前导层（本地路径多/少
    一级）继续对应 → 回退到本地目录下全目录按文件名搜索。
    """
    raw = str(local_dir or "").strip()
    if not raw:
        return None
    try:
        root = Path(raw)
        if not root.is_dir():
            return None
    except Exception:
        return None
    full = _source_parts_for_file(task, f)
    if not full:
        return None
    try:
        cand = root.joinpath(*full)
        if cand.is_file():
            return cand
        for i in range(1, len(full)):
            cand = root.joinpath(*full[i:])
            if cand.is_file():
                return cand
        matches = _local_name_index(root, cache).get(full[-1]) or []
        if not matches:
            return None
        if len(matches) == 1:
            return matches[0]

        def _score(p: Path):
            segs = p.parts
            common = 0
            for a, b in zip(reversed(segs), reversed(full)):
                if a == b:
                    common += 1
                else:
                    break
            return (common, -abs(len(segs) - len(full)))

        return sorted(matches, key=_score, reverse=True)[0]
    except Exception:
        return None


def scan_folder(adapter, folder_id, name, need_md5=False, need_sha1=False,
                should_cancel=None, on_progress=None, max_files=None,
                max_dirs=None):
    """BFS 并发枚举目录；hash 只取列表字段（缺失的执行时再取）。

    返回 (files, directories, truncated_reason)。
    files 里包含目录记录（is_dir=1，带 files_total/size_total）。
    """
    from concurrent.futures import ThreadPoolExecutor, as_completed
    max_files = int(max_files or MAX_SCAN_FILES)
    max_dirs = int(max_dirs or MAX_SCAN_DIRS)
    files = []
    dir_stats = {}
    empty_dirs = []
    errors = []
    directories = 0
    reason = ""
    queue = [(str(folder_id), "", 0)]
    pending_retry = []
    retry_round = 0
    max_retry_rounds = 1

    def bump(rel, size):
        parts = rel.split("/")
        for i in range(1, len(parts)):
            p = "/".join(parts[:i])
            st = dir_stats.setdefault(p, {"total": 0, "size": 0})
            st["total"] += 1
            st["size"] += size

    def consume_items(prefix, depth, items):
        nonlocal reason
        for x in items:
            nm = str(x.get("name") or "").strip()
            if not nm:
                continue
            rel = (prefix + "/" + nm) if prefix else nm
            if x.get("is_dir"):
                if depth + 1 > MAX_SCAN_DEPTH:
                    reason = f"目录层级超过 {MAX_SCAN_DEPTH} 层，已停止枚举"
                    break
                queue.append((x.get("id"), rel, depth + 1))
            else:
                if len(files) >= max_files:
                    reason = f"文件数量超过 {max_files} 个，已停止枚举"
                    break
                size = int(x.get("size") or 0)
                files.append({
                    "source_file_id": str(x.get("id") or ""),
                    "rel_path": rel, "name": nm,
                    "size": size, "is_dir": False,
                    "md5": _norm_hash(x.get("md5"), 32),
                    "sha1": _norm_hash(x.get("sha1"), 40),
                })
                bump(rel, size)

    with ThreadPoolExecutor(max_workers=SCAN_CONCURRENCY) as pool:
        while not reason:
            if should_cancel and should_cancel():
                reason = "cancelled"
                break
            if not queue:
                # 目录列举失败（常见于网盘限流）先按冷却时间补扫一轮，避免直接漏目录
                if pending_retry and retry_round < max_retry_rounds:
                    retry_round += 1
                    wait_s = 2.0 * retry_round
                    print(f"[cross] 目录列举失败 {len(pending_retry)} 个，"
                          f"等待 {wait_s:.1f}s 后补扫", flush=True)
                    time.sleep(wait_s)
                    for item in pending_retry:
                        queue.append(item)
                    pending_retry.clear()
                    continue
                break
            if directories >= max_dirs:
                reason = f"目录数量超过 {max_dirs} 个，已停止枚举"
                break
            batch = queue[:SCAN_CONCURRENCY]
            queue = queue[SCAN_CONCURRENCY:]
            futs = {pool.submit(adapter.list_dir, str(fid)): (fid, prefix, depth)
                    for fid, prefix, depth in batch}
            for fut in as_completed(futs):
                fid, prefix, depth = futs[fut]
                _list_failed = False
                try:
                    items = fut.result()
                except Exception as e:
                    items = []
                    _list_failed = True
                    if retry_round < max_retry_rounds:
                        pending_retry.append((fid, prefix, depth))
                    else:
                        errors.append("%s: %s" % (prefix or "/", e))
                directories += 1
                # 列举失败不能记成「空目录」：那会把失败目录下的文件全部漏掉，
                # 任务却显示 100% 完成。
                if not _list_failed:
                    if not items and prefix:
                        empty_dirs.append(prefix)
                    consume_items(prefix, depth, items)
                    if reason:
                        break
            if on_progress:
                on_progress(directories, len(files))
    if reason == "cancelled":
        return files, directories, reason
    # 目录记录
    for rel, st in dir_stats.items():
        files.append({
            "source_file_id": "", "rel_path": rel,
            "name": rel.rsplit("/", 1)[-1], "size": 0, "is_dir": True,
            "files_total": st["total"], "size_total": st["size"],
        })
    for rel in empty_dirs:
        if rel in dir_stats:
            continue
        files.append({
            "source_file_id": "", "rel_path": rel,
            "name": rel.rsplit("/", 1)[-1], "size": 0, "is_dir": True,
            "files_total": 0, "size_total": 0,
        })
    if errors:
        msg = "部分目录列举失败：%s" % "；".join(errors[:3])
        reason = (reason + "；" + msg) if reason else msg
    return files, directories, reason


def create_scanned_task(name, source_drive, target_drive, target_parent_id,
                        target_parent_path, conflict, is_dir, source_file_id,
                        files, reason="", local_dir="", source_parent_path=""):
    _files = list(files or [])
    _reason = str(reason or "").strip()
    tid = db.create_cross_task({
        "name": name,
        "source_drive": source_drive,
        "target_drive": target_drive,
        "target_parent_id": str(target_parent_id or "0"),
        "target_parent_path": str(target_parent_path or ""),
        "conflict": conflict,
        "is_dir": 1 if is_dir else 0,
        "source_file_id": str(source_file_id or ""),
        "source_parent_path": str(source_parent_path or "").strip(),
        "local_dir": str(local_dir or "").strip(),
        # 先 scanned=0，明细写完与 scanned=1 在同一事务里提交
        "scanned": 0,
        # 一个文件都没扫到且有扫描错误：标失败，不能创建成 0 文件的成功任务
        "status": ("failed" if (not _files and _reason) else "pending"),
        "error": (_reason or None),
        "instant_ok": 1 if instant_supported(config.account_type(source_drive),
                                             config.account_type(target_drive)) else 0,
    })
    db.replace_cross_files(tid, _files, scanned=1)
    return tid


def create_tasks(source_drive: str, items: list, target_drive: str,
                 target_parent_id: str, target_parent_path: str,
                 conflict: str, local_dir: str = "",
                 source_parent_path: str = "") -> dict:
    """为每个选中项创建一条任务；文件夹展开成文件明细。"""
    if not source_drive or not target_drive:
        raise ValueError("请选择目标网盘")
    if str(source_drive) == str(target_drive):
        raise ValueError("源网盘和目标网盘不能相同")
    conflict = conflict if conflict in ("skip", "rename", "overwrite") else "skip"
    ids = []
    for it in items or []:
        name = str(it.get("name") or "").strip()
        if not name:
            continue
        is_dir = bool(it.get("is_dir"))
        tid = db.create_cross_task({
            "name": name,
            "source_drive": source_drive,
            "target_drive": target_drive,
            "target_parent_id": str(target_parent_id or "0"),
            "target_parent_path": str(target_parent_path or ""),
            "conflict": conflict,
            "is_dir": 1 if is_dir else 0,
            "source_file_id": str(it.get("id") or ""),
            "source_parent_path": str(source_parent_path or "").strip(),
            "local_dir": str(local_dir or "").strip(),
            "scanned": 0 if is_dir else 1,
            "status": "pending",
            "instant_ok": 1 if instant_supported(config.account_type(source_drive),
                                                config.account_type(target_drive)) else 0,
        })
        if not is_dir:
            db.replace_cross_files(tid, [{
                "source_file_id": str(it.get("id") or ""),
                "rel_path": name, "name": name,
                "size": int(it.get("size") or 0), "is_dir": False,
            }], scanned=1)
        ids.append(tid)
    if ids:
        wake()
    return {"ok": True, "count": len(ids), "ids": ids}


# ---------- 队列 ----------
def start():
    global _thread
    with _lock:
        if _thread and _thread.is_alive():
            return
        try:
            db.reset_cross_running()
        except Exception:
            traceback.print_exc()
        _cleanup_all_cache()
        _thread = threading.Thread(target=_loop, name="cross-tasks",
                                   daemon=True)
        _thread.start()


def stop():
    _stop.set()
    _wake.set()


def wake():
    _wake.set()


def _cleanup_all_cache():
    try:
        root = cache_root()
        for d in root.iterdir():
            if d.is_dir() and d.name.startswith("task_"):
                shutil.rmtree(d, ignore_errors=True)
    except Exception:
        traceback.print_exc()


def _loop():
    while not _stop.is_set():
        task = None
        try:
            rows = db.cross_pending_tasks()
            task = rows[0] if rows else None
        except Exception:
            traceback.print_exc()
        if not task:
            _wake.wait(2)
            _wake.clear()
            continue
        try:
            _run_task(task)
        except Exception as e:
            traceback.print_exc()
            try:
                db.update_cross_task(task["id"], status="failed",
                                     error=f"{type(e).__name__}: {e}",
                                     speed=0, finished_at=time.time())
            except Exception:
                pass


# ---------- 执行 ----------
def _ensure_rel_dir(adapter, root_id: str, rel_dir: str, cache: dict) -> str:
    rel_dir = str(rel_dir or "").strip("/")
    if not rel_dir:
        return str(root_id)
    cur = str(root_id)
    for part in [p for p in rel_dir.split("/") if p]:
        key = (cur, part)
        if key in cache:
            cur = cache[key]
            continue
        found = None
        try:
            for x in adapter.list_dir(cur):
                if x.get("is_dir") and str(x.get("name") or "") == part:
                    found = x.get("id")
                    break
        except Exception:
            found = None
        if not found:
            found = adapter.mkdir(cur, part)
        cur = str(found or "")
        cache[key] = cur
    return cur


def _existing_files(adapter, dir_id: str, cache: dict) -> dict:
    key = str(dir_id)
    if key in cache:
        return cache[key]
    out = {}
    try:
        for x in adapter.list_dir(key):
            if not x.get("is_dir"):
                out[str(x.get("name") or "")] = x.get("id")
    except Exception:
        # 列举失败绝不能当空目录：否则 skip/rename 冲突检测失效，可能静默覆盖
        return None
    cache[key] = out
    return out


def _unique_name(name: str, taken: dict) -> str:
    if name not in taken:
        return name
    base, dot, ext = name.rpartition(".")
    if not dot:
        base, ext = name, ""
    n = 1
    while True:
        cand = f"{base} ({n})" + (f".{ext}" if ext else "")
        if cand not in taken:
            return cand
        n += 1


def _task_gone(task_id: int) -> bool:
    if int(task_id) in _deleted:
        return True
    try:
        t = db.get_cross_task(task_id)
        if not t:
            return True
        return (t.get("status") or "") in ("paused", "done", "failed")
    except Exception:
        return False


def _update_file(file_id: int, **fields):
    db.update_cross_file(file_id, **fields)


def _speed_tick(state: dict, nbytes: int, file_id: int, task_id: int):
    _net_add("down", nbytes)
    now = time.time()
    if now - state.get("t", 0) < 1.0:
        state["bytes"] = state.get("bytes", 0) + nbytes
        state["total"] = state.get("total", 0) + nbytes
        return
    spd = state.get("bytes", 0) / max(0.001, now - state.get("t", now))
    state["bytes"] = 0
    state["t"] = now
    state["total"] = state.get("total", 0) + nbytes
    fsize = int(state.get("file_size") or 0)
    pct = round(100.0 * state["total"] / fsize, 2) if fsize > 0 else 0.0
    try:
        _update_file(file_id, speed=spd, size_done=state["total"],
                     progress=min(99.9, max(0.0, pct)))
        db.update_cross_task(task_id, speed=spd)
        db.refresh_cross_counts(task_id)
    except Exception:
        pass


def _upload_tick(state: dict, sent: int, file_id: int, task_id: int, size: int):
    """记录上传回调的已传字节；速度/进度由上传监控线程每 1 秒按滑动窗口更新。"""
    if sent > state.get("sent", 0):
        state["sent"] = sent
    delta = state["sent"] - state.get("net_last", 0)
    if delta > 0:
        state["net_last"] = state["sent"]
        _net_add("up", delta)


def _active_net_speed() -> dict:
    """当前跨盘活动文件的实时上下行速度（跨盘任务串行执行，同一时刻只有一个活动文件）。"""
    down = 0.0
    up = 0.0
    try:
        for t in db.cross_pending_tasks():
            for f in db.cross_running_files(int(t["id"])):
                sp = float(f.get("speed") or 0)
                if sp <= 0:
                    continue
                mode = str(f.get("mode") or "")
                if mode == "downloading":
                    down += sp
                elif mode in ("relay", "instant"):
                    up += sp
    except Exception:
        pass
    return {"down": down, "up": up}


def _valid_content_range(value, start: int, end: int, total: int) -> bool:
    m = re.match(r"bytes\s+(\d+)-(\d+)/(\d+)", str(value or ""))
    if not m:
        return False
    return (int(m.group(1)) == start and int(m.group(2)) == end
            and int(m.group(3)) == total)


def _retry_after_seconds(value, default: float = 30.0) -> float:
    try:
        n = int(str(value or "").strip())
        return max(0.0, min(float(n), 300.0))
    except Exception:
        return default


def _download(source, fid: str, dest: Path, should_cancel, state: dict,
              file_id: int, task_id: int, size: int = 0):
    """Range 分片并发下载（对齐 LitePan）：动态取片、换链、429 冷却、连续前缀。"""
    url = source.get_download_url(fid)
    if not url:
        raise RuntimeError("无法获取源文件下载地址")
    headers = {}
    try:
        headers.update(source.download_headers() or {})
    except Exception:
        pass
    try:
        ua = source.download_user_agent()
        if ua:
            headers.setdefault("User-Agent", ua)
    except Exception:
        pass
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    total = int(size or 0)
    if total <= 0:
        h = dict(headers)
        h["Range"] = "bytes=0-0"
        try:
            with httpx.stream("GET", url, headers=h, follow_redirects=True,
                              timeout=httpx.Timeout(30, read=30)) as r:
                cr = str(r.headers.get("content-range") or "")
                if "/" in cr:
                    total = int(cr.rsplit("/", 1)[1])
        except Exception:
            total = 0
        if total <= 0:
            raise RuntimeError("无法获取源文件大小")
    state["file_size"] = total
    try:
        if part.exists():
            part.unlink()
    except Exception:
        pass
    with open(part, "wb") as f:
        f.truncate(total)

    # 分片自适应：小文件切细一些，避免尾声只剩一两个分片速度骤降
    CHUNK = min(10 * 1024 * 1024, max(2 * 1024 * 1024, total // 24))
    WORKERS = 8
    parts = []
    pos = 0
    while pos < total:
        parts.append((pos, min(pos + CHUNK, total) - 1))
        pos += CHUNK

    lock = threading.Lock()
    link = {"url": url, "gen": 0}
    refresh_lock = threading.Lock()
    cooldown = {"until": 0.0}
    next_idx = [0]
    written = {}
    total_written = [0]
    prefix = [0]

    def advance_prefix():
        while prefix[0] < total:
            i = prefix[0] // CHUNK
            s, e = parts[i]
            if written.get(i, 0) >= (e - s + 1):
                prefix[0] = e + 1
            else:
                break

    def refresh_link(bad_gen):
        with refresh_lock:
            if link["gen"] != bad_gen:
                return True
            if link["gen"] >= 8:
                return False
            try:
                new = source.get_download_url(fid)
            except Exception:
                new = ""
            if not new:
                return False
            link["url"] = new
            link["gen"] += 1
            return True

    def wait_cooldown():
        while True:
            with lock:
                until = cooldown["until"]
            delay = until - time.time()
            if delay <= 0:
                return
            if should_cancel():
                raise RuntimeError("__cancelled__")
            time.sleep(min(delay, 1.0))

    def fetch_part(index, s, e):
        attempt = 0
        while True:
            if should_cancel():
                raise RuntimeError("__cancelled__")
            wait_cooldown()
            with lock:
                u = link["url"]
                gen = link["gen"]
            h = dict(headers)
            h["Range"] = f"bytes={s}-{e}"
            try:
                with httpx.stream("GET", u, headers=h,
                                  follow_redirects=True,
                                  timeout=httpx.Timeout(30, read=120)) as r:
                    status = r.status_code
                    if status in (401, 403, 404):
                        if refresh_link(gen):
                            continue
                        raise RuntimeError(
                            f"源盘下载 HTTP {status}，换链次数已用尽")
                    if status == 429:
                        ra = _retry_after_seconds(
                            r.headers.get("retry-after"))
                        with lock:
                            cooldown["until"] = max(cooldown["until"],
                                                    time.time() + ra)
                        attempt += 1
                        if attempt >= 6:
                            raise RuntimeError("源盘下载 HTTP 429")
                        continue
                    if status == 408 or status >= 500:
                        attempt += 1
                        if attempt >= 6:
                            raise RuntimeError(f"源盘下载 HTTP {status}")
                        time.sleep(min(4.0, 0.5 * (2 ** (attempt - 1))))
                        continue
                    if status == 200:
                        raise RuntimeError("__no_range__")
                    if status != 206:
                        raise RuntimeError(f"源盘下载 HTTP {status}")
                    if not _valid_content_range(
                            r.headers.get("content-range"), s, e, total):
                        raise RuntimeError("Range 响应与请求不匹配")
                    with open(part, "r+b") as f:
                        f.seek(s)
                        # 重试时先退回该分片已计入的字节，避免进度/速度重复累加
                        with lock:
                            _prev = written.get(index, 0)
                            written[index] = 0
                            total_written[0] = max(0, total_written[0] - _prev)
                        for chunk in r.iter_bytes(256 * 1024):
                            if should_cancel():
                                raise RuntimeError("__cancelled__")
                            f.write(chunk)
                            _throttle_bps(len(chunk))
                            _net_add("down", len(chunk))
                            with lock:
                                written[index] = written.get(index, 0) + len(chunk)
                                total_written[0] += len(chunk)
                                advance_prefix()
                    return
            except RuntimeError as e:
                msg = str(e)
                if msg in ("__cancelled__", "__no_range__"):
                    raise
                if "换链次数已用尽" in msg:
                    raise
                attempt += 1
                if attempt >= 6:
                    raise
                time.sleep(min(4.0, 0.5 * (2 ** (attempt - 1))))
            except Exception:
                attempt += 1
                if attempt >= 6:
                    raise
                time.sleep(min(4.0, 0.5 * (2 ** (attempt - 1))))

    def worker():
        while True:
            with lock:
                i = next_idx[0]
                if i >= len(parts):
                    return
                next_idx[0] += 1
            s, e = parts[i]
            fetch_part(i, s, e)

    stop = threading.Event()

    def monitor():
        last_t = time.time()
        last_d = 0
        while not stop.is_set():
            time.sleep(1)
            with lock:
                d = total_written[0]
            now = time.time()
            spd = (d - last_d) / max(0.001, now - last_t)
            last_d, last_t = d, now
            pct = round(100.0 * d / total, 2) if total else 0.0
            try:
                _update_file(file_id, speed=spd, size_done=d,
                             progress=min(99.9, max(0.0, pct)))
                db.update_cross_task(task_id, speed=spd)
                db.refresh_cross_counts(task_id)
            except Exception:
                pass

    mon = threading.Thread(target=monitor, daemon=True)
    mon.start()
    fallback = [False]
    try:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=WORKERS) as pool:
            futs = [pool.submit(worker) for _ in range(WORKERS)]
            for f in futs:
                try:
                    f.result()
                except RuntimeError as e:
                    if str(e) == "__no_range__":
                        fallback[0] = True
                        raise
                    raise
    except RuntimeError as e:
        if fallback[0] or str(e) == "__no_range__":
            stop.set()
            try:
                mon.join(timeout=2)
            except Exception:
                pass
            _download_single(url, headers, part, should_cancel, state,
                             file_id, task_id)
            part.replace(dest)
            return
        raise
    finally:
        stop.set()
        try:
            mon.join(timeout=2)
        except Exception:
            pass
    part.replace(dest)


def _download_single(url, headers, part, should_cancel, state, file_id, task_id):
    with httpx.stream("GET", url, headers=headers, follow_redirects=True,
                      timeout=httpx.Timeout(60.0, read=600.0)) as r:
        if r.status_code not in (200, 206):
            raise RuntimeError(f"下载失败（HTTP {r.status_code}）")
        with open(part, "wb") as f:
            for chunk in r.iter_bytes(256 * 1024):
                if not chunk:
                    continue
                if should_cancel():
                    raise RuntimeError("__cancelled__")
                f.write(chunk)
                _throttle_bps(len(chunk))
                _speed_tick(state, len(chunk), file_id, task_id)


def _scan_cancelled(task_id: int) -> bool:
    try:
        t = db.get_cross_task(task_id)
        return (not t) or ((t.get("status") or "") in ("paused", "done", "failed")) \
            or (int(task_id) in _deleted)
    except Exception:
        return False


def _scan_task(task: dict, src) -> bool:
    """兼容旧任务：并发枚举源文件夹，完成后一次性写入。"""
    tid = int(task["id"])
    name = str(task.get("name") or "")
    print(f"[cross] scan start task={tid} name={name}", flush=True)
    db.update_cross_task(tid, status="scanning", speed=0, files_total=0)
    files, dirs, reason = scan_folder(
        src, task.get("source_file_id"), name,
        should_cancel=lambda: _scan_cancelled(tid),
        on_progress=lambda d, n: db.update_cross_task(tid, files_total=n))
    print(f"[cross] scan end task={tid} files={len(files)} dirs={dirs} reason={reason}",
          flush=True)
    if reason == "cancelled" or _scan_cancelled(tid):
        return False
    # 明细 + 计数 + scanned=1 一次事务提交，避免崩溃后重复扫描插入
    db.replace_cross_files(tid, files, scanned=1, status="running")
    if reason:
        db.update_cross_task(tid, error=reason)
    return True


def _order_cross_files_for_run(files: list) -> list:
    """按任务面板树展示顺序排列文件/目录（目录在前、名称升序，深度优先）。

    面板列表按 id DESC（最新在最上），任务内部按树的可见顺序从上到下处理。
    """
    from collections import defaultdict
    children = defaultdict(list)
    for f in files or []:
        rel = str(f.get("rel_path") or "")
        parent = rel.rsplit("/", 1)[0] if "/" in rel else ""
        children[parent].append(f)
    for arr in children.values():
        arr.sort(key=lambda x: (0 if int(x.get("is_dir") or 0) else 1,
                                str(x.get("name") or "")))
    out = []
    added = set()

    def walk(parent: str):
        for f in children.get(parent, []):
            fid = f.get("id")
            if fid in added:
                continue
            added.add(fid)
            out.append(f)
            if int(f.get("is_dir") or 0):
                walk(str(f.get("rel_path") or ""))

    walk("")
    for f in files or []:
        fid = f.get("id")
        if fid not in added:
            added.add(fid)
            out.append(f)
    return out


def _run_task(task: dict):
    tid = int(task["id"])
    if _task_gone(tid):
        return
    src = get_adapter(task["source_drive"])
    tgt = get_adapter(task["target_drive"])
    src.ensure_auth()
    tgt.ensure_auth()
    if int(task.get("is_dir") or 0) and not int(task.get("scanned") or 0):
        if not _scan_task(task, src):
            return
        task = db.get_cross_task(tid) or task
        if not task:
            return
    db.update_cross_task(tid, status="running", started_at=time.time(),
                         speed=0)
    base = _resolve_target_dir(tgt, task.get("target_parent_path") or "",
                               str(task.get("target_parent_id") or "0"))
    if int(task.get("is_dir") or 0):
        dest_root = _ensure_rel_dir(tgt, base, task["name"], {})
    else:
        dest_root = base

    files = _order_cross_files_for_run(db.list_cross_files(tid))
    old_backups = []
    if not files:
        _err = str(task.get("error") or "").strip()
        if _err:
            db.update_cross_task(tid, status="failed", error=_err,
                                 finished_at=time.time())
        elif not int(task.get("is_dir") or 0):
            # 单文件任务创建后、明细写入前崩溃：不能当成功空任务
            db.update_cross_task(
                tid, status="failed", finished_at=time.time(),
                error="任务明细缺失（添加过程中断），请删除后重新添加")
        else:
            db.update_cross_task(tid, status="done", finished_at=time.time())
        return

    dir_cache = {}
    name_cache = {}
    local_dir = str(task.get("local_dir") or "").strip()
    local_cache = {}
    last_check = [0.0]
    cancelled = [False]
    # 建任务时已按能力表判定：不支持秒传就直接跳过第一阶段（不查 hash、不探测）
    skip_instant = int(task.get("instant_ok") if task.get("instant_ok") is not None else 1) == 0
    _last_cnt = [0.0]

    def _maybe_counts():
        now = time.time()
        if now - _last_cnt[0] >= 1.0:
            _last_cnt[0] = now
            try:
                db.refresh_cross_counts(tid)
            except Exception:
                pass

    def should_cancel():
        now = time.time()
        if now - last_check[0] > 2:
            last_check[0] = now
            try:
                t = db.get_cross_task(tid)
                cancelled[0] = (not t or (t.get("status") or "")
                                in ("paused", "done", "failed")
                                or tid in _deleted)
            except Exception:
                cancelled[0] = False
        return cancelled[0]

    def file_cancelled(fid):
        now = time.time()
        cache = file_cancelled.__dict__
        if fid not in cache or now - cache.get("t_" + str(fid), 0) > 2:
            cache["t_" + str(fid)] = now
            try:
                cf = db.get_cross_file(fid)
                cache[fid] = (not cf) or (cf.get("status") or "") == "paused"
            except Exception:
                cache[fid] = False
        return cache.get(fid, False)

    try:
        # 按任务面板树从上到下的顺序逐个文件处理：
        # 每个文件先做哈希探测，命中秒传直接完成；未命中立即下载+中转上传，
        # 处理完当前文件再进入下一个文件（不再先整批探测再整批中转）。
        for f in files:
            if should_cancel():
                break
            if (f.get("status") or "") in ("done", "skipped", "paused"):
                continue
            if int(f.get("is_dir") or 0):
                try:
                    _ensure_rel_dir(tgt, dest_root, f["rel_path"], dir_cache)
                    _update_file(f["id"], status="done", mode="dir",
                                 progress=100, finished_at=time.time())
                except Exception as e:
                    _update_file(f["id"], status="failed",
                                 error=f"{type(e).__name__}: {e}")
                continue

            rel = str(f.get("rel_path") or f.get("name") or "")
            name = str(f.get("final_name") or f.get("name") or "")
            size = int(f.get("size") or 0)
            rel_dir = rel.rsplit("/", 1)[0] if "/" in rel else ""
            need_probe = (not skip_instant
                          and not int(f.get("probed") or 0))

            if need_probe:
                # 标记当前正在校验的文件，让树内目录/文件显示「校验中/秒传中」
                _update_file(f["id"], status="running", mode="checking",
                             speed=0, progress=0, size_done=0, error=None)
                try:
                    parent = _ensure_rel_dir(tgt, dest_root, rel_dir, dir_cache)
                except Exception as e:
                    _update_file(f["id"], status="failed", mode="",
                                 error=f"创建目标目录失败：{e}")
                    continue

                taken = _existing_files(tgt, parent, name_cache)
                if taken is None:
                    _update_file(f["id"], status="failed", mode="",
                                 error="目标目录列举失败",
                                 finished_at=time.time())
                    db.bump_cross_dirs(tid, rel, failed=1)
                    db.refresh_cross_counts(tid)
                    continue
                if name in taken:
                    if task.get("conflict") == "skip":
                        _update_file(f["id"], status="skipped", mode="", progress=100,
                                     size_done=size, probed=1, final_name=name,
                                     finished_at=time.time())
                        db.bump_cross_dirs(tid, rel, skipped=1)
                        db.refresh_cross_counts(tid)
                        continue
                    if task.get("conflict") == "rename":
                        name = _unique_name(name, taken)
                    else:
                        _old_id = taken[name]
                        _bak = ".wb_old_%s" % _old_id
                        try:
                            tgt.rename(_old_id, _bak)
                            old_backups.append((f["id"], _old_id, parent))
                        except Exception as e:
                            # 改名失败不能继续上传：目标盘可能自动改名出 (1)，
                            # 或直接覆盖旧文件，两条路都和「先备份再覆盖」相反。
                            _update_file(f["id"], status="failed", mode="",
                                         error="旧文件无法让位：%s" % e,
                                         finished_at=time.time())
                            db.bump_cross_dirs(tid, rel, failed=1)
                            db.refresh_cross_counts(tid)
                            continue
                        taken.pop(name, None)
                    taken[name] = ""

                md5 = _norm_hash(f.get("md5"), 32)
                sha1 = _norm_hash(f.get("sha1"), 40)
                if not (md5 or sha1):
                    try:
                        h = src.file_hash(str(f.get("source_file_id") or "")) or {}
                        md5 = _norm_hash(h.get("md5"), 32)
                        sha1 = _norm_hash(h.get("sha1"), 40)
                        if md5 or sha1:
                            _update_file(f["id"], md5=md5, sha1=sha1)
                            f["md5"], f["sha1"] = md5, sha1
                    except Exception:
                        pass

                new_fid = None
                if (md5 or sha1) and not should_cancel():
                    _update_file(f["id"], mode="instant")
                    try:
                        new_fid = tgt.probe_instant_by_hash(
                            parent, name, size, md5=md5, sha1=sha1)
                    except Exception:
                        new_fid = None
                if new_fid:
                    _update_file(f["id"], status="done", mode="instant",
                                 progress=100, size_done=size, probed=1,
                                 final_name=name,
                                 target_file_id=str(new_fid),
                                 finished_at=time.time())
                    taken[name] = str(new_fid)
                    db.bump_cross_dirs(tid, rel, done=1, size_done=size)
                    db.update_cross_task(tid, speed=0)
                    db.refresh_cross_counts(tid)
                    continue
                curf = db.get_cross_file(f["id"]) or {}
                if (curf.get("status") or "") == "paused":
                    continue
                _update_file(f["id"], probed=1, final_name=name,
                             status="pending", mode="", speed=0, progress=0, size_done=0)
                db.refresh_cross_counts(tid)
            else:
                try:
                    parent = _ensure_rel_dir(tgt, dest_root, rel_dir, dir_cache)
                except Exception as e:
                    _update_file(f["id"], status="failed",
                                 error=f"创建目标目录失败：{e}")
                    continue
                if skip_instant:
                    # 不支持秒传：不查 hash、不调秒传，同名处理后直接中转
                    taken = _existing_files(tgt, parent, name_cache)
                    if taken is None:
                        _update_file(f["id"], status="failed",
                                     error="目标目录列举失败",
                                     finished_at=time.time())
                        db.bump_cross_dirs(tid, rel, failed=1)
                        _maybe_counts()
                        continue
                    if name in taken:
                        if task.get("conflict") == "skip":
                            _update_file(f["id"], status="skipped", progress=100,
                                         size_done=size, probed=1, final_name=name,
                                         finished_at=time.time())
                            db.bump_cross_dirs(tid, rel, skipped=1)
                            _maybe_counts()
                            continue
                        if task.get("conflict") == "rename":
                            name = _unique_name(name, taken)
                        else:
                            _old_id = taken[name]
                            _bak = ".wb_old_%s" % _old_id
                            try:
                                tgt.rename(_old_id, _bak)
                                old_backups.append((f["id"], _old_id, parent))
                            except Exception as e:
                                _update_file(f["id"], status="failed",
                                             error="旧文件无法让位：%s" % e,
                                             finished_at=time.time())
                                db.bump_cross_dirs(tid, rel, failed=1)
                                _maybe_counts()
                                continue
                            taken.pop(name, None)
                    taken[name] = ""
                    _update_file(f["id"], probed=1, final_name=name,
                                 status="pending", mode="", speed=0, progress=0, size_done=0)
                else:
                    _update_file(f["id"], probed=1, final_name=name)

            # —— 中转：优先用本地同名文件直接上传；找不到再下载缓存后上传 ——
            db.update_cross_task(tid, speed=0)
            md5 = _norm_hash(f.get("md5"), 32)
            sha1 = _norm_hash(f.get("sha1"), 40)
            local_src = _find_local_source(task, f, local_dir, local_cache)
            local_hit = local_src is not None
            upload_size = size
            upload_alias = None
            if local_hit:
                if str(local_src.name) != str(_safe_name(name)):
                    # 目标文件名被冲突重命名：用符号链接以目标名指向本地文件
                    # 上传，避免上传器按本地原名落盘；link 失败退回中转下载。
                    try:
                        alias_dir = (cache_root() / f"task_{tid}"
                                     / str(f["id"]))
                        alias_dir.mkdir(parents=True, exist_ok=True)
                        upload_alias = alias_dir / _safe_name(name)
                        if upload_alias.exists() or upload_alias.is_symlink():
                            upload_alias.unlink()
                        upload_alias.symlink_to(local_src)
                    except Exception:
                        upload_alias = None
                        local_hit = False
                if local_hit:
                    try:
                        upload_size = int(local_src.stat().st_size) or size
                    except Exception:
                        upload_size = size
                    _update_file(f["id"], status="running", mode="relay",
                                 total_size=size, progress=0, speed=0,
                                 size_done=0, error=None, final_name=name)
            if not local_hit:
                _update_file(f["id"], status="running", mode="downloading",
                             progress=0, speed=0, size_done=0, error=None,
                             final_name=name)
            cached = None
            state = {"t": time.time(), "bytes": 0, "total": 0}

            def _fc(_fid=f["id"]):
                return should_cancel() or file_cancelled(_fid)

            try:
                if local_hit:
                    upload_src = upload_alias if upload_alias is not None else local_src
                else:
                    cached = (cache_root() / f"task_{tid}" / str(f["id"])
                              / _safe_name(name))
                    _download(src, str(f.get("source_file_id") or ""), cached,
                              _fc, state, f["id"], tid, size)
                    if _fc():
                        raise RuntimeError("__cancelled__")
                    upload_src = cached
                    _update_file(f["id"], mode="relay", total_size=size,
                                 speed=0, progress=0, size_done=0)
                # 下载阶段的缓存速度清掉：上传阶段只展示上传速度
                db.update_cross_task(tid, speed=0)
                up = {"t": time.time(), "sent": 0, "last": 0, "by": 0}
                instant_hit = [False]

                def _on_prog(p, tot=None, _s=up, _fid=f["id"], _size=upload_size):
                    if instant_hit[0]:
                        return
                    # cloud189 回调 (已传字节, 总字节)，其余回调百分比
                    sent = int(p or 0) if tot else int(_size * float(p or 0) / 100.0)
                    _upload_tick(_s, sent, _fid, tid, _size)

                def _on_bytes(n, _s=up, _fid=f["id"], _size=upload_size):
                    if instant_hit[0]:
                        return
                    _n = int(n or 0)
                    _throttle_bps(_n, "up")
                    _s["by"] = _s.get("by", 0) + _n
                    _upload_tick(_s, _s["by"], _fid, tid, _size)

                up_info = {}

                def _on_stage(stage, _fid=f["id"]):
                    try:
                        if stage == "hit":
                            instant_hit[0] = True
                            _update_file(_fid, mode="instant", speed=0)
                            db.update_cross_task(tid, speed=0)
                        elif stage == "miss":
                            instant_hit[0] = False
                            _update_file(_fid, mode="relay")
                    except Exception:
                        pass

                up_stop = threading.Event()

                def _up_monitor(_fid=f["id"], _size=upload_size, _tid=tid,
                                _up=up, _stop=up_stop):
                    samples = [(time.time(), 0)]
                    while not _stop.wait(1.0):
                        sent = int(_up.get("sent", 0) or 0)
                        now = time.time()
                        samples.append((now, sent))
                        while len(samples) > 2 and samples[1][0] <= now - 10.0:
                            samples.pop(0)
                        dt = samples[-1][0] - samples[0][0]
                        spd = (max(0.0, samples[-1][1] - samples[0][1]) / dt
                               if dt > 0 else 0.0)
                        pct = (min(99.9, max(0.0, 100.0 * sent / _size))
                               if _size else 0.0)
                        try:
                            _update_file(_fid, speed=spd, progress=pct,
                                         size_done=sent)
                            db.update_cross_task(_tid, speed=spd)
                            db.refresh_cross_counts(_tid)
                        except Exception:
                            pass

                mon_up = threading.Thread(target=_up_monitor, daemon=True,
                                          name="cross-up-speed")
                mon_up.start()
                try:
                    # 本地命中的文件不是来源盘原件，不能用来源盘 hash 预判；
                    # 留空让上传器按本地文件实时计算，避免内容不同被误秒传。
                    _pre_md5 = "" if local_hit else md5
                    _pre_sha1 = "" if local_hit else sha1
                    tgt.upload(str(upload_src), parent, pre_md5=_pre_md5,
                               pre_sha1=_pre_sha1,
                               allow_instant=True, should_cancel=_fc,
                               on_progress=_on_prog, on_bytes=_on_bytes,
                               up_info=up_info, on_stage=_on_stage)
                finally:
                    up_stop.set()
                    mon_up.join(timeout=2)
                # 中转时用本地 hash 命中秒传的，记成秒传（不再算中转）
                _update_file(f["id"], status="done",
                             mode=("instant" if up_info.get("instant") else "relay"),
                             progress=100, size_done=size, speed=0,
                             finished_at=time.time())
                db.bump_cross_dirs(tid, rel, done=1, size_done=size)
            except Exception as e:
                msg = str(e)
                if msg == "__cancelled__" or _fc():
                    cur2 = db.get_cross_file(f["id"]) or {}
                    if (cur2.get("status") or "") != "paused":
                        _update_file(f["id"], status="pending", speed=0)
                    break
                _update_file(f["id"], status="failed", speed=0,
                             error=f"{type(e).__name__}: {msg}"[:300])
                db.bump_cross_dirs(tid, rel, failed=1)
            finally:
                try:
                    if cached is not None and cached.exists():
                        cached.unlink()
                except Exception:
                    pass
                try:
                    if upload_alias is not None and upload_alias.is_symlink():
                        upload_alias.unlink()
                except Exception:
                    pass
                db.update_cross_task(tid, speed=0)
            db.refresh_cross_counts(tid)

        # 覆盖模式：只有对应文件成功后才删除已改名的旧文件
        for _fid, _old_id, _parent in old_backups:
            try:
                _cur = db.get_cross_file(_fid) or {}
                if (_cur.get("status") or "") == "done":
                    tgt.delete([_old_id], parent_id=_parent)
            except Exception:
                pass

        if skip_instant and not should_cancel():
            for f in files:
                if not int(f.get("is_dir") or 0):
                    continue
                cur_f = db.get_cross_file(f["id"]) or {}
                if (cur_f.get("status") or "") in ("done", "skipped", "failed"):
                    continue
                try:
                    _ensure_rel_dir(tgt, dest_root, f["rel_path"], dir_cache)
                    _update_file(f["id"], status="done", mode="dir",
                                 progress=100, finished_at=time.time())
                    db.bump_cross_dirs(tid, f["rel_path"], done=1)
                except Exception as e:
                    _update_file(f["id"], status="failed",
                                 error=f"{type(e).__name__}: {e}")

        db.refresh_cross_counts(tid)
        cur = db.get_cross_task(tid)
        if not cur:
            return
        if (cur.get("status") or "") == "paused":
            return
        total = int(cur.get("files_total") or 0)
        done = int(cur.get("files_done") or 0)
        skipped = int(cur.get("files_skipped") or 0)
        failed = int(cur.get("files_failed") or 0)
        _scan_note = str(cur.get("error") or "")
        _final_err = (f"失败 {failed} 个文件" if failed else
                      (_scan_note or None))
        remain = max(0, total - done - skipped - failed)
        if remain > 0:
            # 还有没跑完的文件（被手动暂停/中途取消）：不能标完成，
            # 保持 paused，任务面板留在「进行中」，点「开始」可继续。
            db.update_cross_task(
                tid, status=("failed" if failed else "paused"), speed=0,
                error=_final_err,
                finished_at=(time.time() if failed else None))
            return
        db.update_cross_task(
            tid, status=("failed" if failed else "done"),
            error=_final_err, speed=0, finished_at=time.time())
    finally:
        try:
            shutil.rmtree(cache_root() / f"task_{tid}", ignore_errors=True)
        except Exception:
            pass


# ---------- 操作 ----------
def pause(task_id: int):
    db.update_cross_task(task_id, status="paused", speed=0)
    _wake.set()


def resume(task_id: int):
    t = db.get_cross_task(task_id)
    if not t:
        return
    st = t.get("status") or ""
    # done 但还有没跑完的文件（旧数据）也要能继续
    if st in ("paused", "failed") or (st == "done" and not _task_complete(t)):
        db.update_cross_task(task_id, status="pending", error=None,
                             finished_at=None)
        _wake.set()


def retry(task_id: int):
    t = db.get_cross_task(task_id) or {}
    if (t.get("status") or "") in ("running", "scanning"):
        raise ValueError("任务正在运行，请先暂停再重试")
    files = db.list_cross_files(task_id)
    for f in files:
        if (f.get("status") or "") in ("failed", "skipped", "running"):
            db.update_cross_file(f["id"], status="pending", error=None,
                                 mode="", speed=0, progress=0, size_done=0,
                                 probed=0)
    db.update_cross_task(task_id, status="pending", error=None,
                         finished_at=None, speed=0)
    db.refresh_cross_counts(task_id)
    _wake.set()


def delete(task_id: int):
    _deleted.add(int(task_id))
    _wake.set()
    db.delete_cross_task(task_id)
    try:
        shutil.rmtree(cache_root() / f"task_{int(task_id)}", ignore_errors=True)
    except Exception:
        pass


def pause_all():
    n = 0
    for t in db.cross_pending_tasks():
        if (t.get("status") or "") == "running":
            db.update_cross_task(t["id"], status="paused", speed=0)
            n += 1
        elif (t.get("status") or "") == "pending":
            db.update_cross_task(t["id"], status="paused", speed=0)
            n += 1
        elif (t.get("status") or "") == "scanning":
            db.update_cross_task(t["id"], status="paused", speed=0)
            n += 1
    return n


def resume_all():
    n = 0
    for t in db.list_cross_tasks():
        if (t.get("status") or "") == "paused":
            db.update_cross_task(t["id"], status="pending", error=None,
                                 finished_at=None)
            n += 1
    _wake.set()
    return n


def retry_all_failed():
    n = 0
    for t in db.list_cross_tasks():
        if (t.get("status") or "") == "failed":
            retry(t["id"])
            n += 1
    return n


# ---------- 秒传能力表 ----------
# 2026-11 实测（每个盘取真实文件验证过）：
#   - 123：来源给 md5；目标只收 md5（sha1 秒传只在开放平台接口，网页接口 404）
#   - 天翼 189：来源/目标都是 md5
#   - 光鸭：来源 md5+sha1；目标收 md5（新内容有约 20 秒入库延迟）
#   - 夸克：来源只有小文件能拿 md5（按不支持处理）；目标必须 md5+sha1 同时给
#   - 115：来源 sha1；目标要本地 sign 校验，纯 hash 不可
#   - 阿里：来源 sha1；目标要 proof_code，纯 hash 不可
#   - 百度：来源无可靠 hash；目标要首 256KB 分片 md5，纯 hash 不可
_SOURCE_INSTANT_HASHES = {
    "pan123": ("md5",),
    "cloud189": ("md5",),
    "guangya": ("md5", "sha1"),
    "quark": (),
    "115": ("sha1",),
    "alipan": ("sha1",),
    "baidu": (),
}
# 目标盘要求的指纹（要求全部具备才算支持）
_TARGET_INSTANT_HASHES = {
    "pan123": ("md5",),
    "cloud189": ("md5",),
    "guangya": ("md5",),
    "quark": ("md5", "sha1"),
    "115": (),
    "baidu": (),
    "alipan": (),
}


def instant_supported(source_type: str, target_type: str) -> bool:
    """来源能提供 ∩ 目标要求（要求全齐）→ 是否支持第一阶段直接秒传。"""
    need = _TARGET_INSTANT_HASHES.get(str(target_type or ""), ())
    have = set(_SOURCE_INSTANT_HASHES.get(str(source_type or ""), ()))
    return bool(need) and set(need) <= have


def instant_matrix() -> dict:
    support = {}
    for src in _SOURCE_INSTANT_HASHES:
        support[src] = {dst: instant_supported(src, dst)
                        for dst in _TARGET_INSTANT_HASHES}
    return {
        "source_hashes": {k: list(v) for k, v in _SOURCE_INSTANT_HASHES.items()},
        "target_hashes": {k: list(v) for k, v in _TARGET_INSTANT_HASHES.items()},
        "support": support,
    }


# ---------- 任务面板视图 ----------
def _cross_progress(complete: bool, done_size: int, total_size: int,
                    done_files: int, total_files: int) -> float:
    """跨盘进度按大小计算；没有大小时（空目录/0 字节）才退回按文件数量。

    未全部完成时最大只到 99.99%，避免只剩极小文件时被四舍五入显示成 100%。
    """
    if complete:
        return 100.0
    if total_size > 0:
        pct = 100.0 * done_size / total_size
    elif total_files > 0:
        pct = 100.0 * done_files / total_files
    else:
        pct = 0.0
    pct = round(min(100.0, max(0.0, pct)), 2)
    if pct >= 100.0:
        pct = 99.99
    return pct


def _node_from_row(r: dict, task_status: str = "", active: dict | None = None) -> dict:
    name = str(r.get("final_name") or r.get("name") or "")
    if int(r.get("is_dir") or 0):
        total = int(r.get("files_total") or 0)
        done = int(r.get("files_done") or 0)
        failed = int(r.get("files_failed") or 0)
        skipped = int(r.get("files_skipped") or 0)
        paused_n = int(r.get("paused") or 0)
        size_total = int(r.get("size_total") or 0)
        size_done = int(r.get("size_done") or 0)
        row_st = str(r.get("status") or "")
        rest = max(0, total - done - skipped - failed)
        if failed:
            st, bar = "failed", "fail"
        elif total and (done + skipped) >= total:
            st, bar = "done", ""
        elif total <= 0:
            # 空目录（内部没有文件）：不能按「任务在跑」显示成进行中，
            # 否则一堆空文件夹会一直显示「进行中 0.00 MB/s」。
            if row_st == "done":
                st, bar = "done", ""
            elif row_st == "failed":
                st, bar = "failed", "fail"
            elif task_status == "paused":
                st, bar = "paused", ""
            else:
                st, bar = "pending", ""
        elif task_status == "paused":
            st, bar = "paused", ""
        elif active:
            st, bar = "running", ""
        elif paused_n and paused_n >= rest:
            st, bar = "paused", ""
        else:
            # 任务在跑但该目录下没有正在处理的文件 → 队列中
            st, bar = "pending", ""
        return {
            "name": name, "is_dir": True, "status": st,
            "files_total": total, "files_done": done,
            "files_failed": failed, "files_skipped": skipped,
            "counts": {"total": total, "done": done, "failed": failed,
                       "skipped": skipped},
            "size_total": size_total, "size_done": size_done,
            "progress": _cross_progress(st == "done", size_done, size_total,
                                        done + skipped, total),
            "bar_status": bar,
            "mode": str((active or {}).get("mode") or ""),
            "speed": (float(active.get("speed") or 0) if active else None),
            "children": {},
        }
    st = r.get("status") or "pending"
    if task_status == "paused" and st in ("pending", "running"):
        st = "paused"
    size = int(r.get("size") or 0)
    return {
        "name": name, "is_dir": False, "status": st,
        "files_total": 1,
        "files_done": (1 if st in ("done", "skipped") else 0),
        "files_failed": (1 if st == "failed" else 0),
        "files_skipped": (1 if st == "skipped" else 0),
        "size": size, "size_total": size,
        "size_done": int(r.get("size_done") or 0),
        "progress": float(r.get("progress") or 0),
        "mode": r.get("mode") or "",
        "speed": (float(r.get("speed") or 0) if st == "running" else None),
        "task_id": r.get("task_id"),
        "real_task_id": r.get("id"),
        "file_id": r.get("id"),
        "finished_at": r.get("finished_at"),
        "error": r.get("error"),
        "counts": ({st: 1} if st else {}),
    }


def dir_children(task_id: int, rel: str = "", group: str = "all") -> dict:
    """某个目录的直接子项（按子标签过滤）。

    过滤口径对齐上传任务：
      - running：文件 pending/running/paused；目录要求还有未完成的子孙文件
      - done   ：文件 done/skipped；目录要求有已完成的子孙文件
      - failed ：文件 failed；目录要求有失败的子孙文件
      - all    ：全部
    目录行的计数/大小按子孙文件现算（不信任累加字段）。
    """
    t = db.get_cross_task(task_id) or {}
    tst = str(t.get("status") or "")
    rows = db.cross_dir_children(task_id, rel)
    aggs = {}
    try:
        aggs = db.cross_dir_aggs(task_id, rel)
    except Exception:
        aggs = {}
    out = {}
    try:
        active_files = db.cross_running_files(task_id)
    except Exception:
        active_files = []
    for r in rows:
        name = str(r.get("name") or "")
        rr = dict(r)
        act = None
        if int(rr.get("is_dir") or 0):
            a = aggs.get(name) or {}
            rr["files_total"] = int(a.get("files") or 0)
            rr["files_done"] = int(a.get("done") or 0)
            rr["files_failed"] = int(a.get("failed") or 0)
            rr["files_skipped"] = int(a.get("skipped") or 0)
            rr["paused"] = int(a.get("paused") or 0)
            rr["size_total"] = int(a.get("size_total") or 0)
            rr["size_done"] = int(a.get("size_done") or 0)
            pref = ((rel + "/" + name) if rel else name) + "/"
            for af in active_files:
                if str(af.get("rel_path") or "").startswith(pref):
                    act = af
                    break
        node = _node_from_row(rr, tst, act)
        st = node.get("status") or "pending"
        if node.get("is_dir"):
            c = node.get("counts") or {}
            total = int(c.get("total") or 0)
            done_n = int(c.get("done") or 0) + int(c.get("skipped") or 0)
            fail_n = int(c.get("failed") or 0)
            rest = max(0, total - done_n - fail_n)
            node["empty"] = (int(c.get("total") or 0) <= 0
                             and int((aggs.get(name) or {}).get("subdirs") or 0) <= 0)
            dirs_wait = int((aggs.get(name) or {}).get("dirs_wait") or 0)
            if group == "running":
                # 还有未完成文件，或者子孙里还有没建好的目录（含自己）→ 属于进行中
                if rest <= 0 and dirs_wait <= 0:
                    continue
            if group == "done":
                # 有已完成文件，或者整棵子树都建好了的空目录 → 属于已完成
                if done_n <= 0 and not (dirs_wait <= 0 and total <= 0 and st == "done"):
                    continue
            if group == "failed" and fail_n <= 0:
                continue
        else:
            if group == "running" and st in ("done", "skipped", "failed"):
                continue
            if group == "done" and st not in ("done", "skipped"):
                continue
            if group == "failed" and st != "failed":
                continue
        if node.get("is_dir"):
            # 已完成/失败分类里目录行只展示对应子集，状态跟随分类
            if group == "done":
                node["status"] = "done"
                node["bar_status"] = ""
            elif group == "failed":
                node["status"] = "failed"
                node["bar_status"] = "fail"
        out[name] = node
    return {"root": {"children": out, "loaded": True}}


def children(task_id: int, rels=None, group: str = "all") -> dict:
    out = {}
    for rel0 in (rels or ["__root__"]):
        rel = "" if rel0 in (None, "", "__root__") else str(rel0).strip("/")
        data = dir_children(task_id, rel, group)
        for name, ch in (data.get("root", {}).get("children") or {}).items():
            full = (rel + "/" + name) if rel else name
            out[full] = {
                "is_dir": bool(ch.get("is_dir")),
                "status": ch.get("status"),
                "progress": ch.get("progress"),
                "speed": ch.get("speed"),
                "size_done": ch.get("size_done"),
                "size_total": ch.get("size_total"),
                "mode": ch.get("mode"),
                "error": ch.get("error"),
                "empty": bool(ch.get("empty")),
                "files_total": ch.get("files_total"),
                "files_done": ch.get("files_done"),
                "files_failed": ch.get("files_failed"),
                "files_skipped": ch.get("files_skipped"),
                "counts": ch.get("counts"),
                "has_active": ch.get("status") == "running",
                "has_stopped": ch.get("status") in ("paused", "failed"),
                "bar_status": ch.get("bar_status") or "",
            }
    return {"task_id": task_id, "items": out}


def tree(task_id: int) -> dict:
    return {"task_id": task_id, "root": dir_children(task_id, "", "all")["root"]}


def _task_complete(t: dict) -> bool:
    """任务是否真正完成：所有文件都 done/skipped（失败的不算完成）。"""
    total = int(t.get("files_total") or 0)
    done = int(t.get("files_done") or 0)
    skipped = int(t.get("files_skipped") or 0)
    if total > 0:
        return (done + skipped) >= total
    # 还没有文件记录（空目录/单文件任务）：按状态判断
    return (t.get("status") or "") == "done"


def view(group="running", page=1, page_size=15, drive=None) -> dict:
    rows = db.list_cross_tasks()
    if drive:
        rows = [t for t in rows
                if str(t.get("target_drive") or "") == str(drive)]
    # 分类口径对齐上传任务：
    #   已完成 = 有任意已完成文件（秒传/中转完成、跳过）即可在该分类看到已完成子集；
    #   进行中 = 还有未完成文件；失败 = 有失败文件
    stats = {"running": 0, "done": 0, "failed": 0, "total": len(rows)}
    for _t in rows:
        _total = int(_t.get("files_total") or 0)
        _done = int(_t.get("files_done") or 0)
        _skipped = int(_t.get("files_skipped") or 0)
        _failed = int(_t.get("files_failed") or 0)
        _st = _t.get("status") or "pending"
        _has_done = (_done + _skipped > 0) or (_total <= 0 and _st == "done")
        _has_fail = (_failed > 0 or _st == "failed")
        _remain = max(0, _total - _done - _skipped - _failed)
        _has_running = (_remain > 0 or
                        (_total <= 0 and _st in ("pending", "running", "scanning", "paused")))
        if _has_done:
            stats["done"] += 1
        if _has_fail:
            stats["failed"] += 1
        if _has_running:
            stats["running"] += 1
    items = []
    for t in rows:
        st = t.get("status") or "pending"
        if drive and str(t.get("target_drive") or "") != str(drive):
            continue
        total = int(t.get("files_total") or 0)
        done = int(t.get("files_done") or 0)
        skipped = int(t.get("files_skipped") or 0)
        failed = int(t.get("files_failed") or 0)
        complete = _task_complete(t)
        has_done = (done + skipped > 0) or (total <= 0 and st == "done")
        remain = max(0, total - done - skipped - failed)
        has_running = (remain > 0 or
                       (total <= 0 and st in ("pending", "running", "scanning", "paused")))
        if group == "done":
            if not has_done:
                continue
            display_st = "done"
        elif group == "failed":
            # 有失败文件，或任务本身失败（如扫描/认证报错、文件还没开始跑）
            if failed <= 0 and st != "failed":
                continue
            display_st = "failed"
        elif group == "running":
            if not has_running:
                continue
            # 旧数据：状态标了 done 但还有没跑完的文件 → 当作暂停
            display_st = "paused" if st == "done" else st
        else:
            display_st = "done" if complete else ("paused" if st == "done" else st)
        mode = ""
        try:
            _mc = db.cross_mode_counts(t["id"])
            instant_n = int(_mc.get("instant") or 0)
            relay_n = int(_mc.get("relay") or 0)
        except Exception:
            instant_n = relay_n = 0
        if not int(t.get("is_dir") or 0):
            try:
                _fs = db.list_cross_files(t["id"])
                if _fs:
                    mode = _fs[0].get("mode") or ""
            except Exception:
                mode = ""
        elif display_st == "running":
            # 目录任务：正在跑哪个文件就用那个文件的模式，避免一律显示「秒传中」
            try:
                mode = db.cross_running_mode(t["id"])
            except Exception:
                mode = ""
        _total_size = int(t.get("total_size") or 0)
        _done_size = int(t.get("done_size") or 0)
        items.append({
            "id": str(t["id"]),
            "kind": "cross",
            "file_name": t.get("name") or "",
            "drive": t.get("target_drive") or "",
            "source_drive": t.get("source_drive") or "",
            "target_drive": t.get("target_drive") or "",
            "is_dir": bool(int(t.get("is_dir") or 0)),
            "mode": mode,
            "instant_count": instant_n,
            "relay_count": relay_n,
            "status": display_st,
            "progress": _cross_progress(complete, _done_size, _total_size,
                                        done + skipped, total),
            "speed": float(t.get("speed") or 0) if display_st == "running" else None,
            "size_done": _done_size,
            "size_total": _total_size,
            "size_mode": "fraction",
            "files_total": total,
            "files_done": done,
            "files_failed": failed,
            "files_skipped": skipped,
            "finished_at": t.get("finished_at"),
            "error": t.get("error") if group in ("failed", "all") else None,
            "has_active": display_st in ("running", "scanning", "pending"),
            "has_stopped": display_st in ("paused", "failed"),
            "counts": {"total": total, "done": done, "failed": failed,
                       "skipped": skipped},
            "bar_status": "fail" if failed else "",
        })
    total = len(items)
    pages = max(1, (total + page_size - 1) // page_size)
    start = (max(1, page) - 1) * page_size
    return {
        "tasks": items[start:start + page_size],
        "total": total,
        "pages": pages,
        "page": page,
        "page_size": page_size,
        "stats": stats,
        "stats_all": stats,
        "settings": {"cross_down_limit_mb": down_limit_mb(),
                     "cross_up_limit_mb": up_limit_mb(),
                     "cross_limit_mb": down_limit_mb(),
                     "net": _active_net_speed()},
    }
