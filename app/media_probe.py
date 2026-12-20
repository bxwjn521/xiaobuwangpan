"""视频技术信息探测：生成 NFO 的 fileinfo/streamdetails。"""
from __future__ import annotations

import json
import os
import shutil
import subprocess


def _ffprobe_bin() -> str:
    cands = []
    env = os.environ.get("WANGPAN_FFPROBE")
    if env:
        cands.append(env)
    appdest = os.environ.get("TRIM_APPDEST")
    if appdest:
        cands.append(os.path.join(appdest, "bin", "ffprobe"))
        cands.append(os.path.join(appdest, "bin", "ffmpeg"))
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    cands.append(os.path.join(root, "bin", "ffprobe"))
    for c in cands:
        if c and os.path.isfile(c) and os.access(c, os.X_OK):
            return c
    return shutil.which("ffprobe") or ""


def _float(v, default=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _int(v, default=0):
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return default


def _resolution(width: int, height: int) -> str:
    h = max(width, height)
    if h >= 2160:
        return "4K"
    if h >= 1080:
        return "1080p"
    if h >= 720:
        return "720p"
    if h >= 576:
        return "576p"
    return "SD"


def _hdr_type(stream: dict) -> str:
    # Dolby Vision
    for sd in stream.get("side_data_list") or []:
        if "dolby" in str(sd.get("side_data_type") or "").lower():
            return "dv"
    transfer = str(stream.get("color_transfer") or "").lower()
    if transfer in ("smpte2084", "smpte-st-2084"):
        return "hdr"
    if transfer == "arib-std-b67":
        return "hlg"
    return ""


def _aspect(stream: dict) -> str:
    dar = str(stream.get("display_aspect_ratio") or "")
    if ":" in dar:
        a, b = dar.split(":", 1)
        try:
            return "%.2f" % (float(a) / float(b))
        except (ValueError, ZeroDivisionError):
            pass
    w = _int(stream.get("width"))
    h = _int(stream.get("height"))
    if w and h:
        return "%.2f" % (w / h)
    return ""


def probe(path: str) -> dict | None:
    """返回 ffprobe JSON；失败返回 None。"""
    exe = _ffprobe_bin()
    if not exe or not os.path.isfile(path):
        return None
    try:
        out = subprocess.run(
            [exe, "-v", "error", "-show_streams", "-show_format",
             "-of", "json", path],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=30, check=False)
        if out.returncode != 0 or not out.stdout:
            return None
        return json.loads(out.stdout.decode("utf-8", "replace"))
    except Exception:
        return None


def nfo_fileinfo(path: str) -> str:
    """生成 NFO 的 <fileinfo><streamdetails> 片段；失败返回空串。"""
    data = probe(path)
    if not data:
        return ""
    streams = data.get("streams") or []
    videos = [s for s in streams if s.get("codec_type") == "video"
              and s.get("disposition", {}).get("attached_pic") != 1]
    audios = [s for s in streams if s.get("codec_type") == "audio"]
    if not videos:
        return ""
    v = videos[0]
    width = _int(v.get("width"))
    height = _int(v.get("height"))
    duration = _float((data.get("format") or {}).get("duration"))
    if duration <= 0:
        duration = _float(v.get("duration"))
    parts = ["  <fileinfo>\n    <streamdetails>\n      <video>\n"]
    parts.append("        <codec>%s</codec>\n" % (v.get("codec_name") or ""))
    aspect = _aspect(v)
    if aspect:
        parts.append("        <aspect>%s</aspect>\n" % aspect)
    if width:
        parts.append("        <width>%d</width>\n" % width)
    if height:
        parts.append("        <height>%d</height>\n" % height)
    if width and height:
        parts.append("        <resolution>%s</resolution>\n" % _resolution(width, height))
    hdr = _hdr_type(v)
    if hdr:
        parts.append("        <hdrtype>%s</hdrtype>\n" % hdr)
    if duration > 0:
        parts.append("        <durationinseconds>%d</durationinseconds>\n" % int(duration))
    parts.append("      </video>\n")
    for a in audios:
        parts.append("      <audio>\n")
        parts.append("        <codec>%s</codec>\n" % (a.get("codec_name") or ""))
        lang = (a.get("tags") or {}).get("language") or ""
        if str(lang).lower() in ("und", "unknown"):
            lang = ""
        parts.append("        <language>%s</language>\n" % lang)
        ch = _int(a.get("channels"))
        if ch:
            parts.append("        <channels>%d</channels>\n" % ch)
        parts.append("      </audio>\n")
    parts.append("    </streamdetails>\n  </fileinfo>\n")
    return "".join(parts)
