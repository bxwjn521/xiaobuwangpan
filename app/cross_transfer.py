"""跨盘转存：把本轮新转存到当前网盘的文件再转存到目标网盘。

策略：
    - 先按文件名 + 大小判断目标目录已有文件（增量跳过）
    - 能拿到源文件 hash 时，优先调用目标盘 probe_instant_by_hash 秒传
    - 秒传未命中或拿不到 hash 时，下载到本地缓存再上传（兜底）
    - 缓存目录：$TRIM_PKGVAR/cross_cache/<run_id>/，上传成功即删，运行结束清空
"""
from __future__ import annotations

import hashlib
import os
import shutil
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx

from . import config
from .registry import get_adapter

_cache_tid_lock = threading.Lock()
_cache_tid_next = 0


def _next_cache_tid() -> int:
    """给跨盘缓存临时下载分配一个不会和正式任务冲突的负 id。"""
    global _cache_tid_next
    with _cache_tid_lock:
        _cache_tid_next -= 1
        return _cache_tid_next


def _fmt_speed(bps) -> str:
    try:
        v = float(bps or 0)
    except Exception:
        v = 0
    if v <= 0:
        return "0 B/s"
    for unit in ("B/s", "KB/s", "MB/s", "GB/s"):
        if v < 1024 or unit == "GB/s":
            return f"{v:.1f} {unit}" if unit != "B/s" else f"{int(v)} B/s"
        v /= 1024
    return "0 B/s"

# 同一时间最多几个文件中转（秒传不占并发）
RELAY_CONCURRENCY = 3


def _relay_workers() -> int:
    """跨盘上传同时文件数；可用环境变量覆盖（1~8）。"""
    try:
        v = int(os.environ.get("WANGPAN_RELAY_CONCURRENCY",
                               RELAY_CONCURRENCY))
    except Exception:
        v = RELAY_CONCURRENCY
    return max(1, min(8, v))

# 各网盘根目录 id；全新模式绝不清空根目录
_ROOT_IDS = {"", "0", "root", "/", "-11"}

_download_lock = threading.Lock()


def cache_root() -> Path:
    p = Path(config.DATA_DIR) / "cross_cache"
    p.mkdir(parents=True, exist_ok=True)
    return p


def run_dir(run_id: int) -> Path:
    return cache_root() / str(int(run_id))


def _safe_name(name: str) -> str:
    """缓存文件名只处理路径分隔符/NUL；冒号等字符在 Linux 上合法，
    清洗掉会导致上传到目标盘的文件名被改写。超长时保留扩展名。"""
    text = str(name or "file").replace("\x00", "_")
    text = text.replace("/", "_").replace("\\", "_")
    if len(text) > 180:
        stem, suffix = os.path.splitext(text)
        text = stem[:max(1, 180 - len(suffix))] + suffix
    return text or "file"


def cleanup_run(run_id: int) -> None:
    """只删除本次 run 自己的缓存目录。"""
    try:
        d = run_dir(run_id)
        if d.exists():
            shutil.rmtree(d, ignore_errors=True)
    except Exception:
        traceback.print_exc()


def cleanup_orphans(active_run_ids: set[int]) -> int:
    """启动时清理不属于活动 run 的残留目录；只碰 cross_cache 下纯数字目录。"""
    removed = 0
    try:
        root = cache_root()
    except Exception:
        return 0
    for entry in root.iterdir():
        try:
            if not entry.is_dir():
                continue
            name = entry.name
            if not name.isdigit():
                continue
            if int(name) in active_run_ids:
                continue
            shutil.rmtree(entry, ignore_errors=True)
            removed += 1
        except Exception:
            traceback.print_exc()
    return removed


def _resolve_target_dir(adapter, path: str, fallback_id: str = "0") -> str:
    """按路径逐级查找目标目录，不存在则创建（与网盘转存一致）。"""
    raw = str(path or "").strip().strip("/")
    parts = [p for p in raw.split("/") if p and p != "根目录"]
    if not parts:
        return str(fallback_id or "0")
    cur = "0"
    for name in parts:
        found = None
        try:
            for x in adapter.list_dir(cur):
                if x.get("is_dir") and str(x.get("name") or "") == name:
                    found = x.get("id")
                    break
        except Exception as e:
            # 列举失败当成「不存在」会 mkdir 出同名重复目录
            raise RuntimeError("读取目标目录失败：%s" % e)
        if not found:
            found = adapter.mkdir(cur, name)
        cur = str(found or "")
        if not cur:
            raise RuntimeError(f"创建目标目录失败：{name}")
    return cur


