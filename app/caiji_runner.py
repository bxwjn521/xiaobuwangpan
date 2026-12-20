"""视频站任务执行器：把 m3u8 合并成 mp4，落本地或上传网盘。

要点：
- 一集一集串行处理，不并发打资源站
- 剧集任务每次运行先拉最新集数（追剧更新）
- 文件名复用转存任务同一套重命名逻辑（app/transfer.build_new_name）
"""
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from urllib.parse import urljoin, urlparse

import httpx

from . import db, media, tasks
from .netutil import ipv4_transport
from .ad_filter import count_segments, strip_ad_groups
from .registry import get_adapter
from .transfer import apply_rename, build_new_name

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")

_STOP = set()            # task_id 停止标记
_PROCS = {}              # task_id -> 当前 ffmpeg 进程
_WORKERS = {}            # task_id -> 线程/占位
_RUNS = {}               # task_id -> 当前 run_id
_LOCK = threading.RLock()
_SCHED_STOP = threading.Event()
_sched_thread = None


# ---------- ffmpeg（只用自带的，与系统/其他应用隔离） ----------
_FFMPEG_CACHE = {"path": None}


def _ffmpeg_bin() -> str:
    """按 AGENTS.md 铁律：只用本项目私有的 ffmpeg。

    查找顺序：WANGPAN_FFMPEG → $TRIM_APPDEST/bin/ffmpeg → 项目根 bin/ffmpeg；
    只有开发模式（没有 TRIM_APPDEST）才回退系统 PATH，避免误用系统/别的应用的版本。
    """
    p = _FFMPEG_CACHE.get("path")
    if p and os.path.isfile(p) and os.access(p, os.X_OK):
        return p
    cands = []
    env = (os.environ.get("WANGPAN_FFMPEG") or "").strip()
    if env:
        cands.append(env)
    app = (os.environ.get("TRIM_APPDEST") or "").strip()
    if app:
        cands.append(os.path.join(app, "bin", "ffmpeg"))
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    cands.append(os.path.join(root, "bin", "ffmpeg"))
    for c in cands:
        if c and os.path.isfile(c) and os.access(c, os.X_OK):
            _FFMPEG_CACHE["path"] = c
            return c
    if not app:
        w = shutil.which("ffmpeg")
        if w:
            _FFMPEG_CACHE["path"] = w
            return w
    raise RuntimeError("缺少自带的 ffmpeg，请把静态版放到 %s"
                       % os.path.join(root, "bin", "ffmpeg"))


# ---------- 地址解析 ----------
def resolve_media_url(url: str, timeout: float = 15.0) -> str:
    """把分享页/播放页解析成可直接下载的 m3u8 / mp4 地址。"""
    u = (url or "").strip()
    if not u:
        raise ValueError("播放地址为空")
    low = u.lower().split("?")[0]
    if low.endswith(".m3u8") or low.endswith(".mp4"):
        return u
    headers = {"User-Agent": UA, "Referer": u}
    with httpx.Client(timeout=timeout, follow_redirects=True, transport=ipv4_transport()) as c:
        r = c.get(u, headers=headers)
        r.raise_for_status()
        html = r.text or ""
        final_url = str(r.url)
    cands = []
    m = re.search(r"var\s+main\s*=\s*[\"']([^\"']+)[\"']", html)
    if m:
        cands.append(m.group(1).replace("\\/", "/"))
    for m in re.finditer(r"[\"']([^\"'\s]+?\.m3u8[^\"'\s]*)[\"']", html):
        cands.append(m.group(1).replace("\\/", "/"))
    for m in re.finditer(r"https?://[^\s\"'<>]+\.m3u8[^\s\"'<>]*", html):
        cands.append(m.group(0).replace("\\/", "/"))
    for c in cands:
        if c.startswith("//"):
            c = urlparse(final_url).scheme + ":" + c
        elif c.startswith("/"):
            c = urljoin(final_url, c)
        elif not c.startswith("http"):
            c = urljoin(final_url, c)
        if ".m3u8" in c.lower():
            return c
    raise ValueError("未能从播放页解析出 m3u8 地址")


