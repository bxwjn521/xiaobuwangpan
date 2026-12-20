# 小布网盘在线升级协议

与项目1/2（xiaobuIPTV-NET）使用同一套升级协议与 Ed25519 签名密钥。

## 固定地址

- 清单：`https://github.com/bxwjn521/xiaobuwangpan/releases/latest/download/latest.json`
- 签名：`https://github.com/bxwjn521/xiaobuwangpan/releases/latest/download/latest.json.sig`

## 校验顺序

1. 下载 `latest.json` 与 `latest.json.sig`
2. 使用内置 Ed25519 公钥验证签名，验签失败直接放弃
3. 读取 `projects.wangpan`
4. 对比本地 `VERSION`（旧安装没有该文件时读取应用中心 manifest 的 version）
5. 按 `uname -m` 选择 `core.x86_64` 或 `core.aarch64`
6. 下载更新包，校验文件大小与 SHA256
7. 安全解压（路径白名单：仅允许 `app/`、`static/`、`VERSION`）
8. 独立 runner 进程：停止服务 -> 备份旧文件 -> 原子替换 -> 启动服务 -> 健康检查（`/api/health`）
9. 成功：删除旧文件备份和临时文件；失败：自动回滚旧版本

## 适用范围

- 只更新程序文件（`app/`、`static/`、`VERSION`），数据目录（`$TRIM_PKGVAR`）完全不动
- 自带运行时 `bin/`（Python、aria2、ffmpeg）和 `venv/` 不在在线更新范围内；如新版本需要更换运行时，在清单中置 `full_required: true` 或 `min_version`，引导用户从飞牛应用中心 / GitHub Releases 用完整 FPK 升级
- 更新器只由当前应用进程启动，且执行前检查应用目录与 `cmd/main` 是否存在，不重装已卸载应用
