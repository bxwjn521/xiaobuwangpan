"""刮削中心：网盘目录扫描 + NFO/图片回写。"""
from __future__ import annotations

import os
import re
import shutil
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed

from . import (paths, scrape_nfo, scrape_nfo_cache, scrape_override,
               scrape_progress, scrape_tmdb)
from .media_parser import detect_language
from .scrape_scan import (
    _EXTRA_DIRS, _IP_SKIP_SUBS, _SKIP_DIRS, _aired_from_name, _category_kind,
    _is_generic_work_dir, _is_language_dir, _is_sample, _mixed_container_kind,
    _movie_title, _natural_key, _season_from_dir, _clean_title,
    clean_movie_title, is_video, parse_media_name,
)

WALK_WORKERS = 4
MAX_FILES = 50000
MAX_DIRS = 20000
MAX_DEPTH = 10


def _join(root_path: str, rel: str) -> str:
    base = str(root_path or "").strip()
    rel = str(rel or "").strip("/")
    if not base or base == "/":
        return "/" + rel
    return base.rstrip("/") + ("/" + rel if rel else "")


def walk_cloud(adapter, root_id="0", on_progress=None, errors=None):
    """并发 BFS 枚举目录；返回 (files, dirs)。

    files: [{path, name, size, id, parent_id}]
    dirs:  {相对路径: 目录 id}
    """
    files = []
    dirs = {"": str(root_id or "0")}
    queue = [(str(root_id or "0"), "", 0)]
    dir_count = 0
    with ThreadPoolExecutor(max_workers=WALK_WORKERS) as pool:
        while queue:
            if len(files) >= MAX_FILES or dir_count >= MAX_DIRS:
                break
            batch = queue[:WALK_WORKERS]
            queue = queue[WALK_WORKERS:]
            futs = {pool.submit(adapter.list_dir, fid): (fid, prefix, depth)
                    for fid, prefix, depth in batch}
            for fut in as_completed(futs):
                fid, prefix, depth = futs[fut]
                try:
                    rows = fut.result() or []
                except Exception as e:
                    rows = []
                    if errors is not None:
                        errors.append("%s: %s" % (prefix or "/", e))
                dir_count += 1
                for x in rows:
                    name = str(x.get("name") or "").strip()
                    if not name or name.startswith(".") or name in _SKIP_DIRS:
                        continue
                    rel = (prefix + "/" + name) if prefix else name
                    if x.get("is_dir"):
                        if depth + 1 > MAX_DEPTH:
                            continue
                        dirs[rel] = str(x.get("id") or "")
                        queue.append((x.get("id"), rel, depth + 1))
                    else:
                        if len(files) >= MAX_FILES:
                            break
                        if not is_video(name) or _is_sample(name):
                            continue
                        files.append({
                            "path": rel,
                            "name": name,
                            "size": int(x.get("size") or 0),
                            "id": str(x.get("id") or ""),
                            "parent_id": str(fid),
                        })
            if on_progress:
                on_progress(dir_count, len(files))
    files.sort(key=lambda f: _natural_key(f["path"]))
    return files, dirs


def _looks_tv_cloud(files) -> bool:
    hits = 0
    for f in files:
        parts = f["path"].split("/")[:-1]
        if any(_season_from_dir(p) is not None for p in parts):
            return True
        if re.search(r"(?i)(?:^|[.\s\[_-])S\d{1,2}E\d{1,2}", f["name"]) \
                or re.search(r"第\s*\d+\s*[集话期]", f["name"]):
            return True
        info = parse_media_name(f["name"], kind="episode")
        if info.episode is not None:
            hits += 1
    return hits >= 2


def _variety_year_seasons_cloud(show_files, show_rel):
    years = set()
    for f in show_files:
        rel = f["path"][len(show_rel) + 1:] if show_rel else f["path"]
        for part in rel.split("/")[:-1]:
            if re.fullmatch(r"(?:19|20)\d{2}", part):
                years.add(int(part))
    return {year: i + 1 for i, year in enumerate(sorted(years))}


def _rel_in_show(f, show_rel):
    return f["path"][len(show_rel) + 1:] if show_rel else f["path"]


def _is_tv_container_cloud(show_rel, show_files):
    """网盘大 IP 容器：父目录无直接视频、下面多个子目录各是一部剧。"""
    if not show_files:
        return False
    subs = set()
    for f in show_files:
        parts = _rel_in_show(f, show_rel).split("/")
        if len(parts) < 2:
            return False
        subs.add(parts[0])
    if len(subs) < 2:
        return False
    for e in subs:
        if _season_from_dir(e) is not None:
            return False
        if re.fullmatch(r"(?:19|20)\d{2}", e):
            return False
        if e.strip().lower() in _IP_SKIP_SUBS:
            return False
    return True


def _is_chapter_container_cloud(show_rel, show_files):
    """网盘：一级子目录都是「XX篇」→ 篇章，各自是独立作品。"""
    if not show_files:
        return False
    subs = set()
    for f in show_files:
        parts = _rel_in_show(f, show_rel).split("/")
        if len(parts) < 2:
            return False
        subs.add(parts[0])
    if not subs:
        return False
    for e in subs:
        if _season_from_dir(e) is not None:
            return False
        if re.fullmatch(r"(?:19|20)\d{2}", e):
            return False
        if not e.strip().endswith("篇"):
            return False
    return True


def _language_children_cloud(show_rel, show_files, parent_name=None):
    """网盘：作品目录下的多个语种目录 → 拆成独立作品。"""
    if not show_files:
        return []
    rels = [_rel_in_show(f, show_rel) for f in show_files]
    if any("/" not in r for r in rels):
        return []
    subs = sorted({r.split("/")[0] for r in rels}, key=_natural_key)
    if len(subs) < 2:
        return []
    if not all(_is_language_dir(s) for s in subs):
        return []
    name = parent_name if parent_name is not None else _path_name(show_rel)
    if _is_generic_work_dir(name):
        return []
    for s in subs:
        fs = [f for f in show_files
              if _rel_in_show(f, show_rel).split("/")[0] == s]
        if len(fs) == 1:
            continue
        if not _looks_tv_cloud(fs):
            return []
    return subs


def _build_language_works_cloud(show_rel, langs, show_files, root_path, dirs,
                                root_id, category, name):
    out = []
    for lang in langs:
        sub_rel = (show_rel + "/" + lang) if show_rel else lang
        fs = [f for f in show_files
              if _rel_in_show(f, show_rel).split("/")[0] == lang]
        for it in _works_cloud(sub_rel, fs, root_path, dirs, root_id, category,
                               name):
            it["name"] = name
            it["variant"] = sub_rel
            if it.get("kind") == "tv":
                it["group"] = name
            out.append(it)
    return out


def _apply_movie_language_variants_cloud(items, files, root_path):
    """网盘电影：作品/国语、/英语 下的电影改用作品名，并记录语种路径。"""
    variants = {}
    for f in files:
        parts = f["path"].split("/")
        if len(parts) < 3:
            continue
        lang = parts[-2]
        if not _is_language_dir(lang):
            continue
        work = "/".join(parts[:-2])
        variants.setdefault(work, {}).setdefault(lang, []).append(parts[-1])
    for it, f in zip(items, files):
        parts = f["path"].split("/")
        if len(parts) < 3:
            continue
        work = "/".join(parts[:-2])
        peers = variants.get(work) or {}
        if len(peers) < 2:
            continue
        name = _path_name(work) if work else _path_name(root_path)
        if _is_generic_work_dir(name):
            continue
        if any(len(v) != 1 for v in peers.values()):
            continue
        title, wyear = _clean_title(name, "movie")
        if title:
            it["name"] = title
        if wyear and not it.get("year"):
            it["year"] = wyear
        it["variant"] = "/".join(parts[:-1])


