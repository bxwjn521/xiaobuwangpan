# AGENTS.md — xiaobu-wangpan 项目规则

## ⛔ 铁律：版本号 + 备份后改 + 无效即回退（不可违逆）

1. **版本号从 v1 开始，每改一次代码 +1。** 版本表见 `VERSION.md`。
2. **改代码之前先提交备份**（不是改完再提交）。
   - 顺序：`git status` 确认干净 → 记录当前版本 → 改代码 → 提交为 v(N+1)
   - 备份 commit message 格式：`vN: <改了什么>`
3. **用户说「无效 / 没变 / 还是不行」→ 立即回退到上一个版本**，不在坏代码上叠加。
4. **禁止未提交状态下继续修改。**

## ⛔ 铁律：每次修复必须说明原因（不可违逆）

**修复完成后不能只回复「已修复」「已处理」「好了」。必须同时说明：**

1. **根因**：为什么会出现这个问题
2. **改动**：具体改了什么、涉及哪个文件/函数
3. **验证**：怎么确认修好了，或哪些场景还没验证

- 只报结果不报原因，视为未完成。
- 用户需要能看懂「为什么错、怎么修的」，而不是只看到一个结论。

## ⛔ 铁律：需求必须确认后再动手（不可违逆，跨会话有效）

**任何涉及「修改行为 / 修数据 / 改结构」的需求，必须先把理解复述给主人，得到明确确认后才可动手。**

- 理解需求时，先用自己的话复述一遍：「你是说 A 还是 B？」「我理解是 X，对吗？」
- 有歧义**一律先问**，不许猜、不许「先试试看」、不许自行脑补上下文。
- **禁止**在需求未确认的情况下写迁移脚本、改数据库记录、批量替换数据。
- **禁止**因为「看起来像 bug」就自动修——那可能是设计如此，或主人另有意图。

反面教材（2026-11-07）：主人说「斗破苍穹等四个空文件夹应该进入父级文件夹里」，未确认「是网盘里确实是影视的子目录，还是仅在 UI 上归属」，就直接写了自动迁移（`migrate_empty_dir_tasks`）并重启执行。判定条件过宽（只比 target_dir），结果把「有兽焉」误认成「遮天」的父任务，造成层级错乱 + 误删三条任务记录，之后又花时间恢复数据。

**代价**：一次误判 → 数据损坏 → 回滚 → 重建 → 反复折腾。
**正确做法**：先问一句「你指的是 A 还是 B」，30 秒的事，省掉一小时返工。

## ⛔ 铁律：打包 FPK 前必须先问（不可违逆，跨会话有效）

**"部署打包环境" ≠ "可以打包"。执行 `fpk/build.sh`、`fnpack build` 或任何生成 `.fpk` 的动作之前，必须先问主人并得到明确同意。**

## ⛔ 铁律：禁止以 root 身份操作应用（不可违逆，跨会话有效）

**只读排查（看日志、查进程、查数据库）可以用 root；任何「写」操作都不许用 root 碰应用，也不许绕过应用中心手工启停应用。**

- **禁止**：root 直接跑 `uvicorn`、`bash cmd/main start/stop`、`systemctl restart xiaobu-wangpan`、`nohup` 拉起应用；
- **禁止**：root 写/改 `$TRIM_PKGVAR` 里的业务文件（`config.json`、`app.db`、`quark_sign_accounts.json`、各类 history/json 等），也不许 root 批量 `chown` 数据目录；
- **禁止**：未经主人明确同意修改 `appcenter` 数据库（postgres）里的记录；
- **正确做法**：启停应用只用飞牛应用中心，或先说明再用 `appcenter-cli`；确需读写数据文件时用应用账号 `sudo -u xiaobu-wangpan`，并先征得同意。
- **原因（2026-12-01 事故）**：root 手工启动应用 → 应用写出的 `config.json` 等文件变成 root 属主 → 应用账号读不到 → `config.py` 把它当损坏文件改名并写入空配置，网盘账号与刮削配置全部"消失"。修复时又用 root 改属主，属于二次 root 操作。

## ⛔ 铁律：ffmpeg 必须用自带的，与系统/其他应用隔离（不可违逆，跨会话有效）

**打包时必须把 ffmpeg 放进本项目私有目录（`fpk/app/bin/ffmpeg` → 安装后 `$TRIM_APPDEST/bin/ffmpeg`），运行时只使用自带的那份，不借用系统 `/usr/bin/ffmpeg`、也不借用飞牛影视等其他应用的 ffmpeg。**

