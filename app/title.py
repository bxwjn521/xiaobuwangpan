"""应用显示名称：安装向导写入 app_title.json，首页标题与桌面快捷方式共用。"""
import json
import os
from pathlib import Path

from .paths import DATA_DIR

DEFAULT_TITLE = "小布网盘"
TITLE_FILE = DATA_DIR / "app_title.json"


def get_title() -> str:
    """读取自定义名称；文件不存在、损坏或为空时回退默认值。"""
    try:
        if TITLE_FILE.exists():
            d = json.loads(TITLE_FILE.read_text("utf-8"))
            if isinstance(d, dict):
                t = str(d.get("title") or "").strip()
                if t:
                    return t[:40]
    except Exception:
        pass
    env = (os.environ.get("PAN_APP_TITLE") or "").strip()
    return env[:40] or DEFAULT_TITLE
