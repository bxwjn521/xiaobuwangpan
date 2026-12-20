# FPK 打包与升级需求（讨论记录）

状态：需求已对齐，`fpk/` 骨架已搭建（manifest、cmd 脚本、向导页、build.sh 均有）；demo 包 1.0.8 已验证向导与 SDK 加载；正式打包尚未执行。
最后更新：2026-11-19

## 1. 版本号

三套版本互相独立：

| 类型 | 示例 | 用途 |
|---|---|---|
| Git 版本 | v606 | 仅开发/提交 |
| 应用版本 | 1.0 | FPK 展示、升级比对 |
| 数据库结构版本 | 1、2、3… | 仅迁移逻辑使用 |

- 代码内置：`APP_VERSION = "1.0"`、`DB_SCHEMA_VERSION = 1`
- `version` 表记录：`schema_version`、`app_version`、`updated_at`

## 2. 数据目录

解析顺序：

1. `$TRIM_PKGVAR`（FPK 运行时由飞牛注入，随用户安装时选择的存储空间变化）
2. `$PAN_DATA_DIR`（开发/调试手动指定）
3. 项目内 `./data`（本地直接运行的回退）

要求：

- 代码中不出现任何 `/vol1/...` 之类的固定路径
- 数据不放在程序本体目录
- 程序目录 `$TRIM_APPDEST` 只读
- Python 字节码缓存重定向：`PYTHONPYCACHEPREFIX=$TRIM_PKGVAR/pycache`
- 目录权限 `700`，凭证文件权限 `600`

## 3. 数据库

- 使用 SQLite 单文件：`$TRIM_PKGVAR/app.db`（以现有 `tasks.db` 为基础）
- 启用 WAL；备份前先 `wal_checkpoint`
- 建议分两期收编现有 JSON：
  - 一期：`tasks.db` → `app.db` + `version` 表
  - 二期：签到、排序、搜索等 JSON（待定）

## 4. 启动流程

1. 判断 db 文件是否存在
2. 不存在：新建库、初始化表结构、写入初始版本号
3. 已存在：读取 `schema_version`，与代码内置 `DB_SCHEMA_VERSION` 比较
4. 库版本 < 代码版本：按顺序执行增量迁移 SQL
5. 每段迁移包在事务中，全部成功才更新版本号；任意一步失败回滚并终止启动，避免脏数据
6. 迁移前自动备份：`app.db.bak-<旧版本>`
7. 迁移只做加表、加字段、加索引、改字段类型；不做破坏性删除，除非有明确迁移说明
8. 保留全部历史迁移语句，只增不改

## 5. 凭证与历史数据

- 不加密、不做哈希，明文保存在持久化目录
- 继续使用 `config.json` 存登录凭证；不额外建凭证表
- 历史记录沿用现有 JSON/数据库文件
- 升级不触碰持久化目录，登录信息和历史记录天然不丢

## 6. 安装与卸载

- 路径由安装时选择的存储空间决定，不做数据目录搬家逻辑
- 卸载时明确提示"是否删除登录信息和历史记录"
- **默认保留**
- **保留 = 不备份、不移动、不处理数据库**：数据原位留在 `@appdata` / `@appconf` / `@apphome`，重装后直接使用旧数据库和登录信息
- **删除 = 彻底清除**：只删 `xiaobu-wangpan` 自己的目录，不碰父目录和兄弟应用目录
- 依赖（`target` 内的 venv）由系统卸载自动删除，无需处理

依据（2026-11-18 本机实测）：已卸载应用 `quark-auto-save` 的 `@appdata`、`@appconf`、`@apphome`、`@appmeta` 目录仍在，只有 `/var/apps` 和 `@appcenter` 被删除。说明飞牛卸载默认保留数据目录。

## 7. 升级方式（待定）

- 目标：网页升级按钮一键升级，不丢登录与历史
- 待确认：阿里云仓库类型
  - ACR 容器镜像 / OSS 代码包 / Git 仓库
