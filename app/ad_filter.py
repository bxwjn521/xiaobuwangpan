"""HLS 广告段过滤（移植自 LibreTV 的 src/lib/m3u8.ts）。

四层，按可靠度依次：
1. URL 特征中插段（adjump / advert / /ad/）——整段分片都命中才删；
2. 长正片段之间的超短插入段（≤30s，前后邻段都 ≥120s）；
3. 片头无特征插入段（dytt 式：位于片头 + ≤90s + ≤20 片 + 其后仍有分段）；
   多分组封装（片头组与其余组同构）时跳过，避免误删正片；
4. 清理首分片之前失去语义的 DISCONTINUITY。

保守原则：任何一项不满足就原样保留。删的是分片本身，保留段前 DISCONTINUITY
作为新的分段边界；段内 EXT-X-KEY / EXT-X-MAP 一律保留（正片可能复用）。
"""
import re

AD_URL_RE = re.compile(r"adjump|advert|/ads?/", re.I)

LEAD_AD_MAX_SECONDS = 90
LEAD_AD_MAX_SEGMENTS = 20
INTERSTITIAL_MAX_SECONDS = 30
INTERSTITIAL_NEIGHBOR_MIN_SECONDS = 120

_DISC = "#EXT-X-DISCONTINUITY"


def _is_disc(line: str) -> bool:
    return line.strip() == _DISC


def _is_segment(line: str) -> bool:
    t = line.strip()
    return t != "" and not t.startswith("#")


def _is_key_or_map(line: str) -> bool:
    t = line.strip()
    return t.startswith("#EXT-X-KEY") or t.startswith("#EXT-X-MAP")


def _extinf_seconds(line: str) -> float:
    m = re.match(r"#EXTINF:(\d+(?:\.\d+)?)", line.strip())
    try:
        return float(m.group(1)) if m else 0.0
    except ValueError:
        return 0.0


def _scan_groups(lines):
    """按 DISCONTINUITY 切成组，返回每组的行区间、段数、总时长。"""
    disc_idx = [i for i, l in enumerate(lines) if _is_disc(l)]
    bounds = [0] + disc_idx + [len(lines)]
    groups = []
    for k in range(len(bounds) - 1):
        start = 0 if k == 0 else bounds[k] + 1
        end = bounds[k + 1]
        seconds = 0.0
        count = 0
        for i in range(start, end):
            sec = _extinf_seconds(lines[i])
            if sec:
                seconds += sec
            elif _is_segment(lines[i]):
                count += 1
        groups.append({
            "start": start,
            "end": end,
            "disc": -1 if k == 0 else bounds[k],
            "seconds": seconds,
            "count": count,
        })
    return groups


def _drop_lines(lines, drop):
    if not any(drop):
        return "\n".join(lines)
    return "\n".join(l for i, l in enumerate(lines) if not drop[i])


def _strip_marked_ad_groups(content: str) -> str:
    """按 URL 特征剔除任意位置的广告段（段内全部分片都命中才删）。"""
    lines = content.split("\n")
    drop = [False] * len(lines)
    # 首个 DISCONTINUITY 之前也可能整段是广告（片头广告），原实现只从 disc
    # 之后开始切组，会把它漏掉。
    _first = next((i for i, l in enumerate(lines) if _is_disc(l)), len(lines))
    if _first > 0:
        _cnt = 0
        _all = True
        for k in range(0, _first):
            if _is_segment(lines[k]):
                _cnt += 1
                if not AD_URL_RE.search(lines[k].strip()):
                    _all = False
        if _cnt > 0 and _all:
            for k in range(0, _first):
                if not _is_key_or_map(lines[k]):
                    drop[k] = True
    i = 0
    while i < len(lines):
        if not _is_disc(lines[i]):
            i += 1
            continue
        j = i + 1
        count = 0
        all_ad = True
        while j < len(lines) and not _is_disc(lines[j]):
            if _is_segment(lines[j]):
                count += 1
                if not AD_URL_RE.search(lines[j].strip()):
                    all_ad = False
            j += 1
        if count > 0 and all_ad:
            drop[i] = True
            for k in range(i + 1, j):
                if _is_key_or_map(lines[k]):
                    continue
                drop[k] = True
        i = j
    return _drop_lines(lines, drop)


