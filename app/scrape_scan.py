"""刮削中心：扫描本地目录，识别作品 / 季 / 集。

识别规则（与主人确认）：
- 剧集：以文件夹名为主（剧名目录、季目录），文件名辅助解析季集号
- 电影：以文件名为主，文件夹名辅助片名/年份
- .strm 与普通视频文件同等对待
"""
from __future__ import annotations

import os
import re

from .media_parser import parse_media_name, detect_language

VIDEO_EXTS = {
    "mkv", "mp4", "avi", "mov", "wmv", "flv", "m2ts", "ts", "mts",
    "rmvb", "rm", "webm", "mpg", "mpeg", "vob", "iso", "m4v", "3gp",
    "f4v", "ogv", "asf", "m2v", "tp", "trp", "divx", "strm",
}

_SKIP_DIRS = {"@eaDir", "#recycle", "@Recycle", "lost+found", ".git"}

# 类别 → 识别类型
CATEGORY_KIND = {"movie": "movie", "tv": "tv", "anime": "tv",
                 "variety": "tv", "mixed": "auto"}
_DATE_TOKEN_RE = re.compile(
    r"(?<!\d)((?:19|20)\d{2})[._\-]?(\d{2})[._\-]?(\d{2})(?!\d)")

_SPECIAL_RE = re.compile(
    r"(?i)(?:^|[\s._\-])(?:sp|specials?|ova|oad|特别篇|特典|番外)(?:$|[\s._\-])")
_YEAR_RE = re.compile(r"(?<!\d)(19|20)\d{2}(?!\d)")

# 语种/版本目录：同一部作品的不同语言版本，拆成独立作品而不是季。
# 词表 + 「1~5 个汉字 + 语」（国语/粤语/英语/西班牙语…）。
_LANG_DIR_NAMES = {
    "原声", "双语", "中字", "简中", "繁中", "中英双语", "中英字幕",
    "国配", "台配", "港配", "国语配音", "粤语配音",
    "国粤双语", "国英双语", "中英双字", "简繁双字",
    "mandarin", "cantonese", "english", "japanese", "korean", "french",
    "german", "spanish", "russian", "thai", "italian", "portuguese",
    "hindi", "arabic", "dual audio",
}
_LANG_SUFFIX_RE = re.compile(r"(?:版|中字|中文字幕|字幕|无字|配音|音轨|双语)$")
# 通用分类目录：即使下面的子目录叫「国语/英语」，也不能当成同一部作品的语种版本。
_GENERIC_WORK_DIRS = {
    "电影", "影片", "movies", "movie", "电视剧", "剧集", "连续剧", "美剧",
    "韩剧", "日剧", "国产剧", "港剧", "台剧", "动漫", "动画", "番剧",
    "anime", "综艺", "纪录片", "下载", "未分类", "其他", "其它",
    "tv", "tvshows", "shows", "series",
}


def _is_language_dir(name: str) -> bool:
    t = str(name or "").strip()
    if not t:
        return False
    if t.lower() in _LANG_DIR_NAMES or t in _LANG_DIR_NAMES:
        return True
    if re.fullmatch(r"[\u4e00-\u9fff]{1,5}语", t):
        return True
    # 国语中字 / 英语版 / 原声版 等带后缀写法
    t2 = _LANG_SUFFIX_RE.sub("", t).strip()
    if t2 and t2 != t:
        if t2.lower() in _LANG_DIR_NAMES or t2 in _LANG_DIR_NAMES:
            return True
        if re.fullmatch(r"[\u4e00-\u9fff]{1,5}语", t2):
            return True
    return False


def _is_generic_work_dir(name: str) -> bool:
    return str(name or "").strip().lower() in _GENERIC_WORK_DIRS


def _category_kind(category: str, fallback: str = "auto") -> str:
    return CATEGORY_KIND.get(str(category or "").lower(), fallback)


def _aired_from_name(name: str) -> str:
    """从综艺文件名里提取播出日期（20240101 / 2024-01-01）。"""
    stem = os.path.splitext(str(name or ""))[0]
    m = _DATE_TOKEN_RE.search(stem)
    if not m:
        return ""
    y, mo, d = m.group(1), m.group(2), m.group(3)
    if 1 <= int(mo) <= 12 and 1 <= int(d) <= 31:
        return "%s-%s-%s" % (y, mo, d)
    return ""