def _ensure_subdir(adapter, parent_id: str, name: str) -> str:
    parent = str(parent_id or "0")
    try:
        for x in adapter.list_dir(parent):
            if x.get("is_dir") and str(x.get("name") or "") == name:
                return str(x.get("id"))
    except Exception as e:
        raise RuntimeError("读取目标目录失败：%s" % e)
    return str(adapter.mkdir(parent, name))


def _ensure_rel_dir(adapter, parent_id: str, rel: str) -> str:
    cur = str(parent_id or "0")
    for part in [p for p in str(rel or "").replace("\\", "/").split("/")
                 if p and p not in (".", "..")]:
        cur = _ensure_subdir(adapter, cur, part)
    return cur


def _norm_hash(value, length: int) -> str:
    h = str(value or "").strip().lower()
    if len(h) != length:
        return ""
    if any(c not in "0123456789abcdef" for c in h):
        return ""
    return h


def _collect_hashes(source, source_dir_id: str, items: list, log) -> dict:
    """先 list 一次源目录拿列表里的 hash，再对缺失项逐文件询问。"""
    by_name = {}
    try:
        for x in source.list_dir(str(source_dir_id or "0")):
            if x.get("is_dir"):
                continue
            h = {}
            md5 = _norm_hash(x.get("md5"), 32)
            sha1 = _norm_hash(x.get("sha1"), 40)
            if md5:
                h["md5"] = md5
            if sha1:
                h["sha1"] = sha1
            if h:
                by_name[str(x.get("name") or "")] = h
    except Exception as e:
        log("warn", "cross", f"读取源目录 hash 失败：{e}")

    out = {}
    for it in items:
        fid = str(it.get("id") or "")
        if not fid:
            continue
        h = dict(by_name.get(str(it.get("name") or "")) or {})
        if not h:
            try:
                raw = source.file_hash(fid) or {}
            except Exception:
                raw = {}
            h2 = {}
            md5 = _norm_hash(raw.get("md5"), 32)
            sha1 = _norm_hash(raw.get("sha1"), 40)
            if md5:
                h2["md5"] = md5
            if sha1:
                h2["sha1"] = sha1
            h = h2
        if h:
            out[fid] = h
    return out


def _download(source, fid: str, dest: Path, expected_size: int = 0,
              should_cancel=None) -> None:
    """下载源文件到缓存，支持简单断点（Range）。"""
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
    have = part.stat().st_size if part.exists() else 0
    # 上次残留的 .part 大小必须小于目标大小；否则 Range 会拿到 416 或坏尾部
    if have and expected_size > 0 and have >= expected_size:
        try:
            if have != expected_size:
                part.unlink()
            else:
                part.replace(dest)
                return
        except Exception:
            pass
        have = part.stat().st_size if part.exists() else 0
    if have:
        headers["Range"] = f"bytes={have}-"
    with httpx.stream("GET", url, headers=headers, follow_redirects=True,
                      timeout=httpx.Timeout(60.0, read=600.0)) as r:
        if have and r.status_code == 416:
            if expected_size > 0 and part.stat().st_size == expected_size:
                part.replace(dest)
                return
            try:
                part.unlink()
            except Exception:
                pass
            raise RuntimeError("缓存分片已失效，请重试")
        if r.status_code not in (200, 206):
            raise RuntimeError(f"下载失败（HTTP {r.status_code}）")
        append = bool(have) and r.status_code == 206
        _checked = 0
        with open(part, "ab" if append else "wb") as f:
            for chunk in r.iter_bytes(1024 * 1024):
                if should_cancel and should_cancel():
                    raise RuntimeError("跨盘转存已取消")
                if chunk:
                    f.write(chunk)
                    _checked += len(chunk)
                    if _checked >= 32 * 1024 * 1024:
                        _checked = 0
                        if should_cancel and should_cancel():
                            raise RuntimeError("跨盘转存已取消")
    if expected_size > 0 and part.stat().st_size != expected_size:
        _got = part.stat().st_size if part.exists() else 0
        try:
            part.unlink()
        except Exception:
            pass
        raise RuntimeError("下载大小与源文件不一致（%d/%d）"
                           % (_got, expected_size))
    part.replace(dest)


