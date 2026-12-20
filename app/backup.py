"""备份计划存储（严格镜像同步引擎后续接入）。"""
import json
import os
import threading
import time
import uuid
from pathlib import Path

from . import config

_PATH = Path(config.DATA_DIR) / "backup_plans.json"
_LOCK = threading.RLock()
_STOP_FLAGS = {}
_RUNNING = set()
_SCHED = None
_SCHED_STOP = threading.Event()


def _load():
    try:
        data = json.loads(_PATH.read_text("utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _save(items):
    _PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = _PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(items, ensure_ascii=False, indent=2), "utf-8")
    tmp.replace(_PATH)


def list_plans():
    with _LOCK:
        return _load()


def get_plan(pid):
    with _LOCK:
        return next((p for p in _load() if p.get("id") == pid), None)


def _clamp_interval(v) -> int:
    try:
        n = int(v or 60)
    except Exception:
        n = 60
    return max(5, min(7 * 24 * 60, n))


def _validate_plan_path(local_path: str):
    """备份目录必须存在且在允许的挂载点内，避免把 / 或应用数据目录镜像上云。"""
    lp = str(local_path or "").strip()
    if not lp:
        return
    from . import tasks
    rp = os.path.realpath(lp)
    if not os.path.isdir(rp) or not tasks.path_allowed(rp):
        raise ValueError("备份目录不在允许的挂载点内：%s" % local_path)


def create_plan(fields):
    now = int(time.time() * 1000)
    p = {
        "id": uuid.uuid4().hex,
        "name": (fields.get("name") or "备份计划").strip()[:100],
        "drive": fields.get("drive") or "pan123",
        "local_path": (fields.get("local_path") or "").strip(),
        "remote_id": str(fields.get("remote_id") or "0"),
        "remote_name": fields.get("remote_name") or "",
        "interval_minutes": _clamp_interval(fields.get("interval_minutes")),
        "enabled": bool(fields.get("enabled", True)),
        "created_at": now,
        "updated_at": now,
        "last_run_at": 0,
        "last_status": "idle",
        "last_error": "",
        "stats": {},
    }
    if not p["local_path"]:
        raise ValueError("请选择本地目录")
    _validate_plan_path(p["local_path"])
    try:
        from .registry import get_adapter
        get_adapter(p["drive"])
    except KeyError:
        raise ValueError("未知网盘：%s" % p["drive"])
    with _LOCK:
        items = _load()
        items.append(p)
        _save(items)
    return p


def update_plan(pid, fields):
    with _LOCK:
        items = _load()
        for p in items:
            if p.get("id") != pid:
                continue
            _new_drive = str(fields.get("drive") or "")
            if (_new_drive and _new_drive != str(p.get("drive") or "")
                    and "remote_id" not in fields):
                raise ValueError("更换网盘时必须同时指定云端目标目录")
            for k in ("name", "drive", "local_path", "remote_id", "remote_name"):
                if k in fields:
                    p[k] = str(fields[k] or "")
            if "local_path" in fields:
                _validate_plan_path(str(fields.get("local_path") or ""))
            if "interval_minutes" in fields:
                p["interval_minutes"] = _clamp_interval(fields["interval_minutes"])
            if "enabled" in fields:
                p["enabled"] = bool(fields["enabled"])
            p["updated_at"] = int(time.time() * 1000)
            _save(items)
            return p
    return None


def delete_plan(pid):
    with _LOCK:
        items = _load()
        n = len(items)
        items = [p for p in items if p.get("id") != pid]
        if len(items) != n:
            _save(items)
            return True
    return False


def run_plan(pid):
    with _LOCK:
        items = _load()
        for p in items:
            if p.get("id") == pid:
                p["last_status"] = "queued"
                p["last_error"] = ""
                p["updated_at"] = int(time.time() * 1000)
                _save(items)
                return p
    return None


def stop_plan(pid):
    with _LOCK:
        _STOP_FLAGS[pid] = True
        items = _load()
        for p in items:
            if p.get("id") == pid:
                p["last_status"] = "stopped"
                p["updated_at"] = int(time.time() * 1000)
                _save(items)
                return p
    return None


def _state_path(pid):
    return Path(config.DATA_DIR) / ("backup_state_%s.json" % pid)


def _load_state(pid):
    try:
        return json.loads(_state_path(pid).read_text("utf-8"))
    except Exception:
        return {}


def scan_local(root, errors=None):
    errors = errors if errors is not None else []
    out = {}
    root = Path(root)
    if not root.is_dir():
        raise ValueError("本地目录不存在")
    def _walk_err(e):
        errors.append(str(e))
    for dirpath, dirnames, filenames in os.walk(root, onerror=_walk_err):
        dirnames[:] = [d for d in dirnames if not os.path.islink(os.path.join(dirpath, d))]
        rel_dir = os.path.relpath(dirpath, root)
        for d in dirnames:
            rel = d if rel_dir == "." else rel_dir.replace(os.sep, "/") + "/" + d
            try:
                dst = os.stat(os.path.join(dirpath, d))
                out[rel] = {"is_dir": True, "size": 0,
                            "mtime": int(dst.st_mtime * 1000),
                            "inode": int(dst.st_ino), "dev": int(dst.st_dev)}
            except OSError as e:
                errors.append("%s: %s" % (rel, e))
                out[rel] = {"is_dir": True, "size": 0, "mtime": 0,
                            "inode": 0, "dev": 0}
        for f in filenames:
            full = os.path.join(dirpath, f)
            if os.path.islink(full):
                continue
            try:
                st = os.stat(full)
            except OSError as e:
                rel = f if rel_dir == "." else rel_dir.replace(os.sep, "/") + "/" + f
                errors.append("%s: %s" % (rel, e))
                continue
            rel = f if rel_dir == "." else rel_dir.replace(os.sep, "/") + "/" + f
            out[rel] = {"is_dir": False, "size": st.st_size,
                        "mtime": int(st.st_mtime * 1000), "inode": int(st.st_ino)}
    return out


def scan_remote(adapter, root_id, errors=None):
    errors = errors if errors is not None else []
    out = {}
    stack = [(str(root_id or "0"), "")]
    seen = 0
    # 10 万级库是常态，原来的 5 万上限会把整次备份永久卡死
    while stack and seen < 200000:
        fid, rel = stack.pop()
        try:
            items = adapter.list_dir(fid)
        except Exception as e:
            errors.append("%s: %s" % (rel or "/", e))
            continue
        for it in items:
            name = it.get("name") or ""
            if not name:
                continue
            p = (rel + "/" + name) if rel else name
            seen += 1
            is_dir = bool(it.get("is_dir"))
            out[p] = {"id": str(it.get("id") or ""), "is_dir": is_dir,
                      "size": int(it.get("size") or 0)}
            if is_dir:
                stack.append((str(it.get("id") or "0"), p))
    if stack:
        errors.append("云端条目超过 200000，扫描被截断")
    return out


def scan_plan(pid):
    from .registry import get_adapter
    p = get_plan(pid)
    if not p:
        raise ValueError("计划不存在")
    local_err, remote_err = [], []
    local = scan_local(p.get("local_path") or "", local_err)
    a = get_adapter(p.get("drive") or "pan123")
    remote = scan_remote(a, p.get("remote_id") or "0", remote_err)
    if local_err or remote_err:
        raise ValueError("扫描不完整，已中止：%s" % "；".join((local_err + remote_err)[:3]))
    prev = _load_state(pid).get("files") or {}
    actions = []
    prev_inode = {}
    for rel, st in prev.items():
        if st.get("inode"):
            prev_inode[st["inode"]] = rel
    for rel, st in local.items():
        old = prev.get(rel)
        if st["is_dir"]:
            if rel not in remote:
                actions.append({"type": "mkdir", "rel": rel})
            continue
        if not old:
            actions.append({"type": "upload", "rel": rel, "size": st["size"]})
        elif old.get("size") != st["size"] or old.get("mtime") != st["mtime"]:
            actions.append({"type": "replace" if remote.get(rel) else "upload", "rel": rel, "size": st["size"]})
        elif rel not in remote:
            actions.append({"type": "upload", "rel": rel, "size": st["size"]})
    for rel, st in prev.items():
        if st.get("is_dir") or rel in local:
            continue
        new_rel = prev_inode.get(st.get("inode"))
        if new_rel and new_rel != rel and new_rel in local:
            actions.append({"type": "move", "from": rel, "to": new_rel})
        else:
            actions.append({"type": "delete", "rel": rel})
    local_keys = set(local)
    for rel in remote:
        if rel not in local_keys:
            actions.append({"type": "delete_extra", "rel": rel})
    summary = {}
    for a0 in actions:
        summary[a0["type"]] = summary.get(a0["type"], 0) + 1
    return {"plan_id": pid, "local": len(local), "remote": len(remote),
            "actions": actions[:500], "summary": summary, "action_count": len(actions)}


def _save_state(pid, files):
    path = _state_path(pid)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"files": files}, ensure_ascii=False, indent=2), "utf-8")
    tmp.replace(path)


