"""音轨合并中心：把本地多个视频合成一条多音轨 MKV。

设计要点（见 AGENTS.md）：
- 只用项目自带的 ffmpeg（caiji_runner._ffmpeg_bin），不借用系统 ffmpeg。
- 视频/音频全部 -c copy，不重新编码。
- 任务模型：添加后为「待开始」，手动开始才入队；支持暂停/继续/编辑/删除。
- 音轨顺序由 tracks_json 决定，第一条为默认音轨。
- 未完成任务删除时删半成品；已完成任务删除记录时不删成品。
"""
import json
import os
import queue
import re
import shutil
import signal
import subprocess
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import db
from . import tasks as tasks_mod
from .caiji_runner import _ffmpeg_bin

_ACTIVE = ("queued", "running")
_UNFINISHED = ("pending", "queued", "running", "paused", "failed", "cancelled")

_QUEUE = queue.Queue()
_STARTED = False
_START_LOCK = threading.Lock()
_PROCS = {}                 # task_id -> Popen（含已暂停的）
_CANCEL = set()
_CANCEL_LOCK = threading.Lock()

_LANG_ISO = (
    ("国粤", "chi"), ("中英", "chi"), ("粤英", "chi"), ("双语", "und"),
    ("国语", "chi"), ("普通话", "chi"), ("国配", "chi"), ("中配", "chi"),
    ("mandarin", "chi"), ("chi", "chi"), ("zho", "chi"),
    ("粤语", "chi"), ("广东话", "chi"), ("港配", "chi"), ("cantonese", "chi"),
    ("台配", "chi"), ("台语", "chi"), ("台湾配音", "chi"),
    ("英语", "eng"), ("英文", "eng"), ("english", "eng"), ("eng", "eng"),
    ("日语", "jpn"), ("日配", "jpn"), ("japanese", "jpn"), ("jpn", "jpn"),
    ("韩语", "kor"), ("韩配", "kor"), ("korean", "kor"), ("kor", "kor"),
)

_DUR_RX = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")
_STREAM_RX = re.compile(
    r"Stream #(\d+):(\d+)(?:\[[^\]]+\])?(?:\(([^)]*)\))?:\s*(Video|Audio|Subtitle):\s*([\w.-]+)")
_RES_RX = re.compile(r"(\d{2,5})x(\d{2,5})")
_BR_RX = re.compile(r"(\d+)\s*kb/s")
_CH_RX = re.compile(r"Hz,\s*([^,]+),")
_FPS_RX = re.compile(r"([\d.]+)\s*fps")


def _conn():
    return db.get_conn()


def _sync_list_item(tid):
    """把批次子任务同步到列表投影表（只保留列表展示字段）。"""
    c = _conn()
    row = c.execute(
        "SELECT id,batch_id,name,status,progress,output_path,batch_order "
        "FROM merge_tasks WHERE id=?", (int(tid),)).fetchone()
    if not row or not int(row["batch_id"] or 0):
        c.execute("DELETE FROM merge_list_items WHERE task_id=?", (int(tid),))
    else:
        c.execute(
            "INSERT OR REPLACE INTO merge_list_items "
            "(task_id,batch_id,name,status,progress,output_path,seq,updated_at) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (int(row["id"]), int(row["batch_id"]), row["name"], row["status"],
             float(row["progress"] or 0), row["output_path"] or "",
             int(row["batch_order"] or 0), time.time()))
    c.commit()


def _rebuild_list_items():
    c = _conn()
    c.execute("DELETE FROM merge_list_items")
    c.execute(
        "INSERT INTO merge_list_items "
        "(task_id,batch_id,name,status,progress,output_path,seq,updated_at) "
        "SELECT id,batch_id,name,status,progress,output_path,batch_order,? "
        "FROM merge_tasks WHERE COALESCE(batch_id,0)>0", (time.time(),))
    c.commit()


def _lang_iso(word: str) -> str:
    w = str(word or "").strip().lower()
    if not w:
        return "und"
    for key, iso in _LANG_ISO:
        if key in w:
            return iso
    return "und"


def _size_human(n) -> str:
    n = float(n or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return ("%.1f %s" % (n, unit)) if unit != "B" else ("%d B" % n)
        n /= 1024
    return "%.1f TB" % n


# ---------------- 探测 ----------------

def probe(path: str) -> dict:
    """用自带 ffmpeg 读取媒体信息（不依赖系统 ffprobe）。"""
    p = str(Path(path))
    if not os.path.isfile(p):
        raise ValueError("文件不存在：%s" % p)
    if not os.access(p, os.R_OK):
        raise ValueError("没有读取权限：%s（请重新授权所在目录）"
                         % os.path.basename(p))
    ff = _ffmpeg_bin()
    try:
        r = subprocess.run([ff, "-hide_banner", "-i", p],
                           capture_output=True, timeout=60)
    except subprocess.TimeoutExpired:
        raise ValueError("读取文件信息超时：%s" % p)
    # ffmpeg 的 stderr 可能含 GBK 等非 UTF-8 字节（老片源/rmvb 元数据），
    # 不能用 text=True 让 Python 按 UTF-8 严格解码，否则直接抛 UnicodeDecodeError。
    text = (r.stderr or b"").decode("utf-8", errors="replace")
    duration = 0.0
    m = _DUR_RX.search(text)
    if m:
        duration = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))

    video = None
    audios = []
    subtitle_count = 0
    for line in text.splitlines():
        s = line.strip()
        if not s.startswith("Stream #"):
            continue
        sm = _STREAM_RX.search(s)
        if not sm:
            continue
        kind = sm.group(4)
        codec = sm.group(5)
        lang = (sm.group(3) or "").strip()
        if kind == "Video":
            rm = _RES_RX.search(s)
            fm = _FPS_RX.search(s)
            video = {
                "codec": codec,
                "width": int(rm.group(1)) if rm else 0,
                "height": int(rm.group(2)) if rm else 0,
                "fps": float(fm.group(1)) if fm else 0,
            }
        elif kind == "Audio":
            chm = _CH_RX.search(s)
            brm = _BR_RX.search(s)
            audios.append({
                "codec": codec,
                "channels": (chm.group(1).strip() if chm else ""),
                "bitrate": int(brm.group(1)) if brm else 0,
                "language": lang,
            })
        elif kind == "Subtitle":
            subtitle_count += 1

    name = os.path.basename(p)
    # ffmpeg 打不开/文件损坏时不返回任何流：明确报错，不再当成「无音轨」
    if video is None and not audios and duration <= 0:
        tail = " / ".join([x.strip() for x in text.splitlines() if x.strip()][-2:])
        raise ValueError("无法读取媒体信息：%s%s" % (
            name, ("（%s）" % tail[:160]) if tail else ""))
    from .media_parser import detect_language
    tag = detect_language(name)
    return {
        "path": p,
        "name": name,
        "size": os.path.getsize(p),
        "duration": round(duration, 3),
        "video": video,
        "audios": audios,
        "subtitle_count": subtitle_count,
        "suggest_title": tag or "",
        "suggest_language": _lang_iso(tag),
    }


# ---------------- 任务表 ----------------