def _series_subs_cloud(show_rel, show_files):
    """网盘：作品目录下的「非季目录」子文件夹 → 当作另一部作品（子系列/衍生剧）。"""
    subs = {}
    for f in show_files:
        parts = _rel_in_show(f, show_rel).split("/")
        if len(parts) < 2:
            return []
        subs[parts[0]] = 1
    out = []
    for e in subs:
        if _season_from_dir(e) is not None:
            continue
        if re.fullmatch(r"(?:19|20)\d{2}", e):
            continue
        if e.strip().lower() in _EXTRA_DIRS:
            continue
        out.append(e)
    return out


def _works_cloud(show_rel, show_files, root_path, dirs, root_id, category,
                 group=""):
    """一个目录可能是单部作品、大 IP 容器或若干篇章（拆成独立作品）。"""
    langs = _language_children_cloud(show_rel, show_files)
    if langs:
        title, _y = _clean_title(_path_name(show_rel), "episode")
        return _build_language_works_cloud(
            show_rel, langs, show_files, root_path, dirs, root_id, category,
            title or _path_name(show_rel))
    if show_files and (_is_chapter_container_cloud(show_rel, show_files)
                       or _is_tv_container_cloud(show_rel, show_files)):
        subs = {}
        for f in show_files:
            sub = _rel_in_show(f, show_rel).split("/")[0]
            subs.setdefault(sub, []).append(f)
        out = []
        for sub in sorted(subs, key=_natural_key):
            sub_rel = (show_rel + "/" + sub) if show_rel else sub
            out.extend(_works_cloud(sub_rel, subs[sub], root_path, dirs,
                                    root_id, category,
                                    group or _path_name(show_rel)))
        if out:
            return out
    series = _series_subs_cloud(show_rel, show_files)
    if series:
        subs = {}
        for f in show_files:
            subs.setdefault(_rel_in_show(f, show_rel).split("/")[0], []).append(f)
        out = []
        for sub in sorted(series, key=_natural_key):
            sub_rel = (show_rel + "/" + sub) if show_rel else sub
            out.extend(_works_cloud(sub_rel, subs[sub], root_path, dirs,
                                    root_id, category,
                                    group or _path_name(show_rel)))
        keep = [f for f in show_files
                if _rel_in_show(f, show_rel).split("/")[0] not in series]
        if keep:
            it = _build_tv_cloud(show_rel, keep, root_path, dirs, root_id,
                                 category)
            # 父作品和拆出来的子系列同属一个「大 IP」分组
            it["group"] = group or _path_name(show_rel)
            out.insert(0, it)
        if out:
            return out
    it = _build_tv_cloud(show_rel, show_files, root_path, dirs, root_id,
                         category)
    if group:
        it["group"] = group
    return [it]


def _expand_container_cloud(show_rel, show_files, root_path, dirs, root_id,
                            category):
    subs = {}
    for f in show_files:
        sub = _rel_in_show(f, show_rel).split("/")[0]
        subs.setdefault(sub, []).append(f)
    out = []
    for sub in sorted(subs, key=_natural_key):
        sub_rel = (show_rel + "/" + sub) if show_rel else sub
        sub_item = _build_tv_cloud(sub_rel, subs[sub], root_path, dirs,
                                   root_id, category)
        sub_item["group"] = _path_name(show_rel)
        out.append(sub_item)
    return out


def _build_tv_cloud(show_rel, show_files, root_path, dirs, root_id,
                    category="tv"):
    # 用户选的目录本身就是一部剧时 show_rel 为空，用所选目录名作为剧名
    name_src = show_rel.split("/")[-1] if show_rel else _path_name(root_path)
    show_name, show_year = _clean_title(name_src or "未命名", "episode")
    show_dir_id = dirs.get(show_rel) or str(root_id or "0")
    year_map = _variety_year_seasons_cloud(show_files, show_rel) \
        if category == "variety" else {}
    seasons: dict[int, list] = {}
    for f in show_files:
        rel_in_show = f["path"][len(show_rel) + 1:] if show_rel else f["path"]
        parts = rel_in_show.split("/")[:-1]
        season = None
        for part in reversed(parts):
            if category == "variety" and part.isdigit() and len(part) == 4 \
                    and int(part) in year_map:
                season = year_map[int(part)]
                break
            s = _season_from_dir(part)
            if s is not None:
                season = s
                break
        info = parse_media_name(f["name"],
                                kind=("variety" if category == "variety"
                                      else "episode"),
                                parents=parts + [show_rel.split("/")[-1]])
        if season is None:
            season = int(info.season) if info.season is not None else 1
        ep = {
            "path": _join(root_path, f["path"]),
            "file_id": f["id"],
            "parent_id": f["parent_id"],
            "name": f["name"],
            "size": f["size"],
            "season": season,
            "episode": int(info.episode) if info.episode is not None else None,
            "episode_end": int(info.episode_end) if info.episode_end else None,
            "title": info.title or "",
            "quality": info.quality or "",
            "codec": info.codec or "",
            "dir_rel": "/".join([p for p in [show_rel] + parts if p]),
        }
        if category == "variety":
            aired = _aired_from_name(f["name"])
            if aired:
                ep["aired"] = aired
        seasons.setdefault(season, []).append(ep)
    # 每个季按文件顺序从 1 重新编号，与本地扫描/整理规则保持一致。
    _explicit_ep = re.compile(r"(?i)S\d{1,2}E\d{1,2}")
    for season, eps in seasons.items():
        if category == "variety" and all(e.get("aired") for e in eps) \
                and not any(_explicit_ep.search(e["name"]) for e in eps):
            eps.sort(key=lambda e: (0, e.get("aired") or "",
                                    _natural_key(e["name"]))
                     if e.get("aired")
                     else (1, "", _natural_key(e["name"])))
        else:
            eps.sort(key=lambda e: _natural_key(e["name"]))
        for i, ep in enumerate(eps, 1):
            ep["episode"] = i
    season_list = []
    for season in sorted(seasons):
        eps = sorted(seasons[season], key=lambda e: e["episode"])
        dir_rel = eps[0].get("dir_rel") or show_rel
        season_list.append({
            "season": season,
            "path": _join(root_path, dir_rel),
            "dir_id": dirs.get(dir_rel) or show_dir_id,
            "episodes": eps,
        })
    total = sum(len(s["episodes"]) for s in season_list)
    return {
        "kind": "tv",
        "path": _join(root_path, show_rel),
        "file_id": show_dir_id,
        "name": show_name,
        "year": show_year,
        "season_count": len(season_list),
        "episode_count": total,
        "seasons": season_list,
    }


def _movie_item_cloud(f, root_path):
    parent_name = f["path"].split("/")[-2] if "/" in f["path"] else ""
    title, year = _movie_title(f["name"], parent_name)
    if not title:
        title = os.path.splitext(f["name"])[0]
    info = parse_media_name(f["name"], kind="movie", parents=[parent_name])
    return {
        "kind": "movie",
        "path": _join(root_path, f["path"]),
        "file_id": f["id"],
        "parent_id": f["parent_id"],
        "name": title,
        "year": year or (str(info.year) if info.year else ""),
        "season_count": 0,
        "episode_count": 1,
        "seasons": [{"season": 0, "episodes": [{
            "path": _join(root_path, f["path"]),
            "file_id": f["id"],
            "parent_id": f["parent_id"],
            "name": f["name"],
            "size": f["size"],
            "season": 0,
            "episode": 0,
            "episode_end": None,
            "title": title,
            "quality": info.quality or "",
            "codec": info.codec or "",
        }]}],
    }


def _path_in_prefix(f, rel_prefix):
    p = f.get("path") or ""
    if not rel_prefix:
        return True
    return p == rel_prefix or p.startswith(rel_prefix + "/")


