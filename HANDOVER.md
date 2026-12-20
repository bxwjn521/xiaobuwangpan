# 小布网盘（xiaobu-wangpan）交接报告

> ⚠️ **历史归档（已过期）**
>
> 本报告写于 2026-11-09、版本 v203。其中的目录（`/workspace/disk/网盘`）、端口（3001）、数据目录与功能清单均已过时，仅作历史参考。
> 当前状态请看 `README.md`，迭代规则看 `AGENTS.md`，版本记录看 `VERSION.md`。

> 生成时间：2026-11-09（Asia/Shanghai）
> 当前版本：**v203**
> 当前 HEAD：`a3d6d83`（v203: 修复无任务网盘速度筛选）
> 当前工作目录：`/workspace/disk/网盘`
> 当前运行端口：**3001**
> 数据目录：`/workspace/disk/网盘/data`
> 下载根目录：`/vol2/1000`（当前环境 `PAN_NAS_ROOT=/vol2/1000`）

---

## 一、交接摘要

这是一个把**夸克网盘 / 123 云盘**文件下载到本地 NAS，并支持上传回网盘的应用。
后端 FastAPI，下载器 aria2，SQLite 存任务/进度，前端原生 HTML/CSS/JS，无构建步骤。

当前已经完成：

- 按网盘拆分下载队列与并发限制（v201）
- 每个网盘 1-10 并发，总并行自动求和且只读（v201）
- 并发上下调只对所选网盘生效（v202 进一步收紧）
- 设置区实时速度支持按网盘筛选（v202）
- 无任务网盘（如 123 暂无任务）选择后仍显示 0.0 MB/s，不再被重置为「全部」（v203）
- 文件夹进度账本、增量状态、懒加载目录树、扫描后台运行/取消回滚、完成时间、纯黑弹窗等

最近一次部署已重启，`/api/health` 正常，前端任务面板版本为
`taskpanel.js?v=20261109a2`。

---

## 二、运行环境与启动

### 2.1 当前环境

    ／workspace/disk/网盘
    ├── app/                 FastAPI 后端
    ├── static/              前端静态资源
    ├── data/                SQLite / 配置 / aria2 session
    │   ├── tasks.db
    │   ├── config.json      含网盘凭证，勿外传
    │   └── aria2/
    └── venv/

### 2.2 启动命令

    cd /workspace/disk/网盘
    PAN_DATA_DIR=/workspace/disk/网盘/data \
    PAN_NAS_ROOT=/vol2/1000 \
    setsid nohup ./venv/bin/python -m uvicorn app.main:app \
      --host 0.0.0.0 --port 3001 \
      >/tmp/opencode/wangpan-web.log 2>&1 < /dev/null &

### 2.3 停止/重启

    ps -eo pid,args | grep 'uvicorn app.main:app' | grep -v grep
    kill <pid>
    # 等 3-4 秒仍不退出再 kill -9
    # 然后按上面的启动命令重新启动

### 2.4 日志

    /tmp/opencode/wangpan-web.log

### 2.5 外部依赖

- aria2c JSON-RPC：端口 `6800`
- SQLite：WAL 模式，`busy_timeout=30s`
- NAS 根目录：`PAN_NAS_ROOT`（当前 `/vol2/1000`）
- 前端缓存版本：每次改 JS/CSS/HTML 必须递增 `static/index.html` 里的 `?v=`

> 注意：`AGENTS.md` 里记录的是 fnOS 生产路径
> `/vol1/1000/Docker/xiaobu-wangpan`、端口 4567；当前开发环境是
> `/workspace/disk/网盘`、端口 3001，交接时不要混用。

---

## 三、当前数据快照（动态，仅供参考）

报告生成时读取：

- `download_tasks`: **200** 条
  - `quark`: 200 条
  - `pan123`: 0 条
  - 原始状态：done 38 / pending 157 / running 5
- `download_files`: 203 条
- `folder_stats`: 27 条
- `folder_status`: 31 条
- `upload_batches` / `upload_files`: 0
- `scheduled_jobs` / `job_runs`: 0
- `mount_aliases`: 1
- `tasks.db` 约 848KB

任务面板 `stats` 会把 pending/queueing 等计入进行中，所以和原始 status
计数不同；以任务列表实际显示为准。

当前设置：

