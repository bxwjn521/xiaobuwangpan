"""数据目录解析：TRIM_PKGVAR → PAN_DATA_DIR → 项目内 data。"""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

DATA_DIR = Path(
    os.environ.get("TRIM_PKGVAR")
    or os.environ.get("PAN_DATA_DIR")
    or (ROOT / "data")
)
