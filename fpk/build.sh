#!/bin/bash
set -euo pipefail

cd "$(dirname "$0")"
FPK_DIR="$(pwd)"
SRC="$(cd .. && pwd)"

# 自带运行时检查（不依赖系统 Python / aria2 / ffmpeg）
for f in "${SRC}/bin/python-runtime/bin/python3" "${SRC}/bin/aria2/aria2c" "${SRC}/bin/ffmpeg"; do
    if [ ! -x "$f" ]; then
        echo "缺少自带二进制：$f" >&2
        exit 1
    fi
done

rm -rf app/app app/static app/venv app/bin
mkdir -p app app/ui/images

rsync -a --exclude='__pycache__' --exclude='*.pyc' "${SRC}/app/" app/app/
rsync -a "${SRC}/static/" app/static/
# fnOS 解压 app.tgz 时逐条目设 ACL，软链会导致失败：用 -L 把软链实体化
rsync -aL --exclude='lib64' --exclude='__pycache__' --exclude='*.pyc' "${SRC}/venv/" app/venv/
rm -rf app/venv/bin
rsync -aL "${SRC}/bin/" app/bin/
cp "${SRC}/AGENTS.md" "${SRC}/VERSION.md" app/ 2>/dev/null || true
cp "${SRC}/VERSION" app/VERSION
# 兜底：清掉任何残留软链，并规范权限（目录 755，可执行 755，其余 644）
find app -type l -delete 2>/dev/null || true
find app -type d -exec chmod 755 {} + 2>/dev/null || true
find app -type f -perm -u+x -exec chmod 755 {} + 2>/dev/null || true
find app -type f ! -perm -u+x -exec chmod 644 {} + 2>/dev/null || true
# setuptools 自带的模板文件名含空格，部分安装器解压会失败；运行时不需要
find app -type f -name '* *' -delete 2>/dev/null || true

python3 - <<'PY'
from PIL import Image

src = "../static/img/logo-512.png"
im = Image.open(src).convert("RGBA")

def save(size, path):
    im.resize((size, size), Image.LANCZOS).save(path)

save(64, "ICON.PNG")
save(256, "ICON_256.PNG")
save(64, "app/ui/images/icon_64.png")
save(256, "app/ui/images/icon_256.png")
print("icons generated")
PY

chmod 755 cmd/* 2>/dev/null || true
find app/venv/bin -maxdepth 1 -type f -exec chmod 755 {} + 2>/dev/null || true
chmod 755 app/bin/ffmpeg 2>/dev/null || true

fnpack build -d "${FPK_DIR}"

ls -lh ./*.fpk