def _variety_year_seasons(videos: list, root: str) -> dict:
    """综艺把 2023/2024 这类年份目录按顺序映射成季 1、2、3。"""
    years = set()
    for path, _name, _size in videos:
        parts = os.path.relpath(path, root).split(os.sep)[:-1]
        for part in parts:
            if re.fullmatch(r"(?:19|20)\d{2}", part):
                years.add(int(part))
    return {year: i + 1 for i, year in enumerate(sorted(years))}


def _natural_key(text: str):
    return [int(p) if p.isdigit() else p.lower()
            for p in re.split(r"(\d+)", str(text or ""))]


def is_video(name: str) -> bool:
    m = re.search(r"\.([A-Za-z0-9]{1,8})$", str(name or ""))
    return bool(m and m.group(1).lower() in VIDEO_EXTS)


def _is_sample(name: str) -> bool:
    base = os.path.splitext(os.path.basename(name))[0]
    return bool(re.search(r"(?i)(?:^|[\s._\-])(?:sample|trailer|预告|花絮)(?:$|[\s._\-])", base))


def _season_from_dir(name: str):
    t = str(name or "").strip()
    if _SPECIAL_RE.search(t):
        return 0
    m = re.search(r"第\s*([0-9零〇一二两三四五六七八九十百]+)\s*[季部]", t)
    if m:
        n = _cjk_int(m.group(1))
        if n is not None:
            return n
    m = re.search(r"(?i)(?<![A-Za-z0-9])season[\s._-]*(\d{1,2})(?!\d)", t)
    if m:
        return int(m.group(1))
    m = re.search(r"(?<![A-Za-z0-9])S(\d{1,2})(?![A-Za-z0-9])", t, re.I)
    if m:
        return int(m.group(1))
    m = re.fullmatch(r"\s*0*([1-9]\d?)\s*", t)
    if m:
        return int(m.group(1))
    return None


_CJK = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
        "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}

# 电影文件名/目录名里的技术标记（清洗标题时去掉）
_MOVIE_TECH_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9])(?:2160p|1080p|1080i|720p|576p|480p|4k|8k|uhd|hdr10?|"
    r"dolby[ ._-]?vision|dv|x264|x265|h\.?264|h\.?265|hevc|avc|av1|10bit|8bit|"
    r"web[ ._-]?dl|web[ ._-]?rip|webrip|blu[ ._-]?ray|bluray|bdrip|brrip|remux|"
    r"dvdrip|hdtv|hdrip|aac|ac3|e[ ._-]?ac3|dts(?:[ ._-]?hd)?|truehd|flac|atmos|"
    r"ddp?[ ._-]?5[ ._-]?1|dd[ ._-]?5[ ._-]?1|国语|粤语|英语|中英|中字|简中|繁中|"
    r"双语|内封|外挂|字幕|无删减|导演剪辑版)(?![A-Za-z0-9])"
)

_BRACKET_RE = re.compile(r"[\[\(（【]([^\]\)）】]*)[\]\)）】]")


def _year_in(text: str) -> str:
    """优先取括号里的年份，其次取独立年份 token。"""
    s = str(text or "")
    for m in _BRACKET_RE.finditer(s):
        y = re.search(r"(?<!\d)(19|20)\d{2}(?!\d)", m.group(1))
        if y:
            return y.group(0)
    m = re.search(r"(?<!\d)(19|20)\d{2}(?!\d)", s)
    return m.group(0) if m else ""


def clean_movie_title(text: str, strip_ext: bool = True) -> str:
    """清洗电影片名：保留数字/续集号/冒号/缩写点，去掉年份与技术标记。"""
    s = str(text or "")
    if strip_ext:
        s = re.sub(r"\.(?:[A-Za-z0-9]{1,8})$", "", s)
    s = _BRACKET_RE.sub(
        lambda m: " " if (_year_in(m.group(1)) or _MOVIE_TECH_RE.search(m.group(1)))
        else m.group(0), s)
    s = re.sub(r"(?<!\d)(19|20)\d{2}(?!\d)", " ", s)
    had_tech = bool(_MOVIE_TECH_RE.search(s))
    s = _MOVIE_TECH_RE.sub(" ", s)
    if had_tech:
        # 发布名尾部的 -GROUP
        s = re.sub(r"-[A-Za-z0-9]{2,10}$", " ", s)
    # 保护 E.T. / U.S.A. 这类缩写点，其余点当作分隔符
    s = re.sub(r"(?<![A-Za-z])(?:[A-Z]\.){2,}",
               lambda m: m.group(0).replace(".", "\x00"), s)
    s = re.sub(r"[._]+", " ", s)
    s = s.replace("\x00", ".")
    if not s.strip():
        # 《1917》《2012》这类片名本身就是年份：去掉年份/技术标记后为空时，
        # 取 original 的第一个非年份 token（没有则保留原年份 token）。
        _orig = str(text or "")
        _base = _MOVIE_TECH_RE.sub(" ", _orig)
        _base = re.sub(r"-[A-Za-z0-9]{2,10}$", " ", _base)
        _toks = [t for t in re.split(r"[._\s]+", _base)
                 if t and not re.fullmatch(r"(19|20)\d{2}", t)]
        if not _toks:
            _toks = [t for t in re.split(r"[._\s]+", _orig) if t]
        s = _toks[0] if _toks else ""
    s = re.sub(r"\s*[-–—]\s*$", "", s)
    s = re.sub(r"^\s*[-–—]\s*", "", s)
    s = re.sub(r"\s{2,}", " ", s)
    return s.strip(" ._-–—[](){}【】")


