#!/usr/bin/env python
"""影视文件名识别库的命令行测试工具。

用法：
    ./venv/bin/python tools/parse_media_names.py "文件名1.mkv" "文件名2.mp4"
    ./venv/bin/python tools/parse_media_names.py --file names.txt
    printf 'a.mkv\nb.mkv\n' | ./venv/bin/python tools/parse_media_names.py
    ./venv/bin/python tools/parse_media_names.py --json "文件名.mkv"
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.media_parser import parse_media_name  # noqa: E402


def _fmt(info) -> str:
    if info.is_daily:
        tag = info.date or "-"
        kind = "日期正剧" if info.is_daily_episode else "日期非正剧"
        return "%-14s | %-7s | %s" % (tag, kind, info.title or "")
    parts = []
    if info.season is not None:
        parts.append("S%02d" % info.season)
    if info.episode is not None:
        ep = "E%02d" % info.episode
        if info.episode_end is not None:
            ep += "-E%02d" % info.episode_end
        parts.append(ep)
    if info.year:
        parts.append(str(info.year))
    if info.quality:
        parts.append(info.quality)
    tag = " ".join(parts) if parts else ("电影" if info.is_movie else "-")
    return "%-14s | %-4s | %-28s" % (tag, info.confidence, (info.title or "")[:28])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("names", nargs="*", help="文件名")
    ap.add_argument("--file", "-f", help="从文本文件读取，每行一个")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    args = ap.parse_args()

    names = list(args.names)
    if args.file:
        with open(args.file, encoding="utf-8") as f:
            names.extend(x.strip() for x in f if x.strip())
    if not names and not sys.stdin.isatty():
        names.extend(x.strip() for x in sys.stdin if x.strip())
    if not names:
        ap.print_help()
        return 1

    out = []
    for name in names:
        parts = [p for p in name.replace("\\", "/").split("/") if p]
        base = parts[-1] if parts else name
        parents = parts[:-1]
        info = parse_media_name(base, parents=parents)
        if args.json:
            row = info.as_dict()
            row["raw"] = name
            out.append(row)
        else:
            print("%-60s  %s" % (name[:60], _fmt(info)))
    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
