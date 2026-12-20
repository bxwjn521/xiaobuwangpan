# 小布网盘（xiaobu-wangpan）半成品评估报告

> ⚠️ **历史评估（已归档，结论不再适用）**
>
> 本报告评估的是 2026-11-08 的 `wangpan-src-20261108-2125.tar.gz`（HEAD `ed3cc3c`）。报告中的阻断问题均已修复，当前代码已到 v657，请勿按本文判断现状。
> 仅作为项目初期的历史记录保留。

> 评估时间：2026-11-08
> 评估对象：`wangpan-src-20261108-2125.tar.gz`（交接文档标注 HEAD `ed3cc3c`，390 commits）
> 评估方式：源码静态检查 + 在独立数据目录中真实启动 + 构造用例复现
> 评估环境：Alpine 3.24 / Python 3.14.10 / FastAPI 0.162.0 / pydantic 2.14.2 / aria2 1.37.0
> 数据：按你的说明，`tasks.db.snapshot` 全部视为测试数据，不纳入修复范围

---

## 一、结论（先看这里）

**当前代码不能直接当成品使用。** 下载主链路、NAS 浏览、文件管理、任务面板的骨架是完整的，也能正常启动；但有 6 个阻断级问题，其中 3 个会造成“功能完全不可用”或“误删/中断正在下载的文件”。

最关键的几条：

1. **上传功能 100% 不可用**：哈希阶段引用未定义变量 `SELF_WINDOW_SEC`，任何上传都会在算哈希时失败（`tasks.py:984`）。已实测。
2. **“清空已完成/失败”会误删正在下载的文件**：清空时会把所有 `running` 任务也纳入清理并删除落盘文件、重启 aria2。已实测：清空“已完成”后，一个正在下载的 1KB 文件被删掉了。
3. **暂停/全部暂停无效**：监控循环每 0.5 秒会把所有 `paused` 且仍在 aria2 waiting 里的任务自动 `unpause`。已实测：手动暂停后 DB 从 paused 变回 running。
4. **夸克分享转存 100% 不可用**：`QuarkAdapter.parse_share_url` 少了 `@staticmethod`，调用必抛 `TypeError`。已实测。
5. **`/dl/{drive}/{file_id}` 直链下载必 500**：`DIRECT_LIMIT` 未定义（`dl.py:44`）。已实测。
6. **`stop_all` 语义错误**：把任务标成 `failed`、漏掉 `queueing`、用 `forceRemove`（交接文档已记录，本次复核属实）。

建议路线：**先做 P0 修复（约 1 天）→ 再补上传/分享/暂停等 P1（1.5~2 天）→ 最后做打包、部署与测试（1.5~2 天）**，总计约 4~5.5 个工作日。

---

## 二、验证方式与运行基线

### 2.1 实际启动结果

使用独立目录 `PAN_DATA_DIR=/tmp/...`、`PAN_NAS_ROOT=/tmp/...` 启动：

```
python -m uvicorn app.main:app --host 127.0.0.1 --port 4567
```

启动成功，日志：

```
[jobs] scheduler started
[upload] scheduler started
[startup] task queue ready
Application startup complete.
```

aria2c 由程序自动拉起，RPC `aria2.getVersion` 正常返回。

### 2.2 已验证可用的接口

| 接口 | 结果 |
|---|---|
| `GET /api/health` | `{"ok":true,...}` |
| `GET /api/drive/drives` | 返回 quark / pan123 及 capabilities |
| `GET /api/home/summary` | 正常返回卡片与 FAB |
| `GET /api/task/progress?kind=download&group=running` | 正常返回空列表与 settings |
| `GET /api/task/root` | 正常 |
| `GET /api/nas/roots` | 正常 |
| `GET /api/job/list` | 正常 |
| `GET /api/upload/batch/latest` | 正常 |

### 2.3 静态检查

- `python -m compileall app`：通过
- `pyflakes app`：2 个未定义名
  - `app/tasks.py:984: undefined name 'SELF_WINDOW_SEC'`
  - `app/routes/dl.py:44: undefined name 'DIRECT_LIMIT'`
