"""下载任务队列：调度、进度更新、失败重试"""
import json
import logging
import os
import queue
import threading
import time
import traceback
from pathlib import Path

from . import aria2, config, db, quark_dl

_log = logging.getLogger("tasks")
from .registry import get_adapter

# 配置（按用户要求）
SPLIT = aria2.SPLIT         # 单文件线程（与 aria2 的 --split 保持一致）
DEFAULT_DRIVE_LIMITS = {"quark": 5, "pan123": 5, "115": 5, "guangya": 5, "baidu": 5, "cloud189": 5, "alipan": 5}
DRIVE_LIMITS = dict(DEFAULT_DRIVE_LIMITS)   # 每个网盘同时下载任务数
MAX_CONCURRENT = sum(DRIVE_LIMITS.values()) # 总并行（各网盘之和，自动计算）
UPLOAD_CONCURRENT = 3      # 同时上传文件数
HASH_SLICE_MB = 16         # 伪并行哈希：每个会话一次连续读 16MB
def _visible_cpu_cores() -> int:
    try:
        return max(1, len(os.sched_getaffinity(0)))
    except Exception:
        return max(1, int(os.cpu_count() or 1))


def apply_cpu_limit():
    """按可见核心数的 75% 设置 CPU 亲和性（向下取整）。"""
    cores = _visible_cpu_cores()
    limit = max(1, int(cores * 0.75))
    if limit >= cores:
        return cores, limit
    try:
        allowed = sorted(os.sched_getaffinity(0))
        os.sched_setaffinity(0, set(allowed[:limit]))
        print(f"[cpu] 限制到 {limit}/{cores} 核（75% 向下取整）", flush=True)
    except Exception as e:
        print(f"[cpu] 设置亲和性失败: {e}", flush=True)
    return cores, limit


def _set_hash_thread_low_priority():
    """哈希线程：低 CPU nice + best-effort 7 I/O 优先级。"""
    try:
        os.nice(19)
    except Exception:
        pass
    try:
        import ctypes
        libc = ctypes.CDLL(None, use_errno=True)
        # ioprio_set: class BE(2), data 7；syscall 号按架构
        arch = os.uname().machine
        nr = 251 if arch in ("x86_64", "amd64") else (30 if arch in ("aarch64", "arm64") else 251)
        who = getattr(threading, "get_native_id", lambda: 0)()
        val = (2 << 13) | 7
        libc.syscall(nr, 1, who, val)   # IOPRIO_WHO_PROCESS
    except Exception:
        pass


DOWNLOAD_LIMIT_MB = 0      # 下载限速，0=不限速
UPLOAD_LIMIT_MB = 0        # 上传限速，0=不限速
LINK_INTERVAL = 0.8        # 取直链间隔（秒）
MAX_RETRY = 3              # 失败重试次数
LINK_RETRY = 2             # 直链失效(401/403/412)专用重试次数，换链重下

# 低速任务策略（只作用于叶子文件任务）
SLOW_SPEED_MB = 10          # 低于该速度视为低速
SLOW_SECONDS = 60           # 连续低速多久后处理
SLOW_GRACE_SECONDS = 90     # 启动后先观察这么久
SLOW_MIN_REMAINING_MB = 200 # 剩余量低于此值不折腾
SLOW_MAX_RESIGN = 1         # 每个任务最多重签几次
SLOW_DEFER_MAX = 2          # 每个任务最多降级几次
SLOW_DEFER_COOLDOWN = 1800  # 同一任务两次降级的最小间隔（秒）
SLOW_RESIGN_COOLDOWN = 10   # 同一网盘两次重签的最小间隔（秒）
SLOW_NORMAL_FLOOR = 1       # 每个网盘至少保留的普通任务数
STALL_ZERO_SPEED_SECONDS = 300  # 速度为 0 且无下载进展持续 5 分钟：按失败重试

# 转存任务内部下载专用低速策略：与下载中心对齐，避免小文件被反复判慢打断。
# 低于 10MB/s 持续 60 秒、启动后先观察 90 秒、速度为 0 不算慢、未进入最后 10%
# 才重签直链；每个文件最多重签 2 次，绝不再因低速重启 aria2（会连累下载中心）。
TRANSFER_SLOW_SPEED = 10 * 1024 * 1024
TRANSFER_SLOW_SECONDS = 60
TRANSFER_SLOW_GRACE_SECONDS = 90  # 启动/重签后先观察，避免起速阶段被误判
TRANSFER_SLOW_TAIL_PCT = 90   # 进度达到 90% 后不再折腾
TRANSFER_SLOW_MAX_RESIGN = 2  # 每个文件最多重签 2 次
TRANSFER_PARALLEL = 3         # 每个转存任务内部下载并行数（独立名额，不受下载中心并发限制）
ARIA2_RESTART_COOLDOWN = 600  # 低速重签失败后自动重启 aria2 的最小间隔（秒）
_aria2_restart_at = 0.0
_aria2_restart_lock = threading.Lock()
SPACE_RESERVE_MB = 512       # 本地/远端空间安全余量
_STORAGE_WARN_AT = 0.0        # 目标挂载点未就绪日志限频
_last_space_check = 0.0
_upload_quota_cache = {}     # drive -> (ts, free_bytes)
_upload_quota_lock = threading.Lock()
_slow_watch = {}            # tid -> {"since": ts, "blocked": bool, "blocked_until": ts}
_zero_watch = {}            # tid -> (since_ts, completedLength)：速度为0的停滞计时
_slow_resign_at = {}        # drive -> 上次重签时间戳

_started = False
_stop = threading.Event()
_sched_thread = None
_mon_thread = None
_last_link_time = 0.0
_last_reconcile = 0.0
_last_status_rebuild = 0.0
_last_limit_check = 0.0
_drive_rr = 0
_link_lock = threading.Lock()

# 上传速度：每个文件取「最近一次成功分片」的平均速度。
# 没有成功分片时 speed=None（前端显示“上传中...”），不猜测。
_upload_rate = {}
_upload_rate_lock = threading.Lock()

# 上传阶段（目前只有秒传命中后的等待阶段）：uid -> {stage, batch_id, rel_path, top}
_upload_stage = {}
_upload_stage_lock = threading.Lock()


def _upload_stage_set(uid, stage, batch_id=0, rel_path="", top=""):
    try:
        with _upload_stage_lock:
            if stage:
                _upload_stage[int(uid)] = {
                    "stage": str(stage),
                    "batch_id": int(batch_id or 0),
                    "rel_path": str(rel_path or ""),
                    "top": str(top or ""),
                }
            else:
                _upload_stage.pop(int(uid), None)
    except Exception:
        pass


def _upload_stage_for_uid(uid):
    try:
        with _upload_stage_lock:
            st = _upload_stage.get(int(uid))
            return st.get("stage") if st else None
    except Exception:
        return None


def _upload_stage_for_key(batch_id, rel_path):
    """某任务/目录子树下是否有文件处于秒传中阶段。"""
    try:
        bid = int(batch_id or 0)
        rp_want = str(rel_path or "")
        with _upload_stage_lock:
            for st in _upload_stage.values():
                if int(st.get("batch_id") or 0) != bid:
                    continue
                rp = str(st.get("rel_path") or "")
                if not rp_want or rp == rp_want or rp.startswith(rp_want + "/"):
                    return st.get("stage")
    except Exception:
        pass
    return None

# 活跃上传文件数：只有 >0 时才统计容器出口，避免空闲 API/下载 ACK 被算成上传
_upload_active = 0
_upload_active_lock = threading.Lock()

# 容器出口实时吞吐：bridge 网络下 eth0 就是本容器出口
_net_lock = threading.Lock()
_net_iface_cache = None
_net_last_tx = None
_net_last_ts = 0.0
_net_cached = 0
_NET_SAMPLE_MIN = 0.5


def _net_iface():
    global _net_iface_cache
    if _net_iface_cache:
        return _net_iface_cache
    env = os.environ.get("PAN_UPLOAD_IFACE")
    if env:
        _net_iface_cache = env
        return env
    try:
        with open("/proc/net/route", "r") as f:
            next(f)
            for line in f:
                p = line.split()
                if len(p) >= 2 and p[1] == "00000000":
                    _net_iface_cache = p[0]
                    return p[0]
    except Exception:
        pass
    _net_iface_cache = "eth0"
    return "eth0"


def _net_tx_bytes():
    iface = _net_iface()
    try:
        with open(f"/sys/class/net/{iface}/statistics/tx_bytes", "r") as f:
            return int(f.read().strip())
    except Exception:
        pass
    try:
        with open("/proc/net/dev", "r") as f:
            for line in f:
                if ":" not in line:
                    continue
                name, rest = line.split(":", 1)
                if name.strip() != iface:
                    continue
                cols = rest.split()
                return int(cols[8])
    except Exception:
        pass
    return None


def _net_reset():
    global _net_last_tx, _net_last_ts, _net_cached
    with _net_lock:
        _net_last_tx = _net_tx_bytes()
        _net_last_ts = time.time()
        _net_cached = 0


def _upload_active_add(delta):
    global _upload_active
    with _upload_active_lock:
        old = _upload_active
        _upload_active = max(0, _upload_active + int(delta))
        new = _upload_active
    if (old == 0 and new > 0) or new == 0:
        _net_reset()


def _upload_active_count():
    with _upload_active_lock:
        return _upload_active


def _net_tx_speed():
    global _net_last_tx, _net_last_ts, _net_cached
    if _upload_active_count() <= 0:
        return 0
    now = time.time()
    with _net_lock:
        tx = _net_tx_bytes()
        if tx is None:
            return 0
        if _net_last_tx is None:
            _net_last_tx = tx
            _net_last_ts = now
            return 0
        dt = now - _net_last_ts
        if dt < _NET_SAMPLE_MIN:
            return _net_cached
        delta = tx - _net_last_tx
        if delta < 0:
            delta = 0
        _net_cached = int(delta / dt)
        _net_last_tx = tx
        _net_last_ts = now
        return _net_cached


_UPLOAD_SPEED_WINDOW = 10.0   # 上传文件速度滑动窗口（秒）


def _upload_rate_start(uid, batch_id, top, drive=""):
    with _upload_rate_lock:
        _upload_rate[int(uid)] = {
            "speed": None,
            "batch_id": int(batch_id or 0),
            "top": str(top or ""),
            "drive": str(drive or ""),
            "ts": time.time(),
            "bytes": 0,
            "samples": [],
        }


def _upload_rate_set(uid, nbytes, elapsed):
    """记录文件已完成分片/块的字节，按滑动窗口汇总该文件的总上传速度。

    多路并发（如光鸭 4 路分片）时单个分片速度只有总速度的一部分，
    不能拿「最近一个分片的速度」当文件速度；用累计字节差 / 时间差计算
    聚合速度，串行上传时结果与单片速度一致。
    """
    try:
        n = int(nbytes or 0)
        el = float(elapsed or 0)
        if n <= 0:
            return
        now = time.time()
        with _upload_rate_lock:
            st = _upload_rate.get(int(uid))
            if st is None:
                st = {"speed": None, "batch_id": 0, "top": "", "drive": "",
                      "ts": now, "bytes": 0, "samples": []}
                _upload_rate[int(uid)] = st
            total = int(st.get("bytes") or 0) + n
            st["bytes"] = total
            samples = st.get("samples")
            if not isinstance(samples, list):
                samples = []
                st["samples"] = samples
            samples.append((now, total))
            cutoff = now - _UPLOAD_SPEED_WINDOW
            while len(samples) > 2 and samples[1][0] <= cutoff:
                samples.pop(0)
            if len(samples) >= 2:
                dt = samples[-1][0] - samples[0][0]
                if dt > 0:
                    st["speed"] = max(0.0, (samples[-1][1] - samples[0][1]) / dt)
            elif el > 0:
                st["speed"] = float(n) / el
            st["ts"] = now
    except Exception:
        pass


def _upload_rate_done(uid):
    with _upload_rate_lock:
        _upload_rate.pop(int(uid), None)


def _upload_total_speed() -> int:
    """容器出口实时上传吞吐（bytes/s），只在有活跃上传时统计。"""
    return _net_tx_speed()


def _upload_live_speed_map():
    """实时上传速度（bytes/s）：{uid: speed}，按容器网卡出口每秒采样分配到各上传文件。

    进度回调只在分片完成时触发（并发分片可能 4 路同时完成、间隔数秒），
    单靠分片回调算出的速度会几秒才变一次；这里用网卡 tx_bytes 的每秒增量
    作为总速度，再按各文件最近的分片滑动速度加权分摊，保证每秒都有新值，
    单文件时行速度与顶部总速度一致。
    """
    try:
        with _upload_rate_lock:
            entries = [(int(uid), float(st.get("speed") or 0))
                       for uid, st in _upload_rate.items()]
    except Exception:
        entries = []
    if not entries:
        return {}
    total = _net_tx_speed()
    if total > 0:
        pos = [v for _, v in entries if v > 0]
        fb = (sum(pos) / len(pos)) if pos else 1.0
        weights = [v if v > 0 else fb for _, v in entries]
        wsum = sum(weights) or 1.0
        return {uid: int(total * w / wsum)
                for (uid, _), w in zip(entries, weights)}
    return {uid: int(v) for uid, v in entries if v > 0}


def _upload_speeds_by_drive():
    """按网盘汇总正在上传的实时速度（bytes/s）。"""
    out = {}
    try:
        live = _upload_live_speed_map()
        with _upload_rate_lock:
            for uid, st in _upload_rate.items():
                d = str(st.get("drive") or "")
                if not d:
                    continue
                sp = live.get(int(uid))
                if sp is None:
                    continue
                out[d] = out.get(d, 0) + int(sp)
    except Exception:
        out = {}
    return out


# 下载实时速率：aria2 的 downloadSpeed 会瞬时毛刺，改用 completedLength 增量平滑
_live_speeds = {}       # path -> {bytes, ts, speed}
_live_lock = threading.Lock()