def _row_to_task(row, full=False) -> dict:
    d = {
        "id": row["id"],
        "name": row["name"],
        "status": row["status"],
        "progress": round(float(row["progress"] or 0), 1),
        "stage": row["stage"] or "",
        "message": row["message"] or "",
        "output_path": row["output_path"],
        "picture_index": row["picture_index"],
        "created_at": row["created_at"],
        "started_at": row["started_at"],
        "finished_at": row["finished_at"],
        "duration": row["duration"],
        "batch_id": int(row["batch_id"] or 0) if "batch_id" in row.keys() else 0,
        "batch_order": int(row["batch_order"] or 0) if "batch_order" in row.keys() else 0,
    }
    try:
        d["files"] = json.loads(row["files_json"] or "[]")
    except Exception:
        d["files"] = []
    try:
        d["tracks"] = json.loads(row["tracks_json"] or "[]")
    except Exception:
        d["tracks"] = []
    d["log"] = (row["log"] or "") if full else ""
    return d


def get_task(tid: int):
    c = _conn()
    row = c.execute("SELECT * FROM merge_tasks WHERE id=?", (int(tid),)).fetchone()
    return _row_to_task(row, full=True) if row else None


def list_tasks() -> list:
    """单文件任务列表（批量任务由批次的子任务接口单独返回）。"""
    c = _conn()
    rows = c.execute("SELECT * FROM merge_tasks WHERE COALESCE(batch_id,0)=0 "
                     "AND COALESCE(origin,'manual')='manual' "
                     "ORDER BY id DESC").fetchall()
    return [_row_to_task(r) for r in rows]


def _update(tid, **kw):
    if not kw:
        return
    cols = ", ".join(k + "=?" for k in kw)
    c = _conn()
    c.execute("UPDATE merge_tasks SET " + cols + " WHERE id=?",
              list(kw.values()) + [int(tid)])
    c.commit()
    _sync_list_item(tid)


def _require(tid):
    t = get_task(tid)
    if not t:
        raise ValueError("任务不存在")
    return t


# ---------------- 输入整理 ----------------

def _normalize_files(files, picture_index):
    files = list(files or [])
    if len(files) < 2:
        raise ValueError("至少需要 2 个文件：1 个主画面 + 1 个副音轨")
    if not (0 <= int(picture_index) < len(files)):
        raise ValueError("请选择哪一个文件作为主画面")
    if not files[int(picture_index)].get("video"):
        # 允许前端只传 path，这里继续 probe 后校验
        pass

    norm = []
    for f in files:
        p = os.path.abspath(str(f.get("path") or ""))
        if not os.path.isfile(p):
            raise ValueError("文件不存在：%s" % p)
        if not tasks_mod.path_allowed(p):
            raise ValueError("文件不在授权目录内：%s" % p)
        info = probe(p)
        title = str(f.get("title") or "").strip() or info["suggest_title"]
        lang = str(f.get("language") or "").strip() or info["suggest_language"]
        norm.append({
            "path": p,
            "name": info["name"],
            "size": info["size"],
            "duration": info["duration"],
            "video": info["video"],
            "audios": info["audios"],
            "subtitle_count": info["subtitle_count"],
            "title": title,
            "language": lang or "und",
        })

    if not norm[int(picture_index)]["video"]:
        raise ValueError("作为主画面的文件没有视频流")
    total_audio = sum(len(x["audios"]) for x in norm)
    if total_audio < 1:
        raise ValueError("所选文件都没有音轨")
    return norm


def _normalize_tracks(files, tracks):
    out = []
    for t in (tracks or []):
        try:
            fi = int(t.get("f", 0))
            ai = int(t.get("a", 0))
        except Exception:
            continue
        if not (0 <= fi < len(files)):
            continue
        if not (0 <= ai < len(files[fi].get("audios") or [])):
            continue
        out.append({
            "f": fi,
            "a": ai,
            "title": str(t.get("title") or "").strip(),
            "language": str(t.get("language") or "und").strip() or "und",
        })
    if not out:
        for fi, f in enumerate(files):
            for ai in range(len(f.get("audios") or [])):
                out.append({"f": fi, "a": ai,
                            "title": f.get("title") or "",
                            "language": f.get("language") or "und"})
    if not out:
        raise ValueError("没有可用的音轨")
    return out


def _check_duration(files, confirm_mismatch):
    """未勾选「忽略时长差异」时：所有文件时长必须精确到秒完全一致。

    注意这里只比较「文件容器时长」（秒），不做音轨级对齐；勾选后不做任何
    偏移/裁剪处理，直接原样合并。
    """
    if confirm_mismatch:
        return
    items = [(x.get("name") or "", float(x.get("duration") or 0)) for x in files]
    items = [(n, int(round(d))) for n, d in items if d > 0]
    if len(items) < 2:
        return
    if len({s for _, s in items}) > 1:
        detail = "、".join("%s %d 秒" % (n, s) for n, s in items)
        raise ValueError("文件时长不一致（%s）。未勾选「忽略时长差异」时要求精确到秒完全一致；"
                         "如仍要合并，请勾选该选项。" % detail)


def _natural_key(s):
    """文件名自然排序：数字段按数值比较，避免 E10 排在 E2 前面。"""
    parts = re.split(r"(\d+)", str(s or "").lower())
    return [(0, int(p)) if p.isdigit() else (1, p) for p in parts]


def _task_display_name(first_stem, out_dir):
    """任务显示名：主画面第一个视频主干 → 输出目录最后一级。"""
    stem = str(first_stem or "").strip()
    base = os.path.basename(str(out_dir or "").rstrip("/\\")) or ""
    if stem and base:
        return ("%s → %s" % (stem, base))[:160]
    return (stem or base or "合并任务")[:160]


def _resolve_output(files, picture_index, output_dir, output_name):
    out_dir = os.path.abspath(str(output_dir or ""))
    if not out_dir:
        raise ValueError("请选择输出目录")
    if not tasks_mod.path_allowed(out_dir):
        raise ValueError("输出目录不在授权目录内：%s" % out_dir)
    if not os.path.isdir(out_dir):
        try:
            os.makedirs(out_dir, exist_ok=True)
        except Exception as e:
            raise ValueError("无法创建输出目录：%s" % e)

    pic = files[int(picture_index)]
    base = os.path.splitext(pic["name"])[0]
    out_name = str(output_name or "").strip() or (base + " - 多音轨")
    out_name = out_name.replace("/", "_").replace("\\", "_").replace("\x00", "")
    if not out_name.lower().endswith(".mkv"):
        out_name += ".mkv"
    out_path = os.path.join(out_dir, out_name)

    need = int(float(pic["size"]) * 1.1) + 64 * 1024 * 1024
    try:
        free = shutil.disk_usage(out_dir).free
    except Exception:
        free = 0
    if free and free < need:
        raise ValueError("输出目录剩余空间不足：需要约 %s，可用 %s"
                         % (_size_human(need), _size_human(free)))
    return out_path


def _unique_existing(path):
    """新建任务时避免覆盖已有文件；编辑/重跑时沿用原路径。"""
    p = Path(path)
    if not p.exists():
        return str(p)
    stem, suffix = p.stem, p.suffix
    for i in range(2, 1000):
        cand = p.with_name("%s (%d)%s" % (stem, i, suffix))
        if not cand.exists():
            return str(cand)
    return str(p.with_name("%s (%d)%s" % (stem, int(time.time()), suffix)))


