"""夸克签到（多账号）：独立于主网盘，每个账号独立参数与自然日随机调度"""
import json
import logging
import os
import random
import re
import stat
import threading
import time
import urllib.parse
import uuid
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import httpx

from . import config

_log = logging.getLogger("quark.sign")

BASE = "https://drive-m.quark.cn/1/clouddrive"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) quark-cloud-drive/3.14.2 Chrome/112.0.5615.165 "
      "Electron/24.1.3.8 Safari/537.36 Channel/pckk_other_ch")

VIP_MAP = {
    "NORMAL": "普通用户",
    "EXP_SVIP": "88VIP",
    "SUPER_VIP": "SVIP",
    "Z_VIP": "SVIP+",
}

ACCOUNTS_PATH = config.DATA_DIR / "quark_sign_accounts.json"
HISTORY_PATH = config.DATA_DIR / "quark_sign_history.json"
HISTORY_DAYS = 30
HISTORY_MAX = 2000

_LOCK = threading.RLock()
_HISTORY_LOCK = threading.RLock()
_SIGN_LOCK = threading.Lock()
_started = False
_stop = threading.Event()
_thread = None


class SignError(Exception):
    def __init__(self, message, code=None, expired=False, no_data=False):
        self.message = message
        self.code = code
        self.expired = expired
        self.no_data = no_data
        super().__init__(message)


def _tz():
    name = config.get("timezone") or "Asia/Shanghai"
    try:
        return ZoneInfo(name)
    except Exception:
        try:
            return ZoneInfo("Asia/Shanghai")
        except Exception:
            return timezone(timedelta(hours=8))


def _default_account():
    return {
        "id": "",
        "name": "",
        "kps": "",
        "sign": "",
        "vcode": "",
        "created_at": 0,
        "day": "",
        "next_at": 0,
        "attempted_date": "",
        "last_sign_date": "",
        "last_sign_at": 0,
        "last_reward": 0,
        "last_result": "",
        "last_error": "",
        "error_kind": "",
        "params_ok": None,
        "retry_count": 0,
    }


def _load():
    with _LOCK:
        accounts = []
        try:
            if ACCOUNTS_PATH.exists():
                d = json.loads(ACCOUNTS_PATH.read_text("utf-8"))
                raw = d.get("accounts") if isinstance(d, dict) else None
                if isinstance(raw, list):
                    for item in raw:
                        if not isinstance(item, dict):
                            continue
                        rec = _default_account()
                        rec.update(item)
                        if (rec.get("id") and rec.get("kps")
                                and rec.get("sign") and rec.get("vcode")):
                            accounts.append(rec)
        except Exception as e:
            _log.warning("读取签到账号失败: %s", e)
        return {"accounts": accounts}


def _save(data):
    with _LOCK:
        try:
            ACCOUNTS_PATH.parent.mkdir(parents=True, exist_ok=True)
            tmp = ACCOUNTS_PATH.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), "utf-8")
            os.replace(tmp, ACCOUNTS_PATH)
            try:
                os.chmod(ACCOUNTS_PATH, stat.S_IRUSR | stat.S_IWUSR)
            except Exception:
                pass
        except Exception as e:
            _log.warning("保存签到账号失败: %s", e)


def _load_history():
    with _HISTORY_LOCK:
        data = {}
        try:
            if HISTORY_PATH.exists():
                d = json.loads(HISTORY_PATH.read_text("utf-8"))
                if isinstance(d, dict):
                    for aid, recs in d.items():
                        if isinstance(aid, str) and isinstance(recs, list):
                            data[aid] = [r for r in recs if isinstance(r, dict)]
        except Exception as e:
            _log.warning("读取签到历史失败: %s", e)
        return data