- 原因：系统/其他应用的 ffmpeg 可能被升级、重装、卸载或换路径；`/usr/bin/ffmpeg` 现在是指向 `/usr/trim/lib/mediasrv/ffmpeg` 的软链（trim 包），fnOS 升级可能变。混用会导致"昨天能拼、今天报错"。
- 实现约定：`app/caiji_runner.py` 的 `_ffmpeg_bin()` 查找顺序为
  1. 环境变量 `WANGPAN_FFMPEG`
  2. `$TRIM_APPDEST/bin/ffmpeg`（安装后）
  3. 项目根 `bin/ffmpeg`（开发目录 / 打包前）
  4. **仅开发模式（未设置 `TRIM_APPDEST`）**才回退 `shutil.which("ffmpeg")`
- 安装模式（有 `TRIM_APPDEST`）找不到自带 ffmpeg 时：**明确报错「缺少自带 ffmpeg」**，绝不静默借用系统。
- 打包前需准备静态编译版 ffmpeg（单文件、无外部 .so 依赖），不要复制 `/usr/trim/lib/mediasrv` 的私有库。
- 当前使用的二进制：BtbN FFmpeg-Builds `ffmpeg-master-latest-linux64-gpl`（`N-129166-gae9f4540cb-20261121`，仅依赖 libc/libm），放在 `bin/ffmpeg`（**不进 git**，见 `.gitignore`），打包时 `fpk/build.sh` 会拷到 `app/bin/`。
  来源：<https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-linux64-gpl.tar.xz>
  校验：`./bin/ffmpeg -version | head -1` 应显示该版本号；换机器后必须重新放入，否则下载任务会报「缺少自带的 ffmpeg」。

## ⛔ 铁律：「在我浏览器中打开」= 用户的真实 Chromium（不可违逆，跨会话有效）

用户说「在我浏览器中打开项目网页 / 在我的浏览器中打开 / 帮我打开网页」时，**必须**用 `browse.navigate`，而**不是** `browser.tabs.open`。

- `browser.tabs.open`：OpenCode 内置 in-app Chromium，不是用户的真实浏览器。
- `browse.navigate`：通过用户本机装的 openclaw/browse 扩展，连到用户真实 Chromium。

固定写法（任何会话通用）：

```js
// 第一步：查用户真实浏览器 ID（扩展已配对时）
const st = await tools.browse.status();
const browserId = st.extension?.browsers?.[0]?.id;   // 例如 "chromium-192-168-1-33"

// 第二步：在那个浏览器里打开
await tools.browse.navigate({
  url: "http://jnas.bxwjn.cn:4567/",
  browser: browserId,
  group: "小布网盘",
  keepOpen: true,
});
```

反面教材（2026-11-20）：用户说「在我的浏览器中打开项目网页」，我连续两次用 `browser.tabs.open` 在 OpenCode 内置 Chromium 里开标签页，还说"我没法定位到你的真实浏览器"，被用户换模型后立刻用 `browse.status` + `browse.navigate` 一次成功。根因是分不清 `browser.*`（内置）和 `browse.*`（扩展连真实浏览器）。

- 只允许准备环境：确认 `fnpack`、创建/修改 `fpk/` 项目文件、校验 manifest 与脚本语法。
- 禁止自行执行打包、禁止自行生成 `.fpk` 文件、禁止自行安装/卸载应用。
- 需求里说"部署一下"时，只做到"环境就绪"，打包另行确认。

## 项目信息

- 开发目录（唯一代码源）：`/vol1/1000/Docker/opencode/disk/网盘`
- 部署目录（模拟 FPK 安装）：`/vol1/@appcenter/xiaobu-wangpan`（`TRIM_APPDEST`）
- 数据目录：`/vol1/@appdata/xiaobu-wangpan`（`TRIM_PKGVAR`）
- 数据目录解析顺序：`$TRIM_PKGVAR` → `$PAN_DATA_DIR` → 项目内 `./data`（见 `app/paths.py`）
- 端口：4567
- 服务：`systemctl {start|stop|restart|status} xiaobu-wangpan`，日志 `journalctl -u xiaobu-wangpan`
- 开发模式：宿主机 venv 直接运行，不做镜像
- 前端缓存：改 HTML/CSS/JS 后必须递增 `?v=` 版本号

## 开发迭代与部署流程（不可违逆）

1. **只在 `网盘/` 目录改代码**，改完按铁律提交 git（`vN: <改了什么>`）。
2. **再同步部署**（安装目录不是代码源，不要直接改）：

