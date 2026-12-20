"""P5 过滤器：后缀 / 日期 / 大小 / 正则匹配

纯函数，无副作用，便于单测。
"""
import fnmatch
import re


def _split_exts(spec: str) -> list:
    """"mkv,mp4,.avi" → ["mkv","mp4","avi"]"""
    out = []
    for x in re.split(r"[,，\s]+", spec or ""):
        x = x.strip().lower().lstrip(".")
        if x:
            out.append(x)
    return out


def match_suffix(name: str, spec: str) -> bool:
    """后缀过滤：留空=全通过；否则只保留列出的后缀"""
    exts = _split_exts(spec)
    if not exts:
        return True
    low = (name or "").lower()
    if "." not in low:
        return False
    ext = low.rsplit(".", 1)[-1]
    return ext in exts


def match_date(mtime_ms: int, after: str = "", before: str = "") -> bool:
    """日期过滤：YYYY-MM-DD，留空=不限。按修改时间"""
    if not mtime_ms:
        return True
    # 各网盘返回单位不一致：夸克/百度/光鸭/115 是秒，123 是毫秒；统一成毫秒
    if 0 < mtime_ms < 100000000000:
        mtime_ms = int(mtime_ms) * 1000
    if after:
        t = _parse_day(after)
        if t and mtime_ms < t * 1000:
            return False
    if before:
        t = _parse_day(before)
        # 只到 before 当天 23:59:59，次日 00:00 不算通过
        if t and mtime_ms >= (t + 86400) * 1000:
            return False
    return True


def _parse_day(s: str):
    m = re.match(r"(\d{4})-(\d{1,2})-(\d{1,2})", (s or "").strip())
    if not m:
        return None
    try:
        import calendar
        from datetime import datetime
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        tzname = "Asia/Shanghai"
        try:
            from . import config
            tzname = str(config.get("timezone") or tzname)
        except Exception:
            pass
        try:
            from zoneinfo import ZoneInfo
            return int(datetime(y, mo, d, tzinfo=ZoneInfo(tzname)).timestamp())
        except Exception:
            # 没有 tzdata 时退回 UTC（至少不会因异常丢过滤）
            return calendar.timegm((y, mo, d, 0, 0, 0, 0, 1, -1))
    except Exception:
        return None


def match_size(size: int, min_mb: float = 0, max_mb: float = 0) -> bool:
    """大小过滤，MB，0=不限"""
    mb = (size or 0) / 1024 / 1024
    if min_mb and mb < min_mb:
        return False
    if max_mb and mb > max_mb:
        return False
    return True


def match_pattern(name: str, pattern: str) -> bool:
    """文件名匹配：支持通配符 (*.mkv) 或正则（含 ^ $ 视为正则）"""
    p = (pattern or "").strip()
    if not p:
        return True
    if "^" in p or "$" in p or "\\" in p:
        try:
            return re.search(p, name or "") is not None
        except re.error:
            return True
    return fnmatch.fnmatch(name or "", p)


def keep(item: dict, f: dict) -> bool:
    """综合判定：item 为网盘条目，f 为过滤配置"""
    if not f:
        return True
    name = item.get("name") or ""
    if item.get("is_dir"):
        return True                      # 目录始终保留，否则无法递归
    if not match_suffix(name, f.get("suffixes") or ""):
        return False
    if not match_date(item.get("mtime") or 0,
                      f.get("date_after") or "", f.get("date_before") or ""):
        return False
    if not match_size(item.get("size") or 0,
                      float(f.get("min_mb") or 0), float(f.get("max_mb") or 0)):
        return False
    if not match_pattern(name, f.get("pattern") or ""):
        return False
    return True


# ---------- 重命名 ----------
def apply_rename(name: str, rule: str, repl: str, use_regex: bool = True) -> str:
    """按规则重命名

    保留原始扩展名（若规则没动它）。
    """
    if not rule:
        return name
    base, dot, ext = (name or "").rpartition(".")
    if not dot:
        base, ext = name or "", ""
    try:
        if use_regex:
            py_repl = re.sub(r"\$(\d+)", r"\\g<\1>", repl)
            new_base = re.sub(rule, py_repl, base, count=1)
        else:
            new_base = base.replace(rule, repl)
    except re.error:
        return name
    new_base = new_base.strip()
    if not new_base:
        return name
    m = re.search(r"(?i)(S\d+E)(\d+)", new_base)
    if m:
        num = str(int(m.group(2))).zfill(2)
        new_base = (new_base[:m.start()] + m.group(1)
                    + num + new_base[m.end():])
    return new_base + ("." + ext if ext else "")