def _flat_language_variants_cloud(files):
    """同目录同片名不同语种的平铺视频 → {文件路径: 语种}。"""
    groups = {}
    for f in files:
        parent = f["path"].rsplit("/", 1)[0] if "/" in f["path"] else ""
        stem = os.path.splitext(f["name"])[0]
        groups.setdefault(parent, []).append((f, stem))
    out = {}
    for _parent, rows in groups.items():
        if len(rows) < 2:
            continue
        bases = {}
        for f, stem in rows:
            lang = detect_language(stem)
            base_stem = re.sub(re.escape(lang), " ", stem, count=1, flags=re.I) \
                if lang else stem
            base = re.sub(r"\s+", "", clean_movie_title(base_stem)).lower()
            if not base:
                bases = {}
                break
            bases.setdefault(base, []).append((f, lang))
        if len(bases) != 1:
            continue
        vals = next(iter(bases.values()))
        langs = [x[1] for x in vals if x[1]]
        if len(langs) >= 1:
            for f, lang in vals:
                if lang:
                    out[f["path"]] = lang
    return out


def _movie_items_cloud(files, root_path):
    items = [_movie_item_cloud(f, root_path) for f in files]
    _apply_movie_language_variants_cloud(items, files, root_path)
    flats = _flat_language_variants_cloud(files)
    for it, f in zip(items, files):
        lang = flats.get(f["path"])
        if lang:
            it["variant"] = lang
    return items


def _mixed_works_cloud(files, dirs, root_id, root_path, rel_prefix):
    """作品级：逐项判断电影/剧集，电影多语种按多版本。"""
    if not files:
        return []
    rels = [_rel_in_show(f, rel_prefix) for f in files]
    direct = [f for f, r in zip(files, rels) if "/" not in r]
    firsts = {r.split("/")[0] for r in rels if "/" in r}

    # 单剧目录：一级子目录全是季目录
    if firsts and not direct and all(_season_from_dir(x) is not None
                                     for x in firsts):
        return [_build_tv_cloud(rel_prefix, files, root_path, dirs, root_id,
                                "tv")]

    # 同一作品的多语种版本
    parent_name = _path_name(rel_prefix) or _path_name(root_path)
    langs = _language_children_cloud(rel_prefix, files, parent_name)
    if langs:
        title, _y = _clean_title(parent_name, "episode")
        return _build_language_works_cloud(
            rel_prefix, langs, files, root_path, dirs, root_id, "tv",
            title or parent_name or "未命名")

    items = []
    if direct:
        if _flat_language_variants_cloud(direct):
            items.extend(_movie_items_cloud(direct, root_path))
        elif _looks_tv_cloud(direct):
            items.append(_build_tv_cloud(rel_prefix, direct, root_path, dirs,
                                         root_id, "tv"))
        else:
            items.extend(_movie_items_cloud(direct, root_path))

    subs = {}
    for f, r in zip(files, rels):
        if "/" in r:
            subs.setdefault(r.split("/")[0], []).append(f)
    for name in sorted(subs, key=_natural_key):
        fs = subs[name]
        sub_rel = (rel_prefix + "/" + name) if rel_prefix else name
        if _flat_language_variants_cloud(fs):
            items.extend(_movie_items_cloud(fs, root_path))
        elif _looks_tv_cloud(fs):
            items.extend(_works_cloud(sub_rel, fs, root_path, dirs, root_id,
                                      "tv"))
        else:
            items.extend(_movie_items_cloud(fs, root_path))
    return items


def _mixed_cloud(files, dirs, root_id, root_path, rel_prefix="", depth=0):
    """混合分类云端扫描：上层影视分类目录下钻，作品级逐项判断电影/剧集。"""
    cur = [f for f in files if _path_in_prefix(f, rel_prefix)]
    if not cur:
        return []
    rels = [_rel_in_show(f, rel_prefix) for f in cur]
    subs = {}
    for f, r in zip(cur, rels):
        if "/" in r:
            subs.setdefault(r.split("/")[0], []).append(f)

    containers = {}
    for name in subs:
        ck = _mixed_container_kind(name)
        if ck:
            containers[name] = ck

    if containers and depth < 4:
        out = []
        for name in sorted(subs, key=_natural_key):
            ck = containers.get(name)
            if not ck or ck == "skip":
                continue
            sub_rel = (rel_prefix + "/" + name) if rel_prefix else name
            if ck == "movie":
                out.extend(_movie_items_cloud(subs[name], root_path))
            else:
                out.extend(_mixed_cloud(files, dirs, root_id, root_path,
                                        sub_rel, depth + 1))
        return out

    return _mixed_works_cloud(cur, dirs, root_id, root_path, rel_prefix)


def _scan_mixed_cloud(files, dirs, root_id, root_path):
    items = _mixed_cloud(files, dirs, root_id, root_path)
    if not items:
        raise ValueError("网盘目录里没有可识别的作品")
    return items


def scan_cloud(adapter, root_id="0", root_path="", kind="auto",
               category="", on_progress=None):
    kind = _category_kind(category, kind)
    scan_errors = []
    files, dirs = walk_cloud(adapter, root_id, on_progress, scan_errors)
    if scan_errors:
        try:
            print("[scrape] 扫描部分目录失败：%s" % "；".join(scan_errors[:3]),
                  flush=True)
        except Exception:
            pass
    if not files:
        if scan_errors:
            raise ValueError("网盘扫描失败：%s" % "；".join(scan_errors[:3]))
        raise ValueError("网盘目录里没有找到视频文件")

    # 混合分类：同一批里同时识别电影和剧集
    if str(category or "").strip().lower() == "mixed":
        return _scan_mixed_cloud(files, dirs, root_id, root_path)

    if kind == "movie":
        # 含平铺多语种（同目录同片名 - 国语/- 英语）的 variant 标注
        return _movie_items_cloud(files, root_path)

    direct = [f for f in files if "/" not in f["path"]]
    if direct:
        if _looks_tv_cloud(files) or kind == "tv":
            return [_build_tv_cloud("", files, root_path, dirs, root_id,
                                    category or "tv")]
        return [_movie_item_cloud(f, root_path) for f in direct]

    groups: dict[str, list] = {}
    for f in files:
        groups.setdefault(f["path"].split("/")[0], []).append(f)
    # root 本身是单剧目录：一级子目录全是季目录
    if groups and all(_season_from_dir(g) is not None for g in groups):
        return [_build_tv_cloud("", files, root_path, dirs, root_id,
                                category or "tv")]

    # 所选目录本身是一部多语种作品：疯狂动物城/国语/S01、疯狂动物城/英语/S01
    langs = _language_children_cloud("", files, _path_name(root_path))
    if langs:
        title, _y = _clean_title(_path_name(root_path), "episode")
        return _build_language_works_cloud(
            "", langs, files, root_path, dirs, root_id, category or "tv",
            title or _path_name(root_path) or "未命名")

    items = []
    for name in sorted(groups, key=_natural_key):
        fs = groups[name]
        if kind == "movie":
            for f in fs:
                items.append(_movie_item_cloud(f, root_path))
        elif _looks_tv_cloud(fs) or kind == "tv":
            items.extend(_works_cloud(name, fs, root_path, dirs, root_id,
                                      category or "tv"))
        else:
            for f in fs:
                items.append(_movie_item_cloud(f, root_path))
    if not items:
        raise ValueError("网盘目录里没有可识别的作品")
    return items


# ---------------- 回写 ----------------

_HOOKS = {"start": None, "file": None}


def set_hooks(on_start=None, on_file=None):
    """进度回调：每个文件开始/结束时各调一次（运行页顶部进度条用）。"""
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


def _record(stats, action, name, err=None, meta=None):
    item = {"action": action, "path": name}
    if meta:
        item.update(meta)
    if err:
        item["error"] = str(err)
        stats["failed"].append(item)
    else:
        stats["ok"].append(item)