def _strip_interstitial_ad_groups(content: str) -> str:
    """剔除长正片段之间的超短插入段（中插广告）。"""
    lines = content.split("\n")
    groups = _scan_groups(lines)
    drop = [False] * len(lines)
    for k in range(1, len(groups)):
        g = groups[k]
        if g["count"] == 0 or g["disc"] < 0:
            continue
        if g["seconds"] <= 0 or g["seconds"] > INTERSTITIAL_MAX_SECONDS:
            continue
        prev = groups[k - 1] if k - 1 >= 0 else None
        nxt = groups[k + 1] if k + 1 < len(groups) else None
        if not prev or prev["seconds"] < INTERSTITIAL_NEIGHBOR_MIN_SECONDS:
            continue
        if not nxt or nxt["seconds"] < INTERSTITIAL_NEIGHBOR_MIN_SECONDS:
            continue
        drop[g["disc"]] = True
        for i in range(g["start"], g["end"]):
            if _is_key_or_map(lines[i]):
                continue
            drop[i] = True
    return _drop_lines(lines, drop)


def _strip_lead_ad_group(content: str) -> str:
    """剔除片头插入的广告段（dytt 式启发式）。"""
    lines = content.split("\n")
    disc_idx = [i for i, l in enumerate(lines) if _is_disc(l)]

    # 多分组封装：片头组与其余组同构 ⇒ 是封装边界，不是广告
    if len(disc_idx) >= 4:
        def group_size(a, b):
            return sum(1 for k in range(a, b) if _is_segment(lines[k]))

        lead_size = group_size(disc_idx[0] + 1, disc_idx[1])
        others = []
        for g in range(1, len(disc_idx)):
            end = disc_idx[g + 1] if g + 1 < len(disc_idx) else len(lines)
            others.append(group_size(disc_idx[g] + 1, end))
        sorted_sizes = sorted(others)
        median = sorted_sizes[len(sorted_sizes) // 2]
        if abs(lead_size - median) <= max(3, median * 0.5):
            return content

    if not disc_idx:
        return content
    first_disc = disc_idx[0]
    # 首个 DISCONTINUITY 之前必须没有分片（否则是正常分段边界）
    if any(_is_segment(lines[i]) for i in range(0, first_disc)):
        return content
    next_disc = next((i for i in disc_idx[1:] if i > first_disc), None)
    if next_disc is None:
        return content

    seconds = 0.0
    count = 0
    for i in range(first_disc + 1, next_disc):
        sec = _extinf_seconds(lines[i])
        if sec:
            seconds += sec
        elif _is_segment(lines[i]):
            count += 1
    if count == 0 or count > LEAD_AD_MAX_SEGMENTS:
        return content
    if seconds <= 0 or seconds > LEAD_AD_MAX_SECONDS:
        return content

    kept = []
    for i, l in enumerate(lines):
        if i < first_disc or i >= next_disc:
            kept.append(l)
        elif _is_key_or_map(l):
            kept.append(l)
    out = []
    seen_segment = False
    for l in kept:
        if not seen_segment and _is_disc(l):
            continue
        if _is_segment(l):
            seen_segment = True
        out.append(l)
    return "\n".join(out)


def _strip_leading_disc(content: str) -> str:
    """清除首个分片之前的 DISCONTINUITY（前面没有内容，标记无语义）。"""
    lines = content.split("\n")
    first_seg = next((i for i, l in enumerate(lines) if _is_segment(l)), -1)
    if first_seg <= 0:
        return content
    kept = [l for i, l in enumerate(lines)
            if not (i < first_seg and _is_disc(l))]
    return content if len(kept) == len(lines) else "\n".join(kept)


def strip_ad_groups(content: str) -> str:
    """广告过滤总入口。"""
    if not content:
        return ""
    text = _strip_marked_ad_groups(content)
    text = _strip_interstitial_ad_groups(text)
    text = _strip_lead_ad_group(text)
    text = _strip_leading_disc(text)
    return text


def count_segments(content: str) -> int:
    return sum(1 for l in (content or "").split("\n") if _is_segment(l))