# ---------- 下载 ----------
def _best_variant(text: str, base: str) -> str:
    """从 master playlist 里挑带宽最高的子 playlist。"""
    lines = text.splitlines()
    best, best_bw = None, -1
    for i, l in enumerate(lines):
        if l.startswith("#EXT-X-STREAM-INF"):
            m = re.search(r"BANDWIDTH=(\d+)", l)
            bw = int(m.group(1)) if m else 0
            for nxt in lines[i + 1:]:
                if nxt.strip() and not nxt.strip().startswith("#"):
                    if bw >= best_bw:
                        best_bw, best = bw, nxt.strip()
                    break
    return urljoin(base, best) if best else ""


def _fetch_hls_text(url: str, referer: str = "", timeout: float = 30):
    headers = {"User-Agent": UA}
    if referer:
        headers["Referer"] = referer
    with httpx.Client(timeout=timeout, follow_redirects=True, transport=ipv4_transport()) as c:
        r = c.get(url, headers=headers)
        r.raise_for_status()
        return r.text, str(r.url)


def _download_hls(task_id: int, src: str, out_path: str, referer: str,
                  workdir: str, log=None):
    """并发下载 m3u8 分片（含 AES key 本地化），再交给 ffmpeg 合并。

    资源站单连接通常限速，8 并发能快数倍。
    """
    import hashlib
    from urllib.parse import urlparse
    from concurrent.futures import ThreadPoolExecutor, as_completed

    log = log or (lambda *a, **k: None)
    text, base = _fetch_hls_text(src, referer)
    if not text.lstrip().startswith("#EXTM3U"):
        raise ValueError("不是 m3u8")
    if "#EXT-X-STREAM-INF" in text:
        sub = _best_variant(text, base)
        if sub:
            text, base = _fetch_hls_text(sub, referer)

    # 广告过滤（移植 LibreTV 四层：URL 特征 / 中插短段 / 片头插入段 / 首段前标记）
    raw_segs = count_segments(text)
    filtered = strip_ad_groups(text)
    kept_segs = count_segments(filtered)
    if kept_segs <= 0:
        # 过滤后一个分片都不剩，说明判定异常，保守回退原文
        log("广告过滤结果为空，回退原始列表", level="warn", step="adfilter")
    elif kept_segs != raw_segs:
        log("广告过滤：分片 %d → %d（删除 %d 段）"
            % (raw_segs, kept_segs, raw_segs - kept_segs), step="adfilter")
        text = filtered
    else:
        log("广告过滤：分片 %d（未发现广告段）" % raw_segs, step="adfilter")

    lines = text.splitlines()
    headers = {"User-Agent": UA}
    if referer:
        headers["Referer"] = referer

    def _uri_of(line: str):
        m = re.search(r'URI="([^"]+)"', line)
        return m.group(1) if m else None

    uniq = []
    for l in lines:
        ls = l.strip()
        if not ls or ls.startswith("#"):
            u = _uri_of(ls)
            if u and u not in uniq:
                uniq.append(u)
            continue
        if ls not in uniq:
            uniq.append(ls)
    if not uniq:
        raise ValueError("m3u8 没有分片")

    mapping = {}
    done = {"n": 0}
    total = len(uniq)

    def _one(uri):
        full = uri if uri.startswith("http") else urljoin(base, uri)
        ext = os.path.splitext(urlparse(full).path)[1]
        if len(ext) > 6:
            ext = ""
        name = hashlib.md5(full.encode()).hexdigest()[:24] + (ext or ".bin")
        path = os.path.join(workdir, name)
        if os.path.exists(path) and os.path.getsize(path) > 0:
            return name
        last = None
        for _ in range(3):
            if task_id in _STOP:
                raise RuntimeError("已停止")
            try:
                with httpx.Client(timeout=60, follow_redirects=True, transport=ipv4_transport()) as c:
                    rr = c.get(full, headers=headers)
                    rr.raise_for_status()
                    with open(path, "wb") as f:
                        f.write(rr.content)
                if os.path.getsize(path) <= 0:
                    raise ValueError("空分片")
                return name
            except Exception as e:
                last = e
        raise last or RuntimeError("分片下载失败")

    with ThreadPoolExecutor(max_workers=8) as ex:
        futs = {ex.submit(_one, u): u for u in uniq}
        for fut in as_completed(futs):
            u = futs[fut]
            mapping[u] = fut.result()
            done["n"] += 1
            if done["n"] % 40 == 1 or done["n"] == total:
                log("分片 %d/%d" % (done["n"], total), step="segment")

    out_lines = []
    for l in lines:
        ls = l.strip()
        if not ls or ls.startswith("#"):
            u = _uri_of(ls)
            if u and u in mapping:
                l = l.replace(u, mapping[u])
            out_lines.append(l)
        else:
            out_lines.append(mapping.get(ls, ls))
    pl_path = os.path.join(workdir, "playlist.m3u8")
    with open(pl_path, "w", encoding="utf-8") as f:
        f.write("\n".join(out_lines))

    cmd = [_ffmpeg_bin(), "-hide_banner", "-loglevel", "error", "-y",
           "-protocol_whitelist", "file,http,https,crypto,data",
           "-allowed_extensions", "ALL",
           "-i", pl_path, "-c", "copy", "-movflags", "+faststart", out_path]
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL,
                            stderr=subprocess.PIPE, text=True)
    with _LOCK:
        _PROCS[task_id] = proc
    try:
        _, err = proc.communicate(timeout=3600)
    except subprocess.TimeoutExpired:
        # 超时后必须 kill 并 wait，否则旧进程继续写同一个输出文件，
        # 回退逻辑再起一个 ffmpeg 会互相覆盖。
        try:
            proc.kill()
            proc.wait(timeout=10)
        except Exception:
            pass
        try:
            if os.path.exists(out_path):
                os.remove(out_path)
        except Exception:
            pass
        raise RuntimeError("ffmpeg 合并超时（3600 秒）")
    finally:
        with _LOCK:
            _PROCS.pop(task_id, None)
    if proc.returncode != 0:
        try:
            if os.path.exists(out_path):
                os.remove(out_path)
        except Exception:
            pass
        raise RuntimeError((err or "ffmpeg 合并失败").strip()[-300:])
    if not os.path.exists(out_path) or os.path.getsize(out_path) <= 0:
        raise RuntimeError("合并结果为空")