def _done_has(done, kind, meta):
    if not done or not meta:
        return False
    return (kind, int(meta.get("season", 0)),
            int(meta.get("episode", 0))) in done


def _tmpdir(task_id, item_id) -> str:
    d = paths.DATA_DIR / "scrape_tmp" / ("%s_%s_%s" % (
        task_id or "t", item_id or "i", uuid.uuid4().hex[:8]))
    d.mkdir(parents=True, exist_ok=True)
    return str(d)


def _find_same(adapter, parent_id, name):
    try:
        for x in adapter.list_dir(parent_id or "0"):
            if str(x.get("name") or "") == name:
                return x
    except Exception:
        pass
    return None


def _upload(adapter, parent_id, local_path, name, stats, action,
            overwrite=True, meta=None):
    _hook_start(action, meta, name)
    for attempt in range(3):
        tmp_path = ""
        try:
            old = _find_same(adapter, parent_id, name)
            if old and not overwrite:
                stats["skipped"].append({"action": action, "path": name,
                                         "reason": "已存在"})
                _hook_file(action, meta, name, True, "已存在")
                return
            if old:
                # 覆盖模式：先以临时名上传，成功后再删旧文件并改名。
                # 上传失败时旧 NFO/海报保持完好，不会出现「旧的没了、新的也没传上」。
                tmp_name = ".wb_tmp_%s_%s" % (
                    uuid.uuid4().hex[:8], name)
                tmp_path = os.path.join(os.path.dirname(local_path), tmp_name)
                shutil.copy2(local_path, tmp_path)
                new_id = str(adapter.upload(tmp_path, parent_id or "0") or "")
                if not new_id:
                    row = _find_same(adapter, parent_id, tmp_name)
                    new_id = str((row or {}).get("id") or "")
                if not new_id:
                    raise RuntimeError("临时文件上传后找不到远端 id")
                adapter.delete([old.get("id")], parent_id)
                adapter.rename(new_id, name)
            else:
                adapter.upload(local_path, parent_id or "0")
            _record(stats, action, name, None, meta)
            _hook_file(action, meta, name, True)
            return
        except Exception as e:
            if attempt >= 2:
                _record(stats, action, name, e, meta)
                _hook_file(action, meta, name, False, str(e))
        finally:
            if tmp_path:
                try:
                    os.remove(tmp_path)
                except Exception:
                    pass


def _save_text_cloud(adapter, parent_id, tmpdir, name, text, stats,
                     action, overwrite, meta=None, done=None):
    if _done_has(done, action, meta):
        _hook_file(action, meta, name, True, "已生成")
        stats["skipped"].append({"action": action, "path": name,
                                 "reason": "已生成"})
        return
    if scrape_progress.should_stop():
        raise scrape_progress.ScrapePaused()
    path = os.path.join(tmpdir, name)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    _upload(adapter, parent_id, path, name, stats, action, overwrite, meta)


def _save_image_cloud(adapter, parent_id, tmpdir, name, url, stats,
                      action, overwrite, meta=None, done=None):
    if _done_has(done, action, meta):
        _hook_file(action, meta, name, True, "已生成")
        stats["skipped"].append({"action": action, "path": name,
                                 "reason": "已生成"})
        return
    if not url:
        _hook_file(action, meta, name, True, "无图片")
        stats["skipped"].append({"action": action, "path": name, "reason": "无图片"})
        return
    if scrape_progress.should_stop():
        raise scrape_progress.ScrapePaused()
    path = os.path.join(tmpdir, name)
    try:
        scrape_tmdb.download_image(url, path)
    except Exception as e:
        _record(stats, action, name, e, meta)
        _hook_file(action, meta, name, False, str(e))
        return
    _upload(adapter, parent_id, path, name, stats, action, overwrite, meta)


def _save_image_cloud_source(adapter, parent_id, tmpdir, name, mode, val,
                             stats, action, overwrite, meta=None, done=None,
                             size="w500"):
    if mode == "local":
        if _done_has(done, action, meta):
            _hook_file(action, meta, name, True, "已生成")
            stats["skipped"].append({"action": action, "path": name,
                                     "reason": "已生成"})
            return
        src = scrape_override.local_path(val)
        if not src:
            _hook_file(action, meta, name, False, "本地海报不存在")
            stats["failed"].append({"action": action, "path": name,
                                    "error": "本地海报不存在"})
            return
        if scrape_progress.should_stop():
            raise scrape_progress.ScrapePaused()
        path = os.path.join(tmpdir, name)
        try:
            shutil.copyfile(src, path)
        except Exception as e:
            _record(stats, action, name, e, meta)
            _hook_file(action, meta, name, False, str(e))
            return
        _upload(adapter, parent_id, path, name, stats, action, overwrite, meta)
        return
    if mode == "url":
        val = scrape_override.safe_image_url(val)
        return _save_image_cloud(adapter, parent_id, tmpdir, name, val,
                                 stats, action, overwrite, meta, done)
    return _save_image_cloud(adapter, parent_id, tmpdir, name,
                             scrape_tmdb.image_url(val, size),
                             stats, action, overwrite, meta, done)


def write_movie_cloud(item, meta, adapter, task_id="", overwrite=True,
                      done=None) -> dict:
    stats = _stats()
    parent = str(item.get("parent_id") or "")
    if not parent:
        # 旧任务没有 parent_id：绝不能回退到 "0"（网盘根目录），否则海报/NFO
        # 会被写进根目录，多部电影同名文件互相覆盖。
        raise ValueError("缺少作品所在目录 id，请重新扫描后再刮削")
    video_name = os.path.basename(item.get("path") or "")
    stem = os.path.splitext(video_name)[0]
    try:
        siblings = sum(1 for x in adapter.list_dir(parent)
                       if not x.get("is_dir") and is_video(x.get("name") or ""))
    except Exception:
        siblings = 1
    multi = siblings > 1
    poster = (stem + "-poster.jpg") if multi else "poster.jpg"
    fanart = (stem + "-fanart.jpg") if multi else "fanart.jpg"
    tmp = _tmpdir(task_id, item.get("id"))
    m = {"season": -1, "episode": 0}
    cache = scrape_nfo_cache.from_item(item, meta)
    movie_text = (cache.main_text() if cache else "") or ""
    if movie_text:
        movie_text = scrape_nfo_cache.retarget(movie_text, poster, fanart)
    else:
        movie_text = scrape_nfo.build_movie_nfo(
            meta, poster, fanart, original_filename=video_name)
    try:
        _save_text_cloud(adapter, parent, tmp, stem + ".nfo",
                         movie_text,
                         stats, "movie-nfo", overwrite, m, done)
        mode, val = scrape_override.image_source(meta, "poster")
        _save_image_cloud_source(adapter, parent, tmp, poster, mode, val,
                                 stats, "poster", overwrite, m, done, "w500")
        _save_image_cloud(adapter, parent, tmp, fanart,
                          scrape_tmdb.image_url(meta.get("fanart_path"), "w1280"),
                          stats, "fanart", overwrite, m, done)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return stats