def _wait_local_file(path: Path, size: int, should_cancel=None,
                     no_change_sec: int = 300, max_sec: int = 3600) -> Path | None:
    """等待「下载到本地」产生完整文件；长时间无增长则放弃，回退自己下载。"""
    end = time.time() + max_sec
    last_size = -1
    last_change = time.time()
    while time.time() < end:
        if should_cancel and should_cancel():
            return None
        try:
            if path.is_file():
                got = path.stat().st_size
                partial = (Path(str(path) + ".aria2").exists()
                           or Path(str(path) + ".qdl.json").exists())
                if size > 0 and got == size and not partial:
                    return path
                if size <= 0 and got > 0:
                    # 大小未知：有 .aria2/.qdl.json 说明仍在下载；否则需稳定 3 秒
                    if not partial and got == last_size \
                            and time.time() - last_change >= 3:
                        return path
                if got != last_size:
                    last_size = got
                    last_change = time.time()
        except Exception:
            pass
        if time.time() - last_change > no_change_sec:
            return None
        time.sleep(2)
    return None


def _cache_download_quark(source, fid: str, name: str, dest: Path,
                          size: int, should_cancel=None, log=None) -> None:
    """用夸克分块下载器（与下载中心同一个 quark_dl 逻辑）缓存到本地。"""
    dest.parent.mkdir(parents=True, exist_ok=True)
    if hasattr(source, "prepare_download"):
        try:
            source.prepare_download()
        except Exception as e:
            if log:
                log("warn", "cross", f"刷新夸克 cookie 失败（继续尝试）：{e}")
    try:
        url = source.get_download_url(fid)
    except Exception as e:
        raise RuntimeError(f"获取夸克下载直链失败：{e}")
    if not url:
        raise RuntimeError("无法获取源文件下载地址")
    headers = {}
    try:
        if hasattr(source, "download_user_agent"):
            ua = source.download_user_agent()
            if ua:
                headers["User-Agent"] = ua
        if hasattr(source, "download_headers"):
            headers.update(source.download_headers() or {})
    except Exception:
        pass
    from . import quark_dl
    tid = _next_cache_tid()
    done = threading.Event()
    box = {"ok": False, "err": "", "last_log": 0.0}

    def on_progress(done_bytes, speed):
        if not log:
            return
        now = time.time()
        if now - float(box.get("last_log") or 0) < 15:
            return
        box["last_log"] = now
        pct = (float(done_bytes) * 100.0 / size) if size else 0.0
        log("info", "cross",
            f"正在进行下载到本地缓存：{name}（{pct:.1f}% · {_fmt_speed(speed)}）")

    def on_done(_n):
        box["ok"] = True
        done.set()

    def on_error(msg):
        box["err"] = str(msg or "下载失败")
        done.set()

    quark_dl.start(tid, str(dest), int(size), url, headers,
                   on_progress, on_done, on_error)
    try:
        while not done.wait(1.0):
            if should_cancel and should_cancel():
                quark_dl.stop(tid)
                raise RuntimeError("跨盘转存已取消")
    except Exception:
        try:
            quark_dl.stop(tid)
        except Exception:
            pass
        raise
    if not box.get("ok") or box.get("err"):
        raise RuntimeError(box.get("err") or "缓存下载失败")
    if size > 0 and (not dest.is_file()
                     or dest.stat().st_size != int(size)):
        raise RuntimeError("缓存下载文件大小不一致")


def _file_hashes(path: Path, should_cancel=None):
    """单次读取同时算 md5 / sha1，上传前交给目标盘复用，避免重复读文件。"""
    h_md5 = hashlib.md5()
    h_sha1 = hashlib.sha1()
    with open(path, "rb") as f:
        while True:
            if should_cancel and should_cancel():
                raise RuntimeError("跨盘转存已取消")
            chunk = f.read(8 << 20)
            if not chunk:
                break
            h_md5.update(chunk)
            h_sha1.update(chunk)
    return h_md5.hexdigest(), h_sha1.hexdigest()