- 待确认：是否容器化；FPK 仅做壳还是直接托管进程
- 候选实现：
  - A：FPK + Docker 镜像（推荐，回滚 = 换 tag）
  - B：版本化代码目录 + 软链接切换
- 需要接口：`/api/system/version`、`/api/system/health`、`/api/system/upgrade`
- 升级过程需加锁，防止并发/重复点击

## 8. 待办清单

- [ ] `app/paths.py` 改为 `$TRIM_PKGVAR → PAN_DATA_DIR → ./data`
- [ ] `version` 表 + 迁移框架（初始无迁移语句）
- [ ] `tasks.db` → `app.db` 的命名与首次切换方案
- [ ] `PYTHONPYCACHEPREFIX`、只读程序目录适配
- [ ] 迁移前自动备份 + 事务回滚
- [ ] 卸载提示删除数据的实现方式
- [ ] 升级按钮与阿里云仓库方案（等仓库类型确认）

## 9. 暂不实施

- 数据目录自动搬家脚本
- 凭证加密/哈希
- 一次性全量收编所有 JSON

## 10. 飞牛平台开发要求（官方文档已读）

来源：https://developer.fnnas.com/

### 安装后目录

```
/var/apps/{appname}/
├── cmd/                 生命周期脚本
├── config/              privilege、resource
├── manifest
├── ICON.PNG             64x64
├── ICON_256.PNG         256x256
├── target -> /vol{n}/@appcenter/{appname}   TRIM_APPDEST
├── etc    -> /vol{n}/@appconf/{appname}     TRIM_PKGETC
├── var    -> /vol{n}/@appdata/{appname}     TRIM_PKGVAR
├── tmp    -> /vol{n}/@apptemp/{appname}     TRIM_PKGTMP
├── home   -> /vol{n}/@apphome/{appname}     TRIM_PKGHOME
├── meta
├── shares/
└── wizard/
```

### 生命周期脚本（cmd/）

| 脚本 | 时机 |
|---|---|
| install_init / install_callback | 安装前 / 后 |
| upgrade_init / upgrade_callback | 升级前 / 后 |
| uninstall_init / uninstall_callback | 卸载前 / 清理后 |
| config_init / config_callback | 配置变更前 / 后 |
| main | `start` / `stop` / `status`，status 运行返回 0，未运行返回 3 |

- 脚本要可重复执行。
- 失败前把用户可见错误写入 `$TRIM_TEMP_LOGFILE`。

### manifest 关键字段

- `appname`、`version`（如 1.0.0）、`display_name`、`desc`、`source=thirdparty`
- `platform`：x86 / arm / all（含架构二进制时不能用 all）
- `install_dep_apps`：运行时依赖，如 `python312`、`nodejs_v22`
- `service_port`、`checkport`
- `ctl_stop`：是否显示启动/停止
- `desktop_uidir=ui`、`desktop_applaunchname`
- `disable_authorization_path`：是否隐藏授权目录设置
- `os_min_version`、`changelog`

### 环境变量

- 路径：`TRIM_APPDEST`、`TRIM_PKGETC`、`TRIM_PKGVAR`、`TRIM_PKGTMP`、`TRIM_PKGHOME`、`TRIM_APPDEST_VOL`
- 应用：`TRIM_APPNAME`、`TRIM_APPVER`、`TRIM_OLD_APPVER`、`TRIM_APP_STATUS`
- 用户：`TRIM_USERNAME`、`TRIM_GROUPNAME`、`TRIM_UID`、`TRIM_GID`
- 网络：`TRIM_SERVICE_PORT`、`TRIM_DATA_SHARE_PATHS`、`TRIM_DATA_ACCESSIBLE_PATHS`
- 认证：`TRIM_API_TOKEN`（系统注入，禁止持久化/暴露前端）
- 日志：`TRIM_TEMP_LOGFILE`

### 运行时