def _parent_id(parents, parent_rel, root_id):
    if not parent_rel:
        return str(root_id or "0")
    pid = parents.get(parent_rel)
    if not pid:
        # 父目录没有拿到 id 时绝不能退回云端根目录：会把整棵子树上错位置
        raise ValueError("云端父目录未就绪：%s" % parent_rel)
    return str(pid)


def _remote_parents(adapter, root_id, local, remote, skip_prefixes=()):
    """按本地目录顺序补建云端目录，返回 rel -> 云端目录 id。"""
    out = {"": str(root_id or "0")}
    skips = [str(x).strip("/") for x in (skip_prefixes or ()) if x]
    for rel in sorted(k for k, v in local.items() if v.get("is_dir")):
        if any(rel == s0 or rel.startswith(s0 + "/") for s0 in skips):
            continue
        parent_rel = rel.rsplit("/", 1)[0] if "/" in rel else ""
        parent = out.get(parent_rel) or str(root_id)
        node = remote.get(rel)
        if node and node.get("id"):
            out[rel] = node["id"]
            continue
        try:
            out[rel] = adapter.mkdir(parent, rel.rsplit("/", 1)[-1])
        except Exception as e:
            # 建目录失败不能退到父目录，否则子文件会传错层级
            raise ValueError("创建云端目录失败 %s：%s" % (rel, e))
    return out