class _LocalHashCache:
    """本地就绪文件的后台哈希预计算缓存。

    下载完成一个文件后即可入队；后台线程按入队顺序持续计算 md5/sha1，
    上传线程直接取用结果，避免上传时再停下来读整文件。
    """

    def __init__(self, seeded: dict, log, should_cancel=None):
        self._cond = threading.Condition()
        self._results = {}
        for fid, h in (seeded or {}).items():
            if (isinstance(h, dict) and h.get("md5") and h.get("sha1")):
                self._results[str(fid)] = dict(h)
        self._queue = []
        self._queued = set()
        self._running = set()
        self._stop = False
        self._log = log
        self._cancel = should_cancel
        self._thread = None

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._loop,
                                        name="cross-prehash", daemon=True)
        self._thread.start()

    def enqueue(self, fid, name, path) -> None:
        fid = str(fid or "")
        if not fid or not path:
            return
        with self._cond:
            if fid in self._results or fid in self._queued \
                    or fid in self._running:
                return
            self._queued.add(fid)
            self._queue.append((fid, str(name or ""), str(path)))
            self._cond.notify_all()

    def _claim(self):
        with self._cond:
            while True:
                if self._stop and not self._queue:
                    return None
                while self._queue:
                    fid, name, path = self._queue.pop(0)
                    self._queued.discard(fid)
                    if fid in self._results or fid in self._running:
                        continue
                    self._running.add(fid)
                    return fid, name, path
                if self._stop:
                    return None
                self._cond.wait(0.5)

    def _compute(self, fid, name, path) -> None:
        result = None
        try:
            if self._cancel and self._cancel():
                raise RuntimeError("跨盘转存已取消")
            if self._log:
                try:
                    self._log("info", "cross", f"正在计算 {name} 哈希值")
                except Exception:
                    pass
            md5, sha1 = _file_hashes(Path(path), self._cancel)
            result = {"md5": md5, "sha1": sha1}
            if self._log:
                try:
                    self._log("info", "cross", f"哈希预计算完成：{name}")
                except Exception:
                    pass
        except Exception as e:
            if self._log and not (self._cancel and self._cancel()):
                try:
                    self._log("warn", "cross",
                              f"预计算哈希失败：{name}：{e}")
                except Exception:
                    pass
        with self._cond:
            if result is not None:
                self._results[fid] = result
            self._running.discard(fid)
            self._cond.notify_all()

    def _loop(self) -> None:
        while True:
            item = self._claim()
            if item is None:
                break
            self._compute(*item)

    def get(self, fid, name, path) -> dict:
        """等待并返回该文件 md5/sha1；后台未接手时由调用线程兜底计算。"""
        fid = str(fid or "")
        if not fid:
            return {}
        with self._cond:
            while True:
                if fid in self._results:
                    return dict(self._results[fid])
                if fid in self._queued or fid in self._running:
                    self._cond.wait(0.5)
                    continue
                self._running.add(fid)
                break
        self._compute(fid, name, path)
        with self._cond:
            return dict(self._results.get(fid) or {})

    def stop(self, wait: bool = True) -> None:
        with self._cond:
            self._stop = True
            self._cond.notify_all()
        t = self._thread
        if wait and t is not None:
            t.join(timeout=3.0)


def _relay_one(source, target, fid: str, name: str, size: int,
               dest_dir_id: str, run_id: int, hashes: dict,
               local_path: str = "", should_cancel=None,
               quark_cache: bool = False, log=None) -> str:
    """返回 "local"（复用本地下载）、"cache"（中转缓存）、"instant"。"""
    src = None
    mode = "cache"
    if log:
        log("info", "cross", f"开始上传：{name}")
    if local_path:
        lp = Path(local_path)
        try:
            partial = (Path(str(lp) + ".aria2").exists()
                       or Path(str(lp) + ".qdl.json").exists())
            if lp.is_file() and not partial \
                    and (size <= 0 or lp.stat().st_size == size):
                src = lp
        except Exception:
            src = None
        if src is None:
            src = _wait_local_file(lp, size, should_cancel)
            if src is None and should_cancel and should_cancel():
                raise RuntimeError("跨盘转存已取消")
        if src is not None:
            mode = "local"
    cached = None
    if src is None:
        cached = run_dir(run_id) / str(fid) / _safe_name(name)
        if log:
            log("info", "cross", f"正在进行下载到本地缓存：{name}")
        if quark_cache and int(size or 0) > 0:
            _cache_download_quark(source, fid, name, cached,
                                  int(size or 0), should_cancel, log)
        else:
            _download(source, fid, cached, expected_size=int(size or 0),
                      should_cancel=should_cancel)
        if log:
            log("info", "cross", f"本地缓存下载完成：{name}")
        src = cached
    pre_md5 = str((hashes or {}).get("md5") or "")
    pre_sha1 = str((hashes or {}).get("sha1") or "")
    if not (pre_md5 and pre_sha1):
        if log:
            log("info", "cross", f"正在计算 {name} 哈希值")
        if should_cancel and should_cancel():
            raise RuntimeError("跨盘转存已取消")
        _md5, _sha1 = _file_hashes(Path(src), should_cancel)
        pre_md5 = pre_md5 or _md5
        pre_sha1 = pre_sha1 or _sha1
    state = {"stage": "", "last_prog": 0.0}

    def _on_stage(kind):
        kind = str(kind or "")
        if state["stage"]:
            return
        state["stage"] = kind
        if not log:
            return
        if kind == "hit":
            log("info", "cross", f"秒传命中：{name}")
        else:
            log("info", "cross", f"秒传未命中：{name}")
            log("info", "cross", f"正在上传：{name}")
            state["last_prog"] = time.time()

    def _on_progress(pct, *_args):
        if not log or state["stage"] != "miss":
            return
        now = time.time()
        if now - float(state["last_prog"] or 0) < 15:
            return
        state["last_prog"] = now
        try:
            p = float(pct)
        except Exception:
            p = 0.0
        log("info", "cross", f"正在上传：{name}（{p:.1f}%）")

    try:
        up_info = {}
        from .cross_tasks import _throttle_bps
        target.upload(str(src), dest_dir_id,
                      pre_md5=pre_md5,
                      pre_sha1=pre_sha1,
                      on_progress=_on_progress,
                      before_bytes=_throttle_bps,
                      allow_instant=True, up_info=up_info,
                      should_cancel=should_cancel,
                      on_stage=_on_stage)
        if up_info.get("instant"):
            mode = "instant"
        if not state["stage"]:
            _on_stage("hit" if mode == "instant" else "miss")
        if log:
            if mode == "instant" or state["stage"] == "hit":
                log("info", "cross", f"已完成秒传：{name}")
            else:
                log("info", "cross", f"上传完成：{name}")
    finally:
        if cached is not None:
            for p in (cached,
                      Path(str(cached) + ".qdl.json"),
                      Path(str(cached) + ".qdl.json.tmp")):
                try:
                    if p.exists():
                        p.unlink()
                except Exception:
                    pass
            try:
                cached.parent.rmdir()
            except Exception:
                pass
    return mode