def create_task(files, picture_index: int, tracks, output_dir: str,
                output_name: str = "", confirm_mismatch: bool = False) -> dict:
    norm = _normalize_files(files, picture_index)
    _check_duration(norm, confirm_mismatch)
    trk = _normalize_tracks(norm, tracks)
    out_path = _resolve_output(norm, picture_index, output_dir, output_name)
    out_path = _unique_existing(out_path)
    pic = norm[int(picture_index)]
    name = _task_display_name(
        os.path.splitext(os.path.basename(pic.get("path") or pic.get("name") or ""))[0],
        os.path.dirname(out_path))

    c = _conn()
    now = time.time()
    cur = c.execute(
        "INSERT INTO merge_tasks (name, files_json, tracks_json, output_path, "
        "picture_index, status, progress, stage, message, log, duration, created_at) "
        "VALUES (?,?,?,?,?,'pending','0','待开始','',?,0,?)",
        (name, json.dumps(norm, ensure_ascii=False),
         json.dumps(trk, ensure_ascii=False), out_path,
         int(picture_index), "", now))
    c.commit()
    return get_task(cur.lastrowid)


def normalize_files(paths, titles=None, langs=None):
    """供转存任务复用：按顺序探测一组本地文件（0 = 主画面）。"""
    items = []
    for i, p in enumerate(paths or []):
        items.append({
            "path": p,
            "title": (titles or [None] * len(paths))[i] if titles else "",
            "language": (langs or [None] * len(paths))[i] if langs else "",
        })
    return _normalize_files(items, 0)


def normalize_lang(code) -> str:
    return _norm_lang(code)


def lang_rank(code):
    return _lang_rank(code)


def lang_title(code) -> str:
    return _lang_title(code)


def create_internal_task(norm, tracks, output_path: str,
                         transfer_run_id: int = 0) -> dict:
    """转存任务专用：精确输出路径、同名覆盖、不进入合并中心列表。"""
    norm = list(norm or [])
    if len(norm) < 2:
        raise ValueError("至少需要主画面和 1 个副音轨文件")
    trk = _normalize_tracks(norm, tracks)
    out_path = os.path.abspath(str(output_path or ""))
    if not out_path:
        raise ValueError("输出路径为空")
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    name = os.path.basename(out_path)
    c = _conn()
    now = time.time()
    cur = c.execute(
        "INSERT INTO merge_tasks (name, files_json, tracks_json, output_path, "
        "picture_index, status, progress, stage, message, log, duration, "
        "origin, transfer_run_id, created_at) "
        "VALUES (?,?,?,?,?,'pending','0','待开始','',?,0,'transfer',?,?)",
        (name, json.dumps(norm, ensure_ascii=False),
         json.dumps(trk, ensure_ascii=False), out_path, 0, "",
         int(transfer_run_id), now))
    c.commit()
    return get_task(cur.lastrowid)


def update_task(tid: int, files, picture_index: int, tracks, output_dir: str,
                output_name: str = "", confirm_mismatch: bool = False) -> dict:
    t = _require(tid)
    if int(t.get("batch_id") or 0):
        raise ValueError("批量任务不能单独编辑，请在批次里调整音轨顺序")
    if t["status"] in ("queued", "running"):
        raise ValueError("任务正在执行，请先暂停再编辑")
    if t["status"] == "done":
        raise ValueError("已完成的任务不能编辑")
    norm = _normalize_files(files, picture_index)
    _check_duration(norm, confirm_mismatch)
    trk = _normalize_tracks(norm, tracks)
    out_path = _resolve_output(norm, picture_index, output_dir, output_name)

    # 改了输出位置：清理旧半成品
    if out_path != t["output_path"]:
        _cleanup_partial(t["output_path"])

    pic = norm[int(picture_index)]
    name = _task_display_name(
        os.path.splitext(os.path.basename(pic.get("path") or pic.get("name") or ""))[0],
        os.path.dirname(out_path))

    c = _conn()
    c.execute(
        "UPDATE merge_tasks SET files_json=?, tracks_json=?, output_path=?, "
        "picture_index=?, name=?, status='pending', progress=0, stage='待开始', "
        "message='', log='', duration=0, started_at=NULL, finished_at=NULL WHERE id=?",
        (json.dumps(norm, ensure_ascii=False), json.dumps(trk, ensure_ascii=False),
         out_path, int(picture_index), name, int(tid)))
    c.commit()
    return get_task(tid)


# ---------------- 开始 / 暂停 / 删除 ----------------

def _queue_task(tid):
    ensure_worker()
    _update(tid, status="queued", stage="排队中", message="",
            progress=0, started_at=None, finished_at=None)
    _QUEUE.put(int(tid))


def start_task(tid: int):
    t = _require(tid)
    if t["status"] in ("queued", "running"):
        return t
    if t["status"] == "paused":
        p = _PROCS.get(int(tid))
        if p and p.poll() is None:
            try:
                os.kill(p.pid, signal.SIGCONT)
            except Exception:
                pass
            _update(tid, status="running", stage="合并中", message="")
            return get_task(tid)
        # 进程已不存在（如应用重启）：从零重新开始
        _cleanup_partial(t["output_path"])
    elif t["status"] in ("failed", "cancelled"):
        _cleanup_partial(t["output_path"])
    elif t["status"] != "pending":
        raise ValueError("当前状态无法开始")
    _queue_task(tid)
    return get_task(tid)


def pause_task(tid: int):
    t = _require(tid)
    if t["status"] == "running":
        p = _PROCS.get(int(tid))
        if p and p.poll() is None:
            try:
                os.kill(p.pid, signal.SIGSTOP)
            except Exception:
                pass
        _update(tid, status="paused", stage="已暂停", message="已暂停，点开始继续")
    elif t["status"] == "queued":
        _update(tid, status="paused", stage="已暂停", message="排队中已暂停")
    elif t["status"] == "paused":
        pass
    else:
        raise ValueError("当前状态无法暂停")
    return get_task(tid)


def start_all() -> int:
    c = _conn()
    # 与列表显示顺序一致（列表按 id DESC，最新创建的在上），逐个入队；
    # worker 只有一个，天然串行，同一时间最多跑 1 条。
    rows = c.execute("SELECT id FROM merge_tasks WHERE COALESCE(batch_id,0)=0 AND "
                     "COALESCE(origin,'manual')='manual' AND "
                     "status IN ('pending','paused','failed','cancelled') "
                     "ORDER BY id DESC").fetchall()
    n = 0
    for r in rows:
        try:
            start_task(r["id"])
            n += 1
        except Exception:
            pass
    return n


def pause_all() -> int:
    c = _conn()
    rows = c.execute("SELECT id FROM merge_tasks WHERE "
                     "COALESCE(origin,'manual')='manual' AND "
                     "status IN ('queued','running') "
                     "ORDER BY id").fetchall()
    n = 0
    for r in rows:
        try:
            pause_task(r["id"])
            n += 1
        except Exception:
            pass
    return n


