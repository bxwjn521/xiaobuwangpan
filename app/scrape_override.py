"""刮削元信息覆盖：用户手动编辑的 NFO 字段与海报来源。

override 结构：::

    {
      "title": "...", "original_title": "...", "year": "2021",
      "plot": "...", "rating": 7.1, "runtime": 134,
      "genres": ["动作"], "actors": ["..."],
      "poster_mode": "tmdb|url|local",
      "poster_url": "https://...",
      "poster_local": "随机文件名.jpg",
      "seasons": {"1": {"title": "...", "plot": "...",
                         "poster_mode": "...", "poster_url": "...",
                         "poster_local": "..."}},
      "episodes": {"1:1": {"title": "...", "plot": "...", "aired": "...",
                            "still_mode": "...", "still_url": "...",
                            "still_local": "..."}}
    }
"""
from __future__ import annotations

import ipaddress
import json
import os
import shutil
import socket
from urllib.parse import urlparse

from . import paths

CACHE_DIR = paths.DATA_DIR / "scrape_override"

META_KEYS = ("title", "original_title", "year", "plot", "rating",
             "runtime", "genres", "actors", "tagline", "countries",
             "studios", "directors", "writers", "certification", "tags",
             "collection", "trailer", "english_title")
SEASON_KEYS = ("title", "plot")
EPISODE_KEYS = ("title", "plot", "aired", "runtime", "rating")


def parse(raw) -> dict:
    if not raw:
        return {}
    if isinstance(raw, dict):
        return raw
    try:
        out = json.loads(raw)
        return out if isinstance(out, dict) else {}
    except Exception:
        return {}


def deleted_seasons(raw) -> set:
    """手动删除的整季季号（刮削写 NFO 时整季跳过）。"""
    out = set()
    for x in (parse(raw).get("deleted_seasons") or []):
        try:
            out.add(int(x))
        except (TypeError, ValueError):
            continue
    return out


def _merge(dst: dict, src: dict, keys) -> None:
    for key in keys:
        if key in src and src[key] is not None:
            dst[key] = src[key]


def apply_meta(meta: dict, raw) -> dict:
    """把用户编辑的主信息合并进 TMDB meta。"""
    ov = parse(raw)
    if not ov:
        return meta
    _merge(meta, ov, META_KEYS)
    mode = str(ov.get("poster_mode") or "").strip().lower()
    if mode == "local" and ov.get("poster_local"):
        meta["poster_local"] = ov.get("poster_local") or ""
        meta.pop("poster_url", None)
    elif mode == "url" and ov.get("poster_url"):
        meta["poster_url"] = ov.get("poster_url") or ""
        meta.pop("poster_local", None)
    return meta


def season_override(raw, season_no: int) -> dict:
    return (parse(raw).get("seasons") or {}).get(str(int(season_no))) or {}


def episode_override(raw, season_no: int, episode_no: int) -> dict:
    return (parse(raw).get("episodes") or {}).get(
        "%d:%d" % (int(season_no), int(episode_no))) or {}


def apply_season(season_meta: dict, ov: dict) -> dict:
    sm = dict(season_meta or {})
    if not ov:
        return sm
    _merge(sm, ov, SEASON_KEYS)
    mode = str(ov.get("poster_mode") or "").strip().lower()
    if mode == "local" and ov.get("poster_local"):
        sm["poster_local"] = ov.get("poster_local") or ""
        sm.pop("poster_url", None)
    elif mode == "url" and ov.get("poster_url"):
        sm["poster_url"] = ov.get("poster_url") or ""
        sm.pop("poster_local", None)
    return sm


def apply_episode(ep_meta: dict, ov: dict) -> dict:
    em = dict(ep_meta or {})
    if not ov:
        return em
    _merge(em, ov, EPISODE_KEYS)
    mode = str(ov.get("still_mode") or "").strip().lower()
    if mode == "local" and ov.get("still_local"):
        em["still_local"] = ov.get("still_local") or ""
        em.pop("still_url", None)
    elif mode == "url" and ov.get("still_url"):
        em["still_url"] = ov.get("still_url") or ""
        em.pop("still_local", None)
    return em


