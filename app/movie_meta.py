"""TMDB 账号配置：只用用户自己的 API Key 与代理地址。

设计原则：
- key 只保存在本机 config.json（权限 600），不内置、不上传、不记录到日志
- 兼容 v3 API Key 与 v4 Read Access Token（以 eyJ 开头时按 Bearer 发送）
- 代理留空直连；填写时自动补 http:// 前缀
"""
from __future__ import annotations

import httpx
import threading

from . import config

API_BASE = "https://api.themoviedb.org/3"

DEFAULTS = {
    "api_key": "",
    "proxy": "",
}


def _normalize_proxy(value: str) -> str:
    v = str(value or "").strip()
    if not v:
        return ""
    if "://" not in v:
        v = "http://" + v
    return v


def get_settings(mask: bool = False) -> dict:
    raw = dict(config.get_settings().get("movie_meta") or {})
    out = dict(DEFAULTS)
    for k in DEFAULTS:
        if k in raw:
            out[k] = raw.get(k) or ""
    out["api_key"] = str(out["api_key"]).strip()
    out["proxy"] = str(out["proxy"]).strip()
    out["configured"] = bool(out["api_key"])
    out["api_key_len"] = len(out["api_key"])
    out["masked"] = False
    if mask and out["api_key"]:
        # 掩码长度与真实 key 一致，前端据此显示对应数量的圆点
        out["api_key"] = "•" * out["api_key_len"]
        out["masked"] = True
    return out


def save_settings(patch: dict) -> dict:
    cur = get_settings()
    old_proxy = _normalize_proxy(cur.get("proxy") or "")
    for k in DEFAULTS:
        if k not in (patch or {}) or patch.get(k) is None:
            continue
        text = str(patch.get(k) or "").strip()
        # 前端回传的掩码不覆盖真实值
        if k == "api_key" and ("•" in text or text == "******"):
            continue
        cur[k] = _normalize_proxy(text) if k == "proxy" else text
    config.update_settings({"movie_meta": {
        "api_key": cur.get("api_key") or "",
        "proxy": cur.get("proxy") or "",
    }})
    if _normalize_proxy(cur.get("proxy") or "") != old_proxy:
        close_clients()
    return get_settings(mask=True)


def _auth(key: str) -> tuple[dict, dict]:
    """返回 (headers, params)。v4 token 走 Bearer，v3 key 走 query。"""
    key = (key or "").strip()
    if key.startswith("eyJ"):
        return {"Authorization": "Bearer " + key}, {}
    return {}, {"api_key": key}


def make_client(proxy: str = "") -> httpx.Client:
    kwargs = {"timeout": 15, "follow_redirects": True,
              "headers": {"Accept": "application/json"},
              "limits": httpx.Limits(max_connections=20,
                                     max_keepalive_connections=10,
                                     keepalive_expiry=30.0)}
    px = _normalize_proxy(proxy)
    if px:
        kwargs["proxy"] = px
    return httpx.Client(**kwargs)


_CLIENTS: dict[str, httpx.Client] = {}
_CLIENTS_LOCK = threading.Lock()


def get_client(proxy: str = "") -> httpx.Client:
    """按代理配置复用同一个连接池，避免每次请求重新 TLS 握手。"""
    px = _normalize_proxy(proxy)
    with _CLIENTS_LOCK:
        c = _CLIENTS.get(px)
        if c is not None and not c.is_closed:
            return c
        c = make_client(px)
        _CLIENTS[px] = c
        return c


def close_clients() -> None:
    """关闭并清空连接池（应用退出或代理配置变化时调用）。"""
    with _CLIENTS_LOCK:
        for c in _CLIENTS.values():
            try:
                c.close()
            except Exception:
                pass
        _CLIENTS.clear()


def test_connection(api_key: str = "", proxy: str | None = None) -> dict:
    cur = get_settings()
    key = str(api_key or "").strip()
    if not key or "•" in key or key == "******":
        key = cur["api_key"]
    if not key:
        raise ValueError("请先填写 TMDB API Key")
    px = cur["proxy"] if proxy is None else _normalize_proxy(proxy)
    headers, params = _auth(key)
    try:
        with make_client(px) as client:
            r = client.get(API_BASE + "/configuration",
                           headers=headers, params=params)
    except Exception as e:
        # 不把异常原文拼进提示，避免代理/URL 里的敏感信息被带到前端
        if isinstance(e, httpx.TimeoutException):
            msg = "连接超时"
        elif isinstance(e, httpx.ConnectError):
            msg = "网络不可达"
        else:
            msg = e.__class__.__name__
        hint = "，请检查代理地址" if px else "，可尝试填写代理地址"
        raise ValueError(f"连接 TMDB 失败：{msg}{hint}")
    if r.status_code == 401:
        raise ValueError("API Key 无效或已停用，请检查后重试")
    if r.status_code == 403:
        raise ValueError("TMDB 拒绝访问（403），请检查 API Key 权限")
    if r.status_code == 429:
        raise ValueError("请求过于频繁（429），请稍后再试")
    if r.status_code >= 400:
        raise ValueError(f"TMDB 返回 HTTP {r.status_code}")
    return {"ok": True}

def search_movies(query: str, year: str = "") -> list:
    """按片名搜索电影，返回卡片所需字段（中文名、年份、海报）。"""
    cur = get_settings()
    if not cur["api_key"]:
        raise ValueError("请先填写 TMDB API Key")
    q = str(query or "").strip()
    if not q:
        raise ValueError("请输入电影名")
    headers, params = _auth(cur["api_key"])
    params = dict(params)
    params.update({"query": q, "language": "zh-CN",
                   "include_adult": "false", "page": 1})
    y = str(year or "").strip()
    if y:
        params["year"] = y
    try:
        client = get_client(cur["proxy"])
        r = client.get(API_BASE + "/search/movie",
                       headers=headers, params=params)
    except Exception as e:
        if isinstance(e, httpx.TimeoutException):
            msg = "连接超时"
        elif isinstance(e, httpx.ConnectError):
            msg = "网络不可达"
        else:
            msg = e.__class__.__name__
        raise ValueError(f"连接 TMDB 失败：{msg}，请检查代理或接口地址")
    if r.status_code == 401:
        raise ValueError("TMDB API Key 无效或已停用")
    if r.status_code == 429:
        raise ValueError("请求过于频繁（429），请稍后再试")
    if r.status_code >= 400:
        raise ValueError(f"TMDB 返回 HTTP {r.status_code}")
    try:
        data = r.json()
    except Exception:
        raise ValueError("TMDB 返回内容无法解析")
    out = []
    for m in (data.get("results") or []):
        rd = str(m.get("release_date") or "")
        poster = str(m.get("poster_path") or "")
        out.append({
            "id": m.get("id"),
            "title": m.get("title") or m.get("original_title") or "",
            "original_title": m.get("original_title") or "",
            "year": rd[:4] if rd else "",
            "poster": ("https://image.tmdb.org/t/p/w342" + poster) if poster else "",
            "overview": m.get("overview") or "",
            "popularity": m.get("popularity") or 0,
        })
    return out