- Python 规范做法：`install_dep_apps=python312`，脚本里 `export PATH=/var/apps/python312/target/bin:$PATH`
- 应用依赖装在自己的 venv（`python3 -m venv .venv`）
- 当前 FPK 采用自带 venv + 系统 Python 3.11，属于内网测试方案；正式上架建议改 `python312`

### 权限与资源

- `config/privilege`：使用 `run-as=root` + `username`/`groupname`，仅让 `install_callback`/`upgrade_callback` 以 root 安装受控 root 助手（`xiaobu-progress` + sudoers）；`cmd/main`、`config_callback`、卸载脚本入口立即用 `runuser` 降权到应用包用户，业务进程与数据文件不得以 root 运行/写入
- 授权目录权限走飞牛官方授权 API（`pickSharedFile`/`authorizeSharedFile`、`trim.file.getSharedAccessibleFolders`/`delSharedAccessibleFolder`），权限不足时返回 `need_auth` 由前端重新申请授权；不再打包 `xiaobu-acl-sync` root ACL 助手
- 应用访问用户文件前必须有 ACL 授权，不能因为拿到路径就绕过用户权限
- `config/resource` 声明 `api-scope` 与 `data-share`

### 图标

- `ICON.PNG` 64x64、`ICON_256.PNG` 256x256
- 入口图标放 `app/ui/images/icon_64.png`、`icon_256.png`
- PNG/JPG，sRGB，≤1024KB，圆角风格

### 向导

- `wizard/install|upgrade|uninstall|config`，JSON 数组
- 字段会成为同名环境变量，自定义字段建议 `wizard_` 前缀
- 卸载时用 `radio` 两个互斥选项收集是否保留数据（`true` 保留 / `false` 删除，默认 `true`）

### 访问模型

| 模型 | 适用 |
|---|---|
| 端口服务 | 独立服务，不接 NAS 登录态 |
| index.cgi | 轻量入口，复用 NAS 登录态，每次请求起进程 |
| 统一网关 | 长期服务、WebSocket、需要用户上下文（推荐） |

统一网关：

- `app/ui/config` 用 `gatewayPrefix=/app/{appname}` + `gatewaySocket=app.sock`
- 服务监听 `/var/apps/{appname}/target/app.sock`
- 网关校验会话后转发 Header：`X-Trim-Userid`、`X-Trim-Isadmin`、`X-Trim-Username`
- 不信任客户端传入的 uid

## 11. 飞牛开放 API（可对接能力）

### 调用方式

- 后端只能通过 Unix Socket：`/var/run/trim_open_gateway_apiscope.socket`
- `POST /api/v1/trimapp`，`Authorization: Bearer $TRIM_API_TOKEN`
- 请求体：`{"reqId","req","appName","data":{}}`；响应 `code=0` 为成功
- 前端 JS SDK：`@trimjs/web-app` 的 `TrimApp`，需 `manifest` 声明 `micro_app=true`

### API Scope

| 能力 | Scope |
|---|---|
| 应用共享授权（管理员目录） | `trim.file.sharedAccess` |
| 用户个人授权（目录/文件） | `trim.file.userAccess` |
| 文件权限检查 | `trim.file.userAcl` |
| 路径转换 | `trim.file.path` |
| 平台配置 | `trim.system.getPlatformConfig` |

### 文件授权

- `pickSharedFile` / `authorizeSharedFile`：管理员授权目录（仅目录）
- `trim.file.getSharedAccessibleFolders` / `delSharedAccessibleFolder`
- `pickUserFile(directory:true|false)` / `authorizeUserFile`：当前用户授权目录或文件
- `trim.file.getUserAccessibleFolders`（需 uid）/ `delUserAccessibleFolder`（uid+path）
- 文件授权结果只从选择器/回调返回，不会出现在目录列表接口

### 文件权限检查

- `trim.file.checkUserACL`，参数 `uid` + `path`（支持数组）
- 返回 `readable` / `writable` / `deletable`
- 返回列表、预览、写入、删除前按当前用户校验

### 路径转换

