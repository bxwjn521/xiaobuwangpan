"""目录树递归展开：把网盘里的文件夹/多选，展开成「相对路径 -> 文件」列表

- 无限递归，跳过循环引用（记录已访问 fid）
- 深度上限防止异常目录结构
- 只读，不写任何东西
"""
from .adapters.base import DriveError
import time

MAX_DEPTH = 32


def expand(adapter, root_id: str, root_name: str, _seen=None, _depth=0):
    """展开一个文件夹

    返回 [{"id","name","size","rel": "父/子/文件名"}]
    rel 是相对 root 目录内部的路径（不含 root_name 本身）
    """
    if _seen is None:
        _seen = set()
    if _depth > MAX_DEPTH:
        raise DriveError(getattr(adapter, "key", "drive"),
                         f"目录层级超过 {MAX_DEPTH}，疑似循环引用")
    if root_id in _seen:
        return []
    _seen.add(root_id)

    out = []
    try:
        items = adapter.list_dir(root_id)
    except Exception as e:
        raise DriveError(getattr(adapter, "key", "drive"),
                         f"列目录失败 {root_name}: {e}")

    for it in items:
        if it.get("is_dir"):
            sub = expand(adapter, it["id"], it.get("name") or "", _seen, _depth + 1)
            for s in sub:
                s["rel"] = (it.get("name") or "") + "/" + s["rel"]
            out.extend(sub)
        else:
            out.append({
                "id": it["id"],
                "name": it.get("name") or "",
                "size": int(it.get("size") or 0),
                "rel": it.get("name") or "",
            })
    return out


def expand_many(adapter, nodes):
    """nodes: [{"id","name","is_dir"}]

    返回 [{"id","name","size","rel"}]
    - 文件夹：rel 以 文件夹名/ 开头
    - 单个文件：rel 就是文件名
    """
    out = []
    seen = set()
    for n in nodes:
        if n.get("is_dir"):
            files = expand(adapter, n["id"], n.get("name") or "", seen)
            base = (n.get("name") or "").strip("/")
            for f in files:
                f["rel"] = base + "/" + f["rel"] if base else f["rel"]
            out.extend(files)
        else:
            out.append({
                "id": n["id"],
                "name": n.get("name") or "",
                "size": int(n.get("size") or 0),
                "rel": n.get("name") or "",
            })
    return out

# ---------- 并发展开（BFS，带进度回调与取消） ----------
from concurrent.futures import ThreadPoolExecutor, as_completed


def expand_many_progress(adapter, nodes, workers=8, on_progress=None, is_cancelled=None, is_paused=None):
    """广度优先并发展开，实时上报进度

    nodes: [{"id","name","is_dir","size"}]
    on_progress(dict): {"phase","done","total","files","cur"}
        phase: "scan" | "write"
        done/total: 已列目录数 / 已知目录总数（分母会增长）
        files: 已发现文件数
        cur: 当前正在处理的目录名
    is_cancelled() -> bool

    返回 (files, cancelled, failed_dirs)
      files: [{"id","name","size","rel"}]
      cancelled: True 表示被取消
      failed_dirs: [{"id","prefix","name","error"}]
    """
    import threading

    out = []
    seen = set()
    lock = threading.Lock()

    # 直接是文件的节点先收下
    queue = []          # [(fid, rel_prefix, dir_name)]
    for n in nodes:
        if n.get("is_dir"):
            queue.append((n.get("id") or "", (n.get("name") or "").strip("/"), 0))
        else:
            out.append({
                "id": n.get("id") or "",
                "name": n.get("name") or "",
                "size": int(n.get("size") or 0),
                "rel": (n.get("name") or "").strip("/"),
            })

    if not queue:
        if on_progress:
            on_progress({"phase": "scan", "done": 1, "total": 1,
                         "files": len(out), "cur": ""})
        return out, False, []

    done_dirs = 0
    total_dirs = len(queue)
    failed = []

    def report(cur=""):
        if on_progress:
            try:
                on_progress({"phase": "scan", "done": done_dirs,
                             "total": total_dirs, "files": len(out), "cur": cur})
            except Exception:
                pass

    report(queue[0][1] if queue else "")

    with ThreadPoolExecutor(max_workers=workers) as pool:
        # 逐批：当前队列一次性提交，收集完再进入下一层
        pending = list(queue)
        queue = []
        while pending:
            while is_paused and is_paused():
                if is_cancelled and is_cancelled():
                    return out, True, failed
                time.sleep(0.2)
            if is_cancelled and is_cancelled():
                return out, True, failed

            total_dirs = done_dirs + len(pending) + len(queue)
            report(pending[0][1] if pending else "")

            futs = {}
            for fid, prefix, depth in pending:
                if fid in seen:
                    continue
                if depth > MAX_DEPTH:
                    continue
                seen.add(fid)
                futs[pool.submit(_safe_list, adapter, fid, prefix)] = (fid, prefix, depth)

            for fut in as_completed(futs):
                while is_paused and is_paused():
                    if is_cancelled and is_cancelled():
                        for f in futs:
                            f.cancel()
                        return out, True, failed
                    time.sleep(0.2)
                if is_cancelled and is_cancelled():
                    for f in futs:
                        f.cancel()
                    return out, True, failed
                fid, prefix, depth = futs[fut]
                try:
                    items = fut.result()
                except Exception as e:
                    failed.append({
                        "id": fid,
                        "prefix": prefix,
                        "name": prefix.rstrip("/").split("/")[-1] if prefix else "",
                        "error": str(e),
                    })
                    done_dirs += 1
                    continue
                with lock:
                    # 空目录：记一条 is_dir 条目，后续建目录任务用。
                    # 但源节点自身（prefix 里没有 "/"）不记：
                    # 父任务已经代表它了，再记一条会变成根目录下的同名重复任务。
                    if not items and prefix and "/" in prefix:
                        out.append({
                            "id": fid,
                            "name": prefix.rstrip("/").split("/")[-1],
                            "size": 0,
                            "rel": prefix,
                            "is_dir": True,
                        })
                    for it in items:
                        nm = it.get("name") or ""
                        if it.get("is_dir"):
                            rel = (prefix + "/" + nm) if prefix else nm
                            if it["id"] not in seen and depth + 1 <= MAX_DEPTH:
                                queue.append((it["id"], rel, depth + 1))
                        else:
                            rel = (prefix + "/" + nm) if prefix else nm
                            out.append({
                                "id": it["id"],
                                "name": nm,
                                "size": int(it.get("size") or 0),
                                "rel": rel,
                            })
                done_dirs += 1
                report(prefix)

            pending = queue
            queue = []

    if failed:
        # 部分目录列不出来：只记录，不整体失败；调用方会持久化失败目录
        import logging
        logging.getLogger("treemap").warning(
            "展开有 %d 个目录失败: %s",
            len(failed),
            [(x.get("prefix"), x.get("error")) for x in failed[:3]])
    report("")
    return out, False, failed


def _safe_list(adapter, fid, prefix):
    return adapter.list_dir(fid)