def _prune_history(data, today=None):
    tz = _tz()
    today = today or datetime.now(tz).date()
    cutoff = (today - timedelta(days=HISTORY_DAYS - 1)).isoformat()
    changed = False
    for aid in list(data.keys()):
        recs = data.get(aid)
        if not isinstance(recs, list):
            data.pop(aid, None)
            changed = True
            continue
        kept = [r for r in recs
                if isinstance(r, dict) and str(r.get("date") or "") >= cutoff]
        if len(kept) != len(recs):
            changed = True
        if len(kept) > HISTORY_MAX:
            kept = kept[-HISTORY_MAX:]
            changed = True
        if kept:
            data[aid] = kept
        else:
            data.pop(aid, None)
            changed = True
    return changed


def _save_history(data, prune=True):
    with _HISTORY_LOCK:
        try:
            if prune:
                _prune_history(data)
            HISTORY_PATH.parent.mkdir(parents=True, exist_ok=True)
            tmp = HISTORY_PATH.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), "utf-8")
            os.replace(tmp, HISTORY_PATH)
            try:
                os.chmod(HISTORY_PATH, stat.S_IRUSR | stat.S_IWUSR)
            except Exception:
                pass
        except Exception as e:
            _log.warning("保存签到历史失败: %s", e)


def _record_history(account_id, status, reward, trigger, at, message,
                    error="", progress=0, target=0):
    if not account_id:
        return
    with _HISTORY_LOCK:
        data = _load_history()
        _prune_history(data)
        recs = data.setdefault(account_id, [])
        date_s = datetime.fromtimestamp(at, _tz()).date().isoformat()
        if trigger == "check" and any(
            r.get("date") == date_s and r.get("status") in ("success", "already")
            for r in recs
        ):
            return
        recs.append({
            "at": float(at),
            "date": date_s,
            "status": status,
            "reward": int(reward or 0),
            "trigger": trigger,
            "message": message or "",
            "error": error or "",
            "progress": int(progress or 0),
            "target": int(target or 0),
        })
        if len(recs) > HISTORY_MAX:
            data[account_id] = recs[-HISTORY_MAX:]
        _save_history(data, prune=False)


def _delete_history(account_id):
    with _HISTORY_LOCK:
        data = _load_history()
        if account_id in data:
            data.pop(account_id, None)
            _save_history(data, prune=False)


def _prune_history_file():
    with _HISTORY_LOCK:
        data = _load_history()
        if _prune_history(data):
            _save_history(data, prune=False)


def _find(data, account_id):
    for a in data.get("accounts") or []:
        if a.get("id") == account_id:
            return a
    return None


def _params(a):
    return {
        "kps": a.get("kps") or "",
        "sign": a.get("sign") or "",
        "vcode": a.get("vcode") or "",
    }


def _clean_value(v):
    v = urllib.parse.unquote(str(v or "")).replace("%25", "%")
    return v.strip().strip("\"'").strip()


def extract_params(text):
    text = (text or "").strip()
    if not text:
        return {}
    text = text.replace("&amp;", "&")
    out = {}
    for key in ("kps", "sign", "vcode"):
        m = re.search(
            r"(?<![A-Za-z0-9_])" + key + r"\s*[=:]\s*\"?([^&;\s\"'<>]+)",
            text,
        )
        if m:
            out[key] = _clean_value(m.group(1))
    if not all(out.get(k) for k in ("kps", "sign", "vcode")):
        return {}
    return out


