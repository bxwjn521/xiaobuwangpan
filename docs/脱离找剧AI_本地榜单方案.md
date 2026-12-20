# 脱离 zhaoju4.com（找剧AI）的本地榜单 / 周表方案

> 状态：**方案稿，未改任何代码**。确认方向后再进入实施。
> 目标：主页海报墙 + 追剧周表不再依赖 zhaoju4.com，且关停后仍能持续更新。

---

## 1. 结论先行

| 问题 | 结论 |
|---|---|
| 能否脱离 | 能。zhaoju4 的原料（采集站片源 + TMDB 元数据）我们都有同等渠道 |
| 前端要改吗 | **不用**。保持 `/api/catalog` 的返回结构，只换后端实现 |
| 周表精度会降吗 | 不会。实测它的 `forecast` 只有 `actual`（当日新增）和 `weekday`（本周更新，confidence=low），我们可做到**同精度甚至更高** |
| 最大成本 | 需要每天定时扫视频站拿 `vod_remarks`（1 个后台任务） |
| 是否必须 TMDB | 不必。无 TMDB key 时纯视频站模式即可跑；TMDB 只增强元数据 |

---

## 2. 现状盘点：zhaoju4 到底给了什么

### 2.1 前端真正消费的字段

`static/js/catalog.js` 只用到以下字段，其余（intent / playable / rank_reason / facts 等）**都没用**：

**海报墙 `GET /api/catalog/browse`**

```
items[].id, title, year, area, language, kind, genres, poster, remarks, heat
page, limit, total, has_more
```

请求参数：`channel(kind), sort, genre, area, language, year | year_gte | year_lte, page, limit`

**周表 `GET /api/catalog/calendar`**

```
mode=summary → week, days[].date, days[].weekday, days[].label, days[].totals{all,movie,series,anime,variety}
mode=day     → week, weekday, date, total,
               items[].id, title, year, poster, kind, remarks, forecast, heat,
               has_more, next_cursor
```

结论：**只需产出这 20 个左右字段，就能完全等价替换。**

### 2.2 zhaoju4 周表的真实能力（实测）

```
prediction_only = false
schedule_mode   = weekday_only      ← 只按星期粗排
exact_time_available = false        ← 没有具体时间
```

`forecast` 仅两种：

| kind | label | confidence | 实际含义 |
|---|---|---|---|
| `actual` | 当日新增 | high | 当天确实多了一集（事后观测） |
| `weekday` | 本周更新 | low / medium | 只知道本周会更新，**哪天都不确定** |

实测缺陷：同一部剧（《宝珠》《多喜一家人》）在周一/周二/周三的列表里重复出现，都标“本周更新（low）”。
→ 说明它不是精确排播，而是“本周可能更新”的宽泛标签铺满每一天。

**因此不存在“它更精细、我们追不上”的问题。**

---

## 3. 新数据源选型

| 数据 | 来源 | 获取方式 | 必要性 |
|---|---|---|---|
| 片名/年份/地区/语言/类型/演员/简介 | 视频站 `ac=videolist` 的 `vod_*` 字段 | 复用现有 `caiji._get_json` + `_norm_item` | **必需**（已有） |
| 海报 | 视频站 `vod_pic` → 缺省用 TMDB `poster_path` → 再缺省用内置占位图 | 直接引用 URL | 必需 |
| 更新进度（到第几集） | 视频站 `vod_remarks` + `vod_play_url` 集数 | 定时扫描对比 | **必需**（周表核心） |
| 今天是否新增 | 同上，对比昨日快照 | 本地差分 | 必需 |
| 每周几更新 | ① TMDB `air_dates` ② 豆瓣“每周X更新” ③ **观测反推**（推荐） | 静态抓取 / 本地统计 | 可选增强 |
| 热度 | 集数增长次数 + 站内搜索/建任务次数 + 新近度 | 本地统计 | 必需（排序用） |
| 分类筛选（题材/地区/语言） | 视频站 `type_name` / `vod_area` / `vod_lang` + 本地规范化映射 | 本地映射表 | 必需 |

---

## 4. 字段映射表

### 4.1 browse（海报墙）