```json
{
  "drive_limits": {"quark": 5, "pan123": 5},
  "max_concurrent": 10,
  "download_limit_mb": 0
}
```

当前只有夸克任务，因此按网盘筛选速度时：
- 「全部」= 夸克总速度
- 「夸克」= 夸克总速度
- 「123」= 0

---

## 四、核心技术栈

| 层 | 选型 |
|---|---|
| 后端 | Python 3.11 + FastAPI + uvicorn |
| HTTP | httpx（aria2 RPC 复用长连接） |
| 数据模型 | pydantic 2.x |
| 下载 | aria2c RPC（端口 6800） |
| 数据库 | SQLite WAL |
| 前端 | 原生 HTML/CSS/JS，无框架无构建 |
| 部署 | 当前环境 venv 直接启动 |

代码规模（粗略）：

    app/tasks.py           5011 行  ★ 核心
    app/db.py              1432 行
    app/routes/task.py      547 行
    static/js/taskpanel.js 1899 行
    static/js/home.js      2163 行
    static/css/app.css      756 行
    static/index.html       118 行

---

## 五、代码结构

    app/
    ├── main.py              FastAPI 入口，挂载路由、启动调度
    ├── config.py            配置读写、DATA_DIR/NAS_ROOT
    ├── db.py                SQLite 全部表操作
    ├── tasks.py             ★ 调度/监控/下载/队列/进度/扫描
    ├── aria2.py             aria2 JSON-RPC
    ├── treemap.py           网盘目录递归展开（8 线程 BFS）
    ├── jobs.py              定时任务执行
    ├── filters.py           文件过滤/重命名
    ├── registry.py          adapter 注册
    ├── adapters/
    │   ├── base.py
    │   ├── quark.py         夸克
    │   └── pan123.py        123 云盘
    └── routes/
        ├── task.py          下载任务 API
        ├── nas.py           NAS 浏览/别名
        ├── upload.py        上传任务
        ├── dl.py            直链下载代理
        ├── job.py           定时任务
        ├── fileops.py       网盘文件操作
        ├── drive.py         网盘账号/状态
        ├── home.py          首页汇总
        ├── share.py         分享转存
        └── login.py         扫码登录

    static/
    ├── index.html
    ├── js/taskpanel.js      任务面板（★ 改动最频繁）
    ├── js/home.js           首页/文件管理器/扫描弹窗
    ├── js/ui.js             通用 $ / esc / toast
    ├── js/features.js       选中态/框选
    ├── js/blockdrag.js      首页卡片拖拽
    ├── js/nasmount.js       NAS 挂载选择
    └── css/app.css、home.css

---

## 六、数据库结构（重点）

### download_tasks

一条记录 = 一个文件任务或一个文件夹任务。

关键字段：

- `id`
- `drive`：`quark` / `pan123`
- `file_id`、`file_name`、`file_size`
- `target_dir`
- `status`：pending / running / queueing / paused / retrying / done / failed
- `progress`、`speed`
- `gid`：aria2 gid
- `kind`：download / upload
- `parent_task_id`：所属顶层文件夹任务
- `is_dir`
- `queue_key`、`queue_boost`、`queue_deferred`、`queue_root`
- `pause_reason`：user / concurrency
- `created_at`、`started_at`、`finished_at`、`error`

### download_files

文件夹任务的子文件/空目录明细。

- `task_id` / `parent_task_id`
- `rel_path`
- `status`
- `size`
- `downloaded`
- `is_dir`

### folder_stats

文件夹进度账本，解决删除记录/清空后进度跳变：

- 建任务时总大小 `total_size`
- 已完成但删记录的字节 `done_deleted`
- 从未添加就删掉的大小 `removed`
- 进行中/已完成/失败标签按不同公式计算

### folder_status

文件夹状态/字节增量账本，用于：

- 顶层文件夹行快速显示进度/状态
- `/colors` 批量返回颜色和进度
- 避免每次递归全表统计

### app_settings

键值配置，当前关键项：

- `drive_limits`：`{"quark":5,"pan123":5}`
- `max_concurrent`：各网盘并发之和（镜像值，只读）
- `download_limit_mb`、`upload_limit_mb`
- `upload_concurrent`
- `download_root`

### upload_* / scheduled_jobs / job_runs / mount_aliases

上传批次/明细、定时任务、NAS 挂载别名。