def _ancestor_ids(remote, rel):
    out = []
    parts = [x for x in (rel or "").split("/") if x]
    for i in range(1, len(parts)):
        node = remote.get("/".join(parts[:i])) or {}
        if node.get("id"):
            out.append(str(node["id"]))
    return out


def _cancel_shares_for_file(adapter, file_id, ancestor_ids=()):
    """取消目标为 file_id 的分享；若任一祖先目录本身有分享，则完全不处理分享。"""
    try:
        items = adapter.list_my_shares(1, 200).get("items") or []
        by_target = {}
        for x in items:
            tid = str(x.get("target_id") or "")
            if tid:
                by_target.setdefault(tid, []).append(x["id"])
        if any(str(a) in by_target for a in ancestor_ids):
            return
        ids = by_target.get(str(file_id), [])
        if ids:
            adapter.cancel_shares(ids)
    except Exception:
        pass


def _plan_set(pid, **fields):
    with _LOCK:
        items = _load()
        for p in items:
            if p.get("id") == pid:
                p.update(fields)
                p["updated_at"] = int(time.time() * 1000)
                _save(items)
                return p
    return None


def _ensure_upload_batch(p):
    from . import db
    bid = int(p.get("upload_batch_id") or 0)
    if bid:
        try:
            row = db.get_conn().execute(
                "SELECT id FROM upload_batches WHERE id=?", (bid,)).fetchone()
            if row:
                return bid
        except Exception:
            pass
    bid = db.create_upload_batch(
        p.get("drive") or "pan123", p.get("local_path") or "",
        p.get("remote_id") or "0", 0, "备份：" + (p.get("name") or ""), 1, 0)
    _plan_set(p["id"], upload_batch_id=bid)
    return bid


