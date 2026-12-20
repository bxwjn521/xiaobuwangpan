"""刮削中心：本地整理（模板改名 + 集文件归位 + 电影独立文件夹）。

执行顺序：建目录 → 移动/改名文件 → 改季目录名 → 改剧集根目录名。
只处理视频、.nfo 和海报/背景/缩略图，绝不改动其他文件。
"""
from __future__ import annotations

import json
import os
import re
import shutil
from datetime import date as _date

from . import db, scrape_db as sdb, scrape_override, scrape_tmdb
from .scrape_scan import is_video

SETTING_KEY = "scrape_rename_templates"

DEFAULT_TEMPLATES = {
    "movie_folder": "{title} ({year})",
    "movie_file": "{title}",
    "tv_folder": "{title}",
    "season_folder": "S{season:02}",
    "episode_file": "{title} - S{season:02}E{episode:02}",
    "variety_folder": "{title}",
    "variety_episode": "{title} - S{season:02}E{episode:02} - {date}期 - {episodeTitle}",
}

_TEMPLATE_KEYS = tuple(DEFAULT_TEMPLATES.keys())
_FIELD_RE = re.compile(r"\{([A-Za-z_]+)(?::([^{}]+))?\}")


def load_templates() -> dict:
    raw = db.get_setting(SETTING_KEY, "")
    saved = {}
    if raw:
        try:
            saved = json.loads(raw)
        except Exception:
            saved = {}
    out = dict(DEFAULT_TEMPLATES)
    for k in _TEMPLATE_KEYS:
        if k in (saved or {}):
            # 允许显式保存空值（表示不创建这一层目录）
            out[k] = str(saved.get(k) or "").strip()
    # 旧默认「Season {season:02}」按未自定义处理，迁移为新默认 S{season:02}
    if out.get("season_folder") == "Season {season:02}":
        out["season_folder"] = DEFAULT_TEMPLATES["season_folder"]
    # 综艺集文件旧默认（v1319 之前 / 新增时间字段之前），按未自定义处理
    if out.get("variety_episode") in (
            "{title} - 第{episode:02}期",
            "{title} - S{season:02}E{episode:02} - {episodeTitle}",
            "{title} - S{season:02}E{episode:02} - {date} - {episodeTitle}"):
        out["variety_episode"] = DEFAULT_TEMPLATES["variety_episode"]
    return out


def save_templates(patch: dict) -> dict:
    cur = load_templates()
    for k in _TEMPLATE_KEYS:
        if k in (patch or {}):
            cur[k] = str(patch.get(k) or "").strip()
    db.set_setting(SETTING_KEY, json.dumps(cur, ensure_ascii=False))
    return cur


def render(tpl: str, fields: dict) -> str:
    def repl(m):
        name, spec = m.group(1), m.group(2)
        val = fields.get(name, "")
        if val is None:
            val = ""
        if spec:
            try:
                if re.fullmatch(r"0\d+", spec):
                    return str(int(val)).zfill(int(spec[1:]))
                return format(val, spec)
            except Exception:
                return str(val)
        return str(val)

    tpl = str(tpl or "")
    if not str((fields or {}).get("date") or "").strip():
        # 没有日期时不保留 `{date}期`（含前后连字符），由后面的分隔符清理收尾
        tpl = re.sub(r"(?:\s*[-–—]\s*)?\{date\}\s*(?:[-–—]\s*)?期", "", tpl)
        tpl = tpl.replace("{date}", "")
    s = _FIELD_RE.sub(repl, tpl)
    s = re.sub(r"[（(]\s*[)）]", "", s)
    # 空字段留下的连续分隔符合并成一个（如「剧名 -  - 第01期」→「剧名 - 第01期」）
    s = re.sub(r"(?:\s*[-–—]\s*){2,}", " - ", s)
    s = re.sub(r"(\s*[-–—]\s*)+$", "", s)
    s = re.sub(r"^(\s*[-–—]\s*)+", "", s)
    s = re.sub(r"\s{2,}", " ", s)
    return s.strip(" .-_")


def safe_name(text: str) -> str:
    s = str(text or "").replace(":", "：").replace("/", " - ").replace("\\", " - ")
    s = re.sub(r'[*?"<>|\x00-\x1f]', " ", s)
    s = re.sub(r"\s{2,}", " ", s)
    s = s.strip(" .")
    # 文件系统按 UTF-8 字节限制 255；按字符截断中文会超长
    while len(s.encode("utf-8")) > 240:
        s = s[:-1].rstrip(" .")
    return s


# Windows / macOS 自动生成的缩略图与目录元数据，整理删旧目录时可以一并清掉
_JUNK_FILES = {"thumbs.db", "thumbs.db:encryptable", "desktop.ini",
               ".ds_store", ".localized", "ehthumbs.db"}


# 集标题里夹带的日期字段（20230128期：xxx / 2023-01-28期：xxx）
_TITLE_DATE_RX = re.compile(
    r"(?<!\d)(?:"
    r"(?P<y1>(?:19|20)\d{2})[._/\-](?P<m1>\d{1,2})[._/\-](?P<d1>\d{1,2})"
    r"|(?P<y2>(?:19|20)\d{2})(?P<m2>\d{2})(?P<d2>\d{2})"
    r")(?!\d)\s*期?")