def _ffmpeg_download(task_id: int, src: str, out_path: str, referer: str = ""):
    cmd = [_ffmpeg_bin(), "-hide_banner", "-loglevel", "error", "-y",
           "-user_agent", UA]
    if referer:
        cmd += ["-referer", referer]
    cmd += ["-i", src, "-c", "copy", "-movflags", "+faststart", out_path]
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL,
                            stderr=subprocess.PIPE, text=True)
    with _LOCK:
        _PROCS[task_id] = proc
    try:
        _, err = proc.communicate(timeout=7200)
    except subprocess.TimeoutExpired:
        try:
            proc.kill()
            proc.wait(timeout=10)
        except Exception:
            pass
        try:
            if os.path.exists(out_path):
                os.remove(out_path)
        except Exception:
            pass
        raise RuntimeError("ffmpeg 下载超时（7200 秒）")
    finally:
        with _LOCK:
            _PROCS.pop(task_id, None)
    if proc.returncode != 0:
        try:
            if os.path.exists(out_path):
                os.remove(out_path)
        except Exception:
            pass
        raise RuntimeError((err or "ffmpeg 退出码 %s" % proc.returncode).strip()[-300:])
    if not os.path.exists(out_path) or os.path.getsize(out_path) <= 0:
        raise RuntimeError("下载结果为空")


# ---------- 命名（复用转存任务重命名逻辑） ----------
def _build_name(task: dict, ep: dict) -> str:
    task_name = (task.get("name") or "未命名").strip()
    idx = int(ep.get("index") or 1)
    if task.get("kind") == "movie":
        orig = "%s.mp4" % task_name
    else:
        orig = "%s S01E%02d.mp4" % (task_name, idx)
    try:
        # rule 传占位符：smart 模式要求 rule 非空才会走「任务名 - SxxEyy」
        new = build_new_name(orig, [], task_name, ".*", "", True, mode="smart")
    except Exception:
        new = orig
    if not new.lower().endswith(".mp4"):
        base, dot, ext = new.rpartition(".")
        if not dot:
            new = new + ".mp4"
        else:
            new = base + ".mp4"
    return new