def write_tv_cloud(item, meta, adapter, task_id="", overwrite=True,
                   include_thumb=False, done=None) -> dict:
    stats = _stats()
    show_dir = str(item.get("file_id") or "0")
    tmp = _tmpdir(task_id, item.get("id"))
    shm = {"season": -1, "episode": 0}
    cache = scrape_nfo_cache.from_item(item, meta)
    try:
        _save_text_cloud(adapter, show_dir, tmp, "tvshow.nfo",
                         (cache.main_text() if cache else "")
                         or scrape_nfo.build_tvshow_nfo(meta), stats,
                         "tvshow-nfo", overwrite, shm, done)
        mode, val = scrape_override.image_source(meta, "poster")
        _save_image_cloud_source(adapter, show_dir, tmp, "poster.jpg",
                                 mode, val, stats, "poster", overwrite, shm,
                                 done, "w500")
        _save_image_cloud(adapter, show_dir, tmp, "fanart.jpg",
                          scrape_tmdb.image_url(meta.get("fanart_path"), "w1280"),
                          stats, "fanart", overwrite, shm, done)

        tmdb_id = int(meta.get("tmdb_id") or 0)
        season_snap = meta.get("seasons_meta") or {}
        episode_snap = meta.get("episodes_meta") or {}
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
            sno = int(src.get("tmdb_season") or 1) if src \
                else int(smap.get(no, no))
            file_no = no if src else sno
            eps = season.get("episodes") or []
            if not eps:
                continue
            sdir = str(season.get("dir_id") or show_dir)
            use_cache = not src
            ep_source = {}
            if src:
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
                                            "path": season.get("path") or "",
                                            "season": file_no, "error": msg})
                    stats["seasons"].append({"season": file_no, "ok": False,
                                             "error": msg})
                    continue
            else:
                sm = season_snap.get(str(sno)) or season_snap.get(str(no)) or None
                if not sm:
                    # 严格只读表：缺季元数据不再现场请求 TMDB
                    msg = "缺少季元数据（请回第三步重新采用）"
                    stats["failed"].append({"action": "season-meta",
                                            "path": season.get("path") or "",
                                            "season": sno, "error": msg})
                    stats["seasons"].append({"season": sno, "ok": False,
                                             "error": msg})
                    continue
                # 集数据只从匹配阶段写入的表快照取
            stats["seasons"].append({"season": file_no, "ok": True})
            sk = {"season": file_no, "episode": 0}
            ov_s = scrape_override.season_override(item.get("override"), no)
            sm = scrape_override.apply_season(sm or {}, ov_s)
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
            # 分季 NFO 的年份取这一季自己的首播年份
            if len(air_date) >= 4 and air_date[:4].isdigit():
                sm["year"] = air_date[:4]
            season_text = ""
            if use_cache and cache:
                season_text = cache.season_text(sno)
            season_text = season_text or scrape_nfo.build_season_nfo(file_no, sm)
            if file_no == 0:
                season_text = scrape_nfo.force_special_season_name(season_text)
            season_text = scrape_nfo.ensure_flyniu_season_fields(season_text, file_no)
            season_text = scrape_nfo.ensure_season_air_fields(
                season_text, air_date, (sm or {}).get("year") or "")
            _save_text_cloud(adapter, sdir, tmp, "season%02d.nfo" % file_no,
                             season_text, stats, "season-nfo", overwrite, sk,
                             done)
            mode, val = scrape_override.image_source(sm, "poster")
            _save_image_cloud_source(adapter, sdir, tmp,
                                     "season%02d-poster.jpg" % file_no,
                                     mode, val, stats, "season-poster",
                                     overwrite, sk, done, "w500")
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
                parent = str(ep.get("parent_id") or sdir)
                ep_name = os.path.basename(ep.get("path") or "") or ep.get("name") or ""
                stem = os.path.splitext(ep_name)[0]
                ek = {"season": file_no, "episode": ep_no}
                esrc = episode_sources.get("%d:%d" % (no, ep_no)) or ""
                ep_snap = esrc or ep_meta_map.get(ep_no) or {}
                em = scrape_override.apply_episode(
                    ep_snap,
                    scrape_override.episode_override(item.get("override"), no, ep_no))
                ep_text = ""
                # 逐集电影来源优先，不再读旧 NFO 缓存
                if use_cache and cache and not esrc:
                    ep_text = cache.episode_text(sno, ep_no)
                ep_text = ep_text or scrape_nfo.build_episode_nfo(
                    meta, ep, em, season_override=file_no)
                _save_text_cloud(
                    adapter, parent, tmp, stem + ".nfo", ep_text,
                    stats, "episode-nfo", overwrite, ek, done)
                if include_thumb:
                    mode, val = scrape_override.image_source(em, "still")
                    size = "w780" if esrc else "w300"
                    _save_image_cloud_source(
                        adapter, parent, tmp, stem + "-thumb.jpg",
                        mode, val, stats, "thumb", overwrite, ek, done, size)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return stats


def cleanup_cache():
    """清理残留缓存目录。"""
    base = paths.DATA_DIR / "scrape_tmp"
    if not base.is_dir():
        return 0
    n = 0
    for name in os.listdir(base):
        p = base / name
        if p.is_dir():
            shutil.rmtree(p, ignore_errors=True)
            n += 1
    return n


# ---------------- 网盘整理（改名 + 归位 + 电影独立文件夹） ----------------

def _path_parent(path: str) -> str:
    p = str(path or "").strip("/")
    return "/" + p.rsplit("/", 1)[0] if "/" in p else "/"


def _path_name(path: str) -> str:
    return str(path or "").rstrip("/").rsplit("/", 1)[-1]


def _meta_files(rows: list, stem: str, bare_ok: bool = True) -> list:
    names = {str(x.get("name") or ""): x for x in rows if not x.get("is_dir")}
    out, seen = [], set()
    cands = [stem + ".nfo", stem + "-thumb.jpg", stem + "-thumb.png",
             stem + "-poster.jpg"]
    if bare_ok:
        cands += ["poster.jpg"]
    cands += [stem + "-fanart.jpg"]
    if bare_ok:
        cands += ["fanart.jpg"]
    for cand in cands:
        if cand in names and cand not in seen:
            out.append((cand, names[cand]))
            seen.add(cand)
    return out


def _new_meta_name(old_name: str, old_stem: str, new_stem: str) -> str:
    if old_name == old_stem + ".nfo":
        return new_stem + ".nfo"
    if old_name.startswith(old_stem + "-"):
        return new_stem + old_name[len(old_stem):]
    return old_name


class _DirCache:
    def __init__(self, adapter):
        self.adapter = adapter
        self.cache = {}

    def rows(self, fid) -> list:
        fid = str(fid or "0")
        if fid not in self.cache:
            try:
                self.cache[fid] = _retry_call(self.adapter.list_dir, fid) or []
            except Exception as e:
                # 失败不能缓存成空目录，否则本次整理会把目录误判为空/不存在
                raise RuntimeError("列目录失败：%s" % e)
        return self.cache[fid]

    def find(self, fid, name, exclude_id=None):
        for x in self.rows(fid):
            if str(x.get("name") or "") == name and \
                    str(x.get("id") or "") != str(exclude_id or ""):
                return x
        return None


_NO_RETRY = ("不存在", "not exist", "not found", "已存在", "无权限", "auth",
             "401", "403", "invalid")


def _retry_call(fn, *args, **kwargs):
    """网盘偶发 inner error / 限流时重试；明确的业务错误直接抛。"""
    last = None
    for i in range(3):
        try:
            return fn(*args, **kwargs)
        except Exception as e:
            last = e
            msg = str(e).lower()
            if any(k in msg for k in _NO_RETRY):
                raise
            if i < 2:
                time.sleep(0.6 * (i + 1))
    raise last


def _act(kind, action, src="", dst="", src_id="", dst_name="",
         parent_id="", dst_parent_path="", dst_parent_id="", label="",
         parent_path="", season_no=None):
    return {
        "action": action, "kind": kind, "src": src, "dst": dst,
        "src_id": str(src_id or ""), "dst_name": dst_name,
        "parent_id": str(parent_id or ""),
        "dst_parent_path": dst_parent_path,
        "dst_parent_id": str(dst_parent_id or ""),
        "parent_path": parent_path,
        "season_no": season_no,
        "conflict": False, "reason": "", "label": label,
    }