def split_title_date(title: str) -> tuple[str, str]:
    """从集标题里拆出多余日期字段并返回 (去掉日期后的标题, YYYY-MM-DD)。

    例：`20230128期：檀健次新歌舞台氛围感拉满`
        -> (`檀健次新歌舞台氛围感拉满`, `2023-01-28`)
    标题里没有合法日期时原样返回，日期为空串。
    """
    s = str(title or "").strip()
    if not s:
        return "", ""
    m = _TITLE_DATE_RX.search(s)
    if not m:
        return s, ""
    if m.group("y1"):
        y, mo, d = int(m.group("y1")), int(m.group("m1")), int(m.group("d1"))
    else:
        y, mo, d = int(m.group("y2")), int(m.group("m2")), int(m.group("d2"))
    try:
        _date(y, mo, d)
    except ValueError:
        return s, ""
    ymd = "%04d-%02d-%02d" % (y, mo, d)
    start, end = m.start(), m.end()
    # 去掉日期字段后面紧跟的分隔符（：: 、空格、短横线等）
    tail = s[end:]
    sep = re.match(r"[\s:：\-–—_.·、]+", tail)
    if sep:
        end += sep.end()
    cleaned = (s[:start] + s[end:]).strip()
    cleaned = re.sub(r"\s{2,}", " ", cleaned)
    cleaned = re.sub(r"(?:\s*[-–—]\s*){2,}", " - ", cleaned)
    cleaned = re.sub(r"^[\s:：\-–—_.·、]+|[\s:：\-–—_.·、]+$", "", cleaned)
    return cleaned, ymd


def _clean_junk_dir(path: str) -> bool:
    """目录里只剩系统垃圾文件时清掉它们，返回是否可以继续删除该目录。"""
    try:
        names = os.listdir(path)
    except OSError:
        return False
    for name in names:
        if name.lower() not in _JUNK_FILES:
            return False
    for name in names:
        try:
            os.remove(os.path.join(path, name))
        except OSError:
            return False
    return True


def _stem(path: str) -> str:
    return os.path.splitext(os.path.basename(path))[0]


def _ext(path: str) -> str:
    return os.path.splitext(path)[1]


def _sibling_videos(base: str) -> int:
    try:
        return sum(1 for f in os.listdir(base)
                   if is_video(f) and os.path.isfile(os.path.join(base, f)))
    except OSError:
        return 0


def _action(kind: str, src: str = "", dst: str = "", label: str = "") -> dict:
    return {"action": kind, "src": src, "dst": dst, "kind": label,
            "conflict": False, "reason": ""}


def _append(actions: list, kind: str, src: str = "", dst: str = "",
            label: str = ""):
    """源和目标相同时不产生动作。"""
    if kind in ("move", "rename") and src and dst and \
            os.path.abspath(src) == os.path.abspath(dst):
        return
    actions.append(_action(kind, src, dst, label))


def variant_label(item: dict) -> str:
    """语种标签：平铺文件/目录变体都取最后一段，如 英语、国语。"""
    v = str((item or {}).get("variant") or "").strip().rstrip("/")
    return v.split("/")[-1].strip() if v else ""


def assign_variant_index(items: list) -> None:
    """同 TMDB + 同语种按顺序编号；第 2 个及以后整理时保留原文件名。"""
    groups: dict = {}
    for it in items:
        v = variant_label(it)
        tid = int(it.get("tmdb_id") or 0)
        if not v or not tid:
            continue
        groups.setdefault((tid, v), []).append(it)
    for rows in groups.values():
        for idx, it in enumerate(rows):
            it["_variant_index"] = idx


def _movie_fields(item: dict, meta: dict) -> dict:
    eps = []
    for s in item.get("seasons") or []:
        eps.extend(s.get("episodes") or [])
    ep = eps[0] if eps else {}
    return {
        "title": meta.get("title") or item.get("name") or "",
        "originalTitle": meta.get("original_title") or "",
        "year": meta.get("year") or item.get("year") or "",
        "tmdbId": meta.get("tmdb_id") or item.get("tmdb_id") or "",
        "quality": ep.get("quality") or "",
        "codec": ep.get("codec") or "",
        "variant": variant_label(item),
    }


def _folder_override(item: dict, ov: dict) -> str:
    """第 4 步手动改的作品文件夹名（只用于文件夹，不改文件名/NFO）。"""
    return safe_name(str((ov or {}).get("folder_name")
                         or item.get("folder_name") or "").strip())


def _tv_folder_tpl(templates: dict, category) -> str:
    if str(category or "").lower() == "variety":
        return templates.get("variety_folder") or templates["tv_folder"]
    return templates["tv_folder"]


def _tv_base_fields(item: dict, meta: dict) -> dict:
    return {
        "title": meta.get("title") or item.get("name") or "",
        "originalTitle": meta.get("original_title") or "",
        "year": meta.get("year") or item.get("year") or "",
        "tmdbId": meta.get("tmdb_id") or item.get("tmdb_id") or "",
    }


def target_folder(item: dict, task: dict,
                  templates: dict | None = None) -> dict:
    """整理后作品文件夹（第 4 步重名检测用，不读写文件）。"""
    meta = item.get("meta") or item.get("meta_json") or {}
    if isinstance(meta, str):
        try:
            meta = json.loads(meta)
        except Exception:
            meta = {}
    if not meta or (not meta.get("tmdb_id") and not meta.get("title")):
        return {"path": "", "name": "", "editable": False, "check": False}
    ov = scrape_override.parse(item.get("override")
                               or item.get("override_json"))
    if ov:
        meta = scrape_override.apply_meta(dict(meta), ov)
    tpl = templates or load_templates()
    source_root = os.path.abspath(task.get("source_path") or "")
    ip = safe_name(str(item.get("group") or "").strip())
    base_dir = os.path.join(source_root, ip) if ip else source_root
    custom = _folder_override(item, ov)
    if str(item.get("kind") or "").lower() == "tv":
        if item.get("variant"):
            # 语种目录保持原路径，不参与文件夹改名
            return {"path": "", "name": "", "editable": False, "check": False}
        base = _tv_base_fields(item, meta)
        folder_tpl = _tv_folder_tpl(tpl, task.get("category"))
        name = custom or safe_name(render(folder_tpl, base))
        if not name:
            return {"path": "", "name": "", "editable": False, "check": False}
        return {"path": os.path.join(base_dir, name), "name": name,
                "editable": True, "check": True}
    fields = _movie_fields(item, meta)
    name = custom or safe_name(render(tpl["movie_folder"], fields))
    if not name:
        return {"path": "", "name": "", "editable": False, "check": False}
    return {"path": os.path.join(base_dir, name), "name": name,
            "editable": True, "check": True}