- 前端 `node --check static/js/*.js`：全部通过
- 前端调用的 API 与后端路由逐条核对：**接口面基本齐全，没有发现“前端调用不存在的路由”**

### 2.4 未能验证的部分

没有真实网盘 Cookie/账号，因此**没有对夸克/123 真实 API 做端到端测试**。涉及真实网盘行为的部分（下载直链、分享解析、上传）只做了代码级/构造级验证，结论基于代码路径和可复现的异常。

---

## 三、P0：阻断级问题（必须先修）

### P0-1 上传哈希阶段必崩：`SELF_WINDOW_SEC` 未定义

- 位置：`app/tasks.py:984`
- 触发：任何上传都会先算哈希，`_run_hash()` 每读一块就调用 `_pool.note_self()`，而 `note_self()` 使用 `SELF_WINDOW_SEC`，该常量从未定义。
- 实测：

```
[hash] 1 失败: name 'SELF_WINDOW_SEC' is not defined
hash_status = failed
```

- 影响：**夸克、123 的上传功能全部不可用**。
- 建议：补常量（例如 `SELF_WINDOW_SEC = 10`），或把 `self_rate()` 的窗口改为参数。

### P0-2 清空“已完成/失败”会删除进行中任务的文件并重启 aria2

- 位置：`app/routes/task.py:308-453`
- 原因：`live` 收集的是**所有** `running` 任务（不按 `status` 过滤），清空 `done`/`failed` 时仍会把它们纳入后台清理：`pause → remove → cleanup_task_files(remove_partial=True)`，并且无条件 `aria2.restart(wipe_session=True)`。
- 实测（清空“已完成”，同时有一个 running 任务、磁盘上有 `running.bin`）：

```
[clear] aria2 已重启（session 已清空）
[clear] kind=download status=done removed=1
[clear] 后台清理完成 live=1 to_clean=0
running.bin exists after clearing DONE tab? False
running task in db: [(1, 'running')]
```

- 影响：**误删在途下载文件、清空 aria2 队列、浪费已下载进度**。这是最危险的一个 bug。
- 建议：`live` 只收集与本次 `statuses` 匹配的任务；`wipe_session` 仅在 `status=all`（或明确“清空全部并停止”）时执行；普通清空只清记录，不动 aria2。

### P0-3 暂停 / 全部暂停被自动恢复

- 位置：`app/tasks.py:2657-2702`（`_resume_paused_slots`），每 0.5 秒由监控循环调用（`tasks.py:563-566`）
- 原因：暂停任务在 aria2 里会出现在 `tellWaiting` 且 `status=paused`（已实测）。`_resume_paused_slots` 把“DB 里 paused 且 aria2 在 waiting”的任务统统 `unpause`，无法区分“用户手动暂停”和“并发下调临时暂停”。
- 实测：

```
db status before: paused | aria2: paused
[concurrency] 空出 5 个位，恢复 1 个任务
resumed count: 1
db status after: running
```

- 影响：**单任务暂停、全部暂停都形同虚设**；`/api/task/{id}/pause` 本身也只调 aria2，不写 DB（`routes/task.py:208-216`）。
- 建议：给任务加 `pause_reason`（`user` / `concurrency`），只自动恢复 `concurrency`；用户暂停必须持久生效。

### P0-4 夸克分享解析必抛 TypeError

- 位置：`app/adapters/quark.py:605`
- 原因：`def parse_share_url(url)` 没有 `self`，也没有 `@staticmethod`；`resolve_share` 里用 `self.parse_share_url(url)` 调用。
- 实测：

```
ERROR: TypeError QuarkAdapter.parse_share_url() takes 1 positional argument but 2 were given
```

- 影响：**夸克分享链接解析/浏览/转存全部不可用**；“转存下载”入口对夸克完全失效。
- 建议：加 `@staticmethod`（并补单测）。

### P0-5 `/dl/{drive}/{file_id}` 直链下载必 500

- 位置：`app/routes/dl.py:44`
- 原因：`DIRECT_LIMIT` 未定义。
- 实测（mock 适配器返回 1MB）：

```
download_one raised: NameError name 'DIRECT_LIMIT' is not defined
```

