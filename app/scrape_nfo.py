"""刮削中心：生成 Kodi / Emby / Jellyfin 通用的 NFO XML。"""
from __future__ import annotations

import datetime
import re
from xml.sax.saxutils import escape


def _esc(value) -> str:
    text = "" if value is None else str(value)
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", text)
    return escape(text, {'"': "&quot;"})


def _dateadded() -> str:
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _ratings(meta: dict) -> str:
    rating = float(meta.get("rating") or 0)
    votes = int(meta.get("votes") or 0)
    if rating <= 0 and votes <= 0:
        return ""
    return (
        "  <ratings>\n"
        '    <rating name="themoviedb" max="10" default="true">\n'
        "      <value>%s</value>\n"
        "      <votes>%d</votes>\n"
        "    </rating>\n"
        "  </ratings>\n"
        "  <rating>%s</rating>\n"
    ) % (("%.1f" % rating), votes, ("%.1f" % rating))


def _actors(meta: dict) -> str:
    out = []
    for i, a in enumerate(meta.get("actors") or []):
        if isinstance(a, str):
            a = {"name": a}
        out.append("  <actor>\n")
        out.append("    <name>%s</name>\n" % _esc(a.get("name")))
        out.append("    <role>%s</role>\n" % _esc(a.get("role")))
        out.append("    <order>%d</order>\n" % int(a.get("order") or i))
        if a.get("tmdb_id"):
            out.append("    <tmdbid>%d</tmdbid>\n" % int(a["tmdb_id"]))
            out.append("    <profile>https://www.themoviedb.org/person/%d</profile>\n"
                       % int(a["tmdb_id"]))
        if a.get("profile"):
            out.append("    <thumb>%s</thumb>\n" % _esc(a["profile"]))
        out.append("  </actor>\n")
    return "".join(out)


def _multi(tag: str, values) -> str:
    return "".join("  <%s>%s</%s>\n" % (tag, _esc(v), tag)
                   for v in (values or []) if str(v or "").strip())


def _crew_find(meta: dict, name: str, jobs) -> dict:
    for c in meta.get("crew") or []:
        if c.get("name") == name and c.get("job") in jobs:
            return c
    return {}


def _credits_xml(meta: dict) -> str:
    out = []
    for name in meta.get("writers") or []:
        c = _crew_find(meta, name, ("Writer", "Screenplay", "Story"))
        tid = int((c or {}).get("tmdb_id") or 0)
        attr = (' tmdbid="%d"' % tid) if tid else ""
        out.append("  <credits%s>%s</credits>\n" % (attr, _esc(name)))
    return "".join(out)


def _person_tags(meta: dict, tag: str, names) -> str:
    jobs = ("Director",) if tag == "director" else ("Producer",)
    out = []
    for name in names or []:
        c = _crew_find(meta, name, jobs)
        tid = int((c or {}).get("tmdb_id") or 0)
        attr = (' tmdbid="%d"' % tid) if tid else ""
        out.append("  <%s%s>%s</%s>\n" % (tag, attr, _esc(name), tag))
    return "".join(out)


def _crew_xml(meta: dict) -> str:
    allowed = {"Director", "Writer", "Screenplay", "Story",
               "Producer", "Executive Producer"}
    out = []
    for c in meta.get("crew") or []:
        job = str(c.get("job") or "")
        if job not in allowed or not c.get("name"):
            continue
        tid = int(c.get("tmdb_id") or 0)
        out.append("  <crew>\n")
        out.append("    <name>%s</name>\n" % _esc(c.get("name")))
        out.append('    <role subrole="%s">%s</role>\n'
                   % (_esc(job), _esc(job.upper())))
        if c.get("profile"):
            out.append("    <thumb>%s</thumb>\n" % _esc(c.get("profile")))
        if tid:
            out.append("    <profile>https://www.themoviedb.org/person/%d</profile>\n" % tid)
            out.append("    <tmdbid>%d</tmdbid>\n" % tid)
        out.append("  </crew>\n")
    return "".join(out)