def duplicate_folders(items: list, folders: list):
    """按整理后作品文件夹分组，返回 (重名下标记集合, 重名组列表)。

    同一部电影的多语种版本共用一个文件夹是设计如此，不报重名；
    其余落到同一文件夹的不同作品都要标出来。
    """
    groups = {}
    for idx, f in enumerate(folders or []):
        if f.get("check") and f.get("path"):
            groups.setdefault(str(f["path"]).casefold(), []).append(idx)
    dup_idx = set()
    dups = []
    for idxs in groups.values():
        if len(idxs) <= 1:
            continue
        infos = [items[i] if i < len(items) else {} for i in idxs]
        tmdb_ids = {int((x or {}).get("tmdb_id") or 0) for x in infos}
        variants = {bool((x or {}).get("variant")) for x in infos}
        if len(tmdb_ids) == 1 and variants == {True}:
            continue
        dup_idx.update(idxs)
        dups.append({
            "path": folders[idxs[0]].get("path") or "",
            "name": folders[idxs[0]].get("name") or "",
            "items": [str((items[i] or {}).get("name") or "")
                      for i in idxs if i < len(items)],
        })
    return dup_idx, dups


def plan_movie(item: dict, task: dict, templates: dict, meta: dict) -> list:
    video = item.get("path") or ""
    if not video or not os.path.isfile(video):
        raise ValueError("电影文件不存在：" + video)
    source_root = os.path.abspath(task.get("source_path") or "")
    parent = os.path.dirname(video)
    old_stem = _stem(video)
    ext = _ext(video)
    fields = _movie_fields(item, meta)
    tpl_folder = safe_name(render(templates["movie_folder"], fields))
    ov = scrape_override.parse(item.get("override")
                               or item.get("override_json"))
    # 只改文件夹名；电影文件名仍按模板，不跟着改
    folder = _folder_override(item, ov) or tpl_folder
    stem = safe_name(render(templates["movie_file"], fields)) \
        or tpl_folder or old_stem
    variant = variant_label(item)
    if variant:
        if "{variant}" not in str(templates.get("movie_file") or ""):
            stem = safe_name(stem + " - " + variant)
        if int(item.get("_variant_index") or 0) > 0:
            # 同语种第 2 个及以后：保留原文件名，避免同名冲突
            stem = old_stem
    actions = []
    ip = safe_name(str(item.get("group") or "").strip())
    base_dir = os.path.join(source_root, ip) if ip else source_root
    # 电影文件夹为空：不创建这一层，文件直接放到保存目录
    target_dir = base_dir if not folder else os.path.join(base_dir, folder)
    if ip and not os.path.isdir(base_dir):
        actions.append(_action("mkdir", "", base_dir, "dir"))
    if not os.path.isdir(target_dir):
        actions.append(_action("mkdir", "", target_dir, "dir"))
    new_video = os.path.join(target_dir, stem + ext)
    if os.path.abspath(new_video) != os.path.abspath(video):
        act = "move" if os.path.abspath(parent) != os.path.abspath(target_dir) else "rename"
        actions.append(_action(act, video, new_video, "video"))

    for old_name in (old_stem + ".nfo", old_stem + "-poster.jpg", "poster.jpg",
                     old_stem + "-fanart.jpg", "fanart.jpg",
                     old_stem + "-thumb.jpg", old_stem + "-thumb.png"):
        src = os.path.join(parent, old_name)
        if not os.path.isfile(src):
            continue
        if old_name == old_stem + ".nfo":
            new_name = stem + ".nfo"
        elif old_name.startswith(old_stem + "-"):
            new_name = stem + old_name[len(old_stem):]
        else:
            new_name = old_name
        dst = os.path.join(target_dir, new_name)
        if os.path.abspath(dst) != os.path.abspath(src):
            act = "move" if os.path.abspath(parent) != os.path.abspath(target_dir) else "rename"
            actions.append(_action(act, src, dst,
                                   "nfo" if new_name.endswith(".nfo") else "image"))

    if os.path.abspath(parent) != os.path.abspath(source_root) and \
            os.path.abspath(parent) != os.path.abspath(target_dir):
        actions.append(_action("rmdir", parent, "", "dir"))
    return actions


def _season_episode_titles(meta: dict, seasons: list,
                           item_name: str = "",
                           fetch_titles: bool = True) -> dict:
    """从 TMDB 季详情补集名，失败时降级用扫描到的标题。

    预览（fetch_titles=False）只读表，不联网。
    篇章类作品（如「天路篇」）按季名对应到 TMDB 的实际季号。
    """
    out = {}
    tmdb_id = int(meta.get("tmdb_id") or 0)
    if not fetch_titles or not tmdb_id:
        return out
    smap = scrape_tmdb.season_map_for(
        item_name, meta, [int(s.get("season") or 0) for s in seasons]) \
        if item_name else {}
    for season in seasons:
        no = int(season.get("season") or 0)
        src = scrape_tmdb.season_source(meta, no)
        if src:
            for ep_str, e in (src.get("episodes") or {}).items():
                try:
                    out[(no, int(ep_str))] = e.get("title") or ""
                except (TypeError, ValueError):
                    continue
            continue
        try:
            sm = scrape_tmdb.season_meta_for(meta, smap.get(no, no))
            for e in sm.get("episodes") or []:
                out[(no, int(e.get("episode") or 0))] = e.get("title") or ""
        except Exception:
            pass
    return out