def delete_task(tid: int):
    """删除任务：未完成的同时删半成品；已完成只删记录，保留成品。"""
    t = _require(tid)
    with _CANCEL_LOCK:
        _CANCEL.add(int(tid))
    p = _PROCS.get(int(tid))
    if p and p.poll() is None:
        try:
            os.kill(p.pid, signal.SIGKILL)
        except Exception:
            try:
                p.kill()
            except Exception:
                pass
    if t["status"] != "done":
        _cleanup_partial(t["output_path"])
    c = _conn()
    c.execute("DELETE FROM merge_tasks WHERE id=?", (int(tid),))
    c.execute("DELETE FROM merge_list_items WHERE task_id=?", (int(tid),))
    c.commit()
    _PROCS.pop(int(tid), None)
    return True


def cancel_task(tid: int):
    """兼容旧接口：取消 = 删除未完成任务的执行，但保留记录为已取消。"""
    t = _require(tid)
    _update(tid, status="cancelled", stage="已取消", message="已取消",
            finished_at=time.time())
    p = _PROCS.get(int(tid))
    if p and p.poll() is None:
        try:
            os.kill(p.pid, signal.SIGKILL)
        except Exception:
            pass
    return True


def cancel_transfer_run(run_id: int) -> int:
    """转存任务被停止/重启时，终止它派生的内部合并任务。"""
    c = _conn()
    rows = c.execute(
        "SELECT id FROM merge_tasks WHERE COALESCE(origin,'manual')='transfer' "
        "AND transfer_run_id=? AND status IN "
        "('pending','queued','running','paused','failed')",
        (int(run_id),)).fetchall()
    n = 0
    for r in rows:
        try:
            t = get_task(int(r["id"]))
            cancel_task(int(r["id"]))
            if t and t.get("status") != "done":
                _cleanup_partial(t.get("output_path") or "")
            n += 1
        except Exception:
            pass
    return n


def clear_tasks():
    """清空合并记录（只清已完成；批次子任务由批次删除，单独保留）。"""
    c = _conn()
    cur = c.execute("DELETE FROM merge_tasks WHERE status='done' "
                    "AND COALESCE(batch_id,0)=0 "
                    "AND COALESCE(origin,'manual')='manual'")
    c.commit()
    return cur.rowcount


# ---------------- 执行 ----------------

def start():
    ensure_worker()


def ensure_worker():
    global _STARTED
    with _START_LOCK:
        if _STARTED:
            return
        _STARTED = True
    # 重启后残留的 queued/running 已无进程：running 回退为待开始，queued 回退为待开始
    try:
        c = _conn()
        c.execute("UPDATE merge_tasks SET status='paused', stage='已暂停', "
                  "message='应用重启，点开始继续' WHERE status IN ('queued','running')")
        c.commit()
    except Exception:
        pass
    try:
        _rebuild_list_items()
    except Exception:
        pass
    threading.Thread(target=_worker_loop, daemon=True, name="merge-worker").start()


def _worker_loop():
    while True:
        tid = _QUEUE.get()
        try:
            t = get_task(tid)
            if not t or t["status"] != "queued":
                continue
            _run_task(tid)
        except Exception as e:
            try:
                _update(tid, status="failed", stage="失败", message=str(e),
                        finished_at=time.time())
            except Exception:
                pass
            print("[merge] task %s failed: %s" % (tid, e), flush=True)
        finally:
            _PROCS.pop(int(tid), None)
            _QUEUE.task_done()


def _build_cmd(files, tracks, picture_index, out_path):
    ff = _ffmpeg_bin()
    cmd = [ff, "-y", "-hide_banner", "-loglevel", "warning",
           "-progress", "pipe:1", "-nostats"]
    for f in files:
        cmd += ["-i", f["path"]]
    cmd += ["-map", "%d:v:0" % int(picture_index)]

    for i, t in enumerate(tracks):
        cmd += ["-map", "%d:a:%d" % (int(t["f"]), int(t["a"]))]
        title = (t.get("title") or "").strip() or ("音轨 %d" % (i + 1))
        lang = (t.get("language") or "und").strip() or "und"
        cmd += ["-metadata:s:a:%d" % i, "title=" + title,
                "-metadata:s:a:%d" % i, "language=" + lang]

    cmd += ["-c", "copy", "-disposition:a:0", "default"]
    for k in range(1, len(tracks)):
        cmd += ["-disposition:a:%d" % k, "0"]
    cmd += [out_path]
    return cmd


def _run_task(tid):
    t = get_task(tid)
    if not t:
        return
    files = t["files"]
    tracks = t["tracks"]
    out_path = t["output_path"]
    total = max([float(f.get("duration") or 0) for f in files] or [0])

    _update(tid, status="running", stage="准备中", message="",
            progress=0, started_at=time.time())

    err_path = out_path + ".merge.log"
    t0 = time.time()
    cmd = _build_cmd(files, tracks, t["picture_index"], out_path)
    try:
        # stderr 用二进制文件接收：ffmpeg 可能输出非 UTF-8 字节（老片源元数据），
        # 文本模式会在写入时抛 UnicodeEncodeError。stdout 只有 -progress 的 ASCII。
        with open(err_path, "wb") as ef:
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=ef,
                                    text=True, bufsize=1)
            _PROCS[int(tid)] = proc
            _update(tid, stage="合并中",
                    message="%d 条音轨 · 视频/音频原样复制" % len(tracks))
            last_pct = -1.0
            last_t = 0.0
            try:
                for line in proc.stdout:
                    if not line:
                        continue
                    line = line.strip()
                    if line.startswith("out_time_us="):
                        try:
                            us = int(line.split("=", 1)[1] or 0)
                        except Exception:
                            continue
                        pct = 99.0
                        if total > 0:
                            pct = min(99.0, us / 1e6 / total * 100.0)
                        now = time.time()
                        if pct - last_pct >= 0.8 or now - last_t >= 1.0:
                            last_pct, last_t = pct, now
                            _update(tid, progress=round(pct, 1))
            finally:
                rc = proc.wait()

        with _CANCEL_LOCK:
            cancelled = int(tid) in _CANCEL
        log_tail = ""
        try:
            with open(err_path, "r", encoding="utf-8", errors="replace") as ef:
                log_tail = ef.read()[-6000:]
        except Exception:
            pass
        try:
            os.remove(err_path)
        except Exception:
            pass

        latest = get_task(tid)
        if latest is None:
            return
        if cancelled or latest["status"] == "cancelled":
            _cleanup_partial(out_path)
            _update(tid, status="cancelled", stage="已取消",
                    message="已取消", log=log_tail, finished_at=time.time(),
                    duration=round(time.time() - t0, 1))
        elif latest["status"] == "paused":
            # 暂停时进程被 SIGSTOP，正常不会走到这里；保险起见保留半成品
            _update(tid, stage="已暂停", finished_at=None)
        elif rc != 0:
            _cleanup_partial(out_path)
            _update(tid, status="failed", stage="失败",
                    message=(log_tail.strip().splitlines()[-1] if log_tail.strip()
                             else "ffmpeg 退出码 %d" % rc),
                    log=log_tail, finished_at=time.time(),
                    duration=round(time.time() - t0, 1))
        elif not os.path.isfile(out_path):
            _update(tid, status="failed", stage="失败",
                    message="ffmpeg 未生成输出文件", log=log_tail,
                    finished_at=time.time(), duration=round(time.time() - t0, 1))
        else:
            _update(tid, status="done", stage="已完成", progress=100,
                    message="已生成 %s（%s）" % (os.path.basename(out_path),
                                             _size_human(os.path.getsize(out_path))),
                    log=log_tail, finished_at=time.time(),
                    duration=round(time.time() - t0, 1))
    except Exception as e:
        _cleanup_partial(out_path)
        _update(tid, status="failed", stage="失败", message=str(e),
                finished_at=time.time(), duration=round(time.time() - t0, 1))
    finally:
        with _CANCEL_LOCK:
            _CANCEL.discard(int(tid))