def _movie_title(name: str, parent: str):
    stem = os.path.splitext(name)[0]
    ft = clean_movie_title(stem)
    dt = clean_movie_title(parent, strip_ext=False)
    year = _year_in(parent) or _year_in(stem)
    title = ft
    if not ft:
        title = dt
    elif dt:
        nf = re.sub(r"\s+", "", ft).lower()
        nd = re.sub(r"\s+", "", dt).lower()
        # 目录名比文件名更完整时用目录名（如带副标题）
        if nf in nd:
            title = dt
    return title, year



def _cjk_int(text: str):
    t = str(text or "").strip()
    if not t:
        return None
    if t.isdigit():
        return int(t)
    if "百" in t:
        left, _, right = t.partition("百")
        base = (_CJK.get(left, 1) if left else 1) * 100
        return base + (_cjk_int(right) or 0)
    if "十" in t:
        left, _, right = t.partition("十")
        tens = _CJK.get(left, 1) if left else 1
        return tens * 10 + (_CJK.get(right, 0) if right else 0)
    if len(t) == 1 and t in _CJK:
        return _CJK[t]
    return None


def _clean_title(text: str, kind: str = "auto") -> tuple[str, str]:
    """从目录名提取（标题, 4 位年份）。

    使用电影标题清洗规则，保留数字/续集号（如 第8号当铺、法医秦明2清道夫），
    只去掉年份、分辨率、编码、字幕组等技术标记。
    """
    title = clean_movie_title(text, strip_ext=False)
    if not title:
        title = re.sub(r"[._]+", " ", str(text or "")).strip()
    year = _year_in(text)
    return title, year


def _walk_videos(root: str) -> list:
    out = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = [d for d in dirnames
                       if not d.startswith(".") and d not in _SKIP_DIRS
                       and d not in _EXTRA_DIRS]
        for fn in filenames:
            if not is_video(fn):
                continue
            if _is_sample(fn):
                continue
            p = os.path.join(dirpath, fn)
            try:
                size = os.path.getsize(p)
            except OSError:
                size = 0
            out.append((p, fn, size))
    out.sort(key=lambda x: _natural_key(os.path.relpath(x[0], root)))
    return out


def _looks_like_tv(root: str, videos: list) -> bool:
    hits = 0
    for path, name, _size in videos:
        rel = os.path.relpath(path, root)
        parts = rel.split(os.sep)[:-1]
        if any(_season_from_dir(p) is not None for p in parts):
            return True
        # 明确的 SxxExx / 第N集 标记，单个文件也可判定为剧集
        if re.search(r"(?i)(?:^|[.\s\[_-])S\d{1,2}E\d{1,2}", name) \
                or re.search(r"第\s*\d+\s*[集话期]", name):
            return True
        info = parse_media_name(name, kind="episode")
        if info.episode is not None:
            hits += 1
    # 纯数字后缀可能只是《流浪地球2》这类电影续集号：至少两个文件才判剧集
    return hits >= 2


_IP_SKIP_SUBS = {
    "花絮", "特典", "预告", "正片", "合集", "字幕", "ost", "原声",
    "制作特辑", "幕后", "extras", "featurettes", "trailers", "sample",
}


_CHAPTER_SUFFIX = "篇"