def _season_episode_dates(meta: dict, seasons: list,
                          item_name: str = "",
                          fetch_titles: bool = True) -> dict:
    """从 TMDB 季详情补每集播出日期；预览（fetch_titles=False）不联网。"""
    out = {}
    tmdb_id = int(meta.get("tmdb_id") or 0)
    if not fetch_titles or not tmdb_id:
        return out
    smap = scrape_tmdb.season_map_for(
        item_name, meta, [int(s.get("season") or 0) for s in seasons]) \
        if item_name else {}
    for season in seasons:
        no = int(season.get("season") or 0)
        src = scrape_tmdb.season_source(meta, no)
        if src:
            for ep_str, e in (src.get("episodes") or {}).items():
                try:
                    out[(no, int(ep_str))] = e.get("aired") or ""
                except (TypeError, ValueError):
                    continue
            continue
        try:
            sm = scrape_tmdb.season_meta_for(meta, smap.get(no, no))
            for e in sm.get("episodes") or []:
                out[(no, int(e.get("episode") or 0))] = e.get("aired") or ""
        except Exception:
            pass
    return out


def air_date_ymd(value) -> str:
    """把播出日期统一成 YYYY-MM-DD（支持 2026-09-01 / 20260901 / 2026年9月1日）。"""
    s = str(value or "").strip()
    if not s:
        return ""
    m = re.search(r"((?:19|20)\d{2})[-/.年]?(\d{1,2})[-/.月]?(\d{1,2})", s)
    if not m:
        return ""
    y, mo, d = m.group(1), int(m.group(2)), int(m.group(3))
    if not (1 <= mo <= 12 and 1 <= d <= 31):
        return ""
    return "%s-%02d-%02d" % (y, mo, d)


def episode_air_date(season_no, ep_no, ep, oe, moe, ep_dates,
                     has_manual_override=False) -> str:
    """综艺集 `{date}` 取值：手动编辑 > 文件名日期 > TMDB 播出日期。"""
    manual = air_date_ymd((moe or {}).get("aired"))
    if manual:
        return manual
    file_d = air_date_ymd((ep or {}).get("aired"))
    merged = air_date_ymd((oe or {}).get("aired"))
    tmdb = air_date_ymd((ep_dates or {}).get((int(season_no), int(ep_no))))
    if has_manual_override:
        return file_d or merged or tmdb
    if tmdb and merged and merged == tmdb:
        return file_d or tmdb
    if merged and tmdb and merged != tmdb:
        return merged
    return file_d or merged or tmdb


