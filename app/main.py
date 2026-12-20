"""网盘项目 · FastAPI 入口"""
import html
import os
import re
import time
import urllib.parse
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

from . import config
from . import login as app_login
from . import title as site_title
from .routes import drive, home, login, dl, task, fileops, share, job, nas, upload, trash, direct, backup, search, transfer as transfer_route, movie, movie_tasks, accounts, caiji, caiji_tasks, catalog, scrape, auth as auth_route, ui_history, merge as merge_route
from . import updater as updater_mod

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"

app = FastAPI(title="网盘项目", docs_url=None, redoc_url=None)


@app.on_event("shutdown")
def _shutdown():
    try:
        from . import movie_meta
        movie_meta.close_clients()
    except Exception:
        pass
    # 音轨合并：杀掉可能还在运行/暂停的 ffmpeg，避免孤儿进程
    try:
        from . import merge as _merge
        _merge.shutdown()
    except Exception as _e:
        print(f"[shutdown] merge 清理失败: {_e}", flush=True)
    # 应用停止时一并关闭 aria2：优雅退出并保存 session，避免留下孤儿下载进程
    try:
        from . import aria2
        if aria2.is_alive():
            aria2.shutdown(force=True)
            for _ in range(10):
                time.sleep(0.5)
                if not aria2.is_alive():
                    break
            print("[shutdown] aria2 已关闭", flush=True)
    except Exception as _e:
        print(f"[shutdown] aria2 关闭失败: {_e}", flush=True)


@app.on_event("startup")
def _startup():
    # 授权目录权限兜底：无权限时补应用用户 ACE 并重试一次
    try:
        from . import fs_fix
        fs_fix.install()
    except Exception as _e:
        print(f"[acl-fix] 安装失败: {_e}", flush=True)
    try:
        if app_login.ensure_initial():
            print("[auth] 已写入初始登录账号/密码（666/666）", flush=True)
    except Exception as _e:
        print(f"[auth] 初始化登录账号失败: {_e}", flush=True)
    config.load()
    # 任务队列放后台初始化，aria2 起不来也不能拖垮 Web 服务
    def _boot_tasks():
        try:
            from . import tasks
            tasks._load_settings()
            tasks.start()
            print("[startup] task queue ready", flush=True)
        except Exception as e:
            print("[startup] task queue failed:", e, flush=True)

    # 先跑数据库迁移，再起上传调度（否则 reset_stale_hashing 会因缺列报错）
    from . import db as _db
    _db.init()
    # 音轨合并：启动串行队列（重启后残留 running 标记为失败）
    try:
        from . import merge as _merge
        _merge.start()
    except Exception as _e:
        print(f"[merge] start failed: {_e}", flush=True)
    # 匹配元信息表：清理超过 7 天未使用的记录和上传海报
    try:
        from . import scrape_meta as _smeta
        _smeta.cleanup_orphans(7)
    except Exception as _e:
        print(f"[scrape-meta] cleanup failed: {_e}", flush=True)
    # 跨盘转存：重启后跨盘线程已中断，标记失败并回收残留缓存
    try:
        _db.mark_interrupted_cross_runs()
        from . import cross_transfer as _cross
        _n = _cross.cleanup_orphans(set())
        if _n:
            print(f"[cross] 清理残留缓存目录 {_n} 个", flush=True)
    except Exception as _e:
        print(f"[cross] 启动恢复失败: {_e}", flush=True)
    try:
        from . import backup as _backup
        _backup.start_scheduler()
    except Exception as _e:
        print(f"[backup] scheduler start failed: {_e}", flush=True)
    try:
        _resumed, _failed = _db.resume_interrupted_uploads()
        if _resumed or _failed:
            print(f"[upload] 中断上传恢复：续传 {_resumed}，失败 {_failed}", flush=True)
        if _failed:
            _db.rebuild_upload_dir_stats()
    except Exception as _e:
        print(f"[upload] 恢复中断上传失败: {_e}", flush=True)

    try:
        from . import tasks as _tasks_cpu
        _tasks_cpu.apply_cpu_limit()
    except Exception as _e:
        print(f"[cpu] 限制 CPU 失败: {_e}", flush=True)

    try:
        from . import catalog_sources as _catalog_sources
        _catalog_sources.warmup()
    except Exception as _e:
        print(f"[catalog] warmup failed: {_e}", flush=True)

    try:
        _db.reset_running_jobs()
    except Exception as _e:
        print(f"[jobs] 复位中断任务失败: {_e}", flush=True)
    from . import jobs as _jobs
    _jobs.start()

    try:
        from . import cross_tasks as _cross_tasks
        _cross_tasks.start()
        print("[cross] task queue started", flush=True)
    except Exception as _e:
        print(f"[cross] task queue start failed: {_e}", flush=True)
    try:
        from . import transfer as _transfer
        _transfer.start()
    except Exception as _e:
        print(f"[transfer] scheduler start failed: {_e}", flush=True)
    try:
        from . import movie_transfer as _movie_transfer
        _movie_transfer.start()
    except Exception as _e:
        print(f"[movie] watcher start failed: {_e}", flush=True)
    try:
        from . import queues as _queues
        _queues.start()
    except Exception as _e:
        print(f"[movie] watcher start failed: {_e}", flush=True)
    try:
        from . import signin as _signin
        _signin.start()
    except Exception as _e:
        print(f"[signin] 签到调度启动失败: {_e}", flush=True)
    try:
        from . import relay as _relay
        _relay.start()
    except Exception as _e:
        print(f"[relay1] 中转站调度启动失败: {_e}", flush=True)
    try:
        from . import flowus as _flowus
        _flowus.start()
    except Exception as _e:
        print(f"[flowus] 资源站调度启动失败: {_e}", flush=True)
    try:
        from . import dyyj as _dyyj
        _dyyj.start()
    except Exception as _e:
        print(f"[dyyj] 电影云集调度启动失败: {_e}", flush=True)
    try:
        from . import panres as _panres
        _panres.start()
    except Exception as _e:
        print(f"[panres] Github 资源导航调度启动失败: {_e}", flush=True)
    try:
        from . import panzi as _panzi
        _panzi.start()
    except Exception as _e:
        print(f"[panzi] 盘子影视调度启动失败: {_e}", flush=True)
    try:
        from . import caiji_runner as _caiji_runner
        _caiji_runner.start()
    except Exception as _e:
        print(f"[caiji] 采集任务调度启动失败: {_e}", flush=True)
    try:
        from . import scrape_tasks as _scrape_tasks
        _scrape_tasks.start()
        print("[scrape] task queue started", flush=True)
    except Exception as _e:
        print(f"[scrape] task queue start failed: {_e}", flush=True)
    from . import tasks as _tasks
    _tasks.start_upload()
    import threading

    # 目录授权：先从本地缓存恢复，再按需从飞牛开放 API 同步
    # 后台静默自动升级(手动弹窗仍可随时检查/更新)
    try:
        updater_mod.start_auto_loop()
    except Exception as _e:
        print(f"[update] 启动静默自动升级线程失败: {_e}", flush=True)

    try:
        from . import auth_dirs as _auth_dirs, trim_api as _trim_api
        _auth_dirs._load()
        if _trim_api.available():
            def _refresh_auth_dirs():
                import time as _time
                while True:
                    try:
                        _auth_dirs.refresh(force=True)
                    except Exception:
                        pass
                    _time.sleep(60)
            threading.Thread(target=_refresh_auth_dirs, daemon=True,
                             name="auth-dirs").start()
    except Exception as _e:
        print(f"[auth] 目录授权初始化失败: {_e}", flush=True)

    threading.Thread(target=_boot_tasks, daemon=True, name="task-boot").start()


