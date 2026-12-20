"""匹配阶段图片本地缓存。

每个作品一个目录：data/scrape_img/<meta_id>/
  poster.jpg / fanart.jpg / seasonNN-poster.jpg / sNNeMMM-still.jpg

匹配成功后由 prefetch/异步线程下载；编辑器上传的本地图也在保存时同步过来。
刮削执行时优先复制这些文件，不再请求 TMDB。
"""
from __future__ import annotations

import json
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from . import db, paths, scrape_tmdb

DIR = paths.DATA_DIR / "scrape_img"

_LOCK = threading.RLock()
_POOL: ThreadPoolExecutor | None = None
_PENDING: set = set()
_WORKERS = 2


def item_dir(meta_id) -> "paths.Path":
    return DIR / str(int(meta_id or 0))


def rel(meta_id, name: str) -> str:
    return "scrape_img/%d/%s" % (int(meta_id or 0), name)


def season_name(no) -> str:
    return "season%02d-poster.jpg" % int(no or 0)


def episode_name(key: str) -> str:
    try:
        s, e = str(key).split(":", 1)
        return "s%02de%03d-still.jpg" % (int(s), int(e))
    except (TypeError, ValueError):
        return "ep-%s.jpg" % str(key).replace(":", "-")


def _pick(ov: dict, mode_key: str, local_key: str, url_key: str,
          fallback_path: str, size: str):
    """按 编辑来源 -> override -> TMDB 的顺序选图。

    返回 (kind, value)，kind = local / url / None。
    """
    ov = ov or {}
    mode = str(ov.get(mode_key) or "").strip().lower()
    local = str(ov.get(local_key) or "").strip()
    url = str(ov.get(url_key) or "").strip()
    if mode == "local" and local:
        return "local", local
    if mode == "url" and url:
        return "url", url
    if not mode:
        if local:
            return "local", local
        if url:
            return "url", url
    path = str(fallback_path or "").strip()
    if path:
        u = scrape_tmdb.image_url(path, size)
        if u:
            return "url", u
    return None, ""


def _save(kind: str, value: str, dest) -> None:
    if kind == "local":
        from . import scrape_override
        src = scrape_override.local_path(value)
        if not src:
            raise ValueError("本地图片不存在")
        shutil.copyfile(src, str(dest))
        return
    scrape_tmdb.download_image(value, str(dest))


def _write_images(meta_id: int, images: dict) -> None:
    c = db.get_conn()
    c.execute(
        "UPDATE scrape_meta SET images_json=?, images_updated_at=? WHERE id=?",
        (json.dumps(images, ensure_ascii=False), time.time(), int(meta_id)))
    c.commit()