def image_source(meta: dict, kind: str = "poster"):
    """返回 (mode, value)：local / url / tmdb。"""
    local = str(meta.get(kind + "_local") or "").strip()
    url = str(meta.get(kind + "_url") or "").strip()
    path = str(meta.get(kind + "_path") or "").strip()
    if local:
        return "local", local
    if url:
        return "url", url
    return "tmdb", path


def local_path(name: str) -> str:
    """允许读取上传缓存目录，或 DATA_DIR 下的相对路径（scrape_img/<id>/x.jpg）。"""
    raw = str(name or "").strip()
    if not raw:
        return ""
    if "/" in raw or "\\" in raw:
        rel = raw.replace("\\", "/").lstrip("/")
        root = paths.DATA_DIR.resolve()
        p = (root / rel).resolve()
        try:
            p.relative_to(root)
        except ValueError:
            return ""
        return str(p) if p.is_file() else ""
    base = os.path.basename(raw)
    if not base:
        return ""
    p = CACHE_DIR / base
    try:
        if p.is_file():
            return str(p)
    except OSError:
        pass
    return ""


_FAKE_IP_NET = ipaddress.ip_network("198.18.0.0/15")


def safe_image_url(url: str) -> str:
    """只允许公网 http/https 图片，拒绝内网/本机地址，防 SSRF。"""
    u = str(url or "").strip()
    parsed = urlparse(u)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("图片地址必须是 http/https")
    host = parsed.hostname.lower()
    # TMDB 官方图床：部分网络会把它们解析到 198.18.x.x（fake-ip），
    # 不能按内网拒绝，否则 URL 海报/季图会报「图片地址不允许指向内网」。
    if host == "image.tmdb.org" or host == "media.themoviedb.org":
        return u
    try:
        infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80))
    except Exception:
        raise ValueError("图片域名无法解析")
    for info in infos:
        addr = info[4][0]
        try:
            ip = ipaddress.ip_address(addr)
        except ValueError:
            continue
        # 代理/TUN 的 fake-ip 段（198.18.0.0/15）：实际出口是外网，放行。
        # 真正的内网地址（10/172.16/192.168/127/169.254 等）仍然拒绝。
        if ip.version == 4 and ip in _FAKE_IP_NET:
            continue
        if (ip.is_private or ip.is_loopback or ip.is_link_local
                or ip.is_reserved or ip.is_multicast):
            raise ValueError("图片地址不允许指向内网")
    return u


def copy_local_image(src_name: str, dest: str) -> None:
    src = local_path(src_name)
    if not src:
        raise ValueError("本地海报缓存不存在")
    os.makedirs(os.path.dirname(dest) or ".", exist_ok=True)
    shutil.copyfile(src, dest)


def cleanup_item(raw) -> int:
    """删除某个作品 override 里引用的本地缓存图片和 NFO。"""
    ov = parse(raw)
    names = []
    if ov.get("poster_local"):
        names.append(ov["poster_local"])
    for s in (ov.get("seasons") or {}).values():
        if isinstance(s, dict) and s.get("poster_local"):
            names.append(s["poster_local"])
    for e in (ov.get("episodes") or {}).values():
        if isinstance(e, dict) and e.get("still_local"):
            names.append(e["still_local"])
    n = 0
    for name in names:
        p = local_path(name)
        if p:
            try:
                os.remove(p)
                n += 1
            except OSError:
                pass
    key = str(ov.get("nfo_key") or "").strip()
    if key:
        try:
            from . import scrape_nfo_cache
            n += scrape_nfo_cache.delete_key(key)
        except Exception:
            pass
    return n


def cleanup_orphans(max_age_seconds: int = 7 * 86400) -> int:
    """清理超过 N 天、没被任务引用的缓存图片。"""
    try:
        base = CACHE_DIR
        if not base.is_dir():
            return 0
        import time
        cutoff = time.time() - max_age_seconds
        n = 0
        for name in os.listdir(base):
            p = base / name
            try:
                if p.is_file() and p.stat().st_mtime < cutoff:
                    p.unlink()
                    n += 1
            except OSError:
                pass
        return n
    except Exception:
        return 0