- `trim.file.convertPath`，参数 `path` + `language`（必填）
- 返回 `semanticPath`，页面不要直接展示 `/vol1/...`

### 页面路由（前端，无需 Scope）

- `openFile(path)`
- `showFileDetails(paths, options)`
- `openFileManager(path)`
- `openAppSetting()`
- `openURL(url, target, features)`

### 平台配置

- 前端 `getPlatformConfig()` → `theme`、`language`、`systemVersion`、`format`
- 后端 `trim.system.getPlatformConfig` → `systemLanguage`、`systemVersion`

### 页面交互（前端）

- `setTitle`、`setExitPageTips`、`close`
- `$on('os/theme')`、`$on('os/language')` 仅 Web 宿主（`isWeb && !isStandaloneWeb`）

### 错误码

- JSSDK：`0` 成功；`1000002` Scope 不足；`1003201` 管理员关闭普通用户授权；普通用户调共享授权返回 `code:1` / `access_denied`
- 后端：`200001` 参数错误、`200004` 未授权、`200003` Scope 禁止、`200005` 未找到、`200006` 内部错误

## 12. 对本项目的落地建议（筛选后）

1. **NAS 目录授权替代手填路径**：现在 `nas_root` 是用户手填 `/vol2/1000`。FPK 版应改为 `pickUserFile({directory:true})` 或 `pickSharedFile` 拿到授权路径，后端再用 `getUserAccessibleFolders` / `getSharedAccessibleFolders` 同步。
2. **后端文件访问加 ACL**：上传/下载/删除前用 `checkUserACL` 校验 `readable/writable/deletable`，避免应用用户权限放大。
3. **路径展示用 convertPath**：任务面板、设置页不要直接显示 `/vol1/...`，按界面语言转换。
4. **多用户支持需评估**：当前数据是单实例全局的。若要按飞牛用户隔离，需通过统一网关拿 `X-Trim-Userid`，并把 config/tasks 按 uid 分区，改动较大。
5. **文件管理器右键导入**：可在 `app/ui/config` 注册 `fileTypes` + `noDisplay` 入口，实现在飞牛文件管理器右键“用网盘上传”。
6. **主题/语言适配**：用 `getPlatformConfig` 初始化，Web 宿主下监听 `os/theme` / `os/language`，补暗色模式。
7. **正式上架改运行时**：`install_dep_apps=python312`，依赖装到应用内 venv；不再依赖系统 Python 3.11。
8. **长期服务迁移到统一网关**：需要 WebSocket（下载进度实时推送）时，从端口 19009 切到 `gatewaySocket`，复用 NAS 登录态与用户 Header。
9. **卸载保留数据已有实现**：`wizard/uninstall` + `uninstall_init` 备份到共享目录，`install_callback` 恢复。

## 13. 卸载策略（最终需求，待实施）

### 一、默认保留

- `wizard/uninstall` 的 `wizard_keep_data` 默认 `true`
- `uninstall_init`：只停止服务，**不备份、不移动、不删除**
- `@appdata` / `@appconf` / `@apphome` 原位保留
- `install_callback`：检测到已有数据时**不覆盖**，直接使用旧数据库和登录信息
- 依赖（`target` 里的 venv）由系统卸载自动删除

### 二、选择删除 = 彻底干净

只允许删除以下路径（`xiaobu-wangpan` 这一级）：

```
/vol*/@appdata/xiaobu-wangpan
/vol*/@appconf/xiaobu-wangpan
/vol*/@apphome/xiaobu-wangpan
/vol*/@apptemp/xiaobu-wangpan
/vol*/@appmeta/xiaobu-wangpan
/vol*/@appcenter/xiaobu-wangpan
```

禁止删除：

- 父目录：`/vol1/@appdata`、`@appconf`、`@apphome`、`@appmeta`、`@appcenter`
- 兄弟目录：`alipan`、`pan115`、`pan123`、`quark`、`opencode` 等
- 共享目录上级：`/vol1/1000`、`/vol2/1000`
- `/var/apps` 本身（`/var/apps/xiaobu-wangpan` 交给系统卸载）