def _plan_movie_cloud(item, task, adapter, tpl, meta) -> list:
    """与本地 plan_movie 保持一致：保存目录[ /大IP目录 ][ /电影文件夹 ]。"""
    from . import scrape_rename as sr
    parent_id = str(item.get("parent_id") or "")
    if not parent_id:
        raise ValueError("缺少作品所在目录 id，请重新扫描后再整理")
    parent_path = _path_parent(item.get("path") or "")
    root_path = str(task.get("source_path") or "")
    root_id = str(task.get("source_id") or "0")
    video_name = _path_name(item.get("path") or "")
    stem, ext = os.path.splitext(video_name)
    fields = sr._movie_fields(item, meta)
    folder = sr.safe_name(sr.render(tpl["movie_folder"], fields))
    new_stem = sr.safe_name(sr.render(tpl["movie_file"], fields)) or folder or stem
    ip = sr.safe_name(str(item.get("group") or "").strip())
    base_path = _join(root_path, ip) if ip else root_path
    # 电影文件夹为空：不创建这一层，直接放到保存目录/大 IP 目录
    target_dir_path = base_path if not folder else _join(base_path, folder)
    cache = _DirCache(adapter)
    rows = cache.rows(parent_id)
    actions = []
    if item.get("variant"):
        # 语种版本：留在语种目录内改名，避免多个语言版本合并
        base_path = parent_path
        target_dir_path = parent_path
    else:
        if ip and base_path != parent_path:
            actions.append(_act("dir", "mkdir", "", base_path, parent_id=root_id,
                                dst_name=ip, label="大IP目录"))
        if folder and target_dir_path != parent_path:
            actions.append(_act("dir", "mkdir", "", target_dir_path,
                                parent_path=base_path, parent_id=root_id,
                                dst_name=folder, label="电影文件夹"))

    # 视频 + 元数据：先在同目录改名，再移动到目标目录
    pairs = [(video_name, new_stem + ext, "video")]
    for old_name, x in _meta_files(rows, stem):
        pairs.append((old_name, _new_meta_name(old_name, stem, new_stem),
                      "nfo" if old_name.endswith(".nfo") else "image"))
    for old_name, new_name, kind in pairs:
        row = _find_row(rows, old_name)
        if not row:
            continue
        old_path = _join(parent_path, old_name)
        if new_name != old_name:
            actions.append(_act(kind, "rename", old_path,
                                _join(parent_path, new_name),
                                src_id=row.get("id"), dst_name=new_name,
                                parent_id=parent_id, label=kind))
        if parent_path != target_dir_path:
            actions.append(_act(kind, "move", _join(parent_path, new_name),
                                _join(target_dir_path, new_name),
                                src_id=row.get("id"), dst_name=new_name,
                                dst_parent_path=target_dir_path,
                                parent_id=parent_id, label=kind))
    # 目标就是保存目录本身时，直接把根目录 id 当作目标
    for a in actions:
        if a["action"] == "move" and \
                a.get("dst_parent_path", "").rstrip("/") == root_path.rstrip("/"):
            a["dst_parent_id"] = root_id
    # 旧目录搬空后删除（保存目录、大 IP 目录、目标目录都不删）
    if parent_path not in (root_path, base_path, target_dir_path):
        actions.append(_act("dir", "rmdir", parent_path, "", src_id=parent_id,
                            parent_id=root_id, label="电影文件夹"))
    return actions


def _find_row(rows, name):
    for x in rows:
        if str(x.get("name") or "") == name:
            return x
    return None


def _find_child(rows, name):
    for x in rows:
        if not x.get("is_dir") and str(x.get("name") or "") == name:
            return x
    return None


