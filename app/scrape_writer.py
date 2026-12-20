"""刮削中心：把 NFO / 图片写到本地目录。

覆盖策略：默认每次生成都用最新数据覆盖同名元数据文件。
只写 .nfo 和图片，绝不改动视频文件。
"""
from __future__ import annotations

import os
import re
import shutil
import uuid

from . import (media_probe, scrape_nfo, scrape_nfo_cache, scrape_override,
               scrape_progress, scrape_tmdb)
from .scrape_scan import is_video


def _atomic_write(path: str, data: bytes) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp-" + uuid.uuid4().hex[:8]
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, path)


def _write_text(path: str, text: str) -> None:
    _atomic_write(path, text.encode("utf-8"))


def _inside(path: str, root: str) -> bool:
    try:
        p = os.path.realpath(path)
        r = os.path.realpath(root)
        return p == r or p.startswith(r + os.sep)
    except OSError:
        return False


_HOOKS = {"start": None, "file": None}


def _remove_stale(old: str, new: str, require_new: bool = True) -> bool:
    """删掉旧名对应的刮削文件；不碰视频、不删非刮削文件。

    require_new=True 时只在新文件已生成后删（季级/作品级用），
    集级旧名文件在视频已改名后就是孤儿，直接删。
    """
    if not old or not new:
        return False
    try:
        if os.path.abspath(old) == os.path.abspath(new):
            return False
        if os.path.isfile(old) and (not require_new or os.path.isfile(new)):
            os.remove(old)
            return True
    except OSError:
        pass
    return False


def _cleanup_episode_meta(old_video: str, new_video: str) -> int:
    """旧视频名 → 新视频名后，删掉旧的集 NFO/缩略图（新文件已生成才删）。"""
    od, nd = os.path.dirname(old_video), os.path.dirname(new_video)
    old_stem = os.path.splitext(os.path.basename(old_video))[0]
    new_stem = os.path.splitext(os.path.basename(new_video))[0]
    n = 0
    for suf in (".nfo", "-thumb.jpg", "-thumb.png", "-poster.jpg",
                "-fanart.jpg"):
        if _remove_stale(os.path.join(od, old_stem + suf),
                         os.path.join(nd, new_stem + suf),
                         require_new=False):
            n += 1
    return n


def _cleanup_old_season_files(old_dir: str, new_dir: str) -> int:
    """旧季目录里残留的 seasonNN.nfo / seasonNN-poster.jpg，新目录有同名才删。"""
    if not old_dir or not new_dir or \
            os.path.abspath(old_dir) == os.path.abspath(new_dir):
        return 0
    try:
        names = os.listdir(old_dir)
    except OSError:
        return 0
    n = 0
    for name in names:
        if not re.fullmatch(r"season\d+(?:-poster)?\.(?:nfo|jpg)", name):
            continue
        if _remove_stale(os.path.join(old_dir, name),
                         os.path.join(new_dir, name)):
            n += 1
    return n


def _cleanup_old_root_files(old_root: str, new_root: str) -> int:
    """作品根整理到子目录后，删旧根残留的 tvshow/poster/fanart。"""
    if not old_root or not new_root or \
            os.path.abspath(old_root) == os.path.abspath(new_root):
        return 0
    n = 0
    for name in ("tvshow.nfo", "poster.jpg", "fanart.jpg"):
        if _remove_stale(os.path.join(old_root, name),
                         os.path.join(new_root, name)):
            n += 1
    return n


def set_hooks(on_start=None, on_file=None):
    """进度回调：生成每个文件前/后各调一次（供运行页进度条用）。"""
    _HOOKS["start"] = on_start
    _HOOKS["file"] = on_file


def _hook_start(kind, meta, name):
    cb = _HOOKS.get("start")
    if cb:
        try:
            cb(kind, meta or {}, name)
        except Exception:
            pass


def _hook_file(kind, meta, name, ok, err=""):
    cb = _HOOKS.get("file")
    if cb:
        try:
            cb(kind, meta or {}, name, ok, err)
        except Exception:
            pass


def _stats() -> dict:
    return {"ok": [], "failed": [], "skipped": [], "seasons": []}


def _record(stats, action, path, err=None, meta=None):
    item = {"action": action, "path": path}
    if meta:
        item.update(meta)
    if err:
        item["error"] = str(err)
        stats["failed"].append(item)
    else:
        stats["ok"].append(item)