```bash
rsync -a --no-perms --exclude='.git' --exclude='/data' --exclude='__pycache__' --exclude='*.pyc' \
  /vol1/1000/Docker/opencode/disk/网盘/ /vol1/@appcenter/xiaobu-wangpan/
# 修复安装目录 ACL mask（见下方说明，每次部署后都跑一次）
setfacl -m u:xiaobu-wangpan:rwx,m::rwx /vol1/@appcenter/xiaobu-wangpan
# 安装 root 助手（重建影视库条目后恢复播放进度，幂等）
bash /vol1/1000/Docker/opencode/disk/网盘/app/system/install-system.sh
systemctl restart xiaobu-wangpan
```

> **`--no-perms` 不能省**：`rsync -a` 自带 `-p`，会把源目录的 `755` 同步到安装目录；POSIX ACL 规定 `chmod` 修改 group 位时会重写 ACL mask，`mask::r-x` 会让 `user:xiaobu-wangpan:rwx` 的有效权限变成 `r-x`。应用用户因此无法在安装目录里删除/创建 `app.sock`，**下次重启会启动失败**。部署后必须再补一次 `setfacl`。
>
> 本机当前没有 `xiaobu-wangpan.service` 这个 systemd unit（应用由飞牛应用中心通过 `$TRIM_APPDEST/app.sock` 运行）；没有 unit 的环境请在应用中心停止/启动，不要因为 `systemctl` 报 `Unit not found` 就以为部署失败。

3. 验证应用存活：本机用 `curl -s --unix-socket /vol1/@appcenter/xiaobu-wangpan/app.sock -o /dev/null -w '%{http_code}' http://localhost/`（未登录会返回 401，说明服务在跑）；有 4567 反代/unit 的环境再验证 `curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:4567/` 返回 200。
4. `网盘/data` 只用于本地开发回退，**部署运行时的数据在 `/vol1/@appdata/xiaobu-wangpan`**。

## 已知坑

- `config.py` 的锁必须用 `threading.RLock`，普通 Lock 会在 `set_drive` 调 `save` 时死锁
- 弹窗标题用 `textContent` 赋值会清空该元素全部子节点，X 按钮不能放在标题元素内部
- `.modal` 不能有 `overflow:hidden`，否则绝对定位的 X 会被裁掉
- 夸克扫码必须对齐 T3FAP 实现：二维码走 `quark.uuxiao.cn/api/mini/generate`，轮询必须带 `request_id`，换 cookie 用 `st` + `lw=scan` 且需 CookieJar 走跳转
- 本机默认 PyPI 连不上，pip 必须用 `-i https://mirrors.aliyun.com/pypi/simple/`
- `rsync -a` 部署会把安装目录 chmod 成 755，POSIX ACL 会同步把 `mask` 重写成 `r-x`，应用用户失去写权限（`test -w` 为假），下次重启无法重建 `app.sock`。部署固定用 `--no-perms`，并补 `setfacl -m u:xiaobu-wangpan:rwx,m::rwx`（2026-11-29 踩到）

## 待办（Backlog）

- [x] **123 网盘扫描限速（v305 已处理核心）**：`pan123._request` 已识别 429/频繁/限流并做 1/2/4 秒指数退避 + 抖动，尊重 `Retry-After`，最多重试 3 次；123 下载树扫描并发从 8 降到 4；扫描失败目录持久化到父任务 `scan_failed`，不再静默跳过，并支持任务面板「补扫 N」只重扫失败目录。可配置的全局限速器暂未做，后续如仍频繁 429 再评估。夸克无此客户端限速。
- [x] **夸克签到领空间（v297 多账号 + 历史）**：签到走移动端 `drive-m.quark.cn/1/clouddrive/capacity/growth/info` 和 `/growth/sign`，必须带手机 App 抓包的 `kps`/`sign`/`vcode`。签到账号独立于主网盘账号，保存在 `data/quark_sign_accounts.json`，可在弹窗里添加/重命名/更新参数/删除；每个账号独立自然日随机时间自动签到，也有独立「立即签到」；任一账号异常时「签」按钮亮红点。历史记录保存在 `data/quark_sign_history.json`，每账号保留最近 30 个自然日，独立历史弹窗展示 30 天色块和每次尝试明细，删除账号时同步删除；打开详情发现今日已签且当天无成功记录时补一条「检测」记录。扫码登录拿到的网页 Cookie 不含这三个参数，无法自动提取。

## 弹窗样式模版

- 标题统一使用 `.modal-head`，纯黑 **#000**，不要用灰色；二级确认弹窗同样
- 结构统一：`.modal-mask > .modal > .modal-head / .modal-body / .modal-foot`
- 只通过按钮或右上角 X 关闭，点击遮罩不关闭
- 底部按钮右对齐；危险操作按钮用 `.btn.danger`
- 新建弹窗直接复用以上样式，不要另写一套标题颜色