def _languages_xml(meta: dict) -> str:
    vals = [str(x) for x in (meta.get("languages") or []) if str(x or "").strip()]
    if not vals:
        return ""
    return "  <languages>%s</languages>\n" % _esc(" / ".join(vals))


def build_movie_nfo(meta: dict, poster: str = "poster.jpg",
                    fanart: str = "fanart.jpg", fileinfo: str = "",
                    original_filename: str = "") -> str:
    tmdb_id = int(meta.get("tmdb_id") or 0)
    imdb = str(meta.get("imdb_id") or "")
    wikidata = str(meta.get("wikidata_id") or "")
    cert = str(meta.get("certification") or "")
    logo = str(meta.get("logo") or "")
    collection = str(meta.get("collection") or "")
    unique = []
    if tmdb_id:
        unique.append('  <uniqueid type="tmdb" default="%s">%d</uniqueid>\n'
                      % ("false" if imdb else "true", tmdb_id))
    if imdb:
        unique.append('  <uniqueid type="imdb" default="true">%s</uniqueid>\n' % _esc(imdb))
    if wikidata:
        unique.append('  <uniqueid type="wikidata" default="false">%s</uniqueid>\n' % _esc(wikidata))
    parts = [
        '<?xml version="1.0" encoding="UTF-8" standalone="yes" ?>\n<movie>\n',
        "  <title>%s</title>\n" % _esc(meta.get("title")),
        "  <originaltitle>%s</originaltitle>\n" % _esc(meta.get("original_title")),
        "  <sorttitle>%s</sorttitle>\n" % _esc(meta.get("title")),
        "  <epbookmark/>\n",
        "  <year>%s</year>\n" % _esc(meta.get("year")),
        _ratings(meta),
        "  <userrating>0</userrating>\n",
        ("  <set>%s</set>\n" % _esc(collection)) if collection else "  <set/>\n",
        "  <plot>%s</plot>\n" % _esc(meta.get("plot")),
        "  <outline>%s</outline>\n" % _esc(meta.get("plot")),
        "  <tagline>%s</tagline>\n" % _esc(meta.get("tagline")),
        "  <runtime>%d</runtime>\n" % int(meta.get("runtime") or 0),
        '  <thumb aspect="poster">%s</thumb>\n' % _esc(poster),
        ('  <thumb aspect="clearlogo">%s</thumb>\n' % _esc(logo)) if logo else "",
        "  <fanart>\n    <thumb>%s</thumb>\n  </fanart>\n" % _esc(fanart),
        "  <mpaa>%s</mpaa>\n" % _esc(cert),
        "  <certification>%s</certification>\n" % _esc(cert),
        "  <id>%s</id>\n" % _esc(imdb or str(tmdb_id)) if (imdb or tmdb_id) else "",
        ("  <tmdbid>%d</tmdbid>\n" % tmdb_id) if tmdb_id else "",
        "".join(unique),
        _multi("country", meta.get("countries")),
        "  <status>Released</status>\n",
        "  <code/>\n",
        "  <premiered>%s</premiered>\n" % _esc(meta.get("premiered")),
        "  <watched>false</watched>\n",
        "  <playcount>0</playcount>\n",
        _multi("genre", meta.get("genres")),
        _multi("studio", meta.get("studios")),
        _credits_xml(meta),
        _person_tags(meta, "director", meta.get("directors")),
        _multi("tag", meta.get("tags")),
        _actors(meta),
        _person_tags(meta, "producer", meta.get("producers")),
        ("  <trailer>%s</trailer>\n" % _esc(meta.get("trailer"))) if meta.get("trailer") else "",
        _languages_xml(meta),
        "  <dateadded>%s</dateadded>\n" % _dateadded(),
        fileinfo,
        "  <source>UNKNOWN</source>\n",
        "  <edition>NONE</edition>\n",
        "  <original_filename>%s</original_filename>\n" % _esc(original_filename),
        "  <user_note/>\n",
        "  <english_title>%s</english_title>\n" % _esc(meta.get("english_title")),
        _crew_xml(meta),
        "  <tmm_locked/>\n",
        "</movie>\n",
    ]
    return "".join(parts)