def _note_speed(path, bytes_done, active=True, a2_speed=0) -> int:
    """记录一次 completedLength 采样，返回平滑后的速度（bytes/s）。

    a2_speed 是 aria2 自己报的 downloadSpeed。完整性校验/续传对账时
    completedLength 会按磁盘速度猛涨，但 downloadSpeed 为 0；这种不算下载速度，
    否则「全部开始」瞬间会显示出几百 MB/s 的假速度。
    """
    if not path:
        return 0
    now = time.time()
    try:
        b = int(bytes_done or 0)
        with _live_lock:
            st = _live_speeds.get(path)
            if st is None:
                _live_speeds[path] = {"bytes": b, "ts": now, "speed": 0.0, "samples": []}
                return 0
            if not active or int(a2_speed or 0) <= 0:
                st["bytes"] = b
                st["ts"] = now
                st["speed"] = 0.0
                st["samples"] = []
                return 0
            dt = now - st["ts"]
            delta = b - st["bytes"]
            if dt >= 0.8 and delta >= 0:
                samples = st.setdefault("samples", [])
                samples.append(delta / dt)
                if len(samples) > 5:
                    samples.pop(0)
                # 取近几次采样的中位数：过滤校验/续传造成的 completedLength 突跳
                srt = sorted(samples)
                st["speed"] = srt[len(srt) // 2]
                st["bytes"] = b
                st["ts"] = now
            elif delta < 0:
                st["bytes"] = b
                st["ts"] = now
                st["speed"] = 0.0
                st["samples"] = []
            return int(st.get("speed") or 0)
    except Exception:
        pass
    return 0


def _live_speed_clear(paths=None):
    try:
        with _live_lock:
            if paths is None:
                _live_speeds.clear()
            else:
                for p in paths:
                    _live_speeds.pop(p, None)
    except Exception:
        pass


def _live_speed_prune(keep_paths):
    """只保留当前 aria2 active 条目对应的速度，清掉暂停/待启动的残留。"""
    try:
        keep = {p for p in (keep_paths or []) if p}
        with _live_lock:
            for p in list(_live_speeds.keys()):
                if p not in keep:
                    _live_speeds.pop(p, None)
    except Exception:
        pass


def _aria2_speed_map() -> dict:
    """平滑后的实时下载速度：{目标文件全路径: bytes/s}。"""
    now = time.time()
    out = {}
    try:
        with _live_lock:
            for p in list(_live_speeds.keys()):
                st = _live_speeds[p]
                if now - st["ts"] > 2:
                    _live_speeds.pop(p, None)
                    continue
                sp = int(st.get("speed") or 0)
                if sp > 0:
                    out[p] = sp
    except Exception:
        pass
    # completedLength 增量在续传/校验/盘写入缓存时可能短时高于真实网络速度。
    # 用 aria2 自己的全局 downloadSpeed 做上限，避免多任务叠加出 300/700MB/s 的假值。
    # 注意：只约束 aria2 自己的部分；夸克分块下载的速度在下面单独合并，
    # 不能被「aria2 空闲 → 返回空」的逻辑一起清掉。
    total = sum(out.values())
    if total > 0:
        try:
            gs = aria2.global_stat() or {}
            cap = int(gs.get("downloadSpeed") or 0) if gs else None
        except Exception:
            cap = None
        if cap is not None:
            if cap <= 0:
                out = {}
            elif total > cap * 1.2:
                k = (cap * 1.1) / total
                out = {p: int(v * k) for p, v in out.items()}
    # 夸克分块下载器：速度是实测字节增量，直接合并
    try:
        for p, v in quark_dl.speed_map().items():
            if int(v or 0) > 0:
                out[p] = int(v)
    except Exception:
        pass
    return out


def _sum_speed_by_drive(speed_map) -> dict:
    """把实时下载速度按网盘汇总：{drive: bytes/s}。"""
    out = {}
    if not speed_map:
        return out
    try:
        rows = db.list_tasks(status="running", limit=5000)
    except Exception:
        rows = []
    for r in rows:
        try:
            p = str(Path(r.get("target_dir") or "") / (r.get("file_name") or ""))
            sp = int(speed_map.get(p) or 0)
            if sp <= 0 and str(r.get("gid") or "").startswith("qdl:"):
                # 夸克分块下载不在 aria2 速度表里，用数据库里的实时速度
                sp = int(r.get("speed") or 0)
            if sp > 0:
                d = str(r.get("drive") or "")
                out[d] = out.get(d, 0) + sp
        except Exception:
            continue
    return out


def _total_download_speed() -> int:
    # _aria2_speed_map 已经合并了夸克分块下载的速度，不要再重复加
    return sum(_aria2_speed_map().values())


def _safe_progress(status, total, done, a2_speed, old_prog, old_done):
    """恢复/完整性校验期间别让进度条回跳或虚跳。

    aria2 重新入队后会先读 .aria2/校验，completedLength 可能瞬间变 0 或跳高，
    但 downloadSpeed 仍是 0；这时保持数据库里的旧进度，等真正下载再更新。
    """
    done = int(done or 0)
    total = int(total or 0)
    old_done = int(old_done or 0)
    old_prog = float(old_prog or 0)
    prog = (done / total * 100.0) if total else 0.0
    if status in ("active", "waiting") and int(a2_speed or 0) <= 0 and done != old_done:
        return old_prog, old_done
    if total and prog < old_prog and old_prog > 0 and status != "removed":
        return old_prog, max(done, old_done)
    return prog, done


def _file_stat(group, status, size, progress):
    """一个叶子文件对所在目录进度的贡献，返回 (分子字节, 分母字节)。

    - 失败标签：只统计 failed；分母=失败文件大小，分子=失败文件真实已下载
    - 已完成标签：分母=全部现存文件大小，分子只算 done（其余一律 0）
    - 进行中标签：分母=全部现存文件大小，分子=各文件真实已下载（failed 也算真实进度）
    """
    z = max(0, int(size or 0))
    try:
        p = float(progress or 0)
    except Exception:
        p = 0.0
    p = max(0.0, min(100.0, p))
    st = status or "pending"
    if group == "failed":
        if st != "failed":
            return 0.0, 0
        return z * p / 100.0, z
    if group == "done":
        return (float(z) if st == "done" else 0.0), z
    # running / all：真实已下载字节
    if st == "done":
        return float(z), z
    return z * p / 100.0, z


def _nas_root() -> str:
    return config.get("nas_root") or config.DEFAULT_NAS_ROOT


def _stats_add_file(pid, rel, size=0):
    """给已存在的进度账本追加一个文件/空目录的 total_size。

    补扫/重新添加同一文件夹时，_backfill_folder_stats 发现账本已存在会直接跳过，
    不在这里累加会导致分母偏小、新文件没下完就显示 100%。
    """
    try:
        if not db.folder_stats_has(pid):
            return
        db.folder_stats_add(pid, _stats_dirs(rel), add_total=int(size or 0))
    except Exception:
        pass


def _stats_dirs(rel):
    """返回某个相对路径的祖先目录（含根 ''，不含自身）。"""
    segs = [x for x in (rel or "").strip("/").split("/") if x]
    out = [""]
    for i in range(1, len(segs)):
        out.append("/".join(segs[:i]))
    return out


def _stats_progress(stat, existing_num, group):
    """用账本算目录进度；没有账本就返回 None 由调用方回退。"""
    if not stat:
        return None
    den = int(stat.get("total_size") or 0) - int(stat.get("removed_size") or 0)
    if den <= 0:
        # 只有空目录的文件夹：已完成页应显示 100%，其它分组交调用方回退
        return 100.0 if group in ("done", "all") else None
    num = float(existing_num or 0)
    if group in ("running", "done", "all"):
        num += int(stat.get("done_deleted_bytes") or 0)
    return max(0.0, min(100.0, num / den * 100.0))


def _backfill_folder_stats(pid):
    """按当前 download_files 回填某顶层文件夹的进度账本（已有则跳过）。"""
    if db.folder_stats_has(pid):
        return False
    parent = db.get_task(pid) or {}
    if int(parent.get("is_dir") or 0) != 1:
        return False
    pname = (parent.get("file_name") or "").strip("/")
    files = db.list_parent_files(pid)
    totals = {"": 0}
    for f in files:
        rp = (f.get("rel_path") or f.get("file_name") or "").replace("\\", "/").strip("/")
        if pname and (rp == pname or rp.startswith(pname + "/")):
            rp = rp[len(pname):].lstrip("/")
        segs = [x for x in rp.split("/") if x]
        if not segs:
            continue
        size = 0 if int(f.get("is_dir") or 0) == 1 else int(f.get("file_size") or 0)
        for i in range(1, len(segs)):
            d = "/".join(segs[:i])
            totals[d] = totals.get(d, 0) + size
        totals[""] = totals.get("", 0) + size
    db.folder_stats_replace(pid, totals)
    return True


def _backfill_all_folder_stats():
    n = 0
    try:
        for t in db.list_tasks(status=None, limit=1000000):
            if (t.get("kind") or "download") != "download":
                continue
            if int(t.get("is_dir") or 0) != 1:
                continue
            try:
                if _backfill_folder_stats(t["id"]):
                    n += 1
            except Exception:
                pass
    except Exception:
        pass
    if n:
        _log.warning("[stats] 回填文件夹进度账本 %d 个", n)
    return n


def _stats_note_leaf_deleted(task_id, mode):
    """单文件删除后更新账本。mode: record_done(已完成删记录) / never(从未添加)"""
    row = db.find_parent_file_by_task_id(task_id)
    if not row or not row.get("parent_task_id"):
        return
    pid = row["parent_task_id"]
    if not db.folder_stats_has(pid):
        _backfill_folder_stats(pid)
    parent = db.get_task(pid) or {}
    pname = (parent.get("file_name") or "").strip("/")
    rp = (row.get("rel_path") or "").replace("\\", "/").strip("/")
    if pname and (rp == pname or rp.startswith(pname + "/")):
        rp = rp[len(pname):].lstrip("/")
    size = int(row.get("file_size") or 0)
    if size <= 0:
        return
    dirs = _stats_dirs(rp)
    if mode == "record_done":
        t = db.get_task(task_id) or {}
        if (t.get("status") or "") == "done":
            db.folder_stats_add(pid, dirs, add_done_deleted=size)
    else:
        db.folder_stats_add(pid, dirs, add_removed=size)


def _stats_note_folder_deleted(pid, rel, files, status_map, mode):
    """删除文件夹子树后更新上级账本，并删掉被删子树的账本行。"""
    if not db.folder_stats_has(pid):
        _backfill_folder_stats(pid)
    dirs = _stats_dirs(rel) if rel else []
    add_done = 0
    add_removed = 0
    for f in files:
        if int(f.get("is_dir") or 0) == 1:
            continue
        size = int(f.get("file_size") or 0)
        if size <= 0:
            continue
        tid = f.get("task_id")
        cst = (status_map.get(tid) or {}).get("status") if tid else None
        if mode == "record_done":
            if cst == "done":
                add_done += size
        else:
            add_removed += size
    if dirs:
        if add_done:
            db.folder_stats_add(pid, dirs, add_done_deleted=add_done)
        if add_removed:
            db.folder_stats_add(pid, dirs, add_removed=add_removed)
    db.folder_stats_delete_subtree(pid, rel)


def download_root() -> str:
    p = db.get_setting("download_root") or ""
    if p:
        return p
    r = str(_nas_root() or "").strip()
    if not r:
        roots = allowed_roots()
        r = roots[0] if roots else ""
    return str(Path(r) / "网盘下载") if r else ""


def set_download_root(path: str):
    db.set_setting("download_root", path)


def start():
    """启动调度器与监控线程"""
    global _started, _sched_thread, _mon_thread
    if _started:
        return
    db.init()
    db.reset_running_on_start()
    try:
        db.release_all_holds()
    except Exception:
        pass
    try:
        aria2.ensure_started(max_concurrent=MAX_CONCURRENT)
    except Exception as e:
        # aria2 可能只是启动瞬间 RPC 未就绪/端口被在跑的旧进程占用；
        # 不能因此拖死整个任务队列，调度线程会定期重试。
        _log.warning("[start] aria2 暂未就绪，调度器继续启动并重试: %s", e)
    try:
        aria2.set_limits(DOWNLOAD_LIMIT_MB, UPLOAD_LIMIT_MB, MAX_CONCURRENT)
    except Exception as e:
        _log.warning("[start] 设置 aria2 限速失败: %s", e)
    # 清理 aria2 里同一路径的重复条目（重启/换链可能遗留）
    try:
        _dedupe_aria2_paths()
    except Exception as e:
        _log.warning("[dedupe] 启动清理失败: %s", e)
    # 夸克任务已改走分块下载：清掉 aria2 从 session 恢复的旧条目
    try:
        _purge_aria2_quark()
    except Exception as e:
        _log.warning("[qdl] 启动清理夸克旧条目失败: %s", e)
    _started = True
    _stop.clear()
    _sched_thread = threading.Thread(target=_scheduler_loop, daemon=True, name="task-sched")
    _sched_thread.start()
    _mon_thread = threading.Thread(target=_monitor_loop, daemon=True, name="task-mon")
    _mon_thread.start()
    # 预热上传目录缓存，避免打开大任务时第一次全量扫描
    threading.Thread(target=prewarm_all_upload_dirs, daemon=True,
                     name="upload-prewarm").start()

    # aria2 每次重启都会换新 gid，启动后立刻按文件路径对账一次
    def _bg_reconcile():
        try:
            time.sleep(2.0)
            # 老任务没有进度账本的，按当前明细回填
            try:
                _backfill_all_folder_stats()
            except Exception as e:
                _log.warning("[stats] 回填失败: %s", e)
            # 先做磁盘对账：修掉"标完成但没文件"和"有文件却还在排队"
            try:
                reconcile_disk()
            except Exception as e:
                _log.warning("[disk] 启动对账失败: %s", e)
            try:
                migrate_empty_dir_tasks()
            except Exception as e:
                _log.warning("[migrate] 空目录归位失败: %s", e)
            reconcile_gids()
            try:
                _cleanup_orphan_files()
            except Exception as e:
                _log.warning("[cleanup] 启动清理失败: %s", e)
            try:
                _backfill_all_folder_status()
            except Exception as e:
                _log.warning("[status] 目录状态回填失败: %s", e)
        except Exception as e:
            _log.warning("[reconcile] 启动对账失败: %s", e)
    threading.Thread(target=_bg_reconcile, daemon=True, name="gid-reconcile").start()


def _task_storage_ready(tdir: str) -> bool:
    """目标所在挂载点是否已就绪：根目录不存在/为空时视为未挂载，跳过对账。"""
    try:
        rp = str(Path(tdir or "").resolve())
    except Exception:
        return False
    for root in allowed_roots():
        try:
            if os.path.commonpath([rp, root]) != root:
                continue
            if not os.path.isdir(root):
                return False
            # 挂载点还在但为空，通常是盘没挂上
            return bool(os.listdir(root))
        except Exception:
            continue
    return False


def reconcile_disk() -> dict:
    """把数据库状态和磁盘实际情况对齐。

    a) done 但目标文件不存在        → 保持 done，记录日志，不自动重下
       （用户可能已重命名/移动/删除；需要重下时用界面“重新下载”）
    b) pending/queueing 但文件已完整 → 标 done（避免重复下载已有文件）
    c) pending 但文件比云端还大     → 删掉残留，保持 pending

    目录任务（is_dir=1）不参与文件级对账。
    """
    kept_missing = 0
    fixed_present = 0
    skipped_storage = 0
    try:
        rows = db.list_tasks(status=None, limit=100000)
    except Exception:
        return {"missing": 0, "present": 0}

    for t in rows:
        if int(t.get("is_dir") or 0) == 1:
            continue
        tdir = t.get("target_dir") or ""
        fname = t.get("file_name") or ""
        if not tdir or not fname:
            continue
        want = int(t.get("file_size") or 0)
        if want <= 0:
            continue
        if not _task_storage_ready(tdir):
            skipped_storage += 1
            continue
        target = Path(tdir) / fname
        st = t.get("status") or ""
        try:
            have = target.stat().st_size if target.is_file() else -1
        except Exception:
            have = -1
        # 夸克分块下载会 ftruncate 预占文件大小，大小相等不代表内容完整；
        # 必须看 .qdl.json 位图是否全部完成，否则重启后会把半成品误标 done。
        complete = (have == want)
        if complete and _drive_is_quark(t):
            complete = quark_dl.is_complete(str(target), want)

        if st == "done" and have != want:
            # done 是最终状态：用户可能已经把文件重命名/移动/删除。
            # 不自动降回 pending，避免重启后把已完成的任务整批重新下载。
            kept_missing += 1
            _log.warning("[disk] #%s %s 标 done 但磁盘 %s != %s，保持 done（不自动重下）",
                         t["id"], fname, have, want)
        elif st in ("pending", "queueing", "paused") and complete:
            # 文件已完整躺在磁盘上 → 直接标完成，别重复下载。
            # 但 aria2 里可能已经把它重新拉起来了（重启恢复 session），
            # 必须先按路径移除 aria2 条目，否则会出现「DB=done、后台还在下」。
            try:
                _remove_aria2_by_paths({str(target)})
            except Exception:
                pass
            try:
                ctl = Path(str(target) + ".aria2")
                if ctl.exists():
                    ctl.unlink()
            except Exception:
                pass
            db.update_task(t["id"], status="done", progress=100.0,
                           downloaded=have, speed=0, finished_at=time.time(),
                           pause_reason=None, gid=None)
            _note_task_status(t, "done")
            fixed_present += 1
            _log.warning("[disk] #%s %s 文件已完整(%s)，标 done", t["id"], fname, have)

    if kept_missing or fixed_present:
        _log.warning("[disk] 对账完成：已完成但文件缺失=%d（保持 done）  已存在标完成=%d",
                     kept_missing, fixed_present)
    if skipped_storage:
        _log.warning("[disk] 目标挂载点未就绪，跳过 %d 个任务的磁盘对账",
                     skipped_storage)
    return {"missing": 0, "kept_missing": kept_missing,
            "present": fixed_present, "skipped": skipped_storage}


def stop():
    _stop.set()
    try:
        quark_dl.stop_all()
    except Exception:
        pass


def _throttle_link():
    """取直链间隔控制"""
    global _last_link_time
    with _link_lock:
        now = time.time()
        wait = LINK_INTERVAL - (now - _last_link_time)
        if wait > 0:
            time.sleep(wait)
        _last_link_time = time.time()


def _enforce_transfer_parallel():
    """每个转存任务内部最多 TRANSFER_PARALLEL 条并行下载。

    按转存 run（转存中心 / 电影转存）分组，超过的按进度保留，其余回
    pending 稍后再来；不同任务互不影响。手动下载不受此限制。
    """
    try:
        runs = db.active_transfer_runs()
    except Exception:
        return
    for _kind, _task_id, roots in runs:
        try:
            rows = db.list_running_in_roots(roots)
            if len(rows) <= TRANSFER_PARALLEL:
                continue
            rows.sort(key=lambda x: float(x.get("progress") or 0), reverse=True)
            for t in rows[TRANSFER_PARALLEL:]:
                try:
                    _stop_aria2_for_slow(t)
                    db.update_task(t["id"], status="pending", gid=None, speed=0,
                                   error="", pause_reason=None,
                                   queue_boost=0, queue_deferred=0)
                    _note_task_status(t, "pending")
                    reset_slow_state(t["id"])
                    _log.warning("[sched] transfer 并行限 %d：暂停并重新排队 task=%s %s",
                                 TRANSFER_PARALLEL, t["id"],
                                 t.get("file_name") or "")
                except Exception:
                    pass
        except Exception:
            traceback.print_exc()


def _transfer_run_drive(kind, task_id):
    try:
        if kind == "movie":
            t = db.get_movie_task(int(task_id))
        else:
            t = db.get_transfer_task(int(task_id))
        return (t or {}).get("drive") or ""
    except Exception:
        return ""


def _scheduler_loop():
    global _drive_rr
    _last_a2_check = 0.0
    while not _stop.is_set():
        try:
            try:
                _enforce_transfer_parallel()
            except Exception:
                traceback.print_exc()
            # aria2 掉线/重启失败时定期自愈，避免把待下载任务直接标失败
            _now_a2 = time.time()
            if _now_a2 - _last_a2_check >= 5.0:
                _last_a2_check = _now_a2
                try:
                    if not aria2.is_alive():
                        _log.warning("[sched] aria2 不可用，尝试重启")
                        aria2.ensure_started(max_concurrent=MAX_CONCURRENT)
                except Exception as e:
                    _log.warning("[sched] aria2 重启失败: %s", e)
                    _stop.wait(3.0)
                    continue
            try:
                if _resume_all_drive_slots():
                    continue
            except Exception:
                pass

            # 转存独立通道：每个转存任务内最多 TRANSFER_PARALLEL 条下载，
            # 名额单独计算，不受下载中心并发上限影响。
            _launched_transfer = False
            try:
                for kind, run_task_id, roots in db.active_transfer_runs():
                    try:
                        if db.count_running_in_roots(roots) >= TRANSFER_PARALLEL:
                            continue
                        drive = _transfer_run_drive(kind, run_task_id)
                        if not drive:
                            continue
                        task = db.next_pending_in_roots(drive, roots)
                        if not task:
                            continue
                        ev = threading.Event()
                        threading.Thread(
                            target=_run_task_ordered, args=(task, ev),
                            daemon=True
                        ).start()
                        ev.wait(timeout=30)
                        _launched_transfer = True
                        break
                    except Exception:
                        traceback.print_exc()
            except Exception:
                traceback.print_exc()
            if _launched_transfer:
                _stop.wait(0.3)
                continue

            # 手动下载通道：只占手动名额，不取转存内部下载。
            try:
                total_running = db.count_running_manual()
            except Exception:
                total_running = 0
            aids = [a.get("id") for a in config.list_accounts() if a.get("id")]
            total_cap = sum(int(DRIVE_LIMITS.get(aid, 5)) for aid in aids) if aids else MAX_CONCURRENT
            if total_running < total_cap:
                drives = aids or list(DRIVE_LIMITS.keys())
                if drives:
                    base = _drive_rr % len(drives)
                    for k in range(len(drives)):
                        idx = (base + k) % len(drives)
                        drive = drives[idx]
                        limit = int(DRIVE_LIMITS.get(drive, 5) or 0)
                        if limit <= 0:
                            continue
                        try:
                            if db.count_running_manual_by_drive(drive) >= limit:
                                continue
                        except Exception:
                            continue
                        task = db.next_pending_for_drive(
                            drive, exclude_transfer=True)
                        if task:
                            _drive_rr = (idx + 1) % len(drives)
                            # 等 addUri 完成后再启动下一条
                            ev = threading.Event()
                            threading.Thread(
                                target=_run_task_ordered, args=(task, ev),
                                daemon=True
                            ).start()
                            ev.wait(timeout=30)
                            break
        except Exception:
            traceback.print_exc()
        _stop.wait(1.0)


def _run_task_ordered(task, ev):
    """调度串行化包装：真正入队完成（或失败）后通知调度器。"""
    try:
        _run_task(task)
    except Exception:
        traceback.print_exc()
    finally:
        try:
            ev.set()
        except Exception:
            pass


def _aria2_entries_by_path(paths=None) -> dict:
    """按目标文件全路径归组 aria2 条目：{path: [entry, ...]}"""
    out = {}
    try:
        entries = (aria2.list_active() or []) + (aria2.list_waiting(0, 5000) or [])
    except Exception:
        entries = []
    for en in entries:
        p = aria2.path_of(en)
        if not p:
            continue
        if paths is not None and p not in paths:
            continue
        out.setdefault(p, []).append(en)
    return out


def _dedupe_aria2_paths() -> int:
    """清理 aria2 中同一路径的重复条目（每个路径只保留一个）。"""
    removed = 0
    for path, group in _aria2_entries_by_path().items():
        if len(group) <= 1:
            continue
        keep = next((e for e in group if e.get("status") == "active"), group[0])
        keep_gid = keep.get("gid")
        for en in group:
            gid = en.get("gid")
            if not gid or gid == keep_gid:
                continue
            try:
                aria2.remove(gid, force=True)
                removed += 1
            except Exception:
                pass
    if removed:
        _log.warning("[dedupe] 清理 aria2 重复条目 %d 个", removed)
    return removed


def _purge_aria2_quark() -> int:
    """升级到分块下载后，把 aria2 里遗留的夸克任务清掉。

    aria2 会从 session 恢复这些任务继续用旧方式下载（被限速到 4MB/s），
    且会和新的分块下载器抢同一个文件，必须在启动时移除。
    """
    try:
        entries = ((aria2.list_active(strict=True) or [])
                   + (aria2.list_waiting(0, 5000, strict=True) or []))
    except Exception as e:
        _log.warning("[qdl] 读取 aria2 队列失败，跳过夸克条目清理: %s", e)
        return 0
    gids = []
    for en in entries:
        uris = []
        for f in (en.get("files") or []):
            for u in (f.get("uris") or []):
                uris.append(str(u.get("uri") or ""))
        if any(("drive.quark.cn" in u) or ("quark" in u) for u in uris):
            gid = en.get("gid")
            if gid:
                gids.append(gid)
    if not gids:
        return 0
    try:
        aria2.pause_many(gids)   # 先暂停，把进度写回 .aria2
        time.sleep(0.5)
        aria2.remove_many(gids)
    except Exception:
        pass
    _log.warning("[qdl] 清理 aria2 里 %d 个夸克旧条目", len(gids))
    return len(gids)


def _local_free_mb(path=None) -> float | None:
    try:
        import shutil
        p = Path(path or download_root())
        # 目标目录可能还不存在：向上找到最近的已存在父目录，绝不再回退到别的盘
        for _ in range(40):
            if p.exists():
                break
            if p.parent == p:
                return None
            p = p.parent
        u = shutil.disk_usage(str(p))
        return u.free / 1024.0 / 1024.0
    except Exception:
        return None


def _drive_free_bytes(drive, a) -> int | None:
    """网盘剩余容量（带短缓存，避免每个文件都请求 quota）。"""
    now = time.time()
    with _upload_quota_lock:
        c = _upload_quota_cache.get(drive)
        if c and now - c[0] < 30:
            return c[1]
    try:
        q = a.quota() or {}
        total = int(q.get("total") or 0)
        used = int(q.get("used") or 0)
        if total <= 0:
            return None
        free = max(0, total - used)
    except Exception:
        return None
    with _upload_quota_lock:
        _upload_quota_cache[drive] = (now, free)
    return free


def _pause_for_space(kind: str, msg: str):
    _log.warning("[space] %s 空间不足，暂停全部 %s 任务: %s", kind, kind, msg)
    try:
        pause_all(kind, reason="space", error=msg)
    except Exception:
        traceback.print_exc()


def _pause_task_for_space(t, msg: str):
    """只暂停目标磁盘不足的那一条任务，不牵连其它挂载点。"""
    try:
        gid = t.get("gid")
        if gid:
            try:
                aria2.pause(gid)
            except Exception:
                pass
        db.update_task(int(t["id"]), status="paused", speed=0,
                       pause_reason="space", error=msg)
        _note_task_status(t, "paused")
        _log.warning("[space] #%s 目标盘空间不足，已暂停：%s",
                     t.get("id"), t.get("target_dir") or "-")
    except Exception:
        _log.warning("[space] 暂停任务 #%s 失败", t.get("id"), exc_info=True)


def _drive_is_quark(task) -> bool:
    try:
        return config.account_type((task or {}).get("drive") or "") == "quark"
    except Exception:
        return False


def _run_task(task):
    global _STORAGE_WARN_AT
    tid = task["id"]
    # 任务可能刚被「清空记录」删掉：不要再启动
    if not db.get_task(tid):
        return
    # 目标挂载点必须已就绪：盘没挂上时 /vol2 之类挂载点目录通常还在（空目录），
    # 直接 mkdir+下载会把大文件写进系统盘。未就绪就保持 pending，等盘回来再跑。
    try:
        _tdir = task.get("target_dir") or download_root()
        if not _task_storage_ready(_tdir):
            _now = time.time()
            if _now - _STORAGE_WARN_AT > 300:
                _STORAGE_WARN_AT = _now
                _log.warning("[sched] 目标挂载点未就绪，暂停调度 #%s：%s",
                             tid, _tdir)
            return
    except Exception:
        pass
    # 本地空间预检：不够时暂停全部下载，等待人工清理
    try:
        if int(task.get("is_dir") or 0) != 1:
            need = max(0, int(task.get("file_size") or 0) - int(task.get("downloaded") or 0))
            free_mb = _local_free_mb(task.get("target_dir"))
            if need > 0 and free_mb is not None and free_mb < need / 1024.0 / 1024.0 + SPACE_RESERVE_MB:
                _pause_task_for_space(
                    task,
                    f"目标磁盘空间不足：需要约 {need/1024/1024/1024:.2f}GB，"
                    f"剩余 {free_mb/1024:.2f}GB；已暂停该任务")
                return
    except Exception:
        pass
    # 重新入队：先丢掉该路径的旧速度样本，避免暂停前的速度残留/续传跳变
    try:
        if task.get("target_dir") and task.get("file_name"):
            _live_speed_clear({str(Path(task["target_dir"]) / task["file_name"])})
    except Exception:
        pass
    db.update_task(tid, status="running", started_at=time.time(), error=None,
                   pause_reason=None, queue_boost=0, queue_deferred=0, gid=None)
    _note_task_status(task, "running")

    # 文件已完整：直接标完成，避免重新下载（paused 恢复/重复入队时常见）
    # 孤儿文件自愈：目标文件存在但缺少 .aria2 控制文件时，aria2 会拒绝下载
    # （"was canceled in order to prevent your file from being truncated to 0"）。
    # 这种情况说明文件不是 aria2 下的、或控制文件已丢失，直接删掉重下。
    # 夸克分块下载会预占文件大小并保留 .qdl.json 位图，不能用「大小相等」判断完成，
    # 也不能当孤儿文件删掉（否则续传每次都从头下）。
    _quark_task = _drive_is_quark(task)
    try:
        if int(task.get("is_dir") or 0) != 1:
            _target = Path(task.get("target_dir") or "") / (task.get("file_name") or "")
            _ctl = Path(str(_target) + ".aria2")
            _want = int(task.get("file_size") or 0)
            _size_ok = _target.is_file() and _target.stat().st_size == _want
            _complete = bool(
                _want > 0 and _size_ok
                and (not _quark_task
                     or quark_dl.is_complete(str(_target), _want)))
            if _complete:
                try:
                    _remove_aria2_by_paths({str(_target)})
                except Exception:
                    pass
                try:
                    if _ctl.exists():
                        _ctl.unlink()
                except Exception:
                    pass
                db.update_task(tid, status="done", progress=100.0,
                               downloaded=_target.stat().st_size, speed=0,
                               finished_at=time.time())
                _note_task_status(task, "done", 100.0)
                _log.warning("[skip] 文件已完整，直接标完成 %s", _target)
                return
            if (_want > 0 and _target.is_file() and not _ctl.exists()
                    and not _quark_task):
                sz = _target.stat().st_size
                _target.unlink()
                _log.warning("[heal] 删除无控制文件的孤儿文件 %s (%d 字节)",
                             _target, sz)
    except Exception as e:
        _log.warning("[heal] 孤儿文件检查失败: %s", e)

    # 建目录任务：不下载，只在 NAS 上建出空文件夹即算完成
    if int(task.get("is_dir") or 0) == 1:
        try:
            target = task.get("target_dir") or download_root()
            Path(target).mkdir(parents=True, exist_ok=True)
            db.update_task(tid, status="done", progress=100.0,
                           downloaded=0, speed=0, finished_at=time.time())
            _log.warning("[dir] 已建目录 %s", target)
        except Exception as e:
            _fail(task, f"建目录失败: {type(e).__name__}: {e}")
        return

    try:
        target_dir = task["target_dir"] or download_root()
        _ensure_dir(target_dir, tid)

        _full = str(Path(target_dir) / (task.get("file_name") or "")) if task.get("file_name") else ""

        a = get_adapter(task["drive"])
        a.ensure_auth()

        _throttle_link()
        # 下载前强制刷新一次 cookie（夸克 CDN 依赖 __puus，过期即报 auth miss）
        if hasattr(a, "prepare_download"):
            try:
                a.prepare_download()
            except Exception as e:
                _log.warning("prepare_download 失败(drive=%s): %s", task["drive"], e)
        url = a.get_download_url(task["file_id"])

        headers = {}
        if hasattr(a, "download_user_agent"):
            ua = a.download_user_agent()
            if ua:
                headers["User-Agent"] = ua
        if hasattr(a, "download_headers"):
            headers.update(a.download_headers() or {})

        # 夸克：走应用内分块并发下载（aria2 在夸克 CDN 上会被按连接限速到
        # ~100KB/s，40 连接也只有 4MB/s；分块并发可跑满带宽）。
        if _quark_task:
            for en in (_aria2_entries_by_path({_full}).get(_full) or []):
                try:
                    aria2.remove(en.get("gid"), force=True)
                except Exception:
                    pass
            if int(task.get("file_size") or 0) <= 0:
                raise RuntimeError("文件大小未知，无法分块下载")
            _guard_partial(task, target_dir)
            if not db.get_task(tid):
                _log.warning("[sched] 任务 %s 已被清空，放弃入队", tid)
                return
            _start_quark_task(task, target_dir, url, headers)
            return

        # 已有同路径的 aria2 条目：直接复用（并清掉同路径重复条目），
        # 避免重复入队，也保证不会因重新签名产生第二个 gid。
        _existing = _aria2_entries_by_path({_full}).get(_full) or [] if _full else []
        if _existing:
            keep = next((e for e in _existing if e.get("status") == "active"), _existing[0])
            keep_gid = keep.get("gid")
            for en in _existing:
                gid0 = en.get("gid")
                if gid0 and gid0 != keep_gid:
                    try:
                        aria2.remove(gid0, force=True)
                    except Exception:
                        pass
            if keep.get("status") == "paused" and keep_gid:
                try:
                    aria2.unpause(keep_gid)
                except Exception:
                    pass
            db.update_task(tid, gid=keep_gid)
            _log.warning("[sched] 复用已有 aria2 任务 %s gid=%s", _full, keep_gid)
            return

        # 续传安全校验：磁盘上已有文件比云端还大，说明文件变了，不能续传
        _guard_partial(task, target_dir)

        # 取链期间任务可能已被清空/删除：不要入队，避免产生孤儿下载
        if not db.get_task(tid):
            _log.warning("[sched] 任务 %s 已被清空，放弃入队", tid)
            return

        gid = aria2.add_uri(url, target_dir, filename=task["file_name"], headers=headers)
        db.update_task(tid, gid=gid)
    except Exception as e:
        _fail(task, f"{type(e).__name__}: {e}")


def _start_quark_task(task, target_dir, url, headers):
    """启动夸克分块下载；进度/完成/失败都通过回调写回数据库。"""
    tid = int(task["id"])
    # 取直链期间用户可能已经暂停/删除：不要再把任务拉起来
    cur = db.get_task(tid)
    if not cur or (cur.get("status") or "") in (
            "paused", "done", "failed", "cancelled", "skipped"):
        _log.warning("[qdl] 任务 %s 已暂停/结束，放弃启动", tid)
        return
    path = str(Path(target_dir) / (task.get("file_name") or ""))
    total = int(task.get("file_size") or 0)
    db.update_task(tid, gid=f"qdl:{tid}", status="running",
                   started_at=time.time(), error=None, pause_reason=None)
    _note_task_status(task, "running", 0)
    _log.warning("[qdl] 启动分块下载 #%s %s (%.2fGB)",
                 tid, Path(path).name, total / 1073741824.0)

    def _cur():
        """取数据库里的最新任务行：_note_task_status 需要正确的 old 状态/进度。"""
        try:
            return db.get_task(tid) or task
        except Exception:
            return task

    def on_progress(done, speed):
        try:
            cur = _cur()
            prog = min(99.9, done * 100.0 / total) if total else 0.0
            db.update_task(tid, downloaded=int(done), progress=prog,
                           speed=int(speed))
            _note_task_status(cur, "running", prog)
        except Exception:
            pass

    def on_done(done):
        try:
            cur = _cur()
            db.update_task(tid, status="done", progress=100.0,
                           downloaded=int(done), speed=0,
                           finished_at=time.time())
            _note_task_status(cur, "done", 100.0)
            _live_speed_clear({path})
            _log.warning("[qdl] 完成 #%s %s", tid, Path(path).name)
        except Exception:
            traceback.print_exc()

    def on_error(msg):
        try:
            _log.warning("[qdl] 失败 #%s: %s", tid, msg)
            _fail(_cur(), str(msg))
        except Exception:
            traceback.print_exc()

    quark_dl.start(tid, path, total, url, headers,
                   on_progress, on_done, on_error)


def _guard_partial(task, target_dir):
    """续传前校验：磁盘已有文件若大于云端大小，删掉重下，避免接出坏文件"""
    try:
        name = task.get("file_name") or ""
        size = int(task.get("file_size") or 0)
        if not name or size <= 0:
            return
        f = Path(target_dir) / name
        if not f.exists():
            return
        have = f.stat().st_size
        if have > size:
            _log.warning("续传放弃：%s 磁盘 %d > 云端 %d，删除后重下", f, have, size)
            try:
                f.unlink()
            except Exception:
                pass
            for suf in (".aria2", ".qdl.json", ".qdl.json.tmp"):
                ctl = Path(str(f) + suf)
                if ctl.exists():
                    try:
                        ctl.unlink()
                    except Exception:
                        pass
    except Exception as e:
        _log.warning("_guard_partial 失败: %s", e)


def _relink_task(task) -> bool:
    """直链失效后换链重下：暂停→移除旧任务→刷新 cookie→重签→重新入队。

    aria2 靠 .aria2 控制文件续传，已下载分片不会丢。
    返回 True 表示已重新入队。
    """
    tid = task["id"]
    try:
        gid = task.get("gid")
        if gid:
            # 先 pause 让 aria2 把进度写回 .aria2，再移除
            try:
                aria2.pause(gid)
            except Exception:
                pass
            time.sleep(0.6)
            # 强制移除，避免残留任务继续占用并发名额
            try:
                aria2.remove(gid, force=True)
            except Exception:
                pass
            time.sleep(0.3)

        # 兜底：按文件路径清理同名的重复任务。
        # 关键：必须 pause 等 aria2 把进度写回 .aria2 再 remove，
        # 直接 forceRemove 会导致"文件还在但控制文件没了"，重新入队必然报错。
        try:
            full = str(Path(task.get("target_dir") or "") / (task.get("file_name") or ""))
            dup = [en for en in (aria2.list_active() or []) + (aria2.list_waiting(0, 1000) or [])
                   if aria2.path_of(en) == full]
            if dup:
                for en in dup:
                    try:
                        aria2.pause(en.get("gid"))
                    except Exception:
                        pass
                time.sleep(0.8)     # 等 aria2 flush 进度到 .aria2
                for en in dup:
                    try:
                        aria2.remove(en.get("gid"))
                    except Exception:
                        pass
                    _log.warning("[relink] 清理重复任务 gid=%s %s",
                                 en.get("gid"), task.get("file_name"))
                time.sleep(0.3)
        except Exception:
            pass
        db.update_task(tid, status="pending", gid=None,
                       retry_count=task.get("retry_count") or 0,
                       error="直链失效，已换链重下")
        _note_task_status(task, "pending")
        _log.warning("任务 %s 直链失效，已重新入队换链", tid)
        return True
    except Exception as e:
        _log.warning("_relink_task 失败 tid=%s: %s", tid, e)
        return False


def _is_link_error(msg: str) -> bool:
    """判断错误是否为直链/鉴权失效（可换链重试）"""
    m = (msg or "").lower()
    keys = ("412", "403", "401", "auth miss", "precondition",
            "precondition failed", "requestdenied", "expired",
            "forbidden", "uri too long")
    return any(k in m for k in keys)


def _fail(task, msg):
    retry = (task.get("retry_count") or 0) + 1
    tid = task["id"]
    _zero_watch.pop(int(tid), None)
    if task.get("gid"):
        try:
            aria2.remove(task.get("gid"), force=True)
        except Exception:
            pass
    if retry < MAX_RETRY:
        # 还在自动重试：不报错，留在「进行中」，只有重试次数用尽才进「失败」
        # 必须清掉旧 gid：否则监控线程会继续用失败任务的 gid 判错，瞬间烧完重试次数
        db.update_task(tid, status="pending", retry_count=retry, error="",
                       gid=None, speed=0)
        _note_task_status(task, "pending")
    else:
        db.update_task(tid, status="failed", retry_count=retry,
                       error=msg, finished_at=time.time())
        _note_task_status(task, "failed")


def reconcile_gids() -> int:
    """aria2 重启后 gid 会变，数据库里的旧 gid 失效。

    用「目标文件全路径」把数据库里 running 的任务与 aria2 实际任务对上，
    写回真实 gid。返回修正条数。
    """
    try:
        entries = []
        entries.extend(aria2.list_active(strict=True) or [])
        entries.extend(aria2.list_waiting(0, 1000, strict=True) or [])
    except Exception as e:
        _log.warning("[reconcile] 读取 aria2 队列失败，本轮跳过: %s", e)
        return 0

    by_path = {}
    by_status = {}
    for en in entries:
        pp = aria2.path_of(en)
        if pp:
            by_path[pp] = en.get("gid")
            by_status[pp] = str(en.get("status") or "")

    # 注意：by_path 为空 = aria2 里什么都没有（可能刚重启/清空）。
    # 此时不能直接 return，否则 running/queueing 的僵尸状态永远清不掉。
    # 下面缺失分支会把它们全部降回 pending。


    fixed = 0
    demoted = 0

    # ---- 1) running / queueing：gid 对不上就修正；aria2 里没有就降回 pending ----
    # queueing 也必须对账：aria2 重启后 session 被清空，这些任务实际已不在队列，
    # 但状态仍是 queueing，会导致 count_running() 虚高、调度器永久卡死。
    try:
        rows = (db.list_tasks(status="running", limit=2000)
                + db.list_tasks(status="queueing", limit=2000))
    except Exception:
        rows = []

    _now = time.time()
    for t in rows:
        tdir = t.get("target_dir") or ""
        fname = t.get("file_name") or ""
        if not tdir or not fname:
            continue
        full = str(Path(tdir) / fname)
        # 夸克分块下载任务不在 aria2 里：线程还活着就保持 running；
        # 应用重启/线程退出后才降回 pending，靠 .qdl.json 位图续传。
        if str(t.get("gid") or "").startswith("qdl:"):
            if quark_dl.is_running(t["id"]):
                continue
            _live_speed_clear({full})
            db.update_task(t["id"], status="pending", gid=None, speed=0)
            _note_task_status(t, "pending")
            demoted += 1
            continue
        real = by_path.get(full)
        if real:
            if real != t.get("gid"):
                db.update_task(t["id"], gid=real)
                fixed += 1
            if ((t.get("status") or "") == "queueing"
                    and (t.get("pause_reason") or "") == "concurrency"
                    and by_status.get(full) in ("active", "waiting")):
                # aria2 重启/被重新拉起后，并发让位的任务必须重新停下，
                # 否则数据库显示「队列中」、实际却在偷偷下载。
                _stop_aria2_entry(real, by_status.get(full))
        else:
            # _run_task 刚置 running、还在取直链（gid 尚未写回）时不能降级，
            # 否则调度器会再启动一个线程，同一路径重复 addUri。
            if ((t.get("status") or "") == "running" and not t.get("gid")
                    and _now - float(t.get("started_at") or 0) < 180):
                continue
            # aria2 里没有这个文件 → 假 running，降回 pending 重新排队
            _live_speed_clear({full})
            reset_slow_state(t["id"])
            db.update_task(t["id"], status="pending", gid=None, speed=0,
                           retry_count=0, error="")
            _note_task_status(t, "pending")
            demoted += 1

    # ---- 1.5) done / paused / 无记录：清掉或暂停 aria2 残留 ----
    # 典型场景：任务已标 done（或已被删除），但 aria2 重启后从 session 恢复，
    # 仍在后台默默下载。用户手动暂停时 gid 变了，也会出现 DB=paused、aria2=active。
    remove_gids = []
    pause_gids = []
    for full, gid in list(by_path.items()):
        if not full or not gid:
            continue
        t = db.find_task_by_path(full)
        if t is None:
            # 数据库里没有这条任务：aria2 孤儿条目，直接移除（只处理下载根内路径）
            try:
                if not path_allowed(full):
                    continue
            except Exception:
                continue
            remove_gids.append(gid)
            by_path.pop(full, None)
            continue
        st = (t.get("status") or "").strip()
        if st in ("done", "skipped", "cancelled"):
            remove_gids.append(gid)
            by_path.pop(full, None)
        elif st == "paused":
            # 暂停中的任务保留在 aria2 队列，但必须是 paused，不能继续跑
            pause_gids.append(gid)
            if t.get("gid") != gid:
                try:
                    db.update_task(t["id"], gid=gid)
                except Exception:
                    pass
    if remove_gids:
        try:
            aria2.pause_many(remove_gids)
            time.sleep(0.6)
            aria2.remove_many(remove_gids)
        except Exception:
            pass
    if pause_gids:
        try:
            aria2.pause_many(pause_gids)
        except Exception:
            pass
    removed_stale = len(remove_gids)
    paused_stale = len(pause_gids)

    # ---- 2) failed / pending：如果 aria2 里正在跑，说明状态错了 → 改成 running ----
    try:
        others = (db.list_tasks(status="failed", limit=2000)
                  + db.list_tasks(status="pending", limit=2000)
                  + db.list_tasks(status="queueing", limit=2000))
    except Exception:
        others = []

    promoted = 0
    for t in others:
        tdir = t.get("target_dir") or ""
        fname = t.get("file_name") or ""
        if not tdir or not fname:
            continue
        # 夸克任务走分块下载器，不能因为 aria2 里还有旧条目就提升成 running
        if _drive_is_quark(t):
            continue
        # 只认完整路径：同名文件在不同子目录很常见，按文件名匹配会串台。
        # aria2 里是 paused 条目时不要提成 running（DB=running、aria2=paused 会
        # 永远占着并发名额不动），保持 pending 交给调度器复用并 unpause。
        full = str(Path(tdir) / fname)
        real = by_path.get(full)
        if real and by_status.get(full) != "paused":
            db.update_task(t["id"], status="running", gid=real, error="",
                           retry_count=0)
            _note_task_status(t, "running")
            promoted += 1

    if fixed or demoted or promoted or removed_stale or paused_stale:
        _log.warning("[reconcile] 修正 gid=%d  降回 pending=%d  提为 running=%d"
                     "  清理残留=%d  暂停残留=%d",
                     fixed, demoted, promoted, removed_stale, paused_stale)
    return fixed + demoted + promoted + removed_stale + paused_stale


def _reconcile_one(task) -> bool:
    """单个任务 gid 失效时重新对账

    在 aria2 里找到同路径任务 → 修正 gid；
    找不到 → 说明它其实没在下载（占名额的假 running），降回 pending 重新排队。
    """
    try:
        # aria2 不可达时绝不能按「找不到任务」清半成品，等下一轮再对账
        if not aria2.is_alive():
            return False
        # 夸克分块下载不在 aria2 里：gid 失效也不能按 aria2 逻辑清文件和标完成，
        # 半成品（ftruncate 预占大小）会被误判成完整
        if _drive_is_quark(task):
            return False
        tdir = task.get("target_dir") or ""
        fname = task.get("file_name") or ""
        if not tdir or not fname:
            return False
        full = str(Path(tdir) / fname)

        for en in (aria2.list_active(strict=True) or []):
            if aria2.path_of(en) == full:
                if en.get("gid") != task.get("gid"):
                    db.update_task(task["id"], gid=en.get("gid"))
                return True
        for en in (aria2.list_waiting(0, 1000, strict=True) or []):
            if aria2.path_of(en) == full:
                if en.get("gid") != task.get("gid"):
                    db.update_task(task["id"], gid=en.get("gid"))
                return True

        # aria2 里没有这个任务。分两种情况：
        #   a) 文件已完整下载（大小 == 云端大小）→ aria2 下完自动删了控制文件，标 done
        #   b) 文件不完整或不存在 → 假 running，降回 pending 重新排队
        _target = Path(tdir) / fname
        _want_sz = int(task.get("file_size") or 0)
        _have_sz = -1
        try:
            if _target.is_file():
                _have_sz = _target.stat().st_size
        except Exception:
            pass

        if _want_sz > 0 and _have_sz == _want_sz:
            reset_slow_state(task["id"])
            db.update_task(task["id"], status="done", progress=100.0,
                           downloaded=_have_sz, speed=0, gid=None,
                           error="", finished_at=time.time())
            _note_task_status(task, "done")
            _log.warning("[reconcile] #%s %s 文件已完整(%d)，标 done",
                         task["id"], fname, _have_sz)
            return True

        # 不完整：清掉残留文件和控制文件，降回 pending，让下次干净重下
        if _have_sz >= 0:
            try:
                _target.unlink()
            except Exception:
                pass
        for _suffix in (".aria2", ".part", ".tmp", ".qdl.json", ".qdl.json.tmp"):
            _c = Path(str(_target) + _suffix)
            try:
                if _c.is_file():
                    _c.unlink()
            except Exception:
                pass

        if (task.get("status") or "") in ("running", "queueing", "retrying"):
            _live_speed_clear({full})
            reset_slow_state(task["id"])
            db.update_task(task["id"], status="pending", gid=None, speed=0,
                           retry_count=0, error="")
            _note_task_status(task, "pending")
            _log.warning("[reconcile] #%s %s 不在 aria2 中且文件不完整(%s/%s)，"
                         "已清残留并降回 pending",
                         task["id"], fname, _have_sz, _want_sz)
            return True
    except Exception as e:
        _log.warning("[reconcile] _reconcile_one 异常: %s", e)
    return False


def _slow_full_path(t):
    tdir = t.get("target_dir") or ""
    fname = t.get("file_name") or ""
    return str(Path(tdir) / fname) if tdir and fname else ""


def reset_slow_state(task_id):
    """用户手动操作后清掉该任务的低速/停滞观察计时。"""
    try:
        _slow_watch.pop(int(task_id), None)
        _zero_watch.pop(int(task_id), None)
    except Exception:
        pass


def _stop_aria2_for_slow(t):
    gid = t.get("gid")
    if gid:
        try:
            aria2.pause(gid)
        except Exception:
            pass
        time.sleep(0.6)
        try:
            aria2.remove(gid)
        except Exception:
            pass
    full = _slow_full_path(t)
    if full:
        _live_speed_clear({full})


def _slow_max_deferred(drive):
    try:
        limit = int(DRIVE_LIMITS.get(config.resolve_type(drive) or drive) or 0)
    except Exception:
        limit = 0
    return max(0, limit - SLOW_NORMAL_FLOOR)


def _slow_resign_task(t, speed):
    """低速第一次：停掉当前 gid，重新入队并优先尝试新直链。"""
    drive = t.get("drive") or ""
    _stop_aria2_for_slow(t)
    cnt = int(t.get("slow_resign_count") or 0) + 1
    db.update_task(t["id"], status="pending", gid=None, speed=0, error="",
                   pause_reason=None, queue_boost=1, queue_deferred=0,
                   slow_resign_count=cnt, retry_count=0, link_retry=0)
    _note_task_status(t, "pending")
    _slow_watch.pop(t["id"], None)
    _slow_resign_at[drive] = time.time()
    _log.warning("[slow] task=%s drive=%s %.1fMB/s -> 重签直链(第%d次)",
                 t["id"], drive or "-", speed / 1048576, cnt)


def _slow_defer_task(t, speed):
    """重签后仍低速：排到普通任务之后。"""
    _stop_aria2_for_slow(t)
    now = time.time()
    cnt = int(t.get("slow_defer_count") or 0) + 1
    db.update_task(t["id"], status="pending", gid=None, speed=0, error="",
                   pause_reason=None, queue_boost=0, queue_deferred=1,
                   slow_defer_count=cnt, slow_defer_at=now)
    _note_task_status(t, "pending")
    _slow_watch.pop(t["id"], None)
    _log.warning("[slow] task=%s %.1fMB/s -> 降级到队尾(第%d次)",
                 t["id"], speed / 1048576, cnt)


def _aria2_restart_take() -> bool:
    global _aria2_restart_at
    now = time.time()
    with _aria2_restart_lock:
        if now - _aria2_restart_at < ARIA2_RESTART_COOLDOWN:
            return False
        _aria2_restart_at = now
        return True


def _start_aria2_restart_async(reason: str = "") -> None:
    """低速重签多次无效时，优雅重启 aria2（session 会保存，续传继续）。"""
    def _run():
        try:
            _log.warning("[slow] %s -> 自动重启 aria2", reason)
            aria2.shutdown()
            for _ in range(24):
                time.sleep(0.5)
                if not aria2.is_alive():
                    break
            aria2.ensure_started(max_concurrent=MAX_CONCURRENT)
            _log.warning("[slow] aria2 已自动重启")
        except Exception:
            _log.warning("[slow] aria2 自动重启失败: %s",
                         traceback.format_exc())
    threading.Thread(target=_run, daemon=True, name="aria2-restart").start()


def _maybe_slow_transfer(t, st, speed):
    """转存任务内部下载：<10MB/s 持续 60 秒且未到 90%，重签直链换 CDN。

    与下载中心对齐：启动/重签后先观察 90 秒，速度为 0 不算慢，
    最多重签 2 次；达到上限后保持运行，不再触发 aria2 全局重启。
    """
    tid = int(t["id"])
    if (t.get("status") or "") not in ("running", "queueing"):
        _slow_watch.pop(tid, None)
        return False
    if (st.get("status") or "") != "active":
        _slow_watch.pop(tid, None)
        return False
    # 刚启动/刚重签：先给起速留时间，别在爬坡阶段判慢
    started = float(t.get("started_at") or 0)
    if not started or time.time() - started < TRANSFER_SLOW_GRACE_SECONDS:
        _slow_watch.pop(tid, None)
        return False
    # 速度为 0 是连接建立、续传对账或完成校验，不是慢；交给 aria2 超时处理
    if int(st.get("downloadSpeed") or 0) <= 0:
        _slow_watch.pop(tid, None)
        return False
    total = int(t.get("file_size") or 0)
    done = int(t.get("downloaded") or 0)
    if total <= 0:
        _slow_watch.pop(tid, None)
        return False
    pct = float(t.get("progress") or 0)
    if pct <= 0:
        pct = done * 100.0 / total
    if pct >= TRANSFER_SLOW_TAIL_PCT:
        _slow_watch.pop(tid, None)
        return False
    if speed >= TRANSFER_SLOW_SPEED:
        _slow_watch.pop(tid, None)
        return False
    now = time.time()
    w = _slow_watch.get(tid)
    if not w or w.get("mode") != "transfer":
        _slow_watch[tid] = {"mode": "transfer", "since": now,
                            "blocked": False, "blocked_until": 0}
        return False
    if w.get("blocked"):
        if now < float(w.get("blocked_until") or 0):
            return False
        w["blocked"] = False
        w["blocked_until"] = 0
        w["since"] = now
        return False
    if now - float(w.get("since") or now) < TRANSFER_SLOW_SECONDS:
        return False
    if int(t.get("slow_resign_count") or 0) >= TRANSFER_SLOW_MAX_RESIGN:
        # 达到上限后保持运行，不再重启 aria2：
        # 全局重启会掐断下载中心和其他转存任务的连接，越弄越慢。
        w["blocked"] = True
        w["blocked_until"] = now + 600
        _log.warning("[slow] transfer task=%s 重签次数已达上限 %d，保持运行",
                     tid, TRANSFER_SLOW_MAX_RESIGN)
        return False
    _slow_resign_task(t, speed)
    return True


def _check_stall(t, st):
    """速度为 0 且 5 分钟内毫无下载进展：按失败重试（所有下载通用）。

    只认 aria2 active 且 downloadSpeed<=0；如果 completedLength 仍在增长，
    说明只是速度统计抖动（或正在收尾），不算停滞。下载完成后的校验阶段
    （completedLength == totalLength）也不判停滞。
    """
    tid = int(t["id"])
    if (t.get("status") or "") not in ("running", "queueing") \
            or (st.get("status") or "") != "active":
        _zero_watch.pop(tid, None)
        return False
    total = int(st.get("totalLength") or 0)
    done = int(st.get("completedLength") or 0)
    if total > 0 and done >= total:
        _zero_watch.pop(tid, None)
        return False
    if int(st.get("downloadSpeed") or 0) > 0:
        _zero_watch.pop(tid, None)
        return False
    now = time.time()
    w = _zero_watch.get(tid)
    if not w:
        _zero_watch[tid] = (now, done)
        return False
    since, last_done = w
    if done > last_done:
        # 速度显示 0，但字节仍在推进：不是停滞，重新计时
        _zero_watch[tid] = (now, done)
        return False
    if now - since < STALL_ZERO_SPEED_SECONDS:
        return False
    _zero_watch.pop(tid, None)
    mins = STALL_ZERO_SPEED_SECONDS // 60
    _log.warning("[stall] task=%s 速度为0且无进展持续%d分钟 -> 失败重试 %s",
                 tid, mins, t.get("file_name") or "")
    _fail(t, f"下载停滞：速度为 0 且无进展超过 {mins} 分钟")
    return True


def _maybe_slow(t, st, speed, drive_speeds=None):
    """低速策略入口。返回 True 表示本次已重签/降级/判失败，调用方应 continue。"""
    tid = t["id"]
    if int(t.get("is_dir") or 0) == 1:
        return False
    if (t.get("kind") or "download") != "download":
        return False
    if _check_stall(t, st):
        return True
    if (t.get("origin") or "") == "transfer":
        return _maybe_slow_transfer(t, st, speed)
    if (t.get("status") or "") not in ("running", "queueing"):
        _slow_watch.pop(tid, None)
        return False
    if (st.get("status") or "") != "active":
        _slow_watch.pop(tid, None)
        return False
    if int(st.get("downloadSpeed") or 0) <= 0:
        # 续传校验/对账阶段不算低速
        _slow_watch.pop(tid, None)
        return False

    now = time.time()
    started = float(t.get("started_at") or 0)
    if not started or now - started < SLOW_GRACE_SECONDS:
        return False
    total = int(t.get("file_size") or 0)
    done = int(t.get("downloaded") or 0)
    if total <= 0 or total - done < SLOW_MIN_REMAINING_MB * 1024 * 1024:
        _slow_watch.pop(tid, None)
        return False
    if float(t.get("progress") or 0) >= 95:
        _slow_watch.pop(tid, None)
        return False

    low_abs = speed < SLOW_SPEED_MB * 1024 * 1024
    low_rel = False
    vals = sorted(v for v in (drive_speeds or []) if v > 0)
    if len(vals) > 1:
        med = vals[len(vals) // 2]
        if max(vals) <= SLOW_SPEED_MB * 1024 * 1024:
            # 同网盘所有活跃任务都慢：线路/服务端瓶颈，不重签不降级
            low_abs = False
            low_rel = False
        else:
            low_rel = (speed < med * 0.4
                       and speed < SLOW_SPEED_MB * 2 * 1024 * 1024)
    if not (low_abs or low_rel):
        _slow_watch.pop(tid, None)
        return False

    drive = t.get("drive") or ""
    try:
        active_count = db.count_running_by_drive(drive)
    except Exception:
        active_count = 0
    try:
        normal_pending = db.count_pending_normal(drive=drive, exclude_id=tid)
    except Exception:
        normal_pending = 0
    # 只有一个任务且没有同网盘待下载任务：没有竞争，不折腾
    if active_count < 2 and normal_pending <= 0:
        _slow_watch.pop(tid, None)
        return False

    w = _slow_watch.get(tid)
    if not w:
        _slow_watch[tid] = {"since": now, "blocked": False, "blocked_until": 0}
        return False
    if w.get("blocked"):
        until = float(w.get("blocked_until") or 0)
        if until and now >= until:
            w["blocked"] = False
            w["blocked_until"] = 0
        else:
            return False
    if now - w.get("since", now) < SLOW_SECONDS:
        return False

    if int(t.get("slow_resign_count") or 0) < SLOW_MAX_RESIGN:
        if now - float(_slow_resign_at.get(drive) or 0) < SLOW_RESIGN_COOLDOWN:
            return False
        _slow_resign_task(t, speed)
        return True

    defer_count = int(t.get("slow_defer_count") or 0)
    if defer_count >= SLOW_DEFER_MAX:
        w["blocked"] = True
        w["blocked_until"] = now + 300
        _log.warning("[slow] task=%s 降级次数已达上限 %d，保持运行",
                     tid, SLOW_DEFER_MAX)
        return False
    defer_at = float(t.get("slow_defer_at") or 0)
    if defer_count > 0 and now - defer_at < SLOW_DEFER_COOLDOWN:
        w["blocked"] = True
        w["blocked_until"] = defer_at + SLOW_DEFER_COOLDOWN
        return False
    if int(t.get("queue_deferred") or 0) == 1:
        return False

    max_def = _slow_max_deferred(drive)
    try:
        deferred_count = db.count_deferred(drive=drive)
    except Exception:
        deferred_count = 0
    if deferred_count >= max_def:
        w["blocked"] = True
        w["blocked_until"] = now + 300
        _log.warning("[slow] task=%s 网盘 %s 降级任务已达上限 %d，保持原状",
                     tid, drive or "-", max_def)
        return False
    if normal_pending <= 0:
        w["blocked"] = True
        w["blocked_until"] = now + 300
        return False
    _slow_defer_task(t, speed)
    return True


def _monitor_loop():
    """轮询 aria2 进度，更新 DB"""
    global _last_space_check
    while not _stop.is_set():
        try:
            # 本地磁盘空间监控：已经下载到一半时磁盘写满也要暂停
            if time.time() - _last_space_check >= 5:
                _last_space_check = time.time()
                try:
                    _running_for_space = db.list_tasks(status="running",
                                                       limit=3000)
                    _by_dir = {}
                    for _t in _running_for_space:
                        if int(_t.get("is_dir") or 0) == 1:
                            continue
                        _d = _t.get("target_dir") or download_root()
                        _by_dir.setdefault(_d, []).append(_t)
                    for _d, _ts in _by_dir.items():
                        free_mb = _local_free_mb(_d)
                        if free_mb is not None and free_mb < SPACE_RESERVE_MB:
                            _msg = (f"目标磁盘空间不足：{_d} 仅剩 "
                                    f"{free_mb/1024:.2f}GB；已暂停该盘任务")
                            for _t in _ts:
                                _pause_task_for_space(_t, _msg)
                except Exception:
                    pass
            # 并发让位的 queueing 任务在 aria2 里是 paused，不需要每轮 tellStatus；
            # 排除它们，避免上百条任务每 0.5 秒刷一次 RPC。
            rows = (db.list_tasks(status="running", limit=3000)
                    + [t for t in db.list_tasks(status="queueing", limit=5000)
                       if (t.get("pause_reason") or "") != "concurrency"])
            items = []
            for t in rows:
                gid = t.get("gid")
                if not gid:
                    continue
                # 夸克分块下载器自己更新进度/速度，不能用 aria2 的 qdl: 标记去查询
                if str(gid).startswith("qdl:"):
                    continue
                st = None
                try:
                    st = aria2.tell_status(gid, strict=True)
                except RuntimeError as e:
                    # GID 确实不存在 → 走对账；其它 RPC 错误（超时/连接）本轮跳过
                    if "not found" in str(e).lower() or "gid" in str(e).lower():
                        st = {}
                    else:
                        continue
                except Exception:
                    # aria2 暂时不可达：本轮跳过，绝不能当成「任务不存在」去删半成品
                    continue
                if not st:
                    # gid 失效（aria2 重启过）：按文件路径重新对账
                    reset_slow_state(t["id"])
                    _reconcile_one(t)
                    continue
                status = st.get("status")
                total = int(st.get("totalLength") or 0)
                done = int(st.get("completedLength") or 0)
                _full = aria2.path_of(st)
                if not _full and t.get("target_dir") and t.get("file_name"):
                    _full = str(Path(t["target_dir"]) / t["file_name"])
                speed = _note_speed(_full, done, status == "active",
                                    int(st.get("downloadSpeed") or 0))
                if _full and status != "active":
                    _live_speed_clear({_full})
                prog, done = _safe_progress(
                    status, total, done, int(st.get("downloadSpeed") or 0),
                    t.get("progress"), t.get("downloaded"))
                items.append((t, st, status, speed, prog, done))

            # 先汇总每个网盘的活跃速度，低速相对判断只看同网盘，避免被其他网盘带偏
            drive_speeds = {}
            for t, st, status, speed, prog, done in items:
                if status == "active" and speed > 0:
                    drive_speeds.setdefault(t.get("drive") or "", []).append(speed)

            for t, st, status, speed, prog, done in items:
                try:
                    # 本轮快照可能早于并发下调：以数据库最新的「让位」标记为准，
                    # 避免把刚标成 queueing 的任务又改回 paused/running。
                    # （enforce 先改库再暂停 aria2，监控拿到的 t 还是旧值）
                    cur = db.get_task(t["id"]) or {}
                    if ((cur.get("status") or "") == "queueing"
                            and (cur.get("pause_reason") or "") == "concurrency"):
                        if status in ("active", "waiting"):
                            _stop_aria2_entry(t.get("gid"),
                                              "active" if status == "active" else "waiting")
                        continue
                    if _maybe_slow(t, st, speed,
                                   drive_speeds.get(t.get("drive") or "", [])):
                        continue
                except Exception:
                    _log.warning("[slow] 判断异常 task=%s: %s",
                                 t.get("id"), traceback.format_exc())
                    reset_slow_state(t.get("id"))

                if status == "complete":
                    db.update_task(t["id"], status="done", progress=100.0,
                                   downloaded=done, speed=0, finished_at=time.time())
                    _note_task_status(t, "done", 100.0)
                elif status in ("error", "removed"):
                    emsg = st.get("errorMessage") or f"errorCode={st.get('errorCode')}"
                    # 直链/鉴权失效：先换链重下，别直接算失败
                    if _is_link_error(emsg) and (t.get("link_retry") or 0) < LINK_RETRY:
                        n = (t.get("link_retry") or 0) + 1
                        db.update_task(t["id"], link_retry=n, progress=prog,
                                       downloaded=done, speed=0)
                        t["link_retry"] = n
                        if _relink_task(t):
                            continue
                    _fail(t, emsg)
                elif status == "paused":
                    if ((t.get("status") or "") == "queueing"
                            and (t.get("pause_reason") or "") == "concurrency"):
                        # 并发让位：保持「队列中」，不要被 aria2 的 paused 改成「已暂停」
                        db.update_task(t["id"], status="queueing", progress=prog,
                                       downloaded=done, speed=0)
                        _note_task_status(t, "queueing", prog)
                    else:
                        db.update_task(t["id"], status="paused", progress=prog,
                                       downloaded=done, speed=0)
                        _note_task_status(t, "paused", prog)
                elif status == "waiting":
                    # aria2 里在排队（不在 active）：状态改 queueing，别一直标 running。
                    # 否则 count_running() 虚高、调度器以为满员，UI 也显示成"下载中 0%"。
                    db.update_task(t["id"], status="queueing", progress=prog,
                                   downloaded=done, speed=0)
                    _note_task_status(t, "queueing", prog)
                elif status == "active":
                    # 从排队进入真正下载：状态改回 running
                    if (t.get("status") or "") != "running":
                        db.update_task(t["id"], status="running", progress=prog,
                                       downloaded=done, speed=speed)
                    else:
                        db.update_task(t["id"], progress=prog, downloaded=done,
                                       speed=speed)
                    _note_task_status(t, "running", prog)
                else:
                    db.update_task(t["id"], progress=prog, downloaded=done, speed=speed)
            # 有并发空位时恢复被并发限制暂停的任务
            try:
                _resume_all_drive_slots()
            except Exception:
                pass
            global _last_reconcile, _last_limit_check
            _now = time.time()
            # 每 30 秒校验各网盘并发：应用重启/aria2 恢复 session 后，
            # 已存在的 active 不会自己减少，需要主动收敛到配置的并发数。
            if _now - _last_limit_check >= 30:
                _last_limit_check = _now
                for _d, _lim in list(DRIVE_LIMITS.items()):
                    try:
                        if db.count_running_by_drive(_d) > int(_lim or 0):
                            _enforce_drive_limit(_d, int(_lim or 0))
                    except Exception:
                        pass
            # 每 10 秒全量对账一次：修正 aria2 与数据库状态不一致
            if _now - _last_reconcile >= 10:
                _last_reconcile = _now
                try:
                    reconcile_gids()
                except Exception as e:
                    _log.warning("[reconcile] 周期对账失败: %s", e)
            global _last_status_rebuild
            if _now - _last_status_rebuild >= 300:
                _last_status_rebuild = _now
                try:
                    _backfill_all_folder_status()
                except Exception as e:
                    _log.warning("[status] 周期重建失败: %s", e)
        except Exception:
            traceback.print_exc()
        _stop.wait(0.5)




# ---------- 目录记录（清空任务时可只回收本次新建的目录） ----------
def _make_dirs(path: str) -> list:
    """逐级创建目录，返回本次真正新建的那些（从外到内）"""
    p = Path(path)
    missing = []
    cur = p
    while True:
        if cur.exists():
            break
        missing.append(str(cur))
        if cur.parent == cur:
            break
        cur = cur.parent
    missing.reverse()
    if missing:
        Path(path).mkdir(parents=True, exist_ok=True)
    return missing


def _ensure_dir(path: str, task_id: int):
    """为单个任务建目录，并把它新建的部分记到任务上"""
    new_dirs = _make_dirs(path)
    if new_dirs:
        db.update_task(task_id, created_dirs=json.dumps(new_dirs))
    return new_dirs


def cleanup_task_files(task: dict, remove_partial: bool = True) -> list:
    """清理一个任务的落盘文件 + 仅由它新建的目录

    返回被删除的路径列表。

    三种情况：
      1) 文件夹任务（is_dir=1）：按 download_files 里记录的每个子文件逐个删，
         再自内向外 rmdir 空目录；不直接 rmtree，避免误删共享父目录。
      2) 普通文件任务：删 base / base.aria2 / base.part / base.tmp
      3) 建目录任务（is_dir=1 且无子文件）：只 rmdir 自己
    """
    import os
    removed = []
    tdir = task.get("target_dir") or ""
    fname = task.get("file_name") or ""
    tid = task.get("id")
    # 夸克分块下载线程如果还在跑，先停掉，避免边删边写
    if tid:
        try:
            quark_dl.cancel(int(tid))
        except Exception:
            pass

    def _rm_file(p):
        try:
            pp = Path(p)
            if pp.is_file():
                pp.unlink()
                removed.append(str(pp))
        except OSError:
            pass

    def _rm_ctl(p):
        for suf in (".aria2", ".part", ".tmp", ".qdl.json", ".qdl.json.tmp"):
            _rm_file(str(p) + suf)

    # ---- 1) 文件夹任务：先按子文件明细逐个删 ----
    is_folder = int(task.get("is_dir") or 0) == 1
    if is_folder and tid:
        try:
            children = db.list_parent_files(tid)
        except Exception:
            children = []
        for ch in children:
            cdir = ch.get("target_dir") or ""
            cname = ch.get("file_name") or ""
            if not cdir or not cname:
                continue
            base = Path(cdir) / cname
            if int(ch.get("is_dir") or 0) == 1:
                # 空目录条目：只尝试 rmdir
                try:
                    os.rmdir(str(base))
                    removed.append(str(base))
                except OSError:
                    pass
            else:
                if remove_partial:
                    _rm_file(base)
                    _rm_ctl(base)

    # ---- 2) 文件本体 + 控制文件 ----
    if remove_partial and tdir and fname and not is_folder:
        base = Path(tdir) / fname
        _rm_file(base)
        _rm_ctl(base)

    # ---- 3) 目录回收：递归删空目录（自下而上） ----
    try:
        created = json.loads(task.get("created_dirs") or "[]")
    except Exception:
        created = []
    if is_folder and tdir and tdir not in created:
        created = list(created) + [tdir]

    def _rmdir_tree(root_dir):
        """自下而上删空目录；非空（还有别的任务的文件）就停在那里"""
        try:
            rp = Path(root_dir)
            if not rp.is_dir():
                return
            # 先递归处理子目录
            for child in sorted([p for p in rp.iterdir() if p.is_dir()],
                                key=lambda x: -len(str(x))):
                _rmdir_tree(str(child))
            os.rmdir(str(rp))
            removed.append(str(rp))
        except OSError:
            pass
        except Exception:
            pass

    for d in sorted(set(created), key=lambda x: -len(x)):
        _rmdir_tree(d)
    return removed

def enqueue(drive, file_id, file_name, file_size=0, target_dir=None, kind="download") -> int:
    td = target_dir or download_root()
    return db.create_task(drive, file_id, file_name, file_size, td, kind=kind)








# ---------- 上传队列（P8） ----------
_upload_started = False
_upload_stop = threading.Event()
_upload_slots = 0
_upload_slots_lock = threading.Lock()


def _upload_slot_acquire() -> bool:
    """按当前 UPLOAD_CONCURRENT 动态抢上传并发位（改设置无需重启）。"""
    global _upload_slots
    with _upload_slots_lock:
        if _upload_slots >= UPLOAD_CONCURRENT:
            return False
        _upload_slots += 1
        return True


def _upload_slot_release():
    global _upload_slots
    with _upload_slots_lock:
        if _upload_slots > 0:
            _upload_slots -= 1


_remote_dir_cache = {}
_remote_dir_lock = threading.Lock()
_remote_dir_key_locks = {}


def _remote_key_lock(key):
    with _remote_dir_lock:
        lk = _remote_dir_key_locks.get(key)
        if lk is None:
            lk = _remote_dir_key_locks[key] = threading.Lock()
        return lk


def _ensure_remote_parent(drive, batch_id, target_root, parent_rel):
    """按需创建上传目标目录；同一父目录只创建一次，避免大目录阻塞建任务。

    网络请求只在「同一目录」的锁内执行：一个网盘慢/429 不会卡住其它网盘。
    """
    if not parent_rel:
        return str(target_root or "0")
    key = (drive, int(batch_id or 0), parent_rel)
    with _remote_dir_lock:
        if key in _remote_dir_cache:
            return _remote_dir_cache[key]
        if len(_remote_dir_cache) > 20000:
            _remote_dir_cache.clear()
            _remote_dir_key_locks.clear()
    with _remote_key_lock(key):
        with _remote_dir_lock:
            if key in _remote_dir_cache:
                return _remote_dir_cache[key]
        a = get_adapter(drive)
        a.ensure_auth()
        cur_fid = str(target_root or "0")
        cur_rel = ""
        for seg in parent_rel.split("/"):
            cur_rel = (cur_rel + "/" + seg) if cur_rel else seg
            ck = (drive, int(batch_id or 0), cur_rel)
            with _remote_dir_lock:
                cached = _remote_dir_cache.get(ck)
            if cached is not None:
                cur_fid = cached
                continue
            existed = None
            try:
                existed = a.exists(cur_fid, seg)
            except Exception:
                existed = None
            if existed and existed.get("is_dir"):
                fid = str(existed.get("id") or "")
            else:
                fid = str(a.mkdir(cur_fid, seg))
            with _remote_dir_lock:
                _remote_dir_cache[ck] = fid
            cur_fid = fid
        return cur_fid


def _upload_cancelled(uid) -> bool:
    """上传线程每个分片前检查：用户暂停/删除后尽快停止。"""
    try:
        cur = db.get_upload_file(uid)
        return (not cur) or cur.get("status") in ("paused", "deleted")
    except Exception:
        return False


def _upload_deleted(uid) -> bool:
    try:
        cur = db.get_upload_file(uid)
        return (not cur) or cur.get("status") == "deleted"
    except Exception:
        return False


def abort_upload_entry(batch_id, top=None):
    """删除上传条目前，先终止其未完成 multipart。"""
    try:
        rows = db.list_upload_files(batch_id)
    except Exception:
        rows = []
    for r in rows:
        rel = r.get("rel_path") or ""
        if top and not (rel == top or rel.startswith(top + "/")):
            continue
        raw = r.get("mp_state") or ""
        if not raw:
            continue
        try:
            st = json.loads(raw)
            a = get_adapter(r.get("drive") or "")
            fn = getattr(a, "abort_multipart_state", None)
            if fn:
                fn(st)
            db.update_upload_file(id=r["id"], mp_state=None)
        except Exception as e:
            print(f"[upload] 删除前清理分片失败 uid={r.get('id')}: {e}", flush=True)


def _throttle_upload(nbytes):
    """全局上传限速：多个上传线程共享同一个令牌桶，按当前 UPLOAD_LIMIT_MB。"""
    try:
        lim = float(UPLOAD_LIMIT_MB or 0)
        n = int(nbytes or 0)
        if lim > 0 and n > 0:
            _upload_limit_bucket.take(n / 1024.0 / 1024.0, lim)
    except Exception:
        pass


class _GlobalRateLimiter:
    """共享速率令牌桶（MB/s）"""

    def __init__(self):
        self._lk = threading.Lock()
        self._allow = 0.0
        self._last = 0.0

    def take(self, mb: float, limit_mbps: float):
        if limit_mbps <= 0 or mb <= 0:
            return
        with self._lk:
            now = time.monotonic()
            if self._last <= 0:
                self._last = now
                self._allow = limit_mbps
            self._allow = min(self._allow + (now - self._last) * limit_mbps, limit_mbps * 2)
            self._last = now
            need = mb
            if need <= self._allow:
                self._allow -= need
                return
            deficit = need - self._allow
            self._allow = 0.0
            self._last = now + deficit / limit_mbps
        time.sleep(deficit / limit_mbps)


_upload_limit_bucket = _GlobalRateLimiter()


def allowed_roots() -> list:
    """所有允许访问的根路径（已 resolve，去重）

    来源：
      1. 环境变量 NAS_ROOTS / config.json 的 nas_roots（开发/显式配置）
      2. nas_root（仅显式配置，代码不再写死默认值）
      3. TRIM_DATA_ACCESSIBLE_PATHS（飞牛注入的用户授权路径）
      4. 应用共享授权目录（目录授权弹窗）
    """
    raw = (os.environ.get("NAS_ROOTS") or "").strip()
    if not raw:
        try:
            raw = str(config.get("nas_roots") or "").strip()
        except Exception:
            raw = ""
    if not raw:
        raw = str(_nas_root() or "").strip()

    out = []
    seen = set()

    def _add(p: str):
        p = str(p or "").strip()
        if not p:
            return
        try:
            rp = str(Path(p).resolve())
        except Exception:
            return
        if not os.path.isdir(rp) or rp in seen:
            return
        seen.add(rp)
        out.append(rp)

    parts = [p.strip() for p in raw.replace(";", ":").split(":") if p.strip()]
    for p in parts:
        _add(p)

    # 飞牛注入的用户授权路径（冒号分隔）
    for p in (os.environ.get("TRIM_DATA_ACCESSIBLE_PATHS") or "").replace(";", ":").split(":"):
        _add(p)

    # 应用共享授权目录
    try:
        from . import auth_dirs
        for p in auth_dirs.get():
            _add(p)
    except Exception:
        pass
    return out


def path_allowed(p: str) -> bool:
    """路径是否落在任一允许的挂载点下（用 commonpath，避免 /vol2/10000 之类误判）"""
    try:
        rp = str(Path(p).resolve())
    except Exception:
        return False
    for root in allowed_roots():
        try:
            if os.path.commonpath([rp, root]) == root:
                return True
        except ValueError:
            continue
    return False


def _upload_task_target(t, top=None):
    base = str(t.get("rel_path") or "").strip("/")
    top = str(top or "").strip("/")
    return (base + "/" + top) if top else base


def pause_upload_task(task_id: int, top=None) -> dict:
    t = db.get_upload_task(task_id)
    if not t:
        return {"ok": False, "count": 0}
    target = _upload_task_target(t, top)
    n = db.set_upload_files_status(t["batch_id"], target, "paused",
                                   only_from=["running", "pending", "retrying"])
    db.sync_upload_tasks(t["batch_id"])
    _invalidate_upload_children()
    return {"ok": True, "count": n}


def resume_upload_task(task_id: int, top=None) -> dict:
    t = db.get_upload_task(task_id)
    if not t:
        return {"ok": False, "count": 0}
    target = _upload_task_target(t, top)
    n = db.resume_upload_files(t["batch_id"], target)
    db.sync_upload_tasks(t["batch_id"])
    _invalidate_upload_children()
    return {"ok": True, "count": n}


def retry_upload_task(task_id: int, top=None) -> dict:
    t = db.get_upload_task(task_id)
    if not t:
        return {"ok": False, "count": 0}
    target = _upload_task_target(t, top)
    # 已有同名活跃任务（如清空历史后重新添加了新批次）时不再单独复活旧任务，
    # 把失败文件合并回现有任务的原相对路径位置，避免出现两个同名任务。
    try:
        other = db.find_same_upload_task(t.get("drive"), t.get("rel_path"),
                                         t.get("batch_id"))
    except Exception:
        other = None
    if other:
        n = db.merge_failed_upload_files(t["batch_id"], target,
                                         other["batch_id"])
        if n:
            for _bid in (int(t["batch_id"]), int(other["batch_id"])):
                try:
                    db.rebuild_upload_dir_stats(_bid)
                except Exception:
                    pass
                try:
                    db.sync_upload_tasks(_bid)
                except Exception:
                    pass
            _invalidate_upload_children()
            return {"ok": True, "count": n, "merged": True,
                    "task_id": int(other["id"]),
                    "batch_id": int(other["batch_id"])}
    n = db.retry_upload_files(t["batch_id"], target)
    db.sync_upload_tasks(t["batch_id"])
    _invalidate_upload_children()
    return {"ok": True, "count": n}


def delete_upload_task(task_id: int, top=None) -> dict:
    t = db.get_upload_task(task_id)
    if not t:
        return {"ok": False, "count": 0}
    bid = t["batch_id"]
    target = _upload_task_target(t, top)
    db.set_upload_files_status(bid, target, "paused", only_from=["running", "pending", "retrying"])
    try:
        abort_upload_entry(bid, target)
    except Exception:
        pass
    n = db.delete_upload_files(bid, target)
    if not top:
        db.delete_upload_task(task_id)
    db.sync_upload_tasks(bid)
    _invalidate_upload_children()
    return {"ok": True, "count": n}


def cleanup_orphan_multiparts():
    """启动时清理上次进程崩溃留下的 OSS multipart 分片。"""
    try:
        rows = db.list_upload_files_with_mp_state()
    except Exception:
        rows = []
    for r in rows:
        try:
            st = json.loads(r.get("mp_state") or "{}")
            a = get_adapter(r.get("drive") or "")
            fn = getattr(a, "abort_multipart_state", None)
            if fn:
                fn(st)
            db.update_upload_file(id=r["id"], mp_state=None)
            print(f"[upload] 已清理残留分片 uid={r['id']}", flush=True)
        except Exception as e:
            print(f"[upload] 清理残留分片 uid={r.get('id')} 失败: {e}", flush=True)


def start_upload():
    """启动上传调度（按 upload_files.status='pending' 拉取）"""
    global _upload_started
    if _upload_started:
        return
    _upload_started = True
    _upload_stop.clear()
    try:
        _n = db.reset_hashing_on_start()
        if _n:
            print(f"[hash] 重启重置 {_n} 条 hashing 为待算", flush=True)
    except Exception as e:
        print(f"[hash] 重启重置 hashing 失败: {e}", flush=True)
    try:
        _n = db.reset_probe_pending_on_start()
        if _n:
            print(f"[probe] 重启清理 probe_pending {_n}", flush=True)
    except Exception:
        pass
    _ensure_probe_workers()
    threading.Thread(target=_hash_scheduler_loop, daemon=True,
                     name="hash-sched").start()
    threading.Thread(target=_upload_loop, daemon=True,
                     name="upload-sched").start()
    print("[upload] scheduler started", flush=True)


def _dir_parent_fid(row):
    pr = (row.get("parent_rel") or "").strip()
    target = str(row.get("remote_parent") or "0")
    if not pr:
        return target
    p = db.get_upload_dir_by_rel(row.get("batch_id"), pr)
    if p:
        if p.get("status") != "done":
            return None
        return str(p.get("remote_id") or "")
    # 父目录不是空目录任务，可能还没有创建；按需创建
    return _ensure_remote_parent(row.get("drive"), row.get("batch_id"),
                                 target, pr)


def _run_dir_upload(row, parent_fid):
    uid = row["id"]
    try:
        a = get_adapter(row.get("drive") or "")
        a.ensure_auth()
        name = os.path.basename((row.get("rel_path") or "").rstrip("/"))
        fid = ""
        if parent_fid:
            try:
                existed = a.exists(parent_fid, name)
                if existed and existed.get("is_dir"):
                    fid = str(existed.get("id") or "")
            except Exception:
                pass
        if not fid:
            fid = str(a.mkdir(parent_fid or "0", name))
        cur = db.get_upload_file(uid)
        if cur and cur.get("status") in ("paused", "deleted"):
            print(f"[upload] 目录 {uid} 完成前已被 {cur.get('status')}", flush=True)
            return
        db.update_upload_file(id=uid, status="done", progress=100.0,
                              remote_id=fid, error=None)
    except Exception as e:
        try:
            db.update_upload_file(id=uid, status="failed",
                                  error=f"{type(e).__name__}: {e}")
        except Exception:
            pass
        print(f"[upload] 目录 {uid} 创建失败: {e}", flush=True)
    finally:
        _upload_slot_release()


def _process_dir_tasks():
    """空目录任务：父目录完成后才创建子目录，每个目录独立更新状态。"""
    if not _upload_slot_acquire():
        return
    spawned = False
    try:
        for row in db.list_pending_dirs(limit=100):
            pf = _dir_parent_fid(row)
            if pf is None:
                continue
            if not db.mark_upload_running(row["id"]):
                continue
            threading.Thread(target=_run_dir_upload, args=(row, pf),
                             daemon=True, name=f"mkdir-{row['id']}").start()
            spawned = True
            break
    finally:
        if not spawned:
            _upload_slot_release()


def _upload_loop():
    """上传调度：只负责上传池；哈希由 _hash_scheduler_loop 伪并行调度。"""
    while not _upload_stop.is_set():
        try:
            # ── 先回收因进程异常而卡在 hashing 的条目 ──
            try:
                stuck = db.reset_stale_hashing(minutes=15)
                if stuck:
                    print(f"[hash] 回收卡死条目 {stuck}", flush=True)
            except Exception:
                traceback.print_exc()

            # ── 空目录任务：mkdir 也是上传任务，走运行中/完成/失败状态 ──
            try:
                _process_dir_tasks()
            except Exception:
                traceback.print_exc()

            # ── 上传池：只领哈希已完成的条目 ──
            rows2 = db.claim_hashed_uploads(limit=20)
            for row in rows2:
                # 非阻塞抢并发位：抢不到就留到下一轮，避免线程堆积
                if not _upload_slot_acquire():
                    break
                # 抢到位置后才置 running（CAS，防重复）
                if not db.mark_upload_running(row['id']):
                    _upload_slot_release()
                    continue
                row['status'] = 'running'

                def run_up(r=row):
                    try:
                        _run_upload(r)
                    finally:
                        _upload_slot_release()
                threading.Thread(target=run_up, daemon=True,
                                 name=f"upload-{row['id']}").start()
        except Exception:
            traceback.print_exc()
        _upload_stop.wait(1.5)


_hash_resume = {}
_hash_resume_lock = threading.Lock()
_HASH_RESUME_MAX = 64


def _hash_resume_take(uid, size, mtime_ns):
    with _hash_resume_lock:
        st = _hash_resume.pop(int(uid), None)
    if not st:
        return None
    if (int(st.get("size") or -1) != int(size)
            or int(st.get("mtime_ns") or -1) != int(mtime_ns)):
        return None
    return st


def _hash_resume_save(uid, md5, sha1, done, size, mtime_ns):
    with _hash_resume_lock:
        _hash_resume[int(uid)] = {
            "md5": md5, "sha1": sha1, "done": int(done),
            "size": int(size), "mtime_ns": int(mtime_ns), "ts": time.time(),
        }
        if len(_hash_resume) > _HASH_RESUME_MAX:
            old = sorted(_hash_resume,
                         key=lambda k: _hash_resume[k].get("ts") or 0)
            for k in old[:len(_hash_resume) - _HASH_RESUME_MAX]:
                _hash_resume.pop(k, None)


def _hash_resume_drop(uid):
    with _hash_resume_lock:
        _hash_resume.pop(int(uid), None)


_probe_queue = queue.Queue()
_probe_started = False
_probe_lock = threading.Lock()


def _probe_worker_loop():
    while not _upload_stop.is_set():
        try:
            job = _probe_queue.get(timeout=0.5)
        except queue.Empty:
            continue
        except Exception:
            continue
        try:
            _probe_one(job)
        except Exception:
            traceback.print_exc()
            try:
                db.update_upload_file(id=int(job.get("uid") or 0), probe_pending=0)
            except Exception:
                pass


def _ensure_probe_workers():
    global _probe_started
    with _probe_lock:
        if _probe_started:
            return
        _probe_started = True
    for i in range(2):
        threading.Thread(target=_probe_worker_loop, daemon=True,
                         name=f"instant-probe-{i}").start()


def _enqueue_probe(job):
    _ensure_probe_workers()
    _probe_queue.put(job)


def _probe_one(job):
    uid = int(job.get("uid") or 0)
    cur = db.get_upload_file(uid)
    if not cur or cur.get("status") in ("paused", "deleted", "done", "failed"):
        _upload_stage_set(uid, None)
        db.update_upload_file(id=uid, probe_pending=0)
        return
    drive = job.get("drive") or ""
    batch_id = int(job.get("batch_id") or 0)
    target = str(job.get("target") or "0")
    parent_rel = (job.get("parent_rel") or "").strip()
    _rp = cur.get("rel_path") or ""
    _top = _rp.split("/", 1)[0] if "/" in _rp else _rp

    def _on_hit():
        # 秒传命中已确认、等待远端返回 fileId 期间显示“秒传中”
        _upload_stage_set(uid, "instant", cur.get("batch_id") or batch_id,
                          _rp, _top)

    try:
        a = get_adapter(drive)
        a.ensure_auth()
        parent_fid = target
        if parent_rel:
            parent_fid = _ensure_remote_parent(
                drive, batch_id, target, parent_rel)
        try:
            from .adapters.base import DriveAdapter
            _name = os.path.basename(job.get("local_path") or "") or (cur.get("file_name") or "")
            _size = int(cur.get("file_size") or 0)
            _md5 = str(job.get("md5") or cur.get("hash_md5") or "")
            _sha1 = str(job.get("sha1") or cur.get("hash_sha1") or "")
            if type(a).probe_instant_by_hash is not DriveAdapter.probe_instant_by_hash:
                fid = a.probe_instant_by_hash(
                    parent_fid, _name, _size, _md5, _sha1, on_hit=_on_hit)
            else:
                fid = a.probe_instant(
                    job.get("local_path") or "", parent_fid, _md5, _sha1)
        except Exception:
            fid = None
    except Exception:
        fid = None
    cur = db.get_upload_file(uid)
    if not cur or cur.get("status") in ("paused", "deleted", "done", "failed"):
        _upload_stage_set(uid, None)
        db.update_upload_file(id=uid, probe_pending=0)
        return
    if fid:
        db.update_upload_file(
            id=uid, status="done", progress=100.0, remote_id=str(fid),
            finished_at=time.time(), hash_progress=0.0, hash_speed=0.0,
            probe_pending=0, error=None)
        _upload_stage_set(uid, None)
        print(f"[probe] {uid} 秒传命中 -> {fid}", flush=True)
    else:
        _upload_stage_set(uid, None)
        db.update_upload_file(id=uid, probe_pending=0)
        print(f"[probe] {uid} 未命中，进入上传队列", flush=True)


_hash_sessions = {}
_hash_order = []
_hash_sched_lock = threading.Lock()


def _hash_session_close(s):
    fh = s.get("fh")
    if fh:
        try:
            fh.close()
        except Exception:
            pass
        s["fh"] = None


def _hash_session_pop(uid):
    with _hash_sched_lock:
        _hash_sessions.pop(int(uid), None)
        try:
            _hash_order.remove(int(uid))
        except ValueError:
            pass


def _hash_session_new(row):
    import hashlib
    uid = int(row["id"])
    p = Path(row["local_path"])
    if not p.is_file():
        raise FileNotFoundError(f"文件不存在: {row['local_path']}")
    stt = p.stat()
    size = int(stt.st_size)
    mtime_ns = int(stt.st_mtime_ns)
    rs = _hash_resume_take(uid, size, mtime_ns)
    if rs:
        md5 = rs["md5"]
        sha1 = rs["sha1"]
        done = int(rs["done"])
    else:
        md5 = hashlib.md5()
        sha1 = hashlib.sha1()
        done = 0
    if done < 0 or done > size:
        done = 0
        md5 = hashlib.md5()
        sha1 = hashlib.sha1()
    pct0 = round(100.0 * done / size, 2) if size > 0 else 0.0
    db.update_upload_file(id=uid, progress=0.0, hash_progress=pct0,
                          hash_speed=0.0)
    fh = open(p, "rb")
    if done:
        fh.seek(done)
    return {
        "uid": uid, "row": row, "path": str(p), "size": size,
        "mtime_ns": mtime_ns, "done": done, "md5": md5, "sha1": sha1,
        "fh": fh, "prev_turn_start": None,
    }


def _hash_session_pause(s):
    uid = int(s["uid"])
    try:
        _hash_resume_save(uid, s["md5"], s["sha1"], s["done"],
                          s["size"], s["mtime_ns"])
    except Exception:
        pass
    _hash_session_close(s)
    _hash_session_pop(uid)
    try:
        db.update_upload_file(id=uid, hash_status="paused",
                              progress=0.0, hash_speed=0.0)
    except Exception:
        pass
    print(f"[hash] {uid} 已暂停，保存断点 {s['done']}/{s['size']}", flush=True)


def _hash_session_drop(s):
    uid = int(s["uid"])
    _hash_session_close(s)
    _hash_session_pop(uid)
    _hash_resume_drop(uid)


def _hash_session_finalize(s):
    uid = int(s["uid"])
    try:
        md5hex = s["md5"].hexdigest()
        sha1hex = s["sha1"].hexdigest()
        size = s["size"]
        instant = int((s.get("row") or {}).get("instant") or 1)
        db.update_upload_file(id=uid, hash_status="hashed",
                              hash_md5=md5hex, hash_sha1=sha1hex,
                              hash_error=None, hash_progress=0.0,
                              hash_speed=0.0, progress=0.0,
                              probe_pending=1 if instant else 0)
        if instant:
            row = s.get("row") or {}
            _enqueue_probe({
                "uid": uid, "drive": row.get("drive"),
                "batch_id": row.get("batch_id"),
                "local_path": row.get("local_path"),
                "parent_rel": row.get("parent_rel"),
                "target": row.get("remote_parent") or "0",
                "md5": md5hex, "sha1": sha1hex,
            })
        print(f"[hash] {uid} 完成 md5={md5hex[:12]} size={size}", flush=True)
    finally:
        _hash_session_close(s)
        _hash_session_pop(uid)
        _hash_resume_drop(uid)


def _hash_session_turn(s):
    uid = int(s["uid"])
    try:
        cur = db.get_upload_file(uid)
    except Exception:
        cur = None
    if not cur or cur.get("status") in ("deleted", "done", "failed"):
        _hash_session_drop(s)
        return
    if cur.get("status") == "paused":
        _hash_session_pause(s)
        return
    if _upload_stop.is_set():
        return
    fh = s.get("fh")
    if fh is None:
        try:
            fh = open(s["path"], "rb")
            if s["done"]:
                fh.seek(s["done"])
            s["fh"] = fh
        except Exception as e:
            _hash_session_drop(s)
            try:
                db.update_upload_file(id=uid, status="failed",
                                      hash_status="failed",
                                      error=f"hash: {type(e).__name__}: {e}")
            except Exception:
                pass
            return
    _CH = HASH_SLICE_MB * 1024 * 1024
    # 一次完整轮转周期的平均速度：本次轮到的时刻 - 上次轮到的时刻
    turn_start = time.time()
    if _upload_stop.is_set():
        return
    try:
        buf = fh.read(_CH)
    except Exception as e:
        _hash_session_drop(s)
        try:
            db.update_upload_file(id=uid, status="failed", hash_status="failed",
                                  error=f"hash: {type(e).__name__}: {e}")
        except Exception:
            pass
        return
    if not buf:
        _hash_session_finalize(s)
        return
    s["md5"].update(buf)
    s["sha1"].update(buf)
    s["done"] += len(buf)
    size = s["size"]
    pct = round(100.0 * s["done"] / size, 2) if size > 0 else 100.0
    prev = s.get("prev_turn_start")
    if prev is not None:
        elapsed = turn_start - float(prev)
        if elapsed > 0.001:
            try:
                db.update_upload_file(id=uid, hash_progress=pct,
                                      hash_speed=len(buf) / elapsed)
            except Exception:
                pass
    s["prev_turn_start"] = turn_start
    if s["done"] >= size:
        _hash_session_finalize(s)


def _hash_scheduler_refill():
    target = max(1, int(UPLOAD_CONCURRENT))
    with _hash_sched_lock:
        active = len(_hash_sessions)
    while active < target:
        try:
            rows = db.claim_pending_hashes(limit=1)
        except Exception:
            break
        if not rows:
            break
        row = rows[0]
        uid = int(row["id"])
        try:
            s = _hash_session_new(row)
        except Exception as e:
            try:
                db.update_upload_file(id=uid, status="failed",
                                      hash_status="failed",
                                      error=f"hash: {type(e).__name__}: {e}")
            except Exception:
                pass
            continue
        with _hash_sched_lock:
            if uid in _hash_sessions:
                _hash_session_close(s)
                continue
            _hash_sessions[uid] = s
            _hash_order.append(uid)
            active += 1


def _hash_scheduler_loop():
    _set_hash_thread_low_priority()
    print("[hash] cooperative scheduler started", flush=True)
    while not _upload_stop.is_set():
        try:
            _hash_scheduler_refill()
            with _hash_sched_lock:
                uids = list(_hash_order)
            if not uids:
                _upload_stop.wait(0.3)
                continue
            did = 0
            for uid in uids:
                if _upload_stop.is_set():
                    break
                with _hash_sched_lock:
                    s = _hash_sessions.get(int(uid))
                if not s:
                    continue
                _hash_session_turn(s)
                did += 1
            if did == 0:
                _upload_stop.wait(0.1)
        except Exception:
            traceback.print_exc()
            _upload_stop.wait(0.5)


def _run_upload(row):
    """执行一条上传：适配器 upload() + 进度回写"""
    uid = row["id"]
    _active_added = False
    try:
        # 状态已在 claim_hashed_uploads 里置为 running
        # 进度归零：前端绿色从 0 开始覆盖天空灰
        db.update_upload_file(id=uid, progress=0.0)
        a = get_adapter(row["drive"])
        a.ensure_auth()
        try:
            need = int(row.get("file_size") or 0)
            free = _drive_free_bytes(row.get("drive"), a)
            if need > 0 and free is not None and free < need + SPACE_RESERVE_MB * 1024 * 1024:
                _msg = (f"网盘空间不足：文件需要 {need/1024/1024/1024:.2f}GB，"
                        f"剩余 {free/1024/1024/1024:.2f}GB；已暂停该网盘上传")
                db.pause_all_uploads(_msg, drive=row.get("drive"))
                try:
                    db.sync_upload_tasks()
                except Exception:
                    pass
                _log.warning("[space] upload drive=%s 空间不足，已暂停该盘上传",
                             row.get("drive"))
                return
        except Exception:
            pass

        _upload_active_add(1)
        _active_added = True
        _upload_rate_start(
            uid, row.get("batch_id"),
            (row.get("rel_path") or "").split("/")[0],
            row.get("drive"))

        _run_prog = [0.0]
        _top_name = (row.get("rel_path") or "").split("/")[0]

        def on_stage(stage):
            if stage == "hit":
                _upload_stage_set(uid, "instant", row.get("batch_id"),
                                  row.get("rel_path") or "", _top_name)
            elif stage == "miss":
                _upload_stage_set(uid, None)

        def on_progress(p):
            # 同一次上传运行内进度只增不减，避免回调/快照乱序把进度条拉回去
            try:
                v = float(p)
            except Exception:
                return
            if v > 100.0:
                v = 100.0
            if v <= _run_prog[0]:
                return
            _run_prog[0] = v
            db.update_upload_file(id=uid, progress=v)

        def on_part(nbytes, seconds):
            _upload_rate_set(uid, nbytes, seconds)

        def on_multipart(st):
            try:
                db.update_upload_file(
                    id=uid,
                    mp_state=(json.dumps(st, ensure_ascii=False) if st else None))
            except Exception:
                pass

        parent_rel = row.get("parent_rel")
        parent_fid = row.get("remote_parent") or row.get("target_id") or "0"
        if parent_rel is not None:
            parent_fid = _ensure_remote_parent(
                row.get("drive"), row.get("batch_id"),
                row.get("remote_parent") or row.get("target_id") or "0",
                parent_rel)
        resume_state = None
        try:
            raw = row.get("mp_state") or ""
            if raw:
                resume_state = json.loads(raw)
        except Exception:
            resume_state = None
        _resume_fn = getattr(a, "resume_upload", None)
        # mp_state["type"] 存的是网盘类型（quark/pan123），row["drive"] 是账号 id，
        # 多账号（quark_2 等）直接比较会永远不相等，导致续传永不生效。
        _drive_type = getattr(a, "key", "") or config.resolve_type(row.get("drive") or "")
        if resume_state and resume_state.get("type") != _drive_type:
            try:
                _abort = getattr(a, "abort_multipart_state", None)
                if _abort:
                    _abort(resume_state)
            except Exception:
                pass
            try:
                db.update_upload_file(id=uid, mp_state=None)
            except Exception:
                pass
            resume_state = None
        if (resume_state and resume_state.get("type") == _drive_type
                and callable(_resume_fn)):
            try:
                remote_id = _resume_fn(
                    resume_state, row["local_path"],
                    on_progress=on_progress,
                    before_bytes=_throttle_upload,
                    should_cancel=lambda: _upload_cancelled(uid),
                    should_abort=lambda: _upload_deleted(uid),
                    on_multipart=on_multipart, on_part=on_part)
            except Exception as _re:
                from .adapters.base import ResumeInvalid
                if not isinstance(_re, ResumeInvalid):
                    raise
                # 续传状态失效（源文件变化/会话过期）→ 清状态后从头上传
                db.update_upload_file(id=uid, mp_state=None)
                resume_state = None
                remote_id = None
        if resume_state is None or remote_id is None:
            remote_id = a.upload(row["local_path"], parent_fid,
                                 on_progress=on_progress,
                                 pre_md5=row.get("hash_md5") or "",
                                 pre_sha1=row.get("hash_sha1") or "",
                                 before_bytes=_throttle_upload,
                                 allow_instant=True,
                                 should_cancel=lambda: _upload_cancelled(uid),
                                 should_abort=lambda: _upload_deleted(uid),
                                 on_multipart=on_multipart, on_part=on_part,
                                 on_stage=on_stage)
        cur = db.get_upload_file(uid)
        if cur and cur.get("status") in ("paused", "deleted"):
            print(f"[upload] {uid} 完成前已被 {cur.get('status')}", flush=True)
            return
        db.update_upload_file(id=uid, status="done", progress=100.0,
                              remote_id=str(remote_id or ""), mp_state=None)
    except Exception as e:
        cur = db.get_upload_file(uid)
        if not cur:
            return
        if cur.get("status") in ("paused", "deleted"):
            print(f"[upload] {uid} 已中断（{cur.get('status')}）", flush=True)
            return
        db.update_upload_file(id=uid, status="failed", error=f"{type(e).__name__}: {e}")
        print(f"[upload] {uid} 失败: {e}", flush=True)
    finally:
        _upload_stage_set(uid, None)
        if _active_added:
            _upload_active_add(-1)
        _upload_rate_done(uid)


# ---------- 批量控制（全部开始 / 全部暂停） ----------
def _kind_rows(kind=None, statuses=None, limit=1000000):
    rows = db.list_tasks(status=None, limit=limit)
    out = []
    for r in rows:
        if kind and (r.get("kind") or "download") != kind:
            continue
        if statuses and r.get("status") not in statuses:
            continue
        out.append(r)
    return out


def start_all(kind="download") -> dict:
    """全部开始：pending / paused / failed → pending，严格按展开树顺序排队。"""
    if kind == "cross":
        from . import cross_tasks
        return {"ok": True, "count": int(cross_tasks.resume_all() or 0)}
    if kind == "upload":
        try:
            with _upload_quota_lock:
                _upload_quota_cache.clear()
        except Exception:
            pass
        n = db.start_all_uploads()
        _invalidate_upload_children()
        _log.warning("[batch] start_all upload -> %s", n)
        return {"ok": True, "count": n, "relinked": 0}
    # 先把 aria2 里还挂着的旧任务清掉（含 running 态与 paused 态），
    # 全部改走重新签发链接——暂停久了旧直链必然过期，unpause 只会 412。
    # 不能只用 list_tasks(limit=300)：paused 任务超过 300 时剩余旧条目仍留在
    # aria2，DB 的 gid 却被清空，对账阶段会把它们误判成运行中。
    # 夸克分块下载线程也要先停掉，否则会和新调度的线程同时写同一个文件。
    try:
        quark_dl.stop_all()
    except Exception:
        pass
    stale = []
    try:
        c = db.get_conn()
        sql = ("SELECT id, status, gid FROM download_tasks "
               "WHERE status IN ('running','paused') "
               "AND COALESCE(origin,'')<>'transfer' "
               "AND gid IS NOT NULL AND gid<>''")
        args = []
        if kind:
            sql += " AND kind=?"
            args.append(kind)
        stale = [dict(r) for r in c.execute(sql, args).fetchall()]
    except Exception as e:
        _log.warning("[batch] 读取旧 aria2 任务失败，回退分页读取: %s", e)
        for st in ("running", "paused"):
            for r in db.list_tasks(status=st, limit=300):
                if kind and (r.get("kind") or "download") != kind:
                    continue
                if r.get("gid"):
                    stale.append(r)

    stale_gids = [r.get("gid") for r in stale if r.get("gid")]
    if stale_gids:
        aria2.pause_many(stale_gids)   # 批量 pause 写回 .aria2 续传点
        time.sleep(0.6)
        aria2.remove_many(stale_gids)
    # 旧 gid 全部作废，旧的平滑速度样本也必须丢掉，
    # 否则重新入队后的头几秒会沿用旧速度/把完整性校验算成下载速度。
    _live_speed_clear()

    _slow_watch.clear()
    n = db.batch_update(kind, ["pending", "paused", "failed"],
                        exclude_origin="transfer",
                        status="pending", retry_count=0, speed=0,
                        error="", gid=None, link_retry=0, pause_reason=None,
                        queue_boost=0, queue_deferred=0, slow_resign_count=0, slow_defer_count=0, slow_defer_at=0)
    # running 态虽然不在上面那批量里，也要重置成 pending 重新入队
    for r in stale:
        if (r.get("status") or "") == "running":
            db.update_task(r["id"], status="pending", gid=None, speed=0,
                           error="", link_retry=0, pause_reason=None,
                           queue_boost=0, queue_deferred=0,
                           slow_resign_count=0, slow_defer_count=0, slow_defer_at=0)
            n += 1

    try:
        _backfill_all_folder_status()
    except Exception:
        pass
    _log.warning("[batch] start_all kind=%s -> %s (清掉旧 aria2 任务 %s 个)",
                 kind, n, len(stale))
    return {"ok": True, "count": n, "relinked": len(stale)}


def pause_all(kind="download", reason="user", error=None) -> dict:
    """全部暂停：上传暂停上传表；下载暂停 aria2 + 下载表。"""
    if kind == "cross":
        from . import cross_tasks
        return {"ok": True, "count": int(cross_tasks.pause_all() or 0)}
    if kind == "upload":
        n = db.pause_all_uploads(error=error)
        _invalidate_upload_children()
        _log.warning("[batch] pause_all upload reason=%s -> %s", reason, n)
        return {"ok": True, "count": n}
    live = ["running", "queueing", "retrying"]
    # 夸克分块下载线程先停掉，再把数据库标成暂停
    try:
        quark_dl.stop_all()
    except Exception:
        pass
    # 只暂停「下载页可见」的任务：origin='transfer' 的转存/电影内部下载是隐藏的，
    # 全局 pause_all 会把它们一起停掉，转存 watch 永远等不到完成。
    paths, gids = set(), []
    try:
        ph = ",".join("?" * len(live + ["pending", "paused"]))
        sql = ("SELECT id,target_dir,file_name,gid FROM download_tasks "
               "WHERE kind=? AND status IN (" + ph + ") "
               "AND COALESCE(origin,'')<>'transfer'")
        args = [kind] + live + ["pending", "paused"]
        for r in db.get_conn().execute(sql, args).fetchall():
            if r["target_dir"] and r["file_name"]:
                paths.add(str(Path(r["target_dir"]) / r["file_name"]))
            if r["gid"]:
                gids.append(r["gid"])
    except Exception as e:
        _log.warning("[batch] pause_all 读取任务失败，回退全局暂停: %s", e)
        try:
            aria2.pause_all()
        except Exception:
            pass
        _live_speed_clear_all = True
    else:
        _live_speed_clear_all = False
    if paths:
        try:
            _aria2_pause_paths(paths)
        except Exception:
            pass
    if gids:
        try:
            aria2.pause_many(gids)
        except Exception:
            pass
    if _live_speed_clear_all:
        _live_speed_clear()
    else:
        _live_speed_clear(paths)
    # 已 paused 的也要改成 user，避免并发暂停的又被自动恢复
    _slow_watch.clear()
    fields = dict(status="paused", speed=0, pause_reason=reason,
                  queue_boost=0, queue_deferred=0, slow_resign_count=0, slow_defer_count=0, slow_defer_at=0)
    if error is not None:
        fields["error"] = str(error)
    n = db.batch_update(kind, live + ["pending", "paused"],
                        exclude_origin="transfer", **fields)
    try:
        _backfill_all_folder_status()
    except Exception:
        pass
    print(f"[batch] pause_all kind={kind} -> {n}", flush=True)
    return {"ok": True, "count": n}


def _folder_files(root_id: int, rel: str = "") -> list:
    """顶层文件夹任务下，某个子文件夹（rel 前缀）包含的文件明细行。"""
    parent = db.get_task(root_id) or {}
    pname = (parent.get("file_name") or "").strip("/")
    rel = (rel or "").strip("/")
    out = []
    try:
        files = db.list_parent_files(root_id)
    except Exception:
        files = []
    for f in files:
        rp = (f.get("rel_path") or f.get("file_name") or "").replace("\\", "/").strip("/")
        if pname and (rp == pname or rp.startswith(pname + "/")):
            r = rp[len(pname):].lstrip("/")
        else:
            r = rp
        if rel and not (r == rel or r.startswith(rel + "/")):
            continue
        out.append(f)
    return out


def _folder_task_ids(root_id: int, rel: str = "") -> list:
    return [int(f["task_id"]) for f in _folder_files(root_id, rel) if f.get("task_id")]


def _folder_paths(files: list) -> set:
    out = set()
    for f in files:
        tdir = f.get("target_dir") or ""
        fname = f.get("file_name") or ""
        if tdir and fname:
            out.add(str(Path(tdir) / fname))
    return out


def _aria2_gids_by_paths(paths: set, limit: int = 5000) -> list:
    """收集 aria2 里路径命中的条目 gid（含数据库未登记的重复孤儿）。"""
    gids = []
    if not paths:
        return gids
    try:
        entries = (aria2.list_active() or []) + (aria2.list_waiting(0, limit) or [])
    except Exception:
        entries = []
    for en in entries:
        if (aria2.path_of(en) or "") not in paths:
            continue
        gid = en.get("gid")
        if gid and gid not in gids:
            gids.append(gid)
    return gids


def _aria2_pause_paths(paths: set) -> list:
    """暂停 aria2 里路径命中的条目（含孤儿），返回 gid 列表。走批量 RPC。"""
    gids = _aria2_gids_by_paths(paths, 2000)
    if gids:
        aria2.pause_many(gids)
    return gids


def _remove_aria2_by_paths(paths: set) -> int:
    """暂停并移除 aria2 里路径命中的条目（含孤儿）。走批量 RPC。"""
    gids = _aria2_gids_by_paths(paths, 5000)
    if not gids:
        return 0
    aria2.pause_many(gids)
    time.sleep(0.6)
    aria2.remove_many(gids)
    return len(gids)


def folder_pause(root_id: int, rel: str = "") -> dict:
    """暂停某个文件夹子树下的全部下载任务（保留进度与控制文件）。"""
    files = _folder_files(root_id, rel)
    all_ids = [int(f["task_id"]) for f in files if f.get("task_id")]
    if not all_ids and not files:
        return {"ok": True, "count": 0}
    # done / failed / skipped 的任务不能被改成 paused，否则已完成的会从「已完成」
    # 页消失、失败项会从「失败」页消失，恢复时还会被重新入队。
    ids = []
    for tid in all_ids:
        t = db.get_task(tid) or {}
        if (t.get("status") or "") not in ("done", "failed", "skipped", "cancelled"):
            ids.append(tid)
    gids = []
    qdl_ids = []
    for tid in ids:
        t = db.get_task(tid) or {}
        gid = t.get("gid")
        # 夸克分块任务不在 aria2 里，gid 是 qdl:<id>：必须停线程，不能交给 aria2
        if str(gid or "").startswith("qdl:"):
            qdl_ids.append(tid)
            continue
        if gid and gid not in gids:
            gids.append(gid)
    for tid in qdl_ids:
        try:
            quark_dl.stop(tid)
        except Exception:
            pass
    # 兜底：路径命中的重复/孤儿 aria2 条目也一起暂停
    paths = _folder_paths(files)
    for g in _aria2_gids_by_paths(paths, 2000):
        if g not in gids:
            gids.append(g)
    if gids:
        aria2.pause_many(gids)
    _live_speed_clear(paths)
    for tid in ids:
        reset_slow_state(tid)
    n = db.update_tasks(ids, status="paused", speed=0, pause_reason="user",
                        queue_boost=0, queue_deferred=0,
                        slow_resign_count=0, slow_defer_count=0, slow_defer_at=0) if ids else 0
    try:
        _rebuild_folder_status(root_id)
    except Exception:
        pass
    _log.warning("[folder] pause root=%s rel=%s -> %s", root_id, rel, n)
    return {"ok": True, "count": n}


def folder_resume(root_id: int, rel: str = "") -> dict:
    """开始某个文件夹子树下的全部未完成任务（按树顺序重新入队，断点续传）。"""
    files = _folder_files(root_id, rel)
    ids = [int(f["task_id"]) for f in files if f.get("task_id")]
    if not ids:
        return {"ok": True, "count": 0}
    paths = _folder_paths(files)
    rows = {}
    for tid in ids:
        t = db.get_task(tid)
        if t:
            rows[tid] = t
    gids = []
    qdl_ids = []
    for t in rows.values():
        gid = t.get("gid")
        if not gid or (t.get("status") or "") == "done":
            continue
        if str(gid).startswith("qdl:"):
            qdl_ids.append(int(t["id"]))
            continue
        gids.append(gid)
    for tid in qdl_ids:
        try:
            quark_dl.stop(tid)
        except Exception:
            pass
    # 兜底：路径命中的重复/孤儿条目也一并暂停/移除
    for g in _aria2_gids_by_paths(paths, 2000):
        if g not in gids:
            gids.append(g)
    if gids:
        aria2.pause_many(gids)      # 先写回 .aria2 续传点
        time.sleep(0.6)
        aria2.remove_many(gids)
    todo = [tid for tid, t in rows.items() if (t.get("status") or "") != "done"]
    for tid in todo:
        reset_slow_state(tid)
    n = db.update_tasks(todo, status="pending", gid=None, error=None,
                        speed=0, link_retry=0, pause_reason=None,
                        queue_boost=0, queue_deferred=0,
                        slow_resign_count=0, slow_defer_count=0, slow_defer_at=0)
    _live_speed_clear(paths)
    try:
        _rebuild_folder_status(root_id)
    except Exception:
        pass
    _log.warning("[folder] resume root=%s rel=%s -> %s (relinked %s)",
                 root_id, rel, n, len(gids))
    return {"ok": True, "count": n, "relinked": len(gids)}


def folder_delete(root_id: int, rel: str = "", remove_files: bool = True) -> dict:
    """删除某个文件夹子树下的全部任务；remove_files=True 时连同落盘文件/目录。"""
    files = _folder_files(root_id, rel)
    ids = [int(f["task_id"]) for f in files if f.get("task_id")]
    if not files and not ids:
        return {"ok": True, "count": 0, "files": 0}
    paths = _folder_paths(files)

    # 1) 停止 aria2（含数据库未登记的重复/孤儿条目）
    gids = []
    for tid in ids:
        t = db.get_task(tid) or {}
        g = t.get("gid")
        if g and g not in gids:
            gids.append(g)
    for g in gids:
        try:
            aria2.pause(g)
        except Exception:
            pass
    for g in _aria2_pause_paths(paths):
        if g not in gids:
            gids.append(g)
    if gids:
        time.sleep(0.6)
    for g in gids:
        try:
            aria2.remove(g, force=True)
        except Exception:
            pass
    _live_speed_clear(paths)

    parent = db.get_task(root_id) or {}
    base = Path(parent.get("target_dir") or "")

    # 2) 删除落盘文件（可选）
    if remove_files:
        if not rel:
            # 整个顶层任务：统一删子文件并回收它建过的目录
            try:
                cleanup_task_files(parent, remove_partial=True)
            except Exception:
                pass
        else:
            for tid in ids:
                t = db.get_task(tid)
                if t:
                    try:
                        cleanup_task_files(t, remove_partial=True)
                    except Exception:
                        pass
            # 回收子树下所有空目录（自下而上），再向上回收
            sub = base / rel
            if sub.is_dir():
                for dirpath, _dn, _fn in os.walk(str(sub), topdown=False):
                    try:
                        if not os.listdir(dirpath):
                            os.rmdir(dirpath)
                    except Exception:
                        pass
                cur = sub.parent
                while cur != base and base in cur.parents:
                    try:
                        if cur.is_dir() and not any(cur.iterdir()):
                            cur.rmdir()
                        else:
                            break
                    except Exception:
                        break
                    cur = cur.parent

    # 3) 删除数据库记录
    file_ids = [f["id"] for f in files if f.get("id") is not None]
    n_tasks = db.delete_tasks(ids)
    n_files = db.delete_download_files(file_ids)

    # 4) 顶层任务：删除自身记录
    if not rel:
        try:
            db.delete_task(root_id)
        except Exception:
            pass
        try:
            c = db.get_conn()
            c.execute("DELETE FROM folder_status WHERE task_id=?", (root_id,))
            c.commit()
        except Exception:
            pass
    else:
        try:
            _rebuild_folder_status(root_id)
        except Exception:
            pass

    _log.warning("[folder] delete root=%s rel=%s remove_files=%s -> tasks=%s files=%s",
                 root_id, rel, remove_files, n_tasks, n_files)
    return {"ok": True, "count": n_tasks, "files": n_files,
            "removed_files": bool(remove_files)}


def _rmdir_empty_tree(root_dir: str):
    """自下而上删空目录（非空就保留）。"""
    try:
        rp = Path(root_dir)
        if not rp.is_dir():
            return
        for dirpath, _dn, _fn in os.walk(str(rp), topdown=False):
            try:
                if not os.listdir(dirpath):
                    os.rmdir(dirpath)
            except Exception:
                pass
    except Exception:
        pass


def retry_task(task_id: int) -> dict:
    """单文件任务重试：删半成品 + .aria2，再按原队列位置重新入队。"""
    t = db.get_task(task_id)
    if not t:
        return {"ok": False, "count": 0}
    full = ""
    if t.get("target_dir") and t.get("file_name"):
        full = str(Path(t["target_dir"]) / t["file_name"])
    if full:
        _remove_aria2_by_paths({full})
        _live_speed_clear({full})
    try:
        cleanup_task_files(t, remove_partial=True)
    except Exception:
        pass
    reset_slow_state(task_id)
    db.update_task(task_id, status="pending", gid=None, error="",
                   retry_count=0, link_retry=0, pause_reason=None,
                   progress=0.0, downloaded=0, speed=0,
                   queue_boost=0, queue_deferred=0, slow_resign_count=0, slow_defer_count=0, slow_defer_at=0)
    _note_task_status(t, "pending", 0.0)
    _log.warning("[retry] task=%s 已清残片并重新入队", task_id)
    return {"ok": True, "count": 1}


def folder_retry(root_id: int, rel: str = "") -> dict:
    """文件夹子树内的失败任务全部重试（清残片后重新入队，位置不变）。"""
    files = _folder_files(root_id, rel)
    failed = []
    for f in files:
        tid = f.get("task_id")
        if not tid:
            continue
        t = db.get_task(int(tid))
        if not t or (t.get("status") or "") != "failed":
            continue
        failed.append(t)
    # 只清理 failed 任务自己的 aria2 条目与残片；同目录正在下载/排队的任务不能动，
    # 否则会把它们的 .aria2 续传点移除，下一轮监控会当缺口重新下载。
    paths = set()
    for t in failed:
        if t.get("target_dir") and t.get("file_name"):
            paths.add(str(Path(t["target_dir"]) / t["file_name"]))
    if paths:
        _remove_aria2_by_paths(paths)
        _live_speed_clear(paths)
    n = 0
    for t in failed:
        tid = int(t["id"])
        try:
            cleanup_task_files(t, remove_partial=True)
        except Exception:
            pass
        reset_slow_state(tid)
        db.update_task(tid, status="pending", gid=None, error="",
                       retry_count=0, link_retry=0, pause_reason=None,
                       progress=0.0, downloaded=0, speed=0,
                       queue_boost=0, queue_deferred=0, slow_resign_count=0, slow_defer_count=0, slow_defer_at=0)
        n += 1
    try:
        _rebuild_folder_status(root_id)
    except Exception:
        pass
    _log.warning("[retry] folder root=%s rel=%s -> %s", root_id, rel, n)
    return {"ok": True, "count": n}


def retry_all_failed(kind="download") -> dict:
    """重试当前类型下所有失败任务。"""
    if kind == "cross":
        from . import cross_tasks
        return {"ok": True, "count": int(cross_tasks.retry_all_failed() or 0)}
    if kind == "upload":
        n = db.retry_all_failed_uploads()
        try:
            db.sync_upload_tasks()
        except Exception:
            pass
        _invalidate_upload_children()
        _log.warning("[retry] all upload failed -> %s", n)
        return {"ok": True, "count": n}
    try:
        ids = [int(r[0]) for r in db.get_conn().execute(
            "SELECT id FROM download_tasks WHERE kind='download' "
            "AND status='failed' AND COALESCE(is_dir,0)=0")]
    except Exception:
        ids = []
    n = 0
    for tid in ids:
        try:
            r = retry_task(tid)
            if r.get("ok"):
                n += int(r.get("count") or 0)
        except Exception:
            pass
    _log.warning("[retry] all download failed -> %s/%s", n, len(ids))
    return {"ok": True, "count": n}


def _reset_for_redownload(t: dict):
    """删掉已下载文件并就地重置为 pending（id/队列位置不变）。"""
    try:
        cleanup_task_files(t, remove_partial=True)
    except Exception:
        pass
    reset_slow_state(t["id"])
    db.update_task(t["id"], status="pending", gid=None, error="",
                   retry_count=0, link_retry=0, pause_reason=None,
                   progress=0.0, downloaded=0, speed=0,
                   finished_at=None, queue_boost=0, queue_deferred=0,
                   slow_resign_count=0, slow_defer_count=0, slow_defer_at=0)


def redownload_task_scoped(task_id: int, rel: str = "") -> dict:
    """「已完成」重新下载：删已下载文件，就地重置为 pending（保持原队列）。

    - 单文件：重置自身
    - 文件夹/子文件夹：只重置当前「已完成」页可见的 done 文件；
      失败/暂停的子文件保持原状。
    """
    t = db.get_task(task_id)
    if not t:
        return {"ok": False, "count": 0}

    if int(t.get("is_dir") or 0) == 1:
        targets = []
        for f in _folder_files(task_id, rel):
            if int(f.get("is_dir") or 0) == 1 or not f.get("task_id"):
                continue
            ft = db.get_task(f["task_id"])
            if ft and (ft.get("status") or "") == "done":
                targets.append(ft)
        paths = {str(Path(x.get("target_dir") or "") / (x.get("file_name") or ""))
                 for x in targets if x.get("target_dir") and x.get("file_name")}
        if paths:
            _remove_aria2_by_paths(paths)
            _live_speed_clear(paths)
        n = 0
        for ft in targets:
            _reset_for_redownload(ft)
            n += 1
        try:
            _rebuild_folder_status(task_id)
        except Exception:
            pass
        _log.warning("[redownload] folder root=%s rel=%s -> %s", task_id, rel, n)
        return {"ok": True, "count": n}

    if (t.get("status") or "") != "done":
        return {"ok": False, "count": 0}
    full = ""
    if t.get("target_dir") and t.get("file_name"):
        full = str(Path(t["target_dir"]) / t["file_name"])
    if full:
        _remove_aria2_by_paths({full})
        _live_speed_clear({full})
    _reset_for_redownload(t)
    try:
        _rebuild_status_for_task(task_id)
    except Exception:
        pass
    _log.warning("[redownload] task=%s 已重置", task_id)
    return {"ok": True, "count": 1}


def _spawn_delete_cleanup(label: str, fn):
    """删除接口返回后的后台清理：停 aria2、删半成品、回收空目录。

    删除请求只同步删数据库记录，避免 aria2 RPC 慢（全量 tellActive/
    tellWaiting）或磁盘 IO 把接口卡住。
    """
    def _run():
        try:
            fn()
        except Exception:
            _log.warning("[delete-bg] %s 清理失败", label, exc_info=True)

    threading.Thread(target=_run, daemon=True, name="task-del-clean").start()


def delete_task_scoped(task_id: int, scope: str = "running",
                       remove_files: bool = False) -> dict:
    """单文件任务删除：同步删记录，aria2/文件清理转后台。"""
    t = db.get_task(task_id)
    if not t:
        return {"ok": False}
    t = dict(t)
    full = ""
    if t.get("target_dir") and t.get("file_name"):
        full = str(Path(t["target_dir"]) / t["file_name"])
    # 进度账本：已完成删除=只删记录；进行中/失败删除=从未添加。
    # 必须赶在 download_files 行被删掉之前算。
    try:
        _stats_note_leaf_deleted(task_id,
                                 "record_done" if scope == "done" else "never")
    except Exception:
        pass
    reset_slow_state(task_id)
    root = t.get("parent_task_id")
    db.delete_task_rows([task_id])

    def _cleanup():
        if scope in ("failed", "running") or remove_files:
            if full:
                _remove_aria2_by_paths({full})
                _live_speed_clear({full})
        if scope in ("failed", "running") or (scope == "done" and remove_files):
            try:
                cleanup_task_files(t, remove_partial=True)
            except Exception:
                pass
        if root:
            try:
                _rebuild_folder_status(root)
            except Exception:
                pass

    if full or root:
        _spawn_delete_cleanup("task=%s" % task_id, _cleanup)
    _log.warning("[delete] task=%s scope=%s remove_files=%s (async cleanup)",
                 task_id, scope, remove_files)
    return {"ok": True, "async": True}


def folder_delete_scoped(root_id: int, rel: str = "", scope: str = "running",
                         remove_files: bool = False) -> dict:
    """文件夹/子文件夹删除：同步删记录，aria2/文件清理转后台。"""
    parent = db.get_task(root_id) or {}
    if not parent:
        raise ValueError("任务不存在")
    rel = _clean_rel(rel) if rel else ""
    files = _folder_files(root_id, rel)
    ids = [int(f["task_id"]) for f in files if f.get("task_id")]
    paths = _folder_paths(files)
    base = Path(parent.get("target_dir") or "")

    # 先校验再删除：目标挂载点掉线/越界时必须在动任何文件、任何记录之前失败，
    # 否则会出现"接口报错但本地文件和数据库记录已经删掉"的不可逆结果。
    sub = (base / rel) if rel else base
    if (scope != "done" or remove_files) and str(sub) != ".":
        try:
            sub_rp = str(sub.resolve())
            base_rp = str(base.resolve())
            if os.path.commonpath([sub_rp, base_rp]) != base_rp:
                raise ValueError("子路径越界")
            if not path_allowed(sub_rp):
                raise ValueError("子路径不在允许的挂载点内")
        except ValueError:
            raise
        except Exception:
            raise ValueError("子路径无效")

    # 删除记录前先抓任务快照：后台清理不能再查库（行已经删了）。
    task_snaps = {}
    for tid in ids:
        t = db.get_task(tid)
        if t:
            task_snaps[tid] = dict(t)
    # 进度账本：已完成删除=只删记录；进行中/失败删除=从未添加。
    # 首次回填依赖 download_files 行，必须赶在删记录之前算。
    try:
        _stats_note_folder_deleted(
            root_id, rel, files, task_snaps,
            "record_done" if scope == "done" else "never")
    except Exception:
        pass

    for tid in ids:
        reset_slow_state(tid)
    db.delete_task_rows(ids)
    file_ids = [f["id"] for f in files if f.get("id") is not None]
    if file_ids:
        db.delete_download_files(file_ids)
    if not rel:
        try:
            db.delete_task(root_id)
        except Exception:
            pass

    def _cleanup():
        if scope in ("failed", "running") or remove_files:
            if paths:
                _remove_aria2_by_paths(paths)
                _live_speed_clear(paths)
        if scope == "done":
            if remove_files:
                for t in task_snaps.values():
                    try:
                        cleanup_task_files(t, remove_partial=True)
                    except Exception:
                        pass
        else:
            # 失败 / 进行中：只删未完成（半成品），已完成的文件保留
            for t in task_snaps.values():
                if (t.get("status") or "") == "done":
                    continue
                try:
                    cleanup_task_files(t, remove_partial=True)
                except Exception:
                    pass
        # 删过文件的才回收空目录（路径校验已在函数开头完成）
        if (scope != "done" or remove_files) and str(sub) != ".":
            _rmdir_empty_tree(str(sub))

    _spawn_delete_cleanup("folder root=%s rel=%s" % (root_id, rel), _cleanup)
    _log.warning("[folder-delete] root=%s rel=%s scope=%s remove_files=%s -> %s tasks (async cleanup)",
                 root_id, rel, scope, remove_files, len(ids))
    return {"ok": True, "count": len(ids), "async": True}



# ---------- 按源目录结构下载（无限递归） ----------
def _clean_rel(name: str) -> str:
    """规范化相对路径并拒绝 . / .. 段，防止越出下载根目录。"""
    raw = str(name or "").replace("\\", "/")
    parts = [p for p in raw.split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts):
        raise ValueError("文件名包含非法路径：%s" % name)
    return "/".join(parts)


def enqueue_tree(drive: str, nodes: list, base_dir: str | None = None,
                 origin: str = "") -> dict:
    """把用户选择的文件夹/文件各自建成一条任务（不再有批次层）

    nodes: [{"id","name","is_dir","size"}]
    base_dir: 下载根目录（用户选定）

    每个节点 = 一条任务：
      - 文件夹任务：target_dir = base_dir/<名字>，下面挂该目录所有文件明细
      - 文件任务：  target_dir = base_dir，就是一条普通下载任务

    返回 {"task_ids": [...], "files": n, "base_dir": root}
    """
    from . import treemap

    root = base_dir or download_root()

    a = get_adapter(drive)
    a.ensure_auth()

    task_ids = []
    folder_pids = []
    file_count = 0

    for n in nodes:
        name = _clean_rel(n.get("name") or "")
        if not name:
            continue
        is_dir = bool(n.get("is_dir"))

        if not is_dir:
            # 单个文件就是一个任务；rel_dir 用于自动刮削后的子目录落盘
            rel = _clean_rel(n.get("rel_dir") or "")
            tdir = str(Path(root) / rel) if rel else root
            new_dirs = _make_dirs(tdir) if rel else []
            tid = db.create_task(
                drive, n.get("id") or "", name,
                int(n.get("size") or 0), tdir,
                created_dirs=json.dumps(new_dirs) if new_dirs else None,
                origin=origin, reset_paused=True)
            task_ids.append(tid)
            file_count += 1
            continue

        # 文件夹任务
        tdir = str(Path(root) / name)
        new_dirs = _make_dirs(tdir)
        pid = db.create_task(drive, n.get("id") or "", name,
                             int(n.get("size") or 0), tdir,
                             created_dirs=json.dumps(new_dirs) if new_dirs else None,
                             is_dir=1, origin=origin)
        task_ids.append(pid)
        folder_pids.append(pid)

        try:
            files = treemap.expand(a, n.get("id") or "", name)
        except Exception as e:
            _log.warning("[enqueue] 展开 %s 失败: %s", name, e)
            # 不能把扫描失败当成「空文件夹已完成」，否则用户看到 100% 完成
            # 但一个文件都没下。标失败并保留记录，等用户重试。
            try:
                db.update_task(pid, status="failed",
                               error="展开目录失败：%s: %s" % (type(e).__name__, e))
                _note_task_status({"id": pid, "is_dir": 1}, "failed")
            except Exception:
                pass
            continue

        for f in files:
            frel = _clean_rel(f.get("rel") or f.get("name") or "")
            if not frel:
                continue
            rel = (name + "/" + frel) if name else frel
            parts = rel.split("/")
            sub = "/".join(parts[:-1])
            fdir = str(Path(root) / sub) if sub else root
            fnew = _make_dirs(fdir)
            f_isdir = 1 if f.get("is_dir") else 0

            # 单文件源节点：父任务即下载任务，不再建子任务
            if not is_dir:
                continue

            # 空目录：只建目录 + 记一条明细挂在父任务下（不进独立任务，
            # 否则会变成和根目录同级的平铺任务，列表位置错乱）
            if f_isdir:
                try:
                    # 空目录本身也要建出来（fdir 只是父目录）
                    Path(root, rel).mkdir(parents=True, exist_ok=True)
                    db.add_parent_file(pid, drive, f["id"], rel, f["name"],
                                       0, fdir, is_dir=1, status="done")
                except Exception:
                    pass
                try:
                    _stats_add_file(pid, rel[len(name) + 1:] if name and rel.startswith(name + "/") else rel, 0)
                except Exception:
                    pass
                file_count += 1
                continue

            db.add_parent_file(pid, drive, f["id"], rel, f["name"],
                               f.get("size") or 0, fdir, is_dir=0)
            try:
                _stats_add_file(pid,
                                rel[len(name) + 1:] if name and rel.startswith(name + "/") else rel,
                                f.get("size") or 0)
            except Exception:
                pass

            ftid = db.create_task(
                drive, f["id"], f["name"], f.get("size") or 0, fdir,
                created_dirs=json.dumps(fnew) if fnew else None,
                parent_task_id=pid, queue_root=pid,
                queue_key=db.encode_queue_key(rel, name, bool(f_isdir)),
                reset_paused=True)
            db.set_parent_file_task(pid, rel, ftid)
            file_count += 1

    for _pid in folder_pids:
        try:
            _backfill_folder_stats(_pid)
        except Exception:
            pass
        try:
            _rebuild_folder_status(_pid)
        except Exception:
            pass
    print(f"[tree] nodes={len(task_ids)} files={file_count} base={root}", flush=True)
    return {"task_ids": task_ids, "files": file_count, "base_dir": root}


# ---------- 目录展开 job（下载扫描进度，SSE 上报） ----------
import uuid as _uuid

_jobs = {}                  # job_id -> dict(...)
_kind_jobs = {}             # kind -> 当前活动 job_id
_jobs_lock = threading.Lock()
JOB_TTL = 600               # 完成/取消后保留 10 分钟，供前端补拉


def _job_snapshot(j) -> dict:
    return {
        "job_id": j["job_id"],
        "kind": j.get("kind") or "download",
        "phase": j.get("phase") or "scan",
        "done": int(j.get("done") or 0),
        "total": int(j.get("total") or 0),
        "files": int(j.get("files") or 0),
        "cur": j.get("cur") or "",
        "cancelled": bool(j.get("cancelled")),
        "finished": bool(j.get("finished")),
        "paused": bool(j.get("paused")),
        "error": j.get("error"),
        "batch_id": j.get("batch_id"),
        "task_count": int(j.get("task_count") or 0),
        "base_dir": j.get("base_dir"),
        "mode": j.get("mode") or "",
        "parent_task_id": j.get("parent_task_id"),
        "failed_dirs": j.get("failed_dirs") or [],
        "failed_count": len(j.get("failed_dirs") or []),
        "added": int(j.get("added") or 0),
        "retry_count": int(j.get("retry_count") or 0),
        "rate_limit": j.get("rate_limit") or None,
    }


def job_status(job_id: str) -> dict | None:
    with _jobs_lock:
        j = _jobs.get(job_id)
        return _job_snapshot(j) if j else None


def job_cancel(job_id: str) -> bool:
    with _jobs_lock:
        j = _jobs.get(job_id)
        if not j:
            return False
        j["cancelled"] = True
        j["paused"] = False
        return True


def job_pause(job_id: str) -> bool:
    with _jobs_lock:
        j = _jobs.get(job_id)
        if not j:
            return False
        j["paused"] = True
        return True


def job_resume(job_id: str) -> bool:
    with _jobs_lock:
        j = _jobs.get(job_id)
        if not j:
            return False
        j["paused"] = False
        return True


def _job_update(job_id, **kw):
    with _jobs_lock:
        j = _jobs.get(job_id)
        if j:
            j.update(kw)
            if any(kw.get(k) for k in ("finished", "cancelled", "error")):
                if not j.get("finished_at"):
                    j["finished_at"] = time.time()


def _start_rate_watch(job_id: str, drive: str):
    """123 任务期间把限流等待状态推给进度弹窗；无变化不刷 SSE。"""
    if config.resolve_type(drive) != "pan123":
        return

    def loop():
        last = "init"
        while True:
            with _jobs_lock:
                j = _jobs.get(job_id)
                if not j or j.get("finished") or j.get("cancelled") or j.get("error"):
                    break
            try:
                from .adapters.pan123 import rate_limit_status
                rl = rate_limit_status()
            except Exception:
                rl = None
            if rl:
                # 每秒变化一次 tick，让前端倒计时刷新；无 waiting 时保持空
                rl = dict(rl)
                rl["tick"] = int(time.time())
            key = json.dumps(rl, ensure_ascii=False, sort_keys=True) if rl else ""
            if key != last:
                _job_update(job_id, rate_limit=rl)
                last = key
            time.sleep(1.0)

    threading.Thread(target=loop, daemon=True, name="rate-watch").start()


def new_job(kind: str, **extra) -> str:
    """创建添加任务 job；同一类型同时只允许一个，避免重复添加。"""
    jid = _uuid.uuid4().hex
    with _jobs_lock:
        # 清理超过 JOB_TTL 的已完成 job，避免长期运行内存单调增长
        _now = time.time()
        for _k, _v in list(_jobs.items()):
            if (_v.get("finished") or _v.get("cancelled") or _v.get("error")):
                _fts = _v.get("finished_at") or _v.get("created_at") or 0
                if _now - float(_fts or 0) > JOB_TTL:
                    _jobs.pop(_k, None)
                    for _kk, _vv in list(_kind_jobs.items()):
                        if _vv == _k:
                            _kind_jobs.pop(_kk, None)
        old_id = _kind_jobs.get(kind)
        old = _jobs.get(old_id) if old_id else None
        if old and not (old.get("finished") or old.get("cancelled")
                        or old.get("error")):
            raise RuntimeError("请等待当前任务添加完成再次添加")
        j = {
            "job_id": jid, "kind": kind, "phase": "scan", "done": 0,
            "total": 0, "files": 0, "cur": "", "cancelled": False,
            "finished": False, "paused": False, "error": None,
            "batch_id": None, "task_count": 0, "created_at": time.time(),
            "finished_at": None,
        }
        j.update(extra)
        _jobs[jid] = j
        _kind_jobs[kind] = jid
    return jid


def update_job(job_id: str, **kw):
    _job_update(job_id, **kw)


def start_tree_job(drive: str, nodes: list, base_dir: str | None = None) -> str:
    """建一个展开 job，后台并发展开，返回 job_id。

    扫描阶段不写库；扫描完一次性写入任务（方案 A）。
    """
    jid = new_job("download", base_dir=base_dir, drive=drive)
    threading.Thread(target=_run_tree_job, args=(jid, drive, nodes, base_dir),
                     daemon=True, name="tree-job").start()
    return jid


def _scan_failed_of(row) -> list:
    raw = (row or {}).get("scan_failed") or ""
    if not raw:
        return []
    try:
        data = json.loads(raw)
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _job_failed_list(fail_map, parents) -> list:
    out = []
    for top, entries in (fail_map or {}).items():
        pid = (parents or {}).get(top)
        for e in entries:
            rel = (e.get("rel") or "").strip("/")
            prefix = (top + "/" + rel).strip("/") if rel else top
            out.append({
                "prefix": prefix,
                "name": e.get("name") or "",
                "error": e.get("error") or "",
                "parent_task_id": pid,
            })
    return out


def _run_tree_job(job_id, drive, nodes, base_dir):
    from . import treemap

    root = base_dir or download_root()

    def progress(d):
        _job_update(job_id,
                    phase=d.get("phase") or "scan",
                    done=d.get("done") or 0,
                    total=d.get("total") or 0,
                    files=d.get("files") or 0,
                    cur=d.get("cur") or "")

    def cancelled():
        with _jobs_lock:
            j = _jobs.get(job_id)
            return bool(j and j.get("cancelled"))

    def paused():
        with _jobs_lock:
            j = _jobs.get(job_id)
            return bool(j and j.get("paused"))

    task_ids = []
    created_ids = []          # 本次真正新建的任务（取消/异常时只回滚这些）
    parents = {}
    node_map = {}
    try:
        a = get_adapter(drive)
        a.ensure_auth()
        _start_rate_watch(job_id, drive)

        # 123 的限流更敏感，目录扫描单独降并发
        workers = 4 if config.resolve_type(drive) == "pan123" else 8
        dense, was_cancelled, failed = treemap.expand_many_progress(
            a, nodes, workers=workers, on_progress=progress,
            is_cancelled=cancelled, is_paused=paused)
        # 这条入队路径同样必须拒绝 .. 越界（v1388 只修了 enqueue_tree）
        for _f in dense:
            _f["rel"] = _clean_rel(_f.get("rel") or _f.get("name") or "")
            _f["name"] = _f["rel"].rsplit("/", 1)[-1]

        if was_cancelled:
            _job_update(job_id, finished=True, phase="cancelled", cur="")
            _log.warning("[tree-job] %s 已取消", job_id)
            return

        for n in nodes:
            nm = (n.get("name") or "").strip("/")
            if nm:
                node_map[nm] = n

        def ensure_parent(top):
            if top in parents:
                return parents[top]
            node = node_map.get(top)
            _nm = top
            _is_dir = bool(node.get("is_dir")) if node else True
            if _is_dir:
                _tdir = str(Path(root) / _nm)
                if not path_allowed(_tdir):
                    raise RuntimeError("目标目录不在允许的挂载点内：%s" % _tdir)
                _newd = _make_dirs(_tdir)
                _pid, _created = db.create_task(
                    drive, (node or {}).get("id") or "", _nm,
                    int((node or {}).get("size") or 0), _tdir,
                    created_dirs=json.dumps(_newd) if _newd else None,
                    is_dir=1, hold=1, return_created=True)
            else:
                _pid, _created = db.create_task(
                    drive, (node or {}).get("id") or "", _nm,
                    int((node or {}).get("size") or 0), root,
                    hold=1, return_created=True)
            parents[top] = _pid
            task_ids.append(_pid)
            if _created:
                created_ids.append(_pid)
            return _pid

        # 失败目录按顶层源节点归组，挂到对应父任务
        fail_map = {}
        for fe in (failed or []):
            prefix = (fe.get("prefix") or "").strip("/")
            if not prefix:
                continue
            top = prefix.split("/")[0]
            if not top:
                continue
            node = node_map.get(top)
            if node is not None and not bool(node.get("is_dir")):
                continue
            ensure_parent(top)
            rel = prefix[len(top):].strip("/")
            fail_map.setdefault(top, []).append({
                "rel": rel,
                "id": fe.get("id") or "",
                "name": fe.get("name") or "",
                "error": fe.get("error") or "",
            })

        if not dense:
            # 失败的顶层目录也要有父任务，任务面板才能显示补扫按钮
            for top, entries in fail_map.items():
                pid = parents.get(top)
                if not pid:
                    continue
                try:
                    db.update_task(pid,
                                   scan_failed=json.dumps(entries, ensure_ascii=False),
                                   scan_retry_count=0)
                except Exception:
                    pass
                try:
                    if not db.list_parent_files(pid):
                        db.update_task(pid, status="failed", progress=0.0,
                                       error=f"扫描失败 {len(entries)} 个目录",
                                       finished_at=time.time())
                except Exception:
                    pass
                try:
                    _backfill_folder_stats(pid)
                    _rebuild_folder_status(pid)
                except Exception:
                    pass
            # 只勾选了空文件夹时展开结果为空：也要为每个目录节点建父任务
            # （ensure_parent 会建目录），不能静默返回 0 个任务。
            for n in nodes:
                nm = (n.get("name") or "").strip("/")
                if not nm or not n.get("is_dir") or nm in fail_map:
                    continue
                try:
                    pid = ensure_parent(nm)
                    if not db.list_parent_files(pid):
                        db.update_task(pid, status="done", progress=100.0,
                                       finished_at=time.time())
                    _backfill_folder_stats(pid)
                    _rebuild_folder_status(pid)
                except Exception as e:
                    _log.warning("[tree-job] 空目录 %s 建任务失败: %s", nm, e)
            try:
                db.release_task_holds(task_ids)
            except Exception:
                pass
            job_failed = _job_failed_list(fail_map, parents)
            _job_update(job_id, finished=True, phase="done", batch_id=None,
                        task_count=len(parents), base_dir=root, cur="",
                        failed_dirs=job_failed, failed_count=len(job_failed))
            return

        # ---- 写入阶段：每个源节点一条父任务，文件明细挂在其下 ----
        _job_update(job_id, phase="write", done=0, total=len(dense),
                    files=len(dense), cur="")

        total = len(dense)
        for i, f in enumerate(dense, 1):
            while paused() and not cancelled():
                time.sleep(0.2)
            if cancelled():
                # 回滚：只删本次真正新建的任务。create_task 去重时可能复用
                # 旧任务，删它会连历史明细一起级联删除。
                try:
                    db.delete_task_rows(created_ids)
                except Exception:
                    for _pid in created_ids:
                        try:
                            db.delete_parent_files(_pid)
                            db.delete_task(_pid)
                        except Exception:
                            pass
                _job_update(job_id, finished=True, phase="cancelled",
                            task_count=0)
                _log.warning("[tree-job] %s 写入阶段被取消，已回滚 %d 个任务",
                             job_id, len(created_ids))
                return

            rel = f["rel"]
            top = rel.split("/")[0]
            node = node_map.get(top)
            pid = ensure_parent(top)

            parts = rel.split("/")
            sub = "/".join(parts[:-1])
            tdir = str(Path(root) / sub) if sub else root
            if not path_allowed(tdir):
                raise RuntimeError("目标目录不在允许的挂载点内：%s" % tdir)
            new_dirs = _make_dirs(tdir)
            _isdir = 1 if f.get("is_dir") else 0

            # 单文件源节点：源节点本身就是这个文件，父任务即下载任务。
            _is_file_source = (node is not None and not bool(node.get("is_dir")))
            if _is_file_source:
                if i % 10 == 0 or i == total:
                    _job_update(job_id, done=i, total=total, cur=f["name"])
                continue

            # 空目录：只建目录 + 记一条 download_files 明细挂在父任务下。
            if _isdir:
                try:
                    # 空目录本身也要建出来（tdir 是父目录）
                    Path(root, rel).mkdir(parents=True, exist_ok=True)
                    db.add_parent_file(pid, drive, f["id"], rel, f["name"],
                                       0, tdir, is_dir=1, status="done")
                except Exception:
                    pass
                try:
                    _stats_add_file(pid, rel[len(top) + 1:] if top and rel.startswith(top + "/") else rel, 0)
                except Exception:
                    pass
            else:
                try:
                    db.add_parent_file(pid, drive, f["id"], rel, f["name"],
                                       f.get("size") or 0, tdir, is_dir=0)
                except Exception:
                    pass
                try:
                    _stats_add_file(pid, rel[len(top) + 1:] if top and rel.startswith(top + "/") else rel,
                                    f.get("size") or 0)
                except Exception:
                    pass
                tid, _created = db.create_task(
                    drive, f["id"], f["name"], f.get("size") or 0, tdir,
                    created_dirs=json.dumps(new_dirs) if new_dirs else None,
                    parent_task_id=pid, queue_root=pid,
                    queue_key=db.encode_queue_key(rel, top, bool(_isdir)),
                    hold=1, return_created=True)
                try:
                    db.set_parent_file_task(pid, rel, tid)
                except Exception:
                    pass
                task_ids.append(tid)
                if _created:
                    created_ids.append(tid)

            if i % 10 == 0 or i == total:
                _job_update(job_id, done=i, total=total, cur=f["name"])

        # 空目录的父任务：没有任何子文件 → 目录已建好，直接标完成。
        # 但单文件源节点 / 非目录任务不能在这里标 done。
        for _pname, _pid in parents.items():
            try:
                _pn = node_map.get(_pname)
                if _pn is not None and not bool(_pn.get("is_dir")):
                    continue
                _pt = db.get_task(_pid) or {}
                if int(_pt.get("is_dir") or 0) != 1:
                    continue
                if not db.list_parent_files(_pid):
                    db.update_task(_pid, status="done", progress=100.0,
                                   finished_at=time.time())
            except Exception:
                pass

        # 失败目录持久化到父任务
        for top, entries in fail_map.items():
            pid = parents.get(top)
            if not pid:
                continue
            try:
                db.update_task(pid,
                               scan_failed=json.dumps(entries, ensure_ascii=False),
                               scan_retry_count=0)
                if not db.list_parent_files(pid):
                    db.update_task(pid, status="failed", progress=0.0,
                                   error=f"扫描失败 {len(entries)} 个目录",
                                   finished_at=time.time())
            except Exception:
                pass

        # 建立目录进度账本（建任务时的总大小）
        for _pname, _pid in parents.items():
            try:
                _backfill_folder_stats(_pid)
            except Exception:
                pass
            try:
                _rebuild_folder_status(_pid)
            except Exception:
                pass

        try:
            db.release_task_holds(task_ids)
        except Exception:
            pass
        job_failed = _job_failed_list(fail_map, parents)
        _job_update(job_id, finished=True, phase="done",
                    task_count=total, base_dir=root, cur="",
                    failed_dirs=job_failed, failed_count=len(job_failed))
        print(f"[tree-job] {job_id} parents={len(parents)} files={total} "
              f"failed_dirs={len(job_failed)} base={root}", flush=True)

    except Exception as e:
        # 写阶段异常：回滚本次新建任务，避免留下「树不完整但可调度」的半截任务；
        # 复用来的旧任务只释放 hold，不删除。
        try:
            db.delete_task_rows(created_ids)
        except Exception:
            pass
        try:
            db.release_task_holds([x for x in task_ids if x not in created_ids])
        except Exception:
            pass
        _log.warning("[tree-job] %s 失败: %s", job_id, e)
        _job_update(job_id, finished=True, phase="error",
                    error=f"{type(e).__name__}: {e}")


def start_rescan_job(parent_task_id: int) -> dict:
    parent = db.get_task(parent_task_id)
    if not parent:
        raise KeyError("任务不存在")
    if int(parent.get("is_dir") or 0) != 1:
        raise ValueError("只有文件夹任务支持补扫")
    entries = _scan_failed_of(parent)
    if not entries:
        raise ValueError("没有需要补扫的失败目录")

    drive = parent.get("drive") or ""
    with _jobs_lock:
        for j in _jobs.values():
            if j.get("finished") or j.get("cancelled") or j.get("error"):
                continue
            if j.get("drive") != drive:
                continue
            if (j.get("mode") == "rescan"
                    and int(j.get("parent_task_id") or 0) == int(parent_task_id)):
                raise RuntimeError("该任务正在补扫，请稍候")
            raise RuntimeError("已有同网盘添加/补扫任务进行中，请稍候")

    try:
        jid = new_job("rescan", mode="rescan",
                      drive=parent.get("drive") or "",
                      parent_task_id=int(parent_task_id),
                      base_dir=parent.get("target_dir") or "",
                      failed_dirs=entries,
                      retry_count=int(parent.get("scan_retry_count") or 0))
    except RuntimeError:
        raise RuntimeError("已有补扫任务进行中，请稍候")
    threading.Thread(target=_run_rescan_job, args=(jid, int(parent_task_id)),
                     daemon=True, name="rescan-job").start()
    return {"job_id": jid, "mode": "rescan",
            "failed_count": len(entries),
            "retry_count": int(parent.get("scan_retry_count") or 0)}


def _run_rescan_job(job_id: str, parent_task_id: int):
    from . import treemap

    def cancelled():
        with _jobs_lock:
            j = _jobs.get(job_id)
            return bool(j and j.get("cancelled"))

    def paused():
        with _jobs_lock:
            j = _jobs.get(job_id)
            return bool(j and j.get("paused"))

    parent = db.get_task(parent_task_id)
    if not parent:
        _job_update(job_id, finished=True, phase="error",
                    error="原任务已不存在")
        return

    entries = _scan_failed_of(parent)
    if not entries:
        _job_update(job_id, finished=True, phase="done", added=0,
                    failed_dirs=[], failed_count=0)
        return

    drive = parent.get("drive") or ""
    parent_name = (parent.get("file_name") or "").strip("/")
    parent_target = parent.get("target_dir") or ""
    retry_count = int(parent.get("scan_retry_count") or 0) + 1
    try:
        db.update_task(parent_task_id, scan_retry_count=retry_count)
    except Exception:
        pass
    _job_update(job_id, retry_count=retry_count, failed_count=len(entries),
                phase="scan", done=0, total=len(entries), files=0, cur="")

    new_files = []
    empty_dirs = []
    remaining = []
    task_ids = []
    created_ids = []
    added = 0

    try:
        a = get_adapter(drive)
        a.ensure_auth()
        _start_rate_watch(job_id, drive)

        # ---- 扫描阶段：只重扫失败目录 ----
        for idx, entry in enumerate(entries, 1):
            while paused() and not cancelled():
                time.sleep(0.2)
            if cancelled():
                _job_update(job_id, finished=True, phase="cancelled", cur="")
                return
            if not db.get_task(parent_task_id):
                _job_update(job_id, finished=True, phase="error",
                            error="原任务已不存在")
                return

            scan_id = str(entry.get("id") or parent.get("file_id") or "")
            rel = _clean_rel(entry.get("rel") or "")
            dir_name = (entry.get("name") or
                        (rel.split("/")[-1] if rel else parent_name))
            if not scan_id or not dir_name:
                remaining.append(entry)
                continue

            _job_update(job_id, cur=(rel or parent_name), done=idx - 1,
                        total=len(entries), files=len(new_files))
            nodes = [{"id": scan_id, "name": dir_name, "is_dir": True}]
            files, was_cancelled, sub_failed = treemap.expand_many_progress(
                a, nodes, workers=1, on_progress=None,
                is_cancelled=cancelled, is_paused=paused)
            if was_cancelled:
                _job_update(job_id, finished=True, phase="cancelled", cur="")
                return

            top_name = dir_name.strip("/")
            for f in files:
                r = (f.get("rel") or "").strip("/")
                if r == top_name:
                    r = ""
                elif r.startswith(top_name + "/"):
                    r = r[len(top_name) + 1:]
                under = (rel + "/" + r).strip("/") if r else rel
                full_rel = (parent_name + "/" + under).strip("/") if under else parent_name
                is_dir_item = bool(f.get("is_dir"))
                # 文件/空目录的 target_dir 都取它所在父目录（对齐初次扫描）
                _dir_part = under.rsplit("/", 1)[0] if "/" in under else ""
                tdir = str(Path(parent_target) / _dir_part) if _dir_part else parent_target
                if not path_allowed(tdir):
                    raise RuntimeError("补扫目标目录不在允许的挂载点内：%s" % tdir)
                if is_dir_item:
                    empty_dirs.append({
                        "rel": full_rel, "name": f.get("name") or "",
                        "id": f.get("id") or "", "tdir": tdir,
                    })
                else:
                    new_files.append({
                        "rel": full_rel, "name": f.get("name") or "",
                        "id": f.get("id") or "", "size": int(f.get("size") or 0),
                        "tdir": tdir,
                    })

            top_failed = False
            for sf in (sub_failed or []):
                sf_prefix = (sf.get("prefix") or "").strip("/")
                if sf_prefix == top_name:
                    top_failed = True
                    remaining.append({
                        "rel": rel, "id": scan_id, "name": dir_name,
                        "error": sf.get("error") or entry.get("error") or "",
                    })
                    continue
                sub_rel = sf_prefix[len(top_name):].strip("/") if sf_prefix.startswith(top_name) else sf_prefix
                under = (rel + "/" + sub_rel).strip("/") if sub_rel else rel
                remaining.append({
                    "rel": under, "id": sf.get("id") or "",
                    "name": sf.get("name") or "",
                    "error": sf.get("error") or "",
                })
            if not top_failed and not sub_failed:
                # 该失败目录已补扫成功，不保留
                pass
            _job_update(job_id, done=idx, total=len(entries),
                        files=len(new_files))

        if cancelled():
            _job_update(job_id, finished=True, phase="cancelled", cur="")
            return

        # ---- 写入阶段：追加到原父任务 ----
        items = empty_dirs + new_files
        total_items = len(items)
        for idx, item in enumerate(items, 1):
            if cancelled():
                # 回滚本次已建子任务（复用来的旧任务不能删），失败列表保持不变
                try:
                    db.delete_task_rows(created_ids)
                except Exception:
                    pass
                _job_update(job_id, finished=True, phase="cancelled", cur="")
                return
            if not db.get_task(parent_task_id):
                _job_update(job_id, finished=True, phase="error",
                            error="原任务已不存在")
                return
            full_rel = item["rel"]
            if db.parent_file_exists(parent_task_id, full_rel):
                _job_update(job_id, done=idx, total=total_items,
                            files=added, cur=item["name"])
                continue
            tdir = item["tdir"]
            if item in empty_dirs:
                try:
                    # 空目录本身也要建出来（tdir 是父目录）
                    Path(parent_target, full_rel).mkdir(parents=True, exist_ok=True)
                    db.add_parent_file(parent_task_id, drive, item["id"],
                                       full_rel, item["name"], 0, tdir,
                                       is_dir=1, status="done")
                except Exception:
                    pass
                try:
                    _stats_add_file(
                        parent_task_id,
                        full_rel[len(parent_name) + 1:]
                        if parent_name and full_rel.startswith(parent_name + "/")
                        else full_rel, 0)
                except Exception:
                    pass
            else:
                new_dirs = _make_dirs(tdir)
                try:
                    db.add_parent_file(parent_task_id, drive, item["id"],
                                       full_rel, item["name"],
                                       item.get("size") or 0, tdir, is_dir=0)
                except Exception:
                    pass
                try:
                    _stats_add_file(
                        parent_task_id,
                        full_rel[len(parent_name) + 1:]
                        if parent_name and full_rel.startswith(parent_name + "/")
                        else full_rel,
                        item.get("size") or 0)
                except Exception:
                    pass
                tid, _created = db.create_task(
                    drive, item["id"], item["name"], item.get("size") or 0, tdir,
                    created_dirs=json.dumps(new_dirs) if new_dirs else None,
                    parent_task_id=parent_task_id, queue_root=parent_task_id,
                    queue_key=db.encode_queue_key(full_rel, parent_name, False),
                    hold=1, return_created=True)
                try:
                    db.set_parent_file_task(parent_task_id, full_rel, tid)
                except Exception:
                    pass
                task_ids.append(tid)
                if _created:
                    created_ids.append(tid)
                added += 1
            _job_update(job_id, done=idx, total=total_items,
                        files=added, cur=item["name"])

        # ---- 更新父任务状态 / 失败列表 ----
        cur_parent = db.get_task(parent_task_id)
        if not cur_parent:
            _job_update(job_id, finished=True, phase="error",
                        error="原任务已不存在")
            return
        try:
            db.release_task_holds(task_ids)
        except Exception:
            pass

        pstatus = cur_parent.get("status") or "pending"
        if pstatus == "paused":
            for tid in task_ids:
                try:
                    db.update_task(tid, status="paused", pause_reason="user",
                                   speed=0)
                except Exception:
                    pass
        elif pstatus in ("done", "failed") and added > 0:
            db.update_task(parent_task_id, status="pending", progress=0.0,
                           downloaded=0, speed=0, finished_at=None,
                           error=None, pause_reason=None)
        # running/queueing/retrying/pending: 新任务正常入队，父任务不动

        try:
            _backfill_folder_stats(parent_task_id)
        except Exception:
            pass
        try:
            _rebuild_folder_status(parent_task_id)
        except Exception:
            pass

        try:
            db.update_task(parent_task_id,
                           scan_failed=json.dumps(remaining, ensure_ascii=False) if remaining else "")
            if (not remaining and added == 0 and pstatus != "paused"
                    and not db.list_parent_files(parent_task_id)):
                db.update_task(parent_task_id, status="done", progress=100.0,
                               finished_at=time.time(), error=None)
        except Exception:
            pass

        job_failed = []
        for e in remaining:
            rel = (e.get("rel") or "").strip("/")
            job_failed.append({
                "prefix": (parent_name + "/" + rel).strip("/") if rel else parent_name,
                "name": e.get("name") or "",
                "error": e.get("error") or "",
                "parent_task_id": parent_task_id,
            })
        _job_update(job_id, finished=True, phase="done", mode="rescan",
                    task_count=added, added=added,
                    failed_dirs=job_failed, failed_count=len(job_failed),
                    retry_count=retry_count, cur="")
        print(f"[rescan-job] {job_id} parent={parent_task_id} added={added} "
              f"remaining={len(remaining)}", flush=True)

    except Exception as e:
        try:
            db.release_task_holds(task_ids)
        except Exception:
            pass
        _log.warning("[rescan-job] %s 失败: %s", job_id, e)
        _job_update(job_id, finished=True, phase="error",
                    error=f"{type(e).__name__}: {e}")


# ---------- 统一任务视图（上传 + 下载） ----------
def unified_tasks(kind="download", group="running", page=1, page_size=15,
                  drive=None) -> dict:
    """统一返回上传/下载任务，供任务面板渲染

    上传条目来自 upload_files（带 batch 聚合），下载来自 download_tasks。
    drive 用于按网盘筛选任务列表。
    """
    page_size = max(1, min(500, int(page_size or 15)))
    if kind == "upload":
        return _upload_view(group, page, page_size, drive)
    if kind == "download":
        return _download_view(group, page, page_size, drive)
    if kind == "cross":
        from . import cross_tasks
        return cross_tasks.view(group, page, page_size, drive)
    return progress_snapshot(kind, group, page, page_size)


def _upload_active_durations():
    """已开始未结束文件的当前耗时列表：[{id,batch_id,rel_path,top,elapsed}]。"""
    now = time.time()
    out = []
    try:
        for r in db.list_active_upload_timings():
            try:
                st = float(r.get("started_at") or 0)
                if st <= 0:
                    continue
                rp = str(r.get("rel_path") or "")
                top = rp.split("/", 1)[0] if "/" in rp else rp
                out.append({
                    "id": int(r.get("id") or 0),
                    "batch_id": int(r.get("batch_id") or 0),
                    "rel_path": rp,
                    "top": top,
                    "start": st,
                    "elapsed": max(0.0, now - st),
                })
            except Exception:
                continue
    except Exception:
        out = []
    return out


def _active_min_start(active, batch_id, rel_path):
    bid = int(batch_id or 0)
    rp = str(rel_path or "")
    ms = 0.0
    for a in active or []:
        if a.get("batch_id") != bid:
            continue
        ar = a.get("rel_path") or ""
        if not rp or ar == rp or ar.startswith(rp + "/"):
            s = float(a.get("start") or 0)
            if s > 0 and (ms <= 0 or s < ms):
                ms = s
    return ms


def _upload_row_duration(t, active=None):
    """任务耗时 = 最早开始到最晚结束的时间跨度（含校验/上传/秒传，文件夹不是子项相加）。"""
    now = time.time()
    is_dir = bool(int(t.get("is_dir") or 0))
    bid = t.get("batch_id")
    rel = t.get("rel_path") or ""
    ms = float(t.get("started_at") or 0)
    ams = _active_min_start(active or [], bid, rel)
    if ams > 0 and (ms <= 0 or ams < ms):
        ms = ams
    if ms <= 0:
        return 0.0
    if is_dir:
        cf = int(t.get("c_files") or 0)
        fin = int(t.get("c_done") or 0) + int(t.get("c_failed") or 0)
        unfinished = (cf <= 0 or fin < cf)
    else:
        unfinished = (str(t.get("status") or "") not in ("done", "failed"))
    if unfinished:
        end = now
    else:
        end = (float(t.get("finished_at") or 0)
               or float(t.get("done_finished_at") or 0)
               or now)
    return max(0.0, end - ms)


def _upload_speed_for_uid(uid):
    """返回文件实时上传速度（每秒刷新）；未在上传时返回 None。"""
    try:
        if int(uid) not in _upload_rate:
            return None
        return _upload_live_speed_map().get(int(uid))
    except Exception:
        return None


def _upload_speeds_by_top():
    """按 (batch_id, top) 汇总实时上传速度；全部未知时该键为 None。"""
    out = {}
    try:
        live = _upload_live_speed_map()
        with _upload_rate_lock:
            for uid, st in _upload_rate.items():
                key = (int(st.get("batch_id") or 0), str(st.get("top") or ""))
                if key not in out:
                    out[key] = None
                sp = live.get(int(uid))
                if sp is not None:
                    out[key] = (out[key] or 0) + int(sp)
    except Exception:
        out = {}
    return out


def _hash_speeds_by_top():
    """按 (batch_id, 顶层目录) 汇总正在哈希的文件速度（字节/秒）。

    有任一子文件处于 hashing 就返回该键（速度可能为 0），用于文件夹行显示。
    """
    out = {}
    try:
        c = db.get_conn()
        for r in c.execute(
                "SELECT batch_id, "
                "  CASE WHEN instr(rel_path,'/')>0 "
                "       THEN substr(rel_path,1,instr(rel_path,'/')-1) "
                "       ELSE rel_path END AS top, "
                "  SUM(COALESCE(hash_speed,0)) sp "
                "FROM upload_files "
                "WHERE COALESCE(is_dir,0)=0 AND COALESCE(virtual,0)=0 "
                "  AND hash_status='hashing' "
                "GROUP BY batch_id, 2"):
            out[(int(r["batch_id"] or 0), r["top"] or "")] = float(r["sp"] or 0)
    except Exception:
        out = {}
    return out


def _upload_file_size_fields(status, file_size, progress, hash_progress, hash_status):
    size = int(file_size or 0)
    if status == "done":
        return size, size, "total"
    if status == "hashing":
        return size * float(hash_progress or 0) / 100.0, size, "fraction"
    if status == "paused" and hash_status == "paused":
        return size * float(hash_progress or 0) / 100.0, size, "fraction"
    if status == "failed" and hash_status == "failed":
        return size * float(hash_progress or 0) / 100.0, size, "fraction"
    return size * float(progress or 0) / 100.0, size, "fraction"


def _upload_group_progress(t, st, group):
    """上传文件夹按当前子标签计算进度，和下载对齐。"""
    if group == "failed":
        den = int(t.get("failed_size") or 0)
        num = float(t.get("failed_have") or 0)
        if den > 0:
            return round(num / den * 100.0, 2)
        return 0.0
    if group == "done":
        den = int(t.get("file_size") or 0)
        num = float(t.get("done_size") or 0) + float(t.get("failed_have") or 0)
        if den > 0:
            return round(num / den * 100.0, 2)
        return 100.0 if st == "done" else 0.0
    if group == "all":
        if st == "hashing":
            return float(t.get("hash_progress") or 0)
        return float(t.get("progress") or 0)
    if st == "hashing":
        return float(t.get("hash_progress") or 0)
    return (100.0 if st == "done" and not int(t.get("c_files") or 0)
            else float(t.get("progress") or 0))


_last_upload_task_sync = 0.0


def _parse_upload_segments(txt):
    out = []
    for part in str(txt or "").split(","):
        if ":" not in part:
            continue
        a, b = part.split(":", 1)
        try:
            s = float(a)
            e = float(b)
        except Exception:
            continue
        if e > s:
            out.append((s, e))
    return out


def _upload_file_intervals(row, now=None):
    """单个文件的活动时间段列表（暂停期间不包含在片段里）。"""
    if not row:
        return []
    now = time.time() if now is None else float(now)
    segs = _parse_upload_segments(row.get("active_segments"))
    a = row.get("active_since")
    if a is not None:
        try:
            s = float(a)
            if now > s:
                segs.append((s, now))
        except Exception:
            pass
    if segs:
        return segs
    # 旧数据没有片段记录：用 started_at/finished_at 兜底
    st = row.get("started_at")
    if st is None:
        return []
    try:
        s = float(st)
    except Exception:
        return []
    status = str(row.get("status") or "")
    if status in ("done", "failed"):
        fin = row.get("finished_at")
        try:
            e = float(fin)
        except Exception:
            return []
        return [(s, e)] if e > s else []
    if status == "paused":
        return []
    return [(s, now)] if now > s else []


def _union_seconds(intervals):
    ints = sorted((float(a), float(b)) for a, b in intervals if b > a)
    if not ints:
        return 0.0
    total = 0.0
    cs, ce = ints[0]
    for s, e in ints[1:]:
        if s <= ce:
            if e > ce:
                ce = e
        else:
            total += ce - cs
            cs, ce = s, e
    total += ce - cs
    return max(0.0, total)


def _rows_duration(rows, now=None):
    now = time.time() if now is None else float(now)
    intervals = []
    for r in rows or []:
        intervals.extend(_upload_file_intervals(r, now))
    return _union_seconds(intervals)


def _file_duration_sec(row, now=None):
    now = time.time() if now is None else float(now)
    return _union_seconds(_upload_file_intervals(row, now))


def _overlay_live_upload_rows(tasks, group=None):
    """任务行直接叠加当前页单文件的实时状态/进度。

    upload_tasks 是 5 秒聚合一次的缓存快照；单文件任务用
    (batch_id, rel_path) 唯一索引点查 upload_files，每次轮询都能拿到
    实时进度，也避免哈希→上传阶段切换时被旧快照把进度拉回去。
    """
    _now = time.time()
    for it in tasks or []:
        if not it.get("batch_id") or not it.get("top"):
            continue
        if it.get("is_dir"):
            try:
                _irows = db.list_upload_intervals_prefix(
                    it.get("batch_id"), it.get("top"))
                it["duration_sec"] = _rows_duration(_irows, _now)
            except Exception:
                pass
            continue
        try:
            f = db.get_upload_file_by_rel(it.get("batch_id"), it.get("top"))
        except Exception:
            f = None
        if not f:
            continue
        try:
            eff = _upload_eff_status(f)
            if group == "done":
                st = "done"
            elif group == "failed":
                st = "failed"
            else:
                st = eff
            prog = float(f.get("progress") or 0)
            hp = float(f.get("hash_progress") or 0)
            hst = f.get("hash_status")
            _sd, _st, _sm = _upload_file_size_fields(
                st, f.get("file_size"), prog, hp, hst)
            it["status"] = st
            if group == "failed":
                it["progress"] = round(prog, 2)
            else:
                it["progress"] = _upload_group_progress(
                    {"progress": prog, "hash_progress": hp,
                     "is_dir": 0, "c_files": 1}, st, group)
            it["hash_progress"] = hp
            it["hash_status"] = hst
            it["size_done"] = _sd
            it["size_total"] = _st
            it["size_mode"] = _sm
            it["size_hidden"] = False
            it["file_size"] = int(f.get("file_size") or 0)
            it["finished_at"] = f.get("finished_at")
            if st == "hashing":
                _hs = float(f.get("hash_speed") or 0)
                it["hash_speed"] = _hs
                it["speed"] = None
            else:
                it["hash_speed"] = None
                if st == "running":
                    _sp = _upload_speed_for_uid(int(f.get("id") or 0))
                    it["speed"] = _sp if _sp is not None else None
                else:
                    it["speed"] = None
            if st == "failed" and group in ("failed", "all"):
                it["error"] = f.get("error")
            elif group == "all":
                it["error"] = None
            it["stage"] = _upload_stage_for_uid(f.get("id"))
            it["duration_sec"] = _file_duration_sec(f, _now)
            it["has_active"] = st in ("running", "pending", "retrying", "hashing")
            it["has_stopped"] = st in ("paused", "failed")
            it["hash_state"] = False
        except Exception:
            continue


def _upload_view(group="running", page=1, page_size=15, drive=None) -> dict:
    """上传任务列表：只读 upload_tasks 独立任务表，不再从批次临时聚合。"""
    global _last_upload_task_sync
    # 十几万条时全量聚合约 0.7s，不能每秒都做；节流到 2 秒，避免和展开目录抢锁。
    if time.time() - _last_upload_task_sync >= 5.0:
        for _attempt in range(2):
            try:
                db.sync_upload_tasks()
                _last_upload_task_sync = time.time()
                break
            except Exception:
                time.sleep(0.05)
    try:
        rows = db.list_upload_tasks()
    except Exception:
        rows = []
    if drive:
        rows = [t for t in rows if (t.get("drive") or "") == drive]

    items = []
    _spd_by_top = _upload_speeds_by_top()
    _hspd_by_top = _hash_speeds_by_top()
    counts = {"running": 0, "done": 0, "failed": 0, "total": 0}
    for t in rows:
        base_st = (t.get("status") or "pending")
        if base_st not in ("running", "pending", "paused", "retrying",
                           "hashing", "done", "failed"):
            base_st = "pending"
        cd = int(t.get("c_done") or 0)
        cf = int(t.get("c_failed") or 0)
        cr = (int(t.get("c_running") or 0) + int(t.get("c_pending") or 0)
              + int(t.get("c_hashing") or 0) + int(t.get("c_retrying") or 0))
        cp = int(t.get("c_paused") or 0)

        counts["total"] += 1
        if cd > 0:
            counts["done"] += 1
        if cf > 0:
            counts["failed"] += 1
        if cr > 0 or cp > 0 or base_st in ("running", "pending", "hashing", "paused"):
            counts["running"] += 1

        st = base_st
        finished_at = t.get("finished_at")
        error = t.get("error")
        if group == "done":
            if cd <= 0:
                continue
            st = "done"
            finished_at = t.get("done_finished_at") or finished_at
            error = None
        elif group == "failed":
            if cf <= 0:
                continue
            st = "failed"
            finished_at = t.get("failed_finished_at") or finished_at
        _sp = _spd_by_top.get(
            (int(t.get("batch_id") or 0), t.get("rel_path") or ""))
        _is_dir = bool(int(t.get("is_dir") or 0))
        _hash_state = bool(_is_dir and st == "hashing"
                           and group in ("running", "all"))
        _hash_speed = (float(t.get("hash_speed") or 0)
                       if (not _is_dir and st == "hashing") else None)
        _hash_file_speed = (_hspd_by_top.get(
            (int(t.get("batch_id") or 0), t.get("rel_path") or ""))
            if _is_dir else None)
        if _is_dir:
            if _hash_state:
                _sd, _st, _sm = None, None, "hidden"
            elif group == "done":
                _sd = int(t.get("done_size") or 0)
                _st = int(t.get("file_size") or 0) or _sd
                _sm = "fraction"
            elif group == "failed":
                _sd = float(t.get("failed_have") or 0)
                _st, _sm = int(t.get("failed_size") or 0), "fraction"
            elif group == "all":
                _sd = float(t.get("done_have") or t.get("running_have") or 0)
                _st, _sm = int(t.get("file_size") or 0), "fraction"
            else:
                _sd = float(t.get("running_have") or 0)
                _st, _sm = int(t.get("running_size") or 0), "fraction"
        else:
            _sd, _st, _sm = _upload_file_size_fields(
                st, t.get("file_size"), t.get("progress"),
                t.get("hash_progress"), t.get("hash_status"))
        # 仅已完成页的文件夹进度条宽度按文件数量比例，其余页面保持原字节进度逻辑
        _bar_progress = None
        if _is_dir and group == "done":
            _cf = int(t.get("c_files") or 0)
            if _cf > 0:
                _bn = int(t.get("c_done") or 0)
                _bar_progress = round(min(100.0, _bn * 100.0 / _cf), 2)
            else:
                _bar_progress = 100.0 if st == "done" else 0.0
        it = {
            "id": str(t["id"]),
            "kind": "upload",
            "batch_id": t.get("batch_id"),
            "top": t.get("rel_path") or "",
            "file_name": t.get("name") or t.get("rel_path") or "",
            "drive": t.get("drive") or "",
            "status": st,
            "progress": _upload_group_progress(t, st, group),
            "bar_progress": _bar_progress,
            "duration_sec": 0.0,
            "hash_progress": float(t.get("hash_progress") or 0),
            "hash_status": t.get("hash_status"),
            "finished_at": finished_at,
            "speed": (None if _hash_state else
                      (_hash_speed if _hash_speed is not None else
                       (int(_sp) if _sp is not None else None))),
            "hash_speed": _hash_speed,
            "hash_file_speed": _hash_file_speed,
            "hash_state": _hash_state,
            "stage": _upload_stage_for_key(t.get("batch_id"),
                                           t.get("rel_path") or ""),
            "size_done": _sd,
            "size_total": _st,
            "size_mode": _sm,
            "size_hidden": bool(_hash_state),
            "file_size": int(t.get("file_size") or 0),
            "downloaded": 0,
            "error": (error if group in ("failed", "all") and st == "failed"
                      else None),
            "files_total": int(t.get("c_files") or 0),
            "is_dir": bool(int(t.get("is_dir") or 0)),
            "has_active": False if group in ("done", "failed") else
                          (base_st in ("running", "pending", "retrying", "hashing")),
            "has_stopped": group == "failed" or base_st in ("paused", "failed"),
            "counts": {st: 1},
            "bar_status": (("fail" if cf > 0 else "run")
                           if _is_dir else ""),
        }
        items.append(it)

    # 统计口径对齐下载：文件任务 + 空目录，不统计顶层文件夹任务
    try:
        counts2 = {"running": 0, "done": 0, "failed": 0, "total": 0}
        c2 = db.get_conn()
        _dw = " AND drive=?" if drive else ""
        _dp = (drive,) if drive else ()
        for r in c2.execute(
                "SELECT status, hash_status, COUNT(*) n FROM upload_files "
                "WHERE COALESCE(is_dir,0)=0" + _dw +
                " GROUP BY status, hash_status", _dp):
            n0 = int(r["n"] or 0)
            s0 = r["status"] or "pending"
            counts2["total"] += n0
            if (s0 in ("running", "pending", "paused", "retrying", "queueing")
                    or (s0 == "pending" and r["hash_status"] == "hashing")):
                counts2["running"] += n0
            elif s0 == "done":
                counts2["done"] += n0
            elif s0 == "failed":
                counts2["failed"] += n0
        for r in c2.execute(
                "SELECT status, COUNT(*) n FROM upload_files "
                "WHERE COALESCE(is_dir,0)=1" + _dw + " GROUP BY status", _dp):
            n0 = int(r["n"] or 0)
            s0 = r["status"] or "pending"
            counts2["total"] += n0
            if s0 in ("running", "pending", "paused", "retrying", "hashing"):
                counts2["running"] += n0
            elif s0 == "done":
                counts2["done"] += n0
            elif s0 == "failed":
                counts2["failed"] += n0
        counts = counts2
    except Exception:
        pass

    want = {"running": ("running", "pending", "paused", "retrying", "hashing"),
            "done": ("done",),
            "failed": ("failed",)}.get(group)
    if want:
        items = [x for x in items if x["status"] in want]

    total = len(items)
    pages = max(1, (total + page_size - 1) // page_size)
    start = (max(1, page) - 1) * page_size
    _page_items = items[start:start + page_size]
    _overlay_live_upload_rows(_page_items, group)
    return {
        "tasks": _page_items,
        "total": total,
        "pages": pages,
        "page": page,
        "page_size": page_size,
        "stats": counts,
        "stats_all": counts,
        "settings": _settings_payload(),
    }


def _upload_eff_status(f) -> str:
    st = f.get("status") or "pending"
    if (int(f.get("is_dir") or 0) == 0 and st == "pending"
            and f.get("hash_status") == "hashing"):
        return "hashing"
    return st


def _upload_group_status(cnt, group, vis_file=0) -> str:
    """按当前子标签可见的状态计数决定目录状态（与下载一致）。"""
    c_running = int(cnt.get("running") or 0)
    c_hashing = int(cnt.get("hashing") or 0)
    c_pending = int(cnt.get("pending") or 0)
    c_paused = int(cnt.get("paused") or 0)
    c_failed = int(cnt.get("failed") or 0)
    c_retrying = int(cnt.get("retrying") or 0)
    if group == "done":
        return "done"
    if group == "failed":
        return "failed"
    if group == "all":
        if c_failed:
            return "failed"
        if c_running:
            return "running"
        if c_retrying:
            return "retrying"
        if c_hashing:
            return "hashing"
        if c_pending:
            return "pending"
        if c_paused:
            return "paused"
        return "done"
    if c_running:
        return "running"
    if c_retrying:
        return "retrying"
    if c_hashing:
        return "hashing"
    if c_pending:
        return "pending"
    if c_paused:
        return "paused"
    if c_failed:
        return "failed"
    return "done"


def upload_batch_detail(batch_id: int, top=None, group=None) -> dict:
    """展开上传目录树。

    group 只决定「显示哪些子项」；目录进度始终按全部子文件聚合，
    与下载的目录树口径保持一致（修复“全部”只显示剩余文件进度的问题）。
    """
    from . import db as _db
    files = _db.list_upload_files(batch_id)
    if top:
        top = str(top).strip("/")
        files = [f for f in files
                 if ((f.get("rel_path") or "").strip("/") == top
                     or (f.get("rel_path") or "").strip("/").startswith(top + "/"))]
    want = {
        "running": ("running", "pending", "paused", "retrying", "hashing"),
        "done": ("done",),
        "failed": ("failed",),
    }.get(group)

    def _dir(name):
        return {"name": name, "is_dir": True, "children": {},
                "size": 0, "done": 0, "status": "done", "progress": 0.0,
                "_size": 0, "_done_bytes": 0.0, "_done_size": 0,
                "_failed_size": 0, "_failed_have": 0.0,
                "_run_size": 0, "_run_have": 0.0,
                "_cnt": {}, "_vis": 0, "_vis_file": 0,
                "_fmax": 0.0, "_fmin": None, "_dmax": 0.0,
                "_hash_file_speed": 0.0, "_hash_active": 0,
                "_hash_size": 0, "_hash_have": 0.0,
                "_stage_instant": 0, "_files_n": 0, "_done_files_n": 0,
                "_failed_files_n": 0, "_intervals": [],
                "_is_empty_dir": False, "_own": None}

    root = _dir("")
    _now_all = time.time()

    def _ensure(parts):
        node = root
        for seg in parts:
            if seg not in node["children"]:
                node["children"][seg] = _dir(seg)
            node = node["children"][seg]
        return node

    for f in files:
        rel = (f.get("rel_path") or f.get("file_name") or "").replace("\\", "/").strip("/")
        if top:
            if rel == top:
                if int(f.get("is_dir") or 0) == 1:
                    root["_is_empty_dir"] = True
                    root["_own"] = f
                continue
            rel = rel[len(top) + 1:] if rel.startswith(top + "/") else rel
        parts = [x for x in rel.split("/") if x]
        if not parts:
            continue
        sz = int(f.get("file_size") or 0)
        prog = float(f.get("progress") or 0)
        fin = float(f.get("finished_at") or 0) or 0.0
        eff = _upload_eff_status(f)
        visible = 1 if (want is None or eff in want) else 0
        if int(f.get("is_dir") or 0) == 1:
            node = _ensure(parts)
            node["_is_empty_dir"] = True
            node["_own"] = f
            node["status"] = eff
            node["progress"] = 100.0 if eff == "done" else prog
            node["finished_at"] = f.get("finished_at")
        else:
            parent = _ensure(parts[:-1])
            leaf = parts[-1]
            _hp = float(f.get("hash_progress") or 0)
            _hs = float(f.get("hash_speed") or 0)
            _sd, _st, _sm = _upload_file_size_fields(
                eff, sz, prog, _hp, f.get("hash_status"))
            _grp = ("done" if eff == "done" else
                    "failed" if eff == "failed" else "running")
            _ints = _upload_file_intervals(f, _now_all)
            _fdur = _union_seconds(_ints)
            parent["children"][leaf] = {
                "name": leaf, "is_dir": False, "children": {},
                "size": sz, "done": int(sz * prog / 100.0),
                "status": eff, "progress": prog, "speed": None,
                "hash_progress": _hp, "hash_speed": _hs,
                "hash_status": f.get("hash_status"),
                "stage": _upload_stage_for_uid(int(f.get("id") or 0)),
                "_stage_instant": 1 if (
                    _upload_stage_for_uid(int(f.get("id") or 0)) == "instant") else 0,
                "_files_n": 1, "_done_files_n": 1 if eff == "done" else 0,
                "_failed_files_n": 1 if eff == "failed" else 0,
                "_intervals": _ints,
                "duration_sec": _fdur,
                "size_done": _sd, "size_total": _st, "size_mode": _sm,
                "size_hidden": False, "hash_state": False,
                "error": f.get("error"),
                "finished_at": f.get("finished_at"),
                "_file": 1, "_hash": 1 if eff == "hashing" else 0,
                "_uid": int(f.get("id") or 0),
                "_eff": eff, "_sz": sz, "_prog": prog,
                "_cnt": {eff: 1}, "_vis": visible, "_vis_file": visible,
                "_size": sz,
                "_done_bytes": sz if eff == "done" else sz * prog / 100.0,
                "_done_size": sz if eff == "done" else 0,
                "_failed_size": sz if eff == "failed" else 0,
                "_failed_have": sz * prog / 100.0 if eff == "failed" else 0.0,
                "_run_size": sz if _grp == "running" else 0,
                "_run_have": sz * prog / 100.0 if _grp == "running" else 0.0,
                "_fmax": fin,
                "_fmin": fin if eff == "failed" and fin else None,
                "_dmax": fin if eff == "done" else 0.0,
                "_hash_file_speed": _hs if eff == "hashing" else 0.0,
                "_hash_active": 1 if eff == "hashing" else 0,
                "_hash_size": sz,
                "_hash_have": sz * (
                    1.0 if (eff == "done" or f.get("hash_status") == "hashed")
                    else (min(1.0, max(0.0, _hp / 100.0))
                          if f.get("hash_status") in ("hashing", "paused", "failed")
                          else 0.0)),
            }

    def finalize(n):
        if not n.get("is_dir"):
            n["speed"] = (_upload_speed_for_uid(n.get("_uid") or 0)
                          if (want is None or group == "running")
                          and n.get("_eff") == "running" else None)
            return
        # 没有子项的空目录任务
        if n.get("_is_empty_dir") and not n["children"]:
            f = n.get("_own") or {}
            eff = _upload_eff_status(f)
            fin = float(f.get("finished_at") or 0) or 0.0
            n["status"] = eff
            n["progress"] = 100.0 if eff == "done" else float(f.get("progress") or 0)
            n["size"] = 0
            n["done"] = 0
            n["speed"] = None
            n["finished_at"] = f.get("finished_at")
            n["_size"] = 0
            n["_done_bytes"] = 0.0
            n["_done_size"] = 0
            n["_failed_size"] = 0
            n["_failed_have"] = 0.0
            n["_run_size"] = 0
            n["_run_have"] = 0.0
            n["size_done"] = 0
            n["size_total"] = 0
            n["size_mode"] = "total"
            n["size_hidden"] = False
            n["hash_state"] = False
            n["hash_speed"] = None
            n["hash_file_speed"] = None
            n["_hash_file_speed"] = 0.0
            n["_hash_active"] = 0
            n["_hash_size"] = 0
            n["_hash_have"] = 0.0
            n["_files_n"] = 0
            n["_done_files_n"] = 0
            n["_failed_files_n"] = 0
            n["_intervals"] = []
            n["duration_sec"] = 0.0
            n["bar_progress"] = ((100.0 if eff == "done" else 0.0)
                                 if group == "done" else None)
            n["hash_progress"] = 0.0
            n["_cnt"] = {eff: 1}
            n["_vis"] = 1 if (want is None or eff in want) else 0
            n["_vis_file"] = 0
            n["_fmax"] = fin
            n["_fmin"] = fin if eff == "failed" and fin else None
            n["_dmax"] = fin if eff == "done" else 0.0
            n["has_active"] = eff in ("running", "pending", "retrying", "hashing")
            n["has_stopped"] = eff in ("paused", "failed")
            n["bar_status"] = "fail" if eff == "failed" else "run"
            n["empty"] = True
            return

        cnt = {}
        vis = 0
        vis_file = 0
        size = 0
        done_bytes = 0.0
        done_size = 0
        failed_size = 0
        failed_have = 0.0
        run_size = 0
        run_have = 0.0
        fmax = 0.0
        fmin = None
        dmax = 0.0
        speed_sum = 0
        speed_known = False
        hash_speed_sum = 0.0
        hash_active = 0
        hash_size = 0
        hash_have = 0.0
        stage_instant = 0
        files_n = 0
        done_files_n = 0
        failed_files_n = 0
        dur_ints = []
        for ch in n["children"].values():
            finalize(ch)
            for k, v in (ch.get("_cnt") or {}).items():
                cnt[k] = cnt.get(k, 0) + int(v or 0)
            vis += int(ch.get("_vis") or 0)
            vis_file += int(ch.get("_vis_file") or 0)
            size += int(ch.get("_size") or 0)
            done_bytes += float(ch.get("_done_bytes") or 0)
            done_size += int(ch.get("_done_size") or 0)
            failed_size += int(ch.get("_failed_size") or 0)
            failed_have += float(ch.get("_failed_have") or 0)
            run_size += int(ch.get("_run_size") or 0)
            run_have += float(ch.get("_run_have") or 0)
            if ch.get("speed") is not None:
                speed_sum += int(ch["speed"])
                speed_known = True
            hash_speed_sum += float(ch.get("_hash_file_speed") or 0)
            hash_active += int(ch.get("_hash_active") or 0)
            hash_size += int(ch.get("_hash_size") or 0)
            hash_have += float(ch.get("_hash_have") or 0)
            if int(ch.get("_stage_instant") or 0):
                stage_instant = 1
            files_n += int(ch.get("_files_n") or 0)
            done_files_n += int(ch.get("_done_files_n") or 0)
            failed_files_n += int(ch.get("_failed_files_n") or 0)
            if ch.get("_intervals"):
                dur_ints.extend(ch["_intervals"])
            if ch.get("_fmax"):
                fmax = max(fmax, float(ch.get("_fmax")))
            if ch.get("_fmin"):
                fmin = float(ch["_fmin"]) if fmin is None else min(fmin, float(ch["_fmin"]))
            if ch.get("_dmax"):
                dmax = max(dmax, float(ch.get("_dmax")))

        n["_cnt"] = cnt
        n["_vis"] = vis
        n["_vis_file"] = vis_file
        n["_size"] = size
        n["_done_bytes"] = done_bytes
        n["_done_size"] = done_size
        n["_failed_size"] = failed_size
        n["_failed_have"] = failed_have
        n["_run_size"] = run_size
        n["_run_have"] = run_have
        n["_fmax"] = fmax
        n["_fmin"] = fmin
        n["_dmax"] = dmax
        n["size"] = size
        n["done"] = int(done_bytes)
        n["speed"] = speed_sum if speed_known else None
        n["has_active"] = any(int(cnt.get(k) or 0) > 0 for k in
                              ("running", "hashing", "pending", "retrying"))
        n["has_stopped"] = any(int(cnt.get(k) or 0) > 0 for k in
                               ("paused", "failed"))
        n["status"] = _upload_group_status(cnt, group, vis_file)
        n["bar_status"] = "fail" if cnt.get("failed") else "run"
        _hash_state = bool(n["status"] == "hashing" and group not in ("done", "failed"))
        n["hash_state"] = _hash_state
        n["hash_speed"] = None
        n["hash_file_speed"] = hash_speed_sum if hash_active > 0 else None
        n["_hash_file_speed"] = hash_speed_sum
        n["_hash_active"] = hash_active
        n["_hash_size"] = hash_size
        n["_hash_have"] = hash_have
        n["hash_progress"] = (round(hash_have / hash_size * 100.0, 2)
                              if hash_size > 0 else 0.0)
        n["_stage_instant"] = stage_instant
        n["_files_n"] = files_n
        n["_done_files_n"] = done_files_n
        n["_failed_files_n"] = failed_files_n
        n["_intervals"] = dur_ints
        n["duration_sec"] = _union_seconds(dur_ints)
        if group == "done":
            n["bar_progress"] = (round(min(100.0, done_files_n * 100.0 / files_n), 2)
                                 if files_n > 0
                                 else (100.0 if n["status"] == "done" else 0.0))
        else:
            n["bar_progress"] = None
        n["stage"] = "instant" if stage_instant else None
        n["size_hidden"] = _hash_state
        if _hash_state:
            n["size_done"] = None
            n["size_total"] = None
            n["size_mode"] = "hidden"
        elif group == "done":
            n["size_done"] = int(done_size)
            n["size_total"] = int(size) or int(done_size)
            n["size_mode"] = "fraction"
        elif group == "failed":
            n["size_done"] = float(failed_have)
            n["size_total"] = int(failed_size)
            n["size_mode"] = "fraction"
        elif group == "all":
            n["size_done"] = float(done_bytes)
            n["size_total"] = int(size)
            n["size_mode"] = "fraction"
        else:
            n["size_done"] = float(run_have)
            n["size_total"] = int(run_size)
            n["size_mode"] = "fraction"

        if group == "failed":
            n["progress"] = (round(failed_have / failed_size * 100.0, 2)
                             if failed_size > 0 else 0.0)
        elif group == "done":
            n["progress"] = (round((done_size + failed_have) / size * 100.0, 2)
                             if size > 0 else 100.0)
        else:
            n["progress"] = round(done_bytes / size * 100.0, 2) if size > 0 else 0.0

        if n["status"] == "failed":
            n["finished_at"] = fmin or fmax or None
        elif group == "done":
            n["finished_at"] = dmax or None
        else:
            n["finished_at"] = fmax or None
        n["empty"] = False
        n["children"] = dict(sorted(
            n["children"].items(),
            key=lambda kv: (not kv[1]["is_dir"], kv[0])))

    finalize(root)

    # 子标签只裁剪“显示范围”，不重新计算目录进度
    if want is not None:
        def _prune(n):
            if not n.get("is_dir"):
                return
            for k in list(n["children"].keys()):
                ch = n["children"][k]
                _prune(ch)
                if not int(ch.get("_vis") or 0):
                    del n["children"][k]
            n["children"] = dict(sorted(
                n["children"].items(),
                key=lambda kv: (not kv[1]["is_dir"], kv[0])))
        _prune(root)
    # 批次视图：单个顶层目录剥掉与顶层任务行同名的那一层
    if not top and len(root["children"]) == 1:
        only = next(iter(root["children"].values()))
        if only.get("is_dir"):
            return {"batch_id": batch_id, "root": only}
    return {"batch_id": batch_id, "root": root}


_upload_children_cache = {}
_upload_children_lock = threading.Lock()
_upload_children_refreshing = set()
_UPLOAD_CHILDREN_TTL = 3.0


def _invalidate_upload_children():
    with _upload_children_lock:
        _upload_children_cache.clear()


def _refresh_upload_children_async(task_id, rel, group, key):
    with _upload_children_lock:
        if key in _upload_children_refreshing:
            return
        _upload_children_refreshing.add(key)

    def _work():
        try:
            d = _upload_task_children_raw(task_id, [rel or "__root__"], group)
            items = d.get("items") or {}
            with _upload_children_lock:
                _upload_children_cache[key] = (time.time(), items)
                while len(_upload_children_cache) > 500:
                    _upload_children_cache.pop(next(iter(_upload_children_cache)))
        except Exception:
            pass
        finally:
            with _upload_children_lock:
                _upload_children_refreshing.discard(key)

    threading.Thread(target=_work, daemon=True,
                     name="upload-children-refresh").start()


def _upload_children_live_needed() -> bool:
    """校验/上传/秒传等待阶段：树节点走实时查询，每秒刷新速度/进度/阶段。"""
    try:
        with _hash_sched_lock:
            if _hash_sessions:
                return True
    except Exception:
        pass
    try:
        with _upload_stage_lock:
            if _upload_stage:
                return True
    except Exception:
        pass
    try:
        if _upload_active_count() > 0:
            return True
        with _upload_rate_lock:
            if _upload_rate:
                return True
    except Exception:
        pass
    return False


def _upload_children_cached(task_id: int, rel: str, group="running", force=False):
    """按目录缓存直接子项；过期时先返回旧数据，同时后台刷新（避免展开等待）。"""
    rel = (rel or "").strip("/")
    key = (int(task_id), rel, group or "running")
    now = time.time()
    _live = _upload_children_live_needed()
    if not force and not _live:
        with _upload_children_lock:
            ent = _upload_children_cache.get(key)
        if ent:
            if now - ent[0] >= _UPLOAD_CHILDREN_TTL:
                _refresh_upload_children_async(task_id, rel, group, key)
            return ent[1]
    d = _upload_task_children_raw(task_id, [rel or "__root__"], group)
    items = d.get("items") or {}
    with _upload_children_lock:
        _upload_children_cache[key] = (now, items)
        while len(_upload_children_cache) > 500:
            _upload_children_cache.pop(next(iter(_upload_children_cache)))
    return items


def upload_task_children(task_id: int, rels=None, group="running") -> dict:
    """上传树轻量轮询：只返回已展开目录的直接子项状态/进度/速度。"""
    out = {}
    for rel0 in (rels or ["__root__"]):
        rel = "" if rel0 in (None, "", "__root__") else str(rel0).strip("/")
        out.update(_upload_children_cached(task_id, rel, group))
    return {"task_id": task_id, "items": out}


def _upload_task_children_raw(task_id: int, rels=None, group="running") -> dict:
    """上传树直接查库实现；外层用 upload_task_children 做目录级缓存。"""
    from . import db as _db
    t = _db.get_upload_task(task_id)
    if not t:
        return {"items": {}}
    try:
        batch_id = int(t.get("batch_id") or 0)
    except Exception:
        return {"items": {}}
    top = (t.get("rel_path") or "").strip("/")
    base = (top + "/") if top and int(t.get("is_dir") or 0) == 1 else ""
    want = {
        "running": ("running", "pending", "paused", "retrying", "hashing"),
        "done": ("done",),
        "failed": ("failed",),
    }.get(group)
    c = _db.get_conn()
    # 目录分租大小优先读统计表（添加/删除/状态变化时已维护）
    try:
        _ds = {r["rel_path"]: dict(r) for r in c.execute(
            "SELECT rel_path,total_size,running_size,done_size,failed_size "
            "FROM upload_dir_stats WHERE batch_id=?", (batch_id,))}
    except Exception:
        _ds = {}
    out = {}
    seen = set()
    for rel0 in (rels or ["__root__"]):
        rel = "" if rel0 in (None, "", "__root__") else str(rel0).strip("/")
        if rel in seen:
            continue
        seen.add(rel)
        prefix = base + (rel + "/" if rel else "")
        lo, hi = prefix, prefix + "\U0010FFFF"
        rows = c.execute(
            """SELECT seg,
                 MAX(CASE WHEN is_desc=1 OR is_dir=1 THEN 1 ELSE 0 END) is_dir,
                 SUM(CASE WHEN is_desc=0 AND is_dir=1 THEN 1 ELSE 0 END) empty_n,
                 SUM(CASE WHEN is_desc=1 THEN 1 ELSE 0 END) desc_n,
                 SUM(CASE WHEN is_dir=0 THEN 1 ELSE 0 END) leaf_n,
                 SUM(CASE WHEN is_dir=0 THEN file_size ELSE 0 END) total_size,
                 SUM(CASE WHEN is_dir=0 AND status='done' THEN file_size ELSE 0 END) done_size,
                 SUM(CASE WHEN is_dir=0 AND status='failed' THEN file_size ELSE 0 END) failed_size,
                 SUM(CASE WHEN is_dir=0 AND status='failed' THEN file_size*progress/100.0 ELSE 0 END) failed_have,
                 SUM(CASE WHEN is_dir=0 THEN CASE WHEN status='done' THEN file_size ELSE file_size*progress/100.0 END ELSE 0 END) done_bytes,
                 SUM(CASE WHEN is_dir=0 AND status IN ('pending','running','paused','retrying','queueing')
                          THEN file_size ELSE 0 END) running_size,
                 SUM(CASE WHEN is_dir=0 AND status IN ('pending','running','paused','retrying','queueing')
                          THEN file_size*progress/100.0 ELSE 0 END) running_have,
                 SUM(CASE WHEN eff='running' THEN 1 ELSE 0 END) c_running,
                 SUM(CASE WHEN eff='hashing' THEN 1 ELSE 0 END) c_hashing,
                 SUM(CASE WHEN eff='hashing' THEN COALESCE(hash_speed,0) ELSE 0 END) hash_speed_sum,
                 SUM(CASE WHEN is_dir=0 THEN CASE
                       WHEN status='done' OR hash_status='hashed' THEN file_size
                       WHEN hash_status IN ('hashing','paused','failed')
                         THEN file_size*COALESCE(hash_progress,0)/100.0
                       ELSE 0 END ELSE 0 END) hash_have,
                 SUM(CASE WHEN is_dir=0 THEN file_size ELSE 0 END) hash_total,
                 MIN(CASE WHEN is_dir=0 THEN started_at END) min_start,
                 MAX(CASE WHEN is_dir=0 AND status IN ('done','failed')
                               AND started_at IS NOT NULL
                               AND finished_at IS NOT NULL
                          THEN finished_at END) max_fin,
                 MAX(CASE WHEN is_desc=0 AND is_dir=0 THEN started_at END) file_started,
                 SUM(CASE WHEN eff='pending' THEN 1 ELSE 0 END) c_pending,
                 SUM(CASE WHEN eff='paused' THEN 1 ELSE 0 END) c_paused,
                 SUM(CASE WHEN eff='failed' THEN 1 ELSE 0 END) c_failed,
                 SUM(CASE WHEN eff='retrying' THEN 1 ELSE 0 END) c_retrying,
                 SUM(CASE WHEN eff='done' THEN 1 ELSE 0 END) c_done,
                 SUM(CASE WHEN is_dir=0 AND eff='done' THEN 1 ELSE 0 END) c_done_files,
                 SUM(CASE WHEN is_dir=0 AND eff='failed' THEN 1 ELSE 0 END) c_failed_files,
                 MAX(CASE WHEN is_desc=0 AND is_dir=0 THEN eff END) file_eff,
                 MAX(CASE WHEN is_desc=0 AND is_dir=0 THEN id END) file_id,
                 MAX(CASE WHEN is_desc=0 AND is_dir=0 THEN progress END) file_prog,
                 MAX(CASE WHEN is_desc=0 AND is_dir=0 THEN hash_progress END) file_hash_prog,
                 MAX(CASE WHEN is_desc=0 AND is_dir=0 THEN hash_speed END) file_hash_speed,
                 MAX(CASE WHEN is_desc=0 AND is_dir=0 THEN hash_status END) file_hash_status,
                 MAX(CASE WHEN is_desc=0 AND is_dir=0 THEN finished_at END) file_fin,
                 MAX(CASE WHEN is_desc=0 AND is_dir=1 THEN eff END) own_eff,
                 MAX(CASE WHEN is_desc=0 AND is_dir=1 THEN progress END) own_prog,
                 MAX(CASE WHEN is_desc=0 AND is_dir=1 THEN finished_at END) own_fin,
                 MAX(finished_at) max_fin,
                 MAX(CASE WHEN status='done' THEN finished_at END) max_done_fin,
                 MIN(CASE WHEN status='failed' THEN finished_at END) min_failed_fin
               FROM (SELECT rest, rel_path, status, progress, hash_progress, hash_speed,
                            file_size, is_dir, started_at, finished_at, id, hash_status,
                            CASE WHEN instr(rest,'/')>0
                                 THEN substr(rest,1,instr(rest,'/')-1) ELSE rest END seg,
                            CASE WHEN instr(rest,'/')>0 THEN 1 ELSE 0 END is_desc,
                            CASE WHEN COALESCE(is_dir,0)=0 AND status='pending'
                                      AND hash_status='hashing'
                                 THEN 'hashing' ELSE status END eff
                     FROM (SELECT substr(rel_path, ?) rest, rel_path, status,
                                  progress, hash_progress, hash_speed, file_size,
                                  is_dir, started_at, finished_at, id, hash_status
                           FROM upload_files
                           WHERE batch_id=? AND rel_path>=? AND rel_path<?) a) y
               WHERE rest <> ''
               GROUP BY seg""",
            (len(prefix) + 1, batch_id, lo, hi),
        ).fetchall()
        speeds = {}
        if want is None or group == "running":
            for sr in c.execute(
                    """SELECT substr(rel_path, ?) rest, id
                       FROM upload_files
                       WHERE batch_id=? AND rel_path>=? AND rel_path<?
                         AND COALESCE(is_dir,0)=0 AND status='running'""",
                    (len(prefix) + 1, batch_id, lo, hi)):
                _rest = sr["rest"] or ""
                if not _rest:
                    continue
                _seg = _rest.split("/", 1)[0]
                _full = (rel + "/" + _seg) if rel else _seg
                _sp = _upload_speed_for_uid(sr["id"])
                if _sp is not None:
                    speeds[_full] = speeds.get(_full, 0) + _sp
        _now_dur = time.time()
        _abs_pref = ((top + "/" + rel).strip("/") if top else rel.strip("/"))
        _int_by_seg = {}
        try:
            for _ir in _db.list_upload_intervals_prefix(batch_id, _abs_pref):
                _rp = str(_ir.get("rel_path") or "")
                if _abs_pref:
                    if not _rp.startswith(_abs_pref + "/"):
                        continue
                    _rest = _rp[len(_abs_pref) + 1:]
                else:
                    _rest = _rp
                if not _rest:
                    continue
                _seg = _rest.split("/", 1)[0]
                _int_by_seg.setdefault(_seg, []).extend(
                    _upload_file_intervals(_ir, _now_dur))
        except Exception:
            _int_by_seg = {}
        for r in rows:
            seg = r["seg"]
            if not seg:
                continue
            full = (rel + "/" + seg) if rel else seg
            cnt = {
                "running": int(r["c_running"] or 0),
                "hashing": int(r["c_hashing"] or 0),
                "pending": int(r["c_pending"] or 0),
                "paused": int(r["c_paused"] or 0),
                "failed": int(r["c_failed"] or 0),
                "retrying": int(r["c_retrying"] or 0),
                "done": int(r["c_done"] or 0),
            }
            if int(r["is_dir"] or 0):
                leaf_n = int(r["leaf_n"] or 0)
                if want is None:
                    vis = 1
                elif group == "running":
                    vis = (cnt["running"] + cnt["hashing"] + cnt["pending"]
                           + cnt["paused"] + cnt["retrying"])
                elif group == "done":
                    vis = cnt["done"]
                else:
                    vis = cnt["failed"]
                if want is not None and vis <= 0:
                    continue
                empty = (int(r["empty_n"] or 0) > 0
                         and int(r["desc_n"] or 0) == 0 and leaf_n == 0)
                st = _upload_group_status(cnt, group, leaf_n)
                size = int(r["total_size"] or 0)
                _abs_rel = (top + "/" + full) if top else full
                _dsr = _ds.get(_abs_rel)
                _run_size = int(r["running_size"] or 0)
                _done_sz = int(r["done_size"] or 0)
                _fail_sz = int(r["failed_size"] or 0)
                if _dsr:
                    size = int(_dsr.get("total_size") or size)
                    _run_size = int(_dsr.get("running_size") or _run_size)
                    _done_sz = int(_dsr.get("done_size") or _done_sz)
                    _fail_sz = int(_dsr.get("failed_size") or _fail_sz)
                if empty:
                    st = r["own_eff"] or "pending"
                    pct = (100.0 if st == "done"
                           else float(r["own_prog"] or 0))
                    fin = r["own_fin"]
                else:
                    if group == "failed":
                        fs = int(r["failed_size"] or 0)
                        pct = (float(r["failed_have"] or 0) / fs * 100.0
                               if fs > 0 else 0.0)
                    elif group == "done":
                        pct = ((int(r["done_size"] or 0) + float(r["failed_have"] or 0))
                               / size * 100.0 if size > 0 else 100.0)
                    else:
                        pct = (float(r["done_bytes"] or 0) / size * 100.0
                               if size > 0 else
                               (100.0 if st == "done" else 0.0))
                    if group == "failed":
                        fin = r["min_failed_fin"]
                    elif group == "done":
                        fin = r["max_done_fin"]
                    else:
                        fin = r["max_fin"]
                _hash_state = bool(st == "hashing" and group not in ("done", "failed"))
                if _hash_state:
                    _sd, _st, _sm = None, None, "hidden"
                elif group == "done":
                    _sd = int(_done_sz)
                    _st = int(size) or _sd
                    _sm = "fraction"
                elif group == "failed":
                    _sd = float(r["failed_have"] or 0)
                    _st = int(_fail_sz)
                    _sm = "fraction"
                elif group == "all":
                    _sd = float(r["done_bytes"] or 0)
                    _st = int(size)
                    _sm = "fraction"
                else:
                    _sd = float(r["running_have"] or 0)
                    _st = int(_run_size)
                    _sm = "fraction"
                _htot = int(r["hash_total"] or 0)
                _hprog = (round(float(r["hash_have"] or 0) / _htot * 100.0, 2)
                          if _htot > 0 else 0.0)
                _dir_dur = _union_seconds(_int_by_seg.get(seg, []))
                if group == "done":
                    _bn = int(r["c_done_files"] or 0)
                    _bar_pct = (round(min(100.0, _bn * 100.0 / leaf_n), 2)
                                if leaf_n > 0
                                else (100.0 if st == "done" else 0.0))
                else:
                    _bar_pct = None
                out[full] = {
                    "name": seg, "is_dir": True, "size": size,
                    "done": int(r["done_bytes"] or 0),
                    "status": st, "progress": round(pct, 2),
                    "bar_progress": _bar_pct,
                    "duration_sec": _dir_dur,
                    "hash_progress": _hprog,
                    "speed": (None if _hash_state else speeds.get(full)),
                    "hash_speed": None,
                    "hash_file_speed": (float(r["hash_speed_sum"] or 0)
                                        if cnt["hashing"] > 0 else None),
                    "hash_state": _hash_state,
                    "stage": _upload_stage_for_key(batch_id, _abs_rel),
                    "size_done": _sd, "size_total": _st,
                    "size_mode": _sm, "size_hidden": _hash_state,
                    "empty": bool(empty), "finished_at": fin,
                    "has_active": (st in ("running", "pending", "retrying",
                                         "hashing")
                                   if empty else any(cnt[k] > 0 for k in
                                                     ("running", "hashing",
                                                      "pending", "retrying"))),
                    "has_stopped": (st in ("paused", "failed") if empty
                                    else (cnt["paused"] + cnt["failed"] > 0)),
                    "error": None,
                    "bar_status": ("fail" if cnt["failed"] > 0
                                   else ("fail" if st == "failed" else "run")),
                }
            else:
                eff = r["file_eff"] or "pending"
                if want is not None and eff not in want:
                    continue
                fid = int(r["file_id"] or 0)
                _fp = float(r["file_prog"] or 0)
                _hp = float(r["file_hash_prog"] or 0)
                _hs = float(r["file_hash_speed"] or 0)
                _hst = r["file_hash_status"]
                _sd, _st, _sm = _upload_file_size_fields(
                    eff, int(r["total_size"] or 0), _fp, _hp, _hst)
                _fdur = _union_seconds(_int_by_seg.get(seg, []))
                out[full] = {
                    "name": seg, "is_dir": False,
                    "size": int(r["total_size"] or 0),
                    "done": int(r["done_bytes"] or 0),
                    "status": eff, "progress": round(_fp, 2),
                    "duration_sec": _fdur,
                    "hash_progress": _hp,
                    "hash_speed": (_hs if eff == "hashing" else None),
                    "hash_status": _hst,
                    "hash_state": False,
                    "stage": _upload_stage_for_uid(fid),
                    "size_done": _sd, "size_total": _st,
                    "size_mode": _sm, "size_hidden": False,
                    "speed": (_upload_speed_for_uid(fid)
                              if eff == "running" else None),
                    "empty": False, "finished_at": r["file_fin"],
                    "has_active": eff in ("running", "queueing", "pending",
                                          "retrying"),
                    "has_stopped": eff in ("paused", "failed"),
                    "error": None,
                }
    return {"items": out}


def upload_task_dir(task_id: int, rel: str = "", group: str = "running") -> dict:
    """上传树懒加载：只返回某个目录的直接子项（按需展开，不拉整棵树）。"""
    rel = (rel or "").strip("/")
    d = upload_task_children(task_id, [rel or "__root__"], group)
    prefix = (rel + "/") if rel else ""
    children = {}
    for k, v in (d.get("items") or {}).items():
        vv = dict(v)
        name = vv.get("name")
        if not name:
            name = k[len(prefix):] if k.startswith(prefix) else k.rsplit("/", 1)[-1]
        vv["loaded"] = False
        children[name] = vv
    return {"task_id": task_id,
            "root": {"name": "", "is_dir": True, "children": children,
                     "loaded": True}}


def prewarm_upload_dirs(batch_id: int):
    """新批次创建后后台预热顶层目录缓存，让第一次展开直接命中。"""
    try:
        rows = db.list_upload_tasks()
    except Exception:
        return
    for t in rows:
        try:
            if int(t.get("batch_id") or 0) != int(batch_id):
                continue
            if int(t.get("is_dir") or 0) != 1:
                continue
            _upload_children_cached(int(t["id"]), "", "running", force=True)
        except Exception:
            continue


def prewarm_all_upload_dirs():
    """启动后后台预热已有上传任务的顶层目录缓存。"""
    try:
        rows = db.list_upload_tasks()
    except Exception:
        return
    for t in rows:
        try:
            if int(t.get("is_dir") or 0) != 1:
                continue
            _upload_children_cached(int(t["id"]), "", "running", force=True)
        except Exception:
            continue


def upload_task_detail(task_id: int, group=None) -> dict:
    """按 upload_tasks.id 展开上传任务树。"""
    try:
        db.sync_upload_tasks()
    except Exception:
        pass
    t = db.get_upload_task(task_id)
    if not t:
        return {"batch_id": None, "root": {"name": "", "is_dir": True,
                                           "children": {}, "size": 0, "done": 0,
                                           "status": "done", "progress": 0.0}}
    return upload_batch_detail(int(t["batch_id"]), top=t.get("rel_path"),
                               group=group)


# ---------- 下载批次视图（目录树聚合） ----------
def _folder_view_aggs(folder_ids, active_gids, speed_map):
    """SQL 聚合文件夹子项，返回 {pid: {计数/字节/速度/活跃数}}。"""
    out = {}
    ids = [int(x) for x in (folder_ids or [])]
    if not ids:
        return out
    c = db.get_conn()
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        ph = ",".join("?" * len(chunk))
        rows = c.execute(
            "SELECT pid, COUNT(*) total,"
            " SUM(CASE WHEN st='done' THEN 1 ELSE 0 END) c_done,"
            " SUM(CASE WHEN st='failed' THEN 1 ELSE 0 END) c_failed,"
            " SUM(CASE WHEN st='running' THEN 1 ELSE 0 END) c_running,"
            " SUM(CASE WHEN st='queueing' THEN 1 ELSE 0 END) c_queueing,"
            " SUM(CASE WHEN st='pending' THEN 1 ELSE 0 END) c_pending,"
            " SUM(CASE WHEN st='paused' THEN 1 ELSE 0 END) c_paused,"
            " SUM(CASE WHEN st='retrying' THEN 1 ELSE 0 END) c_retrying,"
            " COALESCE(SUM(file_size),0) total_size,"
            " COALESCE(SUM(CASE WHEN st='failed' THEN file_size ELSE 0 END),0) failed_size,"
            " COALESCE(SUM(CASE WHEN st='done' THEN file_size ELSE 0 END),0) done_size,"
            " COALESCE(SUM(CASE WHEN st='done' THEN file_size "
            "               ELSE file_size*prog/100.0 END),0) running_have,"
            " COALESCE(SUM(CASE WHEN st='failed' THEN file_size*prog/100.0 "
            "               ELSE 0 END),0) failed_have,"
            " MAX(CASE WHEN st='done' THEN fin END) max_finished,"
            " MIN(CASE WHEN st='failed' THEN fin END) max_failed_finished"
            " FROM ("
            "   SELECT f.parent_task_id pid, f.file_size,"
            "          CASE WHEN COALESCE(f.is_dir,0)=1 "
            "               THEN COALESCE(f.status,'pending') "
            "               ELSE COALESCE(t.status,f.status,'pending') END st,"
            "          COALESCE(t.progress,0) prog,"
            "          COALESCE(t.finished_at, f.finished_at) AS fin"
            "   FROM download_files f"
            "   LEFT JOIN download_tasks t ON t.id=f.task_id"
            "   WHERE f.parent_task_id IN (" + ph + ")"
            "     AND (COALESCE(f.is_dir,0)=1 OR t.id IS NOT NULL)"
            " ) x GROUP BY pid", chunk)
        for r in rows:
            out[int(r["pid"])] = {
                "total": int(r["total"] or 0),
                "c_done": int(r["c_done"] or 0),
                "c_failed": int(r["c_failed"] or 0),
                "c_running": int(r["c_running"] or 0),
                "c_queueing": int(r["c_queueing"] or 0),
                "c_pending": int(r["c_pending"] or 0),
                "c_paused": int(r["c_paused"] or 0),
                "c_retrying": int(r["c_retrying"] or 0),
                "total_size": int(r["total_size"] or 0),
                "failed_size": int(r["failed_size"] or 0),
                "done_size": int(r["done_size"] or 0),
                "running_have": float(r["running_have"] or 0),
                "failed_have": float(r["failed_have"] or 0),
                "finished_at": int(r["max_finished"] or 0),
                "failed_finished_at": int(r["max_failed_finished"] or 0),
                "speed": 0, "active": 0,
            }
        # 速度与 active 计数：只查 running/queueing（数量很少）
        speed_rows = c.execute(
            "SELECT f.parent_task_id pid, f.target_dir, f.file_name,"
            " t.gid, t.status"
            " FROM download_files f JOIN download_tasks t ON t.id=f.task_id"
            " WHERE f.parent_task_id IN (" + ph + ")"
            "   AND t.status IN ('running','queueing')", chunk)
        for r in speed_rows:
            pid = int(r["pid"])
            a = out.get(pid)
            if not a:
                continue
            p = str(Path(r["target_dir"] or "") / (r["file_name"] or ""))
            a["speed"] += int(speed_map.get(p, 0) or 0)
            if r["status"] == "running" and r["gid"] in active_gids:
                a["active"] += 1
    return out


_FS_COLS = {
    "running": "c_running", "queueing": "c_queueing", "pending": "c_pending",
    "paused": "c_paused", "retrying": "c_retrying", "done": "c_done",
    "failed": "c_failed",
}


def _fs_paths(rel):
    rel = (rel or "").strip("/")
    out = [""]
    segs = [x for x in rel.split("/") if x]
    for i in range(1, len(segs) + 1):
        out.append("/".join(segs[:i]))
    return out


def _fs_parent(rel):
    rel = (rel or "").strip("/")
    return rel.rsplit("/", 1)[0] if "/" in rel else ""


def _rebuild_folder_status(root_id):
    """按当前 download_files/download_tasks 重建某顶层目录的状态/字节计数。"""
    parent = db.get_task(root_id) or {}
    if int(parent.get("is_dir") or 0) != 1:
        return
    pname = (parent.get("file_name") or "").strip("/")
    c = db.get_conn()
    counts = {}

    def add(rel, status, size=0, dl=0):
        col = _FS_COLS.get(status)
        if not col:
            return
        d = counts.setdefault(rel, {"total": 0, "dl": {}, "failed_size": 0})
        d.setdefault(status, 0)
        d[status] += 1
        size = int(size or 0)
        if size:
            d["total"] += size
            d["dl"][status] = d["dl"].get(status, 0) + int(dl or 0)
            if status == "failed":
                d["failed_size"] += size

    try:
        rows = c.execute(
            "SELECT f.rel_path, f.is_dir, f.file_size, f.status AS fst, "
            "t.status AS tst, COALESCE(t.progress,0) AS tprog, t.id AS tid "
            "FROM download_files f LEFT JOIN download_tasks t ON t.id=f.task_id "
            "WHERE f.parent_task_id=?", (root_id,))
        for r in rows:
            rp = (r["rel_path"] or "").replace("\\", "/").strip("/")
            if pname and (rp == pname or rp.startswith(pname + "/")):
                rel = rp[len(pname):].lstrip("/")
            else:
                rel = rp
            if int(r["is_dir"] or 0) == 1:
                st = r["fst"] or "pending"
                for p in _fs_paths(rel):
                    add(p, st)
            else:
                if r["tid"] is None:
                    continue
                st = r["tst"] or r["fst"] or "pending"
                size = int(r["file_size"] or 0)
                dl = size if st == "done" else size * float(r["tprog"] or 0) / 100.0
                d = rel.rsplit("/", 1)[0] if "/" in rel else ""
                for p in _fs_paths(d):
                    add(p, st, size, dl)
    except Exception:
        return
    counts.setdefault("", {"total": 0, "dl": {}, "failed_size": 0})
    try:
        with db._LOCK:
            c.execute("DELETE FROM folder_status WHERE task_id=?", (root_id,))
            vals = []
            for rel, d in counts.items():
                dl = d.get("dl") or {}
                vals.append((
                    root_id, rel, _fs_parent(rel),
                    int(d.get("running", 0)), int(d.get("queueing", 0)),
                    int(d.get("pending", 0)), int(d.get("paused", 0)),
                    int(d.get("retrying", 0)), int(d.get("done", 0)),
                    int(d.get("failed", 0)),
                    int(d.get("total", 0)), int(d.get("failed_size", 0)),
                    int(dl.get("done", 0)), int(dl.get("failed", 0)),
                    int(dl.get("running", 0)), int(dl.get("queueing", 0)),
                    int(dl.get("pending", 0)), int(dl.get("paused", 0)),
                    int(dl.get("retrying", 0)),
                ))
            c.executemany(
                "INSERT INTO folder_status(task_id,rel_dir,parent_rel,"
                "c_running,c_queueing,c_pending,c_paused,c_retrying,c_done,c_failed,"
                "total_size,size_failed,dl_done,dl_failed,dl_running,dl_queueing,"
                "dl_pending,dl_paused,dl_retrying) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", vals)
            c.commit()
    except Exception:
        pass


def _note_task_status(task, new_status, new_progress=None):
    """增量更新文件任务状态/进度对各级目录计数和字节的影响。"""
    try:
        with db._LOCK:
            if int(task.get("is_dir") or 0) == 1:
                return
            root = task.get("parent_task_id")
            if not root:
                return
            old = task.get("status") or "pending"
            new = new_status or "pending"
            if old not in _FS_COLS or new not in _FS_COLS:
                return
            old_prog = 100.0 if old == "done" else float(task.get("progress") or 0)
            if new == "done":
                new_prog = 100.0
            elif new_progress is None:
                new_prog = old_prog
            else:
                new_prog = float(new_progress or 0)
            old_prog = max(0.0, min(100.0, old_prog))
            new_prog = max(0.0, min(100.0, new_prog))
            size = int(task.get("file_size") or 0)
            old_dl = size if old == "done" else int(size * old_prog / 100.0)
            new_dl = size if new == "done" else int(size * new_prog / 100.0)
            if old == new and old_dl == new_dl:
                return
            c = db.get_conn()
            f = c.execute("SELECT rel_path FROM download_files WHERE task_id=? LIMIT 1",
                          (task["id"],)).fetchone()
            if not f:
                return
            parent = db.get_task(root) or {}
            pname = (parent.get("file_name") or "").strip("/")
            rp = (f["rel_path"] or "").replace("\\", "/").strip("/")
            if pname and (rp == pname or rp.startswith(pname + "/")):
                rel = rp[len(pname):].lstrip("/")
            else:
                rel = rp
            d = rel.rsplit("/", 1)[0] if "/" in rel else ""
            oc = _FS_COLS[old]
            nc = _FS_COLS[new]
            miss = False
            for p in _fs_paths(d):
                sets = []
                vals = []
                if old != new:
                    sets.append(f"{oc}=MAX({oc}-1,0)")
                    sets.append(f"{nc}={nc}+1")
                    if old == "failed":
                        sets.append("size_failed=MAX(size_failed-?,0)")
                        vals.append(size)
                    if new == "failed":
                        sets.append("size_failed=size_failed+?")
                        vals.append(size)
                    if old_dl:
                        sets.append(f"dl_{old}=MAX(dl_{old}-?,0)")
                        vals.append(old_dl)
                    if new_dl:
                        sets.append(f"dl_{new}=dl_{new}+?")
                        vals.append(new_dl)
                else:
                    delta = new_dl - old_dl
                    if delta:
                        sets.append(f"dl_{new}=MAX(dl_{new}+?,0)")
                        vals.append(delta)
                if not sets:
                    continue
                cur = c.execute(
                    "UPDATE folder_status SET " + ", ".join(sets)
                    + " WHERE task_id=? AND rel_dir=?", vals + [root, p])
                if cur.rowcount == 0:
                    miss = True
            if miss:
                _rebuild_folder_status(root)
            else:
                c.commit()
    except Exception:
        pass


def _rebuild_status_for_task(task_id):
    t = db.get_task(task_id)
    if not t:
        return
    root = t.get("parent_task_id") or t.get("id")
    _rebuild_folder_status(root)


def _cleanup_orphan_files():
    """清理指向不存在任务的 download_files 明细（孤儿/跨父残留）。"""
    try:
        c = db.get_conn()
        orphans = list(c.execute(
            "SELECT f.id,f.task_id,f.parent_task_id,f.is_dir,f.file_size,"
            "f.rel_path FROM download_files f "
            "LEFT JOIN download_tasks t ON t.id=f.task_id "
            "WHERE f.task_id IS NOT NULL AND t.id IS NULL"))
        invalid = list(c.execute(
            "SELECT id,parent_task_id,is_dir,file_size,rel_path "
            "FROM download_files WHERE task_id IS NULL AND is_dir=0"))
        cross = list(c.execute(
            "SELECT f.id,f.task_id,f.parent_task_id,f.is_dir,f.file_size,"
            "f.rel_path FROM download_files f "
            "JOIN download_tasks t ON t.id=f.task_id "
            "WHERE f.parent_task_id IS NOT NULL AND t.parent_task_id IS NOT NULL "
            "AND f.parent_task_id<>t.parent_task_id"))
        ids = []
        parents = set()
        for r in orphans:
            if not int(r["is_dir"] or 0):
                try:
                    _stats_note_leaf_deleted(r["task_id"], "never")
                except Exception:
                    pass
            ids.append(r["id"])
            if r["parent_task_id"]:
                parents.add(int(r["parent_task_id"]))
        for r in invalid:
            ids.append(r["id"])
            if r["parent_task_id"]:
                parents.add(int(r["parent_task_id"]))
        for r in cross:
            ids.append(r["id"])
            if r["parent_task_id"]:
                parents.add(int(r["parent_task_id"]))
        if ids:
            db.delete_download_files(ids)
            for pid in parents:
                if db.get_task(pid):
                    try:
                        _rebuild_folder_status(pid)
                    except Exception:
                        pass
            _log.warning("[cleanup] 清理孤儿/异常明细 %d 条", len(ids))
        # 任务已不存在，对应的进度/状态账本也一并删掉
        try:
            c.execute("DELETE FROM folder_stats WHERE task_id NOT IN "
                      "(SELECT id FROM download_tasks)")
            c.execute("DELETE FROM folder_status WHERE task_id NOT IN "
                      "(SELECT id FROM download_tasks)")
            c.commit()
        except Exception:
            pass
    except Exception as e:
        _log.warning("[cleanup] 孤儿明细清理失败: %s", e)


def _backfill_all_folder_status():
    for t in db.list_tasks(status=None, limit=1000000):
        if int(t.get("is_dir") or 0) == 1 and not t.get("parent_task_id"):
            try:
                _rebuild_folder_status(t["id"])
            except Exception:
                pass


def _fs_status(counts, group):
    active = (int(counts.get("c_running") or 0) + int(counts.get("c_queueing") or 0)
              + int(counts.get("c_pending") or 0) + int(counts.get("c_retrying") or 0))
    stopped = int(counts.get("c_paused") or 0) + int(counts.get("c_failed") or 0)
    if group == "running":
        if active > 0:
            if counts.get("c_running"):
                st = "running"
            elif counts.get("c_queueing"):
                st = "queueing"
            elif counts.get("c_retrying"):
                st = "retrying"
            else:
                st = "pending"
        elif counts.get("c_paused"):
            st = "paused"
        elif counts.get("c_failed"):
            st = "failed"
        elif counts.get("c_done"):
            st = "done"
        else:
            st = "pending"
    elif group == "done":
        st = "done"
    elif group == "failed":
        st = "failed"
    elif group == "all":
        if counts.get("c_failed"):
            st = "failed"
        elif active > 0:
            if counts.get("c_running"):
                st = "running"
            elif counts.get("c_queueing"):
                st = "queueing"
            elif counts.get("c_retrying"):
                st = "retrying"
            else:
                st = "pending"
        elif counts.get("c_paused"):
            st = "paused"
        elif counts.get("c_done"):
            st = "done"
        else:
            st = "pending"
    else:
        st = "done" if counts.get("c_done") else "pending"
    return st, active > 0, stopped > 0


def _fs_progress(row, stat, group):
    # 有账本时用建任务总大小（保留“已完成删记录”的字节），否则用当前文件总大小
    total = int((stat or {}).get("total_size") or row.get("total_size") or 0)
    removed = int((stat or {}).get("removed_size") or 0)
    done_del = int((stat or {}).get("done_deleted_bytes") or 0)
    dl_all = sum(int(row.get(k) or 0) for k in (
        "dl_done", "dl_failed", "dl_running", "dl_queueing",
        "dl_pending", "dl_paused", "dl_retrying"))
    if group == "failed":
        num = int(row.get("dl_failed") or 0)
        den = int(row.get("size_failed") or 0)
    elif group == "done":
        num = int(row.get("dl_done") or 0) + int(row.get("dl_failed") or 0) + done_del
        den = total - removed
    else:
        num = dl_all + done_del
        den = total - removed
    if den <= 0:
        return 100.0 if group == "done" and row.get("c_done") else 0.0
    return round(max(0.0, min(100.0, num / den * 100.0)), 2)


def task_dir_colors(task_id, group, rels):
    """只返回可见行的状态（颜色/按钮），O(rows)，不扫描子文件。"""
    try:
        arr = json.loads(rels) if rels else []
        arr = [str(x).strip().strip("/") for x in arr][:200]
    except Exception:
        arr = []
    if not arr:
        return {"task_id": task_id, "items": {}}
    parent = db.get_task(task_id) or {}
    pname = (parent.get("file_name") or "").strip("/")
    c = db.get_conn()
    items = {}
    ph = ",".join("?" * len(arr))
    fs = {}
    for r in c.execute(
            "SELECT * FROM folder_status WHERE task_id=? AND rel_dir IN (" + ph + ")",
            [task_id] + arr):
        fs[r["rel_dir"]] = dict(r)
    stats = {}
    try:
        for r in c.execute(
                "SELECT rel_dir,total_size,removed_size,done_deleted_bytes "
                "FROM folder_stats WHERE task_id=? AND rel_dir IN (" + ph + ")",
                [task_id] + arr):
            stats[r["rel_dir"]] = dict(r)
    except Exception:
        stats = {}
    for rel in arr:
        if rel in fs:
            st, ha, hs = _fs_status(fs[rel], group)
            items[rel] = {"status": st, "is_dir": True,
                          "progress": _fs_progress(fs[rel], stats.get(rel), group),
                          "has_active": ha, "has_stopped": hs,
                          "bar_status": ("fail" if int(fs[rel].get("c_failed") or 0) > 0
                                         else "run")}
    # 文件行：按 rel_path 精确查任务状态
    want_files = [x for x in arr if x not in fs]
    if want_files:
        full = [(pname + "/" + x) if pname else x for x in want_files]
        ph2 = ",".join("?" * len(full))
        for r in c.execute(
                "SELECT f.rel_path, t.status FROM download_files f "
                "LEFT JOIN download_tasks t ON t.id=f.task_id "
                "WHERE f.parent_task_id=? AND f.rel_path IN (" + ph2 + ")",
                [task_id] + full):
            rp = r["rel_path"] or ""
            if pname and rp.startswith(pname + "/"):
                rel = rp[len(pname) + 1:]
            else:
                rel = rp
            st = r["status"] or "pending"
            items[rel] = {"status": st, "is_dir": False,
                          "has_active": st in ("running", "queueing", "pending", "retrying"),
                          "has_stopped": st in ("paused", "failed")}
    return {"task_id": task_id, "items": items}


def _top_level_page(c, group, page, page_size, drive=None):
    """SQL 分页取顶层任务（10 万级），返回 rows,total,pages,page,stats。"""
    page_size = max(1, min(500, int(page_size or 15)))
    want = {"running": ("running", "queueing", "retrying", "pending", "paused"),
            "done": ("done",),
            "failed": ("failed",)}.get(group)
    kind = "t.kind='download' AND t.parent_task_id IS NULL"
    dcond = " AND t.drive=?" if drive else ""
    hcond = " AND COALESCE(t.hold,0)=0 AND COALESCE(t.origin,'')<>'transfer'"
    if not want:
        file_where = "t.is_dir=0" + dcond + hcond
        folder_where = "t.is_dir=1" + dcond + hcond
    else:
        ph = ",".join("?" * len(want))
        file_where = "t.is_dir=0 AND t.status IN (" + ph + ")" + dcond + hcond
        child = ("(CASE WHEN COALESCE(f.is_dir,0)=1 "
                 "THEN COALESCE(f.status,'pending') "
                 "ELSE COALESCE(ct.status,'pending') END) IN (" + ph + ")")
        folder_where = (
            "t.is_dir=1 AND ("
            "EXISTS(SELECT 1 FROM download_files f "
            "LEFT JOIN download_tasks ct ON ct.id=f.task_id "
            "WHERE f.parent_task_id=t.id AND " + child + ")"
            " OR (NOT EXISTS(SELECT 1 FROM download_files f2 "
            "WHERE f2.parent_task_id=t.id) AND t.status IN (" + ph + "))"
            ")" + dcond + hcond)
    p_drive = [drive] if drive else []
    if want:
        p_file = list(want) + p_drive
        p_folder = list(want) + list(want) + p_drive
        n_files = c.execute("SELECT COUNT(*) FROM download_tasks t WHERE "
                            + kind + " AND " + file_where, p_file).fetchone()[0]
        n_dirs = c.execute("SELECT COUNT(*) FROM download_tasks t WHERE "
                           + kind + " AND " + folder_where,
                           p_folder).fetchone()[0]
    else:
        p_file = list(p_drive)
        p_folder = list(p_drive)
        n_files = c.execute("SELECT COUNT(*) FROM download_tasks t WHERE "
                            + kind + " AND " + file_where, p_file).fetchone()[0]
        n_dirs = c.execute("SELECT COUNT(*) FROM download_tasks t WHERE "
                           + kind + " AND " + folder_where, p_folder).fetchone()[0]
    total = int(n_files) + int(n_dirs)
    pages = max(1, (total + page_size - 1) // page_size)
    page = max(1, min(int(page or 1), pages))
    offset = (page - 1) * page_size
    sql = ("SELECT * FROM ("
           "SELECT t.* FROM download_tasks t WHERE " + kind + " AND " + file_where +
           " UNION ALL "
           "SELECT t.* FROM download_tasks t WHERE " + kind + " AND " + folder_where +
           ") ORDER BY id ASC LIMIT ? OFFSET ?")
    vals = p_file + p_folder + [page_size, offset]
    rows = [dict(r) for r in c.execute(sql, vals)]

    st = {"running": 0, "done": 0, "failed": 0, "total": 0}
    _p = [drive] if drive else []
    _fq = ("SELECT status,COUNT(*) n FROM download_tasks "
           "WHERE kind='download' AND is_dir=0 AND COALESCE(hold,0)=0 "
           "AND COALESCE(origin,'')<>'transfer'" +
           (" AND drive=?" if drive else "") + " GROUP BY status")
    for r in c.execute(_fq, _p):
        s0 = r["status"]; n0 = int(r["n"] or 0)
        st["total"] += n0
        if s0 in ("running", "queueing", "retrying", "pending", "paused"):
            st["running"] += n0
        elif s0 == "done":
            st["done"] += n0
        elif s0 == "failed":
            st["failed"] += n0
    _dq = ("SELECT f.status,COUNT(*) n FROM download_files f "
           "JOIN download_tasks t ON t.id=f.parent_task_id "
           "WHERE f.is_dir=1 AND COALESCE(t.hold,0)=0 "
           "AND COALESCE(t.origin,'')<>'transfer'" +
           (" AND f.drive=?" if drive else "") + " GROUP BY f.status")
    for r in c.execute(_dq, _p):
        s0 = r["status"]; n0 = int(r["n"] or 0)
        st["total"] += n0
        if s0 in ("running", "queueing", "retrying", "pending", "paused"):
            st["running"] += n0
        elif s0 == "done":
            st["done"] += n0
        elif s0 == "failed":
            st["failed"] += n0
    return rows, total, pages, page, st


def _download_view(group="running", page=1, page_size=15, drive=None) -> dict:
    """下载任务视图：一条任务 = 列表里的一行（不再有批次层）

    文件夹任务（is_dir=1）：状态/进度由它下面的文件明细聚合
    文件任务：直接用自身状态
    """
    from . import db as _db
    counts = {"running": 0, "done": 0, "failed": 0, "total": 0}
    items = []

    # aria2 调用只做一次：同时得到 active gid 集合与速度。
    # RPC 抖动时 strict 会抛异常——此时不能把「读不到」当成「没有 active」，
    # 否则整个列表会瞬间变成排队、速度清零。
    try:
        _active_list = aria2.list_active(strict=True) or []
        _aria_ok = True
    except Exception:
        _active_list = []
        _aria_ok = False
    _active_gids = set()
    _active_paths = set()
    for _en in _active_list:
        _g = _en.get("gid")
        if _g:
            _active_gids.add(_g)
        _p = aria2.path_of(_en)
        if _p:
            _active_paths.add(_p)
    # 速度统一用平滑表，只保留 active 路径
    if _aria_ok:
        _live_speed_prune(_active_paths)
    _speed_map_all = _aria2_speed_map()

    try:
        c = _db.get_conn()
        rows, total, pages, page, counts = _top_level_page(
            c, group, page, page_size, drive)
        _dir_rows = [r for r in rows if int(r.get("is_dir") or 0) == 1]
        _pids = [r["id"] for r in _dir_rows]
        _agg_map = _folder_view_aggs(_pids, _active_gids, _speed_map_all)
        try:
            _stats_map = db.folder_stats_all(_pids)
        except Exception:
            _stats_map = {}
    except Exception:
        rows = []
        total = 0
        pages = 1
        page = 1
        counts = {"running": 0, "done": 0, "failed": 0, "total": 0}
        _agg_map = {}
        _stats_map = {}

    for r in rows:
        raw_status = r.get("status") or "pending"

        # ---- 文件夹任务：SQL 聚合子文件（不加载全部明细） ----
        if int(r.get("is_dir") or 0) == 1:
            _sf = _scan_failed_of(r)
            _sf_count = len(_sf)
            _retry_count = int(r.get("scan_retry_count") or 0)
            a = _agg_map.get(r["id"])
            if not a or int(a.get("total") or 0) <= 0:
                # 空目录任务：直接用自身状态
                _bar = ("fail" if raw_status == "failed" and _sf_count <= 0
                        else ("scan" if _sf_count > 0 else "run"))
                items.append({
                    "id": r["id"], "kind": "download",
                    "file_name": r["file_name"], "drive": r["drive"],
                    "is_dir": True, "status": raw_status,
                    "progress": float(r.get("progress") or 0),
                    "speed": 0, "file_size": 0, "downloaded": 0,
                    "size_done": 0, "size_total": 0, "size_mode": "total",
                    "error": r.get("error"), "files_total": 0,
                    "finished_at": r.get("finished_at"),
                    "counts": {raw_status: 1},
                    "has_done": raw_status == "done",
                    "has_failed": raw_status == "failed",
                    "has_live": raw_status in ("running", "pending", "paused"),
                    "has_active": raw_status in ("running", "queueing", "pending", "retrying"),
                    "has_stopped": raw_status in ("paused", "failed"),
                    "scan_failed_count": _sf_count,
                    "scan_retry_count": _retry_count,
                    "bar_status": _bar,
                })
                continue

            tst = {
                "done": int(a.get("c_done") or 0),
                "failed": int(a.get("c_failed") or 0),
                "running": int(a.get("c_running") or 0),
                "pending": int(a.get("c_pending") or 0),
                "paused": int(a.get("c_paused") or 0),
            }
            if a.get("c_queueing"):
                tst["queueing"] = int(a["c_queueing"])
            if a.get("c_retrying"):
                tst["retrying"] = int(a["c_retrying"])

            if group == "failed":
                tsz = int(a.get("failed_size") or 0)
                tdone = float(a.get("failed_have") or 0)
            elif group == "done":
                tsz = int(a.get("total_size") or 0)
                tdone = float(a.get("done_size") or 0) + float(a.get("failed_have") or 0)
            elif group == "all":
                tsz = int(a.get("total_size") or 0)
                tdone = float(a.get("running_have") or 0)
            else:
                tsz = int(a.get("total_size") or 0)
                tdone = float(a.get("running_have") or 0)

            tspeed = int(a.get("speed") or 0)
            _trunning_active = int(a.get("active") or 0)
            tprog = round(tdone / tsz * 100, 2) if tsz else 0.0
            _stat_root = (_stats_map.get(r["id"]) or {}).get("")
            if _stat_root and group in ("running", "done", "all"):
                _sp = _stats_progress(_stat_root, tdone, group)
                if _sp is not None:
                    tprog = round(_sp, 2)

            if _trunning_active > 0:
                tstatus = "running"
            elif tst.get("running"):
                tstatus = "queueing"
            elif tst.get("pending"):
                tstatus = "pending"
            elif tst.get("paused"):
                tstatus = "paused"
            elif tst.get("failed"):
                tstatus = "failed"
            elif tst.get("done"):
                tstatus = "done"
            else:
                tstatus = "pending"

            if group == "failed":
                _fin = (a.get("failed_finished_at")
                        if tst.get("failed", 0) > 0 else None)
            else:
                # 已完成标签：只要目录里有 done 子项就显示最大完成时间；
                # 即使同目录还有 paused/failed 子项，也不该把空子目录的时间藏掉。
                _fin = (a.get("finished_at")
                        if tst.get("done", 0) > 0 else None)
            items.append({
                "id": r["id"], "kind": "download",
                "file_name": r["file_name"], "drive": r["drive"],
                "is_dir": True, "status": tstatus, "progress": tprog,
                "speed": tspeed, "file_size": tsz, "downloaded": tdone,
                "size_done": tdone, "size_total": tsz, "size_mode": "fraction",
                "error": None, "files_total": int(a.get("total") or 0),
                "finished_at": _fin,
                "counts": tst,
                "has_done": tst.get("done", 0) > 0,
                "has_failed": tst.get("failed", 0) > 0,
                "has_live": (tst.get("running", 0) + tst.get("pending", 0)
                             + tst.get("paused", 0)) > 0,
                "has_active": (tst.get("running", 0) + tst.get("queueing", 0)
                               + tst.get("pending", 0) + tst.get("retrying", 0)) > 0,
                "has_stopped": (tst.get("paused", 0) + tst.get("failed", 0)) > 0,
                "scan_failed_count": _sf_count,
                "scan_retry_count": _retry_count,
                "bar_status": ("fail" if tst.get("failed", 0) > 0
                               else ("scan" if _sf_count > 0 else "run")),
            })
            continue

        # ---- 普通文件任务 ----
        sz = int(r.get("file_size") or 0)
        prog = float(r.get("progress") or 0)
        _p_full = ""
        if r.get("target_dir") and r.get("file_name"):
            _p_full = str(Path(r["target_dir"]) / r["file_name"])
        # 速度与顶部总速度同源（同一个平滑快照）
        _disp_status = raw_status
        _disp_speed = int(_speed_map_all.get(_p_full, 0)) if _p_full else 0
        # 夸克分块下载（gid=qdl:<id>）不在 aria2 队列里，不能按 aria2 active 判断；
        # 否则正在下载的分块任务会被误显示为「队列中」且速度为 0。
        _is_qdl = str(r.get("gid") or "").startswith("qdl:")
        if (_aria_ok and raw_status == "running" and r.get("gid")
                and not _is_qdl and r["gid"] not in _active_gids):
            _disp_status = "queueing"
            _disp_speed = 0
        if _disp_status not in ("running", "queueing"):
            _disp_speed = 0
        items.append({
            "id": r["id"],
            "kind": "download",
            "file_name": r["file_name"],
            "drive": r["drive"],
            "is_dir": False,
            "status": _disp_status,
            "progress": prog,
            "speed": _disp_speed,
            "file_size": sz,
            "downloaded": int(r.get("downloaded") or 0),
            "size_done": int(r.get("downloaded") or 0),
            "size_total": sz, "size_mode": "fraction",
            "error": r.get("error"),
            "finished_at": r.get("finished_at"),
            "files_total": 1,
            "counts": {_disp_status: 1},
            "has_done": _disp_status == "done",
            "has_failed": _disp_status == "failed",
            "has_live": _disp_status in ("running", "pending", "paused", "queueing"),
        })

    # 文件夹行在「已完成/失败」标签下按标签语义显示状态
    if group in ("done", "failed"):
        for x in items:
            if x.get("is_dir"):
                x["status"] = group

    _settings = _settings_payload()
    try:
        # 用同一份速度快照计算总速度，保证「顶部总速度 = 各行速度之和」
        _settings["net"]["download_speed"] = sum(_speed_map_all.values())
        _settings["net"]["download_speed_by_drive"] = _sum_speed_by_drive(_speed_map_all)
    except Exception:
        pass
    return {"tasks": items, "total": total,
            "pages": pages, "page": page, "page_size": page_size,
            "stats": counts, "stats_all": counts,
            "settings": _settings}


def _dir_finished(fs_counts, name, row, max_finished,
                  max_failed_finished=0, group="running"):
    """目录完成/失败时间：done 标签取完成时间，failed 取失败时间。"""
    fc = fs_counts.get(name) if isinstance(fs_counts, dict) else None
    if fc:
        done = int(fc.get("c_done") or 0)
        failed = int(fc.get("c_failed") or 0)
    else:
        done = int(row.get("c_done") or 0)
        failed = int(row.get("c_failed") or 0)
    if group == "failed":
        return max_failed_finished if failed > 0 else 0
    return max_finished if done > 0 else 0


def directory_children(task_id: int, rel: str = "", group: str = "running", include_done: bool = False) -> dict:
    """只返回某个目录的直接子项（懒加载树）。

    目录节点带聚合后的状态/进度/大小，children 为空且 loaded=False；
    前端展开时再按 rel 拉下一层。返回字段与旧树节点兼容。
    """
    from . import db as _db
    parent = _db.get_task(task_id) or {}
    pname = (parent.get("file_name") or "").strip("/")
    rel = (rel or "").strip("/")
    prefix = pname + "/" if pname else ""
    if rel:
        prefix = (prefix + rel + "/") if prefix else (rel + "/")
    _want = {
        "running": ("running", "queueing", "pending", "paused", "retrying"),
        "done": ("done",),
        "failed": ("failed",),
    }.get(group)
    want_sql = ""
    file_want_sql = ""
    want_vals = []
    if _want:
        want_sql = " AND st IN (" + ",".join("?" * len(_want)) + ")"
        file_want_sql = " AND task_status IN (" + ",".join("?" * len(_want)) + ")"
        if include_done and group == "running":
            file_want_sql = (" AND (task_status IN ("
                             + ",".join("?" * len(_want))
                             + ") OR task_status='done')")
        want_vals = list(_want)

    c = _db.get_conn()
    _speed_map = _aria2_speed_map()
    try:
        _stats = _db.folder_stats_rows(task_id)
    except Exception:
        _stats = {}
    start = len(prefix) + 1
    base_cond = "f.parent_task_id=?"
    base_vals = [task_id]
    if prefix:
        base_cond += " AND f.rel_path>=? AND f.rel_path<?"
        base_vals += [prefix, prefix + "\U0010FFFF"]
    sub = (
        "SELECT f.rel_path, f.file_name, f.file_size, f.is_dir, f.task_id,"
        " f.target_dir, COALESCE(f.status,'pending') fst,"
        " COALESCE(t.status,f.status,'pending') tst,"
        " COALESCE(t.progress,0) prog, t.error, t.gid, t.status tstatus,"
        " t.id AS tid, COALESCE(t.finished_at, f.finished_at) AS fin,"
        " substr(f.rel_path, ?) rest"
        " FROM download_files f LEFT JOIN download_tasks t ON t.id=f.task_id"
        " WHERE " + base_cond + ""
    )
    # 统一状态：空目录取 f.status，其余取 task.status
    eff = ("CASE WHEN instr(rest,'/')=0 AND COALESCE(is_dir,0)=1 "
           "THEN fst ELSE tst END")
    # 目录进度用「全部子文件」聚合（显示哪些子项仍按 group 过滤）
    all_prog = {}
    try:
        if group == "failed":
            num_expr = "CASE WHEN st='failed' THEN file_size*prog/100.0 ELSE 0 END"
            den_expr = "CASE WHEN st='failed' THEN file_size ELSE 0 END"
        elif group == "done":
            num_expr = ("CASE WHEN st='done' THEN file_size "
                        "WHEN st='failed' THEN file_size*prog/100.0 ELSE 0 END")
            den_expr = "file_size"
        else:
            num_expr = "CASE WHEN st='done' THEN file_size ELSE file_size*prog/100.0 END"
            den_expr = "file_size"
        rows = c.execute(
            "SELECT seg, COALESCE(SUM(" + num_expr + "),0) num,"
            " COALESCE(SUM(" + den_expr + "),0) den"
            " FROM (SELECT CASE WHEN instr(rest,'/')>0"
            "              THEN substr(rest,1,instr(rest,'/')-1) ELSE rest END seg,"
            "              instr(rest,'/')>0 is_desc,"
            "              file_size, prog, is_dir, tid, " + eff + " st"
            "       FROM (" + sub + ") y)"
            " WHERE (is_desc=1 OR COALESCE(is_dir,0)=1)"
            "   AND (COALESCE(is_dir,0)=1 OR tid IS NOT NULL)"
            " GROUP BY seg",
            [start] + base_vals,
        )
        for r in rows:
            all_prog[r["seg"]] = (float(r["num"] or 0), float(r["den"] or 0))
    except Exception:
        all_prog = {}

    _fs_counts = {}
    try:
        for r in c.execute(
                "SELECT rel_dir,c_running,c_queueing,c_pending,c_paused,"
                "c_retrying,c_done FROM folder_status "
                "WHERE task_id=? AND parent_rel=?", (task_id, rel)):
            nm = (r["rel_dir"] or "").rsplit("/", 1)[-1]
            if nm:
                _fs_counts[nm] = dict(r)
    except Exception:
        _fs_counts = {}

    dirs = {}
    try:
        rows = c.execute(
            "SELECT seg, COUNT(*) n,"
            " SUM(CASE WHEN st='done' THEN 1 ELSE 0 END) c_done,"
            " SUM(CASE WHEN st='failed' THEN 1 ELSE 0 END) c_failed,"
            " SUM(CASE WHEN st='running' THEN 1 ELSE 0 END) c_running,"
            " SUM(CASE WHEN st='queueing' THEN 1 ELSE 0 END) c_queueing,"
            " SUM(CASE WHEN st='pending' THEN 1 ELSE 0 END) c_pending,"
            " SUM(CASE WHEN st='paused' THEN 1 ELSE 0 END) c_paused,"
            " SUM(CASE WHEN st='retrying' THEN 1 ELSE 0 END) c_retrying,"
            " SUM(CASE WHEN is_desc=0 THEN 1 ELSE 0 END) empty_n,"
            " COALESCE(SUM(file_size),0) size,"
            " COALESCE(SUM(file_size*prog/100.0),0) done,"
            " MAX(CASE WHEN st='done' THEN fin END) max_finished,"
            " MIN(CASE WHEN st='failed' THEN fin END) max_failed_finished"
            " FROM (SELECT CASE WHEN instr(rest,'/')>0"
            "              THEN substr(rest,1,instr(rest,'/')-1) ELSE rest END seg,"
            "              instr(rest,'/')>0 is_desc,"
            "              file_size, prog, is_dir, tid, fin, " + eff + " st"
            "       FROM (" + sub + ") y)" + " z"
            " WHERE (is_desc=1 OR COALESCE(is_dir,0)=1)"
            "   AND (COALESCE(is_dir,0)=1 OR tid IS NOT NULL)" + want_sql + " GROUP BY seg",
            [start] + base_vals + want_vals,
        )
        for r in rows:
            d = dict(r)
            name = d["seg"]
            if not name:
                continue
            active = (int(d["c_running"] or 0) + int(d["c_queueing"] or 0)
                      + int(d["c_pending"] or 0) + int(d["c_retrying"] or 0))
            stopped = int(d["c_paused"] or 0) + int(d["c_failed"] or 0)
            if int(d["c_failed"] or 0) > 0:
                stt = "failed"
            elif active > 0:
                if d["c_running"]:
                    stt = "running"
                elif d["c_queueing"]:
                    stt = "queueing"
                elif d["c_retrying"]:
                    stt = "retrying"
                else:
                    stt = "pending"
            elif int(d["c_paused"] or 0) > 0:
                stt = "paused"
            else:
                stt = "done"
            size = int(d["size"] or 0)
            done = float(d["done"] or 0)
            empty = int(d["empty_n"] or 0) > 0 and int(d["n"] or 0) == int(d["empty_n"] or 0)
            if empty:
                prog = 100.0 if stt == "done" else 0.0
            else:
                an, ad = all_prog.get(name, (done, size))
                frel = (rel + "/" + name) if rel else name
                _stat = _stats.get(frel)
                if _stat and group in ("running", "done", "all"):
                    _sp = _stats_progress(_stat, an, group)
                    prog = round(_sp, 2) if _sp is not None else (
                        round(an / ad * 100, 2) if ad else 0.0)
                else:
                    prog = round(an / ad * 100, 2) if ad else 0.0
            dirs[name] = {
                "name": name, "is_dir": True, "children": {},
                "loaded": bool(empty), "size": size, "done": int(done),
                "status": stt, "progress": prog, "error": None, "speed": 0,
                "has_active": active > 0, "has_stopped": stopped > 0,
                "empty": bool(empty),
                "bar_status": ("fail" if int(d.get("c_failed") or 0) > 0 else "run"),
                "finished_at": _dir_finished(
                    _fs_counts, name, d,
                    int(d.get("max_finished") or 0),
                    int(d.get("max_failed_finished") or 0), group),
            }
    except Exception:
        dirs = {}

    files = {}
    try:
        rows = c.execute(
            "SELECT rest AS name, file_name, file_size, task_id, task_status,"
            " prog, error, target_dir, fin"
            " FROM (SELECT rest, file_name, file_size, task_id,"
            "              tst AS task_status, prog, error, target_dir, fin"
            "       FROM (" + sub + ") y" + " WHERE instr(rest,'/')=0"
            "       AND COALESCE(is_dir,0)=0 AND tid IS NOT NULL)" + " q"
            " WHERE 1=1" + file_want_sql,
            [start] + base_vals + want_vals,
        )
        for r in rows:
            d = dict(r)
            name = d["name"]
            sz = int(d["file_size"] or 0)
            p = float(d["prog"] or 0)
            path = str(Path(d["target_dir"] or "") / (d["file_name"] or name))
            files[name] = {
                "name": name, "is_dir": False, "children": {},
                "size": sz, "done": int(sz * p / 100.0),
                "status": d["task_status"] or "pending", "progress": p,
                "error": d["error"],
                "speed": int(_speed_map.get(path, 0) or 0),
                "task_id": d["task_id"],
                "has_active": (d["task_status"] or "") in
                              ("running", "queueing", "pending", "retrying"),
                "has_stopped": (d["task_status"] or "") in ("paused", "failed"),
                "finished_at": d.get("fin"),
            }
    except Exception:
        files = {}

    # 目录速度：只查该前缀下正在下载的任务（done/failed 树里不显示速度）
    try:
        if group not in ("running", "all"):
            raise StopIteration
        rows = c.execute(
            "SELECT seg, target_dir, file_name, gid, tstatus"
            " FROM (SELECT CASE WHEN instr(rest,'/')>0"
            "              THEN substr(rest,1,instr(rest,'/')-1) ELSE rest END seg,"
            "              target_dir, file_name, gid, tstatus"
            "       FROM (" + sub + ") y)"
            " WHERE tstatus IN ('running','queueing')",
            [start] + base_vals,
        )
        for r in rows:
            d = dict(r)
            node = dirs.get(d["seg"])
            if not node:
                continue
            path = str(Path(d["target_dir"] or "") / (d["file_name"] or ""))
            node["speed"] += int(_speed_map.get(path, 0) or 0)
    except Exception:
        pass

    children = {}
    # 与旧树 finalize 一致：目录在前、文件在后，同级按名称
    for name in sorted(set(dirs) | set(files),
                       key=lambda n: (0 if n in dirs else 1, n)):
        children[name] = dirs.get(name) or files[name]
    root = {"name": pname, "is_dir": True, "children": children,
            "size": 0, "done": 0, "status": "done",
            "progress": 0.0, "error": None, "speed": 0, "loaded": True}
    return {"task_id": task_id, "root": root}


_dir_cache = {}
_dir_cache_lock = threading.Lock()


def clear_dir_cache(task_id=None):
    with _dir_cache_lock:
        if task_id is None:
            _dir_cache.clear()
        else:
            tid = int(task_id)
            for k in list(_dir_cache.keys()):
                if k[0] == tid:
                    _dir_cache.pop(k, None)


def directory_children_cached(task_id, rel, group, include_done=False):
    key = (int(task_id), rel or "", group or "all", bool(include_done))
    now = time.time()
    # 与前端 1 秒轮询对齐：目录进度/颜色也按 1 秒更新
    ttl = 1.0
    with _dir_cache_lock:
        hit = _dir_cache.get(key)
        if hit and now - hit[0] <= ttl:
            return hit[1]
    res = directory_children(task_id, rel, group, include_done=include_done)
    with _dir_cache_lock:
        _dir_cache[key] = (now, res)
        if len(_dir_cache) > 128:
            _dir_cache.pop(next(iter(_dir_cache)))
    return res


def directory_states(task_id, group, rels):
    """按已加载目录返回直接子项状态（轮询用），避免每次拉全量。"""
    items = {}
    for rel in (rels or []):
        rel = (rel or "").strip("/")
        try:
            res = directory_children_cached(task_id, rel, group,
                                            include_done=(group == "running"))
        except Exception:
            continue
        for name, ch in (res.get("root") or {}).get("children", {}).items():
            key = (rel + "/" + name) if rel else name
            items[key] = {
                "status": ch.get("status"),
                "progress": ch.get("progress"),
                "speed": ch.get("speed") or 0,
                "size": ch.get("size") or 0,
                "size_done": (ch.get("size_done") if ch.get("size_done") is not None
                              else ch.get("done") or 0),
                "size_total": (ch.get("size_total") if ch.get("size_total") is not None
                               else ch.get("size") or 0),
                "size_mode": ch.get("size_mode") or "fraction",
                "is_dir": bool(ch.get("is_dir")),
                "empty": bool(ch.get("empty")),
                "has_active": bool(ch.get("has_active")),
                "has_stopped": bool(ch.get("has_stopped")),
                "bar_status": ch.get("bar_status") or "",
            }
    return {"task_id": task_id, "items": items}


def download_task_detail(task_id: int, group: str = "all") -> dict:
    """展开一个文件夹任务的目录树

    返回 {"task_id", "root": {"children": {...}}}
    根下面的 children 就是该目录的直接子项（不再多包一层同名目录）。
    """
    from . import db as _db

    parent = _db.get_task(task_id) or {}
    files = _db.list_parent_files(task_id)
    _speed_map = _aria2_speed_map()      # aria2 实时速度
    try:
        _stats = _db.folder_stats_rows(task_id)
    except Exception:
        _stats = {}

    # ---- 建立索引：task_id -> 状态 ----
    tmap = {}
    try:
        c = _db.get_conn()
        ids = [f["task_id"] for f in files if f.get("task_id")]
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            ph = ",".join("?" * len(chunk))
            for r in c.execute(
                "SELECT id, status, progress, error, speed FROM download_tasks "
                "WHERE id IN (" + ph + ")", chunk):
                tmap[r[0]] = {"status": r[1], "progress": r[2] or 0, "error": r[3],
                              "speed": r[4] or 0}
    except Exception:
        tmap = {}

    _WANT = {
        "running": ("running", "queueing", "pending", "paused", "retrying"),
        "done": ("done",),
        "failed": ("failed",),
    }
    _want = _WANT.get(group)

    root = {"name": (parent.get("file_name") or ""), "is_dir": True,
            "children": {}, "size": 0, "done": 0, "status": "done",
            "progress": 0.0, "error": None}

    def node_for(name):
        return {"name": name, "is_dir": True, "children": {}, "size": 0,
                "done": 0, "status": "done", "progress": 0.0, "error": None,
                "speed": 0}

    # 去掉源目录名前缀：rel_path 形如 "斗破苍穹/第1季/01.mp4"
    pname = (parent.get("file_name") or "").strip("/")
    prefix = (pname + "/") if pname else ""

    # 预聚合：每个目录的进度按当前子标签的口径计算（分子/分母分别累计）。
    _agg_num = {}
    _agg_den = {}
    for _f in files:
        _rp = (_f.get("rel_path") or _f.get("file_name") or "").replace("\\", "/")
        if prefix and _rp.startswith(prefix):
            _rp = _rp[len(prefix):]
        _segs = [x for x in _rp.split("/") if x]
        if not _segs:
            continue
        _st = tmap.get(_f.get("task_id")) or {}
        _s_st = _st.get("status") or "pending"
        _prog = float(_st.get("progress") or 0)
        _sz = int(_f.get("file_size") or 0)
        if int(_f.get("is_dir") or 0) == 1:
            _s_st = _f.get("status") or "pending"
            _prog = 100.0 if _s_st == "done" else 0.0
            _sz = 0
        _num, _den = _file_stat(group, _s_st, _sz, _prog)
        for _i in range(1, len(_segs)):
            _dp = "/".join(_segs[:_i])
            _agg_num[_dp] = _agg_num.get(_dp, 0) + _num
            _agg_den[_dp] = _agg_den.get(_dp, 0) + _den

    for f in files:
        rp = (f.get("rel_path") or f.get("file_name") or "").replace("\\", "/")
        if prefix and rp.startswith(prefix):
            rp = rp[len(prefix):]
        segs = [x for x in rp.split("/") if x]
        if not segs:
            continue

        st = tmap.get(f.get("task_id")) or {}
        s_st = st.get("status") or "pending"
        prog = float(st.get("progress") or 0)
        sz = int(f.get("file_size") or 0)
        _f_is_dir = int(f.get("is_dir") or 0)
        if not _f_is_dir and (not f.get("task_id") or f["task_id"] not in tmap):
            continue

        # 空目录：下载任务为 None，状态取自 download_files.status
        if _f_is_dir:
            s_st = (f.get("status") or "pending")
            prog = 100.0 if s_st == "done" else 0.0

        # 注意：状态过滤对空目录同样生效。
        # 空目录已经有自己的 status（done/pending），
        # 不能因为它是目录就跳过过滤，否则已完成的空目录会出现在「进行中」里。
        if _want and s_st not in _want:
            continue

        node = root
        for seg in segs[:-1]:
            if seg not in node["children"]:
                node["children"][seg] = node_for(seg)
            node = node["children"][seg]

        leaf = segs[-1]
        if _f_is_dir:
            dn = node_for(leaf)
            dn["status"] = s_st
            dn["progress"] = prog
            dn["error"] = st.get("error")
            dn["speed"] = int(st.get("speed") or 0)
            dn["empty"] = True
            dn["task_id"] = f.get("task_id")
            node["children"][leaf] = dn
        else:
            # 速度优先取 aria2 实时值（数据库 speed 有延迟/空窗）
            # 该作用域没有 tdir，用 download_files 里记录的目标目录
            _tdir = f.get("target_dir") or parent.get("target_dir") or download_root()
            _live = _speed_map.get(str(Path(_tdir) / (f.get("file_name") or leaf)), 0)
            node["children"][leaf] = {
                "name": leaf, "is_dir": False, "children": {},
                "size": sz, "done": int(sz * prog / 100.0),
                "status": s_st, "progress": prog,
                "error": st.get("error"),
                "speed": int(_live or 0),
                "task_id": f.get("task_id"),
            }

    def finalize(n):
        if n.get("empty"):
            n["size"] = 0
            n["done"] = 0
            if n.get("progress") is None:
                n["progress"] = 0.0
            n["has_active"] = n.get("status") in ("running", "queueing", "pending", "retrying")
            n["has_stopped"] = n.get("status") in ("paused", "failed")
            n["bar_status"] = "fail" if n.get("status") == "failed" else "run"
            return
        if n["is_dir"]:
            n["size"] = 0
            n["done"] = 0
            n["speed"] = 0
            st = set()
            for ch in n["children"].values():
                finalize(ch)
                n["size"] += ch["size"]
                n["done"] += ch["done"]
                n["speed"] += int(ch.get("speed") or 0)
                st.add(ch["status"])
            children = list(n["children"].values())
            has_active = any(ch.get("has_active") for ch in children)
            n["has_active"] = has_active
            n["has_stopped"] = any(ch.get("has_stopped") for ch in children)
            if "failed" in st:
                n["status"] = "failed"
            elif has_active:
                if "running" in st:
                    n["status"] = "running"
                elif "queueing" in st:
                    n["status"] = "queueing"
                elif "retrying" in st:
                    n["status"] = "retrying"
                else:
                    n["status"] = "pending"
            elif "paused" in st:
                n["status"] = "paused"
            else:
                n["status"] = "done"
            n["progress"] = round(n["done"] / n["size"] * 100, 2) if n["size"] else 0.0
            n["bar_status"] = "fail" if "failed" in st else "run"
            n["children"] = dict(sorted(
                n["children"].items(), key=lambda kv: (not kv[1]["is_dir"], kv[0])))
        else:
            n["has_active"] = n.get("status") in ("running", "queueing", "pending", "retrying")
            n["has_stopped"] = n.get("status") in ("paused", "failed")

    finalize(root)

    def prune(n):
        if not n.get("is_dir"):
            return True
        if n.get("empty"):
            return True
        for name in list(n["children"].keys()):
            if not prune(n["children"][name]):
                del n["children"][name]
        return len(n["children"]) > 0

    if _want:
        prune(root)

    # 用「全部子文件」的聚合值覆盖目录进度（显示哪些文件仍按 group 过滤）
    def _apply_all_progress(n, pfx):
        for name, ch in (n.get("children") or {}).items():
            if not ch.get("is_dir") or ch.get("empty"):
                continue
            p = (pfx + "/" + name) if pfx else name
            d = _agg_num.get(p, 0)
            s = _agg_den.get(p, 0)
            _stat = _stats.get(p)
            if _stat and group in ("running", "done", "all"):
                _sp = _stats_progress(_stat, d, group)
                ch["progress"] = round(_sp, 2) if _sp is not None else (
                    round(d / s * 100, 2) if s else 0.0)
            else:
                ch["progress"] = round(d / s * 100, 2) if s else 0.0
            _apply_all_progress(ch, p)

    _apply_all_progress(root, "")

    return {"task_id": task_id, "root": root}


def migrate_empty_dir_tasks() -> dict:
    """把历史上建错位置的「空目录独立任务」并入父任务明细。

    旧逻辑对空目录会 create_task(is_dir=1)，结果这些空文件夹变成根级任务，
    在列表里和它们的父目录平铺同级（例如"斗破苍穹"和"影视"并排）。

    这里修数据：
      1) 找出 is_dir=1 且 target_dir 里存在「同名父目录任务」的空目录任务
      2) 在父任务下补一条 download_files(rel_path, is_dir=1) 明细
      3) 删除这条独立任务
    """
    from . import db as _db
    moved = 0
    removed = 0
    try:
        rows = _db.list_tasks(status="all", limit=100000)
    except Exception:
        return {"moved": 0, "removed": 0}

    # 只处理空目录任务（is_dir=1）
    dir_tasks = [r for r in rows if int(r.get("is_dir") or 0) == 1]
    if not dir_tasks:
        return {"moved": 0, "removed": 0}

    # 所有任务按 (target_dir, file_name) 建索引，用于找父任务
    by_path = {}
    for r in rows:
        key = (r.get("target_dir") or "", r.get("file_name") or "")
        by_path.setdefault(key, r)

    for d in dir_tasks:
        name = d.get("file_name") or ""
        tdir = d.get("target_dir") or ""
        if not name or not tdir:
            continue
        # 空目录任务有子明细 = 它确实是独立任务（有内容），跳过
        try:
            if _db.list_parent_files(d["id"]):
                continue
        except Exception:
            continue

        # 推断父任务：它的实际目录是 tdir/name，父任务应满足
        #   parent.target_dir == tdir 且 (parent.target_dir 的父目录是 tdir 的父目录)
        # 最可靠：父任务的 target_dir == tdir 且 parent 是文件夹任务且名字不同
        parent = None
        for cand in rows:
            if int(cand.get("is_dir") or 0) != 1:
                continue
            if cand["id"] == d["id"]:
                continue
            cname = (cand.get("file_name") or "").strip()
            ctdir = (cand.get("target_dir") or "").strip()
            if not cname:
                continue
            # 候选父任务的实际目录必须是当前任务的 target_dir：
            # 例如父任务 A 落在 /x/A，子空目录任务 B 的 target_dir 才是 /x/A。
            # 仅比较 target_dir 相同会把同级 A、B 误判成父子。
            # 兼容两种历史约定：target_dir 已含文件夹名（新）或只到父目录（旧）。
            # 若 ctdir 已以 cname 结尾，说明它是“自己的目录”，不能再拼一次；
            # 否则是同级的父目录，需要拼 cname 才能得到实际落盘目录。
            _ct = ctdir.rstrip("/")
            _new_style = (_ct == cname or _ct.endswith("/" + cname))
            cand_dir = _ct if _new_style else str(Path(_ct) / cname)
            if cand_dir != tdir:
                continue
            if (cand.get("drive") and d.get("drive")
                    and str(cand.get("drive")) != str(d.get("drive"))):
                continue
            if cname == name:
                continue
            parent = cand
            break

        if not parent:
            continue

        pname = parent.get("file_name") or ""
        rel = (pname + "/" + name) if pname else name
        try:
            _db.add_parent_file(parent["id"], d.get("drive") or "",
                                d.get("file_id") or "", rel, name, 0,
                                str(Path(tdir) / name), is_dir=1)
            _db.delete_parent_files(d["id"])
            _db.delete_task(d["id"])
            moved += 1
            removed += 1
            _log.warning("[migrate] 空目录 #%s %s 并入父任务 #%s %s",
                         d["id"], name, parent["id"], pname)
        except Exception as e:
            _log.warning("[migrate] #%s %s 迁移失败: %s", d["id"], name, e)

    if moved:
        _log.warning("[migrate] 空目录归位完成：moved=%d", moved)
    return {"moved": moved, "removed": removed}


def task_children_state(task_id: int, group: str = "all", rels: str = "") -> dict:
    """轻量子树状态：只返回该任务的子文件明细状态/速度，用于前端轮询刷新。

    group 与对应子标签一致，保证目录状态不会因为其他状态的子项而显示错。
    返回 {"task_id": id, "items": {rel_path: {status, progress, speed, size}}}
    """
    from . import db as _db
    if rels:
        try:
            raw = json.loads(rels)
            _list = [str(x).strip().strip("/") for x in raw] if isinstance(raw, list) else []
        except Exception:
            _list = [x.strip().strip("/") for x in str(rels).split(",") if x.strip()]
        _list = ["" if x in ("/", ".", "__root__") else x for x in _list][:50]
        return directory_states(task_id, group, _list)
    _want = {
        "running": ("running", "queueing", "retrying", "pending", "paused"),
        "done": ("done",),
        "failed": ("failed",),
    }.get(group)
    out = {}
    try:
        files = _db.list_parent_files(task_id)
        if not files:
            return {"task_id": task_id, "items": {}}

        tmap = {}
        c = _db.get_conn()
        ids = [f["task_id"] for f in files if f.get("task_id")]
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            ph = ",".join("?" * len(chunk))
            for r in c.execute(
                "SELECT id, status, progress, error, speed FROM download_tasks "
                "WHERE id IN (" + ph + ")", chunk):
                tmap[r[0]] = {"status": r[1], "progress": r[2] or 0,
                              "error": r[3], "speed": r[4] or 0}

        # 去掉 rel_path 前面的父任务名，与前端 data-row 的 rel 对齐
        # 前端 treeToRows 生成的 rowKey = "T<id>/" + 父任务名之后的相对路径
        try:
            _parent = _db.get_task(task_id) or {}
            _pname = (_parent.get("file_name") or "").strip("/")
        except Exception:
            _pname = ""
        _pfx = (_pname + "/") if _pname else ""

        _sp = _aria2_speed_map()
        try:
            _stats = _db.folder_stats_rows(task_id)
        except Exception:
            _stats = {}
        _dirs = {}      # 目录相对路径 -> {speed, size, files}
        _dir_st = {}    # 目录相对路径 -> set(子孙状态)
        _agg_num = {}   # 目录相对路径 -> 分子（已下载字节，口径随 group）
        _agg_den = {}   # 目录相对路径 -> 分母（大小，口径随 group）
        _empty_dirs = set()   # 空目录（is_dir=1）的相对路径，优先于聚合结果
        for f in files:
            rp = (f.get("rel_path") or f.get("file_name") or "").replace("\\", "/")
            if _pfx and rp.startswith(_pfx):
                rp = rp[len(_pfx):]
            st = tmap.get(f.get("task_id")) or {}
            _full = str(Path(f.get("target_dir") or "") / (f.get("file_name") or ""))
            _live = _sp.get(_full, 0)
            _spd = int(_live or 0)
            _sz = int(f.get("file_size") or 0)
            if int(f.get("is_dir") or 0) == 1:
                # 空目录：状态取自 download_files.status
                _ds = f.get("status") or "pending"
                if _want and _ds not in _want:
                    if group == "running" and _ds == "done":
                        out[rp] = {"status": "done", "progress": 100.0,
                                   "speed": 0, "size": 0,
                                   "size_done": 0, "size_total": 0,
                                   "size_mode": "total",
                                   "is_dir": True, "empty": True}
                    continue
                out[rp] = {
                    "status": _ds,
                    "progress": 100.0 if _ds == "done" else 0.0,
                    "speed": 0,
                    "size": 0,
                    "size_done": 0, "size_total": 0, "size_mode": "total",
                    "is_dir": True,
                    "empty": True,
                    "bar_status": "fail" if _ds == "failed" else "run",
                }
                _empty_dirs.add(rp)
                _segs0 = [x for x in rp.split("/") if x]
                for _i in range(1, len(_segs0)):
                    _dir_st.setdefault("/".join(_segs0[:_i]), set()).add(_ds)
                continue
            _fst = st.get("status") or "pending"
            if not int(f.get("is_dir") or 0) and (
                    not f.get("task_id") or f["task_id"] not in tmap):
                continue
            _segs = [x for x in rp.split("/") if x]
            # 目录进度按当前子标签的口径聚合（不随显示过滤）
            _num, _den = _file_stat(group, _fst, _sz, st.get("progress"))
            for _i in range(1, len(_segs)):
                _dp = "/".join(_segs[:_i])
                _agg_num[_dp] = _agg_num.get(_dp, 0) + _num
                _agg_den[_dp] = _agg_den.get(_dp, 0) + _den
            if _want and _fst not in _want:
                # 进行中页也把 done 项带回去，让前端移除行并刷新树缓存，
                # 避免下次整表重建时已完成子项又冒出来。
                if group == "running" and _fst == "done":
                    out[rp] = {"status": "done", "progress": 100.0,
                               "speed": 0, "size": _sz,
                               "size_done": _sz, "size_total": _sz,
                               "size_mode": "fraction"}
                continue
            _fp = float(st.get("progress") or 0)
            out[rp] = {
                "status": _fst,
                "progress": _fp,
                "speed": _spd,
                "size": _sz,
                "size_done": _sz * _fp / 100.0,
                "size_total": _sz,
                "size_mode": "fraction",
            }
            # 累加所有上层目录的速度/大小/状态（只给当前标签可见的子项）
            for _i in range(1, len(_segs)):
                _dp = "/".join(_segs[:_i])
                _d = _dirs.setdefault(_dp, {"speed": 0, "size": 0, "n": 0})
                _d["speed"] += _spd
                _d["size"] += _sz
                _d["n"] += 1
                _dir_st.setdefault(_dp, set()).add(_fst)

        # 把目录节点也返回（前端按 rel 匹配就能拿到聚合速度/状态）
        # 注意：空目录已在上面写入 out，不要被这里覆盖掉
        _ACTIVE = ("running", "queueing", "retrying", "pending")
        for _dp, _d in _dirs.items():
            if _dp in _empty_dirs:
                continue
            _sts = _dir_st.get(_dp, set())
            if "failed" in _sts:
                _dst = "failed"
            elif any(s in _ACTIVE for s in _sts):
                if "running" in _sts:
                    _dst = "running"
                elif "queueing" in _sts:
                    _dst = "queueing"
                elif "retrying" in _sts:
                    _dst = "retrying"
                else:
                    _dst = "pending"
            elif "paused" in _sts:
                _dst = "paused"
            else:
                _dst = "done"
            _aden = _agg_den.get(_dp, 0)
            _prog = round(_agg_num.get(_dp, 0) / _aden * 100, 2) if _aden else 0.0
            _stat = _stats.get(_dp)
            if _stat and group in ("running", "done", "all"):
                _sp = _stats_progress(_stat, _agg_num.get(_dp, 0), group)
                if _sp is not None:
                    _prog = round(_sp, 2)
            out[_dp] = {
                "status": _dst,
                "progress": _prog,
                "speed": _d["speed"],
                "size": _d["size"],
                "size_done": _agg_num.get(_dp, 0),
                "size_total": _agg_den.get(_dp, _d["size"]),
                "size_mode": "fraction",
                "is_dir": True,
                "has_active": any(s in _ACTIVE for s in _sts),
                "has_stopped": any(s in ("paused", "failed") for s in _sts),
                "bar_status": "fail" if "failed" in _sts else "run",
            }
    except Exception:
        pass
    return {"task_id": task_id, "items": out}


def progress_snapshot(kind=None, group=None, page=1, page_size=15) -> dict:
    """分页进度快照

    kind  : upload / download / None(全部)
    group : running / done / failed / None(全部)
    """
    page_size = max(1, min(500, int(page_size or 15)))
    task_page, total = db.list_tasks_paged(kind, group, page, page_size)
    stat = db.stats(kind)

    gs = aria2.global_stat() or {}
    total_speed = sum(int(x.get("speed") or 0) for x in task_page if x.get("status") == "running")
    pages = max(1, (total + page_size - 1) // page_size)

    return {
        "tasks": task_page,
        "total": total,
        "pages": pages,
        "page": page,
        "page_size": page_size,
        "stats": {
            "running": db.count_tasks(kind, "running"),
            "done": db.count_tasks(kind, "done"),
            "failed": db.count_tasks(kind, "failed"),
            "total": stat.get("total", 0),
        },
        "stats_all": stat,
        "settings": {
            "split": SPLIT,
            "max_concurrent": MAX_CONCURRENT,
            "drive_limits": dict(DRIVE_LIMITS),
            "upload_concurrent": UPLOAD_CONCURRENT,
            "download_limit_mb": DOWNLOAD_LIMIT_MB,
            "upload_limit_mb": UPLOAD_LIMIT_MB,
            "link_interval": LINK_INTERVAL,
            "max_retry": MAX_RETRY,
            "download_root": download_root(),
        },
        "global": {
            "download_speed": total_speed,
            "aria2_num_active": int(gs.get("numActive") or 0),
            "aria2_num_waiting": int(gs.get("numWaiting") or 0),
        },
    }

def _settings_payload():
    """任务面板设置项（上传/下载视图共用，保证前端能拿到当前并发数）"""
    return {
        "split": SPLIT,
        "max_concurrent": MAX_CONCURRENT,
        "drive_limits": dict(DRIVE_LIMITS),
        "upload_concurrent": UPLOAD_CONCURRENT,
        "download_limit_mb": DOWNLOAD_LIMIT_MB,
        "upload_limit_mb": UPLOAD_LIMIT_MB,
        "link_interval": LINK_INTERVAL,
        "max_retry": MAX_RETRY,
        "download_root": download_root(),
        # 实时速度：下载取各任务平滑速度之和，上传取各上传任务的字节增量之和
        "net": (lambda _sp: {
            "download_speed": sum(_sp.values()),
            "download_speed_by_drive": _sum_speed_by_drive(_sp),
            "upload_speed": _upload_total_speed(),
            "upload_speed_by_drive": _upload_speeds_by_drive(),
        })(_aria2_speed_map()),
    }


def _norm_limit(v):
    """限速归一化：空值 / 0 / 负数 → 0（表示不限速）"""
    if v is None or v == "":
        return 0
    try:
        n = int(v)
    except (TypeError, ValueError):
        return 0
    return n if n > 0 else 0


def apply_settings(download_limit_mb=None, upload_limit_mb=None,
                   upload_concurrent=None, drive=None, drive_limit=None):
    global DOWNLOAD_LIMIT_MB, UPLOAD_LIMIT_MB, MAX_CONCURRENT, UPLOAD_CONCURRENT
    global DRIVE_LIMITS
    if download_limit_mb is not None:
        DOWNLOAD_LIMIT_MB = _norm_limit(download_limit_mb)
        db.set_setting("download_limit_mb", DOWNLOAD_LIMIT_MB)
    if upload_limit_mb is not None:
        UPLOAD_LIMIT_MB = _norm_limit(upload_limit_mb)
        db.set_setting("upload_limit_mb", UPLOAD_LIMIT_MB)
    if upload_concurrent is not None:
        UPLOAD_CONCURRENT = min(10, max(1, int(upload_concurrent)))
        db.set_setting("upload_concurrent", UPLOAD_CONCURRENT)

    changed_drive = None
    old_limit = None
    new_limit = None
    if drive and drive_limit is not None:
        d = str(drive).strip()
        if d:
            n = min(10, max(1, int(drive_limit)))
            DRIVE_LIMITS = dict(DRIVE_LIMITS)
            old_limit = DRIVE_LIMITS.get(d)
            DRIVE_LIMITS[d] = n
            changed_drive = d
            new_limit = n
            db.set_setting("drive_limits", json.dumps(DRIVE_LIMITS, ensure_ascii=False))
    # 与 _load_settings 同一口径：只有保存过凭据的账号才占额度
    _accts = [a.get("id") for a in config.list_accounts()
              if a.get("id") and (a.get("data") or {})]
    MAX_CONCURRENT = (sum(int(DRIVE_LIMITS.get(aid, 5)) for aid in _accts)
                      if _accts else sum(int(x) for x in DRIVE_LIMITS.values()))
    db.set_setting("max_concurrent", MAX_CONCURRENT)

    # 只对本次调整的网盘生效：别的网盘并发数没有变，不该被暂停/恢复。
    # 下调时先暂停本网盘超额任务，再改 aria2 全局上限，避免全局上限先降导致误伤别的网盘。
    if changed_drive and new_limit is not None and (
            old_limit is None or new_limit < old_limit):
        try:
            _enforce_drive_limit(changed_drive, new_limit)
        except Exception:
            pass
    aria2.set_limits(DOWNLOAD_LIMIT_MB, UPLOAD_LIMIT_MB, MAX_CONCURRENT)
    if changed_drive and (old_limit is None or new_limit > old_limit):
        # 只在上调时同步补位；下调时不要立刻恢复，
        # 否则可能在 enforce 还没稳定时把刚让位的任务又拉起来。
        # 空位由调度器的周期 _resume_all_drive_slots 按树顺序补。
        try:
            _resume_drive_slots(changed_drive)
        except Exception:
            pass
    return progress_snapshot()["settings"]


def _aria2_state_map() -> dict:
    """aria2 当前条目状态：{gid: active/waiting/paused}。"""
    out = {}
    try:
        for en in (aria2.list_active_brief() or []):
            gid = en.get("gid")
            if gid:
                out[gid] = str(en.get("status") or "active")
    except Exception:
        pass
    try:
        for en in (aria2.list_waiting_brief(0, 5000) or []):
            gid = en.get("gid")
            if gid and gid not in out:
                out[gid] = str(en.get("status") or "waiting")
    except Exception:
        pass
    return out


def _stop_aria2_entry(gid: str, state: str):
    """把 aria2 条目真正停下：active 用 pause，waiting 用 forcePause。

    aria2.pause 只对 active 生效；对 waiting 里的条目必须 forcePause，
    否则数据库标了暂停、aria2 稍后照样把它拉起来下载（并发就失控了）。
    """
    if not gid:
        return
    try:
        if state == "active":
            aria2.pause(gid)
        elif state == "waiting":
            aria2.force_pause(gid)
        # paused / 不存在：无需操作
    except Exception:
        pass


def _enforce_drive_limit(drive: str, limit: int) -> dict:
    """某网盘并发下调：按队列顺序只保留前 N 条，其余变成「队列中」。

    - 候选包含 pending/running/queueing/retrying + 之前因并发让位的任务，
      这样「前 N 条」与任务面板从上到下的顺序一致。
    - 让出的任务：active 用 pause、waiting 用 forcePause 真正停下，
      数据库标 queueing + pause_reason=concurrency（前端显示「队列中」）。
    - 已完成的转存内部下载（origin=transfer）不占手动下载名额，不参与裁剪。
    """
    limit = max(0, int(limit or 0))
    rows = []
    try:
        for st in ("pending", "running", "queueing", "retrying"):
            rows.extend(db.list_tasks_with_rel(status=st, limit=5000))
        rows.extend(db.list_tasks_with_rel(status="paused",
                                           reason="concurrency", limit=5000))
    except Exception:
        rows = []

    seen = set()
    cands = []
    for r in rows:
        tid = int(r.get("id") or 0)
        if not tid or tid in seen:
            continue
        if (r.get("drive") or "") != drive:
            continue
        if (r.get("origin") or "") == "transfer":
            continue
        if int(r.get("virtual") or 0):
            continue
        seen.add(tid)
        cands.append(r)
    cands = _order_rows_by_tree(cands)

    drop = cands[limit:]
    if not drop:
        return {"paused": 0}

    states = _aria2_state_map()
    queued = 0
    for r in drop:
        gid = r.get("gid") or ""
        if str(gid).startswith("qdl:"):
            # 夸克分块下载：并发下调时停掉线程，交回 pending 按队列重新启动（位图续传）
            try:
                quark_dl.stop(r["id"])
            except Exception:
                pass
            db.update_task(r["id"], status="pending", gid=None, speed=0,
                           pause_reason=None)
            try:
                _note_task_status(r, "pending")
            except Exception:
                pass
            continue
        if not gid:
            # 本来就在排队（没有 aria2 条目）：保持 pending 即可
            if (r.get("status") or "") in ("paused", "queueing"):
                db.update_task(r["id"], status="pending", gid=None, speed=0,
                               pause_reason=None)
                try:
                    _note_task_status(r, "pending")
                except Exception:
                    pass
            continue
        state = states.get(gid)
        _stop_aria2_entry(gid, state)
        try:
            _live_speed_clear({str(Path(r.get("target_dir") or "") / (r.get("file_name") or ""))})
        except Exception:
            pass
        if state is None:
            # aria2 里已经找不到这条目：交回 pending 重新取链，避免假排队卡死
            db.update_task(r["id"], status="pending", gid=None, speed=0,
                           pause_reason=None)
            try:
                _note_task_status(r, "pending")
            except Exception:
                pass
            continue
        db.update_task(r["id"], status="queueing", speed=0,
                       pause_reason="concurrency")
        try:
            _note_task_status(r, "queueing")
        except Exception:
            pass
        queued += 1
    if queued:
        _log.warning("[concurrency] %s 下调到 %d，%d 个任务转为队列中",
                     drive, limit, queued)
    return {"paused": queued}


def _resume_drive_slots(drive: str) -> int:
    """按某网盘的空位恢复 concurrency 暂停任务（树顺序）。"""
    limit = int(DRIVE_LIMITS.get(drive, 5) or 0)
    if limit <= 0:
        return 0
    try:
        active = db.count_running_by_drive(drive)
    except Exception:
        active = 0
    free = limit - active
    if free <= 0:
        return 0
    try:
        rows = [r for r in db.list_tasks_with_rel(
                    status="queueing", reason="concurrency", limit=5000)
                if (r.get("drive") or "") == drive]
        rows = _order_rows_by_tree(rows)
    except Exception:
        rows = []
    resumed = 0
    for r in rows:
        if resumed >= free:
            break
        gid = r.get("gid")
        if gid:
            try:
                # unpause 内部吞异常并返回 False：失败必须回 pending 重新取链，
                # 不能写成 running 占着并发名额。
                if aria2.unpause(gid):
                    db.update_task(r["id"], status="running", pause_reason=None)
                    _note_task_status(r, "running")
                    resumed += 1
                    continue
            except Exception:
                pass
        db.update_task(r["id"], status="pending", gid=None,
                       speed=0, pause_reason=None)
        _note_task_status(r, "pending")
        resumed += 1
    if resumed:
        _log.warning("[concurrency] %s 恢复 %d 个任务", drive, resumed)
    return resumed


def _resume_all_drive_slots() -> int:
    n = 0
    for drive in list(DRIVE_LIMITS.keys()):
        try:
            n += _resume_drive_slots(drive)
        except Exception:
            pass
    return n


def _enforce_concurrency(limit: int) -> dict:
    """并发下调：把超出的 active 转为「队列中」，空位再按树顺序恢复。

    与 _enforce_drive_limit 同口径：真正停条目（active=pause / waiting=forcePause），
    数据库标 queueing + pause_reason=concurrency，前端显示「队列中」。
    """
    paused = 0
    try:
        for _ in range(4):
            try:
                num_active = int((aria2.global_stat() or {}).get("numActive") or 0)
            except Exception:
                num_active = limit
            if num_active <= limit:
                break
            active = aria2.list_active_brief() or []
            extra = active[limit:]
            if not extra:
                break
            for en in extra:
                gid = en.get("gid")
                if not gid:
                    continue
                row = db.find_task_by_gid(gid)
                if row:
                    try:
                        _live_speed_clear({str(Path(row.get("target_dir") or "") / (row.get("file_name") or ""))})
                    except Exception:
                        pass
                    db.update_task(row["id"], status="queueing", speed=0,
                                   pause_reason="concurrency")
                    _note_task_status(row, "queueing")
                try:
                    aria2.pause(gid)
                    paused += 1
                except Exception:
                    pass
            time.sleep(0.2)
    except Exception as e:
        _log.warning("[concurrency] 裁剪失败: %s", e)
    try:
        num_active = int((aria2.global_stat() or {}).get("numActive") or 0)
    except Exception:
        num_active = 0
    if paused:
        _log.warning("[concurrency] 并发下调到 %d，%d 个任务转为队列中",
                     limit, paused)
    return {"paused": paused, "active": num_active}


def _order_rows_by_tree(rows: list) -> list:
    """按预计算队列键排序（boost 优先、deferred 最后、再按树顺序）。"""
    def _key(d):
        rank = 0 if int(d.get("queue_boost") or 0) else (
            2 if int(d.get("queue_deferred") or 0) else 1)
        qr = d.get("queue_root")
        if qr is None:
            qr = d.get("_pid") or d.get("id") or 0
        qk = d.get("queue_key")
        if qk is None:
            qk = ""
        return (rank, int(qr), str(qk), int(d.get("id") or 0))
    return sorted(rows, key=_key)


def _resume_paused_slots(limit: int) -> int:
    """active 有空位时，恢复「因并发下调而暂停」的任务（严格按树顺序）。

    - 只恢复 pause_reason='concurrency' 的任务；手动暂停（user/NULL）不自动恢复
    - 恢复顺序 = 全部展开后的树，从上到下
    """
    resumed = 0
    try:
        # 廉价前置检查：没有并发暂停的任务就直接返回，避免每秒 RPC
        if db.count_paused_reason("concurrency") <= 0:
            return 0
        try:
            num_active = int((aria2.global_stat() or {}).get("numActive") or 0)
        except Exception:
            num_active = 0
        free = limit - num_active
        if free <= 0:
            return 0

        rows = db.list_tasks_with_rel(status="queueing", reason="concurrency", limit=5000)
        if not rows:
            return 0
        rows = _order_rows_by_tree(rows)
        for t in rows:
            if resumed >= free:
                break
            gid = t.get("gid")
            if gid:
                try:
                    if aria2.unpause(gid):
                        db.update_task(t["id"], status="running", pause_reason=None,
                                       queue_boost=0, queue_deferred=0)
                        _note_task_status(t, "running")
                        resumed += 1
                        continue
                except Exception:
                    pass
            # gid 失效（aria2 重启/任务被移除）：交回调度器按顺序重下
            db.update_task(t["id"], status="pending", gid=None,
                           speed=0, pause_reason=None,
                           queue_boost=0, queue_deferred=0)
            _note_task_status(t, "pending")
            resumed += 1
        if resumed:
            _log.warning("[concurrency] 空出 %d 个位，按树顺序恢复 %d 个任务", free, resumed)
    except Exception as e:
        _log.warning("[concurrency] 恢复失败: %s", e)
    return resumed


def _load_settings():
    global DOWNLOAD_LIMIT_MB, UPLOAD_LIMIT_MB, UPLOAD_CONCURRENT
    global DRIVE_LIMITS, MAX_CONCURRENT
    try:
        db.init()
        v = db.get_setting("download_limit_mb")
        if v is not None:
            DOWNLOAD_LIMIT_MB = _norm_limit(v)
        v = db.get_setting("upload_limit_mb")
        if v is not None:
            UPLOAD_LIMIT_MB = _norm_limit(v)
        v = db.get_setting("upload_concurrent")
        if v:
            UPLOAD_CONCURRENT = min(10, max(1, int(v)))

        # 下载并行按账号单独限制：每个账号默认 5
        accounts = config.list_accounts()
        # 只有保存过凭据的账号才单独计入下载并行（空账号不占额度）
        limits = {a.get("id"): 5 for a in accounts
                  if a.get("id") and (a.get("data") or {})}
        if not limits:
            limits = dict(DEFAULT_DRIVE_LIMITS)
        raw = db.get_setting("drive_limits")
        if raw:
            try:
                data = json.loads(raw)
                if isinstance(data, dict):
                    for k, val in data.items():
                        k = str(k)
                        # 只保留仍存在的账号（旧类型 key 与第一个账号 id 相同）
                        if k in limits or config.get_account(k):
                            try:
                                limits[k] = min(10, max(1, int(val)))
                            except Exception:
                                pass
            except Exception:
                pass
        DRIVE_LIMITS = limits
        MAX_CONCURRENT = sum(int(x) for x in DRIVE_LIMITS.values())
    except Exception:
        pass
