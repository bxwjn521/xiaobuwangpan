"""NAS 本地目录浏览（供下载目标选择器用）"""
import os
import time
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from .. import tasks, db, trim_api
from ..local_perm import probe_writable

router = APIRouter()


class MkdirBody(BaseModel):
    path: str
    name: str


@router.post("/mkdir")
def mkdir_nas(body: MkdirBody):
    """在 NAS 指定目录下新建文件夹（仅限 NAS 根内）"""
    roots = tasks.allowed_roots()
    if not roots:
        raise HTTPException(400, detail={"code": "no_roots",
                                         "message": "尚未授权任何目录，请先在网盘管理里添加目录授权"})
    base = roots[0]
    parent = str(Path(body.path or base).resolve())

    if not tasks.path_allowed(parent):
        raise HTTPException(400, detail={"code": "bad_path",
                                         "message": "只能操作挂载点内的路径"})
    if not os.path.isdir(parent):
        raise HTTPException(400, detail={"code": "not_dir",
                                         "message": f"目标目录不存在：{parent}"})

    name = (body.name or "").strip()
    if not name:
        raise HTTPException(400, detail={"code": "bad_name", "message": "名称不能为空"})
    if "/" in name or "\\" in name or name in (".", ".."):
        raise HTTPException(400, detail={"code": "bad_name", "message": "名称包含非法字符"})

    target = Path(parent) / name
    if target.exists():
        raise HTTPException(400, detail={"code": "exists",
                                         "message": f"已存在同名项：{name}"})
    try:
        target.mkdir(parents=False, exist_ok=False)
    except PermissionError:
        raise HTTPException(403, detail={
            "code": "need_auth", "message": "没有权限在该目录新建文件夹",
            "path": parent, "reason": "denied",
            "requestable": bool(trim_api.available())})
    except OSError as e:
        raise HTTPException(500, detail={"code": "mkdir_failed", "message": str(e)})

    return {"ok": True, "path": str(target)}


class EnsureDirBody(BaseModel):
    path: str


@router.post("/ensure-dir")
def ensure_dir(body: EnsureDirBody):
    """确保目录存在（不存在则递归创建，仅限 NAS 挂载点内）。"""
    raw = (body.path or "").strip()
    if not raw:
        raise HTTPException(400, detail={"code": "bad_path", "message": "目录不能为空"})
    target = str(Path(raw).resolve())
    if not tasks.path_allowed(target):
        raise HTTPException(400, detail={"code": "bad_path",
                                         "message": "只能创建挂载点内的目录"})
    ok, auth_path, reason = probe_writable(target)
    if not ok and reason == "denied":
        raise HTTPException(403, detail={
            "code": "need_auth", "message": "没有权限在该目录创建文件夹",
            "path": auth_path, "reason": reason,
            "requestable": bool(trim_api.available())})
    try:
        os.makedirs(target, exist_ok=True)
    except PermissionError:
        raise HTTPException(403, detail={
            "code": "need_auth", "message": "没有权限在该目录创建文件夹",
            "path": auth_path or target, "reason": "denied",
            "requestable": bool(trim_api.available())})
    except OSError as e:
        raise HTTPException(400, detail={"code": "mkdir_failed",
                                         "message": f"创建目录失败：{e}"})
    if not os.path.isdir(target):
        raise HTTPException(400, detail={"code": "not_dir", "message": "创建目录失败"})
    return {"ok": True, "path": target}


class RenameBody(BaseModel):
    path: str
    name: str


@router.post("/rename")
def rename_nas(body: RenameBody):
    """重命名文件/文件夹（只能改名字，不能换目录）

    软链接只改链接本身，不跟随到目标（避免改了真实文件的名字）。
    """
    raw = str(body.path or "").rstrip("/") or "/"
    rp = os.path.realpath(raw)
    parent = os.path.dirname(raw) or "/"
    parent_rp = os.path.realpath(parent)
    if not tasks.path_allowed(parent_rp) and not tasks.path_allowed(rp):
        raise HTTPException(400, detail={"code": "bad_path",
                                         "message": "路径不在挂载点内"})
    if rp in tasks.allowed_roots():
        raise HTTPException(400, detail={"code": "is_mount",
                                         "message": "挂载点这一层不能重命名，请用「更改自定义名称」"})
    if not os.path.lexists(raw):
        raise HTTPException(400, detail={"code": "not_found",
                                         "message": f"路径不存在：{body.path}"})

    name = (body.name or "").strip()
    if not name:
        raise HTTPException(400, detail={"code": "bad_name", "message": "名称不能为空"})
    if "/" in name or "\\" in name or name in (".", ".."):
        raise HTTPException(400, detail={"code": "bad_name", "message": "名称包含非法字符"})

    target = os.path.join(parent, name)
    if os.path.lexists(target) and os.path.abspath(target) != os.path.abspath(raw):
        raise HTTPException(400, detail={"code": "exists",
                                         "message": f"已存在同名项：{name}"})
    try:
        os.rename(raw, target)
    except OSError as e:
        raise HTTPException(500, detail={"code": "rename_failed", "message": str(e)})

    return {"ok": True, "path": target}


