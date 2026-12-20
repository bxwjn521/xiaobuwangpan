#!/bin/bash
# 安装小布网盘的 root 助手（播放进度恢复）。
# 只做两件事：把脚本放到 /usr/local/sbin，写 sudoers 白名单。
# 幂等，可重复执行；安装/升级应用与每次部署都会调用。
# 旧的授权目录 ACL 助手已移除（改走飞牛官方授权 API），升级时一并清理。

set -eu

[ "$(id -u)" = "0" ] || {
    echo "需要 root 执行" >&2
    exit 1
}

HERE="$(cd "$(dirname "$0")" && pwd)"
SRC="${HERE}/xiaobu-progress"
SUDOERS_SRC="${HERE}/xiaobu-wangpan-progress.sudoers"
DEST="/usr/local/sbin/xiaobu-progress"
OLD_ACL="/usr/local/sbin/xiaobu-acl-sync"
SUDOERS="/etc/sudoers.d/xiaobu-wangpan-progress"

[ -f "${SRC}" ] || { echo "缺少 ${SRC}" >&2; exit 1; }
[ -f "${SUDOERS_SRC}" ] || { echo "缺少 ${SUDOERS_SRC}" >&2; exit 1; }

install -o root -g root -m 755 "${SRC}" "${DEST}"
rm -f "${OLD_ACL}"
install -o root -g root -m 440 "${SUDOERS_SRC}" "${SUDOERS}"

if command -v visudo >/dev/null 2>&1; then
    visudo -cf "${SUDOERS}" >/dev/null
fi

echo "installed: ${DEST}, ${SUDOERS}"