def _request(method, path, p, payload=None):
    url = BASE + path
    qs = {
        "pr": "ucpro",
        "fr": "android",
        "kps": p.get("kps"),
        "sign": p.get("sign"),
        "vcode": p.get("vcode"),
    }
    headers = {"User-Agent": UA, "Content-Type": "application/json"}
    try:
        with httpx.Client(timeout=15.0) as c:
            r = c.request(method, url, params=qs, json=payload, headers=headers)
    except Exception as e:
        raise SignError(f"请求签到接口失败：{e}") from e

    try:
        d = r.json()
    except Exception:
        if r.status_code == 401:
            raise SignError("登录态失效（HTTP 401）", expired=True) from None
        raise SignError(f"签到接口返回异常（HTTP {r.status_code}）") from None

    if d.get("data"):
        return d["data"]

    no_data = not d.get("data")
    msg = str(d.get("message") or d.get("msg")
              or ("接口未返回数据" if r.status_code == 200 else f"HTTP {r.status_code}"))
    low = msg.lower()
    expired = (
        r.status_code == 401
        or d.get("status") == 401
        or d.get("code") == 31001
        or "require login" in low
        or "guest" in low
    )
    raise SignError(msg, code=d.get("code"), expired=expired, no_data=no_data)


def _growth_info(p):
    try:
        return _request("GET", "/capacity/growth/info", p)
    except SignError as e:
        if e.no_data and not e.expired:
            raise SignError("读取签到信息失败，移动端参数可能已失效", expired=True) from e
        raise


def _growth_sign(p):
    d = _request("POST", "/capacity/growth/sign", p, {"sign_cyclic": True})
    try:
        return int(d.get("sign_daily_reward") or 0)
    except Exception:
        return 0


def _mb_text(n):
    try:
        return str(int(int(n) / 1024 / 1024))
    except Exception:
        return "0"


def _growth_summary(gi):
    gi = gi or {}
    cs = gi.get("cap_sign") or {}
    comp = gi.get("cap_composition") or {}
    return {
        "member_type": gi.get("member_type") or "",
        "member_name": VIP_MAP.get(gi.get("member_type") or "", gi.get("member_type") or ""),
        "total_capacity": gi.get("total_capacity"),
        "sign_reward": comp.get("sign_reward", 0),
        "sign_daily": bool(cs.get("sign_daily")),
        "sign_daily_reward": cs.get("sign_daily_reward", 0),
        "sign_progress": cs.get("sign_progress", 0),
        "sign_target": cs.get("sign_target", 0),
    }


def _random_for_day(day, tz):
    base = datetime(day.year, day.month, day.day, tzinfo=tz)
    return (base + timedelta(seconds=random.randint(300, 86340))).timestamp()


def _roll_day(a, tz, today, now):
    today_s = today.isoformat()
    if a.get("day") == today_s:
        return False
    a["day"] = today_s
    chosen = _random_for_day(today, tz)
    if chosen <= now:
        chosen = now + random.randint(10, 55)
    a["next_at"] = chosen
    a["retry_count"] = 0
    return True


def _sign_text(gi, reward, inc=0):
    cs = (gi or {}).get("cap_sign") or {}
    progress = int(cs.get("sign_progress") or 0) + inc
    target = int(cs.get("sign_target") or 0)
    return f"今日签到 +{_mb_text(reward)} MB，连签 ({progress}/{target})"


def _already_text(gi):
    cs = (gi or {}).get("cap_sign") or {}
    reward = cs.get("sign_daily_reward", 0)
    progress = int(cs.get("sign_progress") or 0)
    target = int(cs.get("sign_target") or 0)
    return f"今日已签到 +{_mb_text(reward)} MB，连签 ({progress}/{target})"


def _mark_success(a, gi, reward, signed_at, trigger="auto"):
    tz = _tz()
    today = datetime.now(tz).date()
    cs = (gi or {}).get("cap_sign") or {}
    a["last_sign_date"] = today.isoformat()
    a["attempted_date"] = today.isoformat()
    a["last_sign_at"] = signed_at
    a["last_reward"] = int(reward or 0)
    a["last_result"] = _sign_text(gi, reward, inc=1)
    a["last_error"] = ""
    a["error_kind"] = ""
    a["params_ok"] = True
    a["retry_count"] = 0
    a["next_at"] = _random_for_day(today + timedelta(days=1), tz)
    _record_history(
        a.get("id") or "", "success", reward, trigger, signed_at,
        a["last_result"], "",
        int(cs.get("sign_progress") or 0) + 1,
        int(cs.get("sign_target") or 0),
    )