def plan_tv(item: dict, task: dict, templates: dict, meta: dict,
            fetch_titles: bool = True) -> list:
    root = item.get("path") or ""
    if not root or not os.path.isdir(root):
        raise ValueError("剧集目录不存在：" + root)
    source_root = os.path.abspath(task.get("source_path") or "")
    seasons = item.get("seasons") or []
    ep_titles = _season_episode_titles(
        meta, seasons, item.get("name") or "",
        fetch_titles=fetch_titles) if fetch_titles else {}
    ep_dates = _season_episode_dates(
        meta, seasons, item.get("name") or "",
        fetch_titles=fetch_titles) if fetch_titles else {}
    # 用户编辑的集标题优先
    ov = scrape_override.parse(item.get("override") or item.get("override_json"))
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
    base = _tv_base_fields(item, meta)
    category = str(task.get("category") or "").lower()
    folder_tpl = _tv_folder_tpl(templates, category)
    if category == "variety":
        episode_tpl = templates.get("variety_episode") or templates["episode_file"]
    else:
        episode_tpl = templates["episode_file"]
    smap = scrape_tmdb.season_map_for(
        item.get("name") or "", meta,
        [int(s.get("season") or 0) for s in seasons],
        allow_fetch=fetch_titles)
    # 第 4 步手动改的文件夹名优先；只影响文件夹，不影响 NFO/文件名模板
    show_name = _folder_override(item, ov) \
        or safe_name(render(folder_tpl, base))
    ip = safe_name(str(item.get("group") or "").strip())
    base_dir = os.path.join(source_root, ip) if ip else source_root
    # 剧集文件夹为空：不创建这一层，集文件直接落到保存目录
    show_dir = base_dir if not show_name else os.path.join(base_dir, show_name)
    actions = []
    if item.get("variant"):
        # 语种版本：剧集根仍是语种目录，只整理季/集，避免两个版本合并到同名目录
        show_dir = os.path.abspath(root)
    else:
        if ip and not os.path.isdir(base_dir):
            actions.append(_action("mkdir", "", base_dir, "dir"))
        if not os.path.isdir(show_dir):
            actions.append(_action("mkdir", "", show_dir, "dir"))

    for name in ("tvshow.nfo", "poster.jpg", "fanart.jpg"):
        src = os.path.join(root, name)
        if not os.path.isfile(src):
            continue
        dst = os.path.join(show_dir, name)
        if os.path.abspath(dst) != os.path.abspath(src):
            actions.append(_action("move", src, dst,
                                   "nfo" if name.endswith(".nfo") else "image"))

    old_season_dirs = set()
    for season in seasons:
        no = int(season.get("season") or 0)
        sno = scrape_tmdb.file_season_no(no, smap, meta)
        eps = season.get("episodes") or []
        if not eps:
            continue
        # 第 0 季（TMDB 特别篇）也按模板命名，默认就是 S00，不再叫 Specials
        sname = safe_name(render(templates["season_folder"],
                                 dict(base, season=sno)))
        # 季文件夹为空：不创建季目录，集文件直接放在剧集目录/保存目录
        season_dir = show_dir if not sname else os.path.join(show_dir, sname)
        if not os.path.isdir(season_dir):
            actions.append(_action("mkdir", "", season_dir, "dir"))
        old_dir = os.path.dirname(eps[0].get("path") or "")
        if old_dir and os.path.abspath(old_dir) != os.path.abspath(season_dir):
            old_season_dirs.add(old_dir)

        for name in ("season%02d.nfo" % no, "season%02d-poster.jpg" % no):
            src = os.path.join(old_dir, name)
            if not os.path.isfile(src):
                continue
            dst = os.path.join(season_dir, name)
            if os.path.abspath(dst) != os.path.abspath(src):
                actions.append(_action("move", src, dst,
                                       "nfo" if name.endswith(".nfo") else "image"))

        for ep in eps:
            video = ep.get("path") or ""
            if not video or not os.path.isfile(video):
                continue
            ext = _ext(video)
            ep_no = int(ep.get("episode") or 0)
            # 综艺只认 TMDB 集标题；没有就留空，模板里集名称那段自动去掉
            title = ep_titles.get((no, ep_no)) or ""
            if not title and category != "variety":
                title = ep.get("title") or ""
            title_date = ""
            if category == "variety":
                # 集标题里自带日期字段时，去掉标题里的重复日期并以它为准
                title, title_date = split_title_date(title)
            fields = dict(base, season=sno, episode=ep_no, episodeTitle=title,
                          quality=ep.get("quality") or "",
                          codec=ep.get("codec") or "")
            if category == "variety":
                ep_key = "%d:%d" % (no, ep_no)
                oe = (ov.get("episodes") or {}).get(ep_key) or {}
                moe = (manual_ov.get("episodes") or {}).get(ep_key) or {}
                fields["date"] = title_date or episode_air_date(
                    no, ep_no, ep, oe, moe, ep_dates,
                    has_manual_override=has_manual_override)
            stem = safe_name(render(episode_tpl, fields)) or \
                ("%s - S%02dE%02d" % (base["title"], no, ep_no))
            old_ep_dir = os.path.dirname(video)
            new_video = os.path.join(season_dir, stem + ext)
            if os.path.abspath(new_video) != os.path.abspath(video):
                act = "move" if os.path.abspath(old_ep_dir) != os.path.abspath(season_dir) else "rename"
                actions.append(_action(act, video, new_video, "video"))
            old_stem = _stem(video)
            for suffix, kind in ((".nfo", "nfo"), ("-thumb.jpg", "image"),
                                 ("-thumb.png", "image")):
                src = os.path.join(old_ep_dir, old_stem + suffix)
                if not os.path.isfile(src):
                    continue
                dst = os.path.join(season_dir, stem + suffix)
                if os.path.abspath(dst) != os.path.abspath(src):
                    act = "move" if os.path.abspath(old_ep_dir) != os.path.abspath(season_dir) else "rename"
                    actions.append(_action(act, src, dst, kind))

    # 删掉搬空后的旧季目录（从深到浅，只删空目录）
    for d in sorted(old_season_dirs, key=len, reverse=True):
        if os.path.abspath(d) != os.path.abspath(show_dir):
            actions.append(_action("rmdir", d, "", "dir"))
    # 删掉搬空后的旧剧集目录
    if os.path.abspath(root) != os.path.abspath(show_dir):
        actions.append(_action("rmdir", root, "", "dir"))
        # 旧目录可能因为大 IP 分组还在而被保留，单独把作品根指向新目录
        actions.append(_action("root", root, show_dir, "show-dir"))
    return actions


def plan(item: dict, task: dict, templates: dict | None = None,
         fetch_titles: bool = True) -> list:
    meta = item.get("meta") or item.get("meta_json") or {}
    if isinstance(meta, str):
        try:
            meta = json.loads(meta)
        except Exception:
            meta = {}
    if not meta or (not meta.get("tmdb_id") and not meta.get("title")):
        raise ValueError("请先完成刮削（缺少 TMDB 信息）")
    # 用户编辑过元信息时，整理/改名必须用编辑后的标题、年份，而不是 TMDB 原值
    ov = scrape_override.parse(
        item.get("override") or item.get("override_json"))
    if ov:
        meta = scrape_override.apply_meta(dict(meta), ov)
    tpl = templates or load_templates()
    if item.get("kind") == "tv":
        return plan_tv(item, task, tpl, meta, fetch_titles=fetch_titles)
    return plan_movie(item, task, tpl, meta)


def mark_conflicts(actions: list) -> list:
    seen = set()
    for a in actions:
        if a["action"] not in ("move", "rename"):
            continue
        dst = os.path.abspath(a.get("dst") or "")
        src = os.path.abspath(a.get("src") or "")
        if not dst:
            continue
        if dst in seen:
            a["conflict"] = True
            a["reason"] = "目标与本次其他文件重名"
        elif os.path.exists(dst) and dst != src:
            a["conflict"] = True
            a["reason"] = "目标已存在"
        seen.add(dst)
    return actions


def actions_stale(actions: list) -> bool:
    """本地计划里的源文件已经不存在（被移动/改名/删除）→ 计划过期。"""
    for a in actions or []:
        if a.get("action") in ("move", "rename"):
            src = a.get("src") or ""
            if src and not os.path.exists(src):
                return True
    return False


def _remap(path: str, mapping: dict) -> str:
    """按 mapping 链式重写路径（根目录改名会影响子路径）。"""
    if not path:
        return path
    cur = path
    # 排除「目标就在源目录里面」的自嵌套映射（大 IP 目录场景），否则会无限拼接
    safe = {k: v for k, v in mapping.items()
            if not (k and v and (v == k or v.startswith(k + os.sep)))}
    pairs = sorted(safe.items(), key=lambda x: -len(x[0]))
    for _ in range(12):
        nxt = cur
        if cur in safe:
            nxt = safe[cur]
        else:
            for src, dst in pairs:
                if src and (cur == src or cur.startswith(src + os.sep)):
                    nxt = dst + cur[len(src):]
                    break
        if nxt == cur:
            break
        cur = nxt
    return cur