---

## 七、下载队列与并发（当前重点）

### 7.1 设置模型

    drive_limits = {
      "quark": 5,
      "pan123": 5
    }
    MAX_CONCURRENT = sum(drive_limits)  # 当前 10

- 每个网盘并发范围 **1-10**
- 总并行 = 各网盘之和，**自动计算，前端只读，不可手改**
- 默认夸克 5、123 5，总 10
- 设置区展示：

    总并行：10    [夸克 ▾]  [5 ▾]

  - 切换网盘：数量下拉显示该网盘当前并发
  - 修改数量：立即保存，总并行跟随更新
  - 总并行不是下拉框，不能编辑

### 7.2 队列规则

每个网盘内部独立队列，队列排序仍为：

    queue_boost DESC
    queue_deferred ASC
    queue_root ASC
    queue_key ASC
    id ASC

调度器按网盘轮流取任务：

- 夸克满 5 → 不再取夸克
- 123 还有空位 → 取 123
- 一个网盘排队不会阻塞另一个网盘
- 同一个网盘内部仍按上面的队列顺序，不会跨网盘乱序

例如：

    夸克限制 3，123 限制 5，总并行 8
    → 夸克取自己队首 3 条
    → 123 取自己队首 5 条
    → 两边同时下载

### 7.3 并发上下调

v202 已按“只影响所选网盘”收紧：

- **下调**：
  1. 先暂停该网盘超出新限制的任务
  2. 再改 aria2 全局 `max-concurrent-downloads`
  3. 不恢复其他网盘任务
- **上调**：
  1. 先改 aria2 全局上限
  2. 只恢复该网盘因 `concurrency` 暂停的任务
- **不变**：不改其他网盘并发，不暂停/恢复其他网盘

暂停原因区分：

- `user`：用户手动暂停，不会被并发恢复自动拉起
- `concurrency`：并发下调暂停，并发上调后可自动恢复

### 7.4 已知边界

aria2 自身也维护等待队列；应用层已经按网盘独立计数和入队，但极端情况下
aria2 可能自行补位。因此：

- 应用逻辑上只改所选网盘
- 若发现 aria2 全局补位导致其他网盘任务变化，优先检查 aria2 等待队列
- 当前没有为每个网盘单独启 aria2 实例

---

## 八、实时速度显示（v202/v203）

接口 `/api/task/progress` 的 `settings.net` 现在包含：

```json
{
  "download_speed": 47512132,
  "download_speed_by_drive": {
    "quark": 47512132,
    "pan123": 0
  },
  "upload_speed": 0
}
```

前端设置区左侧：

    [全部 ▾] 45.3 MB/s

- 下拉选项：**全部 / 夸克 / 123**
- 默认：**全部**
- 选择网盘后只显示该网盘实时总下载速度；该网盘无活跃任务时显示 0.0 MB/s
- 选择全部显示所有网盘合计
- 有效选项按 `drive_limits` 判断，不按“当前有速度的网盘”判断，避免空网盘被重置
- 上传标签仍显示“实时 上传速度”，未改
- 速度来自 `_aria2_speed_map()` 的平滑表，再由运行中任务路径归集到 `drive`

注意：按网盘速度是通过 `download_tasks` 的 running 行 + 目标路径匹配平滑速度
表得到的；正常单文件/文件夹子任务都有对应 running 行。若出现重复 gid 或
孤儿 aria2 条目，分网盘之和可能暂时小于/偏离全局速度。

---

## 九、任务与进度语义

### 9.1 文件夹进度

- 进行中：
  `(现存已下载 + done_deleted) / (T0 - removed)`
- 已完成：
  `(现存 done 大小 + done_deleted) / (T0 - removed)`
- 失败：
  `失败文件已下载 / 失败文件总大小`
- 文件夹完成时间：
  - 仅当没有 running/pending/paused/queueing/retrying
  - 且至少有一个 done 时显示
  - 取 done 子任务最大 `finished_at`
  - 格式：`2026年11月9日13 : 53`
  - failed 不影响完成时间

### 9.2 删除/清空语义

已完成：

- 默认只删任务记录，保留已下载文件
- 弹窗可勾选“同时删除已下载文件”

失败：

- 删记录 + 半成品 + `.aria2`
- 失败进度按失败文件自身大小计算

进行中：