- 影响：只要适配器能拿到文件大小，走 `/dl` 就 500（目前前端未直接调用该路由，但它是 API 的一部分）。
- 建议：定义阈值（如 `DIRECT_LIMIT = 100 * 1024 * 1024`），或直接删除这个未使用路由。

### P0-6 `stop_all` 语义错误（交接文档已记录，复核属实）

- 位置：`app/tasks.py:1373-1387`
- 实测（同时造 pending/queueing/running/paused 四条）：

```
{'file-paused': 'failed', 'file-running': 'failed', 'file-queueing': 'queueing', 'file-pending': 'failed'}
```

- 问题：
  1. `running/pending/paused` 被标成 `failed`（语义错误，会进“失败”标签）
  2. `queueing` 完全漏掉
  3. `forceRemove` 可能留下“文件在、控制文件没了”，重下报 `control file does not exist`
- 建议：区分“暂停（pause + paused）”与“停止（remove + stopped）”；覆盖 `queueing`；优先 `pause → 等待 → remove`。

---

## 四、P1：高优先级功能/可靠性问题

### P1-1 上传失败后无法重试哈希

- 位置：`db.py:881-908` 的 `claim_pending_hashes` 只领取 `hash_status IS NULL` 或空；`routes/upload.py:164-167` 的 retry 只把 `status` 改回 `pending`，不清 `hash_status`。
- 结果：`hash_status='failed'` 的任务永远不会再被哈希池领取，**哈希失败即永久卡死**。
- 建议：retry/resume 时把 `hash_status` 重置为 NULL（或让 claim 也接受 `failed`）。

### P1-2 哈希领取与回收存在竞态

- 位置：`db.py:881-908`（claim 时不写 `updated_at`）与 `db.py:942-965`（`reset_stale_hashing` 把 `updated_at IS NULL` 视为 stale），上传循环每 1.5 秒调用一次。
- 实测：

```
claimed ids: [1]
reset immediately: [1]
hash_status now: None
```

- 影响：刚领取的哈希任务会被立刻“回收”，下一轮重复领取，产生重复哈希线程/抖动。
- 建议：claim 时写 `updated_at=now`；或回收条件改为“hashing 且 updated_at 非空且超时”。

### P1-3 上传批次/目录的批量按钮是空操作

- 位置：`routes/task.py:264-279` → `tasks.start_all/pause_all/stop_all`；这些函数只操作 `download_tasks`（`tasks.py:1311/1356/1373`），而上传数据在 `upload_files`。
- 实测：

```
pause_all -> {'ok': True, 'count': 0}
stop_all  -> {'ok': True, 'count': 0}
start_all -> {'ok': True, 'count': 0, 'relinked': 0}
upload statuses after: ['pending', 'pending']
```

- 影响：任务面板在“上传任务”标签下点“全部开始/暂停/停止”没有任何效果。
- 建议：为上传实现独立的批量控制（直接改 `upload_files.status` 并协调运行线程）。

### P1-4 上传目录里混有失败文件时，“失败”标签看不到

- 位置：`tasks.py:1763-1770` 的聚合状态只按 running → pending → done → failed 优先级，`_upload_view` 的过滤只看单一 `status`（`tasks.py:1865-1869`）。
- 实测（`dir/a.bin` 完成、`dir/b.bin` 失败）：

```
done   -> total 1 status ['done'] counts [{'done': 1, 'failed': 1}]
failed -> total 0
```

- 对照：下载视图已经用 `has_failed` 解决了这个问题（`tasks.py:2105-2108`），上传视图没同步。
- 建议：上传视图也提供 `has_done/has_failed/has_live` 并按标签过滤。

### P1-5 顶层空文件夹被静默丢弃

- 位置：`treemap.py:166-176`（顶层空目录故意不记录）+ `tasks.py:1581-1584`（`dense` 为空直接结束，不建父任务）
- 实测：选择一个空的顶层文件夹，`_run_tree_job` 结束后任务表为空。
- 影响：用户选空文件夹“什么都没发生”，与交接文档“空文件夹应显示/建目录”不一致。
- 建议：`_run_tree_job` 对“无 dense 但有源目录节点”的情况补建父目录任务。