# ---------- 保存 ----------
def _safe_filename(name: str, fallback: str = "ep.mp4") -> str:
    s = str(name or "").replace("\\", "_").replace("/", "_").strip()
    s = s.replace("\x00", "")
    if not s or s in (".", ".."):
        s = fallback
    return s


def _save_local(src_file: str, task: dict, filename: str):
    root = (task.get("local_dir") or "").strip()
    if not root:
        raise ValueError("未配置本地保存目录")
    if not tasks.path_allowed(root):
        raise ValueError("本地目录不在允许的挂载点内")
    filename = _safe_filename(filename, os.path.basename(src_file) or "ep.mp4")
    folder = os.path.join(root, _safe_filename(task.get("name"), "未命名"))
    os.makedirs(folder, exist_ok=True)
    dst = os.path.join(folder, filename)
    part = dst + ".part"
    if os.path.exists(part):
        try:
            os.remove(part)
        except Exception:
            pass
    shutil.move(src_file, part)
    os.replace(part, dst)
    return dst


def _ensure_cloud_folder(adapter, parent_id: str, name: str) -> str:
    try:
        fid = adapter.exists(parent_id, name)
        if fid:
            return str(fid)
    except Exception:
        pass
    return str(adapter.mkdir(parent_id, name))


def _save_cloud(src_file: str, task: dict, filename: str):
    drive = (task.get("drive") or "").strip()
    if not drive:
        raise ValueError("未配置网盘")
    adapter = get_adapter(drive)
    parent = str(task.get("cloud_parent_id") or "0")
    folder = _ensure_cloud_folder(
        adapter, parent, _safe_filename(task.get("name"), "未命名"))
    # 各盘 upload 用本地文件名作为云端名，必须先把临时 ep_N.mp4 改成目标名
    filename = _safe_filename(filename, os.path.basename(src_file) or "ep.mp4")
    dst = os.path.join(os.path.dirname(src_file), filename)
    if os.path.abspath(dst) != os.path.abspath(src_file):
        if os.path.exists(dst):
            os.remove(dst)
        shutil.move(src_file, dst)
        src_file = dst
    adapter.upload(src_file, folder)
    return "cloud:%s/%s" % (folder, filename)


# ---------- 集数刷新（追剧） ----------
def _refresh_episodes(task: dict) -> list:
    from .routes.caiji import _get_json, _parse_play
    sites = {}
    from .routes.caiji import _load as _load_sites
    for s in _load_sites():
        sites[s["id"]] = s
    site = sites.get(task.get("site_id"))
    if not site:
        return []
    try:
        data = _get_json(site["url"], {"ac": "detail", "ids": task.get("vod_id")})
        lst = data.get("list") or []
        if not lst:
            return []
        it = lst[0]
        lines = _parse_play(it.get("vod_play_from") or "",
                            it.get("vod_play_url") or "")
    except Exception:
        return []
    if not lines:
        return []
    want = (task.get("line_name") or "").strip()
    chosen = None
    for ln in lines:
        if want and ln["name"] == want:
            chosen = ln
            break
    if chosen is None:
        chosen = lines[0]
    return chosen["episodes"]


# ---------- 任务执行 ----------
def _log(run_id, task_id, msg, level="info", step=""):
    try:
        db.add_caiji_log(run_id, task_id, msg, level=level, step=step)
    except Exception:
        pass