app.include_router(home.router, prefix="/api/home", tags=["home"])
app.include_router(drive.router, prefix="/api/drive", tags=["drive"])
app.include_router(accounts.router, prefix="/api/accounts", tags=["accounts"])
app.include_router(login.router, prefix="/api/login", tags=["login"])
app.include_router(dl.router, prefix="/dl", tags=["download"])
app.include_router(task.router, prefix="/api/task", tags=["task"])
app.include_router(fileops.router, prefix="/api/file", tags=["fileops"])
app.include_router(share.router, prefix="/api/share", tags=["share"])
app.include_router(trash.router, prefix="/api/trash", tags=["trash"])
app.include_router(direct.router, prefix="/api/direct", tags=["direct"])
app.include_router(backup.router, prefix="/api/backup", tags=["backup"])
app.include_router(job.router, prefix="/api/job", tags=["job"])
app.include_router(search.router, prefix="/api/search", tags=["search"])
app.include_router(transfer_route.router, prefix="/api/transfer", tags=["transfer"])
app.include_router(nas.router, prefix="/api/nas", tags=["nas"])
app.include_router(upload.router, prefix="/api/upload", tags=["upload"])
app.include_router(movie.router, prefix="/api/movie", tags=["movie"])
app.include_router(movie_tasks.router, prefix="/api/movie-tasks", tags=["movie-tasks"])
app.include_router(caiji.router, prefix="/api/caiji", tags=["caiji"])
app.include_router(caiji_tasks.router, prefix="/api/caiji-tasks", tags=["caiji-tasks"])
app.include_router(catalog.router, prefix="/api/catalog", tags=["catalog"])
app.include_router(scrape.router, prefix="/api/scrape", tags=["scrape"])
app.include_router(auth_route.router, prefix="/api/auth", tags=["auth"])
app.include_router(ui_history.router, prefix="/api/ui", tags=["ui-history"])
app.include_router(merge_route.router, prefix="/api/merge", tags=["merge"])
app.include_router(updater_mod.router, prefix="/api/update", tags=["update"])


# 应用自有登录：账号密码 + 服务端会话（不依赖飞牛统一网关）。
_LOGIN_COOKIE = "wp_session"
_LOGIN_PUBLIC = {"/login", "/api/auth/login", "/api/health",
                 "/favicon.ico", "/manifest.json"}

_LOGIN_REQUIRED_BODY = (
    b'{"ok":false,"detail":{"code":"login_required",'
    b'"message":"\u8bf7\u5148\u767b\u5f55"}}'
)