### P1-6 扫描写入阶段取消会留下孤儿下载任务

- 位置：`tasks.py:1601-1613`
- 原因：取消回滚只删父任务和 `download_files`，不删已经创建的**子文件任务**（`download_tasks`）。
- 实测（第一个子任务创建后取消）：

```
[tree-job] jc 写入阶段被取消，已回滚 1 个父任务
all download_tasks: [(2, 'a.bin', 'pending', 0)]
download_files: no parent 1
```

- 影响：用户取消后，孤儿任务仍会被调度器下载。
- 建议：回滚时一并删除本轮创建的 `task_id`（可按父任务明细里的 `task_id` 反查）。

### P1-7 123 网盘上传会丢失目录结构

- 位置：`routes/upload.py:118-127` 依赖 `adapter.exists()`；`Pan123Adapter` 没有实现 `exists`（基类抛 `NotImplementedError`），异常被 `except Exception: fid = cur_fid` 吞掉。
- 结果：123 上传时所有子目录都映射到父目录，文件被平铺上传，且不会调用已实现的 `mkdir`。
- 建议：`Pan123Adapter.exists()` 用 `list_dir(parent)` 按名称查；或让 upload 路由在 `exists` 不支持时直接 `mkdir` 并容忍“已存在”。

### P1-8 上传暂停/删除不会停止已开始的传输

- 位置：`tasks.py:1266-1295`
- 原因：`_run_upload` 直接调用 `adapter.upload()`，没有取消令牌；pause/delete 只改 DB 状态，HTTP PUT 仍会传完，完成后因状态被改而丢弃结果。
- 影响：暂停不省带宽；删除后远端可能已经出现文件，但本地记录已没。
- 建议：给上传加 `threading.Event` 取消令牌，在分片循环里检查；暂停/删除时置位。

### P1-9 上传限速无效

- 位置：`tasks.py:209-220` 的 `aria2.set_limits` 只影响 aria2；上传走适配器自己的 httpx，完全不限速。
- 影响：任务面板的“上传限速”是假的。
- 建议：在 `_run_upload`/适配器分片 PUT 处加共享令牌桶。

### P1-10 上传并发设置启动后不生效（且信号量不可变）

- 位置：`tasks.py:2705-2722` 的 `_load_settings` 有 `global ...`，但漏了 `UPLOAD_CONCURRENT`；实测设置 7 后仍是 3。
- 另外 `_upload_semaphore()`（`tasks.py:721-725`）第一次创建后大小固定，之后改设置也不会变。
- 建议：补 global；改为可动态调整的并发控制（或重建信号量）。

### P1-11 任务列表超过 5000 条后新任务消失

- 位置：`tasks.py:1979-1981`
- 原因：`SELECT ... ORDER BY id ASC LIMIT 5000`，在 Python 里再过滤/分页。
- 实测：插入 5001 条任务后，视图 total=5000，id=5001 不可见。
- 影响：长期使用/大批量下载后，新任务不会出现在列表；若前 5000 条都是子任务，父任务也可能被挤出。
- 建议：改用 SQL 分页（`list_tasks_paged` 已有，但目前只用于 `progress_snapshot`），并把“子任务排除”下推到 SQL（`NOT IN` / `NOT EXISTS`）。

### P1-12 `start_all` 只处理前 300 条 running/paused

- 位置：`tasks.py:1321` `db.list_tasks(status=st, limit=300)`
- 影响：超过 300 条的 running/paused 旧任务不会被清 gid/重置，可能残留假 running。
- 建议：改成按需分页/批量 SQL。

### P1-13 定时任务的“网盘目录下载”类型前端不可用

- 位置：`static/js/features.js:357-403, 418-441`
- 现象：类型有 `folder`，但表单没有目录选择器，payload 里也没有 `folder_id`，运行时会退化为根目录 `0`；默认下载目录还硬编码 `/vol2/1000/网盘下载`。
- 建议：补网盘目录选择（复用 `pickTargetDir` 或 drive list），目标目录从 `/api/task/root` 读取。

---

## 五、P2：中低优先级 / 代码质量