安全防护：

- 删除前 `realpath` 解析，必须完整匹配 `/vol*/@appXXX/xiaobu-wangpan`
- appname 使用固定常量 `xiaobu-wangpan`，不完全信任可能为空的环境变量
- 变量为空或路径不在白名单时，跳过并记录日志，绝不执行删除
- `rm -rf -- "$path"` 只删目标目录本身
- 多卷用 `/vol*/@appdata/xiaobu-wangpan` 精确匹配，不用通配删父级

删除时机：

- `uninstall_init`：停服，删除 `@appdata`、`@appconf`、`@apphome`、`@apptemp`
- `uninstall_callback`：兜底删除 `@appmeta`（卸载流程中可能仍被系统使用）

### 三、需要修改的文件

- `fpk/wizard/uninstall`：文案改为"保留=原样不动，重装直接用" / "删除=彻底清除"
- `fpk/cmd/uninstall_init`：删除现有"备份到共享目录"逻辑，改为"保留什么都不做 / 删除白名单清理"
- `fpk/cmd/uninstall_callback`：增加删除模式兜底清理
- `fpk/cmd/install_callback`：去掉备份恢复依赖，确保不覆盖已有数据
- `fpk/config/resource`：评估移除 `data-share`（不再需要共享目录备份，少一个残留点）

### 四、验证方法

1. 安装 → 登录/写数据 → 卸载选保留
2. 检查 `@appdata/xiaobu-wangpan` 等目录仍在
3. 重装 → 确认登录信息和历史直接可用
4. 再卸载选删除 → 检查上述 6 类目录全部不存在，且兄弟目录、父目录完好

### 五、风险

依赖飞牛"卸载保留 `@appdata`"的行为。当前系统版本已验证，未来系统版本可能变化，正式发布前需要再实测一次。

## 14. 访问模型与桌面入口（已确认）

### 结论：统一网关 + `/appview` 入口

- 应用走统一网关：`gatewayPrefix=/app/xiaobu-wangpan`、`gatewaySocket=app.sock`
- 桌面入口：

```json
{
  "title": "小布网盘",
  "icon": "images/icon_{0}.png",
  "type": "url",
  "protocol": "",
  "url": "/appview?url=%2Fapp%2Fxiaobu-wangpan",
  "allUsers": true
}
```

- `type=url`：新标签页打开
- 未登录：显示飞牛登录页，登录后自动进入项目
- 已登录：直接进入项目，不再出现登录页
- 选择这个方案的原因：异地访问跟随飞牛域名/远程访问，无需端口映射

### 实测结果（2026-11-18，demo `gwtest`）

| 访问方式 | 结果 |
|---|---|
| 已登录，桌面入口 `/appview?url=...` | 直接进入项目 |
| 未登录，桌面入口 `/appview?url=...` | 飞牛登录页 → 登录后进入项目 |
| 已登录，`/app/xiaobu-wangpan` | 正常 |
| 未登录，`/app/xiaobu-wangpan` | `200 invalid token`，不弹登录 |
| 未登录，`/cgi/ThirdParty/.../index.cgi/` | `200 invalid token` |
| 已登录，`/login?redirect_uri=/app/...` | 又显示一次登录页，不采用 |

### 网关身份

- Header：`X-Trim-Userid`、`X-Trim-Isadmin`、`X-Trim-Username`
- 中文用户名按 HTTP 头规则需要 `latin-1 → utf-8` 转码
- 伪造 Header 无效，网关返回 `invalid token`

### 前端改造要求

- 所有 `/api/...`、`/static/...` 绝对路径改为相对路径（当前约 99 处）
- WebSocket/事件流路径保持在网关前缀下
- 大文件上传、下载需实测 nginx 反代的体积/超时限制

### 异地访问

- 统一网关跟随飞牛的域名、HTTPS 和远程访问
- 不需要额外端口映射
- 直接访问端口 `19009` 不经过网关，不能用于异地访问