| 旧字段 | 新来源 | 规则 |
|---|---|---|
| `id` | `work:{kind}:{hash(规范化片名+年份)}` | 与站点无关，跨站合并同一部剧 |
| `title` | 视频站 `vod_name`（多站取最长/最规范的一条） | 去前后缀、去“（2026）” |
| `year` | `vod_year` → int，失败为 null | |
| `area` | `vod_area` → 映射到 AREAS 集合（大陆=中国大陆） | 未知则空 |
| `language` | `vod_lang` → 映射到 LANGS 集合（国语/粤语…） | 未知则空 |
| `kind` | `type_name` → 映射到 series/movie/anime/variety/short_drama | 关键词表匹配 |
| `genres` | `type_name` 拆分，最多 4 个 | |
| `poster` | `vod_pic` → TMDB → 占位 | |
| `remarks` | `vod_remarks`（“更新至24集”/“全24集”） | 原样展示，前端已用 |
| `heat` | 见 §6 | |
| `intent` | 空字符串（前端未使用） | |
| `playable` | 有至少 1 条可解析播放线路 → true | 前端未使用，保留兼容 |

### 4.2 calendar（周表）

| 旧字段 | 新来源 |
|---|---|
| `forecast` | `当日新增` / `本周更新`（与旧文案完全一致） |
| `remarks` | `更新至第N集` |
| `heat` | §6 |
| `totals` | 当天各 kind 的条目数 |

---

## 5. 周表拼接算法（核心）

**输入**：所有启用视频站的扫描快照（每部剧每天记录一次 `latest_eps`）

### 5.1 判定“今日已更新”（actual）

```
today_eps  = 今日扫描得到的 latest_eps
yday_eps   = 昨日 23:59 前的最后快照
if today_eps > yday_eps:  forecast = "当日新增", confidence = high
```

### 5.2 判定“本周更新”（weekday）

优先用**观测反推**，因为它比 TMDB 静态排播更贴近真实上线：

```
取该剧近 8 次“集数增长”的观测日期 → 统计星期分布
若某个星期出现 >= 2 次且占比 >= 50%：
    weekday = 该星期；forecast = "本周更新"；confidence = medium
否则：
    forecast = "本周更新"；confidence = low；不绑定具体星期
```

TMDB `air_dates` 只在“观测样本不足”（新剧第 1–2 周）时作为兜底。

### 5.3 每天该放哪些剧（修掉旧站重复铺的问题）

```
对 week 的每一天 d：
  候选 = 正在更新的剧（latest_eps < total_eps 或近 30 天有增长）
  入列条件：
    A) d == 今天 且 当日新增              → actual
    B) d 命中预测星期                      → weekday(medium)
    C) 无预测星期 且 该剧本周尚未出现过     → weekday(low)，本周只放一次
```

→ 同一部剧**不再连续 3 天重复出现**，周表更可信。

### 5.4 数据新鲜度

| 环节 | 频率 |
|---|---|
| 视频站进度扫描 | 每天 2 次（如 10:00 / 22:00），只扫“在追列表” |
| 周表快照生成 | 每天 00:05 生成当日快照并落库 |
| 海报墙查询 | 实时读本地库 + 5 分钟接口缓存（与现在一致） |

---

## 6. 热度算法（可解释、可调）

```
heat = 40 * 近7日集数增长次数
     + 25 * 近7日站内搜索次数（可后续加埋点）
     + 20 * 近7日创建任务次数
     + 15 * 新近度（0~1，按 vod_time 衰减，半衰期 7 天）
```

冷启动（新剧无历史）用“新近度 + 有无资源”保底，避免排序全空。
热度每日写一条快照到 `catalog_heat_daily`，便于以后做趋势。

> 注意：站内搜索次数目前没有埋点，P0 阶段先只用「集数增长 + 建任务次数 + 新近度」，不影响可用性。

---

## 7. 落库设计（SQLite，复用现有 tasks.db 或独立 catalog.db）