_NOT_INITIALIZED_HTML = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>尚未设置登录账号</title>
<style>body{margin:0;height:100vh;display:flex;align-items:center;justify-content:center;
background:#0b0f14;color:#e6edf3;font-family:system-ui,-apple-system,sans-serif}
.box{max-width:460px;padding:28px 32px;background:#141c26;border:1px solid #263241;
border-radius:12px;line-height:1.8}.box h1{font-size:17px;margin:0 0 10px}
.box p{margin:0;color:#9fb0c3;font-size:14px}code{color:#7cc4ff}</style></head>
<body><div class="box"><h1>尚未设置登录账号</h1>
<p>本应用需要先设置登录账号密码。请通过安装向导安装，或在服务器上执行：<br>
<code>python3 -m app.login_cli set 账号 密码</code></p></div></body></html>"""


def _cookie_value(raw: bytes, name: str) -> str:
    for part in raw.decode("latin-1").split(";"):
        k, _, v = part.strip().partition("=")
        if k == name and v:
            return v.strip()
    return ""


class _LoginMiddleware:
    """应用登录校验：没有有效会话就跳登录页 / 401。"""

    def __init__(self, application):
        self.application = application

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            return await self.application(scope, receive, send)
        path = scope.get("path") or "/"
        if path in _LOGIN_PUBLIC or path.startswith("/static/"):
            return await self.application(scope, receive, send)

        headers = dict(scope.get("headers") or [])
        token = _cookie_value(headers.get(b"cookie", b""), _LOGIN_COOKIE)
        if app_login.check_session(token):
            return await self.application(scope, receive, send)

        if not app_login.configured():
            body = _NOT_INITIALIZED_HTML.encode("utf-8")
            await send({
                "type": "http.response.start",
                "status": 503,
                "headers": [
                    (b"content-type", b"text/html; charset=utf-8"),
                    (b"cache-control", b"no-store"),
                    (b"content-length", str(len(body)).encode("ascii")),
                ],
            })
            await send({"type": "http.response.body", "body": body})
            return

        if path.startswith("/api/"):
            await send({
                "type": "http.response.start",
                "status": 401,
                "headers": [
                    (b"content-type", b"application/json; charset=utf-8"),
                    (b"cache-control", b"no-store"),
                    (b"content-length",
                     str(len(_LOGIN_REQUIRED_BODY)).encode("ascii")),
                ],
            })
            await send({"type": "http.response.body",
                        "body": _LOGIN_REQUIRED_BODY})
            return

        query = (scope.get("query_string") or b"").decode("latin-1")
        target = path + ("?" + query if query else "")
        location = "/login?next=" + urllib.parse.quote(target, safe="")
        await send({
            "type": "http.response.start",
            "status": 302,
            "headers": [
                (b"location", location.encode("latin-1")),
                (b"cache-control", b"no-store"),
                (b"content-length", b"0"),
            ],
        })
        await send({"type": "http.response.body", "body": b""})


app.add_middleware(_LoginMiddleware)


NO_CACHE = {"Cache-Control": "no-cache, no-store, must-revalidate", "Pragma": "no-cache"}

MOBILE_UA_RE = re.compile(
    r"Android|iPhone|iPod|Mobile|Windows Phone|IEMobile|Opera Mini|BlackBerry",
    re.I,
)


def _wants_mobile(request: Request) -> bool:
    """优先用用户手动切换的 cookie，其次看 UA / Client Hints。"""
    # 手机版外壳里的 iframe 固定用桌面版页面
    if request.query_params.get("embed") == "1":
        return False
    pref = request.cookies.get("ui_mode")
    if pref == "mobile":
        return True
    if pref == "desktop":
        return False
    if request.headers.get("sec-ch-ua-mobile") == "?1":
        return True
    ua = request.headers.get("user-agent", "") or ""
    return bool(MOBILE_UA_RE.search(ua))


@app.get("/")
def index(request: Request):
    page = "m/index.html" if _wants_mobile(request) else "index.html"
    idx = STATIC_DIR / page
    if idx.exists():
        body = idx.read_text("utf-8")
        name = site_title.get_title()
        if name != site_title.DEFAULT_TITLE:
            body = body.replace(site_title.DEFAULT_TITLE, html.escape(name))
        return Response(content=body, media_type="text/html; charset=utf-8",
                        headers=NO_CACHE)
    return RedirectResponse("/static/index.html")


@app.get("/login")
def login_page():
    page = STATIC_DIR / "login.html"
    if page.exists():
        return FileResponse(str(page), media_type="text/html; charset=utf-8",
                            headers=NO_CACHE)
    return Response("login page missing", status_code=500)


@app.get("/api/health")
def health():
    return {"ok": True, "nas_root": config.get("nas_root")}


# 旧书签兼容：静态页不再直接作为文档打开（相对资源会错位）
@app.get("/static/index.html")
def legacy_desktop_index():
    return RedirectResponse("/?embed=1", status_code=302)


@app.get("/static/m/index.html")
def legacy_mobile_index():
    return RedirectResponse("/", status_code=302)


if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