def _cleanup_partial(path):
    try:
        if path and os.path.isfile(path):
            os.remove(path)
    except Exception:
        pass


def shutdown():
    """应用停止时杀掉所有 ffmpeg（含 SIGSTOP 暂停中的），避免孤儿进程。"""
    for tid, p in list(_PROCS.items()):
        try:
            if p and p.poll() is None:
                os.kill(p.pid, signal.SIGKILL)
        except Exception:
            try:
                p.kill()
            except Exception:
                pass
    _PROCS.clear()


# ==================== 批量合并 ====================

_BATCH_VIDEO_RX = re.compile(r"\.(?:mkv|mp4|avi|mov|ts|m2ts|wmv|flv|webm|rmvb|m4v)$", re.I)
_LANG_TITLES = {
    "chi": "中文", "zho": "中文", "eng": "英文", "yue": "粤语",
    "jpn": "日语", "kor": "韩语", "und": "未标注",
}
_LANG_ORDER = {"chi": 0, "zho": 0, "eng": 1, "yue": 2}
_SCAN_WORKERS = 4
_SCAN_TTL = 1800
_SCAN_JOBS = {}
_SCAN_LOCK = threading.Lock()


class _ScanCancelled(Exception):
    pass


def _norm_lang(v) -> str:
    s = str(v or "").strip().lower()
    if not s:
        return "und"
    if len(s) > 12:
        s = s[:12]
    return s


def _lang_rank(code):
    c = _norm_lang(code)
    return (_LANG_ORDER.get(c, 3), c)


def _lang_title(code) -> str:
    c = _norm_lang(code)
    return _LANG_TITLES.get(c, c)


def _mode_lang(langs):
    """非 und 语言代码的众数；没有非 und 时返回 None。"""
    cnt = {}
    for x in langs:
        c = _norm_lang(x)
        if c != "und":
            cnt[c] = cnt.get(c, 0) + 1
    if not cnt:
        return None
    return sorted(cnt.items(), key=lambda kv: (-kv[1], _lang_rank(kv[0])))[0][0]


def _detect_folder_lang(paths, info):
    """一个副音轨文件夹的语言代码：每个文件都含该语言音频流才算识别成功。"""
    sets = []
    for p in paths:
        inf = info.get(p) or {}
        langs = {_norm_lang(a.get("language")) for a in (inf.get("audios") or [])}
        langs.discard("und")
        sets.append(langs)
    if not sets:
        return None
    common = set.intersection(*sets)
    if not common:
        return None
    return sorted(common, key=_lang_rank)[0]


def _scan_video_dir(path):
    p = os.path.abspath(str(path or ""))
    if not p or not os.path.isdir(p):
        raise ValueError("文件夹不存在：%s" % (path or "未选择"))
    files, dups = {}, {}
    try:
        with os.scandir(p) as it:
            for e in it:
                try:
                    if not e.is_file():
                        continue
                except OSError:
                    continue
                if not _BATCH_VIDEO_RX.search(e.name):
                    continue
                stem = os.path.splitext(e.name)[0]
                if stem in files:
                    dups.setdefault(stem, [files[stem]]).append(e.path)
                else:
                    files[stem] = e.path
    except OSError as ex:
        raise ValueError("无法读取文件夹：%s（%s）" % (p, ex))
    return p, files, dups


def _prune_scans():
    now = time.time()
    with _SCAN_LOCK:
        for k in list(_SCAN_JOBS):
            j = _SCAN_JOBS[k]
            if j.get("status") == "running":
                continue
            if now - float(j.get("created_at") or 0) > _SCAN_TTL:
                _SCAN_JOBS.pop(k, None)


def start_scan(picture_dir, sub_dirs, ignore_mismatch=False, lang_overrides=None):
    _prune_scans()
    subs = [str(x or "").strip() for x in (sub_dirs or []) if str(x or "").strip()]
    if not subs:
        raise ValueError("请至少添加 1 个副音轨文件夹")
    for d in [str(picture_dir or "").strip()] + subs:
        if not tasks_mod.path_allowed(os.path.abspath(d)):
            raise ValueError("文件夹不在授权目录内：%s" % d)
    job = {
        "id": uuid.uuid4().hex,
        "status": "running",
        "phase": "扫描目录",
        "total": 0,
        "scanned": 0,
        "cancel": False,
        "created_at": time.time(),
        "error": "",
        "ok": False,
        "result": None,
        "picture_dir": str(picture_dir or "").strip(),
        "sub_dirs": subs,
        "ignore_mismatch": bool(ignore_mismatch),
        "lang_overrides": {str(k): v for k, v in (lang_overrides or {}).items()},
        "_files_info": {},
        "_episodes": {},
        "_pdir": "",
        "_sub_dirs": [],
    }
    with _SCAN_LOCK:
        _SCAN_JOBS[job["id"]] = job
    threading.Thread(target=_scan_worker, args=(job,), daemon=True,
                     name="merge-scan").start()
    return {"job": job["id"]}


def _scan_worker(job):
    try:
        result = _do_scan(job)
        with _SCAN_LOCK:
            job["result"] = result
            job["ok"] = bool(result.get("ok"))
            job["status"] = "done" if result.get("ok") else "failed"
            job["phase"] = "预检通过" if result.get("ok") else "存在不匹配"
    except _ScanCancelled:
        with _SCAN_LOCK:
            job["status"] = "cancelled"
            job["phase"] = "已取消"
    except Exception as ex:
        with _SCAN_LOCK:
            job["status"] = "error"
            job["phase"] = "预检失败"
            job["error"] = str(ex)