def _skip_done(done, kind, meta):
    """本次任务里已成功生成过的文件，续跑时跳过。"""
    if not done or not meta:
        return False
    key = (kind, int(meta.get("season", 0)), int(meta.get("episode", 0)))
    return key in done


def _save_text(stats, path, text, overwrite, root, kind="nfo", meta=None, done=None):
    name = os.path.basename(path)
    if _skip_done(done, kind, meta):
        _hook_file(kind, meta, name, True, "已生成")
        stats["skipped"].append({"action": kind, "path": path,
                                 "reason": "已生成"})
        return
    if scrape_progress.should_stop():
        raise scrape_progress.ScrapePaused()
    _hook_start(kind, meta, name)
    ok, err = False, "路径越界"
    try:
        if not _inside(path, root):
            _record(stats, kind, path, "路径越界", meta)
            return
        if not overwrite and os.path.exists(path):
            ok, err = True, "已存在"
            stats["skipped"].append({"action": kind, "path": path})
            return
        _write_text(path, text)
        _record(stats, kind, path, None, meta)
        ok, err = True, ""
    except Exception as e:
        _record(stats, kind, path, e, meta)
        err = str(e)
    finally:
        _hook_file(kind, meta, name, ok, err)


def _save_image(stats, url, path, overwrite, root, action="image",
                meta=None, done=None):
    name = os.path.basename(path)
    if _skip_done(done, action, meta):
        _hook_file(action, meta, name, True, "已生成")
        stats["skipped"].append({"action": action, "path": path,
                                 "reason": "已生成"})
        return
    if not url:
        _hook_file(action, meta, name, True, "无图片")
        stats["skipped"].append({"action": action, "path": path, "reason": "无图片"})
        return
    if scrape_progress.should_stop():
        raise scrape_progress.ScrapePaused()
    _hook_start(action, meta, name)
    ok, err = False, "路径越界"
    try:
        if not _inside(path, root):
            _record(stats, action, path, "路径越界", meta)
            return
        if not overwrite and os.path.exists(path):
            ok, err = True, "已存在"
            stats["skipped"].append({"action": action, "path": path})
            return
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        scrape_tmdb.download_image(url, path)
        _record(stats, action, path, None, meta)
        ok, err = True, ""
    except Exception as e:
        _record(stats, action, path, e, meta)
        err = str(e)
    finally:
        _hook_file(action, meta, name, ok, err)


def _save_local_image(stats, src_name, path, overwrite, root, action="image",
                      meta=None, done=None):
    name = os.path.basename(path)
    if _skip_done(done, action, meta):
        _hook_file(action, meta, name, True, "已生成")
        stats["skipped"].append({"action": action, "path": path,
                                 "reason": "已生成"})
        return
    src = scrape_override.local_path(src_name)
    if not src:
        _hook_file(action, meta, name, False, "本地海报不存在")
        stats["failed"].append({"action": action, "path": path,
                                "error": "本地海报不存在"})
        return
    if scrape_progress.should_stop():
        raise scrape_progress.ScrapePaused()
    _hook_start(action, meta, name)
    ok, err = False, "路径越界"
    try:
        if not _inside(path, root):
            _record(stats, action, path, "路径越界", meta)
            return
        if not overwrite and os.path.exists(path):
            ok, err = True, "已存在"
            stats["skipped"].append({"action": action, "path": path})
            return
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        shutil.copyfile(src, path)
        _record(stats, action, path, None, meta)
        ok, err = True, ""
    except Exception as e:
        _record(stats, action, path, e, meta)
        err = str(e)
    finally:
        _hook_file(action, meta, name, ok, err)