def _plan_tv_cloud(item, task, adapter, tpl, meta,
                   fetch_titles: bool = True) -> list:
    """与本地 plan_tv 保持一致：保存目录[ /大IP目录 ][ /剧集文件夹 ][ /季文件夹 ]。"""
    from . import scrape_rename as sr
    show_id = str(item.get("file_id") or "0")
    show_path = item.get("path") or ""
    root_path = str(task.get("source_path") or "")
    root_id = str(task.get("source_id") or "0")
    seasons = item.get("seasons") or []
    ep_titles = sr._season_episode_titles(
        meta, seasons, item.get("name") or "",
        fetch_titles=fetch_titles)
    ep_dates = sr._season_episode_dates(
        meta, seasons, item.get("name") or "",
        fetch_titles=fetch_titles) if fetch_titles else {}
    # 用户编辑的集标题优先（与本地整理保持一致）
    ov = scrape_override.parse(
        item.get("override") or item.get("override_json"))
    has_manual_override = item.get("manual_override") is not None
    manual_ov = scrape_override.parse(item.get("manual_override")) \
        if has_manual_override else {}
    for season in seasons:
        no = int(season.get("season") or 0)
        for ep in season.get("episodes") or []:
            ep_no = int(ep.get("episode") or 0)
            oe = (ov.get("episodes") or {}).get("%d:%d" % (no, ep_no)) or {}
            if oe.get("title"):
                ep_titles[(no, ep_no)] = oe.get("title")
    base = {
        "title": meta.get("title") or item.get("name") or "",
        "originalTitle": meta.get("original_title") or "",
        "year": meta.get("year") or item.get("year") or "",
        "tmdbId": meta.get("tmdb_id") or item.get("tmdb_id") or "",
    }
    smap = scrape_tmdb.season_map_for(
        item.get("name") or "", meta,
        [int(s.get("season") or 0) for s in seasons],
        allow_fetch=fetch_titles)
    category = str(task.get("category") or "").lower()
    if category == "variety":
        folder_tpl = tpl.get("variety_folder") or tpl["tv_folder"]
        episode_tpl = tpl.get("variety_episode") or tpl["episode_file"]
    else:
        folder_tpl = tpl["tv_folder"]
        episode_tpl = tpl["episode_file"]

    show_name = sr.safe_name(sr.render(folder_tpl, base))
    ip = sr.safe_name(str(item.get("group") or "").strip())
    base_path = _join(root_path, ip) if ip else root_path
    # 剧集文件夹为空：不创建这一层，集文件直接落到保存目录/大 IP 目录
    show_dir_path = base_path if not show_name else _join(base_path, show_name)

    cache = _DirCache(adapter)
    actions = []
    if item.get("variant"):
        # 语种版本：剧集根仍是语种目录，只整理季/集，避免两个版本合并
        base_path = show_path
        show_dir_path = show_path
    else:
        if ip:
            actions.append(_act("dir", "mkdir", "", base_path, parent_id=root_id,
                                dst_name=ip, label="大IP目录"))
        if show_name and show_dir_path != show_path:
            actions.append(_act("dir", "mkdir", "", show_dir_path,
                                parent_path=base_path, parent_id=root_id,
                                dst_name=show_name, label="剧集文件夹"))

    # 剧集级元数据（tvshow.nfo / poster / fanart）搬到新剧集目录
    if show_dir_path != show_path:
        rows_show = cache.rows(show_id)
        for nm in ("tvshow.nfo", "poster.jpg", "fanart.jpg"):
            row = _find_child(rows_show, nm)
            if not row:
                continue
            actions.append(_act("nfo" if nm.endswith(".nfo") else "image", "move",
                                _join(show_path, nm), _join(show_dir_path, nm),
                                src_id=row.get("id"), dst_name=nm,
                                dst_parent_path=show_dir_path, parent_id=show_id,
                                label="nfo" if nm.endswith(".nfo") else "image"))

    old_dirs = []
    for season in seasons:
        no = int(season.get("season") or 0)
        sno = int(smap.get(no, no))
        eps = season.get("episodes") or []
        if not eps:
            continue
        # 季文件夹为空：不创建季目录，集文件直接放在剧集目录/保存目录
        sname = sr.safe_name(sr.render(tpl["season_folder"],
                                       dict(base, season=sno)))
        season_dir_id = str(season.get("dir_id") or show_id)
        season_path = _path_parent(eps[0].get("path") or "")
        target_dir_path = show_dir_path if not sname else _join(show_dir_path, sname)
        if sname and target_dir_path != season_path:
            actions.append(_act("dir", "mkdir", "", target_dir_path,
                                parent_path=show_dir_path, parent_id=show_id,
                                dst_name=sname, label="季文件夹", season_no=no))
        elif not sname:
            # 季文件夹为空：该季直接落在剧集目录，记下目录 id 供生成使用
            actions.append(_act("season", "link", "", target_dir_path,
                                season_no=no, label="季文件夹"))

        # 季级 nfo / 海报跟着季目录走
        if target_dir_path != season_path:
            rows_season = cache.rows(season_dir_id)
            for nm in ("season%02d.nfo" % no, "season%02d.nfo" % sno,
                       "season%02d-poster.jpg" % no,
                       "season%02d-poster.jpg" % sno):
                row = _find_child(rows_season, nm)
                if not row:
                    continue
                actions.append(_act("nfo" if nm.endswith(".nfo") else "image",
                                    "move", _join(season_path, nm),
                                    _join(target_dir_path, nm),
                                    src_id=row.get("id"), dst_name=nm,
                                    dst_parent_path=target_dir_path,
                                    parent_id=season_dir_id,
                                    label="nfo" if nm.endswith(".nfo") else "image"))

        for ep in eps:
            video = ep.get("path") or ""
            video_name = _path_name(video)
            old_stem, ext = os.path.splitext(video_name)
            ep_no = int(ep.get("episode") or 0)
            # 综艺只认 TMDB 集标题；没有就留空，模板里集名称那段自动去掉
            title = ep_titles.get((no, ep_no)) or ""
            if not title and category != "variety":
                title = ep.get("title") or ""
            title_date = ""
            if category == "variety":
                # 集标题里自带日期字段时，去掉标题里的重复日期并以它为准
                title, title_date = sr.split_title_date(title)
            fields = dict(base, season=sno, episode=ep_no, episodeTitle=title,
                          quality=ep.get("quality") or "",
                          codec=ep.get("codec") or "")
            if category == "variety":
                ep_key = "%d:%d" % (no, ep_no)
                oe = (ov.get("episodes") or {}).get(ep_key) or {}
                moe = (manual_ov.get("episodes") or {}).get(ep_key) or {}
                fields["date"] = title_date or sr.episode_air_date(
                    no, ep_no, ep, oe, moe, ep_dates,
                    has_manual_override=has_manual_override)
            new_stem = sr.safe_name(sr.render(episode_tpl, fields)) or \
                ("%s - S%02dE%02d" % (base["title"], no, ep_no))
            ep_dir_id = str(ep.get("parent_id") or season_dir_id)
            rows = cache.rows(ep_dir_id)
            pairs = [(video_name, new_stem + ext, "video")]
            for old_name, x in _meta_files(rows, old_stem, bare_ok=False):
                pairs.append((old_name,
                              _new_meta_name(old_name, old_stem, new_stem),
                              "nfo" if old_name.endswith(".nfo") else "image"))
            for old_name, new_name, kind in pairs:
                row = _find_row(rows, old_name)
                if not row:
                    continue
                old_path = _join(_path_parent(video), old_name)
                if new_name != old_name:
                    actions.append(_act(kind, "rename", old_path,
                                        _join(_path_parent(video), new_name),
                                        src_id=row.get("id"), dst_name=new_name,
                                        parent_id=ep_dir_id, label=kind))
                if _path_parent(video) != target_dir_path:
                    actions.append(_act(kind, "move",
                                        _join(_path_parent(video), new_name),
                                        _join(target_dir_path, new_name),
                                        src_id=row.get("id"), dst_name=new_name,
                                        dst_parent_path=target_dir_path,
                                        parent_id=ep_dir_id, label=kind))
        if season_path != target_dir_path and season_dir_id != show_id:
            old_dirs.append((season_dir_id, season_path))

    for a in actions:
        if a["action"] == "move" and \
                a.get("dst_parent_path", "").rstrip("/") == root_path.rstrip("/"):
            a["dst_parent_id"] = root_id
    seen = set()
    for did, dpath in old_dirs:
        if did in seen:
            continue
        seen.add(did)
        actions.append(_act("dir", "rmdir", dpath, "", src_id=did,
                            parent_id=show_id, label="季文件夹"))
    if show_path != show_dir_path:
        # 旧作品目录可能因为大 IP 分组还在而保留，单独回写作品根路径
        actions.append(_act("show-dir", "root", show_path, show_dir_path,
                            label="show-dir"))
        actions.append(_act("dir", "rmdir", show_path, "", src_id=show_id,
                            parent_id=root_id, label="剧集文件夹"))
    return actions


def plan_for_item(item, task, adapter, templates=None,
                  fetch_titles: bool = True) -> list:
    from . import scrape_rename as sr
    meta = item.get("meta") or item.get("meta_json") or {}
    if isinstance(meta, str):
        try:
            import json as _json
            meta = _json.loads(meta)
        except Exception:
            meta = {}
    if not meta or (not meta.get("tmdb_id") and not meta.get("title")):
        raise ValueError("请先完成刮削（缺少 TMDB 信息）")
    # 与本地整理一致：用户编辑过的标题/年份优先
    ov = scrape_override.parse(
        item.get("override") or item.get("override_json"))
    if ov:
        meta = scrape_override.apply_meta(dict(meta), ov)
    tpl = templates or sr.load_templates()
    if item.get("kind") == "tv":
        return _plan_tv_cloud(item, task, adapter, tpl, meta,
                              fetch_titles=fetch_titles)
    return _plan_movie_cloud(item, task, adapter, tpl, meta)


def mark_conflicts_cloud(actions, adapter) -> list:
    cache = _DirCache(adapter)
    seen = set()
    for a in actions:
        if a["action"] == "rename":
            row = cache.find(a.get("parent_id") or "0", a.get("dst_name") or "",
                             a.get("src_id"))
            if row:
                a["conflict"] = True
                a["reason"] = "目标已存在"
        elif a["action"] == "move":
            target_id = a.get("dst_parent_id") or ""
            if target_id:
                row = cache.find(target_id, _path_name(a.get("src") or ""),
                                 a.get("src_id"))
                if row:
                    a["conflict"] = True
                    a["reason"] = "目标已存在"
        if a["action"] not in ("rename", "move"):
            continue        # mkdir / rmdir / root 不参与重名判定
        key = a.get("dst") or ""
        if key:
            if key in seen:
                a["conflict"] = True
                a["reason"] = "与本次其他操作目标重名"
            seen.add(key)
    return actions


def preview_for_item(item, task, adapter, templates=None) -> dict:
    from . import scrape_rename as sr
    actions = mark_conflicts_cloud(plan_for_item(item, task, adapter, templates),
                                   adapter)
    summary = {"total": len(actions), "conflict": 0, "mkdir": 0,
               "move": 0, "rename": 0, "rmdir": 0}
    for a in actions:
        summary[a["action"]] = summary.get(a["action"], 0) + 1
        if a.get("conflict"):
            summary["conflict"] += 1
    return {"actions": actions, "summary": summary,
            "templates": sr.load_templates()}


def _cleanup_cloud_meta(adapter, parent_id, stem) -> int:
    """删掉云盘旧视频名对应的 NFO/缩略图（生成新文件后调用）。"""
    if not parent_id or not stem:
        return 0
    names = {stem + ".nfo", stem + "-thumb.jpg", stem + "-thumb.png",
             stem + "-poster.jpg", stem + "-fanart.jpg"}
    try:
        rows = adapter.list_dir(str(parent_id))
    except Exception:
        return 0
    ids = [str(r.get("id") or "") for r in rows
           if (r.get("name") or "") in names and r.get("id")]
    if not ids:
        return 0
    try:
        _retry_call(adapter.delete, ids, str(parent_id))
        return len(ids)
    except Exception:
        return 0


