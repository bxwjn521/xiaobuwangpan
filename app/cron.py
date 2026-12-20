"""极简 5 段 crontab 解析：分钟 小时 日 月 周

支持 * / n / a-b / a,b,c / */n / a-b/n。
周：0=周日，6=周六，7 也按周日处理。
"""
from __future__ import annotations

import time
from datetime import datetime, timedelta

ALIASES = {
    "@yearly": "0 0 1 1 *",
    "@annually": "0 0 1 1 *",
    "@monthly": "0 0 1 * *",
    "@weekly": "0 0 * * 0",
    "@daily": "0 0 * * *",
    "@midnight": "0 0 * * *",
    "@hourly": "0 * * * *",
}

_MONTH_NAMES = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}
_DOW_NAMES = {
    "sun": 0, "mon": 1, "tue": 2, "wed": 3, "thu": 4, "fri": 5, "sat": 6,
}


def _norm_token(tok: str, names=None) -> int:
    tok = tok.strip().lower()
    if names and tok in names:
        return int(names[tok])
    return int(tok)


def _parse_field(spec: str, lo: int, hi: int, names=None) -> set[int]:
    spec = (spec or "").strip().lower()
    if not spec:
        raise ValueError("空的 cron 字段")
    out: set[int] = set()
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        step = 1
        if "/" in part:
            part, step_s = part.split("/", 1)
            step = int(step_s)
            if step <= 0:
                raise ValueError(f"无效步长：{step_s}")
        if part == "*":
            start, end = lo, hi
        elif "-" in part:
            a, b = part.split("-", 1)
            start = _norm_token(a, names)
            end = _norm_token(b, names)
        else:
            start = end = _norm_token(part, names)
        if start > end:
            start, end = end, start
        if start < lo or end > hi:
            raise ValueError(f"超出范围：{part}（{lo}-{hi}）")
        out.update(range(start, end + 1, step))
    if not out:
        raise ValueError("cron 字段为空")
    return out


class CronExpr:
    __slots__ = ("expr", "minutes", "hours", "days", "months", "weekdays",
                 "day_any", "weekday_any")

    def __init__(self, expr: str):
        raw = (expr or "").strip()
        if raw.lower() in ALIASES:
            raw = ALIASES[raw.lower()]
        parts = raw.split()
        if len(parts) != 5:
            raise ValueError("crontab 必须是 5 段：分 时 日 月 周")
        self.expr = raw
        self.minutes = _parse_field(parts[0], 0, 59)
        self.hours = _parse_field(parts[1], 0, 23)
        self.days = _parse_field(parts[2], 1, 31)
        self.months = _parse_field(parts[3], 1, 12, _MONTH_NAMES)
        self.weekdays = _parse_field(parts[4], 0, 7, _DOW_NAMES)
        self.day_any = parts[2].strip() in ("*", "?")
        self.weekday_any = parts[4].strip() in ("*", "?")
        if 7 in self.weekdays:
            self.weekdays.discard(7)
            self.weekdays.add(0)

    def match(self, dt: datetime) -> bool:
        if dt.minute not in self.minutes:
            return False
        if dt.hour not in self.hours:
            return False
        if dt.month not in self.months:
            return False
        day_ok = dt.day in self.days
        wd_ok = (dt.weekday() + 1) % 7 in self.weekdays
        if self.day_any or self.weekday_any:
            # 一个字段为 * 时，AND 等价于只校验另一个字段
            if not (day_ok and wd_ok):
                return False
        else:
            # 标准 crontab：日与周同时限定时满足任意一个即可（OR）
            if not (day_ok or wd_ok):
                return False
        return True

    def next_after(self, after_ts: float | None = None, tz=None) -> float | None:
        base = (datetime.fromtimestamp(after_ts, tz) if after_ts and tz
                else datetime.now(tz) if tz
                else datetime.fromtimestamp(after_ts or time.time()))
        cur = base.replace(second=0, microsecond=0) + timedelta(minutes=1)
        limit = cur + timedelta(days=366)
        while cur < limit:
            if self.match(cur):
                return cur.timestamp()
            cur += timedelta(minutes=1)
        return None


def parse(expr: str) -> CronExpr:
    return CronExpr(expr)


def validate(expr: str) -> str:
    return CronExpr(expr).expr


def match(expr: str, dt: datetime | None = None) -> bool:
    return CronExpr(expr).match(dt or datetime.now())


def next_run(expr: str, after_ts: float | None = None, tz=None) -> float | None:
    return CronExpr(expr).next_after(after_ts, tz)