def _chapter_children(path: str, videos: list) -> list:
    """该目录下每个有视频的一级子目录都是「XX篇」时，返回这些子目录名。

    篇章（奔跑吧·共同富裕篇 / 黄河篇…）各自是独立作品，不当作季。
    """
    if not videos:
        return []
    if any(os.path.dirname(v[0]) == path for v in videos):
        return []
    try:
        subs = [e for e in os.listdir(path)
                if os.path.isdir(os.path.join(path, e))
                and not e.startswith(".") and e not in _SKIP_DIRS]
    except OSError:
        return []
    rel_first = {os.path.relpath(v[0], path).split(os.sep)[0] for v in videos}
    subs = [e for e in subs if e in rel_first]
    if len(subs) < 1:
        return []
    for e in subs:
        if _season_from_dir(e) is not None:
            return []
        if re.fullmatch(r"(?:19|20)\d{2}", e):
            return []
        if not e.strip().endswith(_CHAPTER_SUFFIX):
            return []
    return subs


# 附加内容目录：不拆成独立作品（有季目录时这些通常也不会出现视频）
_EXTRA_DIRS = {
    "花絮", "预告", "特典", "映像", "制作特辑", "幕后", "字幕", "subs", "sub",
    "scans", "extras", "featurettes", "trailers", "sample", "ost", "原声",
    "ncop", "nced", "op", "ed", "menu",
}


def _series_children(path: str, videos: list, category: str) -> list:
    """作品目录下的「非季目录」子文件夹：当作另一部作品（子系列/衍生剧）。

    排除：季目录（S01/Season 1/第N季）、特别篇（第 0 季）、年份目录、
    附加内容目录（花絮/字幕等）。「XX篇」由篇章规则处理。
    """
    if not videos:
        return []
    try:
        subs = [e for e in os.listdir(path)
                if os.path.isdir(os.path.join(path, e))
                and not e.startswith(".") and e not in _SKIP_DIRS]
    except OSError:
        return []
    rel_first = {os.path.relpath(v[0], path).split(os.sep)[0] for v in videos}
    out = []
    for e in subs:
        if e not in rel_first:
            continue
        if _season_from_dir(e) is not None:
            continue
        if re.fullmatch(r"(?:19|20)\d{2}", e):
            continue
        if e.strip().lower() in _EXTRA_DIRS:
            continue
        out.append(e)
    return out


def _language_children(path: str, videos: list) -> list:
    """返回「同一作品的不同语种版本」一级子目录名；不满足时返回 []。

    条件：作品目录下没有直接视频；有视频的一级子目录至少两个、全是语种目录；
    每个语种目录里是单部作品（一个视频，或像剧集）。父目录是「电影/剧集」
    这类分类目录时不拆，避免把分类目录当成一部作品。
    """
    if not videos:
        return []
    if any(os.path.dirname(v[0]) == path for v in videos):
        return []
    if _is_generic_work_dir(os.path.basename(path)):
        return []
    try:
        entries = [e for e in os.listdir(path)
                   if os.path.isdir(os.path.join(path, e))
                   and not e.startswith(".") and e not in _SKIP_DIRS]
    except OSError:
        return []
    rel_first = {os.path.relpath(v[0], path).split(os.sep)[0] for v in videos}
    subs = [e for e in entries if e in rel_first and _is_language_dir(e)]
    if len(subs) < 2 or set(subs) != rel_first:
        return []
    for e in subs:
        sub_videos = [v for v in videos
                      if os.path.relpath(v[0], path).split(os.sep)[0] == e]
        if len(sub_videos) == 1:
            continue
        if not _looks_like_tv(os.path.join(path, e), sub_videos):
            return []
    return sorted(subs, key=_natural_key)


def _build_language_works(path: str, langs: list, videos: list, scan_root: str,
                          kind: str, category: str, name: str) -> list:
    """把作品目录下的每个语种目录当独立作品，作品名取父目录名。"""
    out = []
    for lang in langs:
        sub = os.path.join(path, lang)
        sub_videos = [v for v in videos
                      if os.path.relpath(v[0], path).split(os.sep)[0] == lang]
        variant = os.path.relpath(sub, scan_root).replace(os.sep, "/")
        if variant in (".", ""):
            variant = lang
        for it in _works_in_dir(sub, sub_videos, kind, category, name):
            it["name"] = name
            it["variant"] = variant
            if it.get("kind") == "tv":
                it["group"] = name
            out.append(it)
    return out


def _movie_variant_info(file_path: str):
    """电影文件位于「作品/语种/文件」时返回 (作品目录, 语种目录)，否则 None。"""
    d = os.path.dirname(str(file_path or ""))
    lang = os.path.basename(d)
    if not _is_language_dir(lang):
        return None
    work = os.path.dirname(d)
    if _is_generic_work_dir(os.path.basename(work)):
        return None
    try:
        peers = [e for e in os.listdir(work)
                 if os.path.isdir(os.path.join(work, e)) and _is_language_dir(e)]
    except OSError:
        return None
    if len(peers) < 2:
        return None
    for e in peers:
        try:
            vids = [n for n in os.listdir(os.path.join(work, e))
                    if is_video(n) and not _is_sample(n)]
        except OSError:
            return None
        if len(vids) != 1:
            return None
    return work, d