def _cloud_only_metadata(rows) -> bool:
    """目录里只剩刮削元数据（可以安全清理后再删目录）。"""
    if not rows:
        return False
    pat = re.compile(r"season\d+(?:-poster)?\.(?:nfo|jpg)$|"
                     r"(?:tvshow\.nfo|poster\.jpg|fanart\.jpg)$")
    return all(pat.match(str(r.get("name") or "")) for r in rows)


def apply_for_item(item, task, actions, adapter, skip_indexes=None,
                   on_action=None, on_action_done=None,
                   should_stop=None) -> dict:
    from . import scrape_db as sdb
    from . import scrape_rename as sr
    skip = {int(x) for x in (skip_indexes or set())}
    cache = _DirCache(adapter)
    dir_ids = {}
    season_dirs = {}
    moved = {}
    renames = {}
    roots = {}
    done = failed = skipped = 0
    details = []
    stale_meta = []
    def _done(ok=True):
        if on_action_done:
            try:
                on_action_done(ok)
            except Exception:
                pass

    paused = False
    for idx, a in enumerate(actions):
        if should_stop and should_stop():
            paused = True
            break
        if on_action:
            try:
                on_action(a)
            except Exception:
                pass
        if idx in skip or a.get("conflict"):
            skipped += 1
            details.append({"idx": idx, "status": "skipped", "action": a["action"],
                            "src": a.get("src", ""), "dst": a.get("dst", ""),
                            "error": "已跳过" if idx in skip else a.get("reason", "")})
            _done(True)
            continue
        try:
            if a["action"] == "mkdir":
                name = a.get("dst_name") or ""
                pid = a.get("parent_id") or "0"
                pp = a.get("parent_path") or ""
                if pp and dir_ids.get(pp):
                    pid = dir_ids[pp]
                existing = cache.find(pid, name)
                did = existing.get("id") if existing else _retry_call(
                    adapter.mkdir, pid, name)
                cache.cache.pop(str(pid), None)
                dir_ids[a.get("dst") or ""] = did
                if a.get("season_no") is not None:
                    season_dirs[int(a["season_no"])] = (did, a.get("dst") or "")
            elif a["action"] == "rmdir":
                did = a.get("src_id") or ""
                if not did:
                    raise ValueError("缺少目录 id")
                children = adapter.list_dir(did)
                if _cloud_only_metadata(children):
                    try:
                        _retry_call(adapter.delete,
                                    [str(c.get("id")) for c in children if c.get("id")],
                                    did)
                        children = []
                    except Exception:
                        pass
                if children:
                    skipped += 1
                    details.append({"idx": idx, "status": "skipped",
                                    "action": a["action"], "src": a.get("src", ""),
                                    "dst": "", "error": "目录非空"})
                    _done(True)
                    continue
                _retry_call(adapter.delete, [did], a.get("parent_id") or "0")
                cache.cache.pop(str(a.get("parent_id") or "0"), None)
            elif a["action"] == "link":
                dst = a.get("dst") or ""
                did = dir_ids.get(dst) or ""
                if not did and dst and \
                        os.path.abspath(dst) == os.path.abspath(item.get("path") or ""):
                    did = str(item.get("file_id") or "0")
                if a.get("season_no") is not None and did:
                    season_dirs[int(a["season_no"])] = (did, dst)
            elif a["action"] == "root":
                if a.get("src") and a.get("dst"):
                    roots[a["src"]] = a["dst"]
            elif a["action"] == "rename":
                _retry_call(adapter.rename, a["src_id"], a["dst_name"])
                if a.get("src") and a.get("dst"):
                    renames[a["src"]] = a["dst"]
                if is_video(a.get("src") or ""):
                    stale_meta.append((str(a.get("parent_id") or ""),
                                       os.path.splitext(
                                           os.path.basename(a.get("src") or ""))[0]))
            elif a["action"] == "move":
                target = dir_ids.get(a.get("dst_parent_path") or "")
                if not target:
                    target = a.get("dst_parent_id")
                if not target:
                    raise ValueError("目标目录未创建")
                nm = a.get("dst_name") or _path_name(a.get("dst") or "")
                if nm and cache.find(target, nm, a.get("src_id")):
                    skipped += 1
                    details.append({"idx": idx, "status": "skipped",
                                    "action": a["action"], "src": a.get("src", ""),
                                    "dst": a.get("dst", ""), "error": "目标已存在"})
                    _done(True)
                    continue
                _retry_call(adapter.move, [a["src_id"]], target)
                cache.cache.pop(str(target), None)
                cache.cache.pop(str(a.get("src_parent_id") or ""), None)
                moved[str(a["src_id"])] = target
                if a.get("src") and a.get("dst"):
                    renames[a["src"]] = a["dst"]
                if is_video(a.get("src") or ""):
                    stale_meta.append((str(a.get("parent_id") or ""),
                                       os.path.splitext(
                                           os.path.basename(a.get("src") or ""))[0]))
            else:
                raise ValueError("不支持的操作：" + a["action"])
            done += 1
            details.append({"idx": idx, "status": "done", "action": a["action"],
                            "src": a.get("src", ""), "dst": a.get("dst", ""),
                            "error": ""})
        except Exception as e:
            failed += 1
            details.append({"idx": idx, "status": "failed", "action": a["action"],
                            "src": a.get("src", ""), "dst": a.get("dst", ""),
                            "error": str(e)})
            _done(False)
            continue
        _done(True)

    # 整理动作全部结束后，再清旧视频名对应的 NFO/缩略图：
    # 计划里已存在的旧元数据会先被改名/移动，剩下的才是孤儿，此时删不会误删。
    for _pid, _stem in dict.fromkeys(stale_meta):
        _cleanup_cloud_meta(adapter, _pid, _stem)

    new_path = sr._remap(item.get("path") or "", renames)
    all_ok = all(d["status"] == "done" for d in details
                 if d["action"] in ("move", "rename", "root"))
    old_path = item.get("path") or ""
    if old_path and all_ok:
        for src, dst in roots.items():
            if os.path.abspath(old_path) == os.path.abspath(src):
                new_path = dst
                break
    seasons = item.get("seasons") or []
    for season in seasons:
        no = int(season.get("season") or 0)
        if no in season_dirs:
            season["dir_id"], season["path"] = season_dirs[no]
        eps = season.get("episodes") or []
        if eps:
            spath = _path_parent(eps[0].get("path") or "")
            if spath in dir_ids:
                season["dir_id"] = dir_ids[spath]
        for ep in eps:
            p = ep.get("path") or ""
            new_p = sr._remap(p, renames)
            if new_p != p:
                ep["path"] = new_p
                ep["name"] = _path_name(new_p)
            if str(ep.get("file_id") or "") in moved:
                ep["parent_id"] = moved[str(ep.get("file_id"))]
    updates = {}
    if new_path != (item.get("path") or ""):
        updates["path"] = new_path
    # 剧集目录被新建/改名后，后续 NFO/海报必须写到新目录 id
    _new_show_id = dir_ids.get(new_path)
    if all_ok and _new_show_id:
        updates["file_id"] = _new_show_id
    if item.get("kind") == "movie" and str(item.get("file_id") or "") in moved:
        updates["parent_id"] = moved[str(item.get("file_id"))]
    if all_ok:
        # 部分动作失败时不回写季/集路径，避免 DB 变成半新半旧的混合状态
        updates["seasons_json"] = seasons
    sdb.update_item(item["id"], **updates)
    sr._save_history(task["id"], item["id"], details)
    sdb.add_log(task["id"], "info" if failed == 0 else "warn", "rename",
                "整理 %s：成功 %d，失败 %d，跳过 %d" % (
                    item.get("name") or "", done, failed, skipped),
                item_id=item["id"])
    return {"done": done, "failed": failed, "skipped": skipped,
            "details": details, "new_path": new_path, "paused": paused}
