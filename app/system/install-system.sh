#!/bin/bash
# 安装小布网盘的 root 助手（播放进度恢复 + 授权目录 Trim-ACL 修复）。
# 只做两件事：把脚本放到 /usr/local/sbin，写 sudoers 白名单。
# 幂等，可重复执行；安装/升级应用与每次部署都会调用。

set -eu

[ "$(id -u)" = "0" ] || {
    echo "需要 root 执行" >&2
    exit 1
}

HERE="$(cd "$(dirname "$0")" && pwd)"
SRC="${HERE}/xiaobu-progress"
ACL_SRC="${HERE}/xiaobu-acl-sync"
SUDOERS_SRC="${HERE}/xiaobu-wangpan-progress.sudoers"
DEST="/usr/local/sbin/xiaobu-progress"
ACL_DEST="/usr/local/sbin/xiaobu-acl-sync"
SUDOERS="/etc/sudoers.d/xiaobu-wangpan-progress"

[ -f "${SRC}" ] || { echo "缺少 ${SRC}" >&2; exit 1; }
[ -f "${ACL_SRC}" ] || { echo "缺少 ${ACL_SRC}" >&2; exit 1; }
[ -f "${SUDOERS_SRC}" ] || { echo "缺少 ${SUDOERS_SRC}" >&2; exit 1; }

install -o root -g root -m 755 "${SRC}" "${DEST}"
install -o root -g root -m 755 "${ACL_SRC}" "${ACL_DEST}"
install -o root -g root -m 440 "${SUDOERS_SRC}" "${SUDOERS}"

if command -v visudo >/dev/null 2>&1; then
    visudo -cf "${SUDOERS}" >/dev/null
fi

echo "installed: ${DEST}, ${ACL_DEST}, ${SUDOERS}"