def _execute(task_id: int, run_id: int):
    task = db.get_caiji_task(task_id)
    if not task:
        db.finish_caiji_run(run_id, "failed", error="任务不存在")
        return
    tmpdir = tempfile.mkdtemp(prefix="caiji_%d_" % task_id)
    try:
        _execute_impl(task_id, run_id, task, tmpdir)
    except Exception as e:
        # 任何未预期异常都要落状态，避免任务永远停在 running
        try:
            db.update_caiji_task(task_id, status="failed",
                                 last_error=str(e)[:300])
            db.finish_caiji_run(run_id, "failed", error=str(e)[:300])
            _log(run_id, task_id, "运行异常：%s" % str(e)[:300],
                 level="error", step="fatal")
        except Exception:
            pass
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
        with _LOCK:
            # 只有当前 run 结束才清理，避免旧线程清掉新线程的停止标记
            if _RUNS.get(task_id) == run_id:
                _STOP.discard(task_id)
                _WORKERS.pop(task_id, None)
                _RUNS.pop(task_id, None)


def _execute_impl(task_id: int, run_id: int, task: dict, tmpdir: str):
    kind = task.get("kind") or "movie"
    done_list = []
    try:
        done_list = json.loads(task.get("done_list") or "[]")
    except Exception:
        done_list = []
    try:
        failed_list = json.loads(task.get("failed_eps") or "[]")
    except Exception:
        failed_list = []
    done_set = set(int(x) for x in done_list if str(x).isdigit())
    failed_set = set(int(x) for x in failed_list if str(x).isdigit())

    episodes = []
    try:
        episodes = json.loads(task.get("episodes") or "[]")
    except Exception:
        episodes = []

    # 剧集任务：每次运行先刷新集数，追新集
    if kind == "series":
        fresh = _refresh_episodes(task)
        if fresh:
            # 用「集名」继承旧 index，避免站点插集/换线路导致整体位移，
            # 已下载的集被当成新集重下覆盖。
            _old_by_name = {}
            for _e in episodes:
                _nm = str(_e.get("name") or "").strip()
                if _nm:
                    _old_by_name[_nm] = int(_e.get("index") or 0)
            _next_idx = max([int(_e.get("index") or 0)
                             for _e in episodes] or [0]) + 1
            for _e in fresh:
                _nm = str(_e.get("name") or "").strip()
                if _nm and _nm in _old_by_name:
                    _e["index"] = _old_by_name[_nm]
                else:
                    _e["index"] = _next_idx
                    _next_idx += 1
                if _nm:
                    _old_by_name[_nm] = int(_e.get("index") or 0)
            _log(run_id, task_id, "刷新集数：%d 集" % len(fresh), step="refresh")
            episodes = fresh
            db.update_caiji_task(task_id, episodes=json.dumps(fresh, ensure_ascii=False),
                                 total_eps=len(fresh), last_check_at=time.time(),
                                 last_ep_count=len(fresh))

    start_index = int(task.get("start_index") or 1)

    # 过滤条件：集数范围 + 文件名正则（对集名生效）
    filters = {}
    try:
        filters = json.loads(task.get("filter_json") or "{}")
    except Exception:
        filters = {}
    name_pattern = str(filters.get("name_pattern") or "").strip()
    try:
        name_rx = re.compile(name_pattern) if name_pattern else None
    except re.error:
        name_rx = None
    try:
        ep_min = int(filters.get("ep_min")) if filters.get("ep_min") not in (None, "") else None
    except Exception:
        ep_min = None
    try:
        ep_max = int(filters.get("ep_max")) if filters.get("ep_max") not in (None, "") else None
    except Exception:
        ep_max = None

    def _ep_ok(ep):
        idx = int(ep.get("index") or 0)
        if ep_min is not None and idx < ep_min:
            return False
        if ep_max is not None and idx > ep_max:
            return False
        if name_rx and not name_rx.search(str(ep.get("name") or "")):
            return False
        return True

    todo = [ep for ep in episodes
            if int(ep.get("index") or 0) >= start_index
            and int(ep.get("index") or 0) not in done_set
            and _ep_ok(ep)]
    db.update_caiji_task(task_id, total_eps=len(episodes))
    db.set_caiji_run_total(run_id, len(todo))
    _log(run_id, task_id, "开始处理 %d 集（起始第 %d 集）" % (len(todo), start_index),
         step="start")

    ok_n, fail_n = 0, 0
    for ep in todo:
        if task_id in _STOP:
            _log(run_id, task_id, "已按请求停止", level="warn", step="stop")
            break
        idx = int(ep.get("index") or 0)
        ep_name = ep.get("name") or ("第%d集" % idx)
        _log(run_id, task_id, "【%s】开始下载" % ep_name, step="download")
        src_file = os.path.join(tmpdir, "ep_%d.mp4" % idx)
        ep_work = os.path.join(tmpdir, "work_%d" % idx)
        try:
            media_url = resolve_media_url(ep.get("url") or "")
            _log(run_id, task_id, "【%s】解析到 m3u8" % ep_name, step="resolve")

            def _plog(msg, step=""):
                _log(run_id, task_id, "【%s】%s" % (ep_name, msg), step=step)

            try:
                os.makedirs(ep_work, exist_ok=True)
                _download_hls(task_id, media_url, src_file,
                              ep.get("url") or "", ep_work, log=_plog)
            except Exception as e:
                if task_id in _STOP:
                    raise
                _plog("并发分片失败，回退 ffmpeg 直拉：%s" % str(e)[:120], "retry")
                _ffmpeg_download(task_id, media_url, src_file,
                                 referer=ep.get("url") or "")
            size_mb = os.path.getsize(src_file) / 1024 / 1024
            _log(run_id, task_id, "【%s】合并完成 %.1fMB" % (ep_name, size_mb),
                 step="merge")
            filename = _build_name(task, ep)
            rename_rule = str(task.get("rename_rule") or "").strip()
            if rename_rule:
                try:
                    filename = apply_rename(filename, rename_rule,
                                            task.get("rename_repl") or "",
                                            bool(task.get("rename_full")))
                except Exception as e:
                    _log(run_id, task_id,
                         "【%s】重命名规则应用失败，使用默认文件名：%s" % (ep_name, str(e)[:120]),
                         level="warn", step="rename")
            if (task.get("save_mode") or "local") == "cloud":
                dst = _save_cloud(src_file, task, filename)
                _log(run_id, task_id, "【%s】已上传网盘" % ep_name, step="upload")
            else:
                dst = _save_local(src_file, task, filename)
                _log(run_id, task_id, "【%s】已保存 %s" % (ep_name, dst), step="save")
            if os.path.exists(src_file):
                os.remove(src_file)
            shutil.rmtree(ep_work, ignore_errors=True)
            done_set.add(idx)
            failed_set.discard(idx)
            ok_n += 1
            db.update_caiji_task(task_id, done_eps=len(done_set),
                                 done_list=json.dumps(sorted(done_set)),
                                 failed_eps=json.dumps(sorted(failed_set)))
        except Exception as e:
            if task_id in _STOP:
                if os.path.exists(src_file):
                    try:
                        os.remove(src_file)
                    except Exception:
                        pass
                shutil.rmtree(ep_work, ignore_errors=True)
                _log(run_id, task_id, "【%s】已按请求中断" % ep_name,
                     level="warn", step="stop")
                break
            fail_n += 1
            failed_set.add(idx)
            if os.path.exists(src_file):
                try:
                    os.remove(src_file)
                except Exception:
                    pass
            shutil.rmtree(ep_work, ignore_errors=True)
            db.update_caiji_task(task_id, failed_eps=json.dumps(sorted(failed_set)))
            _log(run_id, task_id, "【%s】失败：%s" % (ep_name, str(e)[:200]),
                 level="error", step="error")

    stopped = task_id in _STOP
    if fail_n and not ok_n:
        status, run_status = "failed", "failed"
    elif stopped:
        status, run_status = "idle", "stopped"
    else:
        status, run_status = "done", "done"
    db.update_caiji_task(task_id, status=status, last_finish_at=time.time(),
                         done_eps=len(done_set),
                         failed_eps=json.dumps(sorted(failed_set)))
    db.finish_caiji_run(run_id, run_status, done=ok_n, failed=fail_n,
                        total=len(todo))
    _log(run_id, task_id, "运行结束：成功 %d 集，失败 %d 集" % (ok_n, fail_n),
         level=("error" if fail_n and not ok_n else "info"), step="finish")

    # 刷新飞牛媒体库（仅本地保存时）
    media_guid = str(task.get("media_library_guid") or "").strip()
    if media_guid and (task.get("save_mode") or "local") == "local":
        try:
            _root = (task.get("local_dir") or "").strip()
            _folder = (os.path.join(
                _root, _safe_filename(task.get("name"), "未命名"))
                if _root else "")
            # 文件实际落在 local_dir/任务名 下，刷新这个目录而不是整个下载根；
            # 传根目录会触发整库扫描或被判成「不在媒体库中」。
            media.refresh_library(media_guid, _folder or _root)
            _log(run_id, task_id, "已刷新飞牛媒体库", step="media")
        except Exception as e:
            _log(run_id, task_id, "刷新媒体库失败：%s" % str(e)[:160],
                 level="error", step="media")