def _update_item_paths(item: dict, mapping: dict):
    item_id = int(item["id"])
    updates = {}
    new_path = _remap(item.get("path") or "", mapping)
    if new_path != (item.get("path") or ""):
        updates["path"] = new_path
    seasons = item.get("seasons") or []
    changed = False
    for s in seasons:
        for ep in s.get("episodes") or []:
            p = ep.get("path") or ""
            np = _remap(p, mapping)
            if np != p:
                ep["path"] = np
                ep["name"] = os.path.basename(np)
                changed = True
    if changed:
        updates["seasons_json"] = seasons
    if updates:
        sdb.update_item(item_id, **updates)
    return new_path


def stale_paths(item_id: int, task_id: int = 0) -> dict:
    """返回本次任务整理产生的「新路径 → 旧路径」映射，供生成时清理旧刮削数据。

    - eps: 视频新路径 → 整理前的旧路径（链式移动会追到最初的名字）
    - old_root/new_root: 作品根被整理到子目录时的旧/新根
    """
    sql = ("SELECT action,src,dst FROM scrape_renames WHERE item_id=? "
           "AND status='done' AND action IN ('move','rename','root')")
    args = [int(item_id)]
    if task_id:
        sql += " AND task_id=?"
        args.append(int(task_id))
    sql += " ORDER BY id ASC"
    try:
        rows = [dict(r) for r in
                db.get_conn().execute(sql, tuple(args)).fetchall()]
    except Exception:
        return {"eps": {}, "old_root": "", "new_root": ""}
    raw = {}
    old_root = new_root = ""
    for r in rows:
        act = r.get("action")
        src, dst = r.get("src") or "", r.get("dst") or ""
        if act == "root":
            if src and dst:
                if not old_root:
                    old_root = src
                new_root = dst
            continue
        if not src or not dst or src == dst:
            continue
        if not is_video(src) or not is_video(dst):
            continue
        raw[dst] = src

    def _origin(path):
        seen = set()
        while path in raw and path not in seen:
            seen.add(path)
            path = raw[path]
        return path

    eps = {}
    for newp in raw:
        oldp = _origin(newp)
        if oldp and os.path.abspath(oldp) != os.path.abspath(newp):
            eps[newp] = oldp
    return {"eps": eps, "old_root": old_root, "new_root": new_root}


def sync_paths_from_history(item_id: int, task_id: int = 0) -> int:
    """按整理记录修正 item 里已经失效的路径，返回修正的集数。

    生成 NFO/图片前调用：整理阶段成功移动了视频、但路径没写回库里
    （例如部分动作失败、任务中断、外部移动过文件）时，保证元数据写到
    视频现在所在的位置，而不是在旧目录里重新建一份。
    只修「当前路径已经不存在」的集，不覆盖用户手动改过的路径。
    """
    item = sdb.get_item(item_id)
    if not item:
        return 0
    sql = ("SELECT action,src,dst FROM scrape_renames WHERE item_id=? "
           "AND status='done' AND action IN ('move','rename','root')")
    args = [int(item_id)]
    if task_id:
        sql += " AND task_id=?"
        args.append(int(task_id))
    sql += " ORDER BY id ASC"
    try:
        rows = [dict(r) for r in
                db.get_conn().execute(sql, tuple(args)).fetchall()]
    except Exception:
        return 0
    if not rows:
        return 0
    mapping = {r["src"]: r["dst"] for r in rows
               if r.get("src") and r.get("dst")}
    old_root = item.get("path") or ""
    new_root = old_root
    # 作品根可能被整理成子目录（大 IP 分组场景），单独按 root 记录修正
    if old_root:
        for r in rows:
            if r.get("action") != "root":
                continue
            if os.path.abspath(r.get("src") or "") \
                    != os.path.abspath(old_root):
                continue
            dst = r.get("dst") or ""
            if dst and os.path.isdir(dst):
                new_root = dst
            break
    updates = {}
    if new_root != old_root:
        updates["path"] = new_root
    seasons = item.get("seasons") or []
    changed = 0
    for s in seasons:
        for ep in s.get("episodes") or []:
            p = ep.get("path") or ""
            if not p or os.path.exists(p):
                continue
            np = _remap(p, mapping)
            if np != p and os.path.exists(np):
                ep["path"] = np
                ep["name"] = os.path.basename(np)
                changed += 1
    if changed:
        updates["seasons_json"] = seasons
    # 还有集文件没跟着搬进新根（例如被跳过的集）时，作品根保持旧目录，
    # 否则这些集的 NFO 会因为「路径越界」写不进去。
    if new_root != old_root:
        new_abs = os.path.abspath(new_root)
        for s in seasons:
            for ep in s.get("episodes") or []:
                p = ep.get("path") or ""
                if not p or not os.path.exists(p):
                    continue
                pa = os.path.abspath(p)
                if pa != new_abs and not pa.startswith(new_abs + os.sep):
                    new_root = old_root
                    break
            if new_root == old_root:
                break
    if new_root != old_root:
        updates["path"] = new_root
    elif "path" in updates:
        updates.pop("path", None)
    if updates:
        sdb.update_item(int(item_id), **updates)
    return changed