def build_tvshow_nfo(meta: dict, poster: str = "poster.jpg",
                     fanart: str = "fanart.jpg",
                     original_filename: str = "") -> str:
    tmdb_id = int(meta.get("tmdb_id") or 0)
    imdb = str(meta.get("imdb_id") or "")
    wikidata = str(meta.get("wikidata_id") or "")
    cert = str(meta.get("certification") or "")
    logo = str(meta.get("logo") or "")
    unique = []
    if tmdb_id:
        unique.append('  <uniqueid type="tmdb" default="%s">%d</uniqueid>\n'
                      % ("false" if imdb else "true", tmdb_id))
    if imdb:
        unique.append('  <uniqueid type="imdb" default="true">%s</uniqueid>\n' % _esc(imdb))
    if wikidata:
        unique.append('  <uniqueid type="wikidata" default="false">%s</uniqueid>\n' % _esc(wikidata))
    return "".join([
        '<?xml version="1.0" encoding="UTF-8" standalone="yes" ?>\n<tvshow>\n',
        "  <title>%s</title>\n" % _esc(meta.get("title")),
        "  <originaltitle>%s</originaltitle>\n" % _esc(meta.get("original_title")),
        "  <sorttitle>%s</sorttitle>\n" % _esc(meta.get("title")),
        "  <year>%s</year>\n" % _esc(meta.get("year")),
        _ratings(meta),
        "  <userrating>0</userrating>\n",
        "  <plot>%s</plot>\n" % _esc(meta.get("plot")),
        "  <outline>%s</outline>\n" % _esc(meta.get("plot")),
        "  <tagline>%s</tagline>\n" % _esc(meta.get("tagline")),
        "  <runtime>%d</runtime>\n" % int(meta.get("runtime") or 0),
        '  <thumb aspect="poster">%s</thumb>\n' % _esc(poster),
        ('  <thumb aspect="clearlogo">%s</thumb>\n' % _esc(logo)) if logo else "",
        "  <fanart>\n    <thumb>%s</thumb>\n  </fanart>\n" % _esc(fanart),
        "  <mpaa>%s</mpaa>\n" % _esc(cert),
        "  <certification>%s</certification>\n" % _esc(cert),
        "  <id>%s</id>\n" % _esc(imdb or str(tmdb_id)) if (imdb or tmdb_id) else "",
        ("  <tmdbid>%d</tmdbid>\n" % tmdb_id) if tmdb_id else "",
        "".join(unique),
        _multi("country", meta.get("countries")),
        "  <status>Continuing</status>\n",
        "  <code/>\n",
        "  <premiered>%s</premiered>\n" % _esc(meta.get("premiered")),
        "  <watched>false</watched>\n",
        "  <playcount>0</playcount>\n",
        _multi("genre", meta.get("genres")),
        _multi("studio", meta.get("studios")),
        _credits_xml(meta),
        _person_tags(meta, "director", meta.get("directors")),
        _multi("tag", meta.get("tags")),
        _actors(meta),
        _person_tags(meta, "producer", meta.get("producers")),
        ("  <trailer>%s</trailer>\n" % _esc(meta.get("trailer"))) if meta.get("trailer") else "",
        _languages_xml(meta),
        "  <dateadded>%s</dateadded>\n" % _dateadded(),
        "  <season>-1</season>\n",
        "  <episode>-1</episode>\n",
        "  <displayseason>-1</displayseason>\n",
        "  <displayepisode>-1</displayepisode>\n",
        "  <source>UNKNOWN</source>\n",
        "  <edition>NONE</edition>\n",
        "  <original_filename>%s</original_filename>\n" % _esc(original_filename),
        "  <user_note/>\n",
        "  <english_title>%s</english_title>\n" % _esc(meta.get("english_title")),
        _crew_xml(meta),
        "  <tmm_locked/>\n",
        "</tvshow>\n",
    ])


