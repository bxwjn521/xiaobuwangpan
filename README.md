# 小布网盘（xiaobu-wangpan）

飞牛 NAS 上的多网盘聚合管理工具：浏览、搜索、上传、下载、转存、分享、回收站与后台任务。

- 后端：FastAPI（`app/`）
- 前端：原生 HTML/CSS/JS（`static/`，无构建步骤）
- 存储：SQLite（`app.db` / `tasks.db`）
- 下载器：aria2

## 当前状态

- 版本：**v657**（HEAD `e45aee5`，详见 `VERSION.md`）
- 部署目录：`/vol1/@appcenter/xiaobu-wangpan`（`TRIM_APPDEST`）
- 数据目录：`/vol1/@appdata/xiaobu-wangpan`（`TRIM_PKGVAR`）
- 端口：**4567**
- 服务：`systemctl {start|stop|restart|status} xiaobu-wangpan`

## 文档索引

| 文件 | 内容 |
|---|---|
| `AGENTS.md` | 项目铁律、迭代/部署流程、已知坑、待办 |
| `VERSION.md` | 完整版本记录（当前基线） |
| `FPK_REQUIREMENTS.md` | FPK 打包与升级需求、向导定稿 |
| `HANDOVER.md` | 历史交接报告（v203，已归档） |
| `ASSESSMENT.md` | 历史评估报告（2026-11-08，已归档） |

## 开发迭代

1. 只在开发目录改代码：`/vol1/1000/Docker/opencode/disk/网盘`
2. 每次改动提交为 `vN: <改了什么>`，并同步更新 `VERSION.md`
3. 同步部署并重启：

```bash
rsync -a --exclude='.git' --exclude='data' --exclude='__pycache__' --exclude='*.pyc' \
  /vol1/1000/Docker/opencode/disk/网盘/ /vol1/@appcenter/xiaobu-wangpan/
systemctl restart xiaobu-wangpan
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:4567/
```

4. 改 HTML/CSS/JS 后必须递增 `?v=` 缓存版本号

> 打包 `.fpk` 前必须先征得主人同意，详见 `AGENTS.md`。

最后更新：2026-11-19
