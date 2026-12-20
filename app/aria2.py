"""aria2c RPC 客户端：负责启动、下达任务、查询进度、调参"""
import os
import subprocess
import threading
import time
from pathlib import Path

import httpx

from . import config

RPC_PORT = int(os.environ.get("PAN_ARIA2_PORT", "6800"))
RPC_SECRET = os.environ.get("PAN_ARIA2_SECRET", "xiaobu-wangpan")
RPC_URL = f"http://127.0.0.1:{RPC_PORT}/jsonrpc"

# 单文件分片数 / 单服务器连接数。
# USB 机械盘 + 夸克侧总量限速时，16 分片没有收益：2026-12-04 实测
# 72 条连接（3.2MB/s）反而比 35 条（3.65MB/s）更慢，只增加寻道和切分开销。
SPLIT = 8
MAX_CONNECTION_PER_SERVER = 8

_proc = None
_lock = threading.RLock()


def _rpcurl():
    return RPC_URL


# 复用一个长连接客户端：每次新建 httpx.Client 都要重新 TCP 握手，
# 一次接口里多次 RPC 会累加成几十到几百毫秒的延迟。
_client = None
_client_lock = threading.Lock()


def _get_client():
    global _client
    if _client is None:
        with _client_lock:
            if _client is None:
                _client = httpx.Client(
                    timeout=15,
                    limits=httpx.Limits(max_keepalive_connections=8,
                                        max_connections=16),
                )
    return _client


def _call(method, params=None, timeout=None, retry_on_conn=True):
    """JSON-RPC 调用（复用长连接）"""
    payload = {
        "jsonrpc": "2.0",
        "id": "pan",
        "method": method,
        "params": [f"token:{RPC_SECRET}"] + (params or []),
    }
    kw = {"json": payload}
    if timeout is not None:
        kw["timeout"] = timeout
    try:
        c = _get_client()
        r = c.post(RPC_URL, **kw)
    except Exception:
        if not retry_on_conn:
            # addUri 非幂等：请求可能已在 aria2 侧生效，不能盲目重发
            raise
        # 单次异常不要销毁全局共享 Client（会影响其他线程）；
        # 用一个临时 Client 重试一次即可。
        with httpx.Client(timeout=(timeout or 15)) as _c2:
            r = _c2.post(RPC_URL, **kw)
    d = r.json()
    if "error" in d:
        raise RuntimeError(d["error"].get("message") or str(d["error"]))
    return d.get("result")


def _multicall(method: str, gids, chunk: int = 500) -> int:
    """批量调用（system.multicall），单条失败不影响其它。"""
    ids = [g for g in (gids or []) if g]
    if not ids:
        return 0
    ok = 0
    for i in range(0, len(ids), chunk):
        part = ids[i:i + chunk]
        calls = [{"methodName": method,
                  "params": [f"token:{RPC_SECRET}", g]} for g in part]
        payload = {"jsonrpc": "2.0", "id": "pan",
                   "method": "system.multicall", "params": [calls]}
        try:
            r = _get_client().post(RPC_URL, json=payload)
            d = r.json()
            if "error" in d:
                raise RuntimeError(d["error"].get("message") or str(d["error"]))
            res = d.get("result") or []
            # 成功项是 [返回值]；失败项是 {"code":...,"message":...}
            ok += sum(1 for x in res if isinstance(x, list))
        except Exception:
            for g in part:
                try:
                    _call(method, [g])
                    ok += 1
                except Exception:
                    pass
    return ok


def pause_many(gids) -> int:
    return _multicall("aria2.pause", gids)


def remove_many(gids, force: bool = False) -> int:
    return _multicall("aria2.forceRemove" if force else "aria2.remove", gids)


def is_alive() -> bool:
    try:
        _call("aria2.getVersion")
        return True
    except Exception:
        return False


def _aria2_bin():
    """定位 aria2c：优先用包内自带版本（bin/aria2），开发模式才回退系统。"""
    env = os.environ.copy()
    dest = (os.environ.get("TRIM_APPDEST") or "").strip()
    cands = []
    if os.environ.get("PAN_ARIA2C"):
        cands.append(os.environ["PAN_ARIA2C"])
    if dest:
        cands.append(os.path.join(dest, "bin", "aria2", "aria2c"))
    root = Path(__file__).resolve().parent.parent
    cands.append(str(root / "bin" / "aria2" / "aria2c"))
    for exe in cands:
        if exe and os.path.isfile(exe):
            lib = os.path.join(os.path.dirname(exe), "lib")
            if os.path.isdir(lib):
                old = env.get("LD_LIBRARY_PATH") or ""
                env["LD_LIBRARY_PATH"] = lib + ((":" + old) if old else "")
            return exe, env
    if dest:
        raise RuntimeError("缺少自带的 aria2c（bin/aria2/aria2c），请检查安装包")
    return "/usr/bin/aria2c", env