def _register_upload_tree(p, local, remote, need_upload):
    """把备份本地树登记到上传任务表；文件用 virtual=1 避开上传调度器。"""
    from . import db
    bid = _ensure_upload_batch(p)
    local_keys = set(local)
    try:
        # 共享连接上的多语句写必须在 db._LOCK 内，避免把别的线程未完成事务
        # 一起 commit 掉。
        with db._LOCK:
            c = db.get_conn()
            rows = c.execute("SELECT rel_path FROM upload_files WHERE batch_id=?",
                             (bid,)).fetchall()
            for r in rows:
                rel = (r["rel_path"] or "").strip("/")
                if rel not in local_keys:
                    c.execute("DELETE FROM upload_files WHERE batch_id=? AND rel_path=?",
                              (bid, rel))
            c.commit()
    except Exception:
        pass
    now = time.time()
    for rel, st in local.items():
        old = remote.get(rel) or {}
        is_dir = bool(st.get("is_dir"))
        if is_dir:
            status, prog, size = "done", 100.0, 0
        elif rel in need_upload:
            status, prog, size = "pending", 0.0, int(st.get("size") or 0)
        else:
            status, prog, size = "done", 100.0, int(st.get("size") or 0)
        db.add_upload_file(bid, p.get("drive") or "pan123", rel,
                           str(Path(p.get("local_path") or "") / rel),
                           rel.rsplit("/", 1)[-1], size,
                           remote_parent=str(p.get("remote_id") or "0"),
                           is_dir=1 if is_dir else 0,
                           parent_rel=rel.rsplit("/", 1)[0] if "/" in rel else "")
        db.update_upload_file(batch_id=bid, rel_path=rel,
                              status=status, progress=prog,
                              hash_progress=100.0 if not is_dir else 0.0,
                              hash_status="hashed" if not is_dir else None,
                              remote_id=str(old.get("id") or ""),
                              error=None, virtual=1,
                              finished_at=now if status == "done" else None)
    db.rebuild_upload_dir_stats(bid)
    db.sync_upload_tasks(bid)
    return bid


def _mark_upload_row(bid, rel, sync=False, **fields):
    from . import db
    try:
        db.update_upload_file(batch_id=bid, rel_path=rel, **fields)
        if sync:
            db.sync_upload_tasks(bid)
    except Exception:
        pass


def _is_stopped(pid):
    with _LOCK:
        return bool(_STOP_FLAGS.get(pid))