def _clear_dir(adapter, dir_id: str) -> int:
    items = adapter.list_dir(dir_id)
    ids = [x.get("id") for x in items if x.get("id")]
    if not ids:
        return 0
    adapter.delete(ids, parent_id=dir_id)
    return len(ids)


def _local_ready(path: Path, size: int) -> bool:
    """本地下载文件是否已经完整落盘（大小一致且无续传标记）。"""
    try:
        if not path.is_file():
            return False
        if Path(str(path) + ".aria2").exists() or \
                Path(str(path) + ".qdl.json").exists():
            return False
        return size <= 0 or path.stat().st_size == size
    except Exception:
        return False


def _download_status_map(run_id: int, run_kind: str = "series") -> dict:
    """当前运行对应下载任务的本地文件状态：{规范路径: status}。"""
    try:
        import json
        from . import db
        run = (db.get_movie_run(run_id) if str(run_kind) == "movie"
               else db.get_transfer_run(run_id)) or {}
        ids = run.get("download_tasks") or "[]"
        if isinstance(ids, str):
            ids = json.loads(ids or "[]")
        details = db.download_progress_detail(ids, limit=5000)
        out = {}
        for d in details or []:
            p = os.path.normpath(os.path.join(
                str(d.get("target_dir") or ""), str(d.get("name") or "")))
            out[p] = str(d.get("status") or "")
        return out
    except Exception:
        return {}