def apply_actions(item: dict, task: dict, actions: list,
                  skip_indexes: set | None = None,
                  on_action=None, on_action_done=None,
                  should_stop=None) -> dict:
    item_id = int(item["id"])
    skip = {int(x) for x in (skip_indexes or set())}
    mapping = {}
    roots = {}
    done = failed = skipped = 0
    details = []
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
        kind = a["action"]
        src, dst = a.get("src") or "", a.get("dst") or ""
        try:
            if kind != "root":
                from . import tasks as _tasks
                for _p, _what in ((src, "源路径"), (dst, "目标路径")):
                    if _p and not _tasks.path_allowed(_p):
                        raise ValueError("%s不在允许的挂载点内：%s" % (_what, _p))
            if kind == "root":
                if src and dst:
                    roots[src] = dst
                done += 1
                details.append({"idx": idx, "status": "done", "action": kind,
                                "src": src, "dst": dst, "error": ""})
                _done(True)
                continue
            if kind == "mkdir":
                os.makedirs(dst, exist_ok=True)
            elif kind == "rmdir":
                # 只剩 Thumbs.db / desktop.ini 这类系统垃圾时也允许删除
                if os.path.isdir(src) and (not os.listdir(src)
                                           or _clean_junk_dir(src)):
                    os.rmdir(src)
                    if dst:
                        mapping[src] = dst
                else:
                    skipped += 1
                    details.append({"idx": idx, "status": "skipped", "action": kind,
                                    "src": src, "dst": dst, "error": "目录非空"})
                    _done(True)
                    continue
            else:
                if not os.path.exists(src):
                    raise ValueError("源文件不存在")
                if os.path.abspath(dst) != os.path.abspath(src):
                    if os.path.exists(dst):
                        raise ValueError("目标已存在")
                    os.makedirs(os.path.dirname(dst) or ".", exist_ok=True)
                    try:
                        os.replace(src, dst)
                    except OSError:
                        shutil.move(src, dst)
                mapping[src] = dst
            done += 1
            details.append({"idx": idx, "status": "done", "action": kind,
                            "src": src, "dst": dst, "error": ""})
        except Exception as e:
            failed += 1
            details.append({"idx": idx, "status": "failed", "action": kind,
                            "src": src, "dst": dst, "error": str(e)})
            _done(False)
            continue
        _done(True)
    # 默认按实际成功的移动回写路径；失败/跳过的文件本来就没动，保留原路径。
    # 不能因为某一个文件失败就把整部作品的集路径都留在旧位置，否则
    # 生成阶段会把 NFO/缩略图写回旧目录（视频已移走）。
    new_path = _update_item_paths(item, mapping)
    # 大 IP 分组时新根可能是旧根的子目录（自嵌套），按精确匹配单独回写作品路径
    old_path = item.get("path") or ""
    if old_path:
        for src, dst in roots.items():
            if os.path.abspath(old_path) == os.path.abspath(src) \
                    and os.path.abspath(new_path or old_path) \
                    != os.path.abspath(dst):
                sdb.update_item(item_id, path=dst)
                item["path"] = dst
                new_path = dst
                break
    _save_history(task["id"], item_id, details)
    sdb.add_log(task["id"], "info" if failed == 0 else "warn", "rename",
                "整理 %s：成功 %d，失败 %d，跳过 %d" % (
                    item.get("name") or "", done, failed, skipped), item_id=item_id)
    return {"done": done, "failed": failed, "skipped": skipped,
            "details": details, "new_path": new_path, "paused": paused}


def _save_history(task_id, item_id, details):
    rows = [(int(task_id), int(item_id), d["action"], d["src"], d["dst"],
             d["status"], d["error"]) for d in details]
    if not rows:
        return
    import time
    now = time.time()
    with db._LOCK:
        c = db.get_conn()
        c.executemany(
            "INSERT INTO scrape_renames(task_id,item_id,action,src,dst,status,error,ts) "
            "VALUES(?,?,?,?,?,?,?,?)",
            [r + (now,) for r in rows])
        c.commit()


def history(item_id) -> list:
    c = db.get_conn()
    rows = c.execute(
        "SELECT * FROM scrape_renames WHERE item_id=? ORDER BY id DESC LIMIT 300",
        (int(item_id),)).fetchall()
    return [dict(r) for r in rows]


def preview(item: dict, task: dict) -> dict:
    actions = mark_conflicts(plan(item, task))
    summary = {"total": len(actions), "conflict": 0, "mkdir": 0,
               "move": 0, "rename": 0, "rmdir": 0}
    for a in actions:
        summary[a["action"]] = summary.get(a["action"], 0) + 1
        if a.get("conflict"):
            summary["conflict"] += 1
    return {"actions": actions, "summary": summary,
            "templates": load_templates()}