- 删记录 + 半成品，并停止该任务 aria2
- 文件夹删除按子树逐文件结算，更新上级账本
- 清空会清理 aria2 队列和孤儿明细

### 9.3 重试/重新下载

- 失败重试：删半成品和 `.aria2`，按原队列位置重新入队
- 已完成重新下载：删已下载文件，任务原地重置为 pending，保持队列位置
- 文件夹只重置已完成页可见的 done 文件，失败/暂停不动

---

## 十、扫描/添加任务流程

1. 前端选择网盘目录/文件
2. 后端 `treemap.expand` 8 线程递归展开
3. 写库阶段穿插入队，前台显示扫描进度
4. 支持：
   - **后台运行**：关闭弹窗但任务继续
   - **取消添加**：先暂停，再二级确认，确认后回滚本次已建任务
   - 关闭 X/后台运行不取消任务
   - 刷新后可从 localStorage 恢复进度弹窗
5. 添加完成：
   - 前台：弹“打开任务列表 / 关闭”
   - 后台：只 toast
   - `openTaskPanel(true)` 会重置到下载/进行中/第 1 页并强制刷新

---

## 十一、前端任务面板要点

- 懒加载目录树：`/api/task/{id}/tree`、`/api/task/{id}/children?rels=`
- 顶层分页，默认 50 条/页
- 目录优先排序
- 进度条增量更新，不整表重建
- 颜色批量接口 `/api/task/colors`
- 弹窗规范：
  - 标题 `.modal-head` 纯黑 `#000`
  - 结构 `.modal-mask > .modal > .modal-head/modal-body/modal-foot`
  - 只允许按钮或右上角 X 关闭，点遮罩不关
  - 危险按钮 `.btn.danger`
- 任务面板打开必须强制刷新，避免新任务不出现

---

## 十二、主要 API

仅列交接常用：

- `GET  /api/health`
- `GET  /api/task/progress?kind=download&group=running&page=1&page_size=50`
- `POST /api/task/settings`
  - 下载并发：
    ```json
    {"drive":"quark","drive_limit":5,"download_limit_mb":0}
    ```
  - 上传：
    ```json
    {"upload_concurrent":3,"upload_limit_mb":0}
    ```
- `GET  /api/task/{id}/tree`
- `GET  /api/task/{id}/children?rels=...`
- `GET  /api/task/dir?...`
- `GET  /api/task/colors?...`
- 文件夹暂停/恢复/删除、任务重试/删除、清空
- 扫描 job 暂停/恢复/取消
- `/api/nas/*`、`/api/upload/*`、`/api/home/*`

---

## 十三、版本与最近提交

    a3d6d83 v203: 修复无任务网盘速度筛选
    f91cc44 v202: 实时速度按网盘筛选
    65baf1a v201: 下载并发按网盘拆分
    edf0b96 v200: 主页任务按钮也强制刷新
    cfd4340 v199: 补上打开任务列表的强制刷新调用
    70ec0d8 v198: 打开任务列表刷新新任务并统一弹窗标题颜色
    3ab5a9c v197: 添加完成改为二级确认跳转
    5773836 v196: 恢复目录选择弹窗取消按钮文案
    1d818df v195: 修复二级确认弹窗被进度弹窗遮挡
    240f210 v194: 扫描任务支持后台运行与取消前暂停
    5067f1c v193: 修复扫描弹窗取消回滚与提前关闭
    1f14da8 v192: 修正目录完成时间判断
    d6a30fa v191: 文件夹完成时间条件与格式调整
    267d037 v190: 已完成任务显示完成时间

更早的进度账本、队列、懒加载、性能优化等记录见 `VERSION.md`。

---

## 十四、校验结果

本次 v202/v203 已执行：

- `python -m compileall -q app` 通过
- `node --check static/js/taskpanel.js` 通过
- 临时 DB 验证 `_sum_speed_by_drive()`：
  - quark 两条 1000+2000 → quark 3000
  - pan123 一条 3000 → pan123 3000
- 服务重启后：
  - `/api/health` 正常
  - `/api/task/progress` 返回
    `drive_limits={"quark":5,"pan123":5}`、`max_concurrent=10`
  - `net.download_speed_by_drive` 正常返回
  - 前端缓存为 `taskpanel.js?v=20261109a2`