# ---------- 对外 ----------
def run_task(task_id: int, trigger: str = "manual"):
    task = db.get_caiji_task(task_id)
    if not task:
        raise ValueError("任务不存在")
    with _LOCK:
        if task_id in _WORKERS:
            return None
        if (task.get("status") or "") == "running":
            return None
        # 先在锁内置占位，避免定时/手动同时通过检查
        run_id = db.start_caiji_run(task_id, trigger)
        db.update_caiji_task(task_id, status="running",
                             last_run_at=time.time(), last_error="")
        _RUNS[task_id] = run_id
        _WORKERS[task_id] = "starting"
        _STOP.discard(task_id)
    th = threading.Thread(target=_execute, args=(task_id, run_id),
                          daemon=True, name="caiji-%d" % task_id)
    with _LOCK:
        _WORKERS[task_id] = th
    th.start()
    return run_id


def stop_task(task_id: int):
    with _LOCK:
        _STOP.add(task_id)
        proc = _PROCS.get(task_id)
    if proc:
        try:
            proc.terminate()
        except Exception:
            pass
    db.update_caiji_task(task_id, status="idle")
    return True


def retry_failed(task_id: int):
    t = db.get_caiji_task(task_id)
    if not t:
        raise ValueError("任务不存在")
    try:
        failed = json.loads(t.get("failed_eps") or "[]")
    except Exception:
        failed = []
    if not failed:
        return run_task(task_id, "retry")
    # 从 done_list 里不动，只把失败集从 done 里排除（本来就不在）
    return run_task(task_id, "retry")