class DeleteBody(BaseModel):
    paths: list[str]


@router.post("/delete")
def delete_nas(body: DeleteBody):
    """删除（移入 .trash，不真删）；非空目录拒绝"""
    import shutil
    import time as _t

    paths = [str(x).rstrip("/") or "/" for x in (body.paths or []) if x]
    if not paths:
        raise HTTPException(400, detail={"code": "bad_request", "message": "未指定路径"})

    import uuid as _uuid
    roots = tasks.allowed_roots()
    moved = []
    for raw in paths:
        rp = os.path.realpath(raw)
        parent_rp = os.path.realpath(os.path.dirname(raw) or "/")
        if not tasks.path_allowed(parent_rp) and not tasks.path_allowed(rp):
            raise HTTPException(400, detail={"code": "bad_path",
                                             "message": f"路径不在挂载点内：{raw}"})
        if rp in roots:
            raise HTTPException(400, detail={"code": "is_mount",
                                            "message": "不能删除挂载点"})
        if not os.path.lexists(raw):
            continue
        p = raw
        pp = Path(p)
        # 软链接只移动链接本身，不跟随目标；也不检查目标目录是否为空
        if pp.is_dir() and not pp.is_symlink():
            try:
                if any(pp.iterdir()):
                    raise HTTPException(400, detail={"code": "not_empty",
                                                    "message": f"目录非空：{pp.name}"})
            except HTTPException:
                raise
            except Exception:
                pass
        try:
            _root_probe = parent_rp if pp.is_symlink() else p
            root = next((r for r in roots
                         if _root_probe == r
                         or _root_probe.startswith(r.rstrip("/") + "/")), None)
            if root:
                trash_root = Path(root) / ".trash"
                trash_root.mkdir(parents=True, exist_ok=True)
                # 毫秒 + 随机后缀，避免同秒同名互相覆盖
                dst = trash_root / (pp.name + "." + str(int(_t.time() * 1000))
                                    + "-" + _uuid.uuid4().hex[:6])
                if dst.exists():
                    dst = trash_root / (pp.name + "." + _uuid.uuid4().hex)
                shutil.move(str(pp), str(dst))
                moved.append(str(dst))
            else:
                if pp.is_dir():
                    pp.rmdir()
                else:
                    pp.unlink()
                moved.append(str(pp))
        except OSError as e:
            raise HTTPException(500, detail={"code": "delete_failed", "message": str(e)})

    return {"ok": True, "count": len(moved), "moved": moved}


@router.get("/roots")
def list_roots():
    """所有允许的挂载点根目录 + 自定义别名（面包屑「根」这一级）"""
    aliases = {}
    try:
        aliases = db.list_mount_aliases()
    except Exception:
        aliases = {}
    items = []
    for r in tasks.allowed_roots():
        items.append({"path": r, "name": aliases.get(r) or r, "alias": aliases.get(r) or "",
                      "is_mount": True})
    return {"roots": items}


@router.post("/alias")
def set_alias(body: dict):
    """设置/清除挂载点自定义名称（仅挂载点这一层，不允许重名，忽略大小写）"""
    path = str((body or {}).get("path") or "").strip()
    alias = str((body or {}).get("alias") or "").strip()
    if not path:
        raise HTTPException(400, detail={"code": "bad_path", "message": "缺少路径"})
    if not tasks.path_allowed(path):
        raise HTTPException(400, detail={"code": "bad_path", "message": "路径不在挂载点内"})
    try:
        rp = str(Path(path).resolve())
    except Exception:
        raise HTTPException(400, detail={"code": "bad_path", "message": "路径无效"})
    if rp not in tasks.allowed_roots():
        raise HTTPException(400, detail={"code": "not_mount",
                                         "message": "只有挂载点这一层可以设置名称"})
    if alias and ("/" in alias or "\\" in alias):
        raise HTTPException(400, detail={"code": "bad_name", "message": "名称不能包含斜杠"})
    try:
        return db.set_mount_alias(rp, alias)
    except ValueError as e:
        raise HTTPException(409, detail={"code": "duplicate", "message": str(e)})


@router.get("/check")
def check_nas(path: str = Query(..., description="要检查的目录")):
    target = str(Path(path).resolve())
    if not tasks.path_allowed(target):
        raise HTTPException(400, detail={"code": "bad_path",
                                         "message": "只能使用挂载点内的路径"})
    if not os.path.isdir(target):
        raise HTTPException(400, detail={"code": "not_dir",
                                         "message": f"不是有效目录：{target}"})
    return {"ok": True, "path": target}