def _mark_already(a, gi, now, trigger="auto"):
    tz = _tz()
    today = datetime.now(tz).date()
    cs = (gi or {}).get("cap_sign") or {}
    a["last_sign_date"] = today.isoformat()
    a["attempted_date"] = today.isoformat()
    a["last_sign_at"] = now
    a["last_reward"] = int(cs.get("sign_daily_reward") or 0)
    a["last_result"] = _already_text(gi)
    a["last_error"] = ""
    a["error_kind"] = ""
    a["params_ok"] = True
    a["retry_count"] = 0
    a["next_at"] = _random_for_day(today + timedelta(days=1), tz)
    _record_history(
        a.get("id") or "", "already", a["last_reward"], trigger, now,
        a["last_result"], "",
        int(cs.get("sign_progress") or 0),
        int(cs.get("sign_target") or 0),
    )


def _mark_error(a, err, now, trigger="auto"):
    tz = _tz()
    today = datetime.now(tz).date()
    a["attempted_date"] = today.isoformat()
    a["last_error"] = err.message
    a["error_kind"] = "params" if err.expired else "sign"
    if err.expired:
        a["params_ok"] = False
        a["next_at"] = _random_for_day(today + timedelta(days=1), tz)
        a["retry_count"] = 0
    else:
        n = int(a.get("retry_count") or 0) + 1
        a["retry_count"] = n
        if n >= 3:
            a["next_at"] = _random_for_day(today + timedelta(days=1), tz)
        else:
            a["next_at"] = now + 600
    _record_history(a.get("id") or "", "failed", 0, trigger, now,
                    "", err.message)


def _is_error(a, today_s):
    if a.get("params_ok") is False:
        return True
    return (
        a.get("error_kind") == "sign"
        and a.get("attempted_date") == today_s
        and a.get("last_sign_date") != today_s
    )


def _status(a, today_s):
    if _is_error(a, today_s):
        return "error"
    if a.get("last_sign_date") == today_s:
        return "signed"
    return "pending"


def _public(a, today_s):
    status = _status(a, today_s)
    return {
        "id": a.get("id") or "",
        "name": a.get("name") or "",
        "created_at": a.get("created_at") or 0,
        "params_ok": a.get("params_ok"),
        "signed_today": status == "signed",
        "status": status,
        "alert": status == "error",
        "next_at": int(a.get("next_at") or 0),
        "last_sign_at": int(a.get("last_sign_at") or 0),
        "last_reward": int(a.get("last_reward") or 0),
        "last_result": a.get("last_result") or "",
        "last_error": a.get("last_error") or "",
        "error_kind": a.get("error_kind") or "",
    }


def _summary(accounts, today_s):
    statuses = [_status(a, today_s) for a in accounts]
    alert_id = ""
    for a in accounts:
        if _status(a, today_s) == "error":
            alert_id = a.get("id") or ""
            break
    stamp = 0
    for a in accounts:
        stamp = max(stamp, int(a.get("last_sign_at") or 0))
    return {
        "total": len(accounts),
        "signed": statuses.count("signed"),
        "pending": statuses.count("pending"),
        "error": statuses.count("error"),
        "alert": statuses.count("error") > 0,
        "alert_id": alert_id,
        "stamp": stamp,
    }


def _next_name(accounts):
    used = {a.get("name") or "" for a in accounts}
    i = 1
    while f"账号 {i}" in used:
        i += 1
    return f"账号 {i}"


def _detail_from(a, growth, error="", today_s=None):
    if today_s is None:
        today_s = datetime.now(_tz()).date().isoformat()
    pub = _public(a, today_s)
    pub["configured"] = True
    if growth is not None:
        signed = bool(growth.get("sign_daily"))
        pub["signed_today"] = signed
        if pub["alert"]:
            pub["status"] = "error"
        elif signed:
            pub["status"] = "signed"
        else:
            pub["status"] = "pending"
    return {"account": pub, "growth": growth, "error": error}