def _apply_movie_language_variants(items: list, root: str) -> None:
    """电影类别：同一作品/国语、/英语 下的电影改用作品名，并记录语种路径。"""
    for it in items:
        info = _movie_variant_info(it.get("path") or "")
        if not info:
            continue
        work, lang_dir = info
        title, wyear = _clean_title(os.path.basename(work), "movie")
        if title:
            it["name"] = title
        if wyear and not it.get("year"):
            it["year"] = wyear
        it["variant"] = os.path.relpath(lang_dir, root).replace(os.sep, "/")


def _works_in_dir(path: str, videos: list, kind: str,
                  category: str, group: str = "", scan_root: str = "") -> list:
    """一个目录可能是一部作品、大 IP 容器，或若干「篇章」（拆成独立作品）。"""
    root = scan_root or path
    langs = _language_children(path, videos)
    if langs:
        title, _y = _clean_title(os.path.basename(path),
                                 "movie" if kind == "movie" else "episode")
        return _build_language_works(path, langs, videos, root, kind, category,
                                     title or os.path.basename(path))
    chapters = _chapter_children(path, videos)
    if chapters:
        out = []
        for sub in sorted(chapters, key=_natural_key):
            sp = os.path.join(path, sub)
            sub_videos = [v for v in videos
                          if os.path.relpath(v[0], path).split(os.sep)[0] == sub]
            if not sub_videos:
                continue
            for it in _works_in_dir(sp, sub_videos, kind, category,
                                    group or os.path.basename(path), root):
                out.append(it)
        if out:
            return out
    if _is_tv_container(path, videos):
        out = []
        for sub in sorted(os.listdir(path), key=_natural_key):
            sp = os.path.join(path, sub)
            if not os.path.isdir(sp):
                continue
            sub_videos = [v for v in videos
                          if os.path.relpath(v[0], path).split(os.sep)[0] == sub]
            if not sub_videos:
                continue
            for it in _works_in_dir(sp, sub_videos, kind, category,
                                    os.path.basename(path), root):
                out.append(it)
        if out:
            return out
    subs = _series_children(path, videos, category)
    if subs:
        out = []
        for sub in sorted(subs, key=_natural_key):
            sp = os.path.join(path, sub)
            sub_videos = [v for v in videos
                          if os.path.relpath(v[0], path).split(os.sep)[0] == sub]
            if not sub_videos:
                continue
            out.extend(_works_in_dir(sp, sub_videos, kind, category,
                                     group or os.path.basename(path), root))
        keep = [v for v in videos
                if os.path.relpath(v[0], path).split(os.sep)[0] not in subs]
        if keep:
            k = _detect_kind(path, keep, kind)
            if k == "tv":
                it = _build_tv(path, keep, category or "tv")
                # 父作品和拆出来的子系列同属一个「大 IP」分组，避免多出一条独立任务
                it["group"] = group or os.path.basename(path)
                out.insert(0, it)
            else:
                for vp, _n, vs in keep:
                    out.insert(0, _build_movie(vp, vs))
        if out:
            return out
    k = _detect_kind(path, videos, kind)
    if k == "tv":
        it = _build_tv(path, videos, category or "tv")
        if group:
            it["group"] = group
        return [it]
    out = []
    for vp, _n, vs in videos:
        out.append(_build_movie(vp, vs))
    return out


def _is_tv_container(path: str, videos: list) -> bool:
    """判断目录是不是「大 IP 容器」：下面多个子目录各是一部剧。

    例如 盗墓笔记/ 下有 盗墓笔记、盗墓笔记之沙海、老九门、重启之极海听雷…
    这些子目录都不是季目录（S01/Season 1/第N季/年份）时才展开。
    """
    if not videos:
        return False
    if any(os.path.dirname(v[0]) == path for v in videos):
        return False
    try:
        subs = [e for e in os.listdir(path)
                if os.path.isdir(os.path.join(path, e))
                and not e.startswith(".") and e not in _SKIP_DIRS]
    except OSError:
        return False
    if len(subs) < 2:
        return False
    for e in subs:
        if _season_from_dir(e) is not None:
            return False
        if re.fullmatch(r"(?:19|20)\d{2}", e):
            return False
        if e.strip().lower() in _IP_SKIP_SUBS:
            return False
    rel_first = {os.path.relpath(v[0], path).split(os.sep)[0] for v in videos}
    return all(e in rel_first for e in subs)