| 项 | 位置 | 说明 |
|---|---|---|
| 启动时自动跑 `migrate_empty_dir_tasks` | `tasks.py:85` | 交接文档记录过它误迁移“有兽焉/遮天”并删数据；现在仍每次启动自动执行，且父任务判定只看 `target_dir`。建议加开关并默认关闭。 |
| `download_root` 可被设成任意路径 | `routes/task.py:190-197` → `tasks.set_download_root` | 没有 `path_allowed` 校验，越界可写。建议限制在 `allowed_roots` 内。 |
| 上传/下载速度 0 显示 | `_upload_view` 不计算速度 | 上传任务永远 speed=0。 |
| `pause_all` 数量重复计数 | `tasks.py:1368` | `batch_update` 已包含 running，又 `n += len(running)`。 |
| `download_view` 的 queueing 目录显示为 pending | `tasks.py:2075-2089` | `tst` 有 queueing 但状态优先级未处理。 |
| `next_pending` 只取 5000 条 pending | `db.py:368` | 超大批量时排序不完整。 |
| `POOL_SPEED_FILE` / `POOL_ID_FILE` 是相对路径 | `tasks.py:24-25` | 相对于进程 CWD，不是 `PAN_DATA_DIR`；换工作目录会丢缓存。 |
| 多次读 `list_active` 带 files | `tasks.py:1956, 2670` 等 | 交接文档记录过 tellActive 带 files 可达 8.6s；周期对账每 10s 一次（`tasks.py:570-575`），有卡顿风险。 |
| `reconcile_disk` 启动全表扫描 | `tasks.py:94-144` | 大库启动时较慢（后台线程，不阻塞启动，但占 IO）。 |
| 未使用的代码/变量 | `db.py:802`、`jobs.py:12`、`aria2.py` 的 `list_active_brief` 等 | pyflakes 已列出，清理即可。 |
| `on_event("startup")` 已弃用 | `main.py:16` | 建议改 lifespan（非必须）。 |

---

## 六、功能完成度矩阵

| 模块 | 状态 | 说明 |
|---|---|---|
| 夸克登录（扫码/Cookie） | ✅ 基本完成 | 扫码接口/轮询已实现 |
| 123 登录（账号密码） | ✅ 基本完成 | 无扫码 |
| 文件列表/文件管理器 | ✅ 基本完成 | 双视图、右键、复制/移动/删除/重命名 |
| NAS 浏览/多挂载点/别名 | ✅ 基本完成 | `NAS_ROOTS` 未配置时只显示 `nas_root` |
| 下载任务（文件/文件夹/保留结构） | ✅ 主链路可用 | 顶层空目录有缺口（P1-5） |
| 下载暂停/恢复 | ❌ 不可用 | 自动恢复（P0-3） |
| 下载停止/清空 | ❌ 有数据风险 | stop_all 语义错（P0-6）；clear 误删（P0-2） |
| 任务树/速度/手风琴 | ✅ 基本完成 | 交接文档描述与代码一致 |
| 上传（夸克/123） | ❌ 不可用 | 哈希崩溃（P0-1）；123 结构丢失（P1-7） |
| 上传暂停/重试/批量 | ❌ 不完整 | P1-1/3/8 |
| 分享转存（夸克） | ❌ 不可用 | P0-4 |
| 分享转存（123） | ⚠️ 未实测 | 代码路径存在，缺少真机验证 |
| 定时任务（分享转存） | ✅ 基本完成 | 后端可用；前端无目录选择（P1-13） |
| 定时任务（网盘目录下载） | ❌ 不可用 | 无 `folder_id` 选择 |
| 过滤器/重命名 | ✅ 纯函数可用 | 仅接入定时任务 |
| 上传限速/并发 | ❌ 无效 | P1-9/10 |
| 直链代理 `/dl` | ❌ 500 | P0-5（前端当前未使用） |
| 打包/部署 | ❌ 缺失 | 无 requirements/README/systemd/.gitignore |

---

## 七、部署与打包缺口