def ensure(row: dict, force: bool = False) -> dict:
    """补齐该作品缺的图片；force=True 时重新下载/复制覆盖已有文件。"""
    mid = int((row or {}).get("id") or 0)
    if not mid:
        return {}
    base = item_dir(mid)
    base.mkdir(parents=True, exist_ok=True)
    meta = (row or {}).get("meta") or {}
    ov = (row or {}).get("override") or {}
    images = dict((row or {}).get("images") or {})
    images["seasons"] = dict(images.get("seasons") or {})
    images["episodes"] = dict(images.get("episodes") or {})
    images["sources"] = dict(images.get("sources") or {})
    images["errors"] = {}

    jobs = []  # (key, kind, value, dest, family)

    def add(key, family, kind, value, dest):
        if kind and value:
            jobs.append((key, kind, value, dest, family))

    k, v = _pick(ov, "poster_mode", "poster_local", "poster_url",
                 meta.get("poster_path"), "w500")
    add("poster", "main", k, v, base / "poster.jpg")
    k, v = _pick(ov, "fanart_mode", "fanart_local", "fanart_url",
                 meta.get("fanart_path") or meta.get("backdrop_path"), "w1280")
    add("fanart", "main", k, v, base / "fanart.jpg")

    season_keys = list(dict.fromkeys(
        list((row.get("seasons") or {}).keys())
        + list((ov.get("seasons") or {}).keys())))
    for no in season_keys:
        s = (row.get("seasons") or {}).get(str(no)) or {}
        ovs = (ov.get("seasons") or {}).get(str(no)) or {}
        # 季没有独立海报（TMDB 常见于 S00/新季）时用剧主海报兜底，避免季图空白
        k, v = _pick(ovs, "poster_mode", "poster_local", "poster_url",
                     (s or {}).get("poster_path") or meta.get("poster_path"),
                     "w500")
        add(str(no), "seasons", k, v, base / season_name(no))

    ep_keys = list(dict.fromkeys(
        list((row.get("episodes") or {}).keys())
        + list((ov.get("episodes") or {}).keys())))
    for key in ep_keys:
        e = (row.get("episodes") or {}).get(key) or {}
        ove = (ov.get("episodes") or {}).get(key) or {}
        k, v = _pick(ove, "still_mode", "still_local", "still_url",
                     (e or {}).get("still_path"), "w300")
        add(str(key), "episodes", k, v, base / episode_name(key))

    def work(job):
        key, kind, value, dest, family = job
        token = "%s:%s" % (kind, value)
        try:
            # 来源没变且文件在 -> 跳过；编辑上传的本地图或换了地址则覆盖
            if (kind != "local" and dest.exists() and not force
                    and images["sources"].get(key) == token):
                return key, family, True, token
            _save(kind, value, dest)
            return key, family, True, token
        except Exception as ex:  # noqa: BLE001
            return key, family, False, str(ex)[:120]

    if jobs:
        with ThreadPoolExecutor(max_workers=4) as pool:
            for key, family, ok, val in pool.map(work, jobs):
                if ok:
                    images["sources"][key] = val
                    if family == "main":
                        images[key] = "poster.jpg" if key == "poster" else "fanart.jpg"
                    elif family == "seasons":
                        images["seasons"][key] = season_name(key)
                    elif family == "episodes":
                        images["episodes"][key] = episode_name(key)
                else:
                    images["errors"]["%s:%s" % (family, key)] = val
    images["updated_at"] = time.time()
    _write_images(mid, images)
    return images


def needs_images(row: dict) -> bool:
    """是否还没做过一次图片缓存（按 images_json 的 updated_at 判断）。"""
    if not row or not int(row.get("id") or 0):
        return False
    return not float((row.get("images") or {}).get("updated_at") or 0)


def _ensure_pool():
    global _POOL
    with _LOCK:
        if _POOL is None:
            _POOL = ThreadPoolExecutor(max_workers=_WORKERS,
                                       thread_name_prefix="scrape-img")


def _run(meta_id: int, force: bool = False):
    try:
        from . import scrape_meta
        row = scrape_meta.get_by_id(meta_id)
        if row:
            ensure(row, force=force)
    except Exception:  # noqa: BLE001
        pass
    finally:
        with _LOCK:
            _PENDING.discard(meta_id)


def async_ensure(meta_id, force: bool = False) -> None:
    try:
        mid = int(meta_id or 0)
    except (TypeError, ValueError):
        return
    if not mid:
        return
    with _LOCK:
        if mid in _PENDING:
            return
        _PENDING.add(mid)
        _ensure_pool()
        _POOL.submit(_run, mid, force)


def delete(meta_id) -> None:
    shutil.rmtree(item_dir(meta_id), ignore_errors=True)


def cleanup_override_files(override: dict) -> None:
    """删除编辑器上传后留在 scrape_override 里的原图，避免缓存越滚越大。"""
    from . import scrape_override
    names = []
    ov = override or {}
    if ov.get("poster_local"):
        names.append(ov["poster_local"])
    if ov.get("fanart_local"):
        names.append(ov["fanart_local"])
    for s in (ov.get("seasons") or {}).values():
        if (s or {}).get("poster_local"):
            names.append(s["poster_local"])
    for e in (ov.get("episodes") or {}).values():
        if (e or {}).get("still_local"):
            names.append(e["still_local"])
    for name in names:
        base = str(name or "").strip()
        if not base or "/" in base or "\\" in base:
            continue
        try:
            (scrape_override.CACHE_DIR / base).unlink()
        except OSError:
            pass