@router.get("/list")
def list_nas(path: str = Query(None, description="要浏览的目录，留空=第一个挂载点")):
    roots = tasks.allowed_roots()
    if not roots:
        raise HTTPException(400, detail={"code": "no_roots",
                                         "message": "尚未授权任何目录，请先在网盘管理里添加目录授权"})
    base = roots[0]
    target = str(Path(path or base).resolve())

    # 防越界：必须落在任一挂载点之下
    if not tasks.path_allowed(target):
        raise HTTPException(400, detail={"code": "bad_path",
                                         "message": "只能浏览挂载点内的路径"})
    if not os.path.isdir(target):
        raise HTTPException(400, detail={"code": "not_dir",
                                         "message": f"不是有效目录：{target}"})

    dirs, files = [], []
    try:
        with os.scandir(target) as it:
            for e in it:
                try:
                    st = e.stat(follow_symlinks=False)
                except OSError:
                    continue
                if e.name == ".trash":
                    continue
                is_dir = e.is_dir(follow_symlinks=False)
                item = {
                    "name": e.name,
                    "path": str(Path(target) / e.name),
                    "mtime": int(st.st_mtime * 1000),
                    "size": 0 if is_dir else int(st.st_size),
                    "is_dir": is_dir,
                }
                (dirs if is_dir else files).append(item)
    except PermissionError:
        raise HTTPException(403, detail={
            "code": "need_auth", "message": "无权访问该目录",
            "path": target, "reason": "denied",
            "requestable": bool(trim_api.available())})

    dirs.sort(key=lambda x: x["name"])
    files.sort(key=lambda x: x["name"])
    parent = str(Path(target).parent)
    if parent == target:
        parent = None

    # 当前路径属于哪个挂载点（面包屑的「NAS」这一级）
    cur_root = ""
    for r in tasks.allowed_roots():
        try:
            if os.path.commonpath([target, r]) == r:
                cur_root = r
                break
        except ValueError:
            continue
    aliases = {}
    try:
        aliases = db.list_mount_aliases()
    except Exception:
        aliases = {}

    return {"path": target, "parent": parent, "root": cur_root or base,
            "cur_root": cur_root,
            "root_name": aliases.get(cur_root) or cur_root,
            "is_root": target in tasks.allowed_roots(),
            "roots": [{"path": r, "name": aliases.get(r) or r}
                      for r in tasks.allowed_roots()],
            "dirs": dirs, "files": files}


_SKIP_DIRS = {".trash", "@Recycle", "#recycle", "$RECYCLE.BIN",
              "System Volume Information", "@eaDir", "#snapshot"}


@router.get("/search")
def search_nas(path: str = Query(None, description="搜索起点目录"),
               q: str = Query("", description="关键字"),
               limit: int = Query(200, ge=1, le=500)):
    """在当前目录下递归搜索文件和文件夹（有数量和耗时上限）。"""
    roots = tasks.allowed_roots()
    if not roots:
        raise HTTPException(400, detail={"code": "no_roots",
                                         "message": "尚未授权任何目录，请先在网盘管理里添加目录授权"})
    base = str(Path(path or roots[0]).resolve())
    if not tasks.path_allowed(base):
        raise HTTPException(400, detail={"code": "bad_path",
                                         "message": "只能搜索挂载点内的路径"})
    if not os.path.isdir(base):
        raise HTTPException(400, detail={"code": "not_dir",
                                         "message": "不是有效目录：%s" % base})
    needle = str(q or "").strip().casefold()
    if not needle:
        return {"items": [], "truncated": False, "scanned": 0}

    items = []
    scanned = 0
    truncated = False
    deadline = time.time() + 8.0
    for root, dirs, files in os.walk(base, topdown=True):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d not in _SKIP_DIRS]
        if time.time() > deadline:
            truncated = True
            break
        for name, is_dir in [(d, True) for d in dirs] + [(f, False) for f in files]:
            scanned += 1
            if name.startswith("."):
                continue
            if needle not in name.casefold():
                continue
            p = os.path.join(root, name)
            try:
                st = os.stat(p)
            except OSError:
                continue
            items.append({
                "name": name,
                "path": p,
                "rel": os.path.relpath(p, base),
                "is_dir": is_dir,
                "size": 0 if is_dir else int(st.st_size),
                "mtime": int(st.st_mtime * 1000),
            })
            if len(items) >= limit:
                truncated = True
                break
        if len(items) >= limit or time.time() > deadline:
            if time.time() > deadline:
                truncated = True
            break

    items.sort(key=lambda x: (not x["is_dir"], x["name"].casefold()))
    return {"items": items, "truncated": truncated, "scanned": scanned}