def ensure_started(session_dir=None, max_concurrent=5):
    """启动 aria2c（如未运行）"""
    global _proc
    with _lock:
        if is_alive():
            return True
        exe, child_env = _aria2_bin()
        sdir = session_dir or str(config.DATA_DIR / "aria2")
        Path(sdir).mkdir(parents=True, exist_ok=True)
        # aria2 要求 --input-file 必须存在，否则直接退出(code=1)
        sess = Path(sdir) / "aria2.session"
        if not sess.exists():
            sess.touch()
        args = [
            exe,
            "--enable-rpc=true",
            f"--rpc-listen-port={RPC_PORT}",
            "--rpc-listen-all=false",
            f"--rpc-secret={RPC_SECRET}",
            "--rpc-allow-origin-all=true",
            f"--max-concurrent-downloads={max_concurrent}",
            f"--split={SPLIT}",
            f"--max-connection-per-server={MAX_CONNECTION_PER_SERVER}",
            "--min-split-size=10M",
            "--continue=true",
            "--check-integrity=true",
            "--file-allocation=none",
            # 增大磁盘写缓存：多任务并发写机械盘时合并写、减少随机 IO
            "--disk-cache=128M",
            "--auto-file-renaming=false",
            "--allow-overwrite=true",
            "--max-tries=3",
            "--retry-wait=10",
            "--connect-timeout=20",
            "--timeout=60",
            "--summary-interval=0",
            "--console-log-level=warn",
            f"--input-file={sdir}/aria2.session",
            f"--save-session={sdir}/aria2.session",
            "--save-session-interval=30",
        ]
        try:
            # 不用 --daemon：自己持有子进程，start_new_session 让它脱离我们的终端
            _proc = subprocess.Popen(
                args,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
                env=child_env,
            )
        except Exception as e:
            raise RuntimeError(f"启动 aria2c 失败: {e}")

        # 等 RPC 就绪；超时就 kill 掉，避免留下僵尸/孤儿进程
        for _ in range(24):
            time.sleep(0.5)
            if is_alive():
                return True
            if _proc.poll() is not None:
                # 端口已被在跑的旧 aria2 占用时，新进程会立即退出；
                # 只要 RPC 能连上，就说明已有可用实例，直接复用。
                if is_alive():
                    return True
                raise RuntimeError(f"aria2c 退出，code={_proc.returncode}")
        try:
            _proc.kill()
        except Exception:
            pass
        if is_alive():
            return True
        raise RuntimeError("aria2c 启动超时（RPC 未就绪）")


def add_uri(url, target_dir, filename=None, headers=None) -> str:
    """添加下载任务，返回 gid"""
    opts = {
        "dir": target_dir,
        "split": str(SPLIT),
        "max-connection-per-server": str(MAX_CONNECTION_PER_SERVER),
        "min-split-size": "10M",
        "continue": "true",
        # 续传前校验已有分片完整性：坏块自动重下，避免"大小对但内容坏"
        "check-integrity": "true",
        "max-tries": "3",
        # 文件已存在且无 .aria2 时不要直接放弃，允许覆盖重下
        "allow-overwrite": "true",
        "auto-file-renaming": "false",
    }
    if filename:
        opts["out"] = filename
    header_list = []
    for k, v in (headers or {}).items():
        if v:
            header_list.append(f"{k}: {v}")
    if header_list:
        opts["header"] = header_list

    return _call("aria2.addUri", [[url], opts], retry_on_conn=False)


def tell_status(gid, strict: bool = False) -> dict:
    try:
        return _call("aria2.tellStatus", [gid, [
            "gid", "status", "totalLength", "completedLength",
            "downloadSpeed", "errorCode", "errorMessage", "files",
        ]])
    except Exception:
        if strict:
            raise
        return {}


def remove(gid, force=False):
    try:
        _call("aria2.remove" if not force else "aria2.forceRemove", [gid])
    except Exception:
        pass


def remove_result(gid):
    """清掉 aria2 结果列表里的条目（completed/removed/error 历史）。"""
    try:
        _call("aria2.removeDownloadResult", [gid])
    except Exception:
        pass


def shutdown(force: bool = False):
    """关闭 aria2（都会保存 session，供下次启动续传）。

    force=True 用 forceShutdown：立即中断当前下载再退出，
    避免应用停止时被「等下载完成」卡住。
    """
    try:
        _call("aria2.forceShutdown" if force else "aria2.shutdown", timeout=5)
    except Exception:
        pass


def pause(gid):
    try:
        _call("aria2.pause", [gid])
    except Exception:
        pass


def force_pause(gid):
    """waiting 队列里的条目用 forcePause 才会真正停下。"""
    try:
        _call("aria2.forcePause", [gid])
        return True
    except Exception:
        return False


def pause_all():
    """暂停 aria2 里全部任务（含数据库未登记的重复/孤儿条目）。"""
    try:
        _call("aria2.pauseAll")
    except Exception:
        pass