```sql
-- 作品主档（跨站合并）
CREATE TABLE catalog_works (
  work_id     TEXT PRIMARY KEY,   -- work:series:xxxx
  title       TEXT, norm_title TEXT, year INTEGER,
  kind        TEXT, area TEXT, language TEXT,
  genres      TEXT,               -- JSON 数组
  poster      TEXT, description TEXT,
  tmdb_id     INTEGER,
  heat        REAL DEFAULT 0,
  created_at  INTEGER, updated_at INTEGER
);

-- 每个站点对同一作品的进度快照
CREATE TABLE catalog_episodes (
  work_id TEXT, site_id TEXT, vod_id TEXT,
  total_eps INTEGER, latest_eps INTEGER,
  remarks TEXT, vod_time TEXT,
  seen_date TEXT,                 -- YYYY-MM-DD
  PRIMARY KEY (work_id, site_id, seen_date)
);

-- 观测反推出的排播
CREATE TABLE catalog_air_schedule (
  work_id TEXT PRIMARY KEY,
  weekday INTEGER,                -- 1~7，NULL=未知
  confidence TEXT,                -- high/medium/low
  samples INTEGER, updated_at INTEGER
);

-- 每日热度
CREATE TABLE catalog_heat_daily (
  work_id TEXT, date TEXT, heat REAL,
  PRIMARY KEY (work_id, date)
);
```

数据保留：`catalog_episodes` 只留近 90 天；`catalog_heat_daily` 留近 180 天。

---

## 8. 接口保持形状（前端零改动）

在 `app/routes/catalog.py` 内新增数据源开关：

```python
SOURCE = os.getenv("WANGPAN_CATALOG_SOURCE", "local")  # zhaoju | local | hybrid
```

| 模式 | 行为 |
|---|---|
| `zhaoju` | 现行为，完全不变（保留回退能力） |
| `local` | 全部读本地库（默认新行为） |
| `hybrid` | 本地优先，本地某页为空时回退 zhaoju，并记录降级日志 |

`/api/catalog/browse` 与 `/api/catalog/calendar` 的 URL、参数、返回字段**一个都不改**。
→ `catalog.js`、`caiji.js` 无需改版本号。

---

## 9. 降级策略

| 场景 | 表现 |
|---|---|
| 视频站全部不可用 | 返回本地库历史数据（海报墙照常展示），周表标记 `stale=true` 但字段不变 |
| 扫描超时 | 用最近一次成功的快照，`remarks` 不更新，不报错 |
| TMDB 不可用/无 key | 静默跳过，纯视频站数据 |
| 本地库为空（首次启动） | 返回空列表 + 前端现有空态文案，不崩 |

---

## 10. 分阶段实施与工作量

| 阶段 | 内容 | 预估工作量 | 产出 |
|---|---|---|---|
| **P0** | 表结构 + 扫描任务 + browse/calendar 本地实现 + 开关 | 2~3 天 | 脱离 zhaoju 可用，前端无改动 |
| **P1** | 观测反推排播 + 热度算法 + 同剧去重入列 | 1~2 天 | 周表优于旧站 |
| **P2** | TMDB 元数据/海报增强 + 搜索次数埋点 | 1~2 天 | 海报更全、热度更准 |
| **P3（不建议）** | 抓平台追剧日历图（腾讯/爱奇艺/优酷/芒果）+ OCR | 高，且规则常年变 | 精确到“今晚20:00第N集” |

> P3 连 zhaoju4 自己都没做，投入产出比差，默认不排期。

---

## 11. 风险与注意

1. **扫描频率与封禁**：视频站是别人的服务，一天扫 2 次、只扫在追列表，避免 429（参考现有 123 网盘的退避经验）。
2. **片名合并误差**：跨站合并靠“规范化片名+年份”，同名不同剧（如《三体》剧版/动画）会误并。规则：年份差 1 年内且类型相同才合并，否则分开。
3. **`vod_remarks` 不规范**：有的站写“更新至24集”，有的写“24”，有的写“全集”。需要 `parse_eps()` 兼容 8 种常见写法，解析失败则不计入增长。
4. **版权**：只做元数据与列表展示，不缓存播放内容；与现有视频站采集逻辑一致。
5. **回退**：保留 `WANGPAN_CATALOG_SOURCE=zhaoju`，出问题一条环境变量切回去。

---

## 12. 需要你确认的决策点

1. **默认模式**：`local`（完全脱离）还是先 `hybrid`（本地优先 + 回退）？
2. **数据源范围**：是否接受“只扫已添加且启用的视频站”，不额外引入公共资源站？
3. **是否要 TMDB**：需要你提供 API key（或允许我用公开镜像）。不做也不影响 P0/P1。
4. **热度是否要埋点**：站内搜索/点击统计需要前端加一处埋点（会动 `catalog.js`，需递增版本号）。
5. **旧站是否保留**：确认后我可以先只加开关、不删 `zhaoju` 代码。

确认这 5 点后我再动手，按项目铁律先提交基线、逐版本推进。