未做：真实浏览器点击回归、两网盘同时下载的并发压力测试（当前数据只有夸克任务）。

---

## 十五、已知问题与待办

### 15.1 123 网盘扫描限速（v305 已处理核心）

OpenList 4.2.9 的 123 驱动对每个 API 路径使用 `rate.NewLimiter(rate.Every(700*time.Millisecond), 1)`，约 1.43 次/秒。v305 已做：

- `pan123._request` 识别 429/频繁/限流，1/2/4 秒指数退避 + 抖动，尊重 `Retry-After`，最多重试 3 次；
- 123 下载树扫描并发 8 → 4；
- 扫描失败目录持久化到父任务 `scan_failed`，不再静默跳过；
- 任务面板父任务行支持「补扫 N」，只重扫失败目录并追加到原父任务。

可配置的全局 123 限速器暂未做，后续如仍频繁 429 再评估。夸克无此客户端限速。

### 15.2 夸克签到领空间（已完成）

v297/v302 已实现：签到账号独立于主网盘，支持多账号、每账号独立自然日随机签到、立即签到、最近 30 天历史、独立历史弹窗和抓包教程。签到走移动端 `drive-m.quark.cn`，参数为手机 App 抓包的 `kps` / `sign` / `vcode`。

### 15.3 低速任务策略（v303 已重构）

- 只有同网盘存在竞争（至少 2 个活跃任务，或有同网盘普通待下载任务）才判断；
- 每网盘保底 1 个普通任务，降级上限 = 网盘并发数 - 1；
- 每任务最多重签 1 次，同网盘两次重签至少间隔 10 秒；
- 每任务最多降级 2 次，两次降级至少间隔 30 分钟，达到上限后放行；
- 同网盘所有活跃任务都低于 10MB/s 时视为线路瓶颈，不处理；
- 修复 `db.count_deferred` / `db.count_pending_normal` 未定义导致监控循环中断的 bug；
- `download_tasks` 新增 `slow_defer_count` / `slow_defer_at`。

### 15.4 按网盘速度归集的边界

`download_speed_by_drive` 依赖 running 任务路径匹配。若出现：

- 重复 gid
- 孤儿 aria2 条目
- 未落库的 aria2 任务

可能出现分网盘之和不等于全局总速度。正常任务不受影响。

### 15.5 自动化测试

当前没有完整 E2E/浏览器自动化测试。改动任务面板后至少要做：

1. `compileall`
2. `node --check`
3. 打开页面看 F12 控制台
4. 真实任务上验证开始/暂停/并发调整
5. 两网盘混合任务验证各自队列

---

## 十六、交接必读

1. **先读 `AGENTS.md`**：
   - 改代码前先提交备份
   - 每次 +1 版本并写 `VERSION.md`
   - 用户说无效立即回退
   - 涉及行为/数据/结构的需求先复述确认，禁止猜
2. **不要直接改数据库记录**，尤其删除/迁移任务。
3. 修改 HTML/CSS/JS 后必须递增 `static/index.html` 里的 `?v=`。
4. 修改 `config.py` 锁相关代码时，必须使用 `threading.RLock`。
5. 弹窗标题统一纯黑，复用 `.modal-head`。
6. 每轮改动后重启服务并验证 `/api/health`。
7. 交接完成后工作树应保持干净；本次 `HANDOVER.md` 是报告改动，按需提交。数据库/aria2 session 等运行数据不要提交。

### 推荐接手顺序

1. `git log --oneline -10`
2. 读本报告 + `AGENTS.md` + `VERSION.md` 最近 20 条
3. 看 `app/tasks.py` 的调度器、`apply_settings`、`_scheduler_loop`、
   `_download_view`、`_settings_payload`
4. 看 `static/js/taskpanel.js` 的 `renderSettings`、`applySnapshot`、
   `saveTaskSettings`
5. 用两个网盘的临时任务验证并发隔离
6. 再处理 123 限速/夸克签到/低速策略等 backlog

---

## 十七、一句话现状

v203 已把下载并发按夸克/123 拆分，总并行自动求和且不可手改；并发调整只影响
所选网盘；实时速度左侧可切换“全部/夸克/123”，无任务网盘显示 0.0 MB/s。当前服务
运行正常，200 条夸克任务在队列中，后续重点验证两网盘混合并发和 123 限速。