1. **没有 `requirements.txt` / `pyproject.toml`**：交接文档让手动 `pip install fastapi uvicorn httpx pydantic`，没有版本锁定。
2. **没有 README / 部署脚本 / systemd unit**：交接文档本身承担了这些内容，但不在仓库里。
3. **硬编码路径**：
   - `app/aria2.py:86,312` 固定 `/vol1/1000/Docker/xiaobu-wangpan/data/aria2`
   - `app/routes/home.py:9` 固定 `block_order.json` 路径
   - `app/config.py:8,19` 默认 `/vol1/...`、`/vol2/1000`
   - `static/js/features.js:358`、`static/js/home.js:1910` 固定 `/vol2/1000`
   - `tasks.__init__` 的池缓存文件是 CWD 相对路径
   结论：换机器/换目录部署时，`aria2` 会话和卡片顺序会写到旧路径，前端默认目录也可能不存在。
4. **Python 版本**：文档写 3.11，实测 3.14 可运行；建议在 requirements 里声明 `>=3.11`。
5. **无 `.gitignore`**：交付包里没有，容易把 `data/`、`venv/`、`__pycache__` 提交进去。
6. **`VERSION.md` 与实际提交不一致**：文档写 `v133 / 793fb2b`，交接写 HEAD `ed3cc3c`、390 commits。
7. **无测试**：`filters.py` 注释说“便于单测”，但仓库没有任何测试。

---

## 八、安全与运维风险

| 风险 | 说明 |
|---|---|
| **无任何鉴权** | Web 服务监听 `0.0.0.0:4567`，任何能访问端口的人都能浏览网盘、下载、删除、修改 Cookie。若按交接文档暴露到公网域名，风险很高。 |
| **下载根目录可任意设置** | `POST /api/task/root` 无白名单校验。 |
| **凭证明文** | `data/config.json` 存 Cookie/账号密码，仅 0600 保护；备份/日志需注意。 |
| **aria2 RPC 密钥默认值** | `PAN_ARIA2_SECRET` 默认 `xiaobu-wangpan`，只监听 127.0.0.1，风险较低但建议随机化。 |
| **清空/删除不可逆** | 清空会删文件（P0-2），NAS 删除进 `.trash` 但有时间戳后缀，恢复需手工。 |
| **自动数据迁移** | 启动即跑 `migrate_empty_dir_tasks`，历史上有误删记录，建议默认关闭。 |

---

## 九、数据与数据库

- 本地 `tasks.db.snapshot`：`download_tasks` 27 done / 161 failed，`download_files` 186，`upload_files` 0；与代码 schema 一致（含 `kind/created_dirs/link_retry/is_dir` 迁移列）。
- 按你的要求，这些测试数据**不恢复、不迁移**。
- `db.init()` 会在新库上自动建表并补列，直接换新库即可。
- 建议上线前清空 `data/` 并用全新 DB，避免旧测试数据的孤儿关系影响判断。
- 已知需要定期清理的孤儿：`download_files WHERE parent_task_id NOT IN (SELECT id FROM download_tasks)`（交接文档已给出）。

---

## 十、建议的完成路线与工作量

> 下面的“天”按单人熟悉代码后的有效开发时间估算，含自测。

### 阶段 0：基线冻结（0.5 天）
- 建干净目录/仓库，补 `.gitignore`、`requirements.txt`（锁版本）、`README.md`
- 把 `VERSION.md` 对齐当前 HEAD，建立“改前提交、版本 +1”的基线
- 用全新 `PAN_DATA_DIR` 验证可启动

### 阶段 1：P0 修复（1 天）
- P0-1 `SELF_WINDOW_SEC`
- P0-2 清空范围与 aria2 重启策略
- P0-3 增加 `pause_reason`，用户暂停不被自动恢复
- P0-4 `parse_share_url` 加 `@staticmethod`
- P0-5 `DIRECT_LIMIT`
- P0-6 `stop_all` 改为 pause/remove + `paused/stopped`，覆盖 `queueing`

**验收**：暂停后 10 秒仍为 paused；清空“已完成”不影响 running 文件；上传一个 2MB 文件能进入“上传中/已完成”；夸克分享能解析出列表。