# 第 0 季（特别篇）的空/英文默认季名：飞牛影视按 <name> 显示季标题，
# 写成 Season 00 / Specials 会被当成「未知季」，统一改成中文「特别篇」。
_SPECIAL_DEFAULT_NAMES = {"", "season 0", "season 00", "specials", "special"}
_SEASON_EN_RE = re.compile(r"(?i)^season\s*\d+$")
# TMDB 默认季名：Season 01 / 第 1 季 / 第一季。分季来源里这种名字不能直接当成本地
# 第 N 季的季名（《灵魂摆渡·十年》第 1 季绑到本地 S04 会显示成「第 1 季」）。
_SEASON_GENERIC_RE = re.compile(
    r"(?i)^(?:season\s*\d+|第\s*[0-9零〇一二两三四五六七八九十百]+\s*[季部])$")


def is_default_season_title(title) -> bool:
    """季名是否只是 TMDB 的默认序号名（空 / Season 1 / 第 1 季）。"""
    name = str(title or "").strip()
    return not name or bool(_SEASON_GENERIC_RE.match(name))


def _season_display_name(season: int, title) -> str:
    no = int(season)
    name = str(title or "").strip()
    if no == 0 and name.lower() in _SPECIAL_DEFAULT_NAMES:
        return "特别篇"
    # 默认序号名统一按本地季号显示：避免飞牛影视季列表出现英文 Season 01/02，
    # 也避免分季来源的「第 1 季」被原样写进本地第 4 季。
    if is_default_season_title(name):
        return "特别篇" if no == 0 else "第 %d 季" % no
    return name


def force_special_season_name(text: str) -> str:
    """把第 0 季 NFO 里默认的英文季名改为「特别篇」（兼容旧缓存文本）。"""
    if not text:
        return text

    # 飞牛影视读季标题用的是 <title>，<name> 和 <title> 都要替换
    for tag in ("name", "title"):
        def repl(m, tag=tag):
            v = (m.group(1) or "").strip()
            if v.lower() in _SPECIAL_DEFAULT_NAMES:
                return "<%s>特别篇</%s>" % (tag, tag)
            return m.group(0)

        text = re.sub(r"<%s>(.*?)</%s>" % (tag, tag), repl, text,
                      count=1, flags=re.S)
    return text


def ensure_flyniu_season_fields(text: str, season_no: int) -> str:
    """补齐飞牛影视需要的季字段：<seasonnumber> 和 <title>。

    飞牛不认 Kodi 的 <season>0</season> / <name>，只认这两个字段；
    缺了会把第 0 季建成「未知季」。Kodi/Jellyfin 会忽略多余字段。
    仅补缺失项，不覆盖已有内容（保留用户编辑）。
    """
    if not text:
        return text
    no = int(season_no)
    if "<seasonnumber>" not in text:
        if re.search(r"<season>\s*-?\d+\s*</season>", text):
            text = re.sub(
                r"(<season>\s*-?\d+\s*</season>)",
                r"\1\n  <seasonnumber>%d</seasonnumber>" % no,
                text, count=1)
        else:
            text = re.sub(
                r"(<season>\s*\n)",
                r"\1  <seasonnumber>%d</seasonnumber>\n" % no,
                text, count=1)
    if "<title>" not in text:
        m = re.search(r"<name>(.*?)</name>", text, re.S)
        name = (m.group(1).strip() if m else "")
        if not name:
            name = "特别篇" if no == 0 else ("第 %d 季" % no)
        elif no > 0 and _SEASON_EN_RE.match(name):
            name = "第 %d 季" % no
        if re.search(r"<name>.*?</name>", text, re.S):
            text = re.sub(
                r"(<name>.*?</name>)",
                r"\1\n  <title>%s</title>" % name,
                text, count=1, flags=re.S)
        else:
            text = re.sub(
                r"(<seasonnumber>\d+</seasonnumber>\n)",
                r"\1  <name>%s</name>\n  <title>%s</title>\n" % (name, name),
                text, count=1)
    return text