def _do_scan(job):
    job["phase"] = "扫描目录"
    pdir, pfiles, pdups = _scan_video_dir(job.get("picture_dir"))
    if not pfiles:
        raise ValueError("主画面文件夹里没有视频文件")
    subs = []
    for d in job.get("sub_dirs") or []:
        sd, sf, sdups = _scan_video_dir(d)
        subs.append({"dir": sd, "files": sf, "dups": sdups})

    job["phase"] = "比对文件名"
    pstems = set(pfiles)
    complete = [s for s in sorted(pstems, key=_natural_key)
                if all(s in sub["files"] for sub in subs)]

    missing, extra = [], []
    for i, sub in enumerate(subs):
        miss = sorted(pstems - set(sub["files"]), key=_natural_key)
        ext = sorted(set(sub["files"]) - pstems, key=_natural_key)
        if miss:
            missing.append({"key": "sub:%d" % i, "sub": i, "dir": sub["dir"],
                            "count": len(miss), "stems": miss[:200]})
        if ext:
            extra.append({"key": "sub:%d" % i, "sub": i, "dir": sub["dir"],
                          "count": len(ext), "stems": ext[:200]})

    dups = []
    for label, dd in [("主画面", pdups)] + [
            ("副音轨 %d" % (i + 1), sub["dups"]) for i, sub in enumerate(subs)]:
        for stem in sorted(dd, key=_natural_key):
            dups.append({"where": label, "stem": stem,
                         "files": dd[stem][:10], "count": len(dd[stem])})

    paths, seen = [], set()
    for s in complete:
        for p in [pfiles[s]] + [sub["files"][s] for sub in subs]:
            if p not in seen:
                seen.add(p)
                paths.append(p)

    job["total"] = len(paths)
    job["scanned"] = 0
    job["phase"] = "读取媒体信息"
    info, probe_failed = {}, []
    lock = threading.Lock()

    def _work(p):
        if job.get("cancel"):
            return
        try:
            inf = probe(p)
        except Exception as ex:
            with lock:
                probe_failed.append({"path": p, "error": str(ex)})
        else:
            with lock:
                info[p] = inf
        finally:
            with lock:
                job["scanned"] = int(job.get("scanned") or 0) + 1

    with ThreadPoolExecutor(max_workers=_SCAN_WORKERS) as ex:
        list(ex.map(_work, paths))
    if job.get("cancel"):
        raise _ScanCancelled()

    job["phase"] = "校验时长与音轨"
    no_video = [{"stem": s, "path": pfiles[s]} for s in complete
                if pfiles[s] in info and not info[pfiles[s]].get("video")]
    no_audio = []
    for i, sub in enumerate(subs):
        for s in complete:
            p = sub["files"][s]
            if p in info and not (info[p].get("audios") or []):
                no_audio.append({"key": "sub:%d" % i, "sub": i,
                                 "stem": s, "path": p})

    duration_mismatch = []
    if not job.get("ignore_mismatch"):
        for s in complete:
            items = [(os.path.basename(pfiles[s]),
                      info[pfiles[s]].get("duration") or 0)]
            for sub in subs:
                p = sub["files"][s]
                items.append((os.path.basename(p), info[p].get("duration") or 0))
            secs = [(n, int(round(float(d or 0)))) for n, d in items
                    if float(d or 0) > 0]
            if len(secs) >= 2 and len({x[1] for x in secs}) > 1:
                duration_mismatch.append({
                    "stem": s,
                    "items": [{"name": n, "seconds": sec} for n, sec in secs],
                })

    # -------- 音轨类别 --------
    categories = []
    max_pic_audio = 0
    for s in complete:
        max_pic_audio = max(max_pic_audio,
                            len(info[pfiles[s]].get("audios") or []))
    for k in range(max_pic_audio):
        langs = []
        for s in complete:
            auds = info[pfiles[s]].get("audios") or []
            if len(auds) > k:
                langs.append(_norm_lang((auds[k] or {}).get("language")))
        code = _mode_lang(langs) or "und"
        categories.append({
            "key": "pic:%d" % k, "source": "pic", "index": k,
            "lang": code, "title": _lang_title(code),
            "count": len(langs), "missing": len(complete) - len(langs),
        })

    lang_failed = []
    for i, sub in enumerate(subs):
        ov = (job.get("lang_overrides") or {}).get("sub:%d" % i)
        code = None
        if str(ov or "").strip():
            code = _norm_lang(ov)
        else:
            code = _detect_folder_lang([sub["files"][s] for s in complete], info)
        if not code:
            lang_failed.append({"key": "sub:%d" % i, "sub": i,
                                "dir": sub["dir"], "count": len(complete)})
            code = "und"
        categories.append({
            "key": "sub:%d" % i, "source": "sub", "index": i,
            "lang": code, "title": _lang_title(code),
            "count": len(complete), "missing": 0,
        })

    # 初始顺序：中文 → 英文 → 粤语 → 其他；同代码保持原列表顺序（稳定排序）
    categories.sort(key=lambda c: _lang_rank(c.get("lang")))

    ok = (bool(complete)
          and len(complete) == len(pstems)
          and not missing and not extra and not dups
          and not duration_mismatch and not lang_failed
          and not probe_failed and not no_video and not no_audio)

    job["_episodes"] = {
        s: {"pic": pfiles[s], "subs": [sub["files"][s] for sub in subs]}
        for s in complete
    }
    job["_files_info"] = info
    job["_pdir"] = pdir
    job["_sub_dirs"] = [sub["dir"] for sub in subs]

    return {
        "ok": ok,
        "total": len(pstems),
        "matched": len(complete),
        "missing": missing,
        "extra": extra,
        "duplicates": dups[:200],
        "duration_mismatch": duration_mismatch[:200],
        "duration_mismatch_count": len(duration_mismatch),
        "lang_failed": lang_failed,
        "no_video": no_video[:200],
        "no_audio": no_audio[:200],
        "probe_failed": probe_failed[:200],
        "categories": categories,
    }


def scan_job(jid: str) -> dict:
    with _SCAN_LOCK:
        j = _SCAN_JOBS.get(str(jid or ""))
        if not j:
            raise ValueError("预检任务不存在或已过期，请重新预检")
        out = {
            "job": j["id"],
            "status": j["status"],
            "phase": j.get("phase") or "",
            "total": int(j.get("total") or 0),
            "scanned": int(j.get("scanned") or 0),
            "error": j.get("error") or "",
            "ok": bool(j.get("ok")),
            "result": j.get("result"),
        }
    return out


def cancel_scan(jid: str):
    with _SCAN_LOCK:
        j = _SCAN_JOBS.get(str(jid or ""))
        if j and j.get("status") == "running":
            j["cancel"] = True
            return True
    return False


def update_scan_langs(jid: str, lang_overrides=None) -> dict:
    """预检完成后手动指定副音轨语言：用已缓存的媒体信息重算类别，无需重新扫描。"""
    with _SCAN_LOCK:
        job = _SCAN_JOBS.get(str(jid or ""))
        if not job or not job.get("result"):
            raise ValueError("预检任务不存在或已过期，请重新预检")
        result = job["result"]
        info = job.get("_files_info") or {}
        episodes = job.get("_episodes") or {}
        sub_dirs = list(job.get("_sub_dirs") or [])
        merged = dict(job.get("lang_overrides") or {})
        for k, v in (lang_overrides or {}).items():
            merged[str(k)] = str(v or "")

        cats = [dict(c) for c in (result.get("categories") or [])]
        by_key = {c.get("key"): c for c in cats}
        lang_failed = []
        for i, sub_dir in enumerate(sub_dirs):
            key = "sub:%d" % i
            ov = str(merged.get(key) or "").strip()
            code = _norm_lang(ov) if ov else None
            if not code:
                paths = []
                for stem in sorted(episodes, key=_natural_key):
                    subs = episodes[stem].get("subs") or []
                    if i < len(subs):
                        paths.append(subs[i])
                code = _detect_folder_lang(paths, info)
            if not code:
                lang_failed.append({"key": key, "sub": i, "dir": sub_dir,
                                    "count": len(episodes)})
                code = "und"
            cat = by_key.get(key)
            if cat is not None:
                cat["lang"] = code
                cat["title"] = _lang_title(code)

        cats.sort(key=lambda c: _lang_rank(c.get("lang")))
        base_ok = (int(result.get("matched") or 0) > 0
                   and int(result.get("matched") or 0) == int(result.get("total") or 0)
                   and not result.get("missing")
                   and not result.get("extra")
                   and not result.get("duplicates")
                   and not result.get("duration_mismatch")
                   and not result.get("probe_failed")
                   and not result.get("no_video")
                   and not result.get("no_audio"))
        ok = bool(base_ok and not lang_failed)

        result["categories"] = cats
        result["lang_failed"] = lang_failed
        result["ok"] = ok
        job["lang_overrides"] = merged
        job["ok"] = ok
        job["status"] = "done" if ok else "failed"
        job["phase"] = "预检通过" if ok else "存在不匹配"
        return {"ok": ok, "status": job["status"], "result": result}