def execute_plan(pid):
    from .registry import get_adapter
    p = get_plan(pid)
    if not p:
        raise ValueError("计划不存在")
    if str(p.get("remote_id") or "0") == "0":
        raise ValueError("云端目标不能是网盘根目录")
    drive = str(p.get("drive") or "pan123")
    a = get_adapter(drive)
    local_err, remote_err = [], []
    local = scan_local(p.get("local_path") or "", local_err)
    remote = scan_remote(a, p.get("remote_id") or "0", remote_err)
    if local_err or remote_err:
        # 宁可不备份，也不能把「扫描失败」当成「本地已删除」去删云端文件
        raise ValueError("扫描不完整，已中止本次备份：%s"
                         % "；".join((local_err + remote_err)[:3]))
    _local_files = sum(1 for x in local.values() if not x.get("is_dir"))
    _remote_files = sum(1 for x in remote.values() if not x.get("is_dir"))
    if _remote_files > 0 and _local_files == 0:
        # 挂载点掉线/选错目录时，镜像语义会删光云端；只要本地一个文件都没有
        # 就中止（允许本地只有空目录的合法场景之外）。
        raise ValueError("本地扫描不到任何文件，已中止备份（避免误删云端全部文件）")
    state = _load_state(pid).get("files") or {}

    # 目录移动/重命名：同 dev+inode 换路径；先移动父目录，再处理文件。
    prev_dirs = {r: x for r, x in state.items() if x.get("is_dir") and x.get("inode")}
    prev_dir_key = {(int(x.get("dev") or 0), int(x.get("inode") or 0)): r
                    for r, x in prev_dirs.items()}
    dir_moves = []
    for rel, st in local.items():
        if not st.get("is_dir") or rel in prev_dirs:
            continue
        key = (int(st.get("dev") or 0), int(st.get("inode") or 0))
        old_rel = prev_dir_key.get(key)
        if old_rel and old_rel != rel and (remote.get(old_rel) or {}).get("id"):
            dir_moves.append((old_rel, rel))
    dir_moves.sort(key=lambda x: x[0].count("/"))
    skip_new = {new for _, new in dir_moves}
    parents = _remote_parents(a, p.get("remote_id") or "0", local, remote, skip_new)
    moved_old = set()
    for old_rel, new_rel in dir_moves:
        old_node = remote.get(old_rel) or {}
        if not old_node.get("id"):
            continue
        try:
            parent_rel = new_rel.rsplit("/", 1)[0] if "/" in new_rel else ""
            parent = _parent_id(parents, parent_rel, p.get("remote_id"))
            anc = set(_ancestor_ids(remote, old_rel)) | set(_ancestor_ids(remote, new_rel))
            _cancel_shares_for_file(a, old_node["id"], anc)
            old_parent_rel = old_rel.rsplit("/", 1)[0] if "/" in old_rel else ""
            if old_parent_rel != parent_rel:
                a.move([old_node["id"]], parent)
            if old_rel.rsplit("/", 1)[-1] != new_rel.rsplit("/", 1)[-1]:
                a.rename(old_node["id"], new_rel.rsplit("/", 1)[-1])
            # 重映射 remote / state 的整棵子树
            prefix = old_rel + "/"
            remap = [(k, v) for k, v in list(remote.items())
                     if k == old_rel or k.startswith(prefix)]
            for k, v in remap:
                nk = new_rel + k[len(old_rel):]
                remote[nk] = v
                remote.pop(k, None)
            sremap = [(k, v) for k, v in list(state.items())
                      if k == old_rel or k.startswith(prefix)]
            for k, v in sremap:
                nk = new_rel + k[len(old_rel):]
                state[nk] = v
                state.pop(k, None)
            parents[new_rel] = old_node["id"]
            for r, x in remote.items():
                if (r == new_rel or r.startswith(new_rel + "/")) and x.get("is_dir"):
                    parents[r] = x.get("id")
            moved_old.add(old_rel)
        except Exception:
            pass

    prev = dict(state)
    prev_inode = {}
    for prel, pst in prev.items():
        if pst.get("inode"):
            prev_inode[int(pst["inode"])] = prel

    moved_ids = {}
    need_upload = set()
    deleted = moved = uploaded = failed = 0

    # 第一阶段：先处理云端。移动/重命名、取消分享、删除多余项，全部在上传之前。
    for rel, st in local.items():
        if _is_stopped(pid):
            raise ValueError("已停止")
        if st.get("is_dir"):
            continue
        old = remote.get(rel)
        if not old:
            prel = prev_inode.get(int(st.get("inode") or 0))
            if prel and prel != rel:
                pix = remote.get(prel) or {}
                if pix.get("id"):
                    try:
                        parent_rel = rel.rsplit("/", 1)[0] if "/" in rel else ""
                        parent = _parent_id(parents, parent_rel, p.get("remote_id"))
                        _cancel_shares_for_file(a, pix["id"], _ancestor_ids(remote, prel))
                        old_parent_rel = prel.rsplit("/", 1)[0] if "/" in prel else ""
                        if old_parent_rel != parent_rel:
                            a.move([pix["id"]], parent)
                        new_name = rel.rsplit("/", 1)[-1]
                        old_name = prel.rsplit("/", 1)[-1]
                        if new_name != old_name:
                            a.rename(pix["id"], new_name)
                        moved_ids[rel] = str(pix["id"])
                        moved_old.add(prel)
                        remote.pop(prel, None)
                        remote[rel] = {"id": str(pix["id"]), "is_dir": False,
                                       "size": int(pix.get("size") or 0)}
                        st = dict(st)
                        st["remote_id"] = str(pix["id"])
                        st["rel"] = rel
                        state[rel] = st
                        state.pop(prel, None)
                        moved += 1
                    except Exception as e:
                        failed += 1
                        state[rel] = dict(st, rel=rel, error=str(e))
        old = remote.get(rel)
        prev = state.get(rel) or {}
        _size_changed = (not old or int(old.get("size") or 0)
                         != int(st.get("size") or 0))
        # 内容原地修改但大小不变（配置/数据库/同名覆盖）时必须看 mtime；
        # scan_plan 预览已经按 mtime 判断，执行阶段口径要一致。
        _mtime_changed = bool(
            prev.get("mtime") and st.get("mtime")
            and int(prev.get("mtime")) != int(st.get("mtime")))
        if _size_changed or _mtime_changed:
            if old and old.get("id"):
                _cancel_shares_for_file(a, old["id"], _ancestor_ids(remote, rel))
            need_upload.add(rel)

    local_keys = set(local)
    extras = [(rel, x) for rel, x in remote.items()
              if rel not in local_keys and rel not in moved_old]
    extras.sort(key=lambda kv: kv[0].count("/"), reverse=True)
    for rel, x in extras:
        if _is_stopped(pid):
            raise ValueError("已停止")
        try:
            if x.get("id"):
                _cancel_shares_for_file(a, x["id"], _ancestor_ids(remote, rel))
                a.delete([x["id"]])
                deleted += 1
            state.pop(rel, None)
        except Exception:
            failed += 1

    # 登记上传任务目录树（上传前先显示完整树）
    bid = _register_upload_tree(p, local, remote, need_upload)

    # 第二阶段：云端清理完成后，再上传新增/替换文件。
    for rel, st in local.items():
        if st.get("is_dir"):
            continue
        if rel not in need_upload:
            old = remote.get(rel)
            if old:
                st2 = dict(st)
                st2["remote_id"] = str(old.get("id") or "")
                st2["rel"] = rel
                state[rel] = st2
            continue
        parent_rel = rel.rsplit("/", 1)[0] if "/" in rel else ""
        parent = _parent_id(parents, parent_rel, p.get("remote_id"))
        path = str(Path(p.get("local_path")) / rel)
        if _is_stopped(pid):
            _mark_upload_row(bid, rel, status="pending", progress=0.0, error="已停止", sync=True)
            raise ValueError("已停止")
        try:
            _mark_upload_row(bid, rel, status="running", progress=0.0, error=None, sync=True)
            _last_prog = [0.0]
            def _prog(pct, _rel=rel):
                now_p = time.time()
                if now_p - _last_prog[0] < 1.0:
                    return
                _last_prog[0] = now_p
                _mark_upload_row(bid, _rel, status="running", progress=float(pct))
            old0 = remote.get(rel) or {}
            old_id = str(old0.get("id") or "")
            old_backup = ""
            if (config.resolve_type(drive) in ("pan123", "quark") and old_id):
                # 先把旧文件改名让位，上传成功后删旧；失败则改回原名。
                # 绝不先删旧文件再传新文件，否则重试失败会两头空。
                old_backup = ".wb_old_%s" % old_id
                try:
                    a.rename(old_id, old_backup)
                except Exception:
                    old_backup = ""
            try:
                fid = a.upload(path, parent, on_progress=_prog,
                               should_cancel=lambda: _is_stopped(pid))
            except Exception as _e:
                if old_id and old_backup:
                    try:
                        a.rename(old_id, rel.rsplit("/", 1)[-1])
                    except Exception:
                        pass
                raise _e
            if old_id and old_backup:
                _cancel_shares_for_file(a, old_id, _ancestor_ids(remote, rel))
                try:
                    a.delete([old_id])
                    remote.pop(rel, None)
                except Exception:
                    pass
            st = dict(st)
            st["remote_id"] = str(fid)
            st["rel"] = rel
            state[rel] = st
            _mark_upload_row(bid, rel, status="done", progress=100.0,
                             remote_id=str(fid), error=None, finished_at=time.time(), sync=True)
            uploaded += 1
        except Exception as e:
            failed += 1
            state[rel] = dict(st, rel=rel, error=str(e))
            _mark_upload_row(bid, rel, status="failed", error=str(e), sync=True)

    for rel, st in local.items():
        if st.get("is_dir"):
            node = remote.get(rel) or {}
            st2 = dict(st)
            st2["remote_id"] = str(node.get("id") or "")
            st2["rel"] = rel
            state[rel] = st2
    _save_state(pid, state)
    return {"uploaded": uploaded, "deleted": deleted, "failed": failed,
            "moved": moved, "local": len(local), "remote": len(remote)}


