"""网盘账号管理：同一类型可以添加多个账号。"""
from concurrent.futures import ThreadPoolExecutor

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from .. import config, db
from ..registry import ADAPTERS, drop_adapter, get_adapter

router = APIRouter()

# 引用 drive（账号 id）的任务表：删除账号前必须确认没有任务在用
_TASK_TABLES = [
    "transfer_tasks", "movie_tasks",
    "download_tasks", "download_files",
    "upload_batches", "upload_files", "upload_tasks",
    "scheduled_jobs", "caiji_tasks", "cross_tasks", "scrape_tasks",
]


class AccountIn(BaseModel):
    type: str
    alias: str = ""


class AccountPatch(BaseModel):
    alias: str = ""


def _status(aid: str) -> dict:
    try:
        return get_adapter(aid).login_status()
    except Exception as e:
        return {"ok": False, "account": None, "error": str(e)[:200]}


def _row(acc: dict, st: dict) -> dict:
    aid = acc.get("id")
    type_ = acc.get("type")
    name = config.account_name(aid)
    # 没设置自定义别名时，优先用登录状态返回的昵称（而不是保存的手机号/登录名）
    if not (acc.get("alias") or "").strip():
        _nick = str((st or {}).get("account") or "").strip()
        if _nick:
            name = _nick
    return {
        "id": aid,
        "type": type_,
        "name": name,
        "alias": acc.get("alias") or "",
        "account": (st or {}).get("account"),
        "vip": (st or {}).get("vip"),
        "phone": (acc.get("data") or {}).get("phone") or "",
        "status": st or {"ok": False, "account": None},
        "created_at": acc.get("created_at"),
    }


def _likely_logged_in(type_: str, data: dict) -> bool:
    """只根据本地保存的凭据推测是否登录过，用于首屏骨架，不发网络请求。"""
    d = data or {}
    if type_ == "pan123":
        return bool(str(d.get("token") or "").strip())
    if type_ == "cloud189":
        return bool(str(d.get("session_key") or "").strip()
                    and str(d.get("access_token") or "").strip())
    for k in ("cookie", "access_token"):
        if str(d.get(k) or "").strip():
            return True
    return False


@router.get("")
def list_accounts(fast: int = 0):
    accounts = config.list_accounts()
    if fast:
        # 首屏骨架用：只读本地配置，不等网盘登录态
        return {"ok": True, "accounts": [{
            "id": a.get("id"),
            "type": a.get("type"),
            "name": config.account_name(a.get("id")),
            "alias": a.get("alias") or "",
            "phone": (a.get("data") or {}).get("phone") or "",
            "likely": _likely_logged_in(a.get("type"), a.get("data")),
            "status": {"ok": None, "account": None},
        } for a in accounts]}
    if accounts:
        with ThreadPoolExecutor(max_workers=min(8, len(accounts))) as ex:
            stats = list(ex.map(lambda a: _status(a.get("id")), accounts))
    else:
        stats = []
    return {"ok": True, "accounts": [_row(a, s) for a, s in zip(accounts, stats)]}


@router.post("")
def create_account(body: AccountIn):
    type_ = str(body.type or "").strip()
    if type_ not in ADAPTERS:
        raise HTTPException(400, "不支持的网盘类型")
    acc = config.new_account(type_, alias=body.alias)
    try:
        drop_adapter(acc["id"])
    except Exception:
        pass
    return {"ok": True, "account": _row(acc, {"ok": False, "account": None})}


@router.patch("/{aid}")
def rename_account(aid: str, body: AccountPatch):
    if not config.get_account(aid):
        raise HTTPException(404, "账号不存在")
    acc = config.update_account(aid, alias=str(body.alias or "").strip())
    return {"ok": True, "account": _row(acc, _status(aid))}


def _usage(aid: str) -> tuple[int, dict]:
    total, detail = 0, {}
    try:
        c = db.get_conn()
    except Exception:
        return 0, {}
    _extra_cols = {
        "cross_tasks": ("source_drive", "target_drive"),
        "transfer_tasks": ("other_cloud_drive",),
        "movie_tasks": ("other_cloud_drive",),
        "scrape_tasks": ("drive",),
    }
    for t in _TASK_TABLES:
        try:
            cols = [r[1] for r in c.execute("PRAGMA table_info(" + t + ")")]
            checks = []
            if "drive" in cols:
                checks.append("drive=?")
            for col in _extra_cols.get(t, ()):
                if col in cols:
                    checks.append(col + "=?")
            if not checks:
                continue
            n = c.execute("SELECT COUNT(*) FROM " + t + " WHERE ("
                          + " OR ".join(checks) + ")",
                          [aid] * len(checks)).fetchone()[0]
            if n:
                detail[t] = int(n)
                total += int(n)
        except Exception:
            continue
    return total, detail


def _purge_usage(aid: str) -> dict:
    """删除账号前（用户已确认）清空其全部任务记录。

    先停掉运行中的下载（aria2）和上传（分批中止），再删各任务表的记录。
    只删记录，不删磁盘上已下载完成的文件。
    """
    deleted = {}
    c = db.get_conn()
    # 1) 停掉运行中的下载任务，避免删除记录后 aria2 变成孤儿
    try:
        from .. import aria2
        gids = [r[0] for r in c.execute(
            "SELECT gid FROM download_tasks WHERE drive=? AND gid IS NOT NULL "
            "AND gid<>'' AND status IN ('running','queueing','retrying','pending','paused')",
            (aid,)).fetchall()]
        for g in gids:
            try:
                aria2.remove(g, force=True)
            except Exception:
                pass
    except Exception:
        pass
    # 2) 中止在途上传（分片线程不能继续写云端）
    try:
        from .. import tasks as _tasks
        bids = [r[0] for r in c.execute(
            "SELECT DISTINCT batch_id FROM upload_files WHERE drive=? "
            "AND batch_id IS NOT NULL", (aid,)).fetchall()]
        for bid in bids:
            try:
                _tasks.abort_upload_entry(int(bid))
            except Exception:
                pass
    except Exception:
        pass
    # 3) 删除各任务表的记录
    extra = {"movie_tasks": ("other_cloud_drive",), "scrape_tasks": ("drive",)}
    for t in _TASK_TABLES:
        try:
            cols = [r[1] for r in c.execute("PRAGMA table_info(" + t + ")")]
            checks = []
            if "drive" in cols:
                checks.append("drive=?")
            for col in extra.get(t, ()):
                if col in cols:
                    checks.append(col + "=?")
            if not checks:
                continue
            cur = c.execute("DELETE FROM " + t + " WHERE ("
                            + " OR ".join(checks) + ")",
                            [aid] * len(checks))
            if cur.rowcount:
                deleted[t] = int(cur.rowcount)
        except Exception:
            continue
    try:
        c.commit()
    except Exception:
        pass
    return deleted


@router.delete("/{aid}")
def delete_account(aid: str, force: int = 0):
    acc = config.get_account(aid)
    if not acc:
        raise HTTPException(404, "账号不存在")
    total, detail = _usage(aid)
    if total and not force:
        raise HTTPException(409, detail={
            "code": "account_in_use",
            "message": "还有 %d 个任务在使用该账号，请先处理任务" % total,
            "total": total,
            "tables": detail,
        })
    purged = {}
    if total and force:
        # 用户已确认：先清空该账号的全部任务记录，再删账号
        purged = _purge_usage(aid)
    config.delete_account(aid)
    drop_adapter(aid)
    return {"ok": True, "id": aid, "purged": purged}