def _save_image_source(stats, mode, val, path, overwrite, root,
                       action="image", meta=None, done=None, size="w500"):
    if mode == "local":
        if scrape_override.local_path(val):
            return _save_local_image(stats, val, path, overwrite, root,
                                     action, meta, done)
        # 本地缓存文件被清掉：回退到 URL / TMDB，避免整批报「本地海报不存在」
        meta = meta or {}
        kind = ("still" if action == "thumb"
                else ("fanart" if action == "fanart" else "poster"))
        url = str(meta.get(kind + "_url") or "").strip()
        if url:
            return _save_image(stats, scrape_override.safe_image_url(url),
                               path, overwrite, root, action, meta, done)
        p = str(meta.get(kind + "_path") or "").strip()
        if not p:
            _hook_file(action, meta, os.path.basename(path), False,
                       "本地缓存和 TMDB 图都为空")
            stats["skipped"].append({"action": action, "path": path,
                                     "reason": "本地缓存和 TMDB 图都为空"})
            return
        return _save_image(stats, scrape_tmdb.image_url(p, size), path,
                           overwrite, root, action, meta, done)
    if mode == "url":
        return _save_image(stats, scrape_override.safe_image_url(val), path,
                           overwrite, root, action, meta, done)
    return _save_image(stats, scrape_tmdb.image_url(val, size), path,
                       overwrite, root, action, meta, done)


def _sibling_video_count(base: str) -> int:
    try:
        return sum(1 for f in os.listdir(base)
                   if is_video(f) and os.path.isfile(os.path.join(base, f)))
    except OSError:
        return 0


def write_movie(item: dict, meta: dict, overwrite: bool = True,
                done: set | None = None,
                stale: dict | None = None) -> dict:
    stats = _stats()
    video = item.get("path") or ""
    root = os.path.dirname(video)
    stem = os.path.splitext(os.path.basename(video))[0]
    multi = _sibling_video_count(root) > 1
    poster = (stem + "-poster.jpg") if multi else "poster.jpg"
    fanart = (stem + "-fanart.jpg") if multi else "fanart.jpg"

    m = {"season": -1, "episode": 0}
    nfo_path = os.path.join(root, stem + ".nfo")
    cache = scrape_nfo_cache.from_item(item, meta)
    nfo_text = ""
    if cache:
        nfo_text = cache.main_text()
    if nfo_text:
        nfo_text = scrape_nfo_cache.retarget(nfo_text, poster, fanart)
        nfo_text = scrape_nfo_cache.with_fileinfo(
            nfo_text, media_probe.nfo_fileinfo(video))
    else:
        nfo_text = scrape_nfo.build_movie_nfo(
            meta, poster, fanart,
            fileinfo=media_probe.nfo_fileinfo(video),
            original_filename=os.path.basename(video))
    _save_text(stats, nfo_path, nfo_text, overwrite, root, "movie-nfo", m, done)
    mode, val = scrape_override.image_source(meta, "poster")
    _save_image_source(stats, mode, val, os.path.join(root, poster),
                       overwrite, root, "poster", m, done, "w500")
    mode, val = scrape_override.image_source(meta, "fanart")
    _save_image_source(stats, mode, val, os.path.join(root, fanart),
                       overwrite, root, "fanart", m, done, "w1280")
    old_video = ((stale or {}).get("eps") or {}).get(video)
    if old_video:
        _cleanup_episode_meta(old_video, video)
    if stale and stale.get("old_root"):
        _cleanup_old_root_files(stale.get("old_root") or "", root)
    return stats


def _season_dir(episodes: list, show_root: str) -> str:
    dirs = {os.path.dirname(e.get("path") or "") for e in episodes}
    dirs.discard("")
    if len(dirs) == 1:
        return next(iter(dirs))
    return show_root


