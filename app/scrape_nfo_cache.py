"""刮削中心：本地 NFO 缓存。

编辑弹窗打开时读本地 NFO（首次按 TMDB 生成一次），保存时把表单写回 NFO；
任务执行时若有缓存 NFO，直接写入媒体目录，不再重新 build。
任务正常完成后由 ``scrape_override.cleanup_item`` 删除缓存。
"""
from __future__ import annotations

import hashlib
import json
import os
import uuid
import xml.etree.ElementTree as ET

from . import scrape_nfo, scrape_override, scrape_tmdb

CACHE_DIR = scrape_override.CACHE_DIR

MAIN_LIST_KEYS = ("genres", "countries", "studios", "actors",
                  "directors", "writers", "tags")

_MAIN_FIELDS = ("title", "original_title", "year", "plot", "tagline",
                "rating", "runtime", "certification", "collection",
                "trailer", "english_title")


# ---------------------------------------------------------------- 基础工具

def cache_key(kind: str, tmdb_id, path: str) -> str:
    """同一作品（分类 + TMDB ID + 路径）共用一个缓存键。"""
    raw = "%s|%d|%s" % (
        "tv" if str(kind or "").lower() == "tv" else "movie",
        int(tmdb_id or 0), os.path.normpath(str(path or "")))
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def main_path(key: str) -> str:
    return str(CACHE_DIR / ("%s.nfo" % key))


def season_path(key: str, season_no: int) -> str:
    return str(CACHE_DIR / ("%s.s%02d.nfo" % (key, int(season_no))))


def episode_path(key: str, season_no: int, episode_no: int) -> str:
    return str(CACHE_DIR / ("%s.s%02de%03d.nfo"
                            % (key, int(season_no), int(episode_no))))


def meta_path(key: str) -> str:
    return str(CACHE_DIR / ("%s.json" % key))


def _atomic_write(path: str, data: bytes) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp-" + uuid.uuid4().hex[:8]
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, path)


def _write_text(path: str, text: str) -> None:
    _atomic_write(path, str(text or "").encode("utf-8"))