def _normalize_categories(raw, job):
    base_list = list((job.get("result") or {}).get("categories") or [])
    by_key = {c["key"]: c for c in base_list}
    out, used = [], set()
    for item in (raw or []):
        if not isinstance(item, dict):
            continue
        key = str(item.get("key") or "")
        base = by_key.get(key)
        if not base or key in used:
            continue
        used.add(key)
        lang = _norm_lang(item.get("lang", base.get("lang")))
        title = str(item.get("title") or "").strip()[:80] or _lang_title(lang)
        row = dict(base)
        row["lang"] = lang
        row["title"] = title
        out.append(row)
    for c in base_list:
        if c["key"] not in used:
            out.append(dict(c))
    if not out:
        raise ValueError("没有可用的音轨类别")
    return out


def _pick_audio(audios, lang):
    auds = audios or []
    if not auds:
        return None
    code = _norm_lang(lang)
    for i, a in enumerate(auds):
        if _norm_lang((a or {}).get("language")) == code:
            return i
    return 0


def _same_dir(a, b):
    try:
        return os.path.realpath(a) == os.path.realpath(b)
    except Exception:
        return os.path.normpath(a) == os.path.normpath(b)


def create_batch(scan_id: str, categories=None, output_dir: str = "",
                 name: str = "") -> dict:
    with _SCAN_LOCK:
        job = _SCAN_JOBS.get(str(scan_id or ""))
        if not job or job.get("status") != "done" or not job.get("ok"):
            raise ValueError("预检未通过或已过期，请重新预检")
        episodes = dict(job.get("_episodes") or {})
        info = dict(job.get("_files_info") or {})
        pdir = job.get("_pdir") or ""
        sub_dirs = list(job.get("_sub_dirs") or [])
        ignore_mismatch = bool(job.get("ignore_mismatch"))
        cats = _normalize_categories(categories, job)

    out_dir = os.path.abspath(str(output_dir or ""))
    if not out_dir:
        raise ValueError("请选择输出目录")
    if not tasks_mod.path_allowed(out_dir):
        raise ValueError("输出目录不在授权目录内：%s" % out_dir)
    for d in [pdir] + sub_dirs:
        if _same_dir(out_dir, d):
            raise ValueError("输出目录不能是主画面文件夹或副音轨文件夹本身：%s" % out_dir)
    if not os.path.isdir(out_dir):
        try:
            os.makedirs(out_dir, exist_ok=True)
        except Exception as ex:
            raise ValueError("无法创建输出目录：%s" % ex)

    pic_size = sum(int((info.get(ep.get("pic")) or {}).get("size") or 0)
                   for ep in episodes.values())
    need = int(pic_size * 1.1) + 128 * 1024 * 1024
    try:
        free = shutil.disk_usage(out_dir).free
    except Exception:
        free = 0
    if free and free < need:
        raise ValueError("输出目录剩余空间不足：需要约 %s，可用 %s"
                         % (_size_human(need), _size_human(free)))

    now = time.time()
    bname = _task_display_name(sorted(episodes, key=_natural_key)[0] if episodes else "", out_dir)
    c = _conn()
    cur = c.execute(
        "INSERT INTO merge_batches (name, picture_dir, sub_dirs_json, "
        "categories_json, output_dir, ignore_mismatch, created_at) "
        "VALUES (?,?,?,?,?,?,?)",
        (bname, pdir, json.dumps(sub_dirs, ensure_ascii=False),
         json.dumps(cats, ensure_ascii=False), out_dir,
         1 if ignore_mismatch else 0, now))
    bid = int(cur.lastrowid)

    rows = []
    skipped = []
    for order, stem in enumerate(sorted(episodes, key=_natural_key)):
        ep = episodes[stem]
        pinfo = info.get(ep["pic"])
        if not pinfo:
            skipped.append(stem)
            continue
        files = [{
            "path": pinfo["path"], "name": pinfo["name"],
            "size": pinfo["size"], "duration": pinfo["duration"],
            "video": pinfo["video"], "audios": pinfo["audios"],
            "subtitle_count": pinfo.get("subtitle_count", 0),
            "title": stem, "language": "",
        }]
        for sub_path in ep["subs"]:
            si = info.get(sub_path)
            if not si:
                files = None
                break
            files.append({
                "path": si["path"], "name": si["name"],
                "size": si["size"], "duration": si["duration"],
                "video": si["video"], "audios": si["audios"],
                "subtitle_count": si.get("subtitle_count", 0),
                "title": "", "language": "",
            })
        if not files:
            skipped.append(stem)
            continue

        tracks = []
        for cat in cats:
            if cat["source"] == "pic":
                k = int(cat["index"])
                if k < len(files[0].get("audios") or []):
                    tracks.append({
                        "f": 0, "a": k, "src": cat["key"],
                        "title": cat["title"] or _lang_title(cat["lang"]),
                        "language": _norm_lang(cat["lang"]),
                    })
            else:
                i = int(cat["index"])
                fi = 1 + i
                if fi >= len(files):
                    continue
                ai = _pick_audio(files[fi].get("audios"), cat["lang"])
                if ai is None:
                    continue
                tracks.append({
                    "f": fi, "a": ai, "src": cat["key"],
                    "title": cat["title"] or _lang_title(cat["lang"]),
                    "language": _norm_lang(cat["lang"]),
                })
        if not tracks:
            skipped.append(stem)
            continue

        out_path = os.path.join(out_dir, stem + ".mkv")
        rows.append((
            stem + ".mkv", json.dumps(files, ensure_ascii=False),
            json.dumps(tracks, ensure_ascii=False), out_path, 0,
            "pending", "待开始", now, bid, order,
        ))

    if not rows:
        c.execute("DELETE FROM merge_batches WHERE id=?", (bid,))
        c.commit()
        raise ValueError("没有可创建的任务")

    c.executemany(
        "INSERT INTO merge_tasks (name, files_json, tracks_json, output_path, "
        "picture_index, status, stage, created_at, batch_id, batch_order) "
        "VALUES (?,?,?,?,?,?,?,?,?,?)", rows)
    c.execute(
        "INSERT OR REPLACE INTO merge_list_items "
        "(task_id,batch_id,name,status,progress,output_path,seq,updated_at) "
        "SELECT id,batch_id,name,status,progress,output_path,batch_order,? "
        "FROM merge_tasks WHERE batch_id=?", (time.time(), int(bid)))
    c.commit()
    out = get_batch(bid)
    out["skipped"] = skipped[:200]
    out["skipped_count"] = len(skipped)
    return out