def _build_tv(root: str, videos: list, category: str = "tv") -> dict:
    show_name, show_year = _clean_title(os.path.basename(root), "episode")
    year_map = _variety_year_seasons(videos, root) if category == "variety" else {}
    seasons: dict[int, list] = {}
    for path, name, size in videos:
        rel = os.path.relpath(path, root)
        parts = rel.split(os.sep)[:-1]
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
        info = parse_media_name(name,
                                kind=("variety" if category == "variety"
                                      else "episode"),
                                parents=parts + [os.path.basename(root)])
        if season is None:
            season = int(info.season) if info.season is not None else 1
        ep = {
            "path": path,
            "name": name,
            "size": size,
            "season": season,
            "episode": int(info.episode) if info.episode is not None else None,
            "episode_end": int(info.episode_end) if info.episode_end else None,
            "title": info.title or "",
            "quality": info.quality or "",
            "codec": info.codec or "",
        }
        if category == "variety":
            aired = _aired_from_name(name)
            if aired:
                ep["aired"] = aired
        seasons.setdefault(season, []).append(ep)
    # 每个季按文件顺序从 1 重新编号，让扫描、TMDB 匹配、NFO 和整理改名一致。
    # 文件名里的绝对集号（如 S07 的 [15]）只用于排序，不再原样当集号使用。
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
        season_list.append({"season": season, "episodes": eps})
    total = sum(len(s["episodes"]) for s in season_list)
    return {
        "kind": "tv",
        "path": root,
        "file_id": "",
        "name": show_name,
        "year": show_year,
        "season_count": len(season_list),
        "episode_count": total,
        "seasons": season_list,
    }


def _build_movie(path: str, size: int) -> dict:
    name = os.path.basename(path)
    parent = os.path.basename(os.path.dirname(path))
    info = parse_media_name(name, kind="movie", parents=[parent])
    title, year = _movie_title(name, parent)
    if not title:
        title = os.path.splitext(name)[0]
    if not year:
        year = str(info.year) if info.year else ""
    return {
        "kind": "movie",
        "path": path,
        "file_id": "",
        "name": title or os.path.splitext(name)[0],
        "year": year,
        "season_count": 0,
        "episode_count": 1,
        "seasons": [{
            "season": 0,
            "episodes": [{
                "path": path,
                "name": name,
                "size": size,
                "season": 0,
                "episode": 0,
                "episode_end": None,
                "title": title,
                "quality": info.quality or "",
                "codec": info.codec or "",
            }],
        }],
    }


# ---------------------------------------------------------------------------
# 混合分类：同一批里同时识别电影和剧集
# ---------------------------------------------------------------------------

_MIXED_MOVIE_CONTAINERS = {"电影", "影片", "movies", "movie", "films", "film"}
_MIXED_AUTO_CONTAINERS = {
    "剧集", "电视剧", "连续剧", "美剧", "韩剧", "日剧", "国产剧", "港剧",
    "台剧", "动漫", "动画", "番剧", "anime", "tv", "tvshows", "shows",
    "series", "儿童", "剧场版", "腐剧",
}
_MIXED_SKIP_CONTAINERS = {
    "综艺", "mv", "短片", "全息片源", "百度影音", "英雄时刻", "刮削",
    "音乐", "music", "下载", "未分类", "其他", "其它", "纪录片",
}


def _mixed_container_kind(name: str) -> str:
    t = str(name or "").strip()
    tl = t.lower()
    if t in _MIXED_MOVIE_CONTAINERS or tl in _MIXED_MOVIE_CONTAINERS:
        return "movie"
    if t in _MIXED_AUTO_CONTAINERS or tl in _MIXED_AUTO_CONTAINERS:
        return "auto"
    if t in _MIXED_SKIP_CONTAINERS or tl in _MIXED_SKIP_CONTAINERS:
        return "skip"
    return ""


def _direct_looks_like_movie_variants(videos: list) -> bool:
    """同一目录、同一片名、不同语种的多个视频，按电影多版本而不是剧集。"""
    if len(videos) < 2:
        return False
    groups: dict[str, list] = {}
    for _p, name, _s in videos:
        stem = os.path.splitext(name)[0]
        lang = detect_language(stem)
        if lang:
            stem = re.sub(re.escape(lang), " ", stem, count=1, flags=re.I)
        base = clean_movie_title(stem)
        base = re.sub(r"\s+", "", base).lower()
        if not base:
            return False
        groups.setdefault(base, []).append(lang)
    if len(groups) != 1:
        return False
    # 至少有一个文件带语种标记即可；未标记的保留原名，避免把它误当另一部电影
    langs = [x for x in next(iter(groups.values())) if x]
    return len(langs) >= 1