def _read_text(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8") as f:
            return f.read()
    except (OSError, UnicodeDecodeError):
        return ""


def _load_meta(key: str) -> dict:
    try:
        with open(meta_path(key), "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_meta(key: str, data: dict) -> None:
    _write_text(meta_path(key), json.dumps(data, ensure_ascii=False, indent=1))


def _patch_meta(key: str, **fields) -> dict:
    data = _load_meta(key)
    data.update(fields)
    _save_meta(key, data)
    return data


def item_kind_tmdb(item: dict) -> tuple[str, int]:
    kind = "tv" if str(item.get("kind") or "").lower() == "tv" else "movie"
    return kind, int(item.get("tmdb_id") or 0)


def item_season_nos(item: dict) -> list[int]:
    out = []
    for s in item.get("seasons") or []:
        try:
            out.append(int(s.get("season") or 0))
        except (TypeError, ValueError):
            continue
    return out


# ---------------------------------------------------------------- NFO 解析

def _txt(node) -> str:
    return (node.text or "").strip() if node is not None else ""


def _find_text(root, tag: str) -> str:
    return _txt(root.find(tag))


def _num(value, default=0):
    try:
        return int(float(str(value).strip() or 0))
    except (TypeError, ValueError):
        return default


def _fnum(value, default=0.0):
    try:
        return float(str(value).strip() or 0)
    except (TypeError, ValueError):
        return default


def _list_text(root, tag: str) -> list:
    out = []
    for el in root.findall(tag):
        v = _txt(el)
        if v:
            out.append(v)
    return out


def _rating(root) -> float:
    for node in root.findall("ratings/rating"):
        if str(node.get("default") or "").lower() == "true":
            v = _fnum(_find_text(node, "value"))
            if v > 0:
                return v
    for node in root.findall("ratings/rating"):
        v = _fnum(_find_text(node, "value"))
        if v > 0:
            return v
    return _fnum(_find_text(root, "rating"))


def parse_main(text: str) -> dict:
    if not text.strip():
        return {}
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return {}
    tmdb_id = _num(_find_text(root, "tmdbid"))
    if not tmdb_id:
        for u in root.findall("uniqueid"):
            if (u.get("type") or "").lower() == "tmdb":
                tmdb_id = _num(_txt(u))
                break
    return {
        "title": _find_text(root, "title"),
        "original_title": _find_text(root, "originaltitle"),
        "year": _find_text(root, "year"),
        "plot": _find_text(root, "plot"),
        "tagline": _find_text(root, "tagline"),
        "rating": _rating(root),
        "runtime": _num(_find_text(root, "runtime")),
        "genres": _list_text(root, "genre"),
        "countries": _list_text(root, "country"),
        "studios": _list_text(root, "studio"),
        "actors": [_find_text(a, "name") for a in root.findall("actor")
                   if _find_text(a, "name")],
        "directors": _list_text(root, "director"),
        "writers": _list_text(root, "credits"),
        "certification": (_find_text(root, "certification")
                          or _find_text(root, "mpaa")),
        "tags": _list_text(root, "tag"),
        "collection": _find_text(root, "set"),
        "trailer": _find_text(root, "trailer"),
        "english_title": _find_text(root, "english_title"),
        "tmdb_id": tmdb_id,
    }


def parse_season(text: str) -> dict:
    if not text.strip():
        return {}
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return {}
    return {"title": _find_text(root, "name"),
            "plot": _find_text(root, "plot")}


def parse_episode(text: str) -> dict:
    if not text.strip():
        return {}
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return {}
    return {
        "title": _find_text(root, "title"),
        "plot": _find_text(root, "plot"),
        "aired": _find_text(root, "aired"),
        "rating": _fnum(_find_text(root, "rating")),
        "runtime": _num(_find_text(root, "runtime")),
    }


# ---------------------------------------------------------------- NFO 回写

def _set(root, tag: str, value) -> None:
    el = root.find(tag)
    if el is None:
        el = ET.SubElement(root, tag)
    el.text = "" if value is None else str(value)


def _replace_list(root, tag: str, values) -> None:
    for el in list(root.findall(tag)):
        root.remove(el)
    for v in values or []:
        if str(v or "").strip():
            el = ET.SubElement(root, tag)
            el.text = str(v).strip()


def _replace_actors(root, names) -> None:
    existing = {}
    for el in root.findall("actor"):
        name = _find_text(el, "name")
        if name and name not in existing:
            existing[name] = el
    for el in list(root.findall("actor")):
        root.remove(el)
    for name in names or []:
        name = str(name or "").strip()
        if not name:
            continue
        if name in existing:
            root.append(existing[name])
            continue
        actor = ET.SubElement(root, "actor")
        ET.SubElement(actor, "name").text = name


def _set_rating(root, value) -> None:
    v = _fnum(value)
    if v <= 0:
        return
    _set(root, "rating", "%.1f" % v)
    ratings = root.find("ratings")
    if ratings is not None:
        for node in ratings.findall("rating"):
            target = node.find("value")
            if target is None:
                target = ET.SubElement(node, "value")
            target.text = "%.1f" % v


def _serialize(root) -> str:
    try:
        ET.indent(root, space="  ")
    except AttributeError:  # Python < 3.9
        pass
    body = ET.tostring(root, encoding="unicode")
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes" ?>\n'
            + body + "\n")


def patch_main(text: str, fields: dict) -> str:
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return text
    for key in ("title", "original_title", "plot", "tagline", "runtime",
                "collection", "trailer", "english_title"):
        if key in fields:
            tag = "originaltitle" if key == "original_title" else (
                "set" if key == "collection" else key)
            _set(root, tag, fields.get(key))
    if "year" in fields:
        _set(root, "year", fields.get("year"))
    if "rating" in fields:
        _set_rating(root, fields.get("rating"))
    if "certification" in fields:
        _set(root, "mpaa", fields.get("certification"))
        _set(root, "certification", fields.get("certification"))
    for key, tag in (("genres", "genre"), ("countries", "country"),
                     ("studios", "studio"), ("tags", "tag"),
                     ("directors", "director"), ("writers", "credits")):
        if key in fields:
            _replace_list(root, tag, fields.get(key))
    if "actors" in fields:
        _replace_actors(root, fields.get("actors"))
    return _serialize(root)


def patch_season(text: str, fields: dict) -> str:
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return text
    if "title" in fields:
        _set(root, "name", fields.get("title"))
        # 飞牛影视解析季标题读的是 <title>，必须和 <name> 同步更新
        _set(root, "title", fields.get("title"))
    if "plot" in fields:
        _set(root, "plot", fields.get("plot"))
    return _serialize(root)


def patch_episode(text: str, fields: dict) -> str:
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return text
    if "title" in fields:
        _set(root, "title", fields.get("title"))
    if "plot" in fields:
        _set(root, "plot", fields.get("plot"))
        _set(root, "outline", fields.get("plot"))
    if "aired" in fields:
        _set(root, "aired", fields.get("aired"))
    if "runtime" in fields:
        _set(root, "runtime", _num(fields.get("runtime")))
    if "rating" in fields:
        v = _fnum(fields.get("rating"))
        _set(root, "rating", ("%.1f" % v) if v > 0 else "")
    return _serialize(root)


# ---------------------------------------------------------------- 生成缓存

def _season_map(key: str, item: dict, season_nos) -> dict:
    data = _load_meta(key)
    seasons = data.get("seasons") or []
    if not seasons:
        return {}
    try:
        return scrape_tmdb.season_map_for(
            item.get("name") or "",
            {"seasons": seasons,
             "order": item.get("order") or "",
             "order_group": item.get("order_group") or ""},
            season_nos)
    except Exception:
        return {}


def _fetch_main_meta(item: dict, override) -> dict:
    kind, tmdb_id = item_kind_tmdb(item)
    if not tmdb_id:
        raise ValueError("作品还没有匹配 TMDB")
    meta = (scrape_tmdb.tv_meta(tmdb_id) if kind == "tv"
            else scrape_tmdb.movie_meta(tmdb_id))
    return scrape_override.apply_meta(meta, override)


def ensure_main(item: dict, override=None) -> tuple[str, dict, str]:
    """读取或生成主 NFO，返回 (key, fields, text)。"""
    key = cache_key(item.get("kind"), item.get("tmdb_id"), item.get("path"))
    path = main_path(key)
    text = _read_text(path)
    if not text:
        meta = _fetch_main_meta(item, override)
        kind, _ = item_kind_tmdb(item)
        if kind == "tv":
            text = scrape_nfo.build_tvshow_nfo(meta)
        else:
            video_name = os.path.basename(item.get("path") or "")
            text = scrape_nfo.build_movie_nfo(
                meta, original_filename=video_name)
        _write_text(path, text)
        season_nos = item_season_nos(item)
        smap = {}
        try:
            smap = scrape_tmdb.season_map_for(
                item.get("name") or "", meta, season_nos)
        except Exception:
            smap = {}
        _save_meta(key, {
            "kind": kind,
            "tmdb_id": int(meta.get("tmdb_id") or item.get("tmdb_id") or 0),
            "name": item.get("name") or "",
            "poster": scrape_tmdb.image_url(meta.get("poster_path"), "w342"),
            "fanart": scrape_tmdb.image_url(meta.get("fanart_path"), "w1280"),
            "seasons": [{
                "season": int(s.get("season") or 0),
                "name": s.get("name") or s.get("title") or "",
                "poster_path": s.get("poster_path") or "",
            } for s in (meta.get("seasons") or [])],
            "season_map": {str(k): int(v) for k, v in smap.items()},
            "season_images": {},
        })
    return key, parse_main(text), text


def _main_fields_from_meta(item: dict, meta: dict) -> dict:
    return {
        "title": meta.get("title") or item.get("name") or "",
        "original_title": meta.get("original_title") or "",
        "year": str(meta.get("year") or ""),
        "plot": meta.get("plot") or "",
        "tagline": meta.get("tagline") or "",
        "rating": meta.get("rating") or 0,
        "runtime": meta.get("runtime") or 0,
        "genres": meta.get("genres") or [],
        "countries": meta.get("countries") or [],
        "studios": meta.get("studios") or [],
        "actors": [a.get("name") for a in (meta.get("actors") or [])
                   if a.get("name")],
        "directors": meta.get("directors") or [],
        "writers": meta.get("writers") or [],
        "certification": meta.get("certification") or "",
        "tags": meta.get("tags") or [],
        "collection": meta.get("collection") or "",
        "trailer": meta.get("trailer") or "",
        "english_title": meta.get("english_title") or "",
    }


def _cached_season_fields(key: str) -> dict:
    out = {}
    try:
        names = os.listdir(str(CACHE_DIR))
    except OSError:
        return out
    prefix = key + ".s"
    for name in names:
        if not (name.startswith(prefix) and name.endswith(".nfo")):
            continue
        mid = name[len(prefix):-4]
        if "e" in mid:
            continue
        try:
            no = int(mid)
        except ValueError:
            continue
        fields = parse_season(_read_text(str(CACHE_DIR / name)))
        if fields:
            out[str(no)] = fields
    return out


def _cached_episode_fields(key: str) -> dict:
    out = {}
    try:
        names = os.listdir(str(CACHE_DIR))
    except OSError:
        return out
    prefix = key + ".s"
    for name in names:
        if not (name.startswith(prefix) and name.endswith(".nfo")):
            continue
        mid = name[len(prefix):-4]
        if "e" not in mid:
            continue
        try:
            sno, ep = mid.split("e", 1)
            sno, ep = int(sno), int(ep)
        except ValueError:
            continue
        fields = parse_episode(_read_text(str(CACHE_DIR / name)))
        if fields:
            out["%d:%d" % (sno, ep)] = fields
    return out


def main_payload(item: dict, override=None, season_nos=None) -> dict:
    key, fields, _text = ensure_main(item, override)
    data = _load_meta(key)
    smap = data.get("season_map") or {}
    back = {}
    for local, sno in smap.items():
        try:
            back[int(sno)] = int(local)
        except (TypeError, ValueError):
            continue
    # 把缓存里的季/集字段按本地季号返回给弹窗
    seasons = {}
    for sno, sf in _cached_season_fields(key).items():
        seasons[str(back.get(int(sno), int(sno)))] = sf
    episodes = {}
    for k, ef in _cached_episode_fields(key).items():
        try:
            sno, ep = k.split(":", 1)
        except ValueError:
            continue
        local = back.get(int(sno), int(sno))
        episodes["%d:%s" % (local, ep)] = ef
    return {
        "key": key,
        "fields": fields,
        "seasons": seasons,
        "episodes": episodes,
        "season_map": smap,
        "poster": data.get("poster") or "",
        "fanart": data.get("fanart") or "",
    }


def ensure_season(item: dict, override, display_no: int) -> dict:
    key, main_fields, _text = ensure_main(item, override)
    data = _load_meta(key)
    smap = data.get("season_map") or {}
    sno = int(smap.get(str(int(display_no)), display_no))
    ov = scrape_override.parse(override)
    spath = season_path(key, sno)
    stext = _read_text(spath)
    sm = None
    if not stext:
        kind, tmdb_id = item_kind_tmdb(item)
        if kind != "tv":
            raise ValueError("只有剧集才有季 NFO")
        try:
            sm = scrape_tmdb.season_meta_for(
                {"tmdb_id": tmdb_id,
                 "order": item.get("order") or "",
                 "order_group": item.get("order_group") or ""}, sno)
        except Exception as e:
            # 「没有这一季」可以生成空季；网络/解析失败必须抛错，
            # 否则会把空季写进缓存，之后一直读坏数据
            if "没有这一季" in str(e):
                sm = {"season": sno, "title": "", "plot": "", "episodes": []}
            else:
                raise ValueError("加载第 %d 季信息失败：%s" % (display_no, e))
        sm = scrape_override.apply_season(
            sm, scrape_override.season_override(ov, display_no))
        stext = scrape_nfo.build_season_nfo(sno, sm)
        _write_text(spath, stext)
        # 同一批生成该季所有集的 NFO（展开一季才生成，避免打开弹窗就全量请求）
        show = dict(main_fields)
        show["tmdb_id"] = int(item.get("tmdb_id") or 0)
        ep_meta_map = {int(e.get("episode") or 0): e
                       for e in (sm.get("episodes") or [])}
        for ep_no, em0 in ep_meta_map.items():
            em = scrape_override.apply_episode(
                em0, scrape_override.episode_override(ov, display_no, ep_no))
            ep = {"season": display_no, "episode": ep_no,
                  "title": em0.get("title") or "",
                  "aired": em0.get("aired") or ""}
            text = scrape_nfo.build_episode_nfo(
                show, ep, em, season_override=sno)
            _write_text(episode_path(key, sno, ep_no), text)
        images = data.get("season_images") or {}
        images[str(sno)] = {
            "poster": scrape_tmdb.image_url(
                (sm or {}).get("poster_path"), "w342"),
            "episodes": {
                str(int(e.get("episode") or 0)): scrape_tmdb.image_url(
                    e.get("still_path"), "w300")
                for e in ((sm or {}).get("episodes") or [])},
        }
        _patch_meta(key, season_images=images)
        data = _load_meta(key)
    images = (data.get("season_images") or {}).get(str(sno)) or {}
    episodes = {}
    for key2, ef in _cached_episode_fields(key).items():
        try:
            s2, e2 = key2.split(":", 1)
        except ValueError:
            continue
        if int(s2) == sno:
            ef = dict(ef)
            ef["still"] = ((images.get("episodes") or {}).get(e2) or "")
            episodes[e2] = ef
    return {
        "key": key,
        "season": int(display_no),
        "season_no": sno,
        "fields": parse_season(stext),
        "episodes": episodes,
        "poster": images.get("poster") or "",
    }


def ensure_episode(item: dict, override, display_no: int,
                   episode_no: int) -> dict:
    payload = ensure_season(item, override, display_no)
    key = payload["key"]
    sno = payload["season_no"]
    fields = payload["episodes"].get(str(int(episode_no))) or {}
    return {"key": key, "season": int(display_no), "season_no": sno,
            "episode": int(episode_no), "fields": fields}


# ---------------------------------------------------------------- 保存

def save(key: str, item: dict, override: dict, main: dict | None = None,
         seasons: dict | None = None, episodes: dict | None = None) -> dict:
    """把表单字段写回缓存 NFO，返回写文件数。"""
    written = 0
    if main:
        text = _read_text(main_path(key))
        if not text:
            key, _fields, text = ensure_main(item, override)
        _write_text(main_path(key), patch_main(text, main))
        written += 1
    if seasons:
        key, main_fields, _text = ensure_main(item, override)
        data = _load_meta(key)
        smap = data.get("season_map") or {}
        for no_str, fields in seasons.items():
            try:
                no = int(no_str)
            except (TypeError, ValueError):
                continue
            sno = int(smap.get(str(no), no))
            spath = season_path(key, sno)
            stext = _read_text(spath)
            if not stext:
                ensure_season(item, override, no)
                stext = _read_text(spath)
            if stext:
                _write_text(spath, patch_season(stext, fields or {}))
                written += 1
    if episodes:
        key, main_fields, _text = ensure_main(item, override)
        data = _load_meta(key)
        smap = data.get("season_map") or {}
        for ek, fields in episodes.items():
            try:
                no_s, ep_s = str(ek).split(":", 1)
                no, ep = int(no_s), int(ep_s)
            except (TypeError, ValueError):
                continue
            sno = int(smap.get(str(no), no))
            epath = episode_path(key, sno, ep)
            etext = _read_text(epath)
            if not etext:
                ensure_season(item, override, no)
                etext = _read_text(epath)
            if etext:
                _write_text(epath, patch_episode(etext, fields or {}))
                written += 1
    return {"key": key, "written": written}


def season_map_for_item(key: str) -> dict:
    return _load_meta(key).get("season_map") or {}


# ---------------------------------------------------------------- 任务写入

class CachedNfo:
    """任务执行时读取缓存 NFO。"""

    def __init__(self, key: str):
        self.key = key

    def main_text(self) -> str:
        return _read_text(main_path(self.key))

    def season_text(self, season_no: int) -> str:
        return _read_text(season_path(self.key, season_no))

    def episode_text(self, season_no: int, episode_no: int) -> str:
        return _read_text(episode_path(self.key, season_no, episode_no))


def from_item(item: dict, meta: dict):
    """校验 override.nfo_key 指向的 NFO 是否属于当前 TMDB 条目。"""
    ov = scrape_override.parse(item.get("override") or item.get("override_json"))
    key = str(ov.get("nfo_key") or "").strip()
    if not key or not os.path.isfile(main_path(key)):
        return None
    fields = parse_main(_read_text(main_path(key)))
    if int(fields.get("tmdb_id") or 0) != int((meta or {}).get("tmdb_id") or 0):
        return None
    return CachedNfo(key)


def retarget(text: str, poster: str = "", fanart: str = "") -> str:
    """把缓存里的 poster.jpg / fanart.jpg 换成实际文件名。"""
    if poster and poster != "poster.jpg":
        text = text.replace(">poster.jpg<", ">%s<" % poster)
    if fanart and fanart != "fanart.jpg":
        text = text.replace(">fanart.jpg<", ">%s<" % fanart)
    return text


def with_fileinfo(text: str, fileinfo: str) -> str:
    """缓存 NFO 在编辑时没跑 ffprobe，写入媒体前补上 fileinfo。"""
    if not fileinfo or "<fileinfo>" in text:
        return text
    for tag in ("</movie>", "</episodedetails>"):
        if tag in text:
            return text.replace(tag, fileinfo + tag, 1)
    return text


def delete_key(key: str) -> int:
    key = str(key or "").strip()
    if not key:
        return 0
    n = 0
    try:
        names = os.listdir(str(CACHE_DIR))
    except OSError:
        return 0
    for name in names:
        if name == key + ".json" or name.startswith(key + "."):
            try:
                os.remove(str(CACHE_DIR / name))
                n += 1
            except OSError:
                pass
    return n