def execute_plan_async(pid):
    import threading
    with _LOCK:
        if pid in _RUNNING:
            return False
        _RUNNING.add(pid)
        _STOP_FLAGS[pid] = False

    def run():
        try:
            with _LOCK:
                items = _load()
                for p in items:
                    if p.get("id") == pid:
                        p["last_status"] = "running"
                        p["last_error"] = ""
                        p["last_run_at"] = int(time.time() * 1000)
                        _save(items)
                        break
            r = execute_plan(pid)
            stopped = _is_stopped(pid)
            with _LOCK:
                items = _load()
                for p in items:
                    if p.get("id") == pid:
                        p["last_status"] = "stopped" if stopped else ("success" if not r.get("failed") else "failed")
                        p["last_error"] = "已停止" if stopped else ("" if not r.get("failed") else "%d 项失败" % r["failed"])
                        p["stats"] = r
                        p["next_run_at"] = int(time.time() * 1000) + int(p.get("interval_minutes") or 60) * 60000
                        p["updated_at"] = int(time.time() * 1000)
                        _save(items)
                        break
        except Exception as e:
            stopped = _is_stopped(pid)
            with _LOCK:
                items = _load()
                for p in items:
                    if p.get("id") == pid:
                        p["last_status"] = "stopped" if stopped else "failed"
                        p["last_error"] = "已停止" if stopped else str(e)
                        p["next_run_at"] = int(time.time() * 1000) + int(p.get("interval_minutes") or 60) * 60000
                        p["updated_at"] = int(time.time() * 1000)
                        _save(items)
                        break
        finally:
            with _LOCK:
                _RUNNING.discard(pid)
                _STOP_FLAGS.pop(pid, None)
    threading.Thread(target=run, daemon=True, name="backup-" + pid).start()
    return True


def scheduler_tick():
    now = int(time.time() * 1000)
    for p in list_plans():
        if not p.get("enabled", True):
            continue
        if p.get("last_status") in ("running", "queued"):
            continue
        due = int(p.get("next_run_at") or 0)
        if not due:
            due = int(p.get("created_at") or now) + int(p.get("interval_minutes") or 60) * 60000
            _plan_set(p["id"], next_run_at=due)
        if due <= now:
            run_plan(p["id"])
            execute_plan_async(p["id"])


def start_scheduler():
    global _SCHED
    if _SCHED and _SCHED.is_alive():
        return
    _SCHED_STOP.clear()
    def loop():
        while not _SCHED_STOP.wait(30):
            try:
                scheduler_tick()
            except Exception as e:
                print("[backup] scheduler tick failed:", e, flush=True)
    _SCHED = threading.Thread(target=loop, daemon=True, name="backup-scheduler")
    _SCHED.start()