### 阶段 2：上传与分享补全（1.5~2 天）
- P1-1 哈希失败可重试；P1-2 哈希领取竞态
- P1-3 上传批量控制；P1-4 混合状态过滤
- P1-5 顶层空目录；P1-6 取消回滚
- P1-7 123 `exists()`；P1-8 上传取消令牌；P1-9 上传限速；P1-10 上传并发
- P1-13 定时任务目录选择

**验收**：上传文件夹结构保留；暂停立即停；失败可重试；“失败”标签能看到目录内失败项；定时任务可选择网盘目录。

### 阶段 3：扩张性与可靠性（0.5~1 天）
- P1-11 任务列表 SQL 分页，去掉 5000 截断
- P1-12 `start_all` 全量处理
- P2 `migrate_empty_dir_tasks` 加开关并默认关闭
- P2 路径统一到 `PAN_DATA_DIR` / `NAS_ROOTS`，去掉前后端硬编码
- 校验 `download_root`

### 阶段 4：测试与交付（1~1.5 天）
- 单元测试：`filters`、`db.next_pending`、`stop_all`、`_resume_paused_slots`、`parse_share_url`
- API 冒烟：用假适配器覆盖 create/tree/pause/clear/upload/job
- 集成测试：本地 HTTP 服务 + aria2 验证暂停/续传/对账
- 部署文档：requirements、systemd、配置模板、健康检查、升级步骤

**总工作量：约 4~5.5 天。**

---

## 十一、建议的“最小可交付”标准

满足以下条件即可认为从“半成品”变成“可日常使用”：

1. 上传：夸克/123 各成功上传一个含子目录的文件夹，目录结构正确，暂停能立即停，失败能重试。
2. 下载：多文件/多目录批量下载，顺序符合列表；暂停 10 秒后仍是 paused；重启服务能续传。
3. 清空：清空“已完成”不影响“进行中”；清空“进行中”会停止并清理半成品。
4. 分享：夸克/123 分享链接能解析、浏览、转存并自动下载。
5. 定时任务：分享转存可按间隔运行；网盘目录下载可选择目录。
6. 部署：新机器按 README 三步启动（装依赖、配环境变量、起 systemd），不依赖 `/vol1`、`/vol2` 固定路径。
7. 回归：`/api/task/progress` 在 5000+ 任务时仍能分页且新任务可见。

---

## 十二、附录：本次复现要点

### A. 启动

```bash
python3 -m venv venv
./venv/bin/pip install -i https://mirrors.aliyun.com/pypi/simple/ \
    fastapi==0.162.0 uvicorn==0.54.0 httpx==0.28.1 pydantic==2.14.2
PAN_DATA_DIR=/tmp/pan_data PAN_NAS_ROOT=/tmp/pan_nas \
    ./venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 4567
```

### B. 静态检查

```bash
./venv/bin/python -m compileall -q app
./venv/bin/pyflakes app
for f in static/js/*.js; do node --check "$f"; done
```

### C. 关键复现

- 上传哈希失败：构造一条 `upload_files` 记录，调用 `tasks._run_hash(row)` → `hash_status=failed, hash_error='NameError: SELF_WINDOW_SEC'`
- 暂停自动恢复：向 aria2 添加慢速 HTTP 任务 → `aria2.pause` → 确认 `tellWaiting` 里 `status=paused` → 调 `tasks._resume_paused_slots(5)` → DB 变 running
- 清空误删：造 running 任务 + 落盘文件 → `routes.task.clear(kind='download', status='done')` → 文件消失、DB 仍 running
- 分享 TypeError：`QuarkAdapter().parse_share_url('https://pan.quark.cn/s/xxx')`
- `/dl` NameError：mock `get_file_size` 返回 1MB 后调 `dl.download_one`
- 列表 5000 截断：插入 5001 条任务 → `tasks._download_view('running')` → total=5000，id 5001 不可见

---

## 十三、给主人的一句话建议

先不要继续加新功能。**优先把 P0 的 6 个问题修掉并加一组最小回归测试**，否则上传、暂停、清空、分享这四块会持续制造“看起来好了、实际又坏”的循环。P0 修完后，这个项目的下载主链路已经可以稳定日常使用，再决定要不要投入上传/定时任务/打包。