def undo_task(task_id) -> dict:
    """撤销本次任务最近一次整理（按 TMM 的 undo last rename 思路，逆序回滚）。

    只移动/改名文件与目录，不恢复被删除的旧目录内容；本地专用。
    """
    tid = int(task_id)
    c = db.get_conn()
    rows = [dict(r) for r in c.execute(
        "SELECT * FROM scrape_renames WHERE task_id=? AND status='done' "
        "ORDER BY id DESC", (tid,)).fetchall()]
    if not rows:
        return {"done": 0, "failed": 0, "skipped": 0, "details": [],
                "message": "没有可撤销的整理记录"}

    done = failed = skipped = 0
    details = []
    reverse = {}
    item_roots = {}
    for r in rows:
        action, src, dst = r.get("action"), r.get("src") or "", r.get("dst") or ""
        iid = int(r.get("item_id") or 0)
        _row_failed = False
        try:
            from . import tasks as _tasks
            for _p in (src, dst):
                if _p and not _tasks.path_allowed(_p):
                    raise ValueError("路径不在允许的挂载点内：%s" % _p)
            if action == "root":
                if src:
                    item_roots[iid] = src
                done += 1
            elif action == "mkdir":
                if dst and os.path.isdir(dst):
                    if os.listdir(dst):
                        skipped += 1
                        details.append({"action": action, "src": dst,
                                        "status": "skipped", "error": "目录非空"})
                        continue
                    os.rmdir(dst)
                done += 1
            elif action == "rmdir":
                if src:
                    os.makedirs(src, exist_ok=True)
                done += 1
            elif action in ("move", "rename"):
                if not src:
                    skipped += 1
                    continue
                if dst and os.path.exists(dst) and not os.path.exists(src):
                    os.makedirs(os.path.dirname(src) or ".", exist_ok=True)
                    try:
                        os.replace(dst, src)
                    except OSError:
                        shutil.move(dst, src)
                    reverse[dst] = src
                    done += 1
                else:
                    skipped += 1
                    details.append({"action": action, "src": src, "dst": dst,
                                    "status": "skipped",
                                    "error": "源已存在或目标已不在"})
            else:
                skipped += 1
        except Exception as e:
            failed += 1
            _row_failed = True
            details.append({"action": action, "src": src, "dst": dst,
                            "status": "failed", "error": str(e)})
        if _row_failed:
            # 失败项保留 done，用户再次点撤销还能重试；标 undone 会永久丢失
            continue
        with db._LOCK:
            cc = db.get_conn()
            cc.execute("UPDATE scrape_renames SET status='undone' WHERE id=?",
                       (int(r["id"]),))
            cc.commit()

    # 2) 把整理后生成的 NFO / 图片也改回原文件名、放回原路径
    gen_moved = 0
    by_item = {}
    for r in rows:
        by_item.setdefault(int(r.get("item_id") or 0), []).append(r)
    for iid, rs in by_item.items():
        if iid <= 0:
            continue
        video_pairs = []
        root_pair = None
        for r in rs:
            src, dst = r.get("src") or "", r.get("dst") or ""
            if r.get("action") == "root":
                if src and dst:
                    root_pair = (src, dst)
            elif r.get("action") in ("move", "rename") and src and dst \
                    and is_video(src):
                video_pairs.append((
                    os.path.dirname(src), os.path.splitext(os.path.basename(src))[0],
                    os.path.dirname(dst), os.path.splitext(os.path.basename(dst))[0]))
        # 集级：<新名>.nfo / -thumb / -poster / -fanart → <原名>.*
        for od, ostem, nd, nstem in video_pairs:
            if not nd or not od:
                continue
            for suf in (".nfo", "-thumb.jpg", "-thumb.png", "-poster.jpg",
                        "-fanart.jpg"):
                newf = os.path.join(nd, nstem + suf)
                oldf = os.path.join(od, ostem + suf)
                if not (os.path.exists(newf) and not os.path.exists(oldf)):
                    continue
                try:
                    os.makedirs(od, exist_ok=True)
                    try:
                        os.replace(newf, oldf)
                    except OSError:
                        shutil.move(newf, oldf)
                    gen_moved += 1
                except Exception:
                    pass
        # 季级：seasonNN.nfo / seasonNN-poster.jpg 留在季目录，搬到旧季目录
        season_dirs = {(od, nd) for od, _s, nd, _n in video_pairs if od and nd}
        for od, nd in season_dirs:
            if od == nd or not os.path.isdir(nd):
                continue
            for name in os.listdir(nd):
                if not re.fullmatch(r"season\d+(?:-poster)?\.(?:nfo|jpg)", name):
                    continue
                newf = os.path.join(nd, name)
                oldf = os.path.join(od, name)
                if os.path.exists(oldf):
                    continue
                try:
                    os.makedirs(od, exist_ok=True)
                    try:
                        os.replace(newf, oldf)
                    except OSError:
                        shutil.move(newf, oldf)
                    gen_moved += 1
                except Exception:
                    pass
        # 作品级：tvshow.nfo / poster.jpg / fanart.jpg 搬回旧作品目录
        if root_pair:
            old_root, new_root = root_pair
            for name in ("tvshow.nfo", "poster.jpg", "fanart.jpg"):
                newf = os.path.join(new_root, name)
                oldf = os.path.join(old_root, name)
                if not (os.path.exists(newf) and not os.path.exists(oldf)):
                    continue
                try:
                    os.makedirs(old_root, exist_ok=True)
                    try:
                        os.replace(newf, oldf)
                    except OSError:
                        shutil.move(newf, oldf)
                    gen_moved += 1
                except Exception:
                    pass
        # 清掉搬空的整理后目录（只删空目录）
        for _od, nd in season_dirs:
            try:
                if nd and os.path.isdir(nd) and not os.listdir(nd) and \
                        not any(os.path.abspath(nd) == os.path.abspath(x)
                                for x in (old_root if root_pair else "",)):
                    os.rmdir(nd)
            except Exception:
                pass
        if root_pair:
            new_root = root_pair[1]
            try:
                if new_root and os.path.isdir(new_root) and not os.listdir(new_root):
                    os.rmdir(new_root)
            except Exception:
                pass

    # 反向回写作品/季/集路径
    pairs = sorted(reverse.items(), key=lambda x: -len(x[0]))
    for iid in {int(r.get("item_id") or 0) for r in rows}:
        if iid <= 0:
            continue
        item = sdb.get_item(iid)
        if not item:
            continue
        new_root = item_roots.get(iid) or item.get("path") or ""
        for dst, src in pairs:
            if new_root == dst or new_root.startswith(dst + os.sep):
                new_root = src + new_root[len(dst):]
        seasons = item.get("seasons") or []
        for s in seasons:
            for ep in s.get("episodes") or []:
                p = ep.get("path") or ""
                for dst, src in pairs:
                    if p == dst or p.startswith(dst + os.sep):
                        p = src + p[len(dst):]
                        break
                ep["path"] = p
                ep["name"] = os.path.basename(p)
        sdb.update_item(iid, path=new_root, seasons_json=seasons)

    sdb.add_log(tid, "info" if failed == 0 else "warn", "undo",
                "撤销整理：回滚 %d，失败 %d，跳过 %d，改名生成的 NFO/图片 %d" % (
                    done, failed, skipped, gen_moved))
    return {"done": done, "failed": failed, "skipped": skipped,
            "files": gen_moved, "details": details}