### 安装弹窗不设置的项（已确认）

- **不设项目管理员账号密码**：复用飞牛登录态，网关注入 `X-Trim-Userid`
- **不设服务端口**：统一网关按前缀转发，不需要端口
- 安装弹窗只保留：说明页 + 确认页
- 网盘账号在应用内登录，不在安装向导收集
- NAS 目录在应用内授权，不在安装向导选择

## 15. 向导界面定稿（预览已确认）

预览地址（临时）：`http://192.168.1.2:8898/`

### 安装弹窗（单页，已定稿）

- 标题：`安装 小布网盘工具 - 说明`（`display_name=小布网盘工具`，`stepTitle=说明`）
- 开发者 / 发布者：`小布`，不填英文 URL
- 内容顺序：
  1. 欢迎使用小布网盘工具 + 简介：多网盘聚合管理工具，在飞牛 NAS 上统一管理夸克、123、115、光鸭、百度等网盘。
  2. **文件管理**：浏览、搜索、上传、下载、移动、复制、删除、同步、备份、回收站
  3. **转存**：分享链接解析、自动转存、批量转存、自动重命名影视文件名后转存、自定义正则重命名
  4. **搜索**：内置网盘搜索工具，可一键建立转存任务并在链接失效后自动换链
  5. **影视**：自动改名整理剧集并下载到本地
  6. **后台任务**：定时备份、下载/上传队列、夸克签到
  7. **访问方式**：可在飞牛主页点击快捷方式或者保存为书签跟随飞牛登录
  8. 安装后提示（`<font size="4"><b>`，比正文略大、加粗）：安装后请在应用内登录网盘账号，并在首次使用时授权需要访问的 NAS 目录。
- **不包含**：管理员账号、端口、摘要表格、勾选确认
- 底部按钮：取消 / 下一步
- 注意：飞牛向导按钮固定为「下一步」，单页也如此


### 卸载弹窗

- 标题：`卸载 小布网盘工具`
- 开关在左，「保留登录信息和历史记录」在右，默认开启
- 保留文案：数据库原位不动，重装后直接使用旧数据，无需重新登录网盘，历史记录和任务配置也会留存。
- 删除文案：彻底清除登录信息、历史记录和设置，重装后需要重新登录和建立任务。
- 删除红色警告：登录信息、任务历史、签到记录和设置、任务记录会被彻底清除，重装后需要重新登录和设置。此操作不可恢复。
- **不包含**：目录影响说明、勾选确认
- 底部按钮：返回安装界面 / 取消 / 卸载
- 点卸载：显示进度 → 完成页

### 飞牛向导实际约束（实测）

- 弹窗标题格式为 `安装 {display_name} - {stepTitle}`，`stepTitle` 不能为空，空值打包校验失败
- `tips` 支持部分 HTML，但会经过 XSS 白名单过滤：
  - `span` 不允许任何属性，`<span title>` 的悬浮提示会被删除
  - `abbr` 允许 `title`，但最终改用内联小字说明
  - `style` 属性会被过滤
  - `small` 可用作小字，`font size="1..7"` 可调字号
- 多个 `tips` 之间没有明显间距，容易挤在一起；应合并成一个 `helpText`，用 `<br>` 控制换行、`<br><br>` 控制段落间距

### 目录授权选择器（延后实现）

- 安装界面已定稿，真实选择器最后再做
- 方案已确认：应用走统一网关 + `micro_app=true`，页面引入 `trim-web-app.js`，调 `pickUserFile({directory:true})` 或 `pickSharedFile`
- 需要 `config/resource` 声明 `trim.file.userAccess`（以及 `trim.file.sharedAccess`）
- 演示包 `xiaobu-wangpan-demo` 1.0.8 已验证 iframe 模式下 SDK 加载；真实弹窗效果待最后完成
- 新标签页模式下 SDK 判定 `isStandaloneWeb=true`，需走 `openAppAuth` + 授权回调页