def unpause(gid):
    try:
        _call("aria2.unpause", [gid])
        return True
    except Exception:
        return False


def change_global_option(opts: dict):
    """运行时改参数（限速、并发数等）"""
    try:
        _call("aria2.changeGlobalOption", [opts])
    except Exception:
        pass


def set_limits(download_mbps=0, upload_mbps=0, max_concurrent=5):
    """设置速度上限与并发数；传 0 或 None 表示不限速"""
    def _fmt(v):
        if v is None or v == "" or int(v) <= 0:
            return "0"          # aria2 中 0 = 不限制
        return f"{int(v)}M"

    change_global_option({
        "max-download-limit": _fmt(download_mbps),
        "max-overall-download-limit": _fmt(download_mbps),
        "max-overall-upload-limit": _fmt(upload_mbps),
        "max-concurrent-downloads": str(int(max_concurrent)),
    })


def global_stat() -> dict:
    try:
        # 速度统计不能拖住任务面板接口，给 2 秒超时
        return _call("aria2.getGlobalStat", timeout=2)
    except Exception:
        return {}

def list_active(strict: bool = False) -> list:
    """列出所有活动下载（含 files 里的真实落盘路径）"""
    try:
        return _call("aria2.tellActive", [[
            "gid", "status", "totalLength", "completedLength",
            "downloadSpeed", "files",
        ]]) or []
    except Exception:
        if strict:
            raise
        return []


def list_active_brief() -> list:
    """轻量版：只要 gid 和速度，不取 files。

    aria2 返回 files 数组时，活跃任务的分片/连接多的话响应会非常慢
    （实测 10 个任务要 8 秒多）。只看速度和 gid 时用这个。
    """
    try:
        return _call("aria2.tellActive", [[
            "gid", "status", "downloadSpeed",
        ]]) or []
    except Exception:
        return []


def list_waiting(offset=0, num=1000, strict: bool = False) -> list:
    try:
        return _call("aria2.tellWaiting", [offset, num, [
            "gid", "status", "totalLength", "completedLength",
            "downloadSpeed", "files",
        ]]) or []
    except Exception:
        if strict:
            raise
        return []


def list_waiting_brief(offset=0, num=5000) -> list:
    """轻量版 waiting 列表：只要 gid 和状态（并发裁剪/恢复用）。"""
    try:
        return _call("aria2.tellWaiting", [offset, num, [
            "gid", "status",
        ]]) or []
    except Exception:
        return []


def path_of(entry) -> str:
    """从 tellActive/tellWaiting 的条目里取出目标文件全路径"""
    try:
        files = entry.get("files") or []
        if not files:
            return ""
        return files[0].get("path") or ""
    except Exception:
        return ""

def restart(session_dir=None, max_concurrent=5, wipe_session=False):
    """重启 aria2c。

    wipe_session=True 时：先停进程 → 把 session 文件清空 → 再启动，
    保证 aria2 内存里的旧任务列表彻底丢弃（否则 --save-session-interval
    会把它们写回去，下次启动又复活）。
    """
    global _proc

    # 0) wipe_session 时先让 aria2 自己退出；进程可能是上次启动
    #    （_proc 为 None）留下的，只清 session 文件杀不掉内存里的队列。
    if wipe_session:
        try:
            _call("aria2.forceShutdown")
        except Exception:
            pass
        import socket as _sock0
        for _ in range(40):
            time.sleep(0.2)
            try:
                with _sock0.socket(_sock0.AF_INET, _sock0.SOCK_STREAM) as _s0:
                    _s0.settimeout(0.2)
                    if _s0.connect_ex(("127.0.0.1", RPC_PORT)) != 0:
                        break
            except Exception:
                break

    # 1) 停掉当前进程（先 terminate，超时再 kill）
    with _lock:
        if _proc is not None:
            try:
                _proc.terminate()
            except Exception:
                pass
            try:
                _proc.wait(timeout=8)
            except Exception:
                try:
                    _proc.kill()
                except Exception:
                    pass
        _proc = None

    # 2) 等端口释放
    import socket as _sock
    for _ in range(30):
        time.sleep(0.2)
        try:
            with _sock.socket(_sock.AF_INET, _sock.SOCK_STREAM) as _s:
                _s.settimeout(0.2)
                if _s.connect_ex(("127.0.0.1", RPC_PORT)) != 0:
                    break
        except Exception:
            break

    # 3) 清空 session（必须在进程已退出之后）
    sdir = session_dir or str(config.DATA_DIR / "aria2")
    if wipe_session:
        try:
            sess = Path(sdir) / "aria2.session"
            Path(sdir).mkdir(parents=True, exist_ok=True)
            sess.write_text("", encoding="utf-8")
        except Exception:
            pass

    # 4) 重新启动
    return ensure_started(session_dir=session_dir, max_concurrent=max_concurrent)