def _movie_variant_items(videos: list):
    """同目录同片名多语种：每个视频一部电影，并标上语种。"""
    if not videos or len({os.path.dirname(v[0]) for v in videos}) != 1:
        return None
    if not _direct_looks_like_movie_variants(videos):
        return None
    out = []
    for p, name, size in videos:
        it = _build_movie(p, size)
        lang = detect_language(os.path.splitext(name)[0])
        if lang:
            it["variant"] = lang
        out.append(it)
    return out


def _mixed_direct_and_subs(root: str, videos: list, kind: str = "auto") -> list:
    """作品目录按每个一级子项自动判断电影/剧集；直接视频按整目录判断。"""
    try:
        sub_entries = [e for e in os.listdir(root)
                       if os.path.isdir(os.path.join(root, e))
                       and not e.startswith(".") and e not in _SKIP_DIRS]
    except OSError:
        sub_entries = []
    by_sub: dict[str, list] = {}
    for vp, vn, vs in videos:
        rel = os.path.relpath(vp, root)
        if os.sep in rel:
            by_sub.setdefault(rel.split(os.sep)[0], []).append((vp, vn, vs))

    # root 本身是单剧目录：一级子目录全是季目录
    with_videos = [e for e in sub_entries if by_sub.get(e)]
    if with_videos and all(_season_from_dir(e) is not None for e in with_videos):
        return [_build_tv(root, videos, "tv")]

    # 同一作品的多语种版本
    langs = _language_children(root, videos)
    if langs:
        title, _y = _clean_title(os.path.basename(root), "episode")
        return _build_language_works(root, langs, videos, root, kind, "tv",
                                     title or os.path.basename(root))

    items = []
    direct = [v for v in videos if os.path.dirname(v[0]) == root]
    if direct:
        mv = _movie_variant_items(direct)
        if mv:
            items.extend(mv)
        else:
            dk = _detect_kind(root, direct, kind)
            if dk == "tv":
                items.append(_build_tv(root, direct, "tv"))
            else:
                items.extend(_build_movie(p, s) for p, _n, s in direct)

    for entry in sorted(sub_entries, key=_natural_key):
        sub = os.path.join(root, entry)
        sub_videos = by_sub.get(entry) or []
        if not sub_videos:
            continue
        mv = _movie_variant_items(sub_videos)
        if mv:
            items.extend(mv)
            continue
        sub_langs = _language_children(sub, sub_videos)
        if sub_langs:
            title, _y = _clean_title(entry, "episode")
            items.extend(_build_language_works(
                sub, sub_langs, sub_videos, root, kind, "tv", title or entry))
            continue
        sk = _detect_kind(sub, sub_videos, kind)
        if sk == "tv":
            items.extend(_works_in_dir(sub, sub_videos, "auto", "tv",
                                       scan_root=root))
        elif len(sub_videos) == 1:
            items.append(_build_movie(sub_videos[0][0], sub_videos[0][2]))
        else:
            items.extend(_build_movie(p, s) for p, _n, s in sub_videos)
    return items


def _scan_mixed(root: str, all_videos: list, depth: int = 0) -> list:
    """混合分类扫描：上层影视分类目录自动下钻，作品级逐项判断电影/剧集。"""
    if not all_videos:
        return []
    try:
        entries = [e for e in os.listdir(root)
                   if os.path.isdir(os.path.join(root, e))
                   and not e.startswith(".") and e not in _SKIP_DIRS]
    except OSError:
        entries = []
    by_sub: dict[str, list] = {}
    for vp, vn, vs in all_videos:
        rel = os.path.relpath(vp, root)
        if os.sep in rel:
            by_sub.setdefault(rel.split(os.sep)[0], []).append((vp, vn, vs))

    containers = {}
    for e in entries:
        ck = _mixed_container_kind(e)
        if ck:
            containers[e] = ck

    # 上层目录：电影、剧集、动漫、下载… 逐类下钻；综艺/MV/短片等跳过
    if containers and depth < 4:
        out = []
        for entry in sorted(entries, key=_natural_key):
            ck = containers.get(entry)
            if not ck or ck == "skip":
                continue
            sub = os.path.join(root, entry)
            sub_videos = by_sub.get(entry) or []
            if not sub_videos:
                continue
            if ck == "movie":
                out.extend(scan_local(sub, "movie", category="movie"))
            else:
                out.extend(_scan_mixed(sub, sub_videos, depth + 1))
        return out

    return _mixed_direct_and_subs(root, all_videos, "auto")