def ensure_season_air_fields(text: str, air_date="", year="") -> str:
    """补齐季 NFO 的 <premiered>/<year>（只补缺失项，保留已有编辑）。

    飞牛影视的季详情靠这两个字段显示年份；旧缓存文本没有它们时在写盘前补上。
    """
    if not text:
        return text
    air = str(air_date or "").strip()
    y = str(year or "").strip()
    if not y and len(air) >= 4 and air[:4].isdigit():
        y = air[:4]
    block = ""
    if air and "<premiered>" not in text:
        block += "  <premiered>%s</premiered>\n" % _esc(air)
    if y and "<year>" not in text:
        block += "  <year>%s</year>\n" % _esc(y)
    if not block:
        return text
    for anchor in ("  <thumb", "<thumb", "</season>"):
        idx = text.find(anchor)
        if idx >= 0:
            return text[:idx] + block + text[idx:]
    return text


def build_season_nfo(season: int, season_meta: dict | None) -> str:
    sm = season_meta or {}
    name = _season_display_name(season, sm.get("title"))
    air = str(sm.get("air_date") or sm.get("premiered") or "").strip()
    year = str(sm.get("year") or "").strip()
    if not year and len(air) >= 4 and air[:4].isdigit():
        year = air[:4]
    return "".join([
        '<?xml version="1.0" encoding="UTF-8" standalone="yes" ?>\n<season>\n',
        "  <season>%d</season>\n" % int(season),
        "  <seasonnumber>%d</seasonnumber>\n" % int(season),
        "  <name>%s</name>\n" % _esc(name),
        "  <title>%s</title>\n" % _esc(name),
        "  <plot>%s</plot>\n" % _esc(sm.get("plot")),
        ("  <premiered>%s</premiered>\n" % _esc(air)) if air else "",
        ("  <year>%s</year>\n" % _esc(year)) if year else "",
        '  <thumb aspect="poster">season%02d-poster.jpg</thumb>\n' % int(season),
        "</season>\n",
    ])


def build_episode_nfo(show: dict, ep: dict, ep_meta: dict | None,
                      season_override=None, fileinfo: str = "") -> str:
    em = ep_meta or {}
    season = int(season_override if season_override is not None
                 else (ep.get("season") or 0))
    episode = int(ep.get("episode") or 0)
    title = em.get("title") or ""
    if not title:
        # 没有 TMDB 集标题时，不要拿扫描出的剧名当集标题
        title = "第 %d 集" % episode
    plot = em.get("plot") or ""
    rating = float(em.get("rating") or 0)
    directors = [str(x).strip() for x in (em.get("directors") or [])
                 if str(x or "").strip()]
    writers = [str(x).strip() for x in (em.get("writers") or [])
               if str(x or "").strip()]
    # S00 逐集绑定 TMDB 电影时，集 NFO 带上电影的完整元信息
    return "".join([
        '<?xml version="1.0" encoding="UTF-8" standalone="yes" ?>\n<episodedetails>\n',
        "  <title>%s</title>\n" % _esc(title),
        "  <showtitle>%s</showtitle>\n" % _esc(show.get("title")),
        "  <season>%d</season>\n" % season,
        "  <episode>%d</episode>\n" % episode,
        "  <plot>%s</plot>\n" % _esc(plot),
        "  <outline>%s</outline>\n" % _esc(plot),
        ("  <tagline>%s</tagline>\n" % _esc(em.get("tagline")))
        if em.get("tagline") else "",
        _multi("genre", em.get("genres")),
        "".join("  <director>%s</director>\n" % _esc(x) for x in directors),
        "".join("  <credits>%s</credits>\n" % _esc(x) for x in writers),
        ("  <rating>%.1f</rating>\n" % rating) if rating > 0 else "",
        "  <aired>%s</aired>\n" % _esc(em.get("aired") or ep.get("aired")),
        "  <runtime>%d</runtime>\n" % int(em.get("runtime") or 0),
        _actors(em),
        ("  <id>%d</id>\n" % int(show.get("tmdb_id") or 0))
        if int(show.get("tmdb_id") or 0) else "",
        ('  <uniqueid type="tmdb" default="true">%d</uniqueid>\n'
         % int(show.get("tmdb_id") or 0))
        if int(show.get("tmdb_id") or 0) else "",
        "  <playcount>0</playcount>\n",
        "  <dateadded>%s</dateadded>\n" % _dateadded(),
        fileinfo,
        "</episodedetails>\n",
    ])