# -------- 批次查询 / 操作 --------

def _batch_counts(bid):
    c = _conn()
    rows = c.execute("SELECT status, COUNT(*) n FROM merge_tasks WHERE batch_id=? "
                     "GROUP BY status", (int(bid),)).fetchall()
    return {r["status"]: int(r["n"]) for r in rows}


def _batch_status(counts):
    total = sum(counts.values())
    done = counts.get("done", 0)
    if total == 0:
        return "empty"
    if done == total:
        return "done"
    if counts.get("running") or counts.get("queued"):
        return "running"
    if counts.get("pending"):
        return "pending"
    if counts.get("paused"):
        return "paused"
    if counts.get("failed") or counts.get("cancelled"):
        return "failed"
    return "pending"


def _batch_public(row, counts=None):
    if counts is None:
        counts = _batch_counts(row["id"])
    try:
        subs = json.loads(row["sub_dirs_json"] or "[]")
    except Exception:
        subs = []
    try:
        cats = json.loads(row["categories_json"] or "[]")
    except Exception:
        cats = []
    total = sum(counts.values())
    return {
        "id": int(row["id"]),
        "name": row["name"],
        "picture_dir": row["picture_dir"],
        "sub_dirs": subs,
        "output_dir": row["output_dir"],
        "categories": cats,
        "ignore_mismatch": bool(row["ignore_mismatch"]),
        "created_at": row["created_at"],
        "finished_at": row["finished_at"],
        "total": total,
        "done": counts.get("done", 0),
        "failed": counts.get("failed", 0),
        "running": counts.get("running", 0) + counts.get("queued", 0),
        "pending": counts.get("pending", 0),
        "paused": counts.get("paused", 0),
        "status": _batch_status(counts),
    }


def list_batches() -> list:
    c = _conn()
    rows = c.execute("SELECT * FROM merge_batches ORDER BY id DESC").fetchall()
    return [_batch_public(r) for r in rows]


def get_batch(bid: int):
    c = _conn()
    row = c.execute("SELECT * FROM merge_batches WHERE id=?", (int(bid),)).fetchone()
    return _batch_public(row) if row else None


def _require_batch(bid):
    b = get_batch(bid)
    if not b:
        raise ValueError("批次不存在")
    return b


def list_batch_tasks(bid: int, offset: int = 0, limit: int = 0):
    b = _require_batch(bid)
    c = _conn()
    # 只查列表投影表，避免解析每条任务的 files/tracks 大 JSON
    rows = c.execute(
        "SELECT * FROM merge_list_items WHERE batch_id=?", (int(bid),)).fetchall()
    ordered = sorted(rows, key=lambda r: (_natural_key(r["name"]), int(r["task_id"])))
    total = len(ordered)
    if limit:
        ordered = ordered[int(offset):int(offset) + int(limit)]
    tasks = [{
        "id": int(r["task_id"]),
        "batch_id": int(r["batch_id"]),
        "name": r["name"],
        "status": r["status"],
        "progress": round(float(r["progress"] or 0), 1),
        "output_path": r["output_path"] or "",
    } for r in ordered]
    return {"batch": b, "total": total, "tasks": tasks}


def update_batch_categories(bid: int, categories) -> dict:
    b = _require_batch(bid)
    counts = _batch_counts(bid)
    if counts.get("running") or counts.get("queued"):
        raise ValueError("批次正在执行，请先暂停再调整音轨顺序")
    base_list = b.get("categories") or []
    by_key = {c["key"]: c for c in base_list}
    out, used = [], set()
    for item in (categories or []):
        if not isinstance(item, dict):
            continue
        key = str(item.get("key") or "")
        base = by_key.get(key)
        if not base or key in used:
            continue
        used.add(key)
        lang = _norm_lang(item.get("lang", base.get("lang")))
        title = str(item.get("title") or "").strip()[:80] or _lang_title(lang)
        row = dict(base)
        row["lang"] = lang
        row["title"] = title
        out.append(row)
    for c in base_list:
        if c["key"] not in used:
            out.append(dict(c))
    if not out:
        raise ValueError("没有可用的音轨类别")

    c = _conn()
    c.execute("UPDATE merge_batches SET categories_json=? WHERE id=?",
              (json.dumps(out, ensure_ascii=False), int(bid)))
    tasks = c.execute("SELECT id, tracks_json, files_json FROM merge_tasks "
                      "WHERE batch_id=?", (int(bid),)).fetchall()
    for t in tasks:
        try:
            tracks = json.loads(t["tracks_json"] or "[]")
            tfiles = json.loads(t["files_json"] or "[]")
        except Exception:
            continue
        by_src = {x.get("src"): x for x in tracks if x.get("src")}
        new_tracks = []
        for cat in out:
            tr = by_src.get(cat["key"])
            if not tr:
                continue
            lang = _norm_lang(cat.get("lang"))
            if cat.get("source") == "sub":
                fi = int(tr.get("f") or 0)
                if 0 <= fi < len(tfiles):
                    ai = _pick_audio((tfiles[fi] or {}).get("audios"), lang)
                    if ai is not None:
                        tr["a"] = ai
            tr["language"] = lang
            tr["title"] = cat.get("title") or _lang_title(lang)
            new_tracks.append(tr)
        for tr in tracks:
            if not tr.get("src"):
                new_tracks.append(tr)
        if new_tracks:
            c.execute("UPDATE merge_tasks SET tracks_json=? WHERE id=?",
                      (json.dumps(new_tracks, ensure_ascii=False), int(t["id"])))
    c.commit()
    return get_batch(bid)


def start_batch(bid: int) -> int:
    _require_batch(bid)
    c = _conn()
    rows = c.execute(
        "SELECT id FROM merge_tasks WHERE batch_id=? AND status IN "
        "('pending','paused','failed','cancelled') ORDER BY batch_order, id",
        (int(bid),)).fetchall()
    n = 0
    for r in rows:
        try:
            start_task(r["id"])
            n += 1
        except Exception:
            pass
    return n


def pause_batch(bid: int) -> int:
    _require_batch(bid)
    c = _conn()
    rows = c.execute(
        "SELECT id FROM merge_tasks WHERE batch_id=? AND status IN "
        "('queued','running') ORDER BY batch_order, id", (int(bid),)).fetchall()
    n = 0
    for r in rows:
        try:
            pause_task(r["id"])
            n += 1
        except Exception:
            pass
    return n


def delete_batch(bid: int) -> bool:
    _require_batch(bid)
    c = _conn()
    rows = c.execute("SELECT id FROM merge_tasks WHERE batch_id=?",
                     (int(bid),)).fetchall()
    for r in rows:
        try:
            delete_task(r["id"])
        except Exception:
            pass
    c.execute("DELETE FROM merge_list_items WHERE batch_id=?", (int(bid),))
    c.execute("DELETE FROM merge_batches WHERE id=?", (int(bid),))
    c.commit()
    return True