def write_tv(item: dict, meta: dict, overwrite: bool = True,
             include_thumb: bool = False, done: set | None = None,
             stale: dict | None = None) -> dict:
    stats = _stats()
    root = item.get("path") or ""
    sm = {"season": -1, "episode": 0}
    tvshow_nfo = os.path.join(root, "tvshow.nfo")
    cache = scrape_nfo_cache.from_item(item, meta)
    tv_text = (cache.main_text() if cache else "") or \
        scrape_nfo.build_tvshow_nfo(meta)
    _save_text(stats, tvshow_nfo, tv_text,
               overwrite, root, "tvshow-nfo", sm, done)
    mode, val = scrape_override.image_source(meta, "poster")
    _save_image_source(stats, mode, val, os.path.join(root, "poster.jpg"),
                       overwrite, root, "poster", sm, done, "w500")
    mode, val = scrape_override.image_source(meta, "fanart")
    _save_image_source(stats, mode, val, os.path.join(root, "fanart.jpg"),
                       overwrite, root, "fanart", sm, done, "w1280")

    tmdb_id = int(meta.get("tmdb_id") or 0)
    season_snap = meta.get("seasons_meta") or {}
    episode_snap = meta.get("episodes_meta") or {}
    # S00 逐集绑定的 TMDB 电影来源（本地季号:集号）
    episode_sources = (meta.get("episode_sources") or {}
                       if int(meta.get("season_split") or 0) else {})
    season_meta_map = {int(s.get("season") or 0): s
                       for s in (meta.get("seasons") or [])}
    # 篇章类作品（如「天路篇」）按季名对应到 TMDB 的实际季号
    smap = scrape_tmdb.season_map_for(
        item.get("name") or "", meta,
        [int(s.get("season") or 0) for s in (item.get("seasons") or [])])
    del_seasons = scrape_override.deleted_seasons(item.get("override"))
    for season in item.get("seasons") or []:
        no = int(season.get("season") or 0)
        if no in del_seasons:
            continue
        src = scrape_tmdb.season_source(meta, no)
        sno = int(src.get("tmdb_season") or 1) if src else int(smap.get(no, no))
        file_no = no if src else sno
        eps = season.get("episodes") or []
        if not eps:
            continue
        sdir = _season_dir(eps, root)
        use_cache = not src
        ep_source = {}
        if src:
            # 分季来源：优先用保存匹配时抓好的快照，缺集列表再按源 id 拉
            sm = {
                "season": file_no,
                "title": src.get("season_title") or "",
                "plot": src.get("plot") or src.get("show_plot") or "",
                "poster_path": src.get("poster_path") or "",
                "air_date": src.get("air_date") or "",
                "year": str(src.get("year") or ""),
                "episodes": [],
            }
            ep_source = dict(src.get("episodes") or {})
            if not ep_source:
                msg = "分季集数据未入库（请回第三步重新采用该季）"
                stats["failed"].append({"action": "season-meta",
                                        "path": sdir, "season": file_no,
                                        "error": msg})
                stats["seasons"].append({"season": file_no, "ok": False,
                                         "error": msg})
                continue
        else:
            sm = season_snap.get(str(sno)) or season_snap.get(str(no)) or None
            if not sm:
                # 严格只读表：缺季元数据不再现场请求 TMDB
                msg = "缺少季元数据（请回第三步重新采用）"
                stats["failed"].append({"action": "season-meta", "path": sdir,
                                        "season": sno, "error": msg})
                stats["seasons"].append({"season": sno, "ok": False,
                                         "error": msg})
                continue
            # 集数据只从匹配阶段写入的表快照取；缺集在下面按集跳过并报错
        stats["seasons"].append({"season": file_no, "ok": True})
        ov_s = scrape_override.season_override(item.get("override"), no)
        cache_poster = (sm or {}).get("poster_local") or ""
        sm = scrape_override.apply_season(sm or {}, ov_s)
        if not sm.get("poster_local") and cache_poster:
            sm["poster_local"] = cache_poster
        if not sm.get("poster_path"):
            sm["poster_path"] = (season_meta_map.get(sno)
                                 or season_meta_map.get(no) or {}).get("poster_path") or ""
        air_date = str(sm.get("air_date") or "").strip()
        if not air_date:
            # 旧季快照没有 air_date：用该季第一集的播出日期兜底（只用于写年份）
            if src:
                airs = [str((e or {}).get("aired") or "")
                        for e in ep_source.values()]
            else:
                airs = [str((e or {}).get("aired") or "")
                        for k, e in episode_snap.items()
                        if str(k).startswith(str(sno) + ":")]
            airs = sorted(a for a in airs if a)
            if airs:
                air_date = airs[0]
        # 分季 NFO 的年份取这一季自己的首播年份，避免所有季都写第一季的年份
        if len(air_date) >= 4 and air_date[:4].isdigit():
            sm["year"] = air_date[:4]
        sk = {"season": file_no, "episode": 0}
        season_text = ""
        if use_cache and cache:
            season_text = cache.season_text(sno)
        season_text = season_text or scrape_nfo.build_season_nfo(file_no, sm)
        if file_no == 0:
            season_text = scrape_nfo.force_special_season_name(season_text)
        season_text = scrape_nfo.ensure_flyniu_season_fields(season_text, file_no)
        season_text = scrape_nfo.ensure_season_air_fields(
            season_text, air_date, (sm or {}).get("year") or "")
        _save_text(stats, os.path.join(sdir, "season%02d.nfo" % file_no),
                   season_text, overwrite, root,
                   "season-nfo", sk, done)
        mode, val = scrape_override.image_source(sm, "poster")
        _save_image_source(stats, mode, val,
                           os.path.join(sdir, "season%02d-poster.jpg" % file_no),
                           overwrite, root, "season-poster", sk, done, "w500")

        ep_meta_map = {int(e.get("episode") or 0): e
                       for e in (sm or {}).get("episodes") or []}
        if src:
            for ep_str, e in ep_source.items():
                try:
                    ep_meta_map[int(ep_str)] = e
                except (TypeError, ValueError):
                    continue
        else:
            for key, e in episode_snap.items():
                try:
                    s_no, ep_no = key.split(":", 1)
                    s_no, ep_no = int(s_no), int(ep_no)
                except (TypeError, ValueError):
                    continue
                if s_no == sno:
                    ep_meta_map[ep_no] = e
        for ep in eps:
            ep_no = int(ep.get("episode") or 0)
            video = ep.get("path") or ""
            # 视频已被移走/改名时不能在旧目录里重新建 NFO（会留下“幽灵”元数据）
            if video and not os.path.isfile(video):
                stats["failed"].append({
                    "action": "episode-nfo", "path": video, "season": file_no,
                    "episode": ep_no, "error": "视频文件不存在"})
                continue
            edir = os.path.dirname(video)
            stem = os.path.splitext(os.path.basename(video))[0]
            ek = {"season": file_no, "episode": ep_no}
            esrc = episode_sources.get("%d:%d" % (no, ep_no)) or ""
            ep_snap = esrc or ep_meta_map.get(ep_no) or {}
            em = scrape_override.apply_episode(
                ep_snap,
                scrape_override.episode_override(item.get("override"), no, ep_no))
            if not esrc:
                # 逐集电影来源用 TMDB 横版 backdrop，不被旧的集图缓存覆盖
                if not em.get("still_local") and ep_snap.get("still_local"):
                    em["still_local"] = ep_snap["still_local"]
                if not em.get("still_local"):
                    _sl = meta.get("_still_local") or {}
                    em["still_local"] = (_sl.get("%d:%d" % (sno, ep_no))
                                         or _sl.get("%d:%d" % (no, ep_no)) or "")
            ep_text = ""
            # 逐集电影来源优先，不再读旧 NFO 缓存，确保重新绑定后元信息会更新
            if use_cache and cache and not esrc:
                ep_text = cache.episode_text(sno, ep_no)
            ep_text = ep_text or scrape_nfo.build_episode_nfo(
                meta, ep, em, season_override=file_no,
                fileinfo=media_probe.nfo_fileinfo(video))
            if use_cache and cache and ep_text and not esrc:
                ep_text = scrape_nfo_cache.with_fileinfo(
                    ep_text, media_probe.nfo_fileinfo(video))
            _save_text(stats, os.path.join(edir, stem + ".nfo"),
                       ep_text, overwrite, root, "episode-nfo", ek, done)
            if include_thumb:
                mode, val = scrape_override.image_source(em, "still")
                # 电影来源没有横版剧照，用 backdrop 作集缩略图
                size = "w780" if esrc else "w300"
                _save_image_source(stats, mode, val,
                                   os.path.join(edir, stem + "-thumb.jpg"),
                                   overwrite, root, "thumb", ek, done, size)
            # 旧视频名对应的 NFO/缩略图（新文件已生成）删掉，避免孤儿数据
            old_video = ((stale or {}).get("eps") or {}).get(video)
            if old_video:
                _cleanup_episode_meta(old_video, video)
        # 旧季目录残留的季 NFO/海报：新季文件已写过，旧目录同名文件可清
        old_dirs = set()
        for ep in eps:
            ov = ((stale or {}).get("eps") or {}).get(ep.get("path") or "")
            od = os.path.dirname(ov or "")
            if od and os.path.abspath(od) != os.path.abspath(sdir):
                old_dirs.add(od)
        for od in old_dirs:
            _cleanup_old_season_files(od, sdir)
    # 作品根整理到子目录后，旧根的 tvshow/poster/fanart（新根已有）删掉
    if stale and stale.get("old_root"):
        _cleanup_old_root_files(stale.get("old_root") or "",
                                stale.get("new_root") or root)
    return stats
