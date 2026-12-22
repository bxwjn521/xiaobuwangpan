"""影视文件名识别库。

设计参考 guessit（https://github.com/guessit-io/guessit）与常见发布命名规范，
用分层规则尽量覆盖 SxxExx、1x02、第N集、EP/E、纯数字、日期、多集范围等写法，
同时排除年份、分辨率、编码、音频、片源、字幕、tmdb 等干扰 token。

对外主要接口：
    parse_media_name(name)        -> MediaInfo
    extract_episode(name)         -> int | None
    extract_season_episode(name)  -> (season, episode)
    rename_episode(name, tpl)     -> str
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

# ---------------------------------------------------------------------------
# 数字
# ---------------------------------------------------------------------------

_CJK_DIGITS = {
    "零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
    "五": 5, "六": 6, "七": 7, "八": 8, "九": 9,
}


def _cjk_to_int(value: str):
    value = (value or "").strip()
    if not value:
        return None
    if value.isdigit():
        return int(value)
    if "百" in value:
        left, _, right = value.partition("百")
        base = (_CJK_DIGITS.get(left, 1) if left else 1) * 100
        return base + (_cjk_to_int(right) or 0)
    if "十" in value:
        left, _, right = value.partition("十")
        tens = _CJK_DIGITS.get(left, 1) if left else 1
        ones = _CJK_DIGITS.get(right, 0) if right else 0
        return tens * 10 + ones
    if len(value) == 1:
        return _CJK_DIGITS.get(value)
    return None


# ---------------------------------------------------------------------------
# 通用 token
# ---------------------------------------------------------------------------

_CJK_NUM = r"(?:\d{1,5}|[零〇一二两三四五六七八九十百]{1,6})"

_TECH_RE = re.compile(
    r"""(?ix)(?:
        (?<![A-Za-z0-9])(?:
            4320p|2160p|1080p|1080i|720p|576p|480p|360p|uhd|fhd|
            x264|x265|h\.?264|h\.?265|hevc|avc|xvid|divx|av1|vp9|
            aac|ac3|e-?ac3|dts(?:-?hd)?|truehd|flac|mp3|opus|lpcm|atmos|
            dd\+?5\.1|ddp5\.1|dd5\.1|5\.1ch|7\.1ch|
            web-?dl|web-?rip|web|blu-?ray|bluray|bdrip|brrip|bdremux|remux|
            dvdrip|dvd|hdtv|hdrip|hd-?dvd|tvrip|vhsrip|
            repack|proper|extended|uncut|unrated|directors?\.?cut|imax|
            hdr10\+?|hdr|dolby\.?vision|do?vi|dv|10bit|8bit|12bit|
            60fps|50fps|30fps|25fps|24fps|23\.976|
            chs|cht|eng|jpn|简体|繁体|中字|中英|双语|字幕|subs?|hardsub|softsub|
            big5|mp4|m4v|m2ts|mp3|
            complete|remastered|limited|internal
        )(?![A-Za-z0-9])
        |
        (?<![A-Za-z0-9])(?:4k|8k)
    )"""
)

_YEAR_RE = re.compile(r"(?<!\d)(19[0-9]{2}|20[0-9]{2})(?!\d)")

_DATE_RE = re.compile(
    r"(?<!\d)(19[0-9]{2}|20[0-9]{2})[.\-_/](\d{1,2})[.\-_/](\d{1,2})(?!\d)"
)

_RESOLUTIONS = {360, 480, 540, 576, 720, 1080, 1440, 2160, 4320}

# ---------------------------------------------------------------------------
# 音轨语种 / 画质标签（同集多版本合并用）
# ---------------------------------------------------------------------------

_LANG_RX = (
    ("国粤", re.compile(r"(?i)(国(?:语)?\s*[&＆+＋/、·]\s*粤(?:语)?|国粤)")),
    ("双语", re.compile(r"(?i)(国粤双语|国英双语|粤英双语|中英双语|双语|双音轨|双语音|dual[._-]?audio)")),
    ("国语", re.compile(r"(?i)(国语|普通话|国配|中配|mandarin)")),
    ("粤语", re.compile(r"(?i)(粤语|广东话|港配|cantonese)")),
    ("台配", re.compile(r"(?i)(台配|台语|台湾配音)")),
    ("英语", re.compile(r"(?i)(英语|英文|(?<![A-Za-z])eng(?:lish)?(?![A-Za-z]))")),
    ("日语", re.compile(r"(?i)(日语|日配|(?<![A-Za-z])jpn(?![A-Za-z])|japanese)")),
    ("韩语", re.compile(r"(?i)(韩语|韩配|(?<![A-Za-z])kor(?![A-Za-z])|korean)")),
)

_QUALITY_LABEL_RX = (
    ("2160p", re.compile(r"(?i)(?<![A-Za-z0-9])(?:4k|2160p|uhd)(?![A-Za-z0-9])")),
    ("1080p", re.compile(r"(?i)(?<![A-Za-z0-9])(?:1080p|1440p|2k)(?![A-Za-z0-9])")),
    ("720p", re.compile(r"(?i)(?<![A-Za-z0-9])720p(?![A-Za-z0-9])")),
)

_SOURCE_RANK = (
    (30, re.compile(r"(?i)(?<![A-Za-z0-9])(?:remux)(?![A-Za-z0-9])")),
    (24, re.compile(r"(?i)(?<![A-Za-z0-9])(?:blu-?ray|bluray|bdrip|brrip|bdremux)(?![A-Za-z0-9])")),
    (18, re.compile(r"(?i)(?<![A-Za-z0-9])(?:web-?dl|webdl)(?![A-Za-z0-9])")),
    (12, re.compile(r"(?i)(?<![A-Za-z0-9])(?:web-?rip|webrip|web)(?![A-Za-z0-9])")),
    (6, re.compile(r"(?i)(?<![A-Za-z0-9])(?:hdtv|hdrip|tvrip)(?![A-Za-z0-9])")),
)

_CODEC_RX = re.compile(r"(?i)(?<![A-Za-z0-9])(?:hevc|x265|h\.?265|av1)(?![A-Za-z0-9])")


def detect_language(name: str) -> str:
    """从文件名识别音轨语种，返回文件名里实际出现的原词。

    例如「01.中配.mkv」返回「中配」而不是归一化成的「国语」，
    这样预览里的语种筛选选项就是分享里真实存在的词，而不是预设表。
    识别不出返回空串（表示未标记）。
    """
    s = str(name or "")
    for _label, rx in _LANG_RX:
        m = rx.search(s)
        if m:
            return m.group(1) or m.group(0)
    return ""


_LANG_SHORT = (
    ("国粤双语", ("国粤",)),
    ("中英双语", ("国英", "中英")),
    ("粤英双语", ("粤英",)),
    ("双语", ("双语", "双音轨", "双语音", "dual")),
    ("国", ("国语", "普通话", "国配", "中配", "mandarin")),
    ("粤", ("粤语", "广东话", "港配", "cantonese")),
    ("台", ("台配", "台语", "台湾配音")),
    ("英", ("英语", "英文", "english", "eng")),
    ("日", ("日语", "日配", "japanese", "jpn")),
    ("韩", ("韩语", "韩配", "korean", "kor")),
)


def language_tag(name: str) -> str:
    """同集多语种重名时用的短语种标记：国 / 日 / 英 / 国粤双语 / 中英双语…"""
    w = detect_language(name)
    if not w:
        return ""
    s = w.lower()
    for tag, keys in _LANG_SHORT:
        if any(k in s for k in keys):
            return tag
    return ""


def quality_label(name: str) -> str:
    s = str(name or "")
    for label, rx in _QUALITY_LABEL_RX:
        if rx.search(s):
            return label
    return ""


def quality_rank(name: str) -> int:
    """同集多版本排序用：分辨率 > 片源 > 编码。分数越高画质越好。"""
    s = str(name or "")
    score = 0
    label = quality_label(s)
    if label == "2160p":
        score += 300
    elif label == "1080p":
        score += 200
    elif label == "720p":
        score += 100
    for pts, rx in _SOURCE_RANK:
        if rx.search(s):
            score += pts
            break
    if _CODEC_RX.search(s):
        score += 3
    return score


_DAILY_EXACT_RE = re.compile(
    r"^(\d{4})[._-](\d{1,2})[._-](\d{1,2})"
    r"(?:[._-]?(?:(?:第)?\s*" + _CJK_NUM + r"\s*)?期)?$")
_DAILY_PREFIX_RE = re.compile(r"^(\d{4})[._-](\d{1,2})[._-](\d{1,2})(.*)$")
# 紧凑日期：20261114 / 20261114期 / 20261120.第11期（综艺常见写法）
_DAILY_COMPACT_EXACT_RE = re.compile(
    r"^(\d{4})(\d{2})(\d{2})"
    r"(?:[._-]?(?:(?:第)?\s*" + _CJK_NUM + r"\s*)?期)?$")
_DAILY_COMPACT_PREFIX_RE = re.compile(r"^(\d{4})(\d{2})(\d{2})(.*)$")
# 日期 + 第N期 + 上/中/下：20261120.第11期上（期号兼容中文数字：第四十八期上）
_DAILY_PART_SEP_RE = re.compile(
    r"^(\d{4})[._-](\d{1,2})[._-](\d{1,2})[._\-\s]*"
    r"(?:第)?\s*" + _CJK_NUM + r"\s*期?\s*[._\-\s]*"
    r"[（(\[【]?\s*(上|中|下)\s*[）)\]】]?(.*)$")
_DAILY_PART_COMPACT_RE = re.compile(
    r"^(\d{4})(\d{2})(\d{2})[._\-\s]*"
    r"(?:第)?\s*" + _CJK_NUM + r"\s*期?\s*[._\-\s]*"
    r"[（(\[【]?\s*(上|中|下)\s*[）)\]】]?(.*)$")
# 日期 + 第N期 + 副标题（正剧常见写法：2026-07-10 第12期：范丞丞…；兼容中文期号）
_DAILY_EPISODE_SEP_RE = re.compile(
    r"^(\d{4})[._-](\d{1,2})[._-](\d{1,2})[._\-\s]*"
    r"(?:第\s*)?(" + _CJK_NUM + r")\s*期\s*(.*)$")
_DAILY_EPISODE_COMPACT_RE = re.compile(
    r"^(\d{4})(\d{2})(\d{2})[._\-\s]*"
    r"(?:第\s*)?(" + _CJK_NUM + r")\s*期\s*(.*)$")
# 期号后紧跟这些词说明是加更/花絮/预告等非正片
_DAILY_EXTRA_RE = re.compile(
    r"(?i)^[\s:：\-–—_.·、\"'“”‘’]*(?:[集篇部]\s*)?(?:"
    r"加更|加长|加量|加映|特别|特辑|企划|花絮|预告|抢先|先导|彩蛋|"
    r"未播|纯享|直拍|会员|衍生|番外|下集|上集|精彩|回顾|幕后|采访|"
    r"发布会|见面会|花式|彩排|抢先看)")
# 期号后带「游戏纯享」「纯享版」等衍生版本（前面有环节名前缀时原锚定规则漏掉）。
# 只在综艺/日期期号的副标题判断里使用；剧集库不走日期综艺规则，不会误伤正常剧集。
_DAILY_EXTRA_VARIETY_RE = re.compile(
    r"(?i)^[\s:：\-–—_.·、\"'“”‘’]*(?:[集篇部]\s*)?(?:"
    r"游戏纯享|纯享(?:版|完整版)?"
    r"(?=$|[\s:：\-–—_.·、()（）\[\]【】\d]))")


def _is_daily_extra(suffix: str) -> bool:
    """期号后的副标题是否属于加更/花絮/纯享等非正片。"""
    s = str(suffix or "")
    return bool(_DAILY_EXTRA_RE.match(s) or _DAILY_EXTRA_VARIETY_RE.match(s))


def _valid_date(y, m, d) -> bool:
    try:
        y, m, d = int(y), int(m), int(d)
    except Exception:
        return False
    if not (1900 <= y <= 2100) or not (1 <= m <= 12) or not (1 <= d <= 31):
        return False
    return True


def _season_from_parent(text: str):
    t = str(text or "")
    m = re.search(r"第\s*(" + _CJK_NUM + r")\s*季", t)
    if m:
        return _cjk_to_int(m.group(1))
    m = re.search(r"(?i)(?<![A-Za-z0-9])season[\s._-]*(\d{1,2})(?!\d)", t)
    if m:
        return int(m.group(1))
    m = re.search(r"(?<![A-Za-z0-9])S(\d{1,2})(?![A-Za-z0-9])", t, re.I)
    if m:
        return int(m.group(1))
    m = re.search(r"(?<!\d)(\d{1,2})\s*季", t)
    if m:
        return int(m.group(1))
    # 父目录就是单纯的 1 / 2 / 03 / 十二
    m = re.fullmatch(r"\s*0*([1-9]\d?)\s*", t)
    if m:
        return int(m.group(1))
    m = re.fullmatch(r"\s*([零〇一二两三四五六七八九十]{1,3})\s*", t)
    if m:
        v = _cjk_to_int(m.group(1))
        if v and 1 <= v <= 99:
            return v
    return None

# 明确表示“第几集”的词
_EP_WORDS = r"(?:episode|episodio|episódio|capitulo|capítulo|cap|bölüm|bolum|серия|серии|集|话|話|期)"

# 明确表示“第几季”的词
_SEASON_WORDS = r"(?:season|temporada|sezon|сезон|シーズン|シリーズ|季)"


@dataclass
class MediaInfo:
    raw: str = ""
    title: str | None = None
    year: int | None = None
    date: str | None = None
    is_daily: bool = False
    is_daily_episode: bool = False
    is_variety: bool = False       # 按综艺库识别（日期或「第N期」）
    is_variety_episode: bool = False  # 综艺正片（日期正片 / 第N期正片）
    variety_period: int | None = None  # 无日期的「第N期」期号
    part: str = ""                 # 日期综艺的上/中/下
    season: int | None = None
    episode: int | None = None
    episode_end: int | None = None
    episode_count: int | None = None
    quality: str | None = None
    source: str | None = None
    codec: str | None = None
    audio: str | None = None
    group: str | None = None
    is_movie: bool = False
    confidence: str = "none"  # high / medium / low / none
    tags: list = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "title": self.title, "year": self.year, "date": self.date,
            "is_daily": self.is_daily, "is_daily_episode": self.is_daily_episode,
            "is_variety": self.is_variety,
            "is_variety_episode": self.is_variety_episode,
            "variety_period": self.variety_period,
            "part": self.part,
            "season": self.season, "episode": self.episode,
            "episode_end": self.episode_end, "episode_count": self.episode_count,
            "quality": self.quality, "source": self.source,
            "codec": self.codec, "audio": self.audio, "group": self.group,
            "is_movie": self.is_movie, "confidence": self.confidence,
            "tags": list(self.tags),
        }


def _basename(path: str) -> str:
    return re.split(r"[\\/]", str(path or "").strip())[-1]


def _split_ext(name: str):
    m = re.search(r"\.([A-Za-z0-9]{1,10})$", name or "")
    if not m:
        return name, ""
    return name[:m.start()], m.group(1)


def _add_span(spans, start, end):
    if start is None or end is None or end <= start:
        return
    spans.append((start, end))


def _clean_title(stem: str, spans, info: "MediaInfo") -> str:
    keep = []
    for i, ch in enumerate(stem):
        if any(a <= i < b for a, b in spans):
            keep.append(" ")
        else:
            keep.append(ch)
    s = "".join(keep)
    # 方括号/书名号多为压制组或字幕组
    s = re.sub(r"[\[【【][^\]】】]*[\]】】]", " ", s)
    # 含技术词/年份/分辨率的圆括号
    def _drop_paren(m):
        inner = m.group(1)
        if _TECH_RE.search(inner) or _YEAR_RE.search(inner):
            return " "
        if re.fullmatch(r"\s*\d{1,5}\s*", inner):
            return " "
        return m.group(0)
    s = re.sub(r"\(([^()]*)\)", _drop_paren, s)
    s = re.sub(r"[{}]", " ", s)
    s = re.sub(r"(?i)\b(?:tmdb|tvdb|imdb)[-_ ]?\d+\b", " ", s)
    s = re.sub(r"_+", " ", s)
    s = re.sub(r"(?:\s*[._\-–—]\s*){2,}", " ", s)
    s = re.sub(r"\s*[-–—]\s*$", "", s)
    s = re.sub(r"^[\s._\-–—]+", "", s)
    s = re.sub(r"[\s._\-–—]+$", "", s)
    s = re.sub(r"\s{2,}", " ", s)
    s = re.sub(r"\(\s*\)|\[\s*\]", " ", s)
    s = s.strip(" ._-–—[](){}")
    return s


def _detect_tech(stem: str, info: "MediaInfo"):
    q = re.search(r"(?i)(?<![A-Za-z0-9])(4320p|2160p|1080p|1080i|720p|576p|480p|360p)(?![A-Za-z0-9])", stem)
    if not q:
        q = re.search(r"(?i)(?<![A-Za-z0-9])(4k|8k)", stem)
    if q:
        v = q.group(1).lower()
        info.quality = {"4k": "2160p", "8k": "4320p"}.get(v, v)
    if re.search(r"(?i)(?<![A-Za-z0-9])(web-?dl|web-?rip|web|blu-?ray|bluray|bdrip|brrip|remux|dvdrip|hdtv|hdrip)(?![A-Za-z0-9])", stem):
        info.source = True
    m = re.search(r"(?i)(?<![A-Za-z0-9])(x264|x265|h\.?264|h\.?265|hevc|avc|xvid|divx|av1|vp9)(?![A-Za-z0-9])", stem)
    if m:
        info.codec = m.group(1)
    m = re.search(r"(?i)(?<![A-Za-z0-9])(aac|ac3|e-?ac3|dts(?:-?hd)?|truehd|flac|mp3|opus|lpcm|atmos|ddp?5\.1)(?![A-Za-z0-9])", stem)
    if m:
        info.audio = m.group(1)


def parse_media_name(name: str, kind: str = "auto", parents=None) -> MediaInfo:
    """解析一个影视文件名。

    kind: auto / episode / movie
    parents: 父目录名列表（从根到近），用于文件名没有季信息时补季。
    """
    raw = str(name or "")
    base = _basename(raw)
    stem, _ext = _split_ext(base)
    info = MediaInfo(raw=raw)
    spans: list[tuple[int, int]] = []

    _detect_tech(stem, info)
    if info.source is True:
        info.source = None
        info.tags.append("source")

    # ---- 日期型综艺（自动识别 / 综艺库） ----
    # 剧集库、电影库不走日期综艺规则，避免把剧集/电影文件名里的日期
    # 误判成综艺；只有自动模式和综艺库才启用。
    stem_daily = _TECH_RE.sub("", stem).strip(" ._-")
    if kind in ("auto", "variety"):
        dpart = _DAILY_PART_SEP_RE.match(stem_daily) or _DAILY_PART_COMPACT_RE.match(stem_daily)
        if (dpart and _valid_date(dpart.group(1), dpart.group(2), dpart.group(3))
                and not _is_daily_extra(dpart.group(5) or "")):
            info.is_daily = True
            info.is_daily_episode = True
            info.is_variety = True
            info.is_variety_episode = True
            info.part = dpart.group(4)
            info.date = "%s%02d%02d" % (dpart.group(1), int(dpart.group(2)),
                                        int(dpart.group(3)))
            info.year = int(dpart.group(1))
            info.is_movie = False
            info.confidence = "high"
            info.tags.append("daily_episode")
            return info
        de = _DAILY_EXACT_RE.match(stem_daily)
        if not de:
            de = _DAILY_COMPACT_EXACT_RE.match(stem_daily)
        if de and _valid_date(de.group(1), de.group(2), de.group(3)):
            info.is_daily = True
            info.is_daily_episode = True
            info.is_variety = True
            info.is_variety_episode = True
            info.date = "%s%02d%02d" % (de.group(1), int(de.group(2)),
                                        int(de.group(3)))
            info.year = int(de.group(1))
            info.is_movie = False
            info.confidence = "high"
            info.tags.append("daily_episode")
            return info
        # 日期 + 第N期 + 副标题：2026-07-10 第12期：范丞丞…（正剧）
        dep = _DAILY_EPISODE_SEP_RE.match(stem_daily)
        if not dep:
            dep = _DAILY_EPISODE_COMPACT_RE.match(stem_daily)
        if (dep and _valid_date(dep.group(1), dep.group(2), dep.group(3))
                and not _is_daily_extra(dep.group(5) or "")):
            info.is_daily = True
            info.is_daily_episode = True
            info.is_variety = True
            info.is_variety_episode = True
            info.date = "%s%02d%02d" % (dep.group(1), int(dep.group(2)),
                                        int(dep.group(3)))
            info.year = int(dep.group(1))
            info.is_movie = False
            info.confidence = "high"
            info.tags.append("daily_episode")
            return info
        dp = _DAILY_PREFIX_RE.match(stem_daily)
        if not dp:
            dp = _DAILY_COMPACT_PREFIX_RE.match(stem_daily)
        if (dp and _valid_date(dp.group(1), dp.group(2), dp.group(3))
                and not re.search(r"(?i)s\d{1,2}e\d{1,5}", dp.group(4))):
            info.is_daily = True
            info.is_daily_episode = False
            info.is_variety = True
            info.is_variety_episode = False
            info.date = "%s%02d%02d" % (dp.group(1), int(dp.group(2)),
                                        int(dp.group(3)))
            info.year = int(dp.group(1))
            info.is_movie = False
            info.confidence = "high"
            info.tags.append("daily_extra")
            info.title = dp.group(4).lstrip("._- ") or None
            return info

    # ---- 综艺「第N期」（无日期）：奔跑吧 第12期 / 第48期加更 / 第四十八期 ----
    if kind == "variety":
        pm = re.search(r"第\s*(" + _CJK_NUM + r")\s*期(.*)$", stem_daily)
        pm_period = _cjk_to_int(pm.group(1)) if pm else None
        if pm and pm_period is not None:
            info.is_variety = True
            info.is_movie = False
            if _is_daily_extra(pm.group(2) or ""):
                info.is_variety_episode = False
                info.tags.append("variety_extra")
            else:
                info.is_variety_episode = True
                info.variety_period = pm_period
                info.episode = pm_period
                # 新综艺默认名会同时带 SxxEyy 和「第N期」：季号仍取 SxxEyy，
                # 日期/期号/上中下保留，供刮削匹配 TMDB 与重命名使用
                sm = re.search(
                    r"(?i)(?<![A-Za-z0-9])s(\d{1,2})[\s._\-]*e(\d{1,5})(?!\d)",
                    stem)
                if sm:
                    info.season = int(sm.group(1))
                    dm = re.search(
                        r"((?:19|20)\d{2})[._-](\d{1,2})[._-](\d{1,2})", stem)
                    if dm and 1 <= int(dm.group(2)) <= 12 \
                            and 1 <= int(dm.group(3)) <= 31:
                        info.date = "%s%02d%02d" % (
                            dm.group(1), int(dm.group(2)), int(dm.group(3)))
                    else:
                        dm = re.search(
                            r"((?:19|20)\d{2})(\d{2})(\d{2})", stem)
                        if dm and 1 <= int(dm.group(2)) <= 12 \
                                and 1 <= int(dm.group(3)) <= 31:
                            info.date = "%s%s%s" % (
                                dm.group(1), dm.group(2), dm.group(3))
                pm_part = re.match(
                    r"[\s:：\-–—_·.]*[（(\[【]?\s*([上中下])",
                    pm.group(2) or "")
                if pm_part:
                    info.part = pm_part.group(1)
                info.confidence = "high"
                info.tags.append("variety_episode")
                return info

    # ---- 日期（先占位，避免被当成集数） ----
    dm = _DATE_RE.search(stem)
    if dm:
        _add_span(spans, dm.start(), dm.end())
        info.year = int(dm.group(1))
        info.tags.append("date")

    # ---- 季集一体：S01E02 / S01E02E03 / S01E02-E03 / S01E02-03 ----
    m = re.search(
        r"(?i)(?<![A-Za-z0-9])s(\d{1,2})[\s._\-]*e(\d{1,5})"
        r"(?:[\s._\-]*(?:e|-?e|-|~|至到)\s*(\d{1,5}))?(?!\d)",
        stem,
    )
    if m:
        info.season = int(m.group(1))
        info.episode = int(m.group(2))
        if m.group(3) and int(m.group(3)) > info.episode:
            info.episode_end = int(m.group(3))
        _add_span(spans, m.start(), m.end())
        info.confidence = "high"
        info.tags.append("sxxexx")

    # ---- Season 1 Episode 2 / S1 EP2 ----
    if info.episode is None:
        m = re.search(
            r"(?i)(?<![A-Za-z0-9])(?:season|temporada|sezon|сезон)[\s._\-]*(\d{1,2})"
            r"[\s._\-]*(?:" + _EP_WORDS + r")[\s._\-]*(\d{1,5})(?!\d)",
            stem,
        )
        if not m:
            m = re.search(
                r"(?i)(?<![A-Za-z0-9])s(\d{1,2})[\s._\-]+(?:episode|ep|e)[\s._\-]*(\d{1,5})(?!\d)",
                stem,
            )
        if m:
            info.season = int(m.group(1))
            info.episode = int(m.group(2))
            _add_span(spans, m.start(), m.end())
            info.confidence = "high"
            info.tags.append("season_episode_word")

    # ---- 1x02 / 01X02 ----
    if info.episode is None:
        m = re.search(r"(?i)(?<!\d)(\d{1,2})\s*x\s*(\d{1,5})(?!\d)", stem)
        if m:
            s, e = int(m.group(1)), int(m.group(2))
            if s <= 50 and e <= 2000:
                info.season, info.episode = s, e
                _add_span(spans, m.start(), m.end())
                info.confidence = "high"
                info.tags.append("nxnn")

    # ---- 第N季 / Season N / N季 ----
    if info.season is None:
        m = re.search(r"第\s*(" + _CJK_NUM + r")\s*季", stem)
        if m:
            info.season = _cjk_to_int(m.group(1))
            _add_span(spans, m.start(), m.end())
            info.tags.append("cjk_season")
        if info.season is None:
            m = re.search(r"(?i)(?<![A-Za-z0-9])(?:" + _SEASON_WORDS + r")[\s._\-]*(\d{1,2})(?!\d)", stem)
            if m:
                info.season = int(m.group(1))
                _add_span(spans, m.start(), m.end())
                info.tags.append("season_word")
        if info.season is None:
            m = re.search(r"(?i)(?<![A-Za-z0-9])s(\d{1,2})(?!\d)", stem)
            if m:
                info.season = int(m.group(1))
                _add_span(spans, m.start(), m.end())
                info.tags.append("s_marker")

    # ---- 父文件夹补季（文件名没有季时） ----
    if info.season is None and parents:
        for p in reversed(list(parents)):
            s = _season_from_parent(p)
            if s is not None:
                info.season = s
                info.tags.append("parent_season")
                break

    # ---- 第N集/话/期（支持中文数字） ----
    if info.episode is None:
        m = re.search(r"第\s*(" + _CJK_NUM + r")\s*[集话話期]", stem)
        if m:
            info.episode = _cjk_to_int(m.group(1))
            _add_span(spans, m.start(), m.end())
            info.confidence = "high"
            info.tags.append("cjk_episode")

    # ---- E02 / EP02 / Episode 2 / 3e19 ----
    if info.episode is None:
        m = re.search(
            r"(?i)(?<![A-Za-z0-9])(?:e|ep|episode)[\s._\-]*(\d{1,5})"
            r"(?:[\s._\-]*(?:[-~至到]|to)[\s._\-]*e?(\d{1,5}))?(?!\d)",
            stem,
        )
        if m:
            info.episode = int(m.group(1))
            if m.group(2) and int(m.group(2)) > info.episode:
                info.episode_end = int(m.group(2))
            _add_span(spans, m.start(), m.end())
            info.confidence = "high"
            info.tags.append("e_marker")
    if info.episode is None:
        m = re.search(r"(?i)(?<![A-Za-z0-9])(\d{1,2})[\s._\-]*(?:e|ep)[\s._\-]*(\d{1,5})(?!\d)", stem)
        if m:
            info.season, info.episode = int(m.group(1)), int(m.group(2))
            _add_span(spans, m.start(), m.end())
            info.confidence = "high"
            info.tags.append("se_marker")

    # ---- 数字 + 集/话/期（可带范围 01-03集） ----
    if info.episode is None:
        m = re.search(r"(?<!\d)(\d{1,5})(?:\s*[-~至到]\s*(\d{1,5}))?\s*[集话話期]", stem)
        if m:
            info.episode = int(m.group(1))
            if m.group(2) and int(m.group(2)) > info.episode:
                info.episode_end = int(m.group(2))
            _add_span(spans, m.start(), m.end())
            info.confidence = "high"
            info.tags.append("num_cjk_episode")

    # ---- 数字 + of/共 N 集 ----
    m = re.search(r"(?i)(?<!\d)(\d{1,5})\s*(?:of|/)\s*(\d{1,3})(?!\d)", stem)
    if m and info.episode is not None and int(m.group(1)) == info.episode:
        info.episode_count = int(m.group(2))
        _add_span(spans, m.start(), m.end())

    # ---- 年份 ----
    if info.year is None:
        ym = _YEAR_RE.search(stem)
        if ym:
            y = int(ym.group(1))
            # 排除紧邻 tmdb-/分辨率等上下文
            pre = stem[max(0, ym.start() - 6):ym.start()].lower()
            if not re.search(r"(?:tmdb|tvdb|imdb|res|p|v)$", pre):
                info.year = y
                _add_span(spans, ym.start(), ym.end())
                info.tags.append("year")

    # ---- 弱匹配：纯数字 ----
    if info.episode is None and "date" not in info.tags:
        cands = []
        covered = list(spans)
        # 技术标签（4K/8K/1080p/x265/AAC…）占用的位置不参与集数识别，
        # 否则 05-4K 里的 4 会被当成集数/区间终点，导致 05-08 全部识别成 E04。
        for tm in _TECH_RE.finditer(stem):
            covered.append((tm.start(), tm.end()))
        for m in re.finditer(r"(?<!\d)[57][._]1(?!\d)", stem):
            covered.append((m.start(), m.end()))
        prev_plain = None
        for m in re.finditer(r"(?<!\d)(\d{1,5})(?!\d)", stem):
            a, b = m.start(), m.end()
            if any(x < b and a < y for x, y in covered):
                continue
            n = int(m.group(1))
            raw_num = m.group(1)
            if n in _RESOLUTIONS and len(raw_num) in (3, 4):
                continue
            if 1900 <= n <= 2099 and len(raw_num) == 4:
                continue
            if n in (264, 265):
                continue
            # BIG5 / MP4 / AAC2 这类「字母+数字」的技术标记不是集数
            # （[Hataraku Saibou Black][02][BIG5][1080P] 的 5、[MP4] 的 4）
            if re.search(r"[A-Za-z]{2}[A-Za-z0-9]*$", stem[max(0, a - 10):a]):
                continue
            post = stem[b:b + 5].lower()
            if re.match(r"(?:bit|fps|ch|hz)\b", post):
                continue
            # 前有 tmdb-/v/版本等
            pre = stem[max(0, a - 8):a].lower()
            if re.search(r"(?:tmdb|tvdb|imdb|v|ep|e|s|x|ch)[\s._\-]*$", pre):
                continue
            if re.search(r"(?i)(?:x26[45]|h26[45]|aac|5\.1|7\.1)$", pre):
                continue
            # 24(1).mp4 / 24（2）.mp4 / 24 (1).mp4：括号内的 1-9 通常是
            # 浏览器/下载器重复下载的副本编号，不是集数。
            # 但仅当前一个数字明显是集数时才这样判断：
            #   - 前一个数字 >= 10（24(1)），或
            #   - 前一个数字补零（02(1)、24(01)）。
            # 「剧名 2 (05).mp4」这种未标季的 S02E05、以及「剧名 3 (24).mp4」
            # 仍按括号内数字识别，避免回归。
            bracketed = bool(
                re.search(r"[\(（][\s._\-]*$", stem[max(0, a - 3):a])
                and re.match(r"[\s._\-]*[\)）]", stem[b:])
            )
            copy_marker = bool(
                bracketed and n <= 9 and prev_plain
                and (prev_plain[3].startswith("0") or prev_plain[2] >= 10)
            )
            cands.append((a, b, n, raw_num, copy_marker))
            if not copy_marker:
                prev_plain = (a, b, n, raw_num)
        if cands:
            markers = [c for c in cands if c[4]]
            plain = [c for c in cands if not c[4]]
            pool = plain or cands
            if markers and plain:
                # 括号内副本编号不参与集数，也不留在标题里
                for c in markers:
                    left, right = c[0], c[1]
                    while left > 0 and stem[left - 1] in " \t._-":
                        left -= 1
                    if left > 0 and stem[left - 1] in "(（":
                        left -= 1
                    while right < len(stem) and stem[right] in " \t._-":
                        right += 1
                    if right < len(stem) and stem[right] in ")）":
                        right += 1
                    _add_span(spans, left, right)
            range_pair = None
            if len(pool) >= 2:
                p1, p2 = pool[-2], pool[-1]
                gap = stem[p1[1]:p2[0]]
                if (re.fullmatch(r"[\s._\-]*(?:[-~至到]|to)[\s._\-]*", gap)
                        and 1 <= p1[2] < p2[2] <= p1[2] + 200):
                    # 避免把「剧名 2 - 13」的续作序号当成区间起点：
                    # 区间写法通常左号补零（01-13）或 `-` 两侧不带空格。
                    if p1[3].startswith("0") or not re.search(r"\s", gap):
                        range_pair = (p1, p2)
            def _cand_rank(c):
                """候选数字的上下文优先级：方括号单号 > 短横线后的集号 > 其他。"""
                ca, cb = c[0], c[1]
                if ca > 0 and stem[ca - 1] in "[【" \
                        and cb < len(stem) and stem[cb] in "]】":
                    return 3
                pre = stem[max(0, ca - 8):ca]
                if re.search(r"(?:^|[\s._])[-–—][\s._]*$", pre):
                    return 2
                return 1
            if range_pair:
                p1, p2 = range_pair
                info.episode = p1[2]
                info.episode_end = p2[2]
                _add_span(spans, p1[0], p1[1])
                _add_span(spans, p2[0], p2[1])
                info.tags.append("weak_range")
                info.confidence = "low"
            else:
                pick = max(pool, key=lambda c: (_cand_rank(c), c[0]))
                a, b, n, raw_num = pick[:4]
                if len(raw_num) == 4 and raw_num[0] == "0":
                    # 0102 -> S01E02
                    info.season = int(raw_num[:2])
                    info.episode = int(raw_num[2:])
                    info.tags.append("weak_duplicate")
                elif 1 <= n <= 999:
                    info.episode = n
                    info.tags.append("weak_episode")
                if info.episode is not None:
                    _add_span(spans, a, b)
                    info.confidence = info.confidence if info.confidence != "none" else "low"
                    rm = re.search(r"[\s._\-]*(?:[-~至到]|to)[\s._\-]*e?0*(\d{1,5})(?!\d)", stem[b:])
                    if rm:
                        # 区间终点落在技术标签里（如 01-4K 的 4）不算集数区间
                        rs, re_ = b + rm.start(), b + rm.end()
                        if any(x < re_ and rs < y for x, y in covered):
                            rm = None
                    if rm:
                        end_n = int(rm.group(1))
                        if info.episode < end_n <= info.episode + 200:
                            info.episode_end = end_n
                            _add_span(spans, b + rm.start(), b + rm.end())

    # ---- 季集合并：1 02 / 01 02（仅当没有季、且数字-数字紧邻） ----
    if info.episode is None and info.season is None and "date" not in info.tags:
        m = re.search(r"(?<!\d)(\d{1,2})[\s._\-](\d{1,2})(?!\d)", stem)
        if m:
            s, e = int(m.group(1)), int(m.group(2))
            pre = stem[max(0, m.start() - 8):m.start()].lower()
            is_audio = ((s in (5, 7) and e == 1)
                        or bool(re.search(r"(?:aac|dts|dd|ac3|eac3|truehd|atmos|flac)[\s._\-]*$", pre)))
            if 1 <= s <= 30 and 1 <= e <= 99 and not is_audio:
                info.season, info.episode = s, e
                _add_span(spans, m.start(), m.end())
                info.confidence = "low"
                info.tags.append("weak_season_episode")

    # ---- 分类 ----
    if kind == "movie":
        info.is_movie = True
    elif kind in ("episode", "variety"):
        info.is_movie = False
    else:
        info.is_movie = info.episode is None and info.season is None and info.year is not None

    if kind == "variety":
        # 综艺库：SxxEyy 等有明确集号的也算正片；加更/花絮等已标 variety_extra
        info.is_variety = True
        if (not info.is_variety_episode
                and "variety_extra" not in info.tags
                and info.episode is not None):
            info.is_variety_episode = True
            info.variety_period = info.variety_period or info.episode

    if info.is_movie and info.episode is not None and info.season is None:
        # 明确电影时，不把标题里的数字当集数
        info.episode = None
        info.confidence = "none"

    # ---- 释放组（末尾全大写或带数字的短 token） ----
    gm = re.search(r"[-_.]([A-Za-z][A-Za-z0-9]{1,15})$", stem)
    if gm and not _TECH_RE.fullmatch(gm.group(1)):
        token = gm.group(1)
        is_ep_token = bool(
            re.fullmatch(r"(?i)s\d{1,2}(?:e\d{1,5})*", token)
            or re.fullmatch(r"(?i)e\d{1,5}", token)
            or re.fullmatch(r"\d{1,5}", token)
        )
        if token.lower() not in ("dv", "hdr", "uhd", "hevc", "avc", "aac", "dts") \
                and not is_ep_token \
                and (token.isupper() or (re.search(r"\d", token) and not re.search(r"[a-z]{3}", token))):
            info.group = token
            _add_span(spans, gm.start(1), gm.end(1))

    # ---- 标题：把所有明显的季集标记也纳入清理，避免残留 ----
    all_spans = list(spans)
    for m in _TECH_RE.finditer(stem):
        all_spans.append((m.start(), m.end()))
    for rx in (
        re.compile(r"(?i)(?<![A-Za-z0-9])s\d{1,2}[\s._\-]*e\d{1,5}(?:[\s._\-]*e?\d{1,5})?"),
        re.compile(r"第\s*" + _CJK_NUM + r"\s*[集话話期季]"),
        re.compile(r"(?i)(?<![A-Za-z0-9])(?:episode|ep|e)[\s._\-]*\d{1,5}(?!\d)"),
        re.compile(r"(?i)(?<![A-Za-z0-9])(?:season|s)[\s._\-]*\d{1,2}(?!\d)"),
        re.compile(r"(?<!\d)\d{1,5}\s*[集话話期]"),
    ):
        for m in rx.finditer(stem):
            all_spans.append((m.start(), m.end()))
    info.title = _clean_title(stem, all_spans, info) or None
    if not info.title:
        info.title = None

    if info.episode is not None and info.confidence == "none":
        info.confidence = "medium"
    return info


def is_daily_episode(name: str) -> bool:
    """是否日期型综艺的正剧（日期 + 可选「期」，无其他文字）。"""
    return parse_media_name(name).is_daily_episode


def rename_daily(name: str, force: bool = False) -> str:
    """日期综艺正剧重命名为 YYYY.MM.DD-期；force=True 时手动保留的花絮也按日期改名。"""
    base = _basename(name)
    info = parse_media_name(base)
    if not (info.is_daily and (info.is_daily_episode or force) and info.date):
        return base
    _, ext = _split_ext(base)
    d = info.date
    if len(d) == 8:
        d = "%s.%s.%s" % (d[:4], d[4:6], d[6:8])
    return "%s-期%s" % (d, info.part or "") + (("." + ext) if ext else "")


def extract_episode(name: str) -> int | None:
    return parse_media_name(name, kind="episode").episode


def extract_season_episode(name: str) -> tuple:
    info = parse_media_name(name, kind="episode")
    return info.season, info.episode


def rename_episode(name: str, template: str = "剧集名称 - S{season:02d}E{episode:02d}") -> str:
    """按识别结果重命名，保留原扩展名。未识别集数时返回原名。"""
    base = _basename(name)
    stem, ext = _split_ext(base)
    info = parse_media_name(base, kind="episode")
    if info.episode is None:
        return base
    season = info.season or 1
    try:
        new = template.format(season=season, episode=info.episode,
                              title=info.title or "剧集名称", year=info.year or "")
    except Exception:
        new = "剧集名称 - S%02dE%02d" % (season, info.episode)
    new = new.strip()
    return new + ("." + ext if ext else "")


# ---------------------------------------------------------------------------
# 自测
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    cases = [
        ("时空旋涡-Vortex.2023.S01E01.第1集.1080p.H.264.25fps-{tmdb-206344}.mkv", dict(season=1, episode=1, year=2023, quality="1080p")),
        ("Some.Show.S02E10.1080p.WEB-DL.x264-GROUP.mkv", dict(season=2, episode=10, quality="1080p")),
        ("Show.1x03.HDTV.mkv", dict(season=1, episode=3)),
        ("剧名.第05集.1080p.mkv", dict(episode=5)),
        ("剧名 第十二集.mp4", dict(episode=12)),
        ("EP07.mkv", dict(episode=7)),
        ("e112.mkv", dict(episode=112)),
        ("1e18.mkv", dict(season=1, episode=18)),
        ("Show.Season 2 Episode 5.mkv", dict(season=2, episode=5)),
        ("Show.S02.1080p.mkv", dict(season=2, episode=None)),
        ("电影.2024.1080p.mkv", dict(episode=None, year=2024)),
        ("Show.2019.S01E05.mkv", dict(season=1, episode=5, year=2019)),
        ("Show.1080p.x265.10bit.mkv", dict(episode=None)),
        ("[Group] Show - 05 [1080p].mkv", dict(episode=5)),
        ("某综艺.2023.第10期.mp4", dict(episode=10, year=2023)),
        ("Show.3e19.mkv", dict(season=3, episode=19)),
        ("Show - 07 - Title.mkv", dict(episode=7)),
        ("Show.2023.12.31.mkv", dict(episode=None, year=2023)),
        ("Show.S01E01-E03.mkv", dict(season=1, episode=1, episode_end=3)),
        ("Show.S01E02E03.mkv", dict(season=1, episode=2, episode_end=3)),
        ("Show.第1季.第2集.mkv", dict(season=1, episode=2)),
        ("Show.S1 EP2.mkv", dict(season=1, episode=2)),
        ("Show.0102.mkv", dict(season=1, episode=2)),
        ("动漫.102.mkv", dict(episode=102)),
        ("Show.EP.05.mkv", dict(episode=5)),
        ("Show.2160p.HDR.DV.mkv", dict(episode=None, quality="2160p")),
        ("Show.Complete.S01.mkv", dict(season=1)),
        ("Show.S01E01.2160p.WEB-DL.HEVC.DDP5.1-GROUP.mkv", dict(season=1, episode=1, quality="2160p")),
        ("《某剧》第12集.1080p.mkv", dict(episode=12)),
        ("Show.S01.E02.1080p.mkv", dict(season=1, episode=2)),
        ("Show.Season.01.Episode.02.mkv", dict(season=1, episode=2)),
        ("【字幕组】某番 [03][1080p][简繁].mkv", dict(episode=3)),
        ("Show.2024.第1期.4K.mkv", dict(episode=1, year=2024)),
        ("Show.EP01-03.1080p.mkv", dict(episode=1, episode_end=3)),
        ("Show.01-03.1080p.mkv", dict(episode=1, episode_end=3)),
        ("Show.S1.E2.mkv", dict(season=1, episode=2)),
        ("Show.1x01.720p.mkv", dict(season=1, episode=1)),
        ("纪录片.第三集.2160p.mkv", dict(episode=3)),
        ("Show.2023.S01E10.REPACK.1080p.WEB-DL.DDP5.1.H.264-GROUP.mkv", dict(season=1, episode=10, year=2023)),
        ("Show.1080p.x264.AAC5.1.10bit.mkv", dict(episode=None)),
        ("Show.S01E05.2160p.WEB-DL.DV.HDR.DDP5.1.Atmos-GROUP.mkv", dict(season=1, episode=5)),
        ("Show.S01E01 - Title.mkv", dict(season=1, episode=1)),
        ("24(1).mp4", dict(episode=24)),
        ("24（2）.mp4", dict(episode=24)),
        ("24 (1).mp4", dict(episode=24)),
        ("24(01).mp4", dict(episode=24)),
        ("02(1).mp4", dict(episode=2)),
        ("Show 2 (05).mkv", dict(episode=5)),
        ("Show 3 (24).mkv", dict(episode=24)),
        ("Show (05).mkv", dict(episode=5)),
        ("Show.E03.1080p.mkv", dict(episode=3)),
        ("动漫 第102话.mkv", dict(episode=102)),
        ("Show - S02E03 - 第3集.mkv", dict(season=2, episode=3)),
        ("Show.2023.第10集.1080p.mkv", dict(episode=10, year=2023)),
        ("2026.09.26-期.mp4", dict(is_daily=True, is_daily_episode=True, date="20260926")),
        ("2026.10.17.mp4", dict(is_daily=True, is_daily_episode=True, date="20261017")),
        ("2026.10.10期.mp4", dict(is_daily=True, is_daily_episode=True, date="20261010")),
        ("2026.11.09-加更版.mp4", dict(is_daily=True, is_daily_episode=False, date="20261109")),
        ("2026.09.20-特别企划第32期.mp4", dict(is_daily=True, is_daily_episode=False)),
        ("2026-07-10 第12期：范丞丞被节奏美女包围团.mp4", dict(is_daily=True, is_daily_episode=True, date="20260710")),
        ("2026-06-29 第10期加更：张真源飞身大撕断名牌.mp4", dict(is_daily=True, is_daily_episode=False, date="20260629")),
        ("2026-07-10 第12期下：副标题.mp4", dict(is_daily=True, is_daily_episode=True, part="下", date="20260710")),
        ("2026-07-10 第12期 下集预告.mp4", dict(is_daily=True, is_daily_episode=False, date="20260710")),
        ("20260710第12期：副标题.mp4", dict(is_daily=True, is_daily_episode=True, date="20260710")),
        # 动漫组命名：方括号集号 / 短横线集号，技术标记里的数字不能当集数
        ("[Hataraku Saibou Black][02][BIG5][1080P].mp4", dict(episode=2)),
        ("[Hataraku Saibou Black][13][BIG5][1080P][END].mp4", dict(episode=13)),
        ("[Lilith-Raws] Hataraku Saibou Black - 01 [Baha][WEB-DL][1080p][AVC AAC][CHT][MP4].mp4", dict(episode=1)),
        ("[ANi] 地縛少年花子君 2 - 13 [1080P][Baha][WEB-DL][AAC AVC][CHT].mp4", dict(episode=13)),
        ("[ANi] 地縛少年花子君 2 - 24 [1080P][Baha][WEB-DL][AAC AVC][CHT].mp4", dict(episode=24)),
        ("[Group] Show - 05 [1080p][x264][AAC].mkv", dict(episode=5)),
        ("[MCE][Houkago Shounen Hanako-kun][GB][01][1080P][x264 AAC].mp4", dict(episode=1)),
    ]
    fails = 0
    for name, exp in cases:
        info = parse_media_name(name)
        bad = []
        for k, v in exp.items():
            got = getattr(info, k)
            if got != v:
                bad.append("%s=%r(期望%r)" % (k, got, v))
        status = "OK  " if not bad else "FAIL"
        if bad:
            fails += 1
        print(status, name)
        print("     ", info.as_dict())
        if bad:
            print("     差异:", "; ".join(bad))

    print("\n--- 识别库分家（剧集库 / 综艺库） ---")
    lib_cases = [
        ("episode", "2026-07-10 第12期：范丞丞.mp4",
         dict(is_daily=False, is_variety=False, episode=12)),
        ("episode", "Show.S01E05.1080p.mkv",
         dict(is_variety=False, episode=5)),
        ("variety", "2026-07-10 第12期：范丞丞.mp4",
         dict(is_daily=True, is_daily_episode=True, is_variety=True,
              is_variety_episode=True)),
        ("variety", "2026-06-29 第10期加更：张真源.mp4",
         dict(is_daily=True, is_variety=True, is_variety_episode=False)),
        ("variety", "奔跑吧 第12期.mp4",
         dict(is_daily=False, is_variety=True, is_variety_episode=True,
              variety_period=12, episode=12)),
        ("variety", "奔跑吧 第12期加更.mp4",
         dict(is_variety=True, is_variety_episode=False)),
        ("variety", "奔跑吧 第7期下：副标题.mp4",
         dict(is_variety_episode=True, variety_period=7, part="下")),
        ("variety", "Show.S01E05.1080p.mkv",
         dict(is_variety=True, is_variety_episode=True, episode=5)),
        # 期号后「游戏纯享」等衍生版：自动排除，但不误伤正片/正常剧集
        ("variety", "2026.06.09-第10期游戏纯享(1).mp4",
         dict(is_daily=True, is_daily_episode=False, is_variety=True,
              is_variety_episode=False)),
        ("variety", "2026.06.23 第12期游戏纯享.mp4",
         dict(is_daily=True, is_daily_episode=False, is_variety=True,
              is_variety_episode=False)),
        ("variety", "2026.06.09-第10期：游戏纯享版(1).mp4",
         dict(is_daily=True, is_daily_episode=False, is_variety=True,
              is_variety_episode=False)),
        ("variety", "2026-07-10 第13期：游戏环节大盘点.mp4",
         dict(is_daily=True, is_daily_episode=True, is_variety=True,
              is_variety_episode=True)),
        ("variety", "2026.05.24-第8期下-4K.高码率.mp4",
         dict(is_daily=True, is_daily_episode=True, is_variety=True,
              is_variety_episode=True, part="下")),
        # 技术标记（2160p 等）夹在日期与期号之间时，上/中/下仍要识别
        ("variety", "2026-09-10 2160p.第1期上：王星越喜提首站导游.mp4",
         dict(is_daily=True, is_daily_episode=True, is_variety=True,
              is_variety_episode=True, part="上", date="20260910")),
        ("variety", "2026-09-10 2160p.第1期中：全员感受世界杯氛围.mp4",
         dict(is_daily=True, is_daily_episode=True, is_variety=True,
              is_variety_episode=True, part="中", date="20260910")),
        ("variety", "2026-09-11 2160p.第1期下：吴君如邓为船头热舞.mp4",
         dict(is_daily=True, is_daily_episode=True, is_variety=True,
              is_variety_episode=True, part="下", date="20260911")),
        # 上/中/下用括号包裹的写法：第3期（下）
        ("variety", "2026-09-25 2160p.第3期（下）.mp4",
         dict(is_daily=True, is_daily_episode=True, is_variety=True,
              is_variety_episode=True, part="下", date="20260925")),
        ("variety", "2026-09-25 2160p.第3期（上）.mp4",
         dict(is_daily=True, is_daily_episode=True, is_variety=True,
              is_variety_episode=True, part="上", date="20260925")),
        ("variety", "2026-10-23 2160p.第7期(下).mp4",
         dict(is_daily=True, is_daily_episode=True, is_variety=True,
              is_variety_episode=True, part="下", date="20261023")),
        # 中文数字期号：第四十八期 = 第48期，正片不能误判成花絮/非正片
        ("variety", "2026.12.12-第四十八期-4K.mkv",
         dict(is_daily=True, is_daily_episode=True, is_variety=True,
              is_variety_episode=True, date="20261212")),
        ("variety", "2026.12.12-第四十八期上-4K.mkv",
         dict(is_daily=True, is_daily_episode=True, is_variety=True,
              is_variety_episode=True, date="20261212", part="上")),
        ("variety", "2026.12.13-第四十八期-加更版.mp4",
         dict(is_daily=True, is_daily_episode=False, is_variety=True,
              is_variety_episode=False)),
        ("variety", "2026.12.20-特别企划.mp4",
         dict(is_daily=True, is_daily_episode=False, is_variety=True,
              is_variety_episode=False)),
        ("variety", "奔跑吧 第四十八期加更.mp4",
         dict(is_variety=True, is_variety_episode=False)),
        ("episode", "2026.06.09-第10期游戏纯享(1).mp4",
         dict(is_daily=False, is_variety=False, episode=10)),
        ("episode", "游戏纯享 第1集.mp4",
         dict(is_daily=False, is_variety=False, episode=1)),
        # 综艺新默认名：SxxEyy（顺排 E）与第N期/上中下同时存在时，
        # 季号取 SxxEyy，期号/日期/上下保留供刮削识别
        ("variety", "哈哈哈哈哈-S06E07-2026-04-25期-第4期上.mp4",
         dict(season=6, episode=4, variety_period=4, part="上",
              date="20260425", is_variety=True, is_variety_episode=True)),
    ]
    for kind, name, exp in lib_cases:
        info = parse_media_name(name, kind=kind)
        bad = ["%s=%r(期望%r)" % (k, getattr(info, k), v)
               for k, v in exp.items() if getattr(info, k) != v]
        if bad:
            fails += 1
        print(("OK  " if not bad else "FAIL"), kind, name)
        if bad:
            print("     差异:", "; ".join(bad))

    print("\n--- 父目录补季 ---")
    parent_cases = [
        ("Show.E05.mkv", ["第二季"], dict(season=2, episode=5)),
        ("Show - 05.mkv", ["Season 2"], dict(season=2, episode=5)),
        ("Show.01.mkv", ["S03"], dict(season=3, episode=1)),
        ("动漫.102.mkv", ["第4季"], dict(season=4, episode=102)),
        ("Show.S02E03.mkv", ["第二季"], dict(season=2, episode=3)),
        ("Show.E05.mkv", ["1"], dict(season=1, episode=5)),
        ("Show.01.mkv", ["02"], dict(season=2, episode=1)),
        ("Show.E03.mkv", ["三"], dict(season=3, episode=3)),
        ("Show.E03.mkv", ["2026"], dict(season=None, episode=3)),
    ]
    for name, parents, exp in parent_cases:
        info = parse_media_name(name, parents=parents)
        bad = ["%s=%r(期望%r)" % (k, getattr(info, k), v)
               for k, v in exp.items() if getattr(info, k) != v]
        if bad:
            fails += 1
        print(("OK  " if not bad else "FAIL"), name, parents)
        if bad:
            print("     差异:", "; ".join(bad))
    print("\n失败 %d / %d" % (fails, len(cases) + len(parent_cases) + len(lib_cases)))