def _detect_kind(root: str, videos: list, forced: str) -> str:
    if forced in ("movie", "tv"):
        return forced
    return "tv" if _looks_like_tv(root, videos) else "movie"


def scan_local(root: str, kind: str = "auto", category: str = "") -> list:
    """扫描本地目录，返回作品列表。

    root 自身直接含视频 -> root 是一部作品；
    否则 root 的每个一级子目录作为一部作品（根目录散落视频单独成为作品）。
    """
    kind = _category_kind(category, kind)
    root = os.path.abspath(str(root or ""))
    if not os.path.isdir(root):
        raise ValueError("目录不存在：" + root)
    all_videos = _walk_videos(root)
    if not all_videos:
        raise ValueError("所选目录里没有找到视频文件")

    # 混合分类：同一批里同时识别电影和剧集
    if str(category or "").strip().lower() == "mixed":
        return _scan_mixed(root, all_videos)

    # 电影：目录里每个视频文件各算一部电影（文件名优先，文件夹名辅助）
    if kind == "movie":
        by_dir = {}
        for p, n, s in all_videos:
            by_dir.setdefault(os.path.dirname(p), []).append((p, n, s))
        items = []
        for _d, vids in by_dir.items():
            # 同目录、同片名、不同语种的平铺文件：标出 variant，避免整理时同名冲突
            mv = _movie_variant_items(vids)
            if mv:
                items.extend(mv)
            else:
                items.extend(_build_movie(p, s) for p, _n, s in vids)
        _apply_movie_language_variants(items, root)
        return items

    # root 本身是单剧目录：一级子目录全是季目录（S01/Season 1/第N季）
    try:
        sub_entries = [e for e in os.listdir(root)
                       if os.path.isdir(os.path.join(root, e))
                       and not e.startswith(".") and e not in _SKIP_DIRS]
    except OSError:
        sub_entries = []
    by_sub = {}
    for _vp, _vn, _vs in all_videos:
        _rel = os.path.relpath(_vp, root)
        if os.sep in _rel:
            by_sub.setdefault(_rel.split(os.sep)[0], []).append((_vp, _vn, _vs))
    with_videos = [e for e in sub_entries if by_sub.get(e)]
    season_dirs = [e for e in with_videos if _season_from_dir(e) is not None]
    other_dirs = [e for e in with_videos
                  if _season_from_dir(e) is None]
    if season_dirs and other_dirs:
        # 作品目录下同时有季目录和独立作品目录（如「放学后少年花子君」）：
        # 季目录并入父作品，非季目录拆成独立作品，避免 S01/S02 被当成两部剧。
        out = _works_in_dir(root, all_videos, "tv", category or "tv",
                            scan_root=root)
        if out:
            return out
    if season_dirs and not other_dirs:
        return [_build_tv(root, all_videos, category or "tv")]

    # 所选目录本身就是一部多语种作品：疯狂动物城/国语、疯狂动物城/英语
    langs = _language_children(root, all_videos)
    if langs:
        title, _y = _clean_title(os.path.basename(root), "episode")
        return _build_language_works(root, langs, all_videos, root, kind,
                                     category, title or os.path.basename(root))

    direct = [v for v in all_videos if os.path.dirname(v[0]) == root]
    if direct:
        k = _detect_kind(root, all_videos, kind)
        if k == "tv":
            return [_build_tv(root, all_videos, category or "tv")]
        return [_build_movie(p, s) for p, _n, s in direct]

    items = []
    for entry in sorted(os.listdir(root), key=_natural_key):
        p = os.path.join(root, entry)
        if not os.path.isdir(p) or entry.startswith(".") or entry in _SKIP_DIRS:
            continue
        videos = by_sub.get(entry) or []
        if not videos:
            continue
        langs = _language_children(p, videos)
        if langs:
            title, _y = _clean_title(entry, "episode")
            items.extend(_build_language_works(p, langs, videos, root, kind,
                                               category, title or entry))
            continue
        k = _detect_kind(p, videos, kind)
        if k == "tv":
            items.extend(_works_in_dir(p, videos, kind, category or "tv",
                                       scan_root=root))
            continue
        else:
            if len(videos) == 1:
                items.append(_build_movie(videos[0][0], videos[0][2]))
            else:
                for vp, _n, vs in videos:
                    items.append(_build_movie(vp, vs))
    if not items:
        raise ValueError("所选目录里没有可识别的作品")
    return items