def execute(task: dict, run_id: int, source, source_dir_id: str,
            saved_items: list, log, should_cancel=None,
            local_dir: str = "", prepare=None, dest_dirs=None,
            run_kind: str = "series") -> dict | None:
    """执行一次跨盘；未启用时返回 None。

    返回 {total, instant, relayed, skipped, failed, errors[]}
    """
    if not int(task.get("other_enabled") or 0):
        return None
    items = [x for x in (saved_items or []) if x.get("id") and x.get("name")]
    if not items:
        return None

    target_drive = str(task.get("other_cloud_drive") or "").strip()
    if not target_drive:
        raise ValueError("跨盘转存未选择目标网盘")
    if target_drive == str(task.get("drive") or ""):
        raise ValueError("跨盘转存不能选择当前任务网盘")

    target = get_adapter(target_drive)
    target.ensure_auth()
    log("info", "cross",
        f"开始跨盘转存：{len(items)} 个文件 → {target_drive}")

    from .transfer import (lang_folder_name as _lang_name,
                           season_folder_name as _season_name,
                           task_folder_name as _task_folder,
                           _is_video_name)
    scrape_layout = bool(int(task.get("scrape_enabled") or 0))
    folder = _task_folder(task)
    join = task.get("cloud_join_target")
    join = True if join is None else bool(int(join or 0))
    lang = "" if scrape_layout else (_lang_name(task) if (folder and join) else "")
    season = "" if scrape_layout else (
        _season_name(task) if (folder and join) else "")
    if scrape_layout:
        folder = ""
        join = False
    base = _resolve_target_dir(
        target, task.get("other_cloud_parent_path") or "",
        str(task.get("other_cloud_parent_id") or "0"))
    dest_id = _ensure_subdir(target, base, folder) if (folder and join) else base
    if lang:
        dest_id = _ensure_subdir(target, dest_id, lang)
    if season:
        dest_id = _ensure_subdir(target, dest_id, season)
    log("info", "cross", f"跨盘目标目录就绪：{folder or '所选目录'}"
        + (f"/{lang}" if lang else "")
        + (f"/{season}" if season else ""))

    save_mode = str(task.get("other_save_mode") or "full")
    if scrape_layout:
        save_mode = "incremental"
    if save_mode == "full" and not (folder and join):
        save_mode = "incremental"
        log("warn", "cross", "未指定独立目标文件夹，已跳过清空，改为同名覆盖")
    elif save_mode == "full" and str(dest_id).strip() in _ROOT_IDS:
        save_mode = "incremental"
        log("warn", "cross", "跨盘目标为根目录，已跳过清空，改为同名覆盖")
    if save_mode == "full":
        n = _clear_dir(target, dest_id)
        log("info", "cross", f"跨盘全新模式：已清空目标目录 {n} 项")
    existing_by_dir = {}

    # 电影多部时：每部一个子文件夹；自动刮削时按最终相对目录逐级创建
    dest_dirs = dest_dirs or {}
    folder_ids = {}
    for sub in sorted({str(x).strip().strip("/") for x in dest_dirs.values()
                       if str(x).strip().strip("/")}):
        try:
            folder_ids[sub] = _ensure_rel_dir(target, dest_id, sub)
        except Exception as e:
            log("warn", "cross", f"创建跨盘子目录失败 {sub}：{e}")

    # 自动刮削：清空目标目录之后、上传视频之前，先把 NFO/图片写好
    if prepare:
        base_path = str(task.get("other_cloud_parent_path") or "")
        dest_path = (base_path.rstrip("/") + "/" + folder
                     if (folder and join) else base_path)
        if season:
            dest_path = dest_path.rstrip("/") + "/" + season
        try:
            prepare(target, base, dest_id, dest_path, base_path)
        except Exception as e:
            log("warn", "cross", f"跨盘刮削准备失败（继续转存）：{e}")

    # 建任务时按能力表判定过：不支持就直接中转，不查 hash、不试探秒传
    _instant = task.get("other_instant_ok")
    if _instant is None:
        try:
            from . import transfer as _tr
            _instant = _tr._other_instant_ok(
                task.get("drive") or task.get("source_drive") or "",
                True,
                task.get("other_cloud_drive") or task.get("target_drive") or "")
        except Exception:
            _instant = 0
    allow_instant = int(_instant or 0) == 1
    hashes = _collect_hashes(source, source_dir_id, items, log) if allow_instant else {}
    if not allow_instant:
        log("info", "cross", "该组合不支持直接秒传，跳过指纹探测，直接中转")
    hint = ""
    try:
        hint = str(target.instant_probe_hint() or "")
    except Exception:
        hint = ""

    stats = {"total": len(items), "instant": 0, "relayed": 0,
             "skipped": 0, "failed": 0, "errors": []}
    try:
        _src_type = config.account_type(
            task.get("drive") or task.get("source_drive") or "")
    except Exception:
        _src_type = str(task.get("drive") or task.get("source_drive") or "")
    quark_cache = (_src_type == "quark")
    if not local_dir and quark_cache:
        log("info", "cross",
            "跨盘转存：源网盘为夸克，未下载到本地时使用夸克分块下载逻辑缓存到本地再上传")

    # 预处理每个文件的本地路径与目标目录；本地下载启用时按完成顺序逐个上传
    work = []
    for it in items:
        fid = str(it.get("id") or "")
        name = str(it.get("name") or "")
        size = int(it.get("size") or 0)
        sub = str(dest_dirs.get(name) or dest_dirs.get(fid) or "").strip().strip("/")
        if sub and not folder_ids.get(sub):
            stats["failed"] += 1
            stats["errors"].append(f"{name}：电影子目录 {sub} 创建失败")
            log("error", "cross", f"跨盘失败：{name}（子目录 {sub} 不存在）")
            continue
        item_dest = folder_ids.get(sub) or dest_id
        _ld = str(Path(local_dir) / sub) if (local_dir and sub) else local_dir
        local_path = str(Path(_ld) / name) if _ld else ""
        work.append({"id": fid, "name": name, "size": size,
                     "item_dest": item_dest, "local_path": local_path,
                     "force_cache": False, "wait_since": 0.0})

    stats_lock = threading.Lock()
    existing_lock = threading.Lock()

    def _target_exists(w) -> bool:
        if save_mode == "full":
            return False
        item_dest = w.get("item_dest") or dest_id
        name = str(w.get("name") or "")
        with existing_lock:
            if item_dest not in existing_by_dir:
                video_stems = set()
                names = set()
                try:
                    for _x in target.list_dir(item_dest):
                        if _x.get("is_dir"):
                            continue
                        xn = str(_x.get("name") or "")
                        names.add(xn)
                        # 刮削文件（nfo/jpg 等）不算已存在，只匹配视频
                        if _is_video_name(xn):
                            video_stems.add(os.path.splitext(xn)[0])
                except Exception as e:
                    log("warn", "cross", f"读取跨盘目标目录失败：{e}")
                existing_by_dir[item_dest] = {
                    "videos": video_stems, "names": names}
            entry = existing_by_dir[item_dest]
            if _is_video_name(name):
                # 只按文件名主体（不看大小、不看后缀）判断跳过
                return os.path.splitext(name)[0] in entry["videos"]
            return name in entry["names"]

    def _stat_add(key, n=1):
        with stats_lock:
            stats[key] += n

    def _stat_error(msg):
        with stats_lock:
            stats["failed"] += 1
            stats["errors"].append(msg)
        log("error", "cross", f"中转失败：{msg}")

    def _process_item(w, hash_cache=None):
        fid = str(w.get("id") or "")
        name = str(w.get("name") or "")
        size = int(w.get("size") or 0)
        item_dest = w.get("item_dest") or dest_id
        local_path = "" if w.get("force_cache") else w.get("local_path") or ""
        h = dict(hashes.get(fid) or {})
        if (hash_cache is not None and local_path
                and not (h.get("md5") and h.get("sha1"))):
            try:
                lp = Path(local_path)
                if _local_ready(lp, size):
                    got = hash_cache.get(fid, name, str(lp))
                    if got:
                        h.update(got)
            except Exception as e:
                log("warn", "cross", f"读取预计算哈希失败 {name}：{e}")
        if should_cancel and should_cancel():
            raise RuntimeError("跨盘转存已取消")
        new_fid = None
        if allow_instant and h:
            try:
                new_fid = target.probe_instant_by_hash(
                    item_dest, name, size,
                    md5=str(h.get("md5") or ""),
                    sha1=str(h.get("sha1") or ""))
            except Exception as e:
                log("warn", "cross", f"秒传探测异常 {name}：{e}")
        if new_fid:
            _stat_add("instant")
            log("info", "cross", f"秒传命中：{name}")
            return
        try:
            relay_mode = _relay_one(source, target, fid, name, size,
                                    item_dest, run_id, h, local_path,
                                    should_cancel,
                                    quark_cache=quark_cache, log=log)
            if relay_mode == "instant":
                _stat_add("instant")
            else:
                _stat_add("relayed")
        except Exception as e:
            _stat_error(f"{name}：{e}")

    work_total = len(work)
    if save_mode != "full":
        kept = []
        for w in work:
            if _target_exists(w):
                _stat_add("skipped")
            else:
                kept.append(w)
        work = kept

    relay_workers = _relay_workers()
    if local_dir and work_total:
        log("info", "cross",
            f"跨盘转存：下载完成一个即上传一个（共 {work_total} 个文件，"
            f"最多同时上传 {relay_workers} 个）")
        pending = list(work)
        upload_queue = []
        hash_cache = _LocalHashCache(hashes, log, should_cancel)
        hash_cache.start()
        ex = None
        inflight = {}

        def _ready_order(w):
            lp = str(w.get("local_path") or "")
            try:
                if lp and Path(lp).is_file():
                    return Path(lp).stat().st_mtime
            except Exception:
                pass
            return 1e18

        try:
            while pending or upload_queue or inflight:
                if should_cancel and should_cancel():
                    log("warn", "cross", "跨盘转存已取消")
                    break
                if ex is None:
                    ex = ThreadPoolExecutor(
                        max_workers=relay_workers,
                        thread_name_prefix="cross-up")
                while upload_queue and len(inflight) < relay_workers:
                    w = upload_queue.pop(0)
                    fut = ex.submit(_process_item, w, hash_cache)
                    inflight[fut] = w
                done_any = False
                for fut in list(inflight):
                    if fut.done():
                        w = inflight.pop(fut)
                        done_any = True
                        try:
                            fut.result()
                        except Exception as e:
                            _stat_error(f"{w.get('name')}：{e}")
                if pending:
                    dstat = _download_status_map(run_id, run_kind)
                    ready, still = [], []
                    now = time.time()
                    for w in pending:
                        lp = str(w.get("local_path") or "")
                        if lp and _local_ready(Path(lp), int(w.get("size") or 0)):
                            ready.append(w)
                            continue
                        key = os.path.normpath(lp) if lp else ""
                        st = dstat.get(key) if key else None
                        if st == "failed":
                            log("warn", "cross",
                                f"本地下载失败，改用中转下载：{w.get('name')}")
                            w["force_cache"] = True
                            ready.append(w)
                            continue
                        if st == "done":
                            # 下载任务已标记完成但本地文件未就绪：短暂宽限后兜底
                            if not w.get("wait_since"):
                                w["wait_since"] = now
                            elif now - float(w["wait_since"]) >= 5:
                                log("warn", "cross",
                                    f"本地文件未就绪，改用中转下载：{w.get('name')}")
                                w["force_cache"] = True
                                ready.append(w)
                                continue
                        elif dstat and all(
                                v in ("done", "failed") for v in dstat.values()):
                            # 所有下载任务已结束但这个文件仍未落盘（可能已被移走/改名）
                            if not w.get("wait_since"):
                                w["wait_since"] = now
                            elif now - float(w["wait_since"]) >= 5:
                                log("warn", "cross",
                                    f"未找到本地文件，改用中转下载：{w.get('name')}")
                                w["force_cache"] = True
                                ready.append(w)
                                continue
                        still.append(w)
                    if ready:
                        ready.sort(key=_ready_order)
                        for w in ready:
                            lp = str(w.get("local_path") or "")
                            if lp and not w.get("force_cache"):
                                fid = str(w.get("id") or "")
                                base_h = hashes.get(fid) or {}
                                if not (base_h.get("md5")
                                        and base_h.get("sha1")):
                                    hash_cache.enqueue(
                                        fid, w.get("name") or "", lp)
                            upload_queue.append(w)
                    pending = still
                if not done_any:
                    time.sleep(0.4)
        finally:
            if ex is not None:
                try:
                    ex.shutdown(wait=True, cancel_futures=True)
                except TypeError:
                    ex.shutdown(wait=True)
            hash_cache.stop()
    else:
        if work:
            if relay_workers <= 1 or len(work) == 1:
                for w in work:
                    if should_cancel and should_cancel():
                        log("warn", "cross", "跨盘转存已取消")
                        break
                    try:
                        _process_item(w, None)
                    except Exception as e:
                        _stat_error(f"{w.get('name')}：{e}")
            else:
                ex = ThreadPoolExecutor(max_workers=relay_workers,
                                        thread_name_prefix="cross-up")
                try:
                    futs = {ex.submit(_process_item, w, None): w
                            for w in work}
                    for fut, w in futs.items():
                        try:
                            fut.result()
                        except Exception as e:
                            _stat_error(f"{w.get('name')}：{e}")
                finally:
                    try:
                        ex.shutdown(wait=True, cancel_futures=True)
                    except TypeError:
                        ex.shutdown(wait=True)

    detail = (f"秒传 {stats['instant']} / 中转 {stats['relayed']} / "
              f"跳过 {stats['skipped']} / 失败 {stats['failed']}")
    log("info" if stats["failed"] == 0 else "error", "cross",
        f"跨盘转存结束：{detail}"
        + (f"（{hint}，已自动降级中转）" if hint and stats["relayed"] else ""))
    for msg in stats["errors"][:50]:
        log("error", "cross", f"跨盘失败：{msg}")
    return stats


def start_async(task: dict, run_id: int, source, source_dir_id: str,
                saved_items: list, log, on_finish,
                should_cancel=None, local_dir: str = "",
                prepare=None, dest_dirs=None,
                run_kind: str = "series") -> threading.Thread | None:
    """开线程执行；on_finish(stats_or_none, error_or_none) 由调用方汇总状态。"""
    if not int(task.get("other_enabled") or 0):
        return None
    if not (saved_items or []):
        return None
    box = {}

    def _worker():
        try:
            box["stats"] = execute(task, run_id, source, source_dir_id,
                                   saved_items, log, should_cancel, local_dir,
                                   prepare=prepare, dest_dirs=dest_dirs,
                                   run_kind=run_kind)
        except Exception as e:
            box["error"] = e
            log("error", "cross", f"跨盘转存失败：{e}")
            log("error", "cross", traceback.format_exc()[-800:])
        finally:
            cleanup_run(run_id)
            try:
                on_finish(box.get("stats"), box.get("error"))
            except Exception:
                traceback.print_exc()

    t = threading.Thread(target=_worker, name=f"cross-{run_id}", daemon=True)
    t.start()
    return t