def list_accounts():
    data = _load()
    today_s = datetime.now(_tz()).date().isoformat()
    return {
        "accounts": [_public(a, today_s) for a in data["accounts"]],
        "summary": _summary(data["accounts"], today_s),
    }


def account_detail(account_id, live=True):
    # 网络请求在锁外；保存时重新加载并只合并目标账号，避免阻塞 badge/自动签到
    return _account_detail_locked(account_id, live)


def _account_detail_locked(account_id, live=True):
    data = _load()
    a = _find(data, account_id)
    if not a:
        raise KeyError("账号不存在")
    _snap = dict(a)

    tz = _tz()
    now = time.time()
    today = datetime.now(tz).date()
    today_s = today.isoformat()
    changed = _roll_day(a, tz, today, now)
    growth = None
    error = ""

    if live:
        try:
            gi = _growth_info(_params(a))
            growth = _growth_summary(gi)
            if a.get("params_ok") is not True:
                a["params_ok"] = True
                changed = True
            if a.get("error_kind") == "params":
                a["last_error"] = ""
                a["error_kind"] = ""
                changed = True
            if growth["sign_daily"]:
                if a.get("last_sign_date") != today_s:
                    _mark_already(a, gi, now, "check")
                    changed = True
                else:
                    cs = gi.get("cap_sign") or {}
                    _record_history(
                        a.get("id") or "", "already",
                        int(cs.get("sign_daily_reward") or 0),
                        "check", now, _already_text(gi), "",
                        int(cs.get("sign_progress") or 0),
                        int(cs.get("sign_target") or 0),
                    )
                    if a.get("error_kind") == "sign":
                        a["last_error"] = ""
                        a["error_kind"] = ""
                        changed = True
        except SignError as e:
            error = e.message
            if e.expired:
                a["params_ok"] = False
                a["last_error"] = e.message
                a["error_kind"] = "params"
                changed = True
        except Exception as e:
            error = f"{type(e).__name__}: {e}"

    if changed:
        with _LOCK:
            data2 = _load()
            a2 = _find(data2, account_id)
            if not a2:
                raise KeyError("账号不存在")
            volatile = ("last_sign_date", "last_reward", "next_at",
                        "attempted_date", "last_attempt_at")
            for k, v in a.items():
                if k in volatile:
                    # 网络期间后台可能已签到：只有旧值和快照一致才覆盖
                    if a2.get(k) == _snap.get(k):
                        a2[k] = v
                elif v != _snap.get(k):
                    a2[k] = v
            _save(data2)
            a = a2
    return _detail_from(a, growth, error, today_s)


def add_account(name, text):
    p = extract_params(text)
    if not p:
        raise ValueError("未识别到完整的 kps / sign / vcode，请粘贴完整请求 URL 或三个参数")
    gi = _growth_info(p)

    with _LOCK:
        data = _load()
        tz = _tz()
        now = time.time()
        today = datetime.now(tz).date()
        today_s = today.isoformat()

        a = _default_account()
        a.update(p)
        a["id"] = uuid.uuid4().hex
        a["name"] = (name or "").strip()[:40] or _next_name(data["accounts"])
        a["created_at"] = now
        _roll_day(a, tz, today, now)
        if (gi.get("cap_sign") or {}).get("sign_daily"):
            _mark_already(a, gi, now, "check")

        data["accounts"].append(a)
        _save(data)
    return _detail_from(a, _growth_summary(gi), "", today_s)


def rename_account(account_id, name):
    name = (name or "").strip()[:40]
    if not name:
        raise ValueError("备注名不能为空")
    with _LOCK:
        data = _load()
        a = _find(data, account_id)
        if not a:
            raise KeyError("账号不存在")
        a["name"] = name
        _save(data)
    today_s = datetime.now(_tz()).date().isoformat()
    return _detail_from(a, None, "", today_s)


