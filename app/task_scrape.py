"""转存/下载任务完成后的自动刮削。

规则（与主人确认）：
- 只重命名文件、写元信息，不新建/移动/整理目录；
- 只有「综艺」按刮削中心的综艺集文件模板二次改名；
- 勾选「追溯以往剧集」后，以本次最终落盘文件里最靠前的一集（最小季/集）为锚点，
  按 TMDB 季集结构往前取「含锚点共 N 集」，可跨季；
  本次落盘的所有剧集始终刮削，勾选追溯再额外往前扩展；
  没有视频的集也凭空生成 NFO；
  追溯到的旧集只更新 NFO，已有缩略图保留不重建，缺失时才补；
- 未勾选追溯时只处理本次文件，窗口外不动；
- 目标目录是季目录时，剧根是父级，并纳入同级的其他季目录；
- 手动编辑过的集（scrape_manual_marks 表）整集跳过，不覆盖 NFO/缩略图。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
import time
import uuid

from . import (db, media_probe, paths, scrape_nfo, scrape_nfo_cache,
               scrape_override, scrape_tmdb)
from . import scrape_rename as sr
from .media_parser import parse_media_name
from .scrape_scan import (_aired_from_name, _season_from_dir, _is_sample,
                          is_video)

CATEGORIES = ("movie", "tv", "anime", "variety")
CATEGORY_CN = {"movie": "电影", "tv": "剧集", "anime": "动漫", "variety": "综艺"}
_YEAR_RE = re.compile(r"^(?:19|20)\d{2}$")
_SEASON_TOKEN_RE = re.compile(
    r"(?i)(?:[\s._\-]*s\d{1,2}(?:e\d+)?|[\s._\-]*season[\s._\-]*\d{1,2}"
    r"|[\s._\-]*第\s*[0-9零〇一二两三四五六七八九十百]+\s*[季部])")


def kind_of(task: dict) -> str:
    cat = str(task.get("scrape_category") or "").strip().lower()
    ttype = str(task.get("task_type") or "").strip().lower()
    if ttype == "movie":
        return "movie"
    if cat in CATEGORIES:
        return cat
    return "variety" if ttype == "variety" else "tv"


def is_variety(task: dict) -> bool:
    return kind_of(task) == "variety"


def selected_season(task: dict):
    """任务手工指定匹配的 TMDB 季号；未启用刮削/自动识别返回 None。"""
    if kind_of(task) == "movie":
        return None
    if not int((task or {}).get("scrape_enabled") or 0):
        return None
    raw = (task or {}).get("scrape_season")
    if raw is None or raw == "":
        return None
    try:
        no = int(raw)
    except (TypeError, ValueError):
        return None
    return no if no >= 0 else None


def season_folder_name_for(task: dict, season_no: int,
                           base_fields: dict | None = None) -> str:
    """按刮削模板渲染指定季的季文件夹名（指定季时始终建季目录）。"""
    tpl = sr.load_templates()
    raw = tpl.get("season_folder") or "S{season:02}"
    fields = dict(base_fields or {
        "title": (task or {}).get("scrape_tmdb_title")
                 or (task or {}).get("name") or "",
        "year": str((task or {}).get("scrape_tmdb_year") or ""),
        "tmdbId": int((task or {}).get("scrape_tmdb_id") or 0),
    })
    fields["season"] = int(season_no)
    name = sr.safe_name(sr.render(raw, fields))
    return name or ("S%02d" % int(season_no))


def _entry_season(e: dict) -> int:
    """读取条目的本地季号；第 0 季（特别篇）不能被 `or 1` 吞掉。"""
    raw = (e or {}).get("season")
    if raw is None or raw == "":
        return 1
    try:
        return int(raw)
    except (TypeError, ValueError):
        return 1


def tmdb_configured() -> bool:
    try:
        from . import movie_meta
        return bool(str((movie_meta.get_settings() or {}).get("api_key")
                        or "").strip())
    except Exception:
        return False


def _trace_count(value) -> int:
    try:
        n = int(value or 10)
    except (TypeError, ValueError):
        n = 10
    return max(1, min(9999, n))


def _sel_season_value(value) -> int:
    """刮削匹配季：-1=自动识别；>=0=指定 TMDB 季号（0 为特别篇）。"""
    if value is None or value == "":
        return -1
    try:
        n = int(value)
    except (TypeError, ValueError):
        return -1
    return n if n >= 0 else -1


def validate(payload: dict, task_type: str = "series") -> dict:
    """校验并返回任务里的刮削字段（供转存/电影任务共用）。

    电影任务按文件单独刮削：每部电影在 movie_files 里带自己的 tmdb_id，
    任务级的 scrape_tmdb_id 只用于剧集/综艺/动漫。
    """
    cat = str(payload.get("scrape_category") or "").strip().lower()
    tid = int(payload.get("scrape_tmdb_id") or 0)
    if task_type == "movie":
        cat = "movie"
        files = payload.get("movie_files") or []
        if isinstance(files, str):
            try:
                files = json.loads(files or "[]")
            except Exception:
                files = []
        has_file_tmdb = any(
            isinstance(x, dict) and int(x.get("tmdb_id") or 0) > 0
            for x in (files or []))
        enabled = 1 if has_file_tmdb else 0
        tid = 0
        if enabled and not tmdb_configured():
            raise ValueError("请先在设置里配置 TMDB API Key，再启用刮削")
    else:
        enabled = 1 if payload.get("scrape_enabled") else 0
        if cat not in ("tv", "anime", "variety"):
            cat = "variety" if str(task_type or "").lower() == "variety" else "tv"
        if enabled:
            if not tmdb_configured():
                raise ValueError("请先在设置里配置 TMDB API Key，再启用刮削")
            if tid <= 0:
                raise ValueError("请先搜索并选定正确的 TMDB 条目")
    return {
        "scrape_enabled": enabled,
        "scrape_category": cat,
        "scrape_tmdb_id": tid,
        "scrape_tmdb_kind": str(payload.get("scrape_tmdb_kind")
                                or ("movie" if cat == "movie" else "tv")),
        "scrape_tmdb_title": str(payload.get("scrape_tmdb_title") or ""),
        "scrape_tmdb_year": str(payload.get("scrape_tmdb_year") or ""),
        "scrape_tmdb_poster": str(payload.get("scrape_tmdb_poster") or ""),
        "scrape_overwrite": 1,
        "scrape_thumb": 1,
        "scrape_trace": 1 if payload.get("scrape_trace") else 0,
        "scrape_trace_count": _trace_count(payload.get("scrape_trace_count")),
        "scrape_meta_id": int(payload.get("scrape_meta_id") or 0),
        "scrape_season": (_sel_season_value(payload.get("scrape_season"))
                          if task_type != "movie" else -1),
    }


def _scrape_meta_key(prefix: str, value) -> str:
    import hashlib
    h = hashlib.sha1(str(value or "").encode("utf-8")).hexdigest()[:12]
    return "%s-%s" % (prefix, h)


def ensure_task_scrape_meta(fields: dict) -> dict:
    """任务保存时兜底建立作品行并触发图片缓存：电影按文件、剧集按任务。

    匹配阶段就把图下到本地，执行时只复制；返回更新了 scrape_meta_id 的 fields。
    """
    if not isinstance(fields, dict):
        return fields
    try:
        from . import scrape_cache, scrape_meta
    except Exception:
        return fields
    drive = str(fields.get("drive") or "")
    source_id = str(fields.get("source_id") or "0")
    files = fields.get("movie_files") or []
    if isinstance(files, str):
        try:
            files = json.loads(files or "[]")
        except Exception:
            files = []
    if files:
        out = []
        for it in files:
            if not isinstance(it, dict):
                out.append(it)
                continue
            tid = int(it.get("tmdb_id") or 0)
            if tid <= 0:
                out.append(it)
                continue
            mid = int(it.get("scrape_meta_id") or 0)
            row = scrape_meta.get_by_id(mid) if mid else None
            if not row or int(row.get("tmdb_id") or 0) != tid:
                key = _scrape_meta_key(
                    "movie", it.get("id") or it.get("path") or it.get("name"))
                item = {
                    "path": "transfer:" + key, "kind": "movie",
                    "tmdb_id": tid,
                    "name": it.get("tmdb_title") or it.get("name") or "",
                    "year": it.get("tmdb_year") or "", "seasons": [],
                }
                try:
                    row = scrape_meta.sync(item, source_type="transfer",
                                           drive=drive, source_id=source_id)
                    it["scrape_meta_id"] = int((row or {}).get("id") or 0)
                except Exception:
                    row = None
            if row:
                scrape_cache.async_ensure(row.get("id"))
            out.append(it)
        fields["movie_files"] = out
        return fields
    tid = int(fields.get("scrape_tmdb_id") or 0)
    if tid <= 0:
        return fields
    mid = int(fields.get("scrape_meta_id") or 0)
    row = scrape_meta.get_by_id(mid) if mid else None
    if not row or int(row.get("tmdb_id") or 0) != tid:
        key = _scrape_meta_key(
            "tv", "%s|%s" % (tid, fields.get("name") or ""))
        item = {
            "path": "transfer:" + key, "kind": "tv", "tmdb_id": tid,
            "name": fields.get("scrape_tmdb_title") or fields.get("name") or "",
            "year": fields.get("scrape_tmdb_year") or "", "seasons": [],
        }
        try:
            row = scrape_meta.sync(item, source_type="transfer",
                                   drive=drive, source_id=source_id)
            fields["scrape_meta_id"] = int((row or {}).get("id") or 0)
        except Exception:
            row = None
    if row:
        scrape_cache.async_ensure(row.get("id"))
    return fields


# ---------------- 通用工具 ----------------

def _season_name(name: str) -> bool:
    return _season_from_dir(name) is not None or bool(_YEAR_RE.match(name or ""))


def _season_dir(task: dict) -> str:
    """任务勾选的季文件夹名（未勾选/非法时为空串）。"""
    try:
        from .transfer import season_folder_name
        return season_folder_name(task)
    except Exception:
        return ""


def _lang_dir(task: dict) -> str:
    """任务勾选的语种文件夹名（未勾选/非法时为空串）。"""
    try:
        from .transfer import lang_folder_name
        return lang_folder_name(task)
    except Exception:
        return ""


def _tv_base_fields(meta: dict, task: dict) -> dict:
    meta = meta or {}
    return {
        "title": meta.get("title") or task.get("name") or "",
        "originalTitle": meta.get("original_title") or "",
        "year": meta.get("year") or task.get("scrape_tmdb_year") or "",
        "tmdbId": meta.get("tmdb_id") or task.get("scrape_tmdb_id") or 0,
    }


def _movie_base_fields(meta: dict, fallback_title: str = "") -> dict:
    meta = meta or {}
    return {
        "title": meta.get("title") or fallback_title or "",
        "originalTitle": meta.get("original_title") or "",
        "year": meta.get("year") or "",
        "tmdbId": meta.get("tmdb_id") or 0,
    }


def _work_folder_name(cat: str, meta: dict, task: dict, tpl: dict) -> str:
    base = _tv_base_fields(meta, task)
    if cat == "variety":
        raw = tpl.get("variety_folder") or tpl.get("tv_folder") or "{title}"
    elif cat == "movie":
        raw = tpl.get("movie_folder") or "{title}"
    else:
        raw = tpl.get("tv_folder") or "{title}"
    try:
        name = sr.safe_name(sr.render(raw, base))
    except Exception:
        name = ""
    if not name:
        name = sr.safe_name(str(base.get("title") or task.get("name") or "未命名"))
    return name


def _task_folder(task: dict) -> str:
    """目标文件夹名（与 transfer.task_folder_name 一致，避免循环导入）。"""
    try:
        from .transfer import task_folder_name
        return task_folder_name(task)
    except Exception:
        return str(task.get("target_folder") or "").strip().strip("/")


def _prefix(name: str) -> str:
    """去掉季标记后的剧名前缀，用于判断同级目录是否同一部剧。"""
    t = _SEASON_TOKEN_RE.sub("", str(name or ""))
    t = re.sub(r"[\s._\-]+$", "", t)
    return t.strip().lower()


def _same_show(dir_name: str, target_name: str) -> bool:
    a, b = _prefix(dir_name), _prefix(target_name)
    if not b:
        # 目标目录本身就是「S02」这类纯季名，父级就是剧根
        return True
    if not a:
        return False
    return a == b or a.startswith(b) or b.startswith(a)


def _dir_seasons(names: list) -> dict:
    """把一组季目录名映射成季号；纯年份目录按升序排 1..n。"""
    out = {}
    year_names = sorted([n for n in names if _YEAR_RE.match(n)])
    year_map = {n: i + 1 for i, n in enumerate(year_names)}
    for n in names:
        no = _season_from_dir(n)
        if no is None and n in year_map:
            no = year_map[n]
        out[n] = no
    return out


_EXPLICIT_SE_RE = re.compile(r"(?i)(?<![A-Za-z0-9])S(\d{1,3})E(\d{1,5})(?!\d)")


def _parse_entry(name: str, season_hint=None, quality=True,
                 kind: str = "episode") -> dict:
    info = parse_media_name(name, kind=("variety" if kind == "variety"
                                        else "episode"))
    season = info.season if info.season is not None else season_hint
    ep = int(info.episode) if info.episode is not None else None
    if kind == "variety":
        # 综艺逻辑名常同时带 SxxEyy 和「第N期」（如 S01E03-...-第2期上）；
        # parse_media_name 在综艺模式下会用期号覆盖 episode（第2期 → 2），
        # 导致 S01E03 被错当成 E02。文件名里已有明确 SxxEyy 时以它为准。
        m = _EXPLICIT_SE_RE.search(name or "")
        if m:
            season = int(m.group(1))
            ep = int(m.group(2))
    if season is None:
        season = 1
    aired = _aired_from_name(name)
    if not aired and getattr(info, "date", None):
        d = str(info.date or "")
        if len(d) == 8 and d.isdigit():
            aired = "%s-%s-%s" % (d[:4], d[4:6], d[6:8])
    return {
        "season": int(season),
        "episode": ep,
        "aired": aired,
        "title": info.title or "",
        "part": (getattr(info, "part", "") or "") if kind == "variety" else "",
        "quality": (info.quality or "") if quality else "",
        "codec": (info.codec or "") if quality else "",
    }


def _stem(name: str) -> str:
    return os.path.splitext(os.path.basename(name or ""))[0]


def _ext(name: str) -> str:
    return os.path.splitext(os.path.basename(name or ""))[1]


def _read_name_map(raw) -> list:
    if isinstance(raw, list):
        return raw
    if isinstance(raw, str):
        try:
            x = json.loads(raw or "[]")
            return x if isinstance(x, list) else []
        except Exception:
            return []
    return []


def _map_orig_by_final(rows: list, items: list = None) -> dict:
    """最终名 → 源文件名。本次转存按顺序对应；旧文件没有映射。"""
    out = {}
    for i, r in enumerate(rows):
        final = str(r.get("final") or "")
        if not final and items and i < len(items):
            final = str(items[i].get("name") or "")
        if final:
            out[final] = str(r.get("orig") or "")
    return out


# ---------------- 本地站点 ----------------

class LocalSite:
    def __init__(self, target_path: str, show_root: str, dirs: list,
                 kind: str = "episode", final_root_path: str | None = None):
        self.target_path = target_path
        self.show_root = show_root
        self.dirs = dirs
        self.kind = "variety" if kind == "variety" else "episode"
        self.entries = []
        self.final_root_path = str(final_root_path or target_path)

    def ensure_dir(self, parent_ref, name: str) -> str:
        p = os.path.join(str(parent_ref or self.final_root_path), str(name))
        os.makedirs(p, exist_ok=True)
        return p

    def move_file(self, e: dict, dest_dir: str, new_name: str) -> bool:
        dest_dir = str(dest_dir)
        os.makedirs(dest_dir, exist_ok=True)
        dst = os.path.join(dest_dir, new_name)
        old_path = e.get("_actual_path") or e.get("path") or (
            os.path.join(str(e.get("parent") or ""),
                         str(e.get("name") or ""))
            if e.get("parent") else "")
        changed = False
        if e.get("exists") and old_path and \
                os.path.abspath(old_path) != os.path.abspath(dst):
            try:
                if os.path.exists(dst):
                    os.remove(dst)
            except OSError:
                pass
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.move(old_path, dst)
            changed = True
        e["path"] = dst
        e["_actual_path"] = dst
        e["parent"] = dest_dir
        e["name"] = new_name
        e["_actual_name"] = new_name
        return changed

    def scan(self):
        out = []
        for d, hint in self.dirs:
            if not os.path.isdir(d):
                continue
            for dirpath, dirnames, filenames in os.walk(d, followlinks=False):
                dirnames[:] = [x for x in dirnames
                               if not x.startswith(".") and x not in
                               ("@eaDir", "#recycle", "@Recycle", "lost+found")]
                for fn in filenames:
                    if not is_video(fn) or _is_sample(fn):
                        continue
                    p = os.path.join(dirpath, fn)
                    try:
                        size = os.path.getsize(p)
                    except OSError:
                        size = 0
                    e = {"name": fn, "path": p, "parent": dirpath,
                         "size": size, "id": "", "exists": True}
                    e.update(_parse_entry(fn, hint, kind=self.kind))
                    out.append(e)
        self.entries = out
        return out

    def add_new(self, items: list):
        for it in items or []:
            name = str(it.get("name") or "")
            if not name:
                continue
            hit = next((e for e in self.entries if e.get("name") == name), None)
            if hit:
                hit.setdefault("orig_name", it.get("orig_name") or "")
                hit.setdefault("movie_folder", it.get("movie_folder") or "")
                continue
            rel = str(it.get("rel_dir") or "").strip().strip("/")
            parent = (os.path.join(self.target_path, rel) if rel
                      else self.target_path)
            e = {"name": name, "path": os.path.join(parent, name),
                 "parent": parent, "size": int(it.get("size") or 0),
                 "id": "", "exists": False, "rel_dir": rel,
                 "orig_name": it.get("orig_name") or "",
                 "movie_folder": it.get("movie_folder") or ""}
            e.update(_parse_entry(name, _season_from_dir(
                os.path.basename(self.target_path.rstrip(os.sep))),
                kind=self.kind))
            self.entries.append(e)

    def rename(self, e, new_name):
        dst = os.path.join(e["parent"], new_name)
        if os.path.abspath(dst) == os.path.abspath(e["path"]):
            return
        if os.path.exists(dst):
            raise ValueError("目标已存在：" + new_name)
        try:
            os.replace(e["path"], dst)
        except OSError:
            shutil.move(e["path"], dst)
        e["name"] = new_name
        e["path"] = dst

    def rename_sidecar(self, parent, old_stem, new_stem):
        for suf in (".nfo", "-thumb.jpg", "-thumb.png"):
            old = os.path.join(parent, old_stem + suf)
            new = os.path.join(parent, new_stem + suf)
            if not os.path.exists(old) or os.path.exists(new):
                continue
            try:
                os.replace(old, new)
            except Exception:
                pass

    def write_text(self, parent, name, text, overwrite=True):
        os.makedirs(parent, exist_ok=True)
        p = os.path.join(parent, name)
        if os.path.exists(p) and not overwrite:
            return "skip"
        tmp = p + ".tmp-" + uuid.uuid4().hex[:6]
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, p)
        return "write"

    def write_image(self, parent, name, url, overwrite=True):
        p = os.path.join(parent, name)
        if os.path.exists(p) and not overwrite:
            return "skip"
        if not url:
            return "empty"
        os.makedirs(parent, exist_ok=True)
        tmp = p + ".tmp-" + uuid.uuid4().hex[:6]
        scrape_tmdb.download_image(url, tmp)
        os.replace(tmp, p)
        return "write"

    def write_image_file(self, parent, name, src, overwrite=True):
        p = os.path.join(parent, name)
        if os.path.exists(p) and not overwrite:
            return "skip"
        if not src or not os.path.isfile(src):
            return "empty"
        os.makedirs(parent, exist_ok=True)
        tmp = p + ".tmp-" + uuid.uuid4().hex[:6]
        shutil.copyfile(src, tmp)
        os.replace(tmp, p)
        return "write"

    def count_videos(self, parent):
        try:
            return sum(1 for f in os.listdir(parent)
                       if is_video(f) and os.path.isfile(os.path.join(parent, f)))
        except OSError:
            return 1

    def has_file(self, parent, name):
        """判断目录里是否已有同名文件（追溯旧集据此跳过缩略图重建）。"""
        try:
            return os.path.isfile(os.path.join(parent, name))
        except OSError:
            return False

    def close(self):
        pass


# ---------------- 网盘站点 ----------------

class CloudSite:
    def __init__(self, adapter, target_id: str, show_root_id: str,
                 dirs: list, run_id=0, kind: str = "episode",
                 final_root_id: str | None = None):
        self.adapter = adapter
        self.target_id = str(target_id or "0")
        self.show_root = str(show_root_id or "0")
        self.dirs = dirs
        self.kind = "variety" if kind == "variety" else "episode"
        self.entries = []
        self._cache = {}
        self._target_hint = None
        self.final_root_id = str(final_root_id or target_id or "0")
        self.tmp = os.path.join(str(paths.DATA_DIR), "scrape_tmp",
                                "task_%s_%s" % (run_id or "r",
                                                uuid.uuid4().hex[:6]))
        os.makedirs(self.tmp, exist_ok=True)

    def ensure_dir(self, parent_ref, name: str) -> str:
        parent = str(parent_ref or self.final_root_id or "0")
        for x in self._rows(parent):
            if x.get("is_dir") and str(x.get("name") or "") == name:
                return str(x.get("id") or "")
        did = str(self.adapter.mkdir(parent, name) or "")
        if not did:
            raise RuntimeError("创建目录失败：%s" % name)
        self._cache.pop(parent, None)
        self._cache.setdefault(parent, []).append(
            {"id": did, "name": name, "is_dir": True})
        return did

    def move_file(self, e: dict, dest_parent: str, new_name: str) -> bool:
        dest_parent = str(dest_parent or self.final_root_id or "0")
        fid = str(e.get("id") or "")
        if not fid:
            e["name"] = new_name
            e["parent"] = dest_parent
            return False
        old_parent = str(e.get("parent") or self.target_id or "0")
        actual = str(e.get("_actual_name") or e.get("name") or "")
        changed = False
        if dest_parent != old_parent:
            conflict = next(
                (x for x in self._rows(dest_parent)
                 if not x.get("is_dir")
                 and str(x.get("name") or "") == new_name
                 and str(x.get("id") or "") != fid), None)
            if conflict and conflict.get("id"):
                try:
                    self.adapter.delete([str(conflict["id"])], dest_parent)
                except Exception:
                    pass
                self._cache.pop(dest_parent, None)
            self.adapter.move([fid], dest_parent)
            old_clear = old_parent
            e["parent"] = dest_parent
            changed = True
            self._cache.pop(old_clear, None)
            self._cache.pop(dest_parent, None)
        if actual != new_name:
            conflict = next(
                (x for x in self._rows(dest_parent)
                 if not x.get("is_dir")
                 and str(x.get("name") or "") == new_name
                 and str(x.get("id") or "") != fid), None)
            if conflict and conflict.get("id"):
                try:
                    self.adapter.delete([str(conflict["id"])], dest_parent)
                except Exception:
                    pass
                self._cache.pop(dest_parent, None)
            self.adapter.rename(fid, new_name)
            changed = True
            self._cache.pop(dest_parent, None)
        e["name"] = new_name
        e["path"] = new_name
        e["_actual_name"] = new_name
        return changed

    def _rows(self, parent):
        key = str(parent or "0")
        if key not in self._cache:
            try:
                self._cache[key] = list(self.adapter.list_dir(key) or [])
            except Exception:
                # 失败不写缓存，避免一次抖动后整轮都看不到已有文件
                return []
        return self._cache[key]

    def _find(self, parent, name):
        for x in self._rows(parent):
            if str(x.get("name") or "") == name:
                return x
        return None

    def scan(self):
        from .scrape_cloud import walk_cloud
        out = []
        for did, hint in self.dirs:
            try:
                files, _dirs = walk_cloud(self.adapter, str(did))
            except Exception:
                files = []
            for f in files:
                e = {"name": f.get("name") or "", "path": f.get("path") or "",
                     "parent": str(f.get("parent_id") or did),
                     "size": int(f.get("size") or 0),
                     "id": str(f.get("id") or ""), "exists": True}
                e.update(_parse_entry(e["name"], hint, kind=self.kind))
                out.append(e)
        self.entries = out
        return out

    def add_new(self, items: list):
        hint = self._target_hint
        for it in items or []:
            name = str(it.get("name") or "")
            if not name:
                continue
            rel = str(it.get("rel_dir") or "").strip().strip("/")
            full = (rel + "/" + name) if rel else name
            if any(e.get("name") == name or e.get("path") == full
                   for e in self.entries):
                continue
            e = {"name": name, "path": full, "parent": self.target_id,
                 "size": int(it.get("size") or 0), "id": "",
                 "exists": False, "rel_dir": rel,
                 "orig_name": it.get("orig_name") or "",
                 "movie_folder": it.get("movie_folder") or ""}
            e.update(_parse_entry(name, hint, kind=self.kind))
            self.entries.append(e)

    def rename(self, e, new_name):
        if e["name"] == new_name:
            return
        old = self._find(e["parent"], new_name)
        if old:
            raise ValueError("目标已存在：" + new_name)
        self.adapter.rename(str(e["id"]), new_name)
        e["name"] = new_name
        self._cache.pop(str(e["parent"]), None)

    def rename_sidecar(self, parent, old_stem, new_stem):
        rows = self._rows(parent)
        names = {str(x.get("name") or "") for x in rows}
        for suf in (".nfo", "-thumb.jpg", "-thumb.png"):
            old = old_stem + suf
            new = new_stem + suf
            if old not in names or new in names:
                continue
            row = next((x for x in rows
                        if str(x.get("name") or "") == old), None)
            if row and row.get("id"):
                try:
                    self.adapter.rename(str(row.get("id")), new)
                except Exception:
                    pass
        self._cache.pop(str(parent), None)

    def _upload(self, parent, name, local, overwrite=True):
        old = self._find(parent, name)
        if old and not overwrite:
            return "skip"
        # 先以临时名上传，成功后再删旧、改名；上传失败时旧 NFO/海报原样保留。
        tmp_name = ".wb_tmp_%s_%s" % (uuid.uuid4().hex[:8], name)
        p_tmp = self._tmp_path(tmp_name)
        shutil.copyfile(local, p_tmp)
        new_id = ""
        bak = None
        try:
            new_id = str(self.adapter.upload(p_tmp, str(parent)) or "")
            self._cache.pop(str(parent), None)
            if old and old.get("id"):
                _old_id = str(old["id"])
                try:
                    self.adapter.rename(_old_id, ".wb_old_%s" % _old_id)
                    bak = _old_id
                except Exception as e:
                    raise RuntimeError("旧文件无法让位：%s" % e)
            if new_id:
                self.adapter.rename(new_id, name)
            else:
                row = self._find(parent, tmp_name)
                if not (row and row.get("id")):
                    raise RuntimeError("上传后未找到临时文件")
                self.adapter.rename(str(row["id"]), name)
            if bak:
                try:
                    self.adapter.delete([bak], parent)
                except Exception:
                    pass
            self._cache.pop(str(parent), None)
            return "write"
        except Exception:
            try:
                if new_id:
                    self.adapter.delete([new_id], parent)
            except Exception:
                pass
            if bak:
                try:
                    self.adapter.rename(bak, name)
                except Exception:
                    pass
            raise
        finally:
            try:
                os.remove(p_tmp)
            except Exception:
                pass
            self._cache.pop(str(parent), None)

    def _tmp_path(self, name):
        d = os.path.join(self.tmp, uuid.uuid4().hex[:8])
        os.makedirs(d, exist_ok=True)
        return os.path.join(d, name)

    def write_text(self, parent, name, text, overwrite=True):
        p = self._tmp_path(name)
        with open(p, "w", encoding="utf-8") as f:
            f.write(text)
        return self._upload(parent, name, p, overwrite)

    def write_image(self, parent, name, url, overwrite=True):
        if not url:
            return "empty"
        p = self._tmp_path(name)
        scrape_tmdb.download_image(url, p)
        return self._upload(parent, name, p, overwrite)

    def write_image_file(self, parent, name, src, overwrite=True):
        if not src or not os.path.isfile(src):
            return "empty"
        return self._upload(parent, name, src, overwrite)

    def count_videos(self, parent):
        return sum(1 for x in self._rows(parent)
                   if not x.get("is_dir") and is_video(str(x.get("name") or "")))

    def has_file(self, parent, name):
        """判断目录里是否已有同名文件（追溯旧集据此跳过缩略图重建）。"""
        return self._find(parent, name) is not None

    def close(self):
        shutil.rmtree(self.tmp, ignore_errors=True)


# ---------------- 站点构造 ----------------

def _local_site(target_path: str, kind: str = "episode") -> LocalSite:
    target_path = os.path.abspath(target_path)
    base = os.path.basename(target_path.rstrip(os.sep))
    parent = os.path.dirname(target_path.rstrip(os.sep))
    if _season_name(base):
        show_root = parent
        names = []
        try:
            names = [n for n in os.listdir(parent)
                     if os.path.isdir(os.path.join(parent, n))
                     and not n.startswith(".")]
        except OSError:
            names = []
        seasons = _dir_seasons(names)
        dirs = [(target_path, seasons.get(base))]
        for n in names:
            if n == base or seasons.get(n) is None or not _season_name(n):
                continue
            if not _same_show(n, base):
                continue
            dirs.append((os.path.join(parent, n), seasons.get(n)))
        return LocalSite(target_path, show_root, dirs, kind=kind)
    show_root = target_path
    subs = []
    try:
        subs = [n for n in os.listdir(target_path)
                if os.path.isdir(os.path.join(target_path, n))
                and not n.startswith(".") and _season_name(n)]
    except OSError:
        subs = []
    if subs:
        seasons = _dir_seasons(subs)
        dirs = [(os.path.join(target_path, n), seasons.get(n)) for n in subs]
    else:
        dirs = [(target_path, None)]
    return LocalSite(target_path, show_root, dirs, kind=kind)


def _cloud_site(adapter, target_id, show_root_id, target_name,
                parent_id, run_id=0, kind: str = "episode") -> CloudSite:
    target_id = str(target_id or "0")
    target_name = str(target_name or "")
    if _season_name(target_name):
        show_root = str(show_root_id or parent_id or "0")
        try:
            rows = list(adapter.list_dir(str(parent_id or "0")) or [])
        except Exception:
            rows = []
        names = [str(x.get("name") or "") for x in rows
                 if x.get("is_dir") and not str(x.get("name") or "").startswith(".")]
        seasons = _dir_seasons(names)
        dirs = [(target_id, seasons.get(target_name))]
        for x in rows:
            n = str(x.get("name") or "")
            if not x.get("is_dir") or n == target_name:
                continue
            if seasons.get(n) is None or not _season_name(n):
                continue
            if not _same_show(n, target_name):
                continue
            dirs.append((str(x.get("id") or ""), seasons.get(n)))
        site = CloudSite(adapter, target_id, show_root, dirs, run_id, kind=kind)
        site._target_hint = seasons.get(target_name)
        return site
    show_root = target_id
    try:
        rows = list(adapter.list_dir(target_id) or [])
    except Exception:
        rows = []
    subs = [str(x.get("name") or "") for x in rows
            if x.get("is_dir") and _season_name(str(x.get("name") or ""))
            and not str(x.get("name") or "").startswith(".")]
    if subs:
        seasons = _dir_seasons(subs)
        dirs = [(str(x.get("id") or ""), seasons.get(str(x.get("name") or "")))
                for x in rows if x.get("is_dir")
                and str(x.get("name") or "") in subs]
    else:
        dirs = [(target_id, None)]
    site = CloudSite(adapter, target_id, show_root, dirs, run_id, kind=kind)
    site._target_hint = None
    return site


# ---------------- 计划与执行 ----------------

def _load_meta(task: dict):
    tid = int(task.get("scrape_tmdb_id") or 0)
    if tid <= 0:
        raise ValueError("任务尚未绑定 TMDB")
    # 优先使用编辑元信息保存的匹配表记录
    try:
        from . import scrape_meta
        row = scrape_meta.get_by_id(task.get("scrape_meta_id") or 0)
        if row and int(row.get("tmdb_id") or 0) == tid:
            ov = row.get("override") or {}
            meta = scrape_meta.effective_meta(row.get("meta") or {}, ov)
            # 季/集编辑（含季海报 URL/本地上传）和旧 NFO 缓存都挂在 override 上
            meta["_override"] = ov
            meta["seasons_meta"] = row.get("seasons") or {}
            meta["episodes_meta"] = row.get("episodes") or {}
            ov_eps = (row.get("override") or {}).get("episodes") or {}
            for key, e in meta["episodes_meta"].items():
                oe = ov_eps.get(key) or {}
                for k in ("still_mode", "still_url", "still_local"):
                    if oe.get(k):
                        e[k] = oe[k]
            # 匹配阶段已把图片缓存到本地：执行时优先复制，不再请求 TMDB
            mid = int(row.get("id") or 0)
            images = row.get("images") or {}

            def _rel(name):
                return ("scrape_img/%d/%s" % (mid, name)
                        if mid and name else "")

            meta["_cache_id"] = mid
            meta["_images"] = images
            if images.get("poster") and not meta.get("poster_local"):
                meta["poster_local"] = _rel(images["poster"])
            if images.get("fanart") and not meta.get("fanart_local"):
                meta["fanart_local"] = _rel(images["fanart"])
            meta["_images_rel"] = {
                "poster": _rel(images.get("poster")),
                "fanart": _rel(images.get("fanart")),
                "seasons": {k: _rel(v) for k, v in
                            (images.get("seasons") or {}).items()},
                "episodes": {k: _rel(v) for k, v in
                             (images.get("episodes") or {}).items()},
            }
            return meta
    except Exception:
        pass
    if kind_of(task) == "movie":
        return scrape_tmdb.movie_meta(tid)
    meta = scrape_tmdb.tv_meta(tid)
    return meta


def _ep_still_flags(oe: dict, e: dict) -> dict:
    """集缩略图来源：把编辑里的 still_url/local 带到季集快照。

    apply_episode 保存时已保证 mode 与值一致，这里再校验一次，
    避免旧的 tmdb 模式残留 URL 被误用。
    """
    oe = oe or {}
    e = e or {}
    mode = str(oe.get("still_mode") or e.get("still_mode") or "").strip().lower()
    url = str(oe.get("still_url") or e.get("still_url") or "").strip()
    local = str(oe.get("still_local") or e.get("still_local") or "").strip()
    if mode == "url" and url:
        return {"still_mode": "url", "still_url": url, "still_local": ""}
    if mode == "local" and local:
        return {"still_mode": "local", "still_url": "", "still_local": local}
    return {"still_mode": "", "still_url": "", "still_local": ""}


def _season_metas(tmdb_id: int, seasons: set,
                  meta: dict | None = None, allow_fetch: bool = False) -> dict:
    """返回季详情。

    默认严格只读编辑元信息表里的季/集快照（缺数据留空，不联网）；
    追溯刮削时 allow_fetch=True，缺快照才现场请求 TMDB 季详情。
    """
    snaps = (meta or {}).get("seasons_meta") or {}
    epsnaps = (meta or {}).get("episodes_meta") or {}
    ov_all = (meta or {}).get("_override") or {}
    ov_s_all = ov_all.get("seasons") or {}
    ov_e_all = ov_all.get("episodes") or {}
    out = {}
    for no in sorted({int(x) for x in seasons if int(x) >= 0}):
        snap = snaps.get(str(no)) or {}
        ov_s = ov_s_all.get(str(no)) or {}
        eps = []
        for key, e in epsnaps.items():
            try:
                s_no, ep_no = key.split(":", 1)
                if int(s_no) != int(no):
                    continue
            except (TypeError, ValueError):
                continue
            oe = ov_e_all.get("%d:%d" % (int(no), int(ep_no))) or {}
            epd = {
                "episode": int(ep_no),
                "title": oe.get("title") or e.get("title") or "",
                "plot": oe.get("plot") or e.get("plot") or "",
                "aired": oe.get("aired") or e.get("aired") or "",
                "runtime": int(oe.get("runtime") or e.get("runtime") or 0),
                "rating": float(oe.get("rating") or e.get("rating") or 0),
                "still_path": e.get("still_path") or "",
            }
            epd.update(_ep_still_flags(oe, e))
            if not epd.get("still_local"):
                epd["still_local"] = ((meta or {}).get("_images_rel") or {}).get(
                    "episodes", {}).get("%d:%d" % (int(no), int(ep_no))) or ""
            eps.append(epd)
        if snap and (eps or snap.get("episodes_loaded")):
            eps.sort(key=lambda x: x["episode"])
            out[no] = {
                "season": int(no),
                "title": ov_s.get("title") or snap.get("title") or "",
                "plot": ov_s.get("plot") or snap.get("plot") or "",
                "poster_path": snap.get("poster_path") or "",
                "poster_local": ((meta or {}).get("_images_rel") or {}).get(
                    "seasons", {}).get(str(no)) or "",
                "episodes": eps,
            }
            continue
        if allow_fetch:
            # 追溯需要凭空生成没有视频的集：快照缺失时现场拉 TMDB 季详情
            try:
                sm = scrape_tmdb.season_meta_for(meta, int(no))
            except Exception as e:
                out[no] = {"episodes": [], "error": str(e)}
                continue
            eps2 = []
            for e in sm.get("episodes") or []:
                ep_no = int(e.get("episode") or 0)
                oe = ov_e_all.get("%d:%d" % (int(no), ep_no)) or {}
                epd = {
                    "episode": ep_no,
                    "title": oe.get("title") or e.get("title") or "",
                    "plot": oe.get("plot") or e.get("plot") or "",
                    "aired": oe.get("aired") or e.get("aired") or "",
                    "runtime": int(oe.get("runtime") or e.get("runtime") or 0),
                    "rating": float(oe.get("rating") or e.get("rating") or 0),
                    "still_path": e.get("still_path") or "",
                }
                epd.update(_ep_still_flags(oe, e))
                if not epd.get("still_local"):
                    epd["still_local"] = ((meta or {}).get("_images_rel") or {}).get(
                        "episodes", {}).get("%d:%d" % (int(no), ep_no)) or ""
                eps2.append(epd)
            eps2.sort(key=lambda x: x["episode"])
            out[no] = {
                "season": int(no),
                "title": ov_s.get("title") or sm.get("title") or "",
                "plot": ov_s.get("plot") or sm.get("plot") or "",
                "poster_path": sm.get("poster_path") or "",
                "poster_local": ((meta or {}).get("_images_rel") or {}).get(
                    "seasons", {}).get(str(no)) or "",
                "episodes": eps2,
            }
            continue
        # 严格只读表：缺快照不再现场请求 TMDB，交由匹配阶段/预览补全
        out[no] = {"episodes": []}
    return out


_EP_PART_TITLE_RE = re.compile(
    r"第\s*\d{1,4}\s*期\s*[（(\[【]?\s*([上中下])")


def _episode_title_part(title) -> str:
    m = _EP_PART_TITLE_RE.search(str(title or ""))
    return m.group(1) if m else ""


def _resolve_dates(entries: list, metas: dict, smap: dict, log,
                   override_by_air: bool = False) -> int:
    """把只有播出日期的集按 TMDB 日期就近补季集号。

    override_by_air=True（综艺）：即使解析出了「第N期」集号，只要有播出日期
    且与 TMDB 某集日期精确一致，就以 TMDB 播出日期匹配的集号为准，
    避免把上/下两期映射到同一集；精确匹配不到时保留原集号。
    同一播出日期有多集（上/中/下同天播出）时，优先按文件名分段匹配
    TMDB 集标题里的 上/中/下。
    """
    n = 0
    for e in entries:
        has_episode = e.get("episode") is not None
        if not e.get("aired"):
            continue
        if has_episode and not override_by_air:
            continue
        no = _entry_season(e)
        sno = int(smap.get(no, no))
        sm = metas.get(sno) or {}
        eps = sm.get("episodes") or []
        if not eps:
            continue
        want = str(e.get("aired") or "")
        part = str(e.get("part") or "")

        def _diff(x):
            d = str(x.get("aired") or "")
            if not d:
                return 9999
            try:
                return abs((time.mktime(time.strptime(d, "%Y-%m-%d"))
                            - time.mktime(time.strptime(want, "%Y-%m-%d")))
                           / 86400)
            except Exception:
                return 9999

        def _pick(cands):
            if not cands:
                return None
            if part:
                matched = [x for x in cands
                           if _episode_title_part(x.get("title")) == part]
                if matched:
                    return min(matched, key=_diff)
            return min(cands, key=_diff)

        exact_cands = [x for x in eps
                       if str(x.get("aired") or "") == want]
        exact = None
        if part and exact_cands:
            exact = next((x for x in exact_cands
                          if _episode_title_part(x.get("title")) == part), None)
            if exact is None:
                # 同日期没有同分段：在附近 3 天内找同分段的 TMDB 集
                near = [x for x in eps
                        if _episode_title_part(x.get("title")) == part
                        and _diff(x) <= 3]
                exact = min(near, key=_diff) if near else None
            if exact is None:
                exact = min(exact_cands, key=_diff)
        elif exact_cands:
            exact = min(exact_cands, key=_diff)
        if not exact:
            if has_episode:
                # 已由「第N期」/ SxxEyy 得到集号：只接受精确日期匹配，不做就近覆盖
                continue
            near = [x for x in eps if _diff(x) <= 14]
            exact = _pick(near)
        if not exact:
            log("warn", "scrape",
                "按日期未匹配到 TMDB 集：%s（%s）" % (e.get("name"), want))
            continue
        new_ep = int(exact.get("episode") or 0) or None
        if new_ep:
            e["episode"] = new_ep
            n += 1
    return n


# 转存表单示例/预览用：会话期内按 TMDB 条目缓存在线 meta，避免每次输入都请求网络
_PREVIEW_META_CACHE: dict = {}
_PREVIEW_META_TTL = 300.0


def _preview_task_meta(task: dict) -> dict:
    tid = int(task.get("scrape_tmdb_id") or 0)
    mid = int(task.get("scrape_meta_id") or 0)
    fallback = {
        "tmdb_id": tid,
        "title": str(task.get("scrape_tmdb_title") or task.get("name") or ""),
        "year": str(task.get("scrape_tmdb_year") or ""),
        "original_title": "",
        "_override": {},
        "seasons_meta": {},
        "episodes_meta": {},
    }
    if tid <= 0:
        return fallback
    key = (tid, mid)
    now = time.time()
    if mid <= 0:
        hit = _PREVIEW_META_CACHE.get(key)
        if hit and now - hit[0] < _PREVIEW_META_TTL:
            return hit[1]
    try:
        meta = _load_meta(task)
    except Exception:
        return fallback
    if not isinstance(meta, dict):
        return fallback
    if mid <= 0:
        if len(_PREVIEW_META_CACHE) >= 64:
            for k, _v in sorted(_PREVIEW_META_CACHE.items(),
                                key=lambda kv: kv[1][0])[:32]:
                _PREVIEW_META_CACHE.pop(k, None)
        _PREVIEW_META_CACHE[key] = (now, meta)
    return meta


def preview_scrape_names(task: dict, entries: list) -> dict:
    """预估自动刮削后的最终落盘文件名/相对目录，供转存表单示例与预览展示。

    与 _plan_site 保持一致：使用刮削中心模板、TMDB 季集信息；
    综艺 `{date}` 优先级「集标题内嵌日期 > 手动编辑 > 文件名日期 > TMDB 播出日期」。
    entries: [{"name": 原名, "logical": 转存重命名后的逻辑名(可选),
               "parents": [父目录...]}]；返回同序 items，
    每项 {"scrape_name": 最终文件名或空串, "scrape_rel_dir": 相对保存根目录}。
    匹配不到 TMDB 集时 scrape_name 为空，调用方回退原逻辑。
    """
    if not int((task or {}).get("scrape_enabled") or 0):
        return {"ok": False, "items": []}
    cat = kind_of(task)
    if cat == "movie":
        return {"ok": False, "items": []}
    entries = list(entries or [])
    out = [{"scrape_name": "", "scrape_rel_dir": ""} for _ in entries]
    if not entries:
        return {"ok": True, "items": out}
    tpl = sr.load_templates()
    meta = _preview_task_meta(task)
    tid = int(meta.get("tmdb_id") or task.get("scrape_tmdb_id") or 0)
    if tid <= 0:
        return {"ok": True, "items": out}
    ov_all = (meta or {}).get("_override") or {}
    sel_season = selected_season(task)
    parsed = []
    for idx, it in enumerate(entries):
        name = str((it or {}).get("name") or "")
        if not name:
            continue
        # 与执行端一致：刮削识别使用转存映射表里的逻辑文件名（转存重命名结果）
        parse_name = str((it or {}).get("logical") or name)
        parents = [str(x) for x in ((it or {}).get("parents") or []) if x]
        hint = None
        for p in reversed(parents):
            s = _season_from_dir(p)
            if s is not None:
                hint = s
                break
        e = _parse_entry(parse_name, hint,
                         kind=("variety" if cat == "variety" else "episode"))
        if sel_season is not None:
            e["season"] = int(sel_season)
        e["_preview_idx"] = idx
        e["_preview_name"] = name
        parsed.append(e)
    if not parsed:
        return {"ok": True, "items": out}
    local_nos = sorted({_entry_season(e) for e in parsed})
    smap = ({} if sel_season is not None else scrape_tmdb.season_map_for(
        task.get("name") or meta.get("title") or "", meta, local_nos))
    need = {int(smap.get(no, no)) for no in local_nos}
    try:
        metas = _season_metas(tid, need, meta, allow_fetch=True)
    except Exception:
        metas = {}
    if metas:
        try:
            _resolve_dates(parsed, metas, smap, lambda *a, **k: None,
                           override_by_air=(cat == "variety"))
        except Exception:
            pass
    season_snos = sorted({
        int(smap.get(_entry_season(e), _entry_season(e)))
        for e in parsed if e.get("episode") is not None})
    multi_season = len(season_snos) > 1
    season_scope = bool(multi_season or sel_season is not None
                        or int(task.get("season_folder_enabled") or 0))
    base_fields = _tv_base_fields(meta, task)
    work_name = _work_folder_name(cat, meta, task, tpl)
    lang_name = _lang_dir(task)
    ep_tpl = (tpl.get("variety_episode") or tpl.get("episode_file") or ""
              if cat == "variety" else (tpl.get("episode_file") or ""))
    for e in parsed:
        idx = int(e.pop("_preview_idx"))
        orig_name = e.pop("_preview_name")
        if not e.get("episode"):
            continue
        no = _entry_season(e)
        sno = int(smap.get(no, no))
        ep_no = int(e.get("episode") or 0)
        eps = (metas.get(sno) or {}).get("episodes") or []
        epmeta = next((x for x in eps
                       if int(x.get("episode") or 0) == int(ep_no)), None)
        if epmeta is None:
            continue
        raw_title = (epmeta or {}).get("title") or (
            "" if cat == "variety" else (e.get("title") or ""))
        title = raw_title
        title_date = ""
        if cat == "variety":
            title, title_date = sr.split_title_date(raw_title)
        ep_key = "%d:%d" % (sno, ep_no)
        oe_ep = (ov_all.get("episodes") or {}).get(ep_key) or {}
        manual_aired = sr.air_date_ymd(oe_ep.get("aired"))
        file_aired = sr.air_date_ymd(e.get("aired"))
        tmdb_aired = sr.air_date_ymd((epmeta or {}).get("aired"))
        date_val = manual_aired or file_aired or tmdb_aired
        fields = {
            "title": meta.get("title") or task.get("name") or "",
            "originalTitle": meta.get("original_title") or "",
            "year": meta.get("year") or task.get("scrape_tmdb_year") or "",
            "tmdbId": tid,
            "season": sno, "episode": ep_no,
            "episodeTitle": title,
            "quality": e.get("quality") or "",
            "codec": e.get("codec") or "",
        }
        if cat == "variety":
            fields["date"] = title_date or date_val
        new_stem = sr.safe_name(sr.render(ep_tpl, fields))
        if not new_stem:
            new_stem = sr.safe_name("%s - S%02dE%02d" % (
                meta.get("title") or task.get("name") or "未命名",
                int(sno), int(ep_no)))
        parts = [work_name] if work_name else []
        if lang_name:
            parts.append(lang_name)
        if season_scope:
            sname = season_folder_name_for(task, sno, base_fields)
            if sname:
                parts.append(sname)
        _, ext = os.path.splitext(orig_name)
        out[idx] = {
            "scrape_name": new_stem + ext,
            "scrape_rel_dir": "/".join([p for p in parts if p]),
        }
    return {"ok": True, "items": out}


def _write_site_image(site, parent, name, meta: dict, kind: str,
                      size: str, overwrite=True):
    """按配图来源写图片：TMDB 下载 / 用户 URL / 本地上传。"""
    mode, val = scrape_override.image_source(meta, kind)
    if mode == "local":
        src = scrape_override.local_path(val)
        if src:
            return site.write_image_file(parent, name, src, overwrite)
        # 本地缓存被清掉：回退 TMDB 原图，不让整批生成失败
        mode, val = "tmdb", meta.get(kind + "_path")
    if mode == "url":
        return site.write_image(parent, name, val, overwrite)
    return site.write_image(
        parent, name,
        scrape_tmdb.image_url(meta.get(kind + "_path"), size), overwrite)


def _fmt_date_like(aired: str, sample: str) -> str:
    """按锚点文件名的日期分隔符格式化 TMDB 播出日期（2026-11-22）。"""
    s = str(aired or "")
    m = re.search(r"20\d{2}([.\-_年])\d{1,2}(?:[.\-_月])\d{1,2}",
                  str(sample or ""))
    if not m or len(s.split("-")) != 3:
        return s
    return m.group(1).join(s.split("-"))


def _trace_stem(anchor_name: str, no: int, ep: int, fallback: str = "",
                aired: str = "") -> str:
    """按锚点最终文件名生成追溯集的视频主名（用于 NFO 文件名）。

    日期类综艺优先替换锚点名里的日期；普通剧集替换 SxxEyy；
    都没有时退回「剧名 - SxxEyy」。
    """
    stem = _stem(anchor_name)
    if aired:
        new = re.sub(r"20\d{2}[.\-_年]\d{1,2}[.\-_月]\d{1,2}",
                     _fmt_date_like(aired, stem), stem, count=1)
        if new != stem:
            return new
        new = re.sub(r"20\d{6}", aired.replace("-", ""), stem, count=1)
        if new != stem:
            return new
    target = "S%02dE%02d" % (int(no), int(ep))
    out = re.sub(r"(?i)S\d{1,3}E\d{1,5}", target, stem)
    if out != stem:
        return out
    base = str(fallback or "").strip()
    return (base + " - " + target) if base else target


def _trace_parent(site, no: int, force_dir: bool = False):
    """追溯要写入的季目录；不存在时自动创建并登记到 site.dirs。

    force_dir=True（跨季追溯）时，第一季也建 S01 目录，不写剧根。
    """
    no = int(no)
    for did, s_no in site.dirs:
        if s_no is not None and int(s_no) == no:
            return did
    # 目标目录本身就是剧根时，第一季直接写剧根，不额外建 S01
    if no == 1 and not force_dir and \
            not getattr(site, "_force_season_dir", False):
        for did, s_no in site.dirs:
            if s_no is None and str(did) == str(site.show_root):
                return did
    fn = getattr(site, "_season_dir_name", None)
    try:
        name = fn(no) if fn else ("S%02d" % no)
    except Exception:
        name = "S%02d" % no
    if isinstance(site, LocalSite):
        parent = os.path.join(site.show_root, name)
        os.makedirs(parent, exist_ok=True)
        site.dirs.append((parent, no))
        return parent
    parent = str(site.show_root or site.target_id or "0")
    try:
        for x in site.adapter.list_dir(parent):
            if x.get("is_dir") and str(x.get("name") or "") == name:
                did = str(x.get("id") or "")
                site.dirs.append((did, no))
                return did
        did = str(site.adapter.mkdir(parent, name))
        site.dirs.append((did, no))
        site._cache.pop(parent, None)
        return did
    except Exception as e:
        raise RuntimeError("创建季目录失败：%s" % e)


def _plan_site(site, meta: dict, task: dict, run_id: int, log,
               items: list = None, name_map: list = None,
               header: str = "网盘", should_cancel=None,
               meta_dir_id: str = "") -> dict:
    """通用：扫描 → 按勾选追溯 → 综艺改名 → 写 NFO/图片。

    meta_dir_id 非空时，NFO/图片写到该目录（合并任务写到最终网盘目录），
    视频改名仍作用在 site 实际扫描的目录。
    """
    cat = kind_of(task)
    meta_parent = str(meta_dir_id or "")
    # 覆盖已有 NFO / 生成集缩略图已固定开启，界面不再提供关闭入口
    overwrite = True
    thumb = True
    tpl = sr.load_templates()
    # 运行日志里的作品名，与刮削中心保持一致（TMDB 标题优先）
    label = str((meta or {}).get("title") or task.get("name") or header)
    # 旧版编辑弹窗留下的 NFO 缓存：有就优先用（与刮削中心一致）
    cache = None
    try:
        cache = scrape_nfo_cache.from_item(
            {"override": (meta or {}).get("_override") or {}}, meta or {})
    except Exception:
        cache = None
    log("info", "scrape", "%s：扫描目标目录…" % header)
    entries = site.scan()
    if not entries and not items:
        log("warn", "scrape", "%s：目标目录没有找到视频文件" % header)
        return {"site": header, "scanned": 0, "window": [], "renamed": [],
                "files": 0, "failed": [], "skipped": "没有视频"}

    # 本次转存/下载的后台映射表：实际文件名 → 映射表最终文件名。
    # 刮削识别统一用映射表最终名，不再回退解析源文件名。
    map_by_id, map_by_name = {}, {}
    for row in (name_map or []):
        if not isinstance(row, dict):
            continue
        logical = str(row.get("logical") or row.get("mapped")
                      or row.get("final") or row.get("task") or "")
        if not logical:
            continue
        if row.get("id"):
            map_by_id[str(row.get("id"))] = logical
        for key in ("actual", "orig"):
            val = str(row.get(key) or "")
            if val:
                map_by_name.setdefault(val, []).append(logical)
    for e in entries:
        e.setdefault("_actual_name", e.get("name") or "")
        logical = map_by_id.get(str(e.get("id") or ""))
        if not logical:
            lst = map_by_name.get(str(e.get("name") or ""))
            if lst:
                logical = lst.pop(0)
        if logical and logical != e.get("name"):
            e["_actual_name"] = e.get("name") or ""
            e["_actual_path"] = e.get("path") or ""
            e["name"] = logical
            e["path"] = logical
            e.update(_parse_entry(logical, None, kind=site.kind))
        elif logical:
            e["name"] = logical
    if items:
        site.add_new(items)
        entries = site.entries
    if not entries:
        log("warn", "scrape", "%s：目标目录没有找到视频文件" % header)
        return {"site": header, "scanned": 0, "window": [], "renamed": [],
                "files": 0, "failed": [], "skipped": "没有视频"}

    scanned_total = len(entries)
    current_names = {str(it.get("name") or "") for it in (items or [])
                     if it.get("name")}
    # 任务手工指定了 TMDB 季：本次转存的视频统一按该季匹配，
    # 文件 Sxx 与季目录也改用该季号；目标目录里其它季已有文件不改。
    sel_season = selected_season(task)
    if sel_season is not None:
        targets = ([e for e in entries
                    if str(e.get("name") or "") in current_names]
                   if current_names else [])
        if not targets:
            targets = entries
        for e in targets:
            e["season"] = int(sel_season)
        log("info", "scrape", "%s：指定匹配 TMDB S%02d（%s）"
            % (header, int(sel_season),
               "特别篇" if int(sel_season) == 0 else "第 %d 季" % int(sel_season)))
    # 追溯以往集数：默认不勾选；勾选后以本次最终落盘文件的最后一集为锚点，
    # 按 TMDB 季集结构往前取「含锚点共 N 集」，没有视频的集也生成 NFO。
    trace = (cat != "movie" and bool(int(task.get("scrape_trace") or 0)))
    try:
        trace_count = int(task.get("scrape_trace_count") or 10)
    except Exception:
        trace_count = 10
    trace_count = max(1, min(9999, trace_count))
    tmdb_id = int(meta.get("tmdb_id") or 0)
    # 手动编辑标记：按 TMDB 作品一次查表，循环内内存判断，不读 NFO
    manual_marks = db.scrape_manual_mark_set(tmdb_id) if tmdb_id else set()
    local_nos = sorted({_entry_season(e) for e in entries})
    # 最终目录：保存根 / 作品文件夹 / [语种文件夹] / [季文件夹] / 文件
    base_fields = _tv_base_fields(meta, task)
    work_name = _work_folder_name(cat, meta, task, tpl)
    lang_name = _lang_dir(task)
    final_root_ref = (getattr(site, "final_root_id", None)
                      if isinstance(site, CloudSite)
                      else getattr(site, "final_root_path", None)) \
        or (site.target_id if isinstance(site, CloudSite) else site.target_path)
    work_ref = site.ensure_dir(final_root_ref, work_name) if work_name \
        else final_root_ref
    scope_ref = site.ensure_dir(work_ref, lang_name) if lang_name else work_ref
    site._final_root_ref = final_root_ref
    site._work_ref = work_ref
    site._scope_ref = scope_ref
    site._work_rel = work_name
    site.show_root = scope_ref

    def _season_dir_name(sno):
        return season_folder_name_for(task, int(sno), base_fields)

    site._season_dir_name = _season_dir_name
    site._force_season_dir = bool(int(task.get("season_folder_enabled") or 0))
    # 转存/下载任务匹配时还不知道季集：扫描到实际季号后补 TMDB 季集并缓存图片，
    # 之后的生成直接用本地缓存。电影在 _plan_movie_site 里处理。
    if (cat != "movie" and local_nos
            and int(task.get("scrape_meta_id") or 0) > 0):
        try:
            from . import scrape_cache, scrape_meta
            row = scrape_meta.get_by_id(task.get("scrape_meta_id"))
            if row and int(row.get("tmdb_id") or 0) == tmdb_id:
                row = scrape_meta.ensure_episodes(
                    {"path": row.get("path") or "", "kind": "tv",
                     "tmdb_id": tmdb_id, "name": row.get("name") or "",
                     "seasons": [{"season": n} for n in local_nos],
                     "source_type": row.get("source_type") or "local",
                     "drive": row.get("drive") or "",
                     "source_id": row.get("source_id") or "0"},
                    row.get("source_type") or "local",
                    row.get("drive") or "", row.get("source_id") or "0")
                if row:
                    scrape_cache.ensure(row)
                    meta = _load_meta(task)
                    cache = None
        except Exception as ex:
            log("warn", "scrape",
                "%s：补齐季集图片失败：%s" % (header, ex))
    smap = ({} if sel_season is not None else
            scrape_tmdb.season_map_for(
                task.get("name") or meta.get("title") or "", meta, local_nos))
    # TMDB 季号 → 本地季号（编辑弹窗的季键可能是本地季号）
    sno_to_no = {}
    for no in local_nos:
        sno_to_no.setdefault(int(smap.get(no, no)), no)

    anchor = None
    if trace:
        cur_all = [e for e in entries if e.get("name") in current_names]
        # 日期类综艺：先用 TMDB 播出日期把日期补成季集号，再选锚点
        if any(e.get("episode") is None and e.get("aired") for e in cur_all):
            need0 = {int(smap.get(_entry_season(e),
                                  _entry_season(e)))
                     for e in cur_all if e.get("episode") is None}
            try:
                metas0 = _season_metas(tmdb_id, need0, meta,
                                       allow_fetch=True)
                _resolve_dates(cur_all, metas0, smap, log,
                               override_by_air=(cat == "variety"))
            except Exception as ex:
                log("warn", "scrape",
                    "%s：日期类集号补全失败：%s" % (header, ex))
        cur = [e for e in cur_all if e.get("episode") is not None]
        if cur:
            # 锚点取本次最终落盘文件里最靠前的一集（最小季/集）
            anchor = min(cur, key=lambda e: (_entry_season(e),
                                             int(e.get("episode") or 0)))
        if anchor is None:
            log("warn", "scrape",
                "%s：无法识别本次落盘文件的季集号，跳过更新" % header)
            trace = False
    if not trace:
        entries = [e for e in entries if e.get("name") in current_names]
        if not entries:
            log("info", "scrape",
                "%s：本次没有新文件，不更新过往集" % header)
        else:
            log("info", "scrape",
                "%s：仅处理本次文件 %d 个（未勾选更新）"
                % (header, len(entries)))

    trace_keys = []
    trace_set = set()
    if trace and anchor is not None:
        anchor_no = _entry_season(anchor)
        anchor_sno = int(smap.get(anchor_no, anchor_no))
        anchor_ep = int(anchor.get("episode") or 0)
        s, e = anchor_sno, anchor_ep
        remain = trace_count
        first_sm = _season_metas(tmdb_id, {anchor_sno}, meta,
                                 allow_fetch=True).get(anchor_sno) or {}
        first_eps = sorted({int(x.get("episode") or 0)
                            for x in (first_sm.get("episodes") or [])
                            if x.get("episode")})
        if first_sm.get("error"):
            log("warn", "scrape",
                "%s：TMDB 季数据拉取失败，跳过更新：%s"
                % (header, first_sm.get("error")))
            trace = False
            entries = [e for e in entries if e.get("name") in current_names]
        elif anchor_ep not in first_eps:
            log("warn", "scrape",
                "%s：本次落盘 S%02dE%02d 不在 TMDB 对应季中，跳过更新"
                % (header, anchor_no, anchor_ep))
            trace = False
            # 锚点无效：退回只处理本次文件
            entries = [e for e in entries if e.get("name") in current_names]
        else:
            eps = first_eps
            idx = eps.index(anchor_ep)
            min_s = 0 if anchor_sno == 0 else 1
            while remain > 0 and s >= min_s:
                trace_keys.append((s, eps[idx]))
                remain -= 1
                idx -= 1
                if idx < 0:
                    s -= 1
                    if s < min_s:
                        break
                    sm = _season_metas(tmdb_id, {s}, meta,
                                       allow_fetch=True).get(s) or {}
                    eps = sorted({int(x.get("episode") or 0)
                                  for x in (sm.get("episodes") or [])
                                  if x.get("episode")})
                    if not eps:
                        log("warn", "scrape",
                            "%s：TMDB S%02d 集数据缺失，更新提前结束"
                            % (header, s))
                        break
                    idx = len(eps) - 1
            trace_keys.reverse()

    need = {int(smap.get(x, x)) for x in local_nos}
    if trace_keys:
        need |= {int(s) for s, _ in trace_keys}
    metas = _season_metas(tmdb_id, need, meta, allow_fetch=trace)

    if trace_keys:
        anchor_name = anchor.get("name") or ""
        trace_nos = {int(sno_to_no.get(s, s)) for s, _ in trace_keys}
        for sno, ep in trace_keys:
            no = int(sno_to_no.get(sno, sno))
            hit = next((x for x in entries
                        if _entry_season(x) == no
                        and int(x.get("episode") or 0) == ep), None)
            trace_set.add((no, int(ep)))
            if hit is not None:
                continue
            try:
                parent = _trace_parent(site, no,
                                       force_dir=(len(trace_nos) > 1))
            except Exception as ex:
                log("warn", "scrape",
                    "%s：创建 S%02d 目录失败，跳过该季：%s"
                    % (header, no, ex))
                continue
            epm = next((x for x in (metas.get(sno) or {}).get("episodes") or []
                        if int(x.get("episode") or 0) == int(ep)), None)
            aired = str((epm or {}).get("aired") or "")
            entries.append({
                "name": _trace_stem(anchor_name, no, int(ep), label, aired)
                        + ".mkv",
                "path": "", "parent": parent, "size": 0, "id": "",
                "exists": False, "season": no, "episode": int(ep),
                "aired": aired, "title": "", "quality": "", "codec": "",
            })

    # 识别一律使用后台映射表最终文件名，不再回退解析原文件名
    mapped = _resolve_dates(entries, metas, smap, log,
                            override_by_air=(cat == "variety"))
    if mapped:
        log("info", "scrape", "%s：按播出日期补集号 %d 个" % (header, mapped))

    keys = sorted({(_entry_season(e), int(e.get("episode") or 0))
                   for e in entries if e.get("episode")})
    if not keys:
        log("warn", "scrape", "%s：没有解析出季集号，跳过集级元信息" % header)
        keys = []
    season_snos = sorted({int(smap.get(_entry_season(e),
                                       _entry_season(e)))
                          for e in entries if e.get("episode") is not None})
    multi_season = len(season_snos) > 1
    season_scope = bool(multi_season
                        or sel_season is not None
                        or int(task.get("season_folder_enabled") or 0))
    site._force_season_dir = season_scope
    season_dest_cache = {}

    def _season_dest(sno):
        sno = int(sno)
        if sno in season_dest_cache:
            return season_dest_cache[sno]
        need_dir = bool(multi_season or sel_season is not None
                        or int(task.get("season_folder_enabled") or 0))
        parts = [work_name] + ([lang_name] if lang_name else [])
        if need_dir:
            sname = site._season_dir_name(sno)
            ref = site.ensure_dir(scope_ref, sname)
            parts.append(sname)
        else:
            ref = scope_ref
        rel = "/".join([p for p in parts if p])
        season_dest_cache[sno] = (ref, rel)
        return ref, rel

    current_keys = {(_entry_season(e), int(e.get("episode") or 0))
                    for e in entries
                    if e.get("name") in current_names and e.get("episode")}
    if trace:
        window = current_keys | trace_set
        if trace_keys:
            first_sno, first_ep = trace_keys[0]
            last_sno, last_ep = trace_keys[-1]
            first_no = int(sno_to_no.get(first_sno, first_sno))
            last_no = int(sno_to_no.get(last_sno, last_sno))
            log("info", "scrape",
                "%s：本次文件 %d 集；更新 %d 集（S%02dE%02d ~ S%02dE%02d）"
                % (header, len(current_keys), len(trace_keys),
                   first_no, first_ep, last_no, last_ep))
    else:
        window = set(keys)

    renamed, files, failed = [], 0, []
    touched = []
    trace_files = []   # 追溯更新过 NFO 的旧集本地路径，供重建飞牛条目
    season_ok, season_fail = {}, {}
    season_dirs = {}   # TMDB 季号 → 该季集所在目录

    def _stop_result():
        """用户停止任务：返回已完成部分，交给上层标记 stopped。"""
        log("warn", "scrape", "%s：任务已停止，中断刮削" % header)
        return {"site": header, "scanned": scanned_total, "trace": bool(trace),
                "window": [], "renamed": renamed, "touched": touched,
                "files": files, "failed": failed, "works": 1,
                "works_ok": 0, "works_failed": 0, "cancelled": True,
                "trace_files": trace_files}

    ov_all = (meta or {}).get("_override") or {}
    del_seasons = set()
    for x in (ov_all.get("deleted_seasons") or []):
        try:
            del_seasons.add(int(x))
        except (TypeError, ValueError):
            continue
    season_del_logged = set()

    for e in entries:
        if should_cancel and should_cancel():
            return _stop_result()
        key = (_entry_season(e), int(e.get("episode") or 0))
        if not keys or key not in window or not e.get("episode"):
            continue
        no = _entry_season(e)
        sno = int(smap.get(no, no))
        # 整季删除：这一季的所有集都不改名、不写 NFO/缩略图
        if no in del_seasons or sno in del_seasons:
            if no not in season_del_logged:
                season_del_logged.add(no)
                log("info", "scrape",
                    "%s：第 %d 季已删除，跳过" % (header, no))
            continue
        # 手动编辑过的集优先级最高：不覆盖 NFO/缩略图；
        # 综艺集仍按重命名模板改名（时间取手动编辑 > 文件名 > TMDB）
        edit_key = "%d:%d" % (sno, int(e["episode"]))
        deleted_ep = edit_key in {str(x) for x in
                                  (ov_all.get("deleted_episodes") or [])}
        if deleted_ep:
            log("info", "scrape",
                "%s：S%02dE%02d 已删除，跳过"
                % (header, no, int(e["episode"])))
            continue
        manual_skip = bool(
            (sno, int(e["episode"])) in manual_marks
            or edit_key in (ov_all.get("episodes") or {}))
        force_overwrite = key in trace_set
        # 追溯到的旧集（本次没有落盘）只更新 NFO；缩略图已有就保留，缺失才补
        traced_old = key in trace_set and key not in current_keys
        sm = metas.get(sno) or {}
        epmeta = next((x for x in (sm.get("episodes") or [])
                       if int(x.get("episode") or 0) == int(e["episode"])), None)
        if epmeta is None:
            # TMDB 季信息没取到：不改名、不写空元信息，等下次运行再补
            log("warn", "scrape", "%s：缺少 TMDB 集信息，跳过 S%02dE%02d（%s）"
                % (header, no, int(e["episode"]), e["name"]))
            season_fail.setdefault(sno, "缺少 TMDB 集信息")
            continue
        old_name = e["name"]
        old_actual = e.get("_actual_name") or old_name
        old_stem = _stem(old_actual)
        raw_title = (epmeta or {}).get("title") or (
            "" if cat == "variety" else (e.get("title") or ""))
        title_date = ""
        if cat == "variety":
            title, title_date = sr.split_title_date(raw_title)
        else:
            title = raw_title
        ep_key = "%d:%d" % (sno, int(e["episode"]))
        oe_ep = (ov_all.get("episodes") or {}).get(ep_key) or {}
        manual_aired = sr.air_date_ymd(oe_ep.get("aired"))
        file_aired = sr.air_date_ymd(e.get("aired"))
        tmdb_aired = sr.air_date_ymd((epmeta or {}).get("aired"))
        date_val = manual_aired or file_aired or tmdb_aired
        fields = {
            "title": meta.get("title") or task.get("name") or "",
            "originalTitle": meta.get("original_title") or "",
            "year": meta.get("year") or "",
            "tmdbId": tmdb_id,
            "season": sno, "episode": int(e["episode"]),
            "episodeTitle": title,
            "quality": e.get("quality") or "",
            "codec": e.get("codec") or "",
        }
        if cat == "variety":
            # 集标题里自带日期字段时，去掉标题里的重复日期并以它为准
            fields["date"] = title_date or date_val
            ep_tpl = tpl.get("variety_episode") or tpl.get("episode_file") or ""
        else:
            ep_tpl = tpl.get("episode_file") or ""
        new_stem = sr.safe_name(sr.render(ep_tpl, fields))
        if not new_stem:
            new_stem = sr.safe_name("%s - S%02dE%02d" % (
                meta.get("title") or task.get("name") or "未命名",
                int(sno), int(e["episode"])))
        new_name = new_stem + _ext(old_name)
        dest_ref, rel_dir = _season_dest(sno)
        try:
            changed = site.move_file(e, dest_ref, new_name)
            e["_final_rel_dir"] = rel_dir
            if changed and e.get("exists"):
                renamed.append({"old": old_actual, "new": new_name,
                                "season": no, "episode": int(e["episode"])})
                log("info", "scrape", "%s：%s → %s"
                    % (header, old_actual, new_name))
        except Exception as ex:
            failed.append({"name": old_name, "error": str(ex)})
            log("warn", "scrape", "%s：移动/改名失败 %s：%s"
                % (header, old_name, ex))
            continue

        if manual_skip:
            log("info", "scrape",
                "%s：S%02dE%02d 已手动编辑，仅按模板改名，跳过 NFO/缩略图"
                % (header, no, int(e["episode"])))
            continue

        final_stem = _stem(e["name"])
        ep = {
            "season": no, "episode": int(e["episode"]),
            "title": title or e.get("title") or "",
            "quality": e.get("quality") or "", "codec": e.get("codec") or "",
            "aired": date_val or e.get("aired") or (epmeta or {}).get("aired") or "",
        }
        where = " S%02dE%02d" % (sno, int(e["episode"]))
        season_dirs.setdefault(sno, set()).add(str(dest_ref))
        try:
            ep_fileinfo = ""
            if isinstance(site, LocalSite) and e.get("path"):
                ep_fileinfo = media_probe.nfo_fileinfo(e["path"])
            ep_text = (cache.episode_text(sno, int(e["episode"]))
                       if cache else "") or scrape_nfo.build_episode_nfo(
                           meta, ep, epmeta, season_override=sno,
                           fileinfo=ep_fileinfo)
            if cache and ep_text and ep_fileinfo:
                ep_text = scrape_nfo_cache.with_fileinfo(ep_text, ep_fileinfo)
            nfo_parent = meta_parent or dest_ref
            st = site.write_text(
                nfo_parent, final_stem + ".nfo", ep_text,
                True if force_overwrite else overwrite)
            if st == "write":
                files += 1
                # 与刮削中心日志一致：逐个文件提示，便于确认写到哪一集
                log("info", "scrape",
                    "成功下载%s %s" % (where, final_stem + ".nfo"))
                if traced_old and e.get("path"):
                    trace_files.append(str(e["path"]))
            if thumb:
                thumb_name = final_stem + "-thumb.jpg"
                thumb_parent = nfo_parent
                if traced_old and site.has_file(thumb_parent, thumb_name):
                    log("info", "scrape",
                        "保留%s已有缩略图（追溯旧集不重建）：%s"
                        % (where, thumb_name))
                else:
                    st = _write_site_image(
                        site, thumb_parent, thumb_name,
                        epmeta or {}, "still", "w300",
                        True if force_overwrite else overwrite)
                    if st == "write":
                        files += 1
                        log("info", "scrape",
                            "成功下载%s %s" % (where, thumb_name))
            season_ok[sno] = season_ok.get(sno, 0) + 1
        except Exception as ex:
            failed.append({"name": e["name"], "error": str(ex)})
            season_fail[sno] = str(ex)
            log("warn", "scrape", "%s：写元信息失败 %s：%s"
                % (header, e["name"], ex))
        touched.append({"season": no, "episode": int(e["episode"]),
                        "name": e["name"]})

    if should_cancel and should_cancel():
        return _stop_result()

    # 剧集级元信息
    if cat != "movie":
        try:
            tv_text = (cache.main_text() if cache else "") or \
                scrape_nfo.build_tvshow_nfo(meta)
            meta_ref = meta_parent or scope_ref
            if site.write_text(meta_ref, "tvshow.nfo",
                               tv_text, overwrite) == "write":
                files += 1
            if _write_site_image(site, meta_ref, "poster.jpg",
                                 meta, "poster", "w500", overwrite) == "write":
                files += 1
            if _write_site_image(site, meta_ref, "fanart.jpg",
                                 meta, "fanart", "w1280", overwrite) == "write":
                files += 1
        except Exception as ex:
            failed.append({"name": "tvshow", "error": str(ex)})
            log("warn", "scrape", "%s：写剧集元信息失败：%s" % (header, ex))

        # 与刮削中心一致：写季 NFO 和季海报
        # 该季的集都在同一个目录 → 写进季目录；分散在多个目录 → 写剧根
        for sno in sorted(season_dirs):
            dirs = {d for d in season_dirs[sno] if d}
            sdir = next(iter(dirs)) if len(dirs) == 1 else scope_ref
            ov_all = meta.get("_override") or {}
            ov_s = (scrape_override.season_override(
                        ov_all, sno_to_no.get(sno, sno))
                    or scrape_override.season_override(ov_all, sno))
            sm = scrape_override.apply_season(metas.get(sno) or {}, ov_s)
            if not sm.get("poster_local"):
                sm["poster_local"] = ((meta or {}).get("_images_rel") or {}).get(
                    "seasons", {}).get(str(sno)) or ""
            if not sm.get("poster_path"):
                for x in meta.get("seasons") or []:
                    if int(x.get("season") or 0) == int(sno):
                        sm["poster_path"] = x.get("poster_path") or ""
                        break
            try:
                season_text = (cache.season_text(sno) if cache else "") or \
                    scrape_nfo.build_season_nfo(sno, sm)
                if site.write_text(meta_parent or sdir, "season%02d.nfo" % sno,
                                   season_text, overwrite) == "write":
                    files += 1
                if _write_site_image(site, meta_parent or sdir,
                                     "season%02d-poster.jpg" % sno,
                                     sm, "poster", "w500",
                                     overwrite) == "write":
                    files += 1
            except Exception as ex:
                failed.append({"name": "season%02d" % sno, "error": str(ex)})
                season_fail.setdefault(sno, str(ex))
                log("warn", "scrape", "%s：写季元信息失败 S%02d：%s"
                    % (label, sno, ex))

    # 与刮削中心一致：每季一行明确结果，最后一行文件产出汇总
    for sno in sorted(set(season_ok) | set(season_fail)):
        if season_ok.get(sno) and not season_fail.get(sno):
            log("info", "scrape", "%s：S%02d 刮削成功" % (label, sno))
        else:
            log("error", "scrape", "%s：S%02d 刮削失败（%s）"
                % (label, sno, season_fail.get(sno) or "部分集失败"))
    if cat != "movie":
        log("info" if not failed else "warn", "scrape",
            "%s：生成 %d 个文件，失败 %d 个" % (label, files, len(failed)))

    return {"site": header, "scanned": scanned_total, "trace": bool(trace),
            "window": [{"season": a, "episode": b} for a, b in sorted(window)],
            "anchor": ({"season": keys[-1][0], "episode": keys[-1][1]}
                       if keys else None),
            "renamed": renamed, "touched": touched, "files": files,
            "failed": failed, "works": 1,
            "works_ok": 0 if failed else 1,
            "works_failed": 1 if failed else 0,
            "trace_files": trace_files}


def _movie_file_full(x: dict) -> str:
    full = str(x.get("full_name") or "")
    if full:
        return full
    name = str(x.get("name") or "")
    ext = os.path.splitext(name)[1]
    return str(x.get("new_name") or os.path.splitext(name)[0]) + ext


def movie_groups(task: dict) -> list:
    """把 movie_files 归成“部”：同 TMDB ID 或同名归一部。

    勾选多个文件时每部给一个 `TMDB 标题 (年份)` 文件夹；只勾选 1 个文件时不建子文件夹。
    未选 TMDB 的按重命名输入框命名，不带年份。
    """
    raw = task.get("movie_files") or []
    if isinstance(raw, str):
        try:
            raw = json.loads(raw or "[]")
        except Exception:
            raw = []
    rows = [dict(x) for x in (raw or []) if isinstance(x, dict)]
    groups = []
    index = {}
    for x in rows:
        tid = int(x.get("tmdb_id") or 0)
        if tid > 0:
            key = ("tmdb", tid)
        else:
            name = str(x.get("new_name") or
                       os.path.splitext(str(x.get("name") or ""))[0]).strip().lower()
            key = ("name", name or "未命名")
        g = index.get(key)
        if g is None:
            title = str(x.get("tmdb_title") or "").strip()
            year = str(x.get("tmdb_year") or "").strip()
            if tid > 0 and title:
                folder = title + ((" (" + year + ")") if year else "")
            else:
                folder = str(x.get("new_name") or
                             os.path.splitext(str(x.get("name") or ""))[0]).strip()
            g = {"key": key, "tmdb_id": tid, "folder": sr.safe_name(folder),
                 "scrape_meta_id": int(x.get("scrape_meta_id") or 0),
                 "files": [], "names": set(), "ids": set()}
            if not g["scrape_meta_id"]:
                g["scrape_meta_id"] = 0
            index[key] = g
            groups.append(g)
        if not g.get("scrape_meta_id") and int(x.get("scrape_meta_id") or 0):
            g["scrape_meta_id"] = int(x.get("scrape_meta_id") or 0)
        g["files"].append(x)
        full = _movie_file_full(x)
        if full:
            g["names"].add(full)
        if x.get("id"):
            g["ids"].add(str(x.get("id")))

    # 单部/多部由“勾选的文件数”决定：
    # 只勾 1 个文件 -> 单部，直接放目标文件夹；
    # 勾选 2 个及以上 -> 多部，即使 TMDB 相同或都未选 TMDB，也建子文件夹。
    if len(rows) <= 1:
        for g in groups:
            g["folder"] = ""
        return groups
    used = set()
    for i, g in enumerate(groups, 1):
        base = g["folder"] or ("未命名" if len(groups) > 1 else "")
        if not base:
            base = "未命名"
        name = base
        n = 2
        while name.lower() in used:
            name = base + " (%d)" % n
            n += 1
        used.add(name.lower())
        g["folder"] = name
    return groups


def movie_group_map(task: dict) -> dict:
    """final filename -> group，供跨盘/刮削按电影找文件夹。"""
    out = {}
    for g in movie_groups(task):
        for name in g["names"]:
            out[name] = g
    return out


def _movie_parent(site, folder: str):
    folder = str(folder or "").strip().strip("/")
    if not folder:
        return site.target_id if isinstance(site, CloudSite) else site.target_path
    if isinstance(site, CloudSite):
        for x in site._rows(site.target_id):
            if x.get("is_dir") and str(x.get("name") or "") == folder:
                return str(x.get("id") or "")
        try:
            did = site.adapter.mkdir(site.target_id, folder)
            site._cache.pop(str(site.target_id), None)
            return str(did or "")
        except Exception as e:
            raise ValueError("创建电影目录失败：%s（%s）" % (folder, e))
    p = os.path.join(site.target_path, folder)
    os.makedirs(p, exist_ok=True)
    return p


def _plan_movie_site(site, task: dict, items: list, log,
                     header: str = "网盘", should_cancel=None,
                     name_map=None) -> dict:
    """电影按文件单独刮削；多部电影各自写进自己的文件夹。"""
    overwrite = bool(int(task.get("scrape_overwrite", 1) or 0))
    tpl = sr.load_templates()
    groups = movie_groups(task)
    by_name = {}
    by_orig = {}
    by_folder = {}
    for g in groups:
        by_folder[str(g.get("folder") or "")] = g
        for name in g["names"]:
            by_name[name] = g
        for x in g.get("files") or []:
            on = str(x.get("name") or "")
            if on:
                by_orig[on] = g
    # 扫描实际站点文件（云端为临时目录内的原始名；本地为已有/待下载项）
    entries = []
    try:
        entries = list(site.scan() or [])
    except Exception:
        entries = []
    row_by_id = {}
    for row in (name_map or []):
        if isinstance(row, dict) and row.get("id"):
            row_by_id[str(row.get("id"))] = row
    for e in entries:
        row = row_by_id.get(str(e.get("id") or ""))
        if not row:
            continue
        logical = str(row.get("logical") or row.get("mapped")
                      or row.get("final") or row.get("task") or "")
        if logical and logical != e.get("name"):
            e["_actual_name"] = e.get("name") or ""
            e["_actual_path"] = e.get("path") or ""
            e["name"] = logical
            e["path"] = logical
        if row.get("orig"):
            e["orig_name"] = str(row.get("orig") or "")
    if items:
        site.add_new(items)
        entries = list(site.entries)
    if not entries:
        entries = [{"name": n, "movie_folder": g.get("folder") or ""}
                   for g in groups for n in g["names"]]
    g_names_map = {}
    for it in entries:
        name = str(it.get("name") or "")
        if not name:
            continue
        folder = str(it.get("movie_folder") or "")
        g = by_folder.get(folder) if folder else None
        if g is None:
            g = by_name.get(name) or by_orig.get(str(it.get("orig_name") or ""))
        if g is None:
            for n2, g2 in by_name.items():
                if _stem(n2) == _stem(name):
                    g = g2
                    break
        if g is not None:
            g_names_map.setdefault(id(g), []).append(it)

    metas = {}
    done, failed, skipped = [], [], []
    renamed = []
    file_count = 0
    works_ok, works_fail = 0, 0
    for g in groups:
        if should_cancel and should_cancel():
            log("warn", "scrape", "%s：任务已停止，中断刮削" % header)
            return {"site": header, "scanned": len(entries), "trace": False,
                    "window": [], "renamed": renamed,
                    "touched": [{"name": x} for x in done],
                    "skipped": skipped, "files": file_count, "failed": failed,
                    "works": works_ok + works_fail, "works_ok": works_ok,
                    "works_failed": works_fail, "cancelled": True}
        g_entries = []
        _seen_names = set()
        for ent in g_names_map.get(id(g), []):
            nm = str(ent.get("name") or "")
            if nm and nm not in _seen_names:
                _seen_names.add(nm)
                g_entries.append(ent)
        g_names = [str(x.get("name") or "") for x in g_entries]
        if not g_names:
            continue
        tid = int(g.get("tmdb_id") or 0)
        if tid <= 0:
            skipped.extend(g_names)
            log("info", "scrape", "%s：%s 未选择 TMDB，跳过刮削"
                % (header, g.get("folder") or "、".join(g_names)))
            continue
        try:
            mid = int(g.get("scrape_meta_id") or 0)
            meta = metas.get((tid, mid))
            if meta is None:
                meta = None
                ov = {}
                if mid > 0:
                    try:
                        from . import scrape_meta
                        row = scrape_meta.get_by_id(mid)
                        if row and int(row.get("tmdb_id") or 0) == tid:
                            ov = row.get("override") or {}
                            meta = scrape_meta.effective_meta(
                                row.get("meta") or {}, ov)
                            # 电影同样优先用匹配阶段缓存到本地的海报/背景
                            mid2 = int(row.get("id") or 0)
                            images = row.get("images") or {}
                            if mid2 and not float(images.get("updated_at") or 0):
                                try:
                                    from . import scrape_cache
                                    images = scrape_cache.ensure(row)
                                except Exception:
                                    images = {}
                            def _mrel(name):
                                return ("scrape_img/%d/%s" % (mid2, name)
                                        if mid2 and name else "")
                            if images.get("poster") and not meta.get("poster_local"):
                                meta["poster_local"] = _mrel(images["poster"])
                            if images.get("fanart") and not meta.get("fanart_local"):
                                meta["fanart_local"] = _mrel(images["fanart"])
                    except Exception:
                        meta = None
                if meta is None:
                    meta = scrape_tmdb.movie_meta(tid)
                meta = dict(meta or {})
                meta["_override"] = ov
                metas[(tid, mid)] = meta
            cache = None
            try:
                cache = scrape_nfo_cache.from_item(
                    {"override": meta.get("_override") or {}}, meta)
            except Exception:
                cache = None
            base_fields = _movie_base_fields(meta, g.get("folder") or g_names[0])
            folder_name = sr.safe_name(sr.render(
                tpl.get("movie_folder") or "{title}", base_fields)) \
                or sr.safe_name(str(g.get("folder") or base_fields.get("title")
                                    or "未命名"))
            final_root = (getattr(site, "final_root_id", None)
                          if isinstance(site, CloudSite)
                          else getattr(site, "final_root_path", None)) \
                or (site.target_id if isinstance(site, CloudSite)
                    else site.target_path)
            work_ref = site.ensure_dir(final_root, folder_name)
            lang_name = _lang_dir(task)
            dest_ref = site.ensure_dir(work_ref, lang_name) \
                if lang_name else work_ref
            rel_dir = folder_name + (("/" + lang_name) if lang_name else "")
            movie_label = str((meta or {}).get("title") or g.get("folder")
                              or g_names[0])
            used_stems = set()
            final_names = []
            for ent in g_entries:
                name = str(ent.get("name") or "")
                if not name:
                    continue
                actual_name = str(ent.get("_actual_name") or name)
                ext = os.path.splitext(name)[1] or os.path.splitext(actual_name)[1]
                fields = dict(base_fields,
                              quality=ent.get("quality") or "",
                              codec=ent.get("codec") or "",
                              variant=str(ent.get("variant") or ""))
                stem = sr.safe_name(sr.render(
                    tpl.get("movie_file") or "{title}", fields)) \
                    or _stem(name)
                cand = stem
                n2 = 2
                while cand.lower() in used_stems:
                    cand = "%s (%d)" % (stem, n2)
                    n2 += 1
                used_stems.add(cand.lower())
                new_name = cand + ext
                try:
                    changed = site.move_file(ent, dest_ref, new_name)
                    ent["_final_rel_dir"] = rel_dir
                    if changed and ent.get("exists"):
                        renamed.append({"old": actual_name, "new": new_name})
                        log("info", "scrape", "%s：%s → %s"
                            % (header, actual_name, new_name))
                except Exception as ex:
                    failed.append({"name": name, "error": str(ex)})
                    log("warn", "scrape", "%s：移动/改名失败 %s：%s"
                        % (header, name, ex))
                    continue
                final_names.append(new_name)
                fi = ""
                if isinstance(site, LocalSite) and ent.get("path"):
                    fi = media_probe.nfo_fileinfo(ent["path"])
                movie_text = (cache.main_text() if cache else "") or \
                    scrape_nfo.build_movie_nfo(
                        meta, fileinfo=fi, original_filename=new_name)
                if cache and movie_text:
                    movie_text = scrape_nfo_cache.retarget(
                        movie_text, "poster.jpg", "fanart.jpg")
                if site.write_text(dest_ref, _stem(new_name) + ".nfo",
                                   movie_text, overwrite) == "write":
                    file_count += 1
                    log("info", "scrape",
                        "成功下载 %s" % (_stem(new_name) + ".nfo"))
            # 每部电影一个文件夹：海报/背景图用固定名，不加视频文件名前缀
            if _write_site_image(site, dest_ref, "poster.jpg", meta,
                                 "poster", "w500", overwrite) == "write":
                file_count += 1
                log("info", "scrape", "成功下载 poster.jpg")
            if _write_site_image(site, dest_ref, "fanart.jpg", meta,
                                 "fanart", "w1280", overwrite) == "write":
                file_count += 1
                log("info", "scrape", "成功下载 fanart.jpg")
            done.extend(final_names or g_names)
            works_ok += 1
            log("info", "scrape", "%s：刮削成功" % movie_label)
        except Exception as ex:
            works_fail += 1
            failed.extend({"name": x, "error": str(ex)} for x in g_names)
            log("error", "scrape", "%s：刮削失败（%s）"
                % (g.get("folder") or g_names[0], ex))
    log("info" if not failed else "warn", "scrape",
        "生成 %d 个文件，失败 %d 个" % (file_count, len(failed)))
    return {"site": header, "scanned": len(entries), "trace": False, "window": [],
            "renamed": renamed, "touched": [{"name": x} for x in done],
            "skipped": skipped, "files": file_count, "failed": failed,
            "works": works_ok + works_fail, "works_ok": works_ok,
            "works_failed": works_fail}


def _run_site(site, meta, task, run_id, log, items=None, name_map=None,
              header="网盘", should_cancel=None, meta_dir_id=""):
    try:
        if kind_of(task) == "movie":
            return _plan_movie_site(site, task, items, log, header,
                                    should_cancel=should_cancel,
                                    name_map=name_map)
        return _plan_site(site, meta, task, run_id, log, items, name_map,
                          header, should_cancel=should_cancel,
                          meta_dir_id=meta_dir_id)
    finally:
        try:
            site.close()
        except Exception:
            pass


# ---------------- 对外入口 ----------------

def _result_summary(res: dict) -> str:
    """运行日志结果行，格式与刮削中心一致。"""
    res = res or {}
    works = int(res.get("works") or 1)
    ok = res.get("works_ok")
    bad = res.get("works_failed")
    if ok is None:
        ok = 0 if res.get("failed") else 1
    if bad is None:
        bad = 1 if res.get("failed") else 0
    return "刮削结果：%d 个作品，完成 %d，失败 %d" % (works, int(ok), int(bad))


def _save_result(run_id: int, run_kind: str, status: str, error: str,
                 result: dict, name_map: list = None):
    upd = (db.update_movie_run if run_kind == "movie"
           else db.update_transfer_run)
    saved = dict(result or {})
    # 同一 run 可能先后有网盘/本地两次刮削：保留其它站点已记录的追溯路径
    try:
        get = (db.get_movie_run if run_kind == "movie"
               else db.get_transfer_run)
        old = json.loads((get(int(run_id)) or {}).get("scrape_json") or "{}")
        sites = old.get("sites") or []
        if sites and not saved.get("sites"):
            saved["sites"] = sites
    except Exception:
        pass
    fields = {"scrape_status": status, "scrape_error": error,
              "scrape_json": json.dumps(saved, ensure_ascii=False)}
    if name_map is not None:
        fields["name_map"] = json.dumps(name_map or [], ensure_ascii=False)
    try:
        upd(int(run_id), **fields)
    except Exception:
        pass


def append_site_result(run_id: int, run_kind: str, result: dict):
    try:
        get = (db.get_movie_run if run_kind == "movie"
               else db.get_transfer_run)
        run = get(int(run_id)) or {}
        cur = {}
        try:
            cur = json.loads(run.get("scrape_json") or "{}")
        except Exception:
            cur = {}
        cur.setdefault("sites", []).append(result)
        upd = (db.update_movie_run if run_kind == "movie"
               else db.update_transfer_run)
        upd(int(run_id), scrape_json=json.dumps(cur, ensure_ascii=False))
    except Exception:
        pass


def after_cloud(task: dict, run_id: int, adapter, target_id: str,
                items: list, name_map: list, log, run_kind: str = "series",
                should_cancel=None, meta_dir_id: str = "",
                final_root_id: str = ""):
    """网盘转存完成后：整理目录/改名一次 + 写元信息。返回更新后的 items。

    final_root_id 非空时 target_id 是临时中转目录，最终作品目录创建在
    final_root_id（任务所选父目录）下，材料文件从中转目录直接移动/改名一次。
    """
    if not int(task.get("scrape_enabled") or 0):
        return {"items": items}
    cat = kind_of(task)
    if cat == "movie":
        log("info", "scrape", "开始刮削（电影 · 按文件匹配 TMDB）")
    else:
        title = task.get("scrape_tmdb_title") or task.get("name") or ""
        sel = selected_season(task)
        season_note = (" · 匹配 S%02d" % sel) if sel is not None else ""
        log("info", "scrape", "开始刮削（%s · TMDB %s %s%s）"
            % (CATEGORY_CN.get(cat, cat), task.get("scrape_tmdb_id") or "",
               title, season_note))
    try:
        meta = None if cat == "movie" else _load_meta(task)
        if final_root_id:
            site = CloudSite(adapter, target_id, target_id,
                             [(str(target_id), None)], run_id,
                             kind=cat, final_root_id=str(final_root_id))
        else:
            join = task.get("cloud_join_target")
            join = True if join is None else bool(int(join or 0))
            parent_id = str(task.get("cloud_parent_id") or "0")
            folder = _task_folder(task) if join else ""
            season = _season_dir(task) if folder else ""
            if season:
                # 实际目标是 目标文件夹/季文件夹：剧根是目标文件夹，季目录是这一层
                from .transfer import ensure_cloud_target_id
                show_root = ensure_cloud_target_id(adapter, parent_id, folder)
                site = _cloud_site(adapter, target_id, show_root, season,
                                   show_root, run_id, kind=kind_of(task))
            else:
                target_name = folder
                show_root = parent_id if _season_name(target_name) else target_id
                site = _cloud_site(adapter, target_id, show_root, target_name,
                                   parent_id, run_id, kind=kind_of(task))
        res = _run_site(site, meta, task, run_id, log, items, name_map, "网盘",
                        should_cancel=should_cancel,
                        meta_dir_id=meta_dir_id)
        # 整理后的最终文件名/相对子目录回写给下载/跨盘
        by_id_ent = {}
        try:
            by_id_ent = {str(e.get("id") or ""): e
                         for e in (site.entries or []) if e.get("id")}
        except Exception:
            by_id_ent = {}
        row_by_id = {str(r.get("id")): r for r in (name_map or [])
                     if isinstance(r, dict) and r.get("id")}
        out = []
        for it in items or []:
            x = dict(it)
            ent = by_id_ent.get(str(it.get("id") or ""))
            nm = str((ent or {}).get("name") or "")
            if nm:
                x["name"] = nm
                x["rel_dir"] = str((ent or {}).get("_final_rel_dir") or "")
            row = row_by_id.get(str(it.get("id") or ""))
            if row is not None and nm:
                row["final"] = nm
                row["rel_dir"] = x.get("rel_dir") or ""
            out.append(x)
        if res.get("cancelled"):
            _save_result(run_id, run_kind, "cancelled", "", res, name_map)
            log("warn", "scrape", "刮削已中断（用户停止任务）")
            return {"items": out, "result": res, "cancelled": True}
        _save_result(run_id, run_kind, "done" if not res.get("failed")
                     else "warn", "", res, name_map)
        if res.get("renamed"):
            log("info", "scrape", "网盘二次改名 %d 个"
                % len(res.get("renamed") or []))
        log("info" if not res.get("failed") else "warn", "scrape",
            _result_summary(res))
        return {"items": out, "result": res}
    except Exception as e:
        log("warn", "scrape", "网盘刮削失败（不影响转存/下载）：%s" % e)
        _save_result(run_id, run_kind, "failed", str(e), {}, name_map)
        return {"items": items, "error": str(e)}


def prepare_local(task: dict, run_id: int, local_target: str, items: list,
                  name_map: list, log, run_kind: str = "series",
                  should_cancel=None):
    if not int(task.get("scrape_enabled") or 0):
        return
    try:
        log("info", "scrape", "本地：先写刮削文件，再下载视频")
        meta = None if kind_of(task) == "movie" else _load_meta(task)
        base = str(local_target)
        os.makedirs(base, exist_ok=True)
        rels = []
        for it in items or []:
            rel = str(it.get("rel_dir") or "").strip().strip("/")
            if rel and rel not in rels:
                rels.append(rel)
        dirs = [(os.path.join(base, rel), None) for rel in rels] \
            if rels else []
        site = LocalSite(base, base, dirs, kind=kind_of(task),
                         final_root_path=base)
        res = _run_site(site, meta, task, run_id, log, items, name_map, "本地",
                        should_cancel=should_cancel)
        append_site_result(run_id, run_kind, res)
        log("info" if not res.get("failed") else "warn", "scrape",
            _result_summary(res))
    except Exception as e:
        log("warn", "scrape", "本地刮削失败（不影响下载）：%s" % e)


def make_cross_prepare(task: dict, run_id: int, items: list,
                       name_map: list, log, run_kind: str = "series",
                       should_cancel=None):
    """跨盘：清空目标目录后、上传视频前写刮削文件。"""
    if not int(task.get("scrape_enabled") or 0):
        return None

    def _prepare(adapter, base_id, dest_id, dest_path, base_path):
        try:
            log("info", "scrape", "跨盘：先写刮削文件，再传视频")
            meta = None if kind_of(task) == "movie" else _load_meta(task)
            site = CloudSite(adapter, dest_id, str(base_id or dest_id), [],
                             run_id, kind=kind_of(task),
                             final_root_id=str(base_id or dest_id))
            res = _run_site(site, meta, task, run_id, log, items, name_map,
                            "跨盘", should_cancel=should_cancel)
            append_site_result(run_id, run_kind, res)
            log("info" if not res.get("failed") else "warn", "scrape",
                _result_summary(res))
        except Exception as e:
            log("warn", "scrape", "跨盘刮削失败（不影响跨盘转存）：%s" % e)

    return _prepare


def cross_prepare_adhoc(task: dict, run_id: int, items: list, name_map: list,
                        log, run_kind: str = "series", should_cancel=None):
    """本次没有跨盘新文件时，也把跨盘目标复查一遍（不转存、不清空）。"""
    if not int(task.get("scrape_enabled") or 0):
        return
    if not int(task.get("other_enabled") or 0):
        return
    # 新版自动刮削由刮削阶段统一按模板整理目录；跨盘目录已在转存时按最终结构上传，
    # 这里不再用旧的任务目标文件夹结构重写元信息。
    return
    try:
        from .cross_transfer import _resolve_target_dir, _ensure_subdir
        from .registry import get_adapter
        drive = str(task.get("other_cloud_drive") or "").strip()
        if not drive:
            return
        target = get_adapter(drive)
        target.ensure_auth()
        base = _resolve_target_dir(
            target, task.get("other_cloud_parent_path") or "",
            str(task.get("other_cloud_parent_id") or "0"))
        folder = _task_folder(task)
        join = task.get("cloud_join_target")
        join = True if join is None else bool(int(join or 0))
        season = _season_dir(task) if (folder and join) else ""
        dest_id = _ensure_subdir(target, base, folder) if (folder and join) else base
        if season:
            dest_id = _ensure_subdir(target, dest_id, season)
        base_path = str(task.get("other_cloud_parent_path") or "")
        dest_path = (base_path.rstrip("/") + "/" + folder
                     if (folder and join) else base_path)
        if season:
            dest_path = dest_path.rstrip("/") + "/" + season
        prepare = make_cross_prepare(task, run_id, items, name_map, log,
                                     run_kind, should_cancel=should_cancel)
        if prepare:
            prepare(target, base, dest_id, dest_path, base_path)
    except Exception as e:
        log("warn", "scrape", "跨盘目标复查失败（不影响任务）：%s" % e)


def build_name_map(matched: list, renamed: list) -> list:
    """记录源文件名 → 任务改名 → 刮削后最终名，供日期追溯。"""
    by_task = {}
    for m in matched or []:
        key = str(m.get("new_name") or "")
        if key:
            by_task[key] = str(m.get("name") or "")
    out = []
    for i, r in enumerate(renamed or []):
        final = str(r.get("name") or "")
        orig = by_task.get(final)
        if orig is None and i < len(matched or []):
            orig = str((matched[i] or {}).get("name") or "")
        out.append({"orig": orig or "", "task": final, "final": final})
    return out