# ---------- 定时调度 ----------
def _today(ts=None):
    return time.strftime("%Y-%m-%d", time.localtime(ts or time.time()))


def _scheduler_loop():
    while not _SCHED_STOP.is_set():
        try:
            now = time.localtime()
            hhmm = "%02d:%02d" % (now[3], now[4])
            for t in db.list_caiji_tasks():
                sch = (t.get("schedule") or "").strip()
                if not sch or sch != hhmm:
                    continue
                if (t.get("status") or "") == "running":
                    continue
                if str(t.get("last_schedule_date") or "") == _today():
                    continue
                try:
                    # 先打标记，避免本轮刷新失败后每 20 秒重复触发
                    db.update_caiji_task(
                        t["id"], last_schedule_date=_today(),
                        last_check_at=time.time())
                    run_task(t["id"], "schedule")
                except Exception:
                    pass
        except Exception:
            pass
        _SCHED_STOP.wait(20)


def _cleanup_stale_tmp():
    """服务启动时清掉上次异常退出遗留的临时目录。"""
    import glob
    try:
        base = tempfile.gettempdir()
        for p in glob.glob(os.path.join(base, "caiji_*")):
            if os.path.isdir(p):
                shutil.rmtree(p, ignore_errors=True)
    except Exception:
        pass


def start():
    global _sched_thread
    try:
        print("[caiji] ffmpeg =", _ffmpeg_bin(), flush=True)
    except Exception as e:
        print("[caiji] 警告：", e, flush=True)
    _cleanup_stale_tmp()
    if _sched_thread and _sched_thread.is_alive():
        return
    _SCHED_STOP.clear()
    _sched_thread = threading.Thread(target=_scheduler_loop, daemon=True,
                                     name="caiji-sched")
    _sched_thread.start()


def stop():
    _SCHED_STOP.set()