def update_account_params(account_id, text):
    p = extract_params(text)
    if not p:
        raise ValueError("未识别到完整的 kps / sign / vcode，请粘贴完整请求 URL 或三个参数")
    gi = _growth_info(p)

    with _LOCK:
        data = _load()
        a = _find(data, account_id)
        if not a:
            raise KeyError("账号不存在")

        tz = _tz()
        now = time.time()
        today = datetime.now(tz).date()
        today_s = today.isoformat()

        a.update(p)
        a["params_ok"] = True
        a["last_error"] = ""
        a["error_kind"] = ""
        a["retry_count"] = 0
        a["attempted_date"] = ""

        if a.get("last_sign_date") != today_s:
            next_day = datetime.fromtimestamp(int(a.get("next_at") or 0), tz).date()
            if next_day != today or int(a.get("next_at") or 0) <= now:
                a["next_at"] = now + 60
        if (gi.get("cap_sign") or {}).get("sign_daily"):
            _mark_already(a, gi, now, "check")

        _save(data)
    return _detail_from(a, _growth_summary(gi), "", today_s)


def delete_account(account_id):
    with _LOCK:
        data = _load()
        before = len(data["accounts"])
        data["accounts"] = [a for a in data["accounts"]
                            if a.get("id") != account_id]
        if len(data["accounts"]) == before:
            raise KeyError("账号不存在")
        _save(data)
    _delete_history(account_id)
    return list_accounts()


def get_history(account_id, days=30):
    data = _load()
    a = _find(data, account_id)
    if not a:
        raise KeyError("账号不存在")

    try:
        days = int(days)
    except Exception:
        days = HISTORY_DAYS
    days = max(1, min(HISTORY_DAYS, days))

    tz = _tz()
    today = datetime.now(tz).date()
    cutoff = (today - timedelta(days=days - 1)).isoformat()
    range_dates = [
        (today - timedelta(days=days - 1 - i)).isoformat()
        for i in range(days)
    ]

    with _HISTORY_LOCK:
        hist = _load_history()
        if _prune_history(hist, today):
            _save_history(hist, prune=False)
        recs = [
            r for r in (hist.get(account_id) or [])
            if str(r.get("date") or "") >= cutoff
        ]

    recs.sort(key=lambda r: float(r.get("at") or 0), reverse=True)

    priority = {"failed": 1, "already": 2, "success": 3}
    day_status = {}
    for r in recs:
        d = r.get("date")
        s = r.get("status")
        if not d:
            continue
        if d not in day_status or priority.get(s, 0) > priority.get(day_status[d], 0):
            day_status[d] = s

    success_days = sum(1 for v in day_status.values() if v == "success")
    already_days = sum(1 for v in day_status.values() if v == "already")
    failed_days = sum(1 for v in day_status.values() if v == "failed")

    return {
        "account": {"id": a.get("id") or "", "name": a.get("name") or ""},
        "days": days,
        "today": today.isoformat(),
        "range": range_dates,
        "records": recs,
        "day_status": day_status,
        "summary": {
            "attempts": len(recs),
            "success_days": success_days,
            "already_days": already_days,
            "failed_days": failed_days,
            "missing_days": max(0, days - len(day_status)),
        },
    }


_SIGN_STATE_FIELDS = (
    "day", "next_at", "last_sign_date", "attempted_date", "last_sign_at",
    "last_reward", "last_result", "last_error", "error_kind", "params_ok",
    "retry_count",
)


def _persist_sign(a):
    """只把签到状态字段合并回最新账号文件。

    _perform_sign 持有 _SIGN_LOCK 做网络请求，但增删改账号只持 _LOCK；
    若直接 _save(旧快照)，会把期间的新增/删除/改名整体覆盖掉。
    """
    aid = str((a or {}).get("id") or "")
    if not aid:
        return
    with _LOCK:
        data = _load()
        cur = _find(data, aid)
        if not cur:
            return          # 已被删除：不要复活
        for k in _SIGN_STATE_FIELDS:
            if k in a:
                cur[k] = a[k]
        _save(data)


