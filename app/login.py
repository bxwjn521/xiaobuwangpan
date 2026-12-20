"""应用自有登录：账号密码 + 服务端会话。

账号密码保存在 `data/login.json`（PBKDF2-SHA256 加盐哈希，不存明文）；
会话 token 只在 cookie 中出现，服务端保存其 SHA-256，重启不掉线。
"""
import hashlib
import hmac
import json
import os
import secrets
import threading
import time

from .paths import DATA_DIR

_FILE = DATA_DIR / "login.json"
_SESS_FILE = DATA_DIR / "sessions.json"
_LOCK = threading.RLock()

_ITERATIONS = 200_000
_MIN_PASSWORD = 3
DEFAULT_USERNAME = "666"
DEFAULT_PASSWORD = "666"

# 登录失败限速：同一 IP 5 分钟内最多 5 次
_FAIL_WINDOW = 300
_FAIL_MAX = 5
_FAILS: dict[str, list[float]] = {}

_sessions: dict[str, dict] = {}
_sessions_loaded = False


def _hash(password: str, salt: str, iterations: int) -> str:
    return hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), bytes.fromhex(salt), iterations
    ).hex()


def load() -> dict | None:
    try:
        with open(_FILE, encoding="utf-8") as f:
            data = json.load(f)
        if data.get("username") and data.get("salt") and data.get("hash"):
            return data
    except Exception:
        pass
    return None


def configured() -> bool:
    return load() is not None


def ensure_initial() -> bool:
    """首次运行未配置账号密码时写入初始账号/密码（均为 666）。"""
    if configured():
        return False
    save(DEFAULT_USERNAME, DEFAULT_PASSWORD)
    return True


def username() -> str:
    data = load()
    return str(data.get("username") or "") if data else ""


def password_ok(password: str) -> bool:
    return isinstance(password, str) and len(password) >= _MIN_PASSWORD


def _write(data: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = str(_FILE) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    os.chmod(tmp, 0o600)
    os.replace(tmp, _FILE)
    try:
        os.chmod(_FILE, 0o600)
    except Exception:
        pass


def save(name: str, password: str) -> None:
    """设置账号密码（重设密码会让所有会话失效）。"""
    salt = secrets.token_hex(16)
    data = {
        "username": name,
        "salt": salt,
        "hash": _hash(password, salt, _ITERATIONS),
        "iterations": _ITERATIONS,
        "updated_at": int(time.time()),
    }
    _write(data)
    revoke_all()


def update(name: str, password: str | None = None) -> None:
    """改账号名；password 为 None 时保留原密码。"""
    with _LOCK:
        data = load()
        if not data:
            raise RuntimeError("尚未设置登录账号")
        data["username"] = name
        if password is not None:
            salt = secrets.token_hex(16)
            data["salt"] = salt
            data["hash"] = _hash(password, salt, _ITERATIONS)
            data["iterations"] = _ITERATIONS
        data["updated_at"] = int(time.time())
        _write(data)


def verify(name: str, password: str) -> bool:
    data = load()
    if not data:
        return False
    # compare_digest 的 str 重载只支持 ASCII，中文用户名需按 UTF-8 字节比较
    if not hmac.compare_digest(
            str(name).encode("utf-8"), str(data["username"]).encode("utf-8")):
        return False
    calc = _hash(password, str(data["salt"]), int(data.get("iterations") or _ITERATIONS))
    return hmac.compare_digest(calc, str(data["hash"]))


def _load_sessions() -> None:
    global _sessions, _sessions_loaded
    with _LOCK:
        if _sessions_loaded:
            return
        _sessions_loaded = True
        try:
            with open(_SESS_FILE, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                _sessions = {k: v for k, v in data.items() if isinstance(v, dict)}
        except Exception:
            _sessions = {}


def _save_sessions() -> None:
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        tmp = str(_SESS_FILE) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(_sessions, f)
        os.chmod(tmp, 0o600)
        os.replace(tmp, _SESS_FILE)
    except Exception:
        pass


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def create_session(name: str) -> str:
    _load_sessions()
    token = secrets.token_urlsafe(32)
    with _LOCK:
        _sessions[_token_hash(token)] = {
            "username": name,
            "created": int(time.time()),
        }
        _save_sessions()
    return token


def check_session(token: str | None) -> bool:
    if not token:
        return False
    _load_sessions()
    with _LOCK:
        return _token_hash(token) in _sessions


def revoke(token: str | None) -> None:
    if not token:
        return
    _load_sessions()
    with _LOCK:
        if _sessions.pop(_token_hash(token), None) is not None:
            _save_sessions()


def revoke_all(except_token: str | None = None) -> None:
    _load_sessions()
    keep = _token_hash(except_token) if except_token else None
    with _LOCK:
        saved = dict(_sessions)
        _sessions.clear()
        if keep and keep in saved:
            _sessions[keep] = saved[keep]
        _save_sessions()


def too_many_failures(ip: str) -> bool:
    now = time.time()
    with _LOCK:
        arr = [t for t in _FAILS.get(ip, []) if now - t < _FAIL_WINDOW]
        _FAILS[ip] = arr
        return len(arr) >= _FAIL_MAX


def record_failure(ip: str) -> None:
    with _LOCK:
        _FAILS.setdefault(ip, []).append(time.time())


def clear_failures(ip: str) -> None:
    with _LOCK:
        _FAILS.pop(ip, None)