def _perform_sign(account_id, manual=False):
    with _SIGN_LOCK:
        data = _load()
        a = _find(data, account_id)
        if not a:
            return {"ok": False, "error": "账号不存在", "not_found": True}

        tz = _tz()
        now = time.time()
        today = datetime.now(tz).date()
        today_s = today.isoformat()
        _roll_day(a, tz, today, now)

        if a.get("last_sign_date") == today_s and not manual:
            _persist_sign(a)
            return {"ok": True, "already": True, "skipped": True,
                    "reward": int(a.get("last_reward") or 0)}

        trigger = "manual" if manual else "auto"
        try:
            gi = _growth_info(_params(a))
            cs = gi.get("cap_sign") or {}
            if cs.get("sign_daily"):
                _mark_already(a, gi, now, trigger)
                already = True
            else:
                reward = _growth_sign(_params(a))
                _mark_success(a, gi, reward, now, trigger)
                already = False
            _persist_sign(a)
            return {"ok": True, "already": already,
                    "reward": int(a.get("last_reward") or 0)}
        except SignError as e:
            _mark_error(a, e, now, trigger)
            _persist_sign(a)
            return {"ok": False, "error": e.message, "expired": e.expired}
        except Exception as e:
            err = SignError(f"{type(e).__name__}: {e}")
            _mark_error(a, err, now, trigger)
            _persist_sign(a)
            return {"ok": False, "error": err.message}


def manual_sign(account_id):
    res = _perform_sign(account_id, manual=True)
    if res.get("not_found"):
        raise KeyError("账号不存在")
    if not res.get("ok"):
        raise SignError(res.get("error") or "签到失败",
                        expired=bool(res.get("expired")))
    detail = account_detail(account_id, live=True)
    detail["already"] = bool(res.get("already"))
    detail["reward"] = int(res.get("reward") or 0)
    return detail


def _process_due():
    data = _load()
    accounts = data["accounts"]
    if not accounts:
        return
    tz = _tz()
    now = time.time()
    today = datetime.now(tz).date()
    today_s = today.isoformat()
    changed = False
    due = []
    for a in accounts:
        if _roll_day(a, tz, today, now):
            changed = True
        if a.get("last_sign_date") == today_s:
            continue
        if now < int(a.get("next_at") or 0):
            continue
        due.append(a.get("id"))
    if changed:
        _save(data)

    for i, account_id in enumerate(due):
        if _stop.is_set():
            break
        if account_id:
            _perform_sign(account_id, manual=False)
        if i < len(due) - 1:
            _stop.wait(random.uniform(1.0, 3.0))


def _loop():
    _stop.wait(5)
    while not _stop.is_set():
        try:
            _process_due()
        except Exception as e:
            _log.warning("签到调度异常：%s", e)
        _stop.wait(30)


def start():
    global _started, _thread
    if _started:
        return
    _started = True
    _stop.clear()
    try:
        _prune_history_file()
    except Exception as e:
        _log.warning("清理签到历史失败: %s", e)
    _thread = threading.Thread(target=_loop, daemon=True, name="quark-sign")
    _thread.start()
    _log.warning("夸克签到调度已启动")


def stop():
    _stop.set()


def badge():
    data = _load()
    accounts = data["accounts"]
    today_s = datetime.now(_tz()).date().isoformat()
    s = _summary(accounts, today_s)
    return {
        "alert": s["alert"],
        "count": s["total"],
        "signed": s["signed"],
        "pending": s["pending"],
        "error": s["error"],
        "alert_id": s["alert_id"],
        "stamp": s["stamp"],
    }
