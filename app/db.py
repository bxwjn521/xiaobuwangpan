"""SQLite 任务表：下载任务持久化"""
import json
import os
import sqlite3
import threading
import time

from .paths import DATA_DIR
from .version import APP_VERSION, DB_SCHEMA_VERSION

DB_PATH = DATA_DIR / "app.db"
_LOCK = threading.RLock()


def _like_escape(text) -> str:
    x = str(text or "")
    return x.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _like_prefix(prefix) -> str:
    """SQL LIKE 前缀：转义 _ / % / \，配合 ESCAPE '\' 使用。"""
    return _like_escape(prefix) + "/%"
_conn = None


SCHEMA = """
CREATE TABLE IF NOT EXISTS download_tasks (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    kind          TEXT NOT NULL DEFAULT 'download',   -- download / upload
    drive         TEXT NOT NULL,
    file_id       TEXT NOT NULL,
    file_name     TEXT NOT NULL,
    file_size     INTEGER DEFAULT 0,
    target_dir    TEXT NOT NULL,
    status        TEXT NOT NULL DEFAULT 'pending',
    gid           TEXT,
    progress      REAL DEFAULT 0,
    speed         INTEGER DEFAULT 0,
    downloaded    INTEGER DEFAULT 0,
    error         TEXT,
    retry_count   INTEGER DEFAULT 0,
    created_at    REAL NOT NULL,
    started_at    REAL,
    finished_at   REAL,
    created_dirs  TEXT,  -- 本任务新建的目录（JSON 数组，用于清空时回收）
    queue_boost   INTEGER DEFAULT 0,  -- 低速重签后的一次性优先入队
    queue_deferred INTEGER DEFAULT 0, -- 低速降级：排到普通任务之后
    slow_resign_count INTEGER DEFAULT 0,  -- 已因低速重签次数
    slow_defer_count  INTEGER DEFAULT 0,  -- 已因低速降级次数
    slow_defer_at     REAL DEFAULT 0,     -- 上次低速降级时间
    scan_failed       TEXT DEFAULT '',    -- 扫描失败目录 JSON（挂在父任务下）
    scan_retry_count  INTEGER DEFAULT 0, -- 已补扫失败目录次数
    parent_task_id INTEGER,           -- 子任务所属顶层任务 id；顶层任务为 NULL
    queue_root    INTEGER,            -- 队列排序：顶层任务 id
    queue_key     TEXT,               -- 队列排序：预编码的树路径
    virtual       INTEGER DEFAULT 0,
    hold          INTEGER DEFAULT 0,  -- 添加任务 job 完成前不参与调度
    origin        TEXT DEFAULT ''     -- transfer=转存任务产生的隐藏下载
);
CREATE INDEX IF NOT EXISTS idx_dl_status ON download_tasks(status);
CREATE INDEX IF NOT EXISTS idx_dl_created ON download_tasks(created_at DESC);

CREATE TABLE IF NOT EXISTS app_settings (
    key   TEXT PRIMARY KEY,
    value TEXT
);

-- 一次下载请求 = 一个批次（保留源目录结构）

-- 批次内的每个文件（含相对路径）
CREATE TABLE IF NOT EXISTS download_files (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    parent_task_id INTEGER NOT NULL,   -- 所属的文件夹任务
    task_id        INTEGER,            -- 该文件自己的下载任务
    drive          TEXT NOT NULL,
    file_id        TEXT NOT NULL,
    rel_path       TEXT NOT NULL,
    file_name      TEXT NOT NULL,
    file_size      INTEGER DEFAULT 0,
    target_dir     TEXT NOT NULL,
    is_dir         INTEGER DEFAULT 0,
    status         TEXT DEFAULT 'pending',
    finished_at    REAL,
    UNIQUE(parent_task_id, rel_path)
);
CREATE INDEX IF NOT EXISTS idx_dlf_parent ON download_files(parent_task_id);
CREATE INDEX IF NOT EXISTS idx_dlf_task ON download_files(task_id);

-- 上传批次（P8）：一次上传请求 = 一批文件，保留源目录结构
CREATE TABLE IF NOT EXISTS upload_batches (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    drive         TEXT NOT NULL,
    base_dir      TEXT NOT NULL,        -- NAS 上的源目录
    target_id     TEXT NOT NULL,        -- 网盘目标目录 fid
    display_name  TEXT,                 -- 列表里显示的名字
    instant       INTEGER DEFAULT 1,    -- 1=允许秒传 0=强制实际上传
    total         INTEGER DEFAULT 0,
    created_at    REAL NOT NULL,
    hold          INTEGER DEFAULT 0    -- 添加任务 job 完成前不参与哈希/上传
);

CREATE TABLE IF NOT EXISTS upload_files (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id    INTEGER NOT NULL,
    task_id     INTEGER,
    drive       TEXT NOT NULL,
    rel_path    TEXT NOT NULL,        -- 相对源目录的路径
    local_path  TEXT NOT NULL,
    file_name   TEXT NOT NULL,
    file_size   INTEGER DEFAULT 0,
    remote_id   TEXT,                 -- 上传成功后的 fid
    status      TEXT NOT NULL DEFAULT 'pending',
    progress    REAL DEFAULT 0,
    hash_progress REAL DEFAULT 0,
    hash_speed  REAL DEFAULT 0,
    error       TEXT,
    mp_state    TEXT,
    is_dir      INTEGER DEFAULT 0,
    parent_rel  TEXT,
    virtual     INTEGER DEFAULT 0,
    probe_pending INTEGER DEFAULT 0,
    started_at REAL,
    active_since REAL,
    active_sec REAL DEFAULT 0,
    active_segments TEXT DEFAULT '',
    finished_at REAL,
    UNIQUE(batch_id, rel_path)
);
CREATE INDEX IF NOT EXISTS idx_uf_batch ON upload_files(batch_id);
CREATE INDEX IF NOT EXISTS idx_uf_task ON upload_files(task_id);

-- 上传任务主表：列表只查这张表；一个顶层文件夹/单文件/顶层空目录一条。
CREATE TABLE IF NOT EXISTS upload_tasks (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id    INTEGER NOT NULL,
    drive       TEXT,
    rel_path    TEXT NOT NULL,
    name        TEXT,
    is_dir      INTEGER DEFAULT 0,
    status      TEXT DEFAULT 'pending',
    progress    REAL DEFAULT 0,
    hash_progress REAL DEFAULT 0,
    hash_speed  REAL DEFAULT 0,
    hash_status TEXT,
    running_size INTEGER DEFAULT 0,
    error       TEXT,
    file_size   INTEGER DEFAULT 0,
    remote_id   TEXT,
    virtual     INTEGER DEFAULT 0,
    finished_at REAL,
    done_finished_at REAL,
    failed_finished_at REAL,
    c_files     INTEGER DEFAULT 0,
    c_done      INTEGER DEFAULT 0,
    c_failed    INTEGER DEFAULT 0,
    c_running   INTEGER DEFAULT 0,
    c_pending   INTEGER DEFAULT 0,
    c_paused    INTEGER DEFAULT 0,
    c_retrying  INTEGER DEFAULT 0,
    c_hashing   INTEGER DEFAULT 0,
    c_uploading INTEGER DEFAULT 0,
    done_size   INTEGER DEFAULT 0,
    failed_size INTEGER DEFAULT 0,
    running_have REAL DEFAULT 0,
    done_have REAL DEFAULT 0,
    failed_have  REAL DEFAULT 0,
    duration_sec REAL DEFAULT 0,
    started_at  REAL,
    created_at  REAL,
    updated_at  REAL,
    UNIQUE(batch_id, rel_path)
);
CREATE INDEX IF NOT EXISTS idx_ut_batch ON upload_tasks(batch_id);

-- 跨盘转存任务：文件管理器右键创建，全局串行执行
CREATE TABLE IF NOT EXISTS cross_tasks (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    name              TEXT NOT NULL,
    source_drive      TEXT NOT NULL,
    target_drive      TEXT NOT NULL,
    target_parent_id  TEXT DEFAULT '0',
    target_parent_path TEXT DEFAULT '',
    conflict          TEXT DEFAULT 'skip',
    is_dir            INTEGER DEFAULT 0,
    source_file_id    TEXT DEFAULT '',
    source_parent_path TEXT DEFAULT '',
    local_dir         TEXT DEFAULT '',
    scanned           INTEGER DEFAULT 0,
    status            TEXT DEFAULT 'pending',
    files_total       INTEGER DEFAULT 0,
    files_done        INTEGER DEFAULT 0,
    files_failed      INTEGER DEFAULT 0,
    files_skipped     INTEGER DEFAULT 0,
    total_size        INTEGER DEFAULT 0,
    done_size         INTEGER DEFAULT 0,
    speed             REAL DEFAULT 0,
    error             TEXT,
    created_at        REAL NOT NULL,
    updated_at        REAL NOT NULL,
    started_at        REAL,
    finished_at       REAL
);
CREATE INDEX IF NOT EXISTS idx_cross_tasks_status ON cross_tasks(status);

CREATE TABLE IF NOT EXISTS cross_files (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id        INTEGER NOT NULL,
    source_file_id TEXT DEFAULT '',
    parent_path    TEXT DEFAULT '',
    rel_path       TEXT DEFAULT '',
    name           TEXT NOT NULL,
    size           INTEGER DEFAULT 0,
    is_dir         INTEGER DEFAULT 0,
    md5            TEXT DEFAULT '',
    sha1           TEXT DEFAULT '',
    final_name     TEXT DEFAULT '',
    probed         INTEGER DEFAULT 0,
    files_total    INTEGER DEFAULT 0,
    files_done     INTEGER DEFAULT 0,
    files_failed   INTEGER DEFAULT 0,
    files_skipped  INTEGER DEFAULT 0,
    size_total     INTEGER DEFAULT 0,
    status         TEXT DEFAULT 'pending',
    mode           TEXT DEFAULT '',
    speed          REAL DEFAULT 0,
    progress       REAL DEFAULT 0,
    size_done      INTEGER DEFAULT 0,
    error          TEXT,
    target_file_id TEXT DEFAULT '',
    created_at     REAL,
    updated_at     REAL,
    finished_at    REAL
);
CREATE INDEX IF NOT EXISTS idx_cross_files_task ON cross_files(task_id);
CREATE INDEX IF NOT EXISTS idx_cross_files_status ON cross_files(status);

-- 上传目录分租统计：按当前子标签维护目录总大小，供列表/树直接读取
CREATE TABLE IF NOT EXISTS upload_dir_stats (
    batch_id     INTEGER NOT NULL,
    rel_path     TEXT NOT NULL,
    total_size   INTEGER DEFAULT 0,
    running_size INTEGER DEFAULT 0,
    done_size    INTEGER DEFAULT 0,
    failed_size  INTEGER DEFAULT 0,
    updated_at   REAL,
    PRIMARY KEY(batch_id, rel_path)
);
CREATE INDEX IF NOT EXISTS idx_uds_batch ON upload_dir_stats(batch_id);

-- 挂载点别名（只作用于挂载点这一层，不允许重名）
CREATE TABLE IF NOT EXISTS mount_aliases (
    path      TEXT PRIMARY KEY,
    alias     TEXT NOT NULL,
    alias_key TEXT NOT NULL,          -- lower(alias)，用于大小写不敏感的唯一性检查
    updated_at REAL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_mount_alias_key ON mount_aliases(alias_key);

-- 定时任务（P7）
CREATE TABLE IF NOT EXISTS scheduled_jobs (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    name          TEXT NOT NULL,
    drive         TEXT NOT NULL,
    job_type      TEXT NOT NULL DEFAULT 'share',  -- share / folder
    payload       TEXT NOT NULL,                  -- JSON：分享链接/提取码/目录/过滤/重命名
    interval_sec  INTEGER DEFAULT 0,              -- 0=仅手动
    enabled       INTEGER DEFAULT 1,
    status        TEXT NOT NULL DEFAULT 'idle',   -- idle / running / stopped
    fail_streak   INTEGER DEFAULT 0,              -- 连续失败次数
    last_run_at   REAL,
    next_run_at   REAL,
    last_error    TEXT,
    created_at    REAL NOT NULL
);

-- 运行历史（P7）
CREATE TABLE IF NOT EXISTS job_runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id      INTEGER NOT NULL,
    status      TEXT NOT NULL DEFAULT 'running',  -- running / done / failed
    started_at  REAL NOT NULL,
    finished_at REAL,
    total       INTEGER DEFAULT 0,
    saved       INTEGER DEFAULT 0,
    kept        INTEGER DEFAULT 0,
    error       TEXT
);
CREATE INDEX IF NOT EXISTS idx_runs_job ON job_runs(job_id, id DESC);

-- 电影任务：一次性转存（与剧集任务分表）
CREATE TABLE IF NOT EXISTS movie_tasks (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    name              TEXT NOT NULL,
    drive             TEXT NOT NULL,
    share_url         TEXT NOT NULL,
    share_code        TEXT DEFAULT '',
    cloud_parent_id   TEXT DEFAULT '0',
    cloud_parent_path TEXT DEFAULT '',
    target_folder     TEXT DEFAULT '',
    local_parent      TEXT DEFAULT '',
    download_local    INTEGER DEFAULT 1,
    save_mode         TEXT DEFAULT 'full',
    other_enabled     INTEGER DEFAULT 0,
    other_cloud_drive TEXT DEFAULT '',
    other_cloud_parent_id TEXT DEFAULT '0',
    other_cloud_parent_path TEXT DEFAULT '',
    other_save_mode   TEXT DEFAULT 'full',
    movie_files       TEXT DEFAULT '[]',
    media_library_guid TEXT DEFAULT '',
    media_library_name TEXT DEFAULT '',
    status            TEXT DEFAULT 'idle',
    last_run_at       REAL,
    last_finish_at    REAL,
    last_error        TEXT,
    last_error_kind   TEXT,
    created_at        REAL NOT NULL,
    updated_at        REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS movie_runs (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id        INTEGER NOT NULL,
    trigger        TEXT DEFAULT 'manual',
    status         TEXT DEFAULT 'running',
    started_at     REAL NOT NULL,
    finished_at    REAL,
    matched        INTEGER DEFAULT 0,
    saved          INTEGER DEFAULT 0,
    skipped        INTEGER DEFAULT 0,
    downloaded     INTEGER DEFAULT 0,
    download_tasks TEXT DEFAULT '',
    error          TEXT,
    error_kind     TEXT,
    media_status   TEXT DEFAULT '',
    media_error    TEXT DEFAULT '',
    cross_status   TEXT DEFAULT '',
    cross_error    TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS movie_logs (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id  INTEGER NOT NULL,
    task_id INTEGER NOT NULL,
    ts      REAL NOT NULL,
    level   TEXT DEFAULT 'info',
    step    TEXT DEFAULT '',
    message TEXT DEFAULT '',
    data    TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS movie_watch (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id        INTEGER NOT NULL,
    run_id         INTEGER NOT NULL,
    download_tasks TEXT DEFAULT '[]',
    local_target   TEXT DEFAULT '',
    media_guid     TEXT DEFAULT '',
    media_name     TEXT DEFAULT '',
    status         TEXT DEFAULT 'waiting',
    error          TEXT DEFAULT '',
    created_at     REAL NOT NULL,
    updated_at     REAL NOT NULL
);

-- 转存下载任务：分享链接 -> 云端目标文件夹 -> 本地目标文件夹
CREATE TABLE IF NOT EXISTS transfer_tasks (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    name              TEXT NOT NULL,
    drive             TEXT NOT NULL,
    share_url         TEXT NOT NULL,
    share_code        TEXT DEFAULT '',
    source_folder_id  TEXT DEFAULT '0',
    source_folder_name TEXT DEFAULT '',
    source_folder_path TEXT DEFAULT '',
    recursive         INTEGER DEFAULT 1,
    cloud_parent_id   TEXT DEFAULT '0',
    cloud_parent_path TEXT DEFAULT '',
    cloud_target_id   TEXT DEFAULT '',
    local_parent      TEXT DEFAULT '',
    download_local    INTEGER DEFAULT 1,
    save_mode         TEXT DEFAULT 'full',
    other_enabled     INTEGER DEFAULT 0,
    other_cloud_drive TEXT DEFAULT '',
    other_cloud_parent_id TEXT DEFAULT '0',
    other_cloud_parent_path TEXT DEFAULT '',
    other_save_mode   TEXT DEFAULT 'full',
    cloud_join_target INTEGER DEFAULT 1,
    local_join_target INTEGER DEFAULT 1,
    lang_folder_enabled INTEGER DEFAULT 0,
    lang_folder_name  TEXT DEFAULT '国语',
    season_folder_enabled INTEGER DEFAULT 0,
    season_folder_name TEXT DEFAULT 'S01',
    keep_langs        TEXT DEFAULT '',
    keep_ids          TEXT DEFAULT '[]',
    merge_versions    INTEGER DEFAULT 1,
    task_type         TEXT DEFAULT 'series',
    movie_files       TEXT DEFAULT '[]',
    parsed_once       INTEGER DEFAULT 0,
    unzip_enabled     INTEGER DEFAULT 0,
    unzip_password    TEXT DEFAULT '',
    target_folder     TEXT NOT NULL,
    filter_json       TEXT DEFAULT '{}',
    rename_rule       TEXT DEFAULT '',
    rename_repl       TEXT DEFAULT '',
    rename_full       INTEGER DEFAULT 0,
    rename_mode       TEXT DEFAULT 'smart',
    episode_regex     TEXT DEFAULT '',
    mapping           TEXT DEFAULT '',
    media_library_guid TEXT DEFAULT '',
    media_library_name TEXT DEFAULT '',
    cron              TEXT DEFAULT '',
    cron_enabled      INTEGER DEFAULT 1,
    last_cron_key     TEXT DEFAULT '',
    enabled           INTEGER DEFAULT 1,
    status            TEXT DEFAULT 'idle',
    queue_at          REAL DEFAULT 0,
    last_run_at       REAL,
    last_finish_at    REAL,
    last_error        TEXT,
    last_error_kind   TEXT,
    created_at        REAL NOT NULL,
    updated_at        REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tt_status ON transfer_tasks(status);

CREATE TABLE IF NOT EXISTS transfer_runs (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id       INTEGER NOT NULL,
    trigger       TEXT DEFAULT 'manual',
    status        TEXT DEFAULT 'running',
    started_at    REAL NOT NULL,
    finished_at   REAL,
    matched       INTEGER DEFAULT 0,
    saved         INTEGER DEFAULT 0,
    skipped       INTEGER DEFAULT 0,
    downloaded    INTEGER DEFAULT 0,
    download_tasks TEXT DEFAULT '',
    error         TEXT,
    error_kind    TEXT,
    media_status  TEXT DEFAULT '',
    media_error   TEXT DEFAULT '',
    cross_status  TEXT DEFAULT '',
    cross_error   TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_tr_task ON transfer_runs(task_id, id DESC);

CREATE TABLE IF NOT EXISTS transfer_logs (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id   INTEGER NOT NULL,
    task_id  INTEGER NOT NULL,
    ts       REAL NOT NULL,
    level    TEXT NOT NULL DEFAULT 'info',
    step     TEXT DEFAULT '',
    message  TEXT NOT NULL,
    data     TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_tl_run ON transfer_logs(run_id, id);
CREATE INDEX IF NOT EXISTS idx_tl_task ON transfer_logs(task_id, id DESC);

-- 音轨合并中心：本地多文件合成一条多音轨 MKV（视频/音频 c copy）
CREATE TABLE IF NOT EXISTS merge_tasks (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    name           TEXT NOT NULL DEFAULT '',
    files_json     TEXT NOT NULL DEFAULT '[]',
    tracks_json    TEXT NOT NULL DEFAULT '[]',
    output_path    TEXT NOT NULL DEFAULT '',
    picture_index  INTEGER DEFAULT 0,
    status         TEXT NOT NULL DEFAULT 'pending',
    progress       REAL DEFAULT 0,
    stage          TEXT DEFAULT '',
    message        TEXT DEFAULT '',
    log            TEXT DEFAULT '',
    duration       REAL DEFAULT 0,
    created_at     REAL NOT NULL,
    started_at     REAL,
    finished_at    REAL,
    batch_id       INTEGER DEFAULT 0,
    batch_order    INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_mt_status ON merge_tasks(status, id DESC);

-- 音轨合并中心：批量批次（一个主画面文件夹 + 多个副音轨文件夹）
CREATE TABLE IF NOT EXISTS merge_batches (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    name            TEXT NOT NULL DEFAULT '',
    picture_dir     TEXT NOT NULL DEFAULT '',
    sub_dirs_json   TEXT NOT NULL DEFAULT '[]',
    categories_json TEXT NOT NULL DEFAULT '[]',
    output_dir      TEXT NOT NULL DEFAULT '',
    ignore_mismatch INTEGER DEFAULT 0,
    created_at      REAL NOT NULL,
    finished_at     REAL
);
CREATE INDEX IF NOT EXISTS idx_mb_created ON merge_batches(id DESC);

-- 批次子任务列表投影表：只存列表展示字段，避免每次轮询解析大 JSON
CREATE TABLE IF NOT EXISTS merge_list_items (
    task_id     INTEGER PRIMARY KEY,
    batch_id    INTEGER NOT NULL DEFAULT 0,
    name        TEXT NOT NULL DEFAULT '',
    status      TEXT NOT NULL DEFAULT 'pending',
    progress    REAL DEFAULT 0,
    output_path TEXT NOT NULL DEFAULT '',
    seq         INTEGER DEFAULT 0,
    updated_at  REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_mli_batch ON merge_list_items(batch_id);

CREATE TABLE IF NOT EXISTS transfer_watch (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id       INTEGER NOT NULL,
    run_id        INTEGER NOT NULL,
    download_tasks TEXT DEFAULT '[]',
    local_target  TEXT DEFAULT '',
    media_guid    TEXT DEFAULT '',
    media_name    TEXT DEFAULT '',
    status        TEXT DEFAULT 'waiting',
    error         TEXT DEFAULT '',
    created_at    REAL NOT NULL,
    updated_at    REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tw_status ON transfer_watch(status, id);

-- 音轨合并：副任务向主任务提交的落盘清单（一主多副）
CREATE TABLE IF NOT EXISTS transfer_merge_subs (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    main_task_id  INTEGER NOT NULL,
    sub_task_id   INTEGER NOT NULL,
    sub_run_id    INTEGER NOT NULL DEFAULT 0,
    main_run_id   INTEGER NOT NULL DEFAULT 0,
    payload       TEXT DEFAULT '{}',
    status        TEXT DEFAULT 'submitted',
    merge_task_id INTEGER DEFAULT 0,
    created_at    REAL NOT NULL,
    updated_at    REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tms_main ON transfer_merge_subs(main_task_id, sub_task_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_tms_run ON transfer_merge_subs(main_run_id, status);

-- 音轨合并：主任务自己的副音轨来源（网盘链接 + 独立过滤/重命名配置）
CREATE TABLE IF NOT EXISTS transfer_merge_sources (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id           INTEGER NOT NULL,
    sort              INTEGER DEFAULT 0,
    drive             TEXT DEFAULT '',
    share_url         TEXT DEFAULT '',
    share_code        TEXT DEFAULT '',
    filter_json       TEXT DEFAULT '{}',
    rename_enabled    INTEGER DEFAULT 1,
    rename_mode       TEXT DEFAULT 'smart',
    rename_rule       TEXT DEFAULT '',
    rename_repl       TEXT DEFAULT '',
    rename_full       INTEGER DEFAULT 1,
    episode_regex     TEXT DEFAULT '',
    mapping           TEXT DEFAULT '',
    merge_versions    INTEGER DEFAULT 1,
    merge_pick        TEXT DEFAULT 'best',
    keep_langs        TEXT DEFAULT '[]',
    keep_ids          TEXT DEFAULT '[]',
    force_include_ids TEXT DEFAULT '[]',
    force_exclude_ids TEXT DEFAULT '[]',
    rename_overrides  TEXT DEFAULT '{}',
    created_at        REAL NOT NULL,
    updated_at        REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tmso_task ON transfer_merge_sources(task_id, sort, id);

-- 文件夹/子目录进度账本（建任务时的总大小、已完成但删了记录、已被“从未添加”删除）
CREATE TABLE IF NOT EXISTS folder_stats (
    task_id             INTEGER NOT NULL,   -- 顶层文件夹任务 id
    rel_dir             TEXT NOT NULL,      -- 相对顶层文件夹的目录路径，'' = 根
    total_size          INTEGER DEFAULT 0,  -- 建任务时该目录下所有文件总大小
    done_deleted_bytes  INTEGER DEFAULT 0,  -- 已完成、但记录被删除的字节（保留计入）
    removed_size        INTEGER DEFAULT 0,  -- 被“从未添加”删除的大小
    PRIMARY KEY (task_id, rel_dir)
);

-- 目录状态计数（颜色/状态增量账本）
CREATE TABLE IF NOT EXISTS folder_status (
    task_id      INTEGER NOT NULL,
    rel_dir      TEXT NOT NULL,
    parent_rel   TEXT NOT NULL DEFAULT '',
    c_running    INTEGER DEFAULT 0,
    c_queueing   INTEGER DEFAULT 0,
    c_pending    INTEGER DEFAULT 0,
    c_paused     INTEGER DEFAULT 0,
    c_retrying   INTEGER DEFAULT 0,
    c_done       INTEGER DEFAULT 0,
    c_failed     INTEGER DEFAULT 0,
    total_size   INTEGER DEFAULT 0,
    size_failed  INTEGER DEFAULT 0,
    dl_done      INTEGER DEFAULT 0,
    dl_failed    INTEGER DEFAULT 0,
    dl_running   INTEGER DEFAULT 0,
    dl_queueing  INTEGER DEFAULT 0,
    dl_pending   INTEGER DEFAULT 0,
    dl_paused    INTEGER DEFAULT 0,
    dl_retrying  INTEGER DEFAULT 0,
    PRIMARY KEY (task_id, rel_dir)
);
CREATE INDEX IF NOT EXISTS idx_fs_parent ON folder_status(task_id, parent_rel);

CREATE TABLE IF NOT EXISTS search_invalid (
    url        TEXT PRIMARY KEY,
    created_at REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_search_invalid_at ON search_invalid(created_at);
CREATE TABLE IF NOT EXISTS ui_name_history (
    kind    TEXT NOT NULL,
    value   TEXT NOT NULL,
    used_at REAL NOT NULL DEFAULT 0,
    hits    INTEGER DEFAULT 0,
    PRIMARY KEY (kind, value)
);
CREATE INDEX IF NOT EXISTS idx_unh_kind_at ON ui_name_history(kind, used_at);
CREATE TABLE IF NOT EXISTS relay_links (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    url_key    TEXT NOT NULL UNIQUE,
    url        TEXT NOT NULL,
    title      TEXT NOT NULL DEFAULT '',
    platform   TEXT NOT NULL DEFAULT '',
    password   TEXT DEFAULT '',
    batch_date TEXT NOT NULL DEFAULT '',
    fetched_at REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_relay_title ON relay_links(title);
CREATE INDEX IF NOT EXISTS idx_relay_platform ON relay_links(platform);
CREATE TABLE IF NOT EXISTS relay_state (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL DEFAULT ''
);
-- FlowUs 资源站（新短链，与旧印象笔记资源站并存，显示来源同为「资源站」）
CREATE TABLE IF NOT EXISTS flowus_links (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    url_key    TEXT NOT NULL UNIQUE,
    url        TEXT NOT NULL,
    title      TEXT NOT NULL DEFAULT '',
    platform   TEXT NOT NULL DEFAULT '',
    password   TEXT DEFAULT '',
    batch_date TEXT NOT NULL DEFAULT '',
    fetched_at REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_flowus_title ON flowus_links(title);
CREATE INDEX IF NOT EXISTS idx_flowus_platform ON flowus_links(platform);
CREATE TABLE IF NOT EXISTS flowus_state (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL DEFAULT ''
);
-- 电影云集（link3 短链 -> 腾讯文档资源表）
CREATE TABLE IF NOT EXISTS dyyj_links (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    url_key    TEXT NOT NULL UNIQUE,
    url        TEXT NOT NULL,
    title      TEXT NOT NULL DEFAULT '',
    platform   TEXT NOT NULL DEFAULT '',
    password   TEXT DEFAULT '',
    category   TEXT NOT NULL DEFAULT '',
    genre      TEXT NOT NULL DEFAULT '',
    region     TEXT NOT NULL DEFAULT '',
    year       TEXT NOT NULL DEFAULT '',
    status     TEXT NOT NULL DEFAULT '',
    batch_date TEXT NOT NULL DEFAULT '',
    fetched_at REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_dyyj_title ON dyyj_links(title);
CREATE INDEX IF NOT EXISTS idx_dyyj_platform ON dyyj_links(platform);
CREATE TABLE IF NOT EXISTS dyyj_state (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL DEFAULT ''
);
-- Github 资源导航（scenlinx/pan-resources 的 Markdown 分类文档）
CREATE TABLE IF NOT EXISTS panres_links (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    url_key    TEXT NOT NULL UNIQUE,
    url        TEXT NOT NULL,
    title      TEXT NOT NULL DEFAULT '',
    platform   TEXT NOT NULL DEFAULT '',
    password   TEXT DEFAULT '',
    category   TEXT NOT NULL DEFAULT '',
    item_time  TEXT NOT NULL DEFAULT '',
    batch_date TEXT NOT NULL DEFAULT '',
    fetched_at REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_panres_title ON panres_links(title);
CREATE INDEX IF NOT EXISTS idx_panres_platform ON panres_links(platform);
CREATE TABLE IF NOT EXISTS panres_state (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL DEFAULT ''
);
-- 盘子影视（公开 Telegram 频道 t.me/s/Panzi88com，与「盘子🎦影视库」同源）
CREATE TABLE IF NOT EXISTS panzi_links (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    url_key     TEXT NOT NULL UNIQUE,
    url         TEXT NOT NULL,
    title       TEXT NOT NULL DEFAULT '',
    platform    TEXT NOT NULL DEFAULT '',
    password    TEXT DEFAULT '',
    category    TEXT NOT NULL DEFAULT '',
    update_text TEXT NOT NULL DEFAULT '',
    rate        TEXT NOT NULL DEFAULT '',
    item_time   TEXT NOT NULL DEFAULT '',
    msg_id      INTEGER NOT NULL DEFAULT 0,
    batch_date  TEXT NOT NULL DEFAULT '',
    fetched_at  REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_panzi_title ON panzi_links(title);
CREATE INDEX IF NOT EXISTS idx_panzi_platform ON panzi_links(platform);
CREATE TABLE IF NOT EXISTS panzi_state (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL DEFAULT ''
);

-- ===== 视频站任务（来源=视频站，与转存任务中心的 movie_tasks 分表） =====
CREATE TABLE IF NOT EXISTS caiji_tasks (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    name              TEXT NOT NULL,
    kind              TEXT DEFAULT 'movie',        -- movie | series
    site_id           TEXT DEFAULT '',
    site_name         TEXT DEFAULT '',
    vod_id            TEXT DEFAULT '',
    line_name         TEXT DEFAULT '',
    episodes          TEXT DEFAULT '[]',           -- [{name,url,index}]
    start_index       INTEGER DEFAULT 1,
    total_eps         INTEGER DEFAULT 0,
    save_mode         TEXT DEFAULT 'local',        -- local | cloud
    local_dir         TEXT DEFAULT '',
    drive             TEXT DEFAULT '',
    cloud_parent_id   TEXT DEFAULT '0',
    cloud_parent_path TEXT DEFAULT '',
    schedule          TEXT DEFAULT '',             -- 每日定时 HH:MM，空=不定时
    status            TEXT DEFAULT 'idle',         -- idle|running|done|failed|stopped
    done_eps          INTEGER DEFAULT 0,
    done_list         TEXT DEFAULT '[]',
    failed_eps        TEXT DEFAULT '[]',
    last_check_at     REAL,
    last_schedule_date TEXT DEFAULT '',
    last_ep_count     INTEGER DEFAULT 0,
    last_run_at       REAL,
    last_finish_at    REAL,
    last_error        TEXT,
    created_at        REAL NOT NULL,
    updated_at        REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS caiji_runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id     INTEGER NOT NULL,
    trigger     TEXT DEFAULT 'manual',
    status      TEXT DEFAULT 'running',            -- running|done|failed|stopped
    started_at  REAL NOT NULL,
    finished_at REAL,
    done        INTEGER DEFAULT 0,
    failed      INTEGER DEFAULT 0,
    total       INTEGER DEFAULT 0,
    error       TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS caiji_logs (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id  INTEGER NOT NULL,
    task_id INTEGER NOT NULL,
    ts      REAL NOT NULL,
    level   TEXT DEFAULT 'info',
    step    TEXT DEFAULT '',
    message TEXT DEFAULT '',
    data    TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_caiji_runs_task ON caiji_runs(task_id);
CREATE INDEX IF NOT EXISTS idx_caiji_logs_run ON caiji_logs(run_id);

-- ===== 刮削中心（独立功能，手动刮削/整理，不与其他任务联动） =====
CREATE TABLE IF NOT EXISTS scrape_tasks (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    name          TEXT NOT NULL DEFAULT '',
    source_type   TEXT DEFAULT 'local',          -- local | cloud
    drive         TEXT DEFAULT '',
    source_id     TEXT DEFAULT '0',              -- 网盘目录 id
    source_path   TEXT DEFAULT '',               -- 本地绝对路径 / 网盘路径
    kind          TEXT DEFAULT 'auto',           -- movie | tv | auto
    category      TEXT DEFAULT 'tv',             -- movie | tv | anime | variety
    status        TEXT DEFAULT 'pending',        -- pending|scanning|running|done|paused|cancelled|failed
    overwrite     INTEGER DEFAULT 1,             -- 1=每次用最新数据覆盖
    include_thumb INTEGER DEFAULT 0,             -- 是否生成每集缩略图
    auto_rename   INTEGER DEFAULT 0,             -- 刮削完成后是否按模板整理
    items_total   INTEGER DEFAULT 0,
    items_done    INTEGER DEFAULT 0,
    items_failed  INTEGER DEFAULT 0,
    created_at    REAL NOT NULL,
    updated_at    REAL NOT NULL,
    scanned_at    REAL,
    error         TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS scrape_items (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id       INTEGER NOT NULL,
    kind          TEXT DEFAULT 'movie',          -- movie | tv
    path          TEXT DEFAULT '',               -- 本地路径 / 网盘路径（作品根）
    file_id       TEXT DEFAULT '',               -- 电影＝视频文件 id，剧集＝目录 id
    parent_id     TEXT DEFAULT '',               -- 网盘作品所在目录 id（电影写 NFO/海报用）
    name          TEXT DEFAULT '',               -- 识别出的片名/剧名
    year          TEXT DEFAULT '',
    season_count  INTEGER DEFAULT 0,
    episode_count INTEGER DEFAULT 0,
    seasons_json  TEXT DEFAULT '[]',             -- 扫描出的季/集结构
    group_name    TEXT DEFAULT '',               -- 大 IP 分组（七龙珠/盗墓笔记…）
    variant       TEXT DEFAULT '',               -- 语种/版本目录的相对路径（如 疯狂动物城/国语）
    season_split  INTEGER DEFAULT 0,             -- 1=分季刮削开关打开
    season_sources_json TEXT DEFAULT '{}',       -- 分季来源："{本地季号}": {tmdb_id,tmdb_season,...}
    match_status  TEXT DEFAULT 'pending',        -- pending|bound
    tmdb_id       INTEGER DEFAULT 0,
    tmdb_kind     TEXT DEFAULT '',
    tmdb_title    TEXT DEFAULT '',
    tmdb_year     TEXT DEFAULT '',
    meta_json     TEXT DEFAULT '',
    poster_url    TEXT DEFAULT '',
    status        TEXT DEFAULT 'pending',        -- pending|running|done|failed
    generated     INTEGER DEFAULT 0,
    failed        INTEGER DEFAULT 0,
    error         TEXT DEFAULT '',
    organized     INTEGER DEFAULT 0,             -- 1=本次任务已完成整理（暂停/继续时不重复整理）
    sort          INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS scrape_logs (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER NOT NULL,
    item_id INTEGER DEFAULT 0,
    ts      REAL NOT NULL,
    level   TEXT DEFAULT 'info',
    step    TEXT DEFAULT '',
    message TEXT DEFAULT '',
    resolved INTEGER DEFAULT 0     -- 1=重试成功后已修复的旧失败日志（仍保留，前端显示绿色）
);
CREATE INDEX IF NOT EXISTS idx_scrape_items_task ON scrape_items(task_id);
CREATE INDEX IF NOT EXISTS idx_scrape_logs_task ON scrape_logs(task_id);
CREATE TABLE IF NOT EXISTS scrape_renames (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id   INTEGER NOT NULL,
    item_id   INTEGER NOT NULL,
    action    TEXT DEFAULT 'rename',   -- mkdir|move|rename|rmdir
    src       TEXT DEFAULT '',
    dst       TEXT DEFAULT '',
    status    TEXT DEFAULT 'pending',  -- done|failed|skipped
    error     TEXT DEFAULT '',
    ts        REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_scrape_renames_item ON scrape_renames(item_id);

-- 刮削生成记录：按作品/季/集记录已生成的文件（重启后可续跑、运行页显示进度）
CREATE TABLE IF NOT EXISTS scrape_files (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER NOT NULL,
    item_id INTEGER NOT NULL,
    season  INTEGER DEFAULT 0,      -- -1 = 作品级，0 = 第0季
    episode INTEGER DEFAULT 0,      -- 0 = 季/作品级
    kind    TEXT DEFAULT '',        -- tvshow-nfo|poster|fanart|season-nfo|season-poster|episode-nfo|thumb|
    name    TEXT DEFAULT '',
    status  TEXT DEFAULT 'ok',      -- ok|failed
    error   TEXT DEFAULT '',
    ts      REAL NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_scrape_files_key
    ON scrape_files(item_id, season, episode, kind);
CREATE INDEX IF NOT EXISTS idx_scrape_files_task ON scrape_files(task_id, item_id);

-- 整理预览计划：一次刮削一份，执行/关闭后删除（避免重复请求 TMDB 卡顿）
CREATE TABLE IF NOT EXISTS scrape_rename_plans (
    token       TEXT PRIMARY KEY,
    task_id     INTEGER DEFAULT 0,
    source_type TEXT DEFAULT 'local',
    payload     TEXT DEFAULT '',
    created_at  REAL NOT NULL
);

-- 刮削向导草稿：第 1-4 步的进度与匹配数据，只保留一份；
-- 开始刮削或更换来源/目录/类别后删除，刷新/重启可恢复
CREATE TABLE IF NOT EXISTS scrape_draft (
    key        TEXT PRIMARY KEY,
    payload    TEXT NOT NULL,
    updated_at REAL NOT NULL
);

-- 匹配阶段的元信息：预览、编辑、刮削共用；任务完成/删除后清除
CREATE TABLE IF NOT EXISTS scrape_meta (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    source_type   TEXT DEFAULT 'local',          -- local | cloud
    drive         TEXT DEFAULT '',
    source_id     TEXT DEFAULT '0',
    path          TEXT NOT NULL,                 -- 作品路径（电影视频 / 剧集根目录）
    kind          TEXT DEFAULT 'movie',          -- movie | tv
    tmdb_id       INTEGER DEFAULT 0,
    tmdb_kind     TEXT DEFAULT '',
    name          TEXT DEFAULT '',
    year          TEXT DEFAULT '',
    meta_json     TEXT DEFAULT '{}',             -- NFO 主信息 + TMDB 原始路径
    seasons_json  TEXT DEFAULT '{}',             -- 季："{tmdb季号}": {title,plot,poster_path,...}
    episodes_json TEXT DEFAULT '{}',             -- 集："{tmdb季号}:{集号}": {title,plot,aired,...}
    season_split  INTEGER DEFAULT 0,             -- 1=这部作品按季分开刮削
    season_sources_json TEXT DEFAULT '{}',       -- 分季来源："{本地季号}": {tmdb_id,tmdb_season,季/集快照}
    episode_sources_json TEXT DEFAULT '{}',      -- S00 单集电影来源："{本地季号}:{集号}": 电影元信息快照
    override_json TEXT DEFAULT '{}',             -- 用户编辑/海报来源（沿用 override 结构）
    created_at    REAL NOT NULL DEFAULT 0,
    updated_at    REAL NOT NULL DEFAULT 0
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_scrape_meta_key
    ON scrape_meta(source_type, drive, source_id, path);

-- 手动编辑过的集：按 TMDB 作品全局标记；刮削/追溯命中即跳过，不读 NFO
CREATE TABLE IF NOT EXISTS scrape_manual_marks (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    tmdb_id    INTEGER NOT NULL,
    meta_id    INTEGER DEFAULT 0,
    season     INTEGER NOT NULL,
    episode    INTEGER NOT NULL,
    source     TEXT DEFAULT '',
    created_at REAL NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL DEFAULT 0
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_scrape_manual_marks_key
    ON scrape_manual_marks(tmdb_id, meta_id, season, episode);

-- 应用/数据库结构版本（单行）
CREATE TABLE IF NOT EXISTS version (
    id             INTEGER PRIMARY KEY CHECK (id = 1),
    schema_version INTEGER NOT NULL,
    app_version    TEXT NOT NULL,
    updated_at     REAL NOT NULL
);

"""


def get_conn():
    global _conn
    with _LOCK:
        if _conn is None:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            _conn = sqlite3.connect(str(DB_PATH), check_same_thread=False,
                                    timeout=30.0)   # 撞锁时最多等 30 秒
            _conn.row_factory = sqlite3.Row
            # WAL：读不阻塞写、写不阻塞读，避免"database table is locked"
            try:
                _conn.execute("PRAGMA journal_mode=WAL")
                _conn.execute("PRAGMA busy_timeout=30000")
                _conn.execute("PRAGMA synchronous=NORMAL")
            except Exception:
                pass
            _conn.executescript(SCHEMA)
            # v1792：input_history 曾用「页面加载序号」当无 id 输入框的历史 key
            # （ui:anon1、anon2…），刷新后序号重排，同一个 key 落到别的输入框，
            # 历史互相串。这批记录没有归属，启动时清掉。
            try:
                _conn.execute("DELETE FROM ui_name_history WHERE kind GLOB 'ui:anon*'")
            except Exception:
                pass
            try:
                cols = {r[1] for r in _conn.execute("PRAGMA table_info(download_files)" )}
                if "status" not in cols:
                    _conn.execute("ALTER TABLE download_files ADD COLUMN status TEXT DEFAULT 'pending'")
                    _conn.execute("UPDATE download_files SET status='done' WHERE is_dir=1")
            except Exception:
                pass
            _conn.commit()
        return _conn


_MIGRATIONS = [
    ("download_tasks", "kind", "TEXT NOT NULL DEFAULT 'download'"),
    ("download_tasks", "created_dirs", "TEXT"),
    ("download_tasks", "link_retry", "INTEGER DEFAULT 0"),   # 直链失效换链次数
    ("download_files", "is_dir", "INTEGER DEFAULT 0"),      # 1=空目录占位条目
    ("download_files", "parent_task_id", "INTEGER"),      # 所属父任务（新模型）
    ("download_files", "finished_at", "REAL"),
    ("download_tasks", "is_dir", "INTEGER DEFAULT 0"),      # 1=建目录任务
    ("download_tasks", "pause_reason", "TEXT"),             # user / concurrency
    ("download_tasks", "queue_boost", "INTEGER DEFAULT 0"),
    ("download_tasks", "queue_deferred", "INTEGER DEFAULT 0"),
    ("download_tasks", "slow_resign_count", "INTEGER DEFAULT 0"),
    ("download_tasks", "slow_defer_count", "INTEGER DEFAULT 0"),
    ("download_tasks", "slow_defer_at", "REAL DEFAULT 0"),
    ("download_tasks", "scan_failed", "TEXT DEFAULT ''"),
    ("download_tasks", "scan_retry_count", "INTEGER DEFAULT 0"),
    ("download_tasks", "parent_task_id", "INTEGER"),
    ("download_tasks", "queue_root", "INTEGER"),
    ("download_tasks", "queue_key", "TEXT"),
    ("download_tasks", "virtual", "INTEGER DEFAULT 0"),
    ("download_tasks", "hold", "INTEGER DEFAULT 0"),
    ("folder_status", "total_size", "INTEGER DEFAULT 0"),
    ("folder_status", "size_failed", "INTEGER DEFAULT 0"),
    ("folder_status", "dl_done", "INTEGER DEFAULT 0"),
    ("folder_status", "dl_failed", "INTEGER DEFAULT 0"),
    ("folder_status", "dl_running", "INTEGER DEFAULT 0"),
    ("folder_status", "dl_queueing", "INTEGER DEFAULT 0"),
    ("folder_status", "dl_pending", "INTEGER DEFAULT 0"),
    ("folder_status", "dl_paused", "INTEGER DEFAULT 0"),
    ("folder_status", "dl_retrying", "INTEGER DEFAULT 0"),
    ("upload_files", "remote_parent", "TEXT"),
    ("upload_files", "hash_status", "TEXT"),          # null / hashing / hashed / failed
    ("upload_files", "hash_progress", "REAL DEFAULT 0"),
    ("upload_files", "hash_speed", "REAL DEFAULT 0"),
    ("upload_files", "hash_md5", "TEXT"),
    ("upload_files", "hash_sha1", "TEXT"),
    ("upload_files", "hash_error", "TEXT"),
    ("upload_files", "updated_at", "REAL"),
    ("upload_files", "mp_state", "TEXT"),   # 夸克 OSS multipart 未完成状态（JSON）
    ("upload_files", "is_dir", "INTEGER DEFAULT 0"),
    ("upload_files", "parent_rel", "TEXT"),
    ("upload_files", "virtual", "INTEGER DEFAULT 0"),
    ("upload_files", "probe_pending", "INTEGER DEFAULT 0"),
    ("upload_files", "started_at", "REAL"),
    ("upload_files", "active_since", "REAL"),
    ("upload_files", "active_sec", "REAL DEFAULT 0"),
    ("upload_files", "active_segments", "TEXT DEFAULT ''"),
    ("upload_files", "finished_at", "REAL"),
    ("upload_tasks", "hash_progress", "REAL DEFAULT 0"),
    ("upload_tasks", "hash_speed", "REAL DEFAULT 0"),
    ("upload_tasks", "hash_status", "TEXT"),
    ("upload_tasks", "running_size", "INTEGER DEFAULT 0"),
    ("upload_tasks", "finished_at", "REAL"),
    ("upload_tasks", "c_uploading", "INTEGER DEFAULT 0"),
    ("upload_tasks", "failed_have", "REAL DEFAULT 0"),
    ("upload_tasks", "running_have", "REAL DEFAULT 0"),
    ("upload_tasks", "done_have", "REAL DEFAULT 0"),
    ("caiji_tasks", "last_schedule_date", "TEXT DEFAULT ''"),
    ("upload_tasks", "failed_size", "INTEGER DEFAULT 0"),
    ("upload_tasks", "done_size", "INTEGER DEFAULT 0"),
    ("upload_tasks", "c_hashing", "INTEGER DEFAULT 0"),
    ("upload_tasks", "c_retrying", "INTEGER DEFAULT 0"),
    ("upload_batches", "hold", "INTEGER DEFAULT 0"),
    ("upload_tasks", "c_paused", "INTEGER DEFAULT 0"),
    ("upload_tasks", "c_pending", "INTEGER DEFAULT 0"),
    ("upload_tasks", "c_running", "INTEGER DEFAULT 0"),
    ("upload_tasks", "c_failed", "INTEGER DEFAULT 0"),
    ("upload_tasks", "c_done", "INTEGER DEFAULT 0"),
    ("upload_tasks", "c_files", "INTEGER DEFAULT 0"),
    ("upload_tasks", "failed_finished_at", "REAL"),
    ("upload_tasks", "done_finished_at", "REAL"),
    ("upload_tasks", "duration_sec", "REAL DEFAULT 0"),
    ("upload_tasks", "started_at", "REAL"),
    ("upload_batches", "display_name", "TEXT"),
    ("upload_batches", "instant", "INTEGER DEFAULT 1"),
    ("transfer_tasks", "cron", "TEXT DEFAULT ''"),
    ("transfer_tasks", "cron_enabled", "INTEGER DEFAULT 1"),
    ("transfer_tasks", "source_folder_path", "TEXT DEFAULT ''"),
    ("transfer_tasks", "last_cron_key", "TEXT DEFAULT ''"),
    ("transfer_tasks", "mapping", "TEXT DEFAULT ''"),
    ("transfer_tasks", "download_local", "INTEGER DEFAULT 1"),
    ("transfer_tasks", "save_mode", "TEXT DEFAULT 'full'"),
    ("transfer_tasks", "cloud_join_target", "INTEGER DEFAULT 1"),
    ("transfer_tasks", "local_join_target", "INTEGER DEFAULT 1"),
    ("transfer_tasks", "lang_folder_enabled", "INTEGER DEFAULT 0"),
    ("transfer_tasks", "lang_folder_name", "TEXT DEFAULT '国语'"),
    ("transfer_tasks", "season_folder_enabled", "INTEGER DEFAULT 0"),
    ("transfer_tasks", "season_folder_name", "TEXT DEFAULT 'S01'"),
    ("transfer_tasks", "rename_mode", "TEXT DEFAULT 'smart'"),
    ("transfer_tasks", "task_type", "TEXT DEFAULT 'series'"),
    ("transfer_tasks", "movie_files", "TEXT DEFAULT '[]'"),
    ("transfer_tasks", "parsed_once", "INTEGER DEFAULT 0"),
    ("transfer_tasks", "unzip_enabled", "INTEGER DEFAULT 0"),
    ("transfer_tasks", "unzip_password", "TEXT DEFAULT ''"),
    ("transfer_tasks", "keep_langs", "TEXT DEFAULT ''"),
    ("transfer_tasks", "keep_ids", "TEXT DEFAULT '[]'"),
    ("transfer_tasks", "merge_versions", "INTEGER DEFAULT 1"),
    ("transfer_tasks", "force_include_ids", "TEXT DEFAULT '[]'"),
    ("transfer_tasks", "force_exclude_ids", "TEXT DEFAULT '[]'"),
    ("transfer_tasks", "rename_overrides", "TEXT DEFAULT '{}'"),
    ("transfer_tasks", "merge_pick", "TEXT DEFAULT 'best'"),
    ("transfer_tasks", "queue_at", "REAL DEFAULT 0"),
    ("download_tasks", "origin", "TEXT DEFAULT ''"),
    # 视频站任务：过滤 / 重命名 / 媒体库刷新
    ("caiji_tasks", "filter_json", "TEXT DEFAULT '{}'"),
    ("caiji_tasks", "rename_rule", "TEXT DEFAULT ''"),
    ("caiji_tasks", "rename_repl", "TEXT DEFAULT ''"),
    ("caiji_tasks", "rename_full", "INTEGER DEFAULT 0"),
    ("caiji_tasks", "media_library_guid", "TEXT DEFAULT ''"),
    ("caiji_tasks", "media_library_name", "TEXT DEFAULT ''"),
    # 跨盘转存：任务转存到另一个网盘的目标
    ("transfer_tasks", "other_enabled", "INTEGER DEFAULT 0"),
    ("transfer_tasks", "other_cloud_drive", "TEXT DEFAULT ''"),
    ("transfer_tasks", "other_cloud_parent_id", "TEXT DEFAULT '0'"),
    ("transfer_tasks", "other_cloud_parent_path", "TEXT DEFAULT ''"),
    ("transfer_tasks", "other_save_mode", "TEXT DEFAULT 'full'"),
    ("movie_tasks", "other_enabled", "INTEGER DEFAULT 0"),
    ("movie_tasks", "other_cloud_drive", "TEXT DEFAULT ''"),
    ("movie_tasks", "other_cloud_parent_id", "TEXT DEFAULT '0'"),
    ("movie_tasks", "other_cloud_parent_path", "TEXT DEFAULT ''"),
    ("movie_tasks", "other_save_mode", "TEXT DEFAULT 'full'"),
    ("transfer_runs", "cross_status", "TEXT DEFAULT ''"),
    ("transfer_runs", "cross_error", "TEXT DEFAULT ''"),
    ("movie_runs", "cross_status", "TEXT DEFAULT ''"),
    ("movie_runs", "cross_error", "TEXT DEFAULT ''"),
    ("cross_tasks", "source_file_id", "TEXT DEFAULT ''"),
    ("cross_tasks", "source_parent_path", "TEXT DEFAULT ''"),
    ("cross_tasks", "local_dir", "TEXT DEFAULT ''"),
    ("cross_tasks", "scanned", "INTEGER DEFAULT 0"),
    ("cross_tasks", "instant_ok", "INTEGER DEFAULT 1"),
    ("transfer_tasks", "other_instant_ok", "INTEGER DEFAULT 1"),
    ("cross_files", "parent_path", "TEXT DEFAULT ''"),
    ("cross_files", "files_total", "INTEGER DEFAULT 0"),
    ("cross_files", "files_done", "INTEGER DEFAULT 0"),
    ("cross_files", "files_failed", "INTEGER DEFAULT 0"),
    ("cross_files", "files_skipped", "INTEGER DEFAULT 0"),
    ("cross_files", "size_total", "INTEGER DEFAULT 0"),
    ("cross_files", "final_name", "TEXT DEFAULT ''"),
    ("cross_files", "probed", "INTEGER DEFAULT 0"),
    # 刮削中心：类别 / 刮削后自动整理
    ("scrape_tasks", "category", "TEXT DEFAULT 'tv'"),
    ("scrape_tasks", "auto_rename", "INTEGER DEFAULT 0"),
    # 刮削中心：重试成功后标记旧的失败日志为已修复（保留显示，前端变绿）
    ("scrape_logs", "resolved", "INTEGER DEFAULT 0"),
    # 刮削中心：本次任务使用的整理计划 token
    ("scrape_tasks", "plan_token", "TEXT DEFAULT ''"),
    # 刮削中心：作品所属大 IP 分组
    ("scrape_items", "group_name", "TEXT DEFAULT ''"),
    ("scrape_items", "variant", "TEXT DEFAULT ''"),
    # 刮削中心：用户手动编辑的 NFO/海报覆盖
    ("scrape_items", "override_json", "TEXT DEFAULT ''"),
    # 刮削中心：匹配元信息表 id（任务完成/删除时清理对应记录）
    ("scrape_items", "meta_id", "INTEGER DEFAULT 0"),
    # 刮削中心：分季刮削（开关 + 各季独立 TMDB 来源）
    ("scrape_items", "season_split", "INTEGER DEFAULT 0"),
    ("scrape_items", "season_sources_json", "TEXT DEFAULT '{}'"),
    ("scrape_meta", "season_split", "INTEGER DEFAULT 0"),
    ("scrape_meta", "season_sources_json", "TEXT DEFAULT '{}'"),
    # 刮削中心：S00 特别篇逐集按 TMDB 电影匹配
    ("scrape_meta", "episode_sources_json", "TEXT DEFAULT '{}'"),
    # 刮削中心：同一作品多条 TMDB 搜索结果各自保存的编辑（{tmdb_id: override}）
    ("scrape_meta", "variants_json", "TEXT DEFAULT '{}'"),
    # 刮削中心：匹配阶段把图片缓存到本地（images_json 记录相对路径）
    ("scrape_meta", "images_json", "TEXT DEFAULT '{}'"),
    ("scrape_meta", "images_updated_at", "REAL DEFAULT 0"),
    # 刮削中心：已匹配/已编辑，自动流程不再用 TMDB 覆盖
    ("scrape_meta", "locked", "INTEGER DEFAULT 0"),
    # 刮削中心：作品改名/移动历史，重新扫描时据此迁移编辑
    ("scrape_meta", "path_history", "TEXT DEFAULT '[]'"),
    # 转存/电影任务：匹配元信息表 id（编辑元信息用）
    ("transfer_tasks", "scrape_meta_id", "INTEGER DEFAULT 0"),
    ("movie_tasks", "scrape_meta_id", "INTEGER DEFAULT 0"),
    # 转存/电影任务：完成后自动刮削
    ("transfer_tasks", "scrape_enabled", "INTEGER DEFAULT 0"),
    ("transfer_tasks", "scrape_category", "TEXT DEFAULT ''"),
    ("transfer_tasks", "scrape_tmdb_id", "INTEGER DEFAULT 0"),
    ("transfer_tasks", "scrape_tmdb_kind", "TEXT DEFAULT ''"),
    ("transfer_tasks", "scrape_tmdb_title", "TEXT DEFAULT ''"),
    ("transfer_tasks", "scrape_tmdb_year", "TEXT DEFAULT ''"),
    ("transfer_tasks", "scrape_tmdb_poster", "TEXT DEFAULT ''"),
    ("transfer_tasks", "scrape_overwrite", "INTEGER DEFAULT 1"),
    ("transfer_tasks", "scrape_thumb", "INTEGER DEFAULT 1"),
    ("transfer_tasks", "scrape_trace", "INTEGER DEFAULT 0"),
    ("transfer_tasks", "scrape_trace_count", "INTEGER DEFAULT 10"),
    # 转存任务自动刮削：指定匹配 TMDB 第几季（-1=自动按文件名/目录）
    ("transfer_tasks", "scrape_season", "INTEGER DEFAULT -1"),
    ("movie_tasks", "scrape_enabled", "INTEGER DEFAULT 0"),
    ("movie_tasks", "scrape_category", "TEXT DEFAULT ''"),
    ("movie_tasks", "scrape_tmdb_id", "INTEGER DEFAULT 0"),
    ("movie_tasks", "scrape_tmdb_kind", "TEXT DEFAULT ''"),
    ("movie_tasks", "scrape_tmdb_title", "TEXT DEFAULT ''"),
    ("movie_tasks", "scrape_tmdb_year", "TEXT DEFAULT ''"),
    ("movie_tasks", "scrape_tmdb_poster", "TEXT DEFAULT ''"),
    ("movie_tasks", "scrape_overwrite", "INTEGER DEFAULT 1"),
    ("movie_tasks", "scrape_thumb", "INTEGER DEFAULT 1"),
    ("scrape_items", "parent_id", "TEXT DEFAULT ''"),
    # 刮削中心：整理完成标记（暂停/继续时跳过已整理作品）
    ("scrape_items", "organized", "INTEGER DEFAULT 0"),
    # 转存/电影运行记录：自动刮削结果与源名→最终名对应
    ("transfer_runs", "scrape_status", "TEXT DEFAULT ''"),
    ("transfer_runs", "scrape_error", "TEXT DEFAULT ''"),
    ("transfer_runs", "scrape_json", "TEXT DEFAULT ''"),
    ("transfer_runs", "name_map", "TEXT DEFAULT ''"),
    ("movie_runs", "scrape_status", "TEXT DEFAULT ''"),
    ("movie_runs", "scrape_error", "TEXT DEFAULT ''"),
    ("movie_runs", "scrape_json", "TEXT DEFAULT ''"),
    ("movie_runs", "name_map", "TEXT DEFAULT ''"),
    ("merge_tasks", "tracks_json", "TEXT DEFAULT '[]'"),
    ("merge_tasks", "batch_id", "INTEGER DEFAULT 0"),
    ("merge_tasks", "batch_order", "INTEGER DEFAULT 0"),
    # 转存任务内嵌音轨合并：内部合并任务不进入手动合并中心列表
    ("merge_tasks", "origin", "TEXT DEFAULT 'manual'"),
    ("merge_tasks", "transfer_run_id", "INTEGER DEFAULT 0"),
    # 转存任务：主任务/副任务音轨合并配置与运行状态
    ("transfer_tasks", "merge_enabled", "INTEGER DEFAULT 0"),
    ("transfer_tasks", "merge_role", "TEXT DEFAULT ''"),
    ("transfer_tasks", "merge_pair_task_id", "INTEGER DEFAULT 0"),
    ("transfer_tasks", "merge_output_dir", "TEXT DEFAULT ''"),
    ("transfer_tasks", "merge_cloud_temp_parent_id", "TEXT DEFAULT '0'"),
    ("transfer_tasks", "merge_cloud_temp_parent_path", "TEXT DEFAULT ''"),
    ("transfer_tasks", "merge_upload_drive", "TEXT DEFAULT ''"),
    ("transfer_tasks", "merge_upload_parent_id", "TEXT DEFAULT '0'"),
    ("transfer_tasks", "merge_upload_parent_path", "TEXT DEFAULT ''"),
    ("transfer_runs", "files_json", "TEXT DEFAULT ''"),
    ("transfer_runs", "merge_status", "TEXT DEFAULT ''"),
    ("transfer_runs", "merge_error", "TEXT DEFAULT ''"),
    ("transfer_runs", "merge_skip", "TEXT DEFAULT ''"),
    ("transfer_runs", "merge_subs", "TEXT DEFAULT ''"),
    ("transfer_runs", "merge_sources_json", "TEXT DEFAULT ''"),
    ("transfer_merge_sources", "drive", "TEXT DEFAULT ''"),
    ("transfer_runs", "merge_cloud_target_id", "TEXT DEFAULT ''"),
    ("transfer_runs", "merge_cloud_temp_id", "TEXT DEFAULT ''"),
]

_DROP_COLUMNS = []


def _migrate():
    with _LOCK:
        c = get_conn()
        for table, col, decl in _MIGRATIONS:
            cols = [r[1] for r in c.execute("PRAGMA table_info(" + table + ")")]
            if col not in cols:
                try:
                    c.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
                    # 历史任务视为已解析过，避免默认递归改动旧任务行为
                    if table == "transfer_tasks" and col == "parsed_once":
                        c.execute("UPDATE transfer_tasks SET parsed_once=1")
                    c.commit()
                except Exception as e:
                    # 不静默：复查列是否真的加上，否则后续热路径会持续 no such column
                    try:
                        now = [r[1] for r in c.execute(
                            "PRAGMA table_info(" + table + ")")]
                    except Exception:
                        now = []
                    if col not in now:
                        print("[db] 迁移失败 %s.%s：%s" % (table, col, e),
                              flush=True)
        # merge_tasks 的批次索引要放在加列之后，旧库首次执行 SCHEMA 时还没有 batch_id 列
        try:
            c.execute("CREATE INDEX IF NOT EXISTS idx_mt_batch "
                      "ON merge_tasks(batch_id, batch_order)")
            c.execute("CREATE INDEX IF NOT EXISTS idx_uf_active_start "
                      "ON upload_files(started_at) "
                      "WHERE started_at IS NOT NULL AND status IN "
                      "('pending','running','paused','retrying','queueing')")
            c.commit()
        except Exception as e:
            print("[db] merge_tasks 批次索引创建失败：%s" % e, flush=True)
        # 并发让位任务统一为 queueing（「队列中」），兼容旧版本的 paused+concurrency
        try:
            c.execute(
                "UPDATE download_tasks SET status='queueing' "
                "WHERE status='paused' AND IFNULL(pause_reason,'')='concurrency'")
            c.commit()
        except Exception:
            pass
        # STRM 功能已移除：清理旧索引与数据表
        try:
            c.execute("DROP INDEX IF EXISTS idx_strm_task_lib")
            c.execute("DROP INDEX IF EXISTS idx_strm_task_cat")
            c.execute("DROP INDEX IF EXISTS idx_strm_cat_sort")
            c.execute("DROP TABLE IF EXISTS strm_categories")
            c.execute("DROP TABLE IF EXISTS strm_tasks")
            c.commit()
        except Exception:
            pass
        for table, col, empty in _DROP_COLUMNS:
            cols = [r[1] for r in c.execute("PRAGMA table_info(" + table + ")")]
            if col not in cols:
                continue
            try:
                c.execute(f"UPDATE {table} SET {col}={empty}")
                c.execute(f"ALTER TABLE {table} DROP COLUMN {col}")
                c.commit()
            except Exception:
                # 老版本 SQLite 不支持 DROP COLUMN 时至少把旧数据清空
                try:
                    c.execute(f"UPDATE {table} SET {col}={empty}")
                    c.commit()
                except Exception:
                    pass
        try:
            c.execute(
                "UPDATE upload_files SET finished_at=COALESCE(updated_at,?) "
                "WHERE status IN ('done','failed') AND finished_at IS NULL",
                (time.time(),))
            c.execute(
                "UPDATE download_tasks SET finished_at=COALESCE(created_at,?) "
                "WHERE status IN ('done','failed') AND finished_at IS NULL",
                (time.time(),))
            c.execute(
                "UPDATE download_files SET finished_at=COALESCE("
                "(SELECT finished_at FROM download_tasks WHERE id=parent_task_id),?) "
                "WHERE is_dir=1 AND status='done' AND finished_at IS NULL",
                (time.time(),))
            c.commit()
        except Exception:
            pass
        try:
            c.execute("CREATE INDEX IF NOT EXISTS idx_dl_parent "
                      "ON download_tasks(parent_task_id)")
            c.execute("CREATE INDEX IF NOT EXISTS idx_dl_queue ON download_tasks("
                      "status, queue_boost DESC, queue_deferred, "
                      "queue_root, queue_key, id)")
            c.commit()
        except Exception:
            pass
        # cross_files 去重后加唯一约束：扫描中断重启会重复插入同一 rel_path
        try:
            _dup_tasks = [int(r[0]) for r in c.execute(
                "SELECT DISTINCT task_id FROM cross_files GROUP BY "
                "task_id, rel_path HAVING COUNT(*) > 1").fetchall()]
            c.execute(
                "DELETE FROM cross_files WHERE id NOT IN ("
                "SELECT MIN(id) FROM cross_files GROUP BY task_id, rel_path)")
            c.execute("CREATE UNIQUE INDEX IF NOT EXISTS uq_cross_files "
                      "ON cross_files(task_id, rel_path)")
            c.commit()
            for _tid in _dup_tasks:
                try:
                    refresh_cross_counts(_tid)
                except Exception:
                    pass
        except Exception as e:
            print("[db] cross_files 唯一索引迁移失败：%s" % e, flush=True)
        try:
            _backfill_queue_meta(c)
        except Exception:
            pass


def search_invalid_urls() -> set:
    """已屏蔽的失效链接集合（搜索时过滤用）。"""
    c = get_conn()
    return {str(r[0]) for r in c.execute("SELECT url FROM search_invalid")}


def search_invalid_count() -> int:
    c = get_conn()
    return int(c.execute("SELECT COUNT(*) FROM search_invalid").fetchone()[0] or 0)


def mark_search_invalid(url: str, created_at: float | None = None):
    u = str(url or "").strip()
    if not u:
        return
    with _LOCK:
        c = get_conn()
        c.execute("INSERT OR IGNORE INTO search_invalid(url, created_at) "
                  "VALUES(?,?)", (u, created_at or time.time()))
        c.commit()


def clear_search_invalid():
    with _LOCK:
        c = get_conn()
        c.execute("DELETE FROM search_invalid")
        c.commit()


def migrate_search_invalid_json():
    """把旧版 search_invalid.json 导入数据库（只执行一次）。"""
    path = DATA_DIR / "search_invalid.json"
    if not path.exists():
        return
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        items = (d.items() if isinstance(d, dict)
                 else [(str(x), 0) for x in (d or [])])
        with _LOCK:
            c = get_conn()
            for k, v in items:
                try:
                    ts = float(v or 0)
                except Exception:
                    ts = 0
                c.execute("INSERT OR IGNORE INTO search_invalid(url, created_at) "
                          "VALUES(?,?)", (str(k), ts))
            c.commit()
        path.rename(path.with_suffix(".json.bak"))
    except Exception:
        pass


def relay_replace(items: list, batch_date: str) -> int:
    """整天替换：事务里清空旧数据并写入今日抓取结果。"""
    now = time.time()
    with _LOCK:
        c = get_conn()
        try:
            c.execute("DELETE FROM relay_links")
            n = 0
            for it in items or []:
                key = str(it.get("url_key") or "").strip()
                url = str(it.get("url") or "").strip()
                if not key or not url:
                    continue
                c.execute(
                    "INSERT OR IGNORE INTO relay_links"
                    "(url_key,url,title,platform,password,batch_date,fetched_at) "
                    "VALUES(?,?,?,?,?,?,?)",
                    (key, url, str(it.get("title") or ""),
                     str(it.get("platform") or ""), str(it.get("password") or ""),
                     batch_date, now))
                n += 1
            c.commit()
            return n
        except Exception:
            try:
                c.rollback()
            except Exception:
                pass
            raise


def relay_search(words: list, limit: int = 300) -> list:
    """按标题关键词匹配中转站资源（多个词取交集）。"""
    c = get_conn()
    sql = "SELECT url,title,platform,password,batch_date FROM relay_links"
    params = []
    words = [str(w).strip()[:64] for w in (words or []) if str(w).strip()][:8]
    if words:
        esc = lambda s: (s.replace("\\", "\\\\").replace("%", "\\%")
                          .replace("_", "\\_"))
        sql += " WHERE " + " AND ".join(
            "title LIKE ? ESCAPE '\\'" for _ in words)
        params = ["%" + esc(w) + "%" for w in words]
    sql += " ORDER BY id ASC LIMIT ?"
    params.append(max(1, int(limit)))
    return [dict(r) for r in c.execute(sql, params)]


def relay_count() -> int:
    c = get_conn()
    return int(c.execute("SELECT COUNT(*) FROM relay_links").fetchone()[0] or 0)


def relay_last_time() -> float:
    c = get_conn()
    row = c.execute("SELECT MAX(fetched_at) FROM relay_links").fetchone()
    return float((row and row[0]) or 0)


def relay_batch_date() -> str:
    c = get_conn()
    row = c.execute("SELECT MAX(batch_date) FROM relay_links").fetchone()
    return str((row and row[0]) or "")


def relay_state_get() -> dict:
    c = get_conn()
    return {str(r["key"]): str(r["value"])
            for r in c.execute("SELECT key,value FROM relay_state")}


def relay_state_set(**kw):
    with _LOCK:
        c = get_conn()
        for k, v in (kw or {}).items():
            c.execute(
                "INSERT INTO relay_state(key,value) VALUES(?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (str(k), str(v)))
        c.commit()


def flowus_replace(items: list, batch_date: str) -> int:
    """整天替换：事务里清空旧数据并写入今日抓取结果。"""
    now = time.time()
    with _LOCK:
        c = get_conn()
        try:
            c.execute("DELETE FROM flowus_links")
            n = 0
            for it in items or []:
                key = str(it.get("url_key") or "").strip()
                url = str(it.get("url") or "").strip()
                if not key or not url:
                    continue
                c.execute(
                    "INSERT OR IGNORE INTO flowus_links"
                    "(url_key,url,title,platform,password,batch_date,fetched_at) "
                    "VALUES(?,?,?,?,?,?,?)",
                    (key, url, str(it.get("title") or ""),
                     str(it.get("platform") or ""), str(it.get("password") or ""),
                     batch_date, now))
                n += 1
            c.commit()
            return n
        except Exception:
            try:
                c.rollback()
            except Exception:
                pass
            raise


def flowus_search(words: list, limit: int = 300) -> list:
    """按标题关键词匹配 FlowUs 资源站（多个词取交集）。"""
    c = get_conn()
    sql = "SELECT url,title,platform,password,batch_date FROM flowus_links"
    params = []
    words = [str(w).strip()[:64] for w in (words or []) if str(w).strip()][:8]
    if words:
        esc = lambda s: (s.replace("\\", "\\\\").replace("%", "\\%")
                          .replace("_", "\\_"))
        sql += " WHERE " + " AND ".join(
            "title LIKE ? ESCAPE '\\'" for _ in words)
        params = ["%" + esc(w) + "%" for w in words]
    sql += " ORDER BY id ASC LIMIT ?"
    params.append(max(1, int(limit)))
    return [dict(r) for r in c.execute(sql, params)]


def flowus_count() -> int:
    c = get_conn()
    return int(c.execute("SELECT COUNT(*) FROM flowus_links").fetchone()[0] or 0)


def flowus_last_time() -> float:
    c = get_conn()
    row = c.execute("SELECT MAX(fetched_at) FROM flowus_links").fetchone()
    return float((row and row[0]) or 0)


def flowus_batch_date() -> str:
    c = get_conn()
    row = c.execute("SELECT MAX(batch_date) FROM flowus_links").fetchone()
    return str((row and row[0]) or "")


def flowus_state_get() -> dict:
    c = get_conn()
    return {str(r["key"]): str(r["value"])
            for r in c.execute("SELECT key,value FROM flowus_state")}


def flowus_state_set(**kw):
    with _LOCK:
        c = get_conn()
        for k, v in (kw or {}).items():
            c.execute(
                "INSERT INTO flowus_state(key,value) VALUES(?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (str(k), str(v)))
        c.commit()


def name_history_touch(kind: str, value: str, keep: int = 50):
    """记录一次最近输入/使用；同一值更新时间，超出 keep 条的旧记录删掉。"""
    v = str(value or "").strip()
    if not v:
        return
    k = str(kind or "")
    with _LOCK:
        c = get_conn()
        c.execute(
            "INSERT INTO ui_name_history(kind,value,used_at,hits) VALUES(?,?,?,1) "
            "ON CONFLICT(kind,value) DO UPDATE SET used_at=excluded.used_at,"
            " hits=ui_name_history.hits+1",
            (k, v, time.time()))
        c.execute(
            "DELETE FROM ui_name_history WHERE kind=? AND value NOT IN ("
            " SELECT value FROM ui_name_history WHERE kind=?"
            " ORDER BY used_at DESC LIMIT ?)",
            (k, k, max(1, int(keep))))
        c.commit()


def name_history_list(kind: str, limit: int = 10) -> list:
    with _LOCK:
        c = get_conn()
        rows = c.execute(
            "SELECT value, used_at FROM ui_name_history WHERE kind=? "
            "ORDER BY used_at DESC LIMIT ?",
            (str(kind or ""), max(1, int(limit)))).fetchall()
    return [{"name": str(r["value"]), "used_at": r["used_at"]} for r in rows]


def name_history_delete(kind: str, value: str):
    with _LOCK:
        c = get_conn()
        c.execute("DELETE FROM ui_name_history WHERE kind=? AND value=?",
                  (str(kind or ""), str(value or "").strip()))
        c.commit()


def name_history_clear(kind: str):
    with _LOCK:
        c = get_conn()
        c.execute("DELETE FROM ui_name_history WHERE kind=?", (str(kind or ""),))
        c.commit()


def name_history_seed_transfer(keep: int = 50):
    """第一次打开任务名历史时，用已保存的任务名补一份，避免下拉是空的。"""
    k = "transfer_name"
    with _LOCK:
        c = get_conn()
        if c.execute("SELECT 1 FROM ui_name_history WHERE kind=? LIMIT 1",
                     (k,)).fetchone():
            return
        rows = c.execute(
            "SELECT name FROM transfer_tasks ORDER BY id DESC LIMIT ?",
            (max(1, int(keep)),)).fetchall()
        now = time.time()
        for i, r in enumerate(rows):
            v = str(r["name"] or "").strip()
            if not v:
                continue
            c.execute(
                "INSERT OR IGNORE INTO ui_name_history(kind,value,used_at,hits) "
                "VALUES(?,?,?,?)", (k, v, now - i, 1))
        c.commit()


def dyyj_replace(items: list, batch_date: str) -> int:
    """整天替换：事务里清空旧数据并写入今日抓取结果。"""
    now = time.time()
    with _LOCK:
        c = get_conn()
        try:
            c.execute("DELETE FROM dyyj_links")
            n = 0
            for it in items or []:
                key = str(it.get("url_key") or "").strip()
                url = str(it.get("url") or "").strip()
                if not key or not url:
                    continue
                c.execute(
                    "INSERT OR IGNORE INTO dyyj_links"
                    "(url_key,url,title,platform,password,category,genre,region,"
                    "year,status,batch_date,fetched_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                    (key, url, str(it.get("title") or ""),
                     str(it.get("platform") or ""), str(it.get("password") or ""),
                     str(it.get("category") or ""), str(it.get("genre") or ""),
                     str(it.get("region") or ""), str(it.get("year") or ""),
                     str(it.get("status") or ""), batch_date, now))
                n += 1
            c.commit()
            return n
        except Exception:
            try:
                c.rollback()
            except Exception:
                pass
            raise


def dyyj_search(words: list, limit: int = 300) -> list:
    """按关键词匹配资源表（片名/类型/地区，多个词取交集）。"""
    c = get_conn()
    sql = ("SELECT url,title,platform,password,batch_date,category,genre,"
           "region,year,status FROM dyyj_links")
    words = [str(w).strip()[:64] for w in (words or []) if str(w).strip()][:8]
    params = []
    if words:
        esc = lambda s: (s.replace("\\", "\\\\").replace("%", "\\%")
                          .replace("_", "\\_"))
        sql += " WHERE " + " AND ".join(
            "(title LIKE ? ESCAPE '\\' OR genre LIKE ? ESCAPE '\\'"
            " OR region LIKE ? ESCAPE '\\')" for _ in words)
        for w in words:
            p = "%" + esc(w) + "%"
            params.extend([p, p, p])
    sql += " ORDER BY id ASC LIMIT ?"
    params.append(max(1, int(limit)))
    return [dict(r) for r in c.execute(sql, params)]


def dyyj_count() -> int:
    c = get_conn()
    return int(c.execute("SELECT COUNT(*) FROM dyyj_links").fetchone()[0] or 0)


def dyyj_last_time() -> float:
    c = get_conn()
    row = c.execute("SELECT MAX(fetched_at) FROM dyyj_links").fetchone()
    return float((row and row[0]) or 0)


def dyyj_batch_date() -> str:
    c = get_conn()
    row = c.execute("SELECT MAX(batch_date) FROM dyyj_links").fetchone()
    return str((row and row[0]) or "")


def dyyj_state_get() -> dict:
    c = get_conn()
    return {str(r["key"]): str(r["value"])
            for r in c.execute("SELECT key,value FROM dyyj_state")}


def dyyj_state_set(**kw):
    with _LOCK:
        c = get_conn()
        for k, v in (kw or {}).items():
            c.execute(
                "INSERT INTO dyyj_state(key,value) VALUES(?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (str(k), str(v)))
        c.commit()


def panres_replace(items: list, batch_date: str) -> int:
    """整天替换：事务里清空旧数据并写入今日抓取结果。"""
    now = time.time()
    with _LOCK:
        c = get_conn()
        try:
            c.execute("DELETE FROM panres_links")
            n = 0
            for it in items or []:
                key = str(it.get("url_key") or "").strip()
                url = str(it.get("url") or "").strip()
                if not key or not url:
                    continue
                c.execute(
                    "INSERT OR IGNORE INTO panres_links"
                    "(url_key,url,title,platform,password,category,item_time,"
                    "batch_date,fetched_at) VALUES(?,?,?,?,?,?,?,?,?)",
                    (key, url, str(it.get("title") or ""),
                     str(it.get("platform") or ""), str(it.get("password") or ""),
                     str(it.get("category") or ""), str(it.get("item_time") or ""),
                     batch_date, now))
                n += 1
            c.commit()
            return n
        except Exception:
            try:
                c.rollback()
            except Exception:
                pass
            raise


def panres_search(words: list, limit: int = 300) -> list:
    """按关键词匹配资源标题（多个词取交集）。"""
    c = get_conn()
    sql = ("SELECT url,title,platform,password,batch_date,category,item_time "
           "FROM panres_links")
    words = [str(w).strip()[:64] for w in (words or []) if str(w).strip()][:8]
    params = []
    if words:
        esc = lambda s: (s.replace("\\", "\\\\").replace("%", "\\%")
                          .replace("_", "\\_"))
        sql += " WHERE " + " AND ".join(
            "title LIKE ? ESCAPE '\\'" for _ in words)
        params = ["%" + esc(w) + "%" for w in words]
    sql += " ORDER BY id ASC LIMIT ?"
    params.append(max(1, int(limit)))
    return [dict(r) for r in c.execute(sql, params)]


def panres_count() -> int:
    c = get_conn()
    return int(c.execute("SELECT COUNT(*) FROM panres_links").fetchone()[0] or 0)


def panres_last_time() -> float:
    c = get_conn()
    row = c.execute("SELECT MAX(fetched_at) FROM panres_links").fetchone()
    return float((row and row[0]) or 0)


def panres_batch_date() -> str:
    c = get_conn()
    row = c.execute("SELECT MAX(batch_date) FROM panres_links").fetchone()
    return str((row and row[0]) or "")


def panres_state_get() -> dict:
    c = get_conn()
    return {str(r["key"]): str(r["value"])
            for r in c.execute("SELECT key,value FROM panres_state")}


def panres_state_set(**kw):
    with _LOCK:
        c = get_conn()
        for k, v in (kw or {}).items():
            c.execute(
                "INSERT INTO panres_state(key,value) VALUES(?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (str(k), str(v)))
        c.commit()


def panzi_upsert(items: list) -> int:
    """盘子影视：增量写入（按 url_key 去重，重复条目只刷新标题/状态等元信息）。

    返回新增行数（已存在且只更新元信息的不计入）。
    """
    now = time.time()
    with _LOCK:
        c = get_conn()
        try:
            before = int(c.execute("SELECT COUNT(*) FROM panzi_links").fetchone()[0] or 0)
            for it in items or []:
                key = str(it.get("url_key") or "").strip()
                url = str(it.get("url") or "").strip()
                if not key or not url:
                    continue
                c.execute(
                    "INSERT INTO panzi_links"
                    "(url_key,url,title,platform,password,category,update_text,"
                    "rate,item_time,msg_id,batch_date,fetched_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?) "
                    "ON CONFLICT(url_key) DO UPDATE SET "
                    "title=excluded.title, category=excluded.category, "
                    "update_text=excluded.update_text, rate=excluded.rate, "
                    "item_time=excluded.item_time, msg_id=excluded.msg_id, "
                    "batch_date=excluded.batch_date, fetched_at=excluded.fetched_at",
                    (key, url, str(it.get("title") or ""),
                     str(it.get("platform") or ""), str(it.get("password") or ""),
                     str(it.get("category") or ""), str(it.get("update_text") or ""),
                     str(it.get("rate") or ""), str(it.get("item_time") or ""),
                     int(it.get("msg_id") or 0), str(it.get("batch_date") or ""), now))
            c.commit()
            after = int(c.execute("SELECT COUNT(*) FROM panzi_links").fetchone()[0] or 0)
            return max(0, after - before)
        except Exception:
            try:
                c.rollback()
            except Exception:
                pass
            raise


def panzi_search(words: list, limit: int = 300) -> list:
    """按关键词匹配片名/类型（多个词取交集）。"""
    c = get_conn()
    sql = ("SELECT url,title,platform,password,batch_date,category,update_text,"
           "rate,item_time FROM panzi_links")
    words = [str(w).strip()[:64] for w in (words or []) if str(w).strip()][:8]
    params = []
    if words:
        esc = lambda s: (s.replace("\\", "\\\\").replace("%", "\\%")
                          .replace("_", "\\_"))
        sql += " WHERE " + " AND ".join(
            "(title LIKE ? ESCAPE '\\' OR category LIKE ? ESCAPE '\\')"
            for _ in words)
        for w in words:
            p = "%" + esc(w) + "%"
            params.extend([p, p])
    sql += " ORDER BY id ASC LIMIT ?"
    params.append(max(1, int(limit)))
    return [dict(r) for r in c.execute(sql, params)]


def panzi_count() -> int:
    c = get_conn()
    return int(c.execute("SELECT COUNT(*) FROM panzi_links").fetchone()[0] or 0)


def panzi_last_time() -> float:
    c = get_conn()
    row = c.execute("SELECT MAX(fetched_at) FROM panzi_links").fetchone()
    return float((row and row[0]) or 0)


def panzi_batch_date() -> str:
    c = get_conn()
    row = c.execute("SELECT MAX(batch_date) FROM panzi_links").fetchone()
    return str((row and row[0]) or "")


def panzi_state_get() -> dict:
    c = get_conn()
    return {str(r["key"]): str(r["value"])
            for r in c.execute("SELECT key,value FROM panzi_state")}


def panzi_state_set(**kw):
    with _LOCK:
        c = get_conn()
        for k, v in (kw or {}).items():
            c.execute(
                "INSERT INTO panzi_state(key,value) VALUES(?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (str(k), str(v)))
        c.commit()


def init():
    with _LOCK:
        get_conn()
        _migrate()
        # 版本表：首次建库写入 1；结构升级时由迁移逻辑更新 schema_version
        try:
            c = get_conn()
            row = c.execute(
                "SELECT schema_version FROM version WHERE id=1").fetchone()
            if row is None:
                c.execute(
                    "INSERT INTO version(id,schema_version,app_version,updated_at)"
                    " VALUES(1,?,?,?)",
                    (DB_SCHEMA_VERSION, APP_VERSION, time.time()))
            else:
                c.execute(
                    "UPDATE version SET app_version=?, updated_at=? WHERE id=1",
                    (APP_VERSION, time.time()))
            c.commit()
        except Exception as e:
            print(f"[db] version 表写入失败: {e}", flush=True)
        migrate_search_invalid_json()
        try:
            c = get_conn()
            n = c.execute("SELECT COUNT(*) FROM upload_dir_stats").fetchone()[0]
            m = c.execute("SELECT COUNT(*) FROM upload_files").fetchone()[0]
            if int(n or 0) == 0 and int(m or 0) > 0:
                rebuild_upload_dir_stats()
        except Exception:
            pass


def _row(r):
    return dict(r) if r else None


def encode_queue_key(rel_path, parent_name="", is_dir=False):
    """把相对路径编码成可按字节序比较的队列键。

    目录段: 0 + 名字 + "/"
    文件段: 1 + 名字 + "/"
    顶层任务: "1/"
    """
    rel = (rel_path or "").replace("\\", "/").strip("/")
    pname = (parent_name or "").strip("/")
    if pname and (rel == pname or rel.startswith(pname + "/")):
        rel = rel[len(pname):].lstrip("/")
    segs = [x for x in rel.split("/") if x]
    if not segs:
        return "1/"
    out = []
    for i, seg in enumerate(segs):
        last = (i == len(segs) - 1)
        d = bool(is_dir) if last else True
        out.append(("0" if d else "1") + seg + "/")
    return "".join(out)


def refresh_queue_meta(task_id, c=None):
    """按 download_files 关系刷新 parent_task_id/queue_root/queue_key。"""
    with _LOCK:
        cc = c or get_conn()
        t = cc.execute("SELECT * FROM download_tasks WHERE id=?", (task_id,)).fetchone()
        if not t:
            return
        f = cc.execute(
            "SELECT parent_task_id, rel_path, is_dir FROM download_files "
            "WHERE task_id=? LIMIT 1", (task_id,)).fetchone()
        if f and f["parent_task_id"]:
            pid = int(f["parent_task_id"])
            pt = cc.execute("SELECT file_name FROM download_tasks WHERE id=?",
                            (pid,)).fetchone()
            pname = pt["file_name"] if pt else ""
            key = encode_queue_key(f["rel_path"] or t["file_name"], pname,
                                   bool(f["is_dir"] or t["is_dir"]))
            cc.execute(
                "UPDATE download_tasks SET parent_task_id=?, queue_root=?, "
                "queue_key=? WHERE id=?", (pid, pid, key, task_id))
        else:
            cc.execute(
                "UPDATE download_tasks SET parent_task_id=NULL, queue_root=?, "
                "queue_key='1/' WHERE id=?", (task_id, task_id))
        cc.commit()


def _backfill_queue_meta(c):
    """给老任务补 parent_task_id / queue_root / queue_key（一次性）。"""
    try:
        rows = c.execute("""
            SELECT t.id, t.is_dir, t.queue_key,
                   f.parent_task_id AS fpid, f.rel_path AS rel,
                   f.is_dir AS fisdir, pt.file_name AS pname
            FROM download_tasks t
            LEFT JOIN download_files f ON f.task_id=t.id
            LEFT JOIN download_tasks pt ON pt.id=f.parent_task_id
            WHERE t.queue_key IS NULL OR t.queue_root IS NULL
               OR (f.parent_task_id IS NOT NULL AND
                   (t.parent_task_id IS NULL OR t.parent_task_id<>f.parent_task_id))
        """).fetchall()
    except Exception:
        return 0
    n = 0
    for r in rows:
        tid = int(r["id"])
        if r["fpid"]:
            pid = int(r["fpid"])
            rel = r["rel"] or ""
            key = encode_queue_key(rel, r["pname"] or "",
                                   bool(r["fisdir"] or r["is_dir"]))
            c.execute(
                "UPDATE download_tasks SET parent_task_id=?, queue_root=?, "
                "queue_key=? WHERE id=?", (pid, pid, key, tid))
        else:
            c.execute(
                "UPDATE download_tasks SET parent_task_id=NULL, queue_root=?, "
                "queue_key='1/' WHERE id=?", (tid, tid))
        n += 1
        if n % 500 == 0:
            c.commit()
    c.commit()
    if n:
        print(f"[db] 回填队列键 {n} 条", flush=True)
    return n


def create_task(drive, file_id, file_name, file_size, target_dir, kind="download",
                created_dirs=None, is_dir=0, allow_dup=False,
                parent_task_id=None, queue_root=None, queue_key=None, hold=0,
                origin="", return_created=False, reset_paused=False):
    """建任务。

    allow_dup=False（默认）时按 target_dir + file_name 去重：
    同路径已有未失败的任务就直接复用，避免反复清空/重加产生重复记录。

    return_created=True 时返回 (task_id, created)：created=False 表示复用了
    已有任务（取消/回滚时绝不能删除它）。
    """
    with _LOCK:
        c = get_conn()
        if not allow_dup and is_dir:
            ex = c.execute(
                "SELECT id FROM download_tasks "
                "WHERE drive=? AND target_dir=? AND file_name=? AND is_dir=1 "
                "AND status NOT IN ('failed') "
                "ORDER BY id DESC LIMIT 1",
                (drive, target_dir, file_name)).fetchone()
            if ex:
                if origin:
                    # 不覆盖已有 origin：避免用户手动任务被改成隐藏的 transfer 任务
                    c.execute("UPDATE download_tasks SET origin=? "
                              "WHERE id=? AND COALESCE(origin,'')=''",
                              (origin, ex[0]))
                if hold:
                    c.execute("UPDATE download_tasks SET hold=? WHERE id=?",
                              (int(hold), ex[0]))
                if origin or hold:
                    c.commit()
                return (ex[0], False) if return_created else ex[0]
        if not allow_dup and not is_dir:
            if parent_task_id is None:
                ex = c.execute(
                    "SELECT id, status FROM download_tasks "
                    "WHERE drive=? AND target_dir=? AND file_name=? "
                    "AND status NOT IN ('failed') "
                    "AND parent_task_id IS NULL "
                    "ORDER BY id DESC LIMIT 1",
                    (drive, target_dir, file_name)).fetchone()
            else:
                ex = c.execute(
                    "SELECT id, status FROM download_tasks "
                    "WHERE drive=? AND target_dir=? AND file_name=? "
                    "AND status NOT IN ('failed') "
                    "AND parent_task_id=? "
                    "ORDER BY id DESC LIMIT 1",
                    (drive, target_dir, file_name, int(parent_task_id))).fetchone()
            if ex:
                st = str(ex[1] or "")
                full_path = os.path.join(str(target_dir or ""), file_name)
                if st == "done" and not os.path.exists(full_path):
                    # 本地文件已被删除：删掉旧记录，按新任务重新下载
                    c.execute("DELETE FROM download_files WHERE task_id=?",
                              (ex[0],))
                    c.execute("DELETE FROM download_tasks WHERE id=?", (ex[0],))
                    c.commit()
                else:
                    if reset_paused:
                        # 重新运行会重新转存：必须换成新的云端文件 ID，否则下载
                        # 仍指向旧 ID，夸克会返回 file not found
                        c.execute(
                            "UPDATE download_tasks SET file_id=?, file_size=? "
                            "WHERE id=?",
                            (file_id or "", int(file_size or 0), ex[0]))
                        if st == "paused":
                            # 复用到的暂停记录要回到 pending，否则新运行一直等下载开始
                            c.execute(
                                "UPDATE download_tasks SET status='pending', speed=0, "
                                "pause_reason=NULL, gid=NULL WHERE id=?", (ex[0],))
                    if parent_task_id is not None and queue_key:
                        c.execute(
                            "UPDATE download_tasks SET parent_task_id=?, queue_root=?, "
                            "queue_key=? WHERE id=?",
                            (int(parent_task_id), int(queue_root or parent_task_id),
                             queue_key, ex[0]))
                    if hold:
                        c.execute("UPDATE download_tasks SET hold=1 WHERE id=?", (ex[0],))
                    if origin:
                        # 只补空 origin，不覆盖用户手动任务的来源标记
                        c.execute("UPDATE download_tasks SET origin=? "
                                  "WHERE id=? AND COALESCE(origin,'')=''",
                                  (origin, ex[0]))
                    if (parent_task_id is not None or hold or origin
                            or reset_paused):
                        c.commit()
                    return (ex[0], False) if return_created else ex[0]
        cur = c.execute(
            """INSERT INTO download_tasks
               (kind, drive, file_id, file_name, file_size, target_dir,
                status, created_at, created_dirs, is_dir,
                parent_task_id, queue_root, queue_key, hold, origin)
               VALUES (?,?,?,?,?,?,'pending',?,?,?,?,?,?,?,?)""",
            (kind, drive, file_id, file_name, file_size, target_dir,
             time.time(), created_dirs, int(is_dir or 0),
             int(parent_task_id) if parent_task_id is not None else None,
             int(queue_root) if queue_root is not None else None,
             queue_key, int(hold or 0), origin or ""),
        )
        tid = cur.lastrowid
        qroot = int(queue_root) if queue_root is not None else (
            int(parent_task_id) if parent_task_id is not None else tid)
        qkey = queue_key or "1/"
        if queue_root is None or queue_key is None:
            c.execute(
                "UPDATE download_tasks SET parent_task_id=?, queue_root=?, "
                "queue_key=? WHERE id=?",
                (int(parent_task_id) if parent_task_id is not None else None,
                 qroot, qkey, tid))
        c.commit()
        return (tid, True) if return_created else tid


def release_task_holds(task_ids):
    """添加 job 完成后释放这些任务的 hold，让调度器开始下载。"""
    ids = [int(x) for x in (task_ids or [])]
    with _LOCK:
        c = get_conn()
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            ph = ",".join("?" * len(chunk))
            c.execute("UPDATE download_tasks SET hold=0 WHERE id IN (" + ph + ")",
                      chunk)
        c.commit()


def release_upload_batch(batch_id):
    with _LOCK:
        c = get_conn()
        c.execute("UPDATE upload_batches SET hold=0 WHERE id=?", (int(batch_id),))
        c.commit()


def release_all_holds():
    """服务重启时清理残留 hold（内存 job 已丢失，不能永久卡住任务）。"""
    with _LOCK:
        c = get_conn()
        c.execute("UPDATE download_tasks SET hold=0 WHERE COALESCE(hold,0)!=0")
        c.execute("UPDATE upload_batches SET hold=0 WHERE COALESCE(hold,0)!=0")
        c.commit()


def get_task(task_id):
    with _LOCK:
        c = get_conn()
        return _row(c.execute("SELECT * FROM download_tasks WHERE id=?", (task_id,)).fetchone())


# 状态分组：进行中包含 running / pending / paused / retrying
RUNNING_SET = ("running", "pending", "paused", "retrying")


def _where(kind=None, group=None):
    conds, vals = [], []
    if kind:
        conds.append("kind=?")
        vals.append(kind)
    if group == "running":
        conds.append("status IN ('running','queueing','pending','paused','retrying')")
    elif group == "done":
        conds.append("status='done'")
    elif group == "failed":
        conds.append("status='failed'")
    where = (" WHERE " + " AND ".join(conds)) if conds else ""
    return where, vals


def count_tasks(kind=None, group=None):
    with _LOCK:
        c = get_conn()
        where, vals = _where(kind, group)
        return c.execute("SELECT COUNT(*) FROM download_tasks" + where, vals).fetchone()[0]


def list_tasks_paged(kind=None, group=None, page=1, page_size=15):
    """按 kind + 状态分组分页查询，返回 (rows, total)"""
    page = max(1, int(page))
    page_size = max(1, min(500, int(page_size)))
    offset = (page - 1) * page_size
    where, vals = _where(kind, group)
    with _LOCK:
        c = get_conn()
        total = c.execute("SELECT COUNT(*) FROM download_tasks" + where, vals).fetchone()[0]
        rows = c.execute(
            "SELECT * FROM download_tasks" + where + " ORDER BY id DESC LIMIT ? OFFSET ?",
            vals + [page_size, offset],
        ).fetchall()
        return [dict(r) for r in rows], total


def find_task_by_path(full_path):
    """按「目标目录 + 文件名」拼出的全路径找任务（aria2 对账用）"""
    if not full_path:
        return None
    import os as _os
    tdir, fname = _os.path.split(str(full_path))
    if not tdir or not fname:
        return None
    with _LOCK:
        c = get_conn()
        r = c.execute(
            "SELECT * FROM download_tasks WHERE target_dir=? AND file_name=? "
            "ORDER BY id DESC LIMIT 1",
            (tdir, fname),
        ).fetchone()
        return dict(r) if r else None


def find_task_by_gid(gid):
    """按 aria2 gid 找任务（并发裁剪/恢复用）"""
    if not gid:
        return None
    with _LOCK:
        c = get_conn()
        r = c.execute(
            "SELECT * FROM download_tasks WHERE gid=? ORDER BY id DESC LIMIT 1",
            (gid,),
        ).fetchone()
        return dict(r) if r else None


def count_paused_reason(reason):
    """统计某个 pause_reason 的让位任务数（并发恢复的廉价前置检查）。

    concurrency 让位的任务状态是 queueing（前端显示「队列中」），
    兼容旧版本的 paused + concurrency。
    """
    with _LOCK:
        c = get_conn()
        return c.execute(
            "SELECT COUNT(*) FROM download_tasks "
            "WHERE status IN ('paused','queueing') "
            "AND IFNULL(pause_reason,'')=?",
            (reason,),
        ).fetchone()[0]


def list_tasks(status=None, limit=200):
    with _LOCK:
        c = get_conn()
        if status and status != "all":
            rows = c.execute(
                "SELECT * FROM download_tasks WHERE status=? ORDER BY id DESC LIMIT ?",
                (status, limit),
            ).fetchall()
        else:
            rows = c.execute(
                "SELECT * FROM download_tasks ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(r) for r in rows]


def list_tasks_with_rel(status=None, reason=None, limit=5000):
    """带 download_files.rel_path 的任务行（用于按“展开树”顺序排序）。

    status: 任务状态过滤；reason: pause_reason 过滤（None 表示不过滤，
    空字符串表示只取 pause_reason 为 NULL/空 的行）。
    """
    with _LOCK:
        c = get_conn()
        sql = (
            "SELECT t.*, f.rel_path AS _rel, f.parent_task_id AS _pid, "
            "pt.file_name AS _root_name "
            "FROM download_tasks t "
            "LEFT JOIN download_files f ON f.task_id = t.id "
            "LEFT JOIN download_tasks pt ON pt.id = f.parent_task_id"
        )
        conds, vals = [], []
        if status:
            conds.append("t.status=?")
            vals.append(status)
        if reason is not None:
            conds.append("IFNULL(t.pause_reason,'')=?")
            vals.append(reason)
        if conds:
            sql += " WHERE " + " AND ".join(conds)
        sql += " LIMIT ?"
        vals.append(limit)
        rows = c.execute(sql, vals).fetchall()
        return [dict(r) for r in rows]


def update_task(task_id, **fields):
    if not fields:
        return
    cols = ", ".join(f"{k}=?" for k in fields)
    vals = list(fields.values()) + [task_id]
    with _LOCK:
        c = get_conn()
        c.execute(f"UPDATE download_tasks SET {cols} WHERE id=?", vals)
        c.commit()


def update_tasks(ids, **fields):
    """按 id 列表批量更新（分块，避免 SQLite 参数上限）。"""
    ids = [int(x) for x in (ids or [])]
    if not ids or not fields:
        return 0
    cols = ", ".join(f"{k}=?" for k in fields)
    vals = list(fields.values())
    total = 0
    with _LOCK:
        c = get_conn()
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            ph = ",".join("?" * len(chunk))
            cur = c.execute(f"UPDATE download_tasks SET {cols} WHERE id IN ({ph})",
                            vals + chunk)
            total += int(cur.rowcount or 0)
        c.commit()
    return total


def delete_task(task_id):
    with _LOCK:
        c = get_conn()
        tid = int(task_id)
        c.execute("DELETE FROM download_files WHERE task_id=?", (tid,))
        c.execute("DELETE FROM download_files WHERE parent_task_id=?", (tid,))
        c.execute("DELETE FROM download_tasks WHERE id=?", (tid,))
        c.commit()


def delete_tasks(ids):
    """按 id 列表批量删除 download_tasks（分块）。"""
    ids = [int(x) for x in (ids or [])]
    if not ids:
        return 0
    total = 0
    with _LOCK:
        c = get_conn()
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            ph = ",".join("?" * len(chunk))
            c.execute(f"DELETE FROM download_files WHERE task_id IN ({ph})", chunk)
            c.execute(f"DELETE FROM download_files WHERE parent_task_id IN ({ph})", chunk)
            cur = c.execute(f"DELETE FROM download_tasks WHERE id IN ({ph})", chunk)
            total += int(cur.rowcount or 0)
        c.commit()
    return total


def delete_download_files(ids):
    """按 id 列表批量删除 download_files（分块）。"""
    ids = [int(x) for x in (ids or [])]
    if not ids:
        return 0
    total = 0
    with _LOCK:
        c = get_conn()
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            ph = ",".join("?" * len(chunk))
            cur = c.execute(f"DELETE FROM download_files WHERE id IN ({ph})", chunk)
            total += int(cur.rowcount or 0)
        c.commit()
    return total


def delete_task_rows(ids):
    """按 id 删除任务及其 download_files（按 task_id / parent_task_id 两张索引）。"""
    ids = [int(x) for x in (ids or [])]
    if not ids:
        return 0
    total = 0
    with _LOCK:
        c = get_conn()
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            ph = ",".join("?" * len(chunk))
            c.execute(f"DELETE FROM download_files WHERE task_id IN ({ph})", chunk)
            c.execute(f"DELETE FROM download_files WHERE parent_task_id IN ({ph})", chunk)
            cur = c.execute(f"DELETE FROM download_tasks WHERE id IN ({ph})", chunk)
            total += int(cur.rowcount or 0)
        c.commit()
    return total


def _download_id_list(raw) -> list:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw or "[]")
        except Exception:
            return []
    if not isinstance(raw, (list, tuple)):
        return []
    out = []
    for x in raw:
        try:
            out.append(int(x))
        except (TypeError, ValueError):
            pass
    return out


def _protected_hidden_download_ids(exclude_run_id=None,
                                   exclude_kind=None) -> set:
    """仍被活动运行/等待中的 watch 引用、不能删除的隐藏下载 id。"""
    protected = set()
    with _LOCK:
        c = get_conn()
        for table, kind in (("transfer_watch", "series"),
                            ("movie_watch", "movie")):
            for r in c.execute(
                    f"SELECT run_id, download_tasks FROM {table}").fetchall():
                if (exclude_run_id is not None and kind == exclude_kind
                        and int(r["run_id"] or 0) == int(exclude_run_id)):
                    continue
                protected.update(_download_id_list(r["download_tasks"]))
        for table, kind in (("transfer_runs", "series"),
                            ("movie_runs", "movie")):
            for r in c.execute(
                    f"SELECT id, download_tasks FROM {table} "
                    "WHERE status IN ('running','downloading')").fetchall():
                if (exclude_run_id is not None and kind == exclude_kind
                        and int(r["id"] or 0) == int(exclude_run_id)):
                    continue
                protected.update(_download_id_list(r["download_tasks"]))
    return protected


def _delete_hidden_download_rows_locked(c, ids) -> int:
    """只删 origin='transfer' 的隐藏下载记录（含关联子表），不删本地文件。"""
    total = 0
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        ph = ",".join("?" * len(chunk))
        rows = c.execute(
            f"SELECT id FROM download_tasks WHERE id IN ({ph}) "
            "AND COALESCE(origin,'')='transfer'", chunk).fetchall()
        allow = [int(r[0]) for r in rows]
        if not allow:
            continue
        ph2 = ",".join("?" * len(allow))
        c.execute(f"DELETE FROM download_files WHERE task_id IN ({ph2})", allow)
        c.execute(f"DELETE FROM download_files WHERE parent_task_id IN ({ph2})",
                  allow)
        c.execute(f"DELETE FROM folder_stats WHERE task_id IN ({ph2})", allow)
        c.execute(f"DELETE FROM folder_status WHERE task_id IN ({ph2})", allow)
        cur = c.execute(
            f"DELETE FROM download_tasks WHERE id IN ({ph2}) "
            "AND COALESCE(origin,'')='transfer'", allow)
        total += int(cur.rowcount or 0)
    return total


def delete_hidden_download_tasks(ids, exclude_run_id=None,
                                 exclude_kind=None) -> int:
    clean = sorted({int(x) for x in (ids or [])
                    if str(x).strip().lstrip("-").isdigit()})
    if not clean:
        return 0
    protected = _protected_hidden_download_ids(exclude_run_id, exclude_kind)
    clean = [x for x in clean if x not in protected]
    if not clean:
        return 0
    with _LOCK:
        c = get_conn()
        n = _delete_hidden_download_rows_locked(c, clean)
        c.commit()
    return n


def cleanup_hidden_downloads_for_run(run_id: int, kind: str = "series") -> int:
    """清理某次转存/电影运行留下的隐藏下载记录（不删本地文件）。"""
    k = "movie" if str(kind) == "movie" else "series"
    run_tab = "movie_runs" if k == "movie" else "transfer_runs"
    watch_tab = "movie_watch" if k == "movie" else "transfer_watch"
    ids = []
    try:
        with _LOCK:
            c = get_conn()
            r = c.execute(
                f"SELECT download_tasks FROM {run_tab} WHERE id=?",
                (int(run_id),)).fetchone()
            if r:
                ids.extend(_download_id_list(r[0]))
            for w in c.execute(
                    f"SELECT download_tasks FROM {watch_tab} WHERE run_id=?",
                    (int(run_id),)).fetchall():
                ids.extend(_download_id_list(w[0]))
    except Exception:
        pass
    return delete_hidden_download_tasks(ids, exclude_run_id=run_id,
                                        exclude_kind=k)


def cleanup_orphan_hidden_downloads(min_age_sec: float = 0) -> int:
    """清理不再被任何活动运行/watch 引用的历史隐藏转存下载记录。"""
    protected = _protected_hidden_download_ids()
    with _LOCK:
        c = get_conn()
        sql = ("SELECT id FROM download_tasks "
               "WHERE COALESCE(origin,'')='transfer'")
        args = []
        if min_age_sec and float(min_age_sec) > 0:
            sql += " AND COALESCE(created_at,0) < ?"
            args.append(time.time() - float(min_age_sec))
        rows = c.execute(sql, args).fetchall()
        ids = [int(r[0]) for r in rows if int(r[0]) not in protected]
        if not ids:
            return 0
        n = _delete_hidden_download_rows_locked(c, ids)
        c.commit()
    return n


def clear_tasks(kind=None, status="finished"):
    """清空记录；status=finished 表示只清已结束的"""
    conds, vals = [], []
    if kind:
        conds.append("kind=?")
        vals.append(kind)
    if status == "finished":
        conds.append("status IN ('done','failed','removed')")
    where = (" WHERE " + " AND ".join(conds)) if conds else ""
    with _LOCK:
        c = get_conn()
        n = c.execute("SELECT COUNT(*) FROM download_tasks" + where, vals).fetchone()[0]
        c.execute("DELETE FROM download_tasks" + where, vals)
        c.commit()
        return n


def next_pending():
    """取下一个待执行任务。

    队列顺序由预计算的 queue_root/queue_key 决定，SQL 直接 LIMIT 1：
      boost（低速重签优先） > 普通（含新任务） > deferred（低速降级）
    同级内按顶层任务 id、树路径、任务 id 排序。
    """
    with _LOCK:
        c = get_conn()
        row = c.execute("""
            SELECT * FROM download_tasks
            WHERE status='pending' AND COALESCE(virtual,0)=0
              AND COALESCE(hold,0)=0
            ORDER BY queue_boost DESC,
                     queue_deferred ASC,
                     queue_root ASC,
                     queue_key ASC,
                     id ASC
            LIMIT 1
        """).fetchone()
    return _row(row)


def next_pending_for_drive(drive, exclude_transfer=False):
    """按网盘取下一个待执行任务，排序规则同 next_pending。

    drive 传类型名时涵盖该类型下所有账号。
    exclude_transfer=True 时跳过转存内部下载（用于转存串行：已有转存下载在跑时）。
    """
    ids = _drive_ids(drive)
    q = ",".join("?" * len(ids))
    tcond = (" AND COALESCE(origin,'')<>'transfer'"
             if exclude_transfer else "")
    with _LOCK:
        c = get_conn()
        row = c.execute("""
            SELECT * FROM download_tasks
            WHERE status='pending' AND drive IN (%s) AND COALESCE(virtual,0)=0
              AND COALESCE(hold,0)=0%s
            ORDER BY queue_boost DESC,
                     queue_deferred ASC,
                     queue_root ASC,
                     queue_key ASC,
                     id ASC
            LIMIT 1
        """ % (q, tcond), ids).fetchone()
    return _row(row)


def _drive_ids(drive):
    """账号 id → 只看自己（下载并行按账号单独限制）。

    只有传入的类型名不是已存在账号时，才展开成该类型所有账号，兼容旧调用。
    """
    if not drive:
        return []
    try:
        from . import config
        if config.get_account(drive):
            return [drive]
        ids = [a.get("id") for a in config.type_accounts(drive) if a.get("id")]
        return ids or [drive]
    except Exception:
        return [drive]


def count_running_by_drive(drive):
    ids = _drive_ids(drive)
    q = ",".join("?" * len(ids))
    with _LOCK:
        c = get_conn()
        return c.execute(
            "SELECT COUNT(*) FROM download_tasks "
            "WHERE drive IN (%s) AND status IN ('running','retrying','queueing') "
            "AND COALESCE(virtual,0)=0 "
            "AND NOT (status='queueing' AND IFNULL(pause_reason,'')='concurrency')" % q,
            ids).fetchone()[0]


def count_running_transfer_by_drive(drive):
    """该网盘当前正在跑的转存内部下载数（用于转存串行，独立于手动下载）。"""
    ids = _drive_ids(drive)
    q = ",".join("?" * len(ids))
    with _LOCK:
        c = get_conn()
        return c.execute(
            "SELECT COUNT(*) FROM download_tasks "
            "WHERE drive IN (%s) AND status IN ('running','retrying','queueing') "
            "AND COALESCE(origin,'')='transfer' "
            "AND COALESCE(virtual,0)=0" % q,
            ids).fetchone()[0]


def _roots_cond(roots):
    """生成 (id IN roots OR parent_task_id IN roots) 条件与参数。"""
    q = ",".join("?" * len(roots))
    return "(id IN (%s) OR parent_task_id IN (%s))" % (q, q), \
        [int(x) for x in roots] + [int(x) for x in roots]


def active_transfer_runs():
    """活跃转存 run：[(kind, task_id, roots)]

    roots 是该 run 入队时的顶层下载任务 id；kind 为 transfer（转存中心）
    或 movie（电影转存）。
    """
    out = []
    try:
        with _LOCK:
            c = get_conn()
            for kind, sql in (
                ("transfer", "SELECT task_id, download_tasks FROM transfer_runs "
                             "WHERE status IN ('downloading','running')"),
                ("movie", "SELECT task_id, download_tasks FROM movie_runs "
                          "WHERE status IN ('downloading','running')"),
            ):
                for r in c.execute(sql):
                    try:
                        roots = [int(x) for x in json.loads(
                            r["download_tasks"] or "[]")]
                    except Exception:
                        roots = []
                    if roots:
                        out.append((kind, int(r["task_id"]), roots))
    except Exception:
        pass
    return out


def count_running_in_roots(roots):
    """某个转存 run 名下正在占并发名额的下载数。"""
    roots = [int(x) for x in (roots or [])]
    if not roots:
        return 0
    cond, vals = _roots_cond(roots)
    with _LOCK:
        c = get_conn()
        return c.execute(
            "SELECT COUNT(*) FROM download_tasks "
            "WHERE status IN ('running','retrying','queueing') "
            "AND COALESCE(origin,'')='transfer' "
            "AND COALESCE(virtual,0)=0 AND " + cond, vals).fetchone()[0]


def list_running_in_roots(roots):
    """某个转存 run 名下正在跑的任务行（按进度降序，供限流保留）。"""
    roots = [int(x) for x in (roots or [])]
    if not roots:
        return []
    cond, vals = _roots_cond(roots)
    with _LOCK:
        c = get_conn()
        rows = c.execute(
            "SELECT * FROM download_tasks "
            "WHERE status IN ('running','retrying','queueing') "
            "AND COALESCE(origin,'')='transfer' "
            "AND COALESCE(virtual,0)=0 AND " + cond, vals).fetchall()
    return [dict(r) for r in rows]


def next_pending_in_roots(drive, roots):
    """取某个转存 run 名下下一个待下载任务（按网盘与队列顺序）。"""
    roots = [int(x) for x in (roots or [])]
    if not roots:
        return None
    ids = _drive_ids(drive)
    dq = ",".join("?" * len(ids))
    cond, rv = _roots_cond(roots)
    with _LOCK:
        c = get_conn()
        row = c.execute("""
            SELECT * FROM download_tasks
            WHERE status='pending' AND drive IN (%s) AND COALESCE(virtual,0)=0
              AND COALESCE(hold,0)=0
              AND COALESCE(origin,'')='transfer'
              AND %s
            ORDER BY queue_boost DESC,
                     queue_deferred ASC,
                     queue_root ASC,
                     queue_key ASC,
                     id ASC
            LIMIT 1
        """ % (dq, cond), list(ids) + rv).fetchone()
    return _row(row)


def count_running_manual():
    """占手动下载并发名额的任务数（不含转存内部下载，两套名额独立）。"""
    with _LOCK:
        c = get_conn()
        return c.execute(
            "SELECT COUNT(*) FROM download_tasks "
            "WHERE status IN ('running','retrying','queueing') "
            "AND COALESCE(virtual,0)=0 "
            "AND COALESCE(origin,'')<>'transfer' "
            "AND NOT (status='queueing' AND IFNULL(pause_reason,'')='concurrency')"
        ).fetchone()[0]


def count_running_manual_by_drive(drive):
    """该网盘手动下载占用的并发数（不含转存内部下载）。"""
    ids = _drive_ids(drive)
    q = ",".join("?" * len(ids))
    with _LOCK:
        c = get_conn()
        return c.execute(
            "SELECT COUNT(*) FROM download_tasks "
            "WHERE drive IN (%s) AND status IN ('running','retrying','queueing') "
            "AND COALESCE(virtual,0)=0 "
            "AND COALESCE(origin,'')<>'transfer' "
            "AND NOT (status='queueing' AND IFNULL(pause_reason,'')='concurrency')" % q,
            ids).fetchone()[0]


def count_pending_normal(drive=None, exclude_id=None):
    """同网盘普通待下载任务数（未降级、未 hold、非虚拟）。"""
    conds = ["status='pending'", "COALESCE(queue_deferred,0)=0",
             "COALESCE(virtual,0)=0", "COALESCE(hold,0)=0"]
    vals = []
    if drive is not None:
        ids = _drive_ids(drive)
        conds.append("drive IN (%s)" % ",".join("?" * len(ids)))
        vals.extend(ids)
    if exclude_id is not None:
        conds.append("id<>?")
        vals.append(int(exclude_id))
    sql = "SELECT COUNT(*) FROM download_tasks WHERE " + " AND ".join(conds)
    with _LOCK:
        c = get_conn()
        return c.execute(sql, vals).fetchone()[0]


def count_deferred(drive=None):
    """同网盘已降级的待下载任务数。"""
    conds = ["status='pending'", "COALESCE(queue_deferred,0)=1",
             "COALESCE(virtual,0)=0", "COALESCE(hold,0)=0"]
    vals = []
    if drive is not None:
        ids = _drive_ids(drive)
        conds.append("drive IN (%s)" % ",".join("?" * len(ids)))
        vals.extend(ids)
    sql = "SELECT COUNT(*) FROM download_tasks WHERE " + " AND ".join(conds)
    with _LOCK:
        c = get_conn()
        return c.execute(sql, vals).fetchone()[0]


def count_running():
    """占并发名额的任务数。

    queueing 也算 —— 它们已在 aria2 队列里（waiting），
    再放新任务进去只会让 aria2 堆更多排队项。
    """
    with _LOCK:
        c = get_conn()
        return c.execute(
            "SELECT COUNT(*) FROM download_tasks "
            "WHERE status IN ('running','retrying','queueing') "
            "AND COALESCE(virtual,0)=0 "
            "AND NOT (status='queueing' AND IFNULL(pause_reason,'')='concurrency')"
        ).fetchone()[0]


def reset_running_on_start():
    """服务重启时，把上次中断的任务重新排队"""
    with _LOCK:
        c = get_conn()
        c.execute(
            "UPDATE download_tasks SET status='pending', gid=NULL "
            "WHERE status IN ('running','retrying')"
        )
        c.commit()


def stats(kind=None):
    with _LOCK:
        c = get_conn()
        out = {}
        if kind:
            rows = c.execute(
                "SELECT status, COUNT(*) FROM download_tasks WHERE kind=? GROUP BY status",
                (kind,),
            ).fetchall()
            total = c.execute(
                "SELECT COUNT(*) FROM download_tasks WHERE kind=?", (kind,)
            ).fetchone()[0]
        else:
            rows = c.execute(
                "SELECT status, COUNT(*) FROM download_tasks GROUP BY status"
            ).fetchall()
            total = c.execute("SELECT COUNT(*) FROM download_tasks").fetchone()[0]
        for st, n in rows:
            out[st] = n
        out["total"] = total
        return out


def get_setting(key, default=None):
    with _LOCK:
        c = get_conn()
        r = c.execute("SELECT value FROM app_settings WHERE key=?", (key,)).fetchone()
        return r[0] if r else default


def set_setting(key, value):
    with _LOCK:
        c = get_conn()
        c.execute(
            "INSERT INTO app_settings(key,value) VALUES(?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, str(value)),
        )
        c.commit()


# ---------- 挂载点别名 ----------
def list_mount_aliases() -> dict:
    """返回 {path: alias}"""
    with _LOCK:
        c = get_conn()
        rows = c.execute("SELECT path, alias FROM mount_aliases").fetchall()
        return {r[0]: r[1] for r in rows}


def set_mount_alias(path: str, alias: str) -> dict:
    """设置挂载点别名；空 alias 表示清除。重名（忽略大小写）会抛 ValueError。"""
    import time as _t
    alias = (alias or "").strip()
    with _LOCK:
        c = get_conn()
        if not alias:
            c.execute("DELETE FROM mount_aliases WHERE path=?", (path,))
            c.commit()
            return {"ok": True, "cleared": True}

        key = alias.lower()
        dup = c.execute(
            "SELECT path FROM mount_aliases WHERE alias_key=? AND path<>?",
            (key, path),
        ).fetchone()
        if dup:
            raise ValueError("名称已被占用：" + alias)
        c.execute(
            "INSERT INTO mount_aliases(path, alias, alias_key, updated_at) VALUES(?,?,?,?) "
            "ON CONFLICT(path) DO UPDATE SET alias=excluded.alias, "
            "alias_key=excluded.alias_key, updated_at=excluded.updated_at",
            (path, alias, key, _t.time()),
        )
        c.commit()
        return {"ok": True, "path": path, "alias": alias}


# ---------- 下载批次（保留目录结构） ----------
# ---------- 父任务下的文件明细（替代原批次） ----------
def parent_file_exists(parent_task_id, rel_path) -> bool:
    with _LOCK:
        c = get_conn()
        r = c.execute(
            "SELECT 1 FROM download_files WHERE parent_task_id=? AND rel_path=? LIMIT 1",
            (int(parent_task_id), rel_path),
        ).fetchone()
        return bool(r)


def add_parent_file(parent_task_id, drive, file_id, rel_path, file_name,
                    file_size, target_dir, is_dir=0, status="pending") -> int:
    with _LOCK:
        c = get_conn()
        c.execute(
            """INSERT OR IGNORE INTO download_files
               (parent_task_id, drive, file_id, rel_path, file_name,
                file_size, target_dir, is_dir, status, finished_at)
               VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (parent_task_id, drive, file_id, rel_path, file_name, int(file_size),
             target_dir, int(is_dir or 0), status,
             time.time() if int(is_dir or 0) and status == "done" else None),
        )
        c.commit()
        return int(c.execute("SELECT last_insert_rowid()").fetchone()[0])


def set_parent_dir_status(parent_task_id, rel_path, status="done"):
    with _LOCK:
        c = get_conn()
        c.execute(
            "UPDATE download_files SET status=? WHERE parent_task_id=? AND rel_path=?",
            (status, parent_task_id, rel_path),
        )
        c.commit()
def set_parent_file_task(parent_task_id, rel_path, task_id):
    with _LOCK:
        c = get_conn()
        c.execute(
            "UPDATE download_files SET task_id=? WHERE parent_task_id=? AND rel_path=?",
            (task_id, parent_task_id, rel_path),
        )
        c.commit()
        try:
            refresh_queue_meta(task_id, c)
        except Exception:
            pass


def list_parent_files(parent_task_id) -> list:
    with _LOCK:
        c = get_conn()
        return [dict(r) for r in c.execute(
            "SELECT * FROM download_files WHERE parent_task_id=? ORDER BY id ASC",
            (parent_task_id,),
        )]


def delete_parent_files(parent_task_id):
    with _LOCK:
        c = get_conn()
        c.execute("DELETE FROM download_files WHERE parent_task_id=?", (parent_task_id,))
        c.commit()


def create_job(name, drive, job_type, payload, interval_sec=0) -> int:
    with _LOCK:
        c = get_conn()
        cur = c.execute(
            """INSERT INTO scheduled_jobs
               (name, drive, job_type, payload, interval_sec, enabled, status,
                fail_streak, created_at)
               VALUES (?,?,?,?,?,1,'idle',0,?)""",
            (name, drive, job_type, payload, int(interval_sec or 0), time.time()),
        )
        c.commit()
        return int(cur.lastrowid)


def update_job(job_id, **fields):
    if not fields:
        return
    cols = ", ".join(f"{k}=?" for k in fields)
    with _LOCK:
        c = get_conn()
        c.execute(f"UPDATE scheduled_jobs SET {cols} WHERE id=?",
                  list(fields.values()) + [job_id])
        c.commit()


def get_job(job_id):
    with _LOCK:
        c = get_conn()
        return _row(c.execute("SELECT * FROM scheduled_jobs WHERE id=?", (job_id,)).fetchone())


def list_jobs():
    with _LOCK:
        c = get_conn()
        return [dict(r) for r in c.execute(
            "SELECT * FROM scheduled_jobs ORDER BY id DESC")]


def delete_job(job_id):
    with _LOCK:
        c = get_conn()
        c.execute("DELETE FROM scheduled_jobs WHERE id=?", (job_id,))
        c.execute("DELETE FROM job_runs WHERE job_id=?", (job_id,))
        c.commit()


def reset_running_jobs():
    """服务重启：把上次中断的 running job 复位，避免永久卡住。"""
    with _LOCK:
        c = get_conn()
        c.execute("UPDATE scheduled_jobs SET status='idle' "
                  "WHERE status='running'")
        c.execute("UPDATE job_runs SET status='failed', "
                  "error=COALESCE(error,'服务重启中断') WHERE status='running'")
        c.commit()


def due_jobs(now=None):
    """到点该跑的：启用 + 有间隔 + 不在跑 + 到时间"""
    t = now or time.time()
    with _LOCK:
        c = get_conn()
        rows = c.execute(
            """SELECT * FROM scheduled_jobs
               WHERE enabled=1 AND interval_sec>0
                 AND status!='running' AND status!='stopped'
                 AND (next_run_at IS NULL OR next_run_at<=?)""",
            (t,),
        )
        return [dict(r) for r in rows]


# ---------- 运行历史 ----------
def start_run(job_id, total=0) -> int:
    with _LOCK:
        c = get_conn()
        cur = c.execute(
            "INSERT INTO job_runs (job_id, status, started_at, total) VALUES (?,?,?,?)",
            (job_id, "running", time.time(), int(total)),
        )
        c.commit()
        return int(cur.lastrowid)


def finish_run(run_id, status, saved=0, kept=0, error=None):
    with _LOCK:
        c = get_conn()
        c.execute(
            """UPDATE job_runs SET status=?, finished_at=?, saved=?, kept=?, error=?
               WHERE id=?""",
            (status, time.time(), int(saved), int(kept), error, run_id),
        )
        c.commit()


def list_runs(job_id=None, limit=50):
    with _LOCK:
        c = get_conn()
        if job_id:
            rows = c.execute(
                "SELECT * FROM job_runs WHERE job_id=? ORDER BY id DESC LIMIT ?",
                (job_id, limit)).fetchall()
        else:
            rows = c.execute(
                "SELECT * FROM job_runs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]


def clear_runs(job_id=None):
    with _LOCK:
        c = get_conn()
        if job_id:
            c.execute("DELETE FROM job_runs WHERE job_id=?", (job_id,))
        else:
            c.execute("DELETE FROM job_runs")
        c.commit()


def batch_update(kind=None, statuses=None, exclude_origin=None, **fields) -> int:
    """按状态批量更新（单条 SQL），返回受影响行数"""
    if not fields:
        return 0
    sets = ", ".join(f"{k}=?" for k in fields)
    vals = list(fields.values())
    conds, cvals = [], []
    if kind:
        conds.append("kind=?")
        cvals.append(kind)
    if statuses:
        ph = ",".join("?" * len(statuses))
        conds.append(f"status IN ({ph})")
        cvals.extend(statuses)
    if exclude_origin:
        conds.append("COALESCE(origin,'')<>?")
        cvals.append(exclude_origin)
    where = (" WHERE " + " AND ".join(conds)) if conds else ""
    with _LOCK:
        c = get_conn()
        cur = c.execute(f"UPDATE download_tasks SET {sets}{where}", vals + cvals)
        c.commit()
        return int(cur.rowcount or 0)


def batch_delete(kind=None, statuses=None) -> int:
    """按 kind + 状态批量删除任务记录（单条 SQL），返回删除行数

    kind 语义：
      download / None → download_tasks
      upload         → upload_files（+ 清空的批次）
      all            → 两张表都删
    """
    total = 0
    with _LOCK:
        c = get_conn()

        # ---- 下载侧 ----
        if kind in (None, "download", "all"):
            conds, vals = [], []
            if kind == "download":
                conds.append("kind=?")
                vals.append("download")
            if statuses:
                ph = ",".join("?" * len(statuses))
                conds.append(f"status IN ({ph})")
                vals.extend(statuses)
            where = (" WHERE " + " AND ".join(conds)) if conds else ""

            # 先把要删的任务 id 落到临时表，再按 id 删文件记录。
            # 全程单条 SQL，不把 id 拉到 Python，几十万条也是秒级。
            if statuses is None and kind in (None, "all"):
                # 全量清空：三张表直接清空
                cur = c.execute("DELETE FROM download_tasks")
                total += int(cur.rowcount or 0)
                c.execute("DELETE FROM download_files")
            else:
                c.execute("DROP TABLE IF EXISTS temp_del_tids")
                c.execute("CREATE TEMP TABLE temp_del_tids (id INTEGER PRIMARY KEY)")
                c.execute("INSERT INTO temp_del_tids (id) SELECT id FROM download_tasks"
                          + where, vals)

                cur = c.execute("DELETE FROM download_tasks" + where, vals)
                total += int(cur.rowcount or 0)

                # 走 idx_dlf_task 索引：子文件任务对应的明细
                c.execute("DELETE FROM download_files "
                          "WHERE task_id IN (SELECT id FROM temp_del_tids)")
                # 关键：父任务被删时，它名下的明细（含空目录）也必须一起删，
                # 否则会留下 parent_task_id 指向已删任务的孤儿记录。
                c.execute("DELETE FROM download_files "
                          "WHERE parent_task_id IN (SELECT id FROM temp_del_tids)")
                c.execute("DROP TABLE IF EXISTS temp_del_tids")

        # ---- 上传侧 ----
        if kind in ("upload", "all"):
            conds, vals = [], []
            if statuses:
                ph = ",".join("?" * len(statuses))
                conds.append(f"status IN ({ph})")
                vals.extend(statuses)
            where = (" WHERE " + " AND ".join(conds)) if conds else ""
            try:
                _bids = [int(r[0]) for r in c.execute(
                    "SELECT DISTINCT batch_id FROM upload_files" + where, vals)]
            except Exception:
                _bids = []
            cur = c.execute("DELETE FROM upload_files" + where, vals)
            total += int(cur.rowcount or 0)
            # 清掉没有子文件的空批次
            c.execute(
                "DELETE FROM upload_batches WHERE id NOT IN "
                "(SELECT DISTINCT batch_id FROM upload_files WHERE batch_id IS NOT NULL)"
            )
            c.commit()
            for _b in _bids:
                rebuild_upload_dir_stats(_b)
            return total

        c.commit()
    return total


# ---------- 上传批次（P8） ----------
def create_upload_batch(drive, base_dir, target_id, total=0,
                        display_name=None, instant=1, hold=0) -> int:
    with _LOCK:
        c = get_conn()
        cur = c.execute(
            """INSERT INTO upload_batches
               (drive, base_dir, target_id, display_name, total, instant,
                created_at, hold)
               VALUES (?,?,?,?,?,?,?,?)""",
            (drive, base_dir, str(target_id or "0"), display_name,
             int(total), 1 if instant else 0, time.time(), int(hold or 0)),
        )
        c.commit()
        return int(cur.lastrowid)


def _dir_stats_add_one(c, batch_id, rel_path, size, group, is_dir):
    """新增一条文件/目录时增量更新目录统计（O(路径深度)）。"""
    rel = (rel_path or "").strip("/")
    if not rel:
        return
    dirs = list(_upload_dir_ancestors(rel))
    if is_dir:
        dirs.append(rel)
        size = 0
    now = time.time()
    for d in dirs:
        c.execute(
            "INSERT INTO upload_dir_stats(batch_id,rel_path,total_size,"
            "running_size,done_size,failed_size,updated_at)"
            " VALUES(?,?,?,?,?,?,?)"
            " ON CONFLICT(batch_id,rel_path) DO UPDATE SET"
            " total_size=total_size+excluded.total_size,"
            " running_size=running_size+excluded.running_size,"
            " done_size=done_size+excluded.done_size,"
            " failed_size=failed_size+excluded.failed_size,"
            " updated_at=excluded.updated_at",
            (int(batch_id), d, int(size) if not is_dir else 0,
             int(size) if (not is_dir and group == "running") else 0,
             int(size) if (not is_dir and group == "done") else 0,
             int(size) if (not is_dir and group == "failed") else 0,
             now),
        )


def add_upload_file(batch_id, drive, rel_path, local_path, file_name,
                    file_size, task_id=None, remote_parent=None,
                    is_dir=0, parent_rel=None) -> int:
    with _LOCK:
        c = get_conn()
        cur = c.execute(
            """INSERT OR IGNORE INTO upload_files
               (batch_id, task_id, drive, rel_path, local_path, file_name,
                file_size, remote_parent, is_dir, parent_rel)
               VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (batch_id, task_id, drive, rel_path, local_path, file_name,
             int(file_size), remote_parent, 1 if is_dir else 0, parent_rel),
        )
        c.commit()
        if cur.rowcount == 1:
            _dir_stats_add_one(
                c, batch_id, rel_path, int(file_size or 0),
                "running", bool(is_dir))
            c.commit()
            return int(cur.lastrowid)
        # INSERT OR IGNORE 未插入时 lastrowid 是上一条任意 INSERT 的 id，不能直接用
        row = c.execute(
            "SELECT id FROM upload_files WHERE batch_id=? AND rel_path=?",
            (int(batch_id), rel_path)).fetchone()
        return int(row[0]) if row else 0


def bulk_add_upload_files(rows, rebuild=True) -> int:
    """批量插入上传明细，避免几万文件逐条 commit。

    rebuild=False 时由调用方在全部插入后统一重建目录统计，
    避免分块写入时每块都全量扫描一遍。
    """
    if not rows:
        return 0
    with _LOCK:
        c = get_conn()
        cur = c.executemany(
            """INSERT OR IGNORE INTO upload_files
               (batch_id, drive, rel_path, local_path, file_name,
                file_size, remote_parent, is_dir, parent_rel)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            rows,
        )
        c.commit()
        if rebuild:
            try:
                for bid in {int(r[0]) for r in rows}:
                    rebuild_upload_dir_stats(bid)
            except Exception:
                pass
        return cur.rowcount


def _upload_dir_ancestors(rel_path):
    rel = (rel_path or "").strip("/")
    segs = [x for x in rel.split("/") if x]
    return ["/".join(segs[:i]) for i in range(1, len(segs))]


def _upload_group_for_status(status):
    if status == "done":
        return "done"
    if status == "failed":
        return "failed"
    return "running"


def _dir_stats_move_conn(c, batch_id, rel_path, size, old_status, new_status):
    og = _upload_group_for_status(old_status)
    ng = _upload_group_for_status(new_status)
    if og == ng:
        return
    cols = {"running": "running_size", "done": "done_size", "failed": "failed_size"}
    old_col, new_col = cols[og], cols[ng]
    now = time.time()
    for d in _upload_dir_ancestors(rel_path):
        c.execute(
            "UPDATE upload_dir_stats SET " + old_col + "=" + old_col + "-?,"
            " " + new_col + "=" + new_col + "+?, updated_at=?"
            " WHERE batch_id=? AND rel_path=?",
            (int(size), int(size), now, int(batch_id), d),
        )


def rebuild_upload_dir_stats(batch_id=None) -> int:
    """按 upload_files 重算目录分租大小（total/running/done/failed）。"""
    with _LOCK:
        c = get_conn()
        where = "" if batch_id is None else " WHERE batch_id=?"
        vals = () if batch_id is None else (int(batch_id),)
        rows = c.execute(
            "SELECT batch_id,rel_path,status,file_size,is_dir FROM upload_files"
            + where, vals).fetchall()
        stats = {}

        def add(bid, d, total, grp, size):
            st = stats.setdefault((bid, d), [0, 0, 0, 0])
            st[0] += total
            st[{"running": 1, "done": 2, "failed": 3}[grp]] += size

        dirs = set()
        for r in rows:
            bid = int(r["batch_id"])
            rel = (r["rel_path"] or "").strip("/")
            if not rel:
                continue
            if int(r["is_dir"] or 0) == 1:
                dirs.add((bid, rel))
                for d in _upload_dir_ancestors(rel):
                    dirs.add((bid, d))
                continue
            size = int(r["file_size"] or 0)
            grp = _upload_group_for_status(r["status"])
            for d in _upload_dir_ancestors(rel):
                add(bid, d, size, grp, size)
        for key in dirs:
            stats.setdefault(key, [0, 0, 0, 0])
        if batch_id is None:
            c.execute("DELETE FROM upload_dir_stats")
        else:
            c.execute("DELETE FROM upload_dir_stats WHERE batch_id=?",
                      (int(batch_id),))
        now = time.time()
        for (bid, d), v in stats.items():
            c.execute(
                "INSERT INTO upload_dir_stats(batch_id,rel_path,total_size,"
                "running_size,done_size,failed_size,updated_at)"
                " VALUES(?,?,?,?,?,?,?)",
                (bid, d, int(v[0]), int(v[1]), int(v[2]), int(v[3]), now),
            )
        c.commit()
        return len(stats)


def sync_upload_tasks(batch_id=None) -> int:
    """把 upload_files 聚合到 upload_tasks（SQL 聚合，避免大目录逐行 Python 扫描）。"""
    with _LOCK:
        c = get_conn()
        where = "" if batch_id is None else " WHERE batch_id=?"
        vals = () if batch_id is None else (int(batch_id),)
        rows = c.execute(
            """WITH f AS (
                 SELECT batch_id, drive,
                        CASE WHEN instr(rel_path, '/') > 0
                             THEN substr(rel_path, 1, instr(rel_path, '/') - 1)
                             ELSE rel_path END AS top,
                        rel_path, status, progress, hash_progress, hash_speed,
                        file_size, COALESCE(error, hash_error) AS err,
                        is_dir, virtual, remote_id, started_at, finished_at,
                        hash_status
                 FROM upload_files""" + where + """
               )
               SELECT batch_id, drive, top,
                 COUNT(*) n,
                 MAX(CASE WHEN instr(rel_path,'/') > 0 OR is_dir=1
                          THEN 1 ELSE 0 END) is_dir,
                 SUM(CASE WHEN status='running' THEN 1 ELSE 0 END) c_running,
                 SUM(CASE WHEN status='retrying' THEN 1 ELSE 0 END) c_retrying,
                 SUM(CASE WHEN status='pending' THEN 1 ELSE 0 END) c_pending,
                 SUM(CASE WHEN status='paused' THEN 1 ELSE 0 END) c_paused,
                 SUM(CASE WHEN status='failed' THEN 1 ELSE 0 END) c_failed,
                 SUM(CASE WHEN status='done' THEN 1 ELSE 0 END) c_done,
                 SUM(CASE WHEN is_dir=0 THEN 1 ELSE 0 END) c_files,
                 SUM(CASE WHEN is_dir=0 AND status='pending'
                          AND hash_status='hashing' THEN 1 ELSE 0 END) c_hashing,
                 SUM(CASE WHEN status IN ('running','queueing','retrying')
                          THEN 1 ELSE 0 END) c_uploading,
                 COALESCE(SUM(file_size),0) size,
                 COALESCE(SUM(CASE WHEN status='done' THEN file_size ELSE 0 END),0) done_size,
                 COALESCE(SUM(CASE WHEN status='failed' THEN file_size ELSE 0 END),0) failed_size,
                 COALESCE(SUM(CASE WHEN status='failed'
                                   THEN file_size * progress / 100.0 ELSE 0 END),0) failed_have,
                 COALESCE(SUM(CASE WHEN status='done' THEN file_size
                                   ELSE file_size * progress / 100.0 END),0) done_bytes,
                 COALESCE(SUM(CASE WHEN status IN ('pending','running','paused','retrying','queueing')
                                   THEN file_size ELSE 0 END),0) running_size,
                 COALESCE(SUM(CASE WHEN status IN ('pending','running','paused','retrying','queueing')
                                   THEN file_size * progress / 100.0 ELSE 0 END),0) running_have,
                 COALESCE(SUM(CASE WHEN is_dir=0 THEN
                   CASE WHEN status='done' OR hash_status='hashed' THEN file_size
                        WHEN hash_status IN ('hashing','paused','failed')
                          THEN file_size * COALESCE(hash_progress,0) / 100.0
                        ELSE 0 END ELSE 0 END),0) hash_have,
                 COALESCE(SUM(CASE WHEN is_dir=0 THEN file_size ELSE 0 END),0) hash_total,
                 COALESCE(SUM(CASE WHEN is_dir=0 AND status IN ('done','failed')
                                        AND started_at IS NOT NULL
                                        AND finished_at IS NOT NULL
                                   THEN MAX(0.0, finished_at - started_at)
                                   ELSE 0 END),0) duration_sec,
                 MIN(CASE WHEN is_dir=0 THEN started_at END) started_at,
                 COALESCE(MAX(CASE WHEN is_dir=0 THEN hash_speed ELSE 0 END),0) hash_speed,
                 MAX(CASE WHEN is_dir=0 THEN hash_status END) hash_status,
                 MAX(finished_at) max_finished,
                 MAX(CASE WHEN status='done' THEN finished_at END) max_done_finished,
                 MIN(CASE WHEN status='failed' THEN finished_at END) min_failed_finished,
                 MAX(CASE WHEN instr(rel_path,'/') = 0 THEN remote_id END) remote_id,
                 MIN(COALESCE(virtual,0)) virtual,
                 MAX(err) error
               FROM f
               GROUP BY batch_id, drive, top""",
            vals,
        ).fetchall()
        now = time.time()
        keep = set()
        for r in rows:
            top = r["top"]
            if not top:
                continue
            running = int(r["c_running"] or 0) + int(r["c_retrying"] or 0)
            pending = int(r["c_pending"] or 0)
            paused = int(r["c_paused"] or 0)
            failed = int(r["c_failed"] or 0)
            if running:
                status = "running"
            elif (int(r["c_hashing"] or 0) > 0
                  and int(r["c_uploading"] or 0) == 0):
                status = "hashing"
            elif pending:
                status = "pending"
            elif paused:
                status = "paused"
            elif failed:
                status = "failed"
            else:
                status = "done"
            size = int(r["size"] or 0)
            if size:
                prog = round(float(r["done_bytes"] or 0) / size * 100.0, 2)
            else:
                prog = 100.0 if status == "done" else 0.0
            _hash_total = int(r["hash_total"] or 0)
            hprog = (round(float(r["hash_have"] or 0) / _hash_total * 100.0, 2)
                     if _hash_total > 0 else 0.0)
            if status == "failed" and r["min_failed_finished"]:
                finished_at = float(r["min_failed_finished"])
            else:
                finished_at = float(r["max_finished"] or 0) or None
            c.execute(
                """INSERT INTO upload_tasks
                   (batch_id,drive,rel_path,name,is_dir,status,progress,hash_progress,
                    hash_speed,hash_status,running_size,running_have,error,
                    file_size,remote_id,virtual,finished_at,
                    done_finished_at,failed_finished_at,
                    c_files,c_done,c_failed,c_running,c_pending,c_paused,
                    c_retrying,c_hashing,c_uploading,
                    done_size,failed_size,done_have,failed_have,duration_sec,started_at,
                    created_at,updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(batch_id,rel_path) DO UPDATE SET
                     drive=excluded.drive, name=excluded.name,
                     is_dir=excluded.is_dir, status=excluded.status,
                     progress=excluded.progress, hash_progress=excluded.hash_progress,
                     hash_speed=excluded.hash_speed,
                     hash_status=excluded.hash_status,
                     running_size=excluded.running_size,
                     running_have=excluded.running_have,
                     error=excluded.error,
                     file_size=excluded.file_size, remote_id=excluded.remote_id,
                     virtual=excluded.virtual, finished_at=excluded.finished_at,
                     done_finished_at=excluded.done_finished_at,
                     failed_finished_at=excluded.failed_finished_at,
                     c_files=excluded.c_files, c_done=excluded.c_done,
                     c_failed=excluded.c_failed, c_running=excluded.c_running,
                     c_pending=excluded.c_pending, c_paused=excluded.c_paused,
                     c_retrying=excluded.c_retrying, c_hashing=excluded.c_hashing,
                     c_uploading=excluded.c_uploading,
                     done_size=excluded.done_size, failed_size=excluded.failed_size,
                     done_have=excluded.done_have, failed_have=excluded.failed_have,
                     duration_sec=excluded.duration_sec,
                     started_at=excluded.started_at,
                     updated_at=excluded.updated_at""",
                (int(r["batch_id"]), r["drive"], top, top, int(r["is_dir"] or 0),
                 status, prog, hprog,
                 float(r["hash_speed"] or 0), r["hash_status"],
                 int(r["running_size"] or 0),
                 float(r["running_have"] or 0), r["error"], size, r["remote_id"],
                 int(r["virtual"] or 0), finished_at,
                 float(r["max_done_finished"] or 0) or None,
                 float(r["min_failed_finished"] or 0) or None,
                 int(r["c_files"] or 0), int(r["c_done"] or 0),
                 int(r["c_failed"] or 0), int(r["c_running"] or 0),
                 int(r["c_pending"] or 0), int(r["c_paused"] or 0),
                 int(r["c_retrying"] or 0), int(r["c_hashing"] or 0),
                 int(r["c_uploading"] or 0), int(r["done_size"] or 0),
                 int(r["failed_size"] or 0), float(r["done_bytes"] or 0),
                 float(r["failed_have"] or 0), float(r["duration_sec"] or 0),
                 r["started_at"], now, now),
            )
            keep.add((int(r["batch_id"]), top))
        if batch_id is None:
            existing = c.execute(
                "SELECT id,batch_id,rel_path FROM upload_tasks").fetchall()
        else:
            existing = c.execute(
                "SELECT id,batch_id,rel_path FROM upload_tasks WHERE batch_id=?",
                (int(batch_id),)).fetchall()
        for r in existing:
            if (int(r["batch_id"]), r["rel_path"]) not in keep:
                c.execute("DELETE FROM upload_tasks WHERE id=?", (r["id"],))
        c.commit()
        return len(keep)


def _close_active_segments_conn(c, where_sql, vals, now):
    """暂停/结束时把当前活动片段 [active_since, now] 记入 active_segments。"""
    rows = c.execute(
        "SELECT id,active_since,active_sec,active_segments FROM upload_files "
        "WHERE active_since IS NOT NULL AND " + where_sql, vals).fetchall()
    for r in rows:
        try:
            s = float(r["active_since"] or 0)
            e = float(now)
            if s <= 0 or e <= s:
                c.execute("UPDATE upload_files SET active_since=NULL WHERE id=?",
                          (int(r["id"]),))
                continue
            segs = str(r["active_segments"] or "")
            seg = "%.3f:%.3f" % (s, e)
            segs = (segs + "," + seg) if segs else seg
            c.execute(
                "UPDATE upload_files SET active_since=NULL, "
                "active_sec=COALESCE(active_sec,0)+?, active_segments=?, "
                "updated_at=? WHERE id=?",
                (max(0.0, e - s), segs, now, int(r["id"])))
        except Exception:
            pass


def _upload_hash_fraction(status, hash_status, hash_progress) -> float:
    """单个文件已校验比例（0~1）；已校验/已完成计 100%。"""
    if status == "done" or hash_status == "hashed":
        return 1.0
    if hash_status in ("hashing", "paused", "failed"):
        try:
            return max(0.0, min(1.0, float(hash_progress or 0) / 100.0))
        except Exception:
            return 0.0
    return 0.0


def update_upload_file(**fields):
    """按 id 或 (batch_id, rel_path) 更新"""
    if not fields:
        return
    uid = fields.pop("id", None)
    bid = fields.pop("batch_id", None)
    rel = fields.pop("rel_path", None)
    fields["updated_at"] = __import__("time").time()
    if fields.get("status") in ("done", "failed") and "finished_at" not in fields:
        fields["finished_at"] = fields["updated_at"]
    with _LOCK:
        c = get_conn()
        old = None
        if any(k in fields for k in ("status", "progress",
                                     "hash_progress", "hash_status")):
            _cols = ("id,batch_id,rel_path,status,file_size,is_dir,progress,"
                     "hash_progress,hash_status,started_at,finished_at,"
                     "active_since,active_sec,active_segments")
            if uid is not None:
                old = _row(c.execute(
                    f"SELECT {_cols} FROM upload_files WHERE id=?", (int(uid),)).fetchone())
            elif bid is not None and rel is not None:
                old = _row(c.execute(
                    f"SELECT {_cols} FROM upload_files WHERE batch_id=? AND rel_path=?",
                    (int(bid), rel)).fetchone())
        # 同一次运行内进度只增不减：忽略迟到的旧进度值（reset 到 0 仍允许）
        if (old and "progress" in fields and "status" not in fields
                and not int(old.get("is_dir") or 0)
                and old.get("status") == "running"):
            try:
                _np = float(fields.get("progress") or 0)
                _op = float(old.get("progress") or 0)
                if 0 < _np < _op:
                    fields["progress"] = _op
            except Exception:
                pass
        # 进入哈希/上传阶段：补记开始时间与当前活动片段起点
        if old and not int(old.get("is_dir") or 0):
            _ns = fields.get("status", old.get("status"))
            _nh = fields.get("hash_status", old.get("hash_status"))
            if _ns == "running" or _nh == "hashing":
                if old.get("started_at") is None:
                    fields["started_at"] = fields["updated_at"]
                if old.get("active_since") is None and "active_since" not in fields:
                    fields["active_since"] = fields["updated_at"]
            # 文件完成（含秒传/失败）：闭合当前活动片段，暂停时间不计入
            if ("status" in fields and old.get("status") not in ("done", "failed")
                    and fields.get("status") in ("done", "failed")):
                _as = old.get("active_since")
                if _as is not None:
                    _fin = float(fields.get("finished_at") or fields["updated_at"])
                    _s = float(_as)
                    _dur = max(0.0, _fin - _s)
                    _segs = str(old.get("active_segments") or "")
                    _seg = "%.3f:%.3f" % (_s, _fin)
                    _segs = (_segs + "," + _seg) if _segs else _seg
                    fields["active_since"] = None
                    fields["active_sec"] = float(old.get("active_sec") or 0) + _dur
                    fields["active_segments"] = _segs
        sets = ", ".join(f"{k}=?" for k in fields)
        if not fields:
            return
        if uid is not None:
            c.execute(f"UPDATE upload_files SET {sets} WHERE id=?", list(fields.values()) + [uid])
        elif bid is not None and rel is not None:
            c.execute(f"UPDATE upload_files SET {sets} WHERE batch_id=? AND rel_path=?",
                      list(fields.values()) + [bid, rel])
        # 进度变化时同步增量更新 upload_tasks，避免任务行要等 5 秒聚合才变化
        if (old and "progress" in fields and "status" not in fields
                and not int(old.get("is_dir") or 0)
                and old.get("status") in ("pending", "running", "paused",
                                          "retrying", "queueing")):
            try:
                _op = float(old.get("progress") or 0)
                _np = float(fields.get("progress") or 0)
                _rel = str(old.get("rel_path") or "")
                _top = _rel.split("/", 1)[0] if "/" in _rel else _rel
                _delta = int(old.get("file_size") or 0) * (_np - _op) / 100.0
                if _top and _delta:
                    c.execute(
                        """UPDATE upload_tasks SET
                             running_have=MAX(0.0, COALESCE(running_have,0)+?),
                             progress=CASE WHEN COALESCE(file_size,0)>0
                               THEN ROUND(MIN(100.0, MAX(0.0,
                                 (COALESCE(done_size,0)+MAX(0.0, COALESCE(running_have,0)+?)
                                  +COALESCE(failed_have,0))/file_size*100.0)), 2)
                               ELSE progress END,
                             updated_at=?
                           WHERE batch_id=? AND rel_path=?""",
                        (float(_delta), float(_delta),
                         fields["updated_at"], int(old["batch_id"]), _top))
            except Exception:
                pass
        # 哈希进度/状态变化时同步增量更新 upload_tasks，文件夹校验进度按字节加权
        if (old and not int(old.get("is_dir") or 0)
                and any(k in fields for k in ("status", "hash_progress",
                                              "hash_status"))):
            try:
                _old_frac = _upload_hash_fraction(
                    old.get("status"), old.get("hash_status"),
                    old.get("hash_progress"))
                _new_frac = _upload_hash_fraction(
                    fields.get("status", old.get("status")),
                    fields.get("hash_status", old.get("hash_status")),
                    fields.get("hash_progress", old.get("hash_progress")))
                _fdelta = int(old.get("file_size") or 0) * (_new_frac - _old_frac)
                _rel = str(old.get("rel_path") or "")
                _top = _rel.split("/", 1)[0] if "/" in _rel else _rel
                if _top and _fdelta:
                    c.execute(
                        """UPDATE upload_tasks SET
                             hash_progress=CASE WHEN COALESCE(file_size,0)>0
                               THEN ROUND(MIN(100.0, MAX(0.0,
                                 (COALESCE(hash_progress,0)*file_size/100.0+?)
                                 /file_size*100.0)), 2)
                               ELSE hash_progress END,
                             updated_at=?
                           WHERE batch_id=? AND rel_path=?""",
                        (float(_fdelta), fields["updated_at"],
                         int(old["batch_id"]), _top))
            except Exception:
                pass
        # 文件开始/完成时维护 upload_tasks 的最早开始时间（任务耗时为时间跨度，不是相加）
        if (old and not int(old.get("is_dir") or 0)
                and (fields.get("started_at") or old.get("started_at"))):
            try:
                _st_at = fields.get("started_at") or old.get("started_at")
                _rel = str(old.get("rel_path") or "")
                _top = _rel.split("/", 1)[0] if "/" in _rel else _rel
                if _top:
                    c.execute(
                        "UPDATE upload_tasks SET "
                        "started_at=CASE WHEN started_at IS NULL OR started_at > ? "
                        "THEN ? ELSE started_at END, updated_at=? "
                        "WHERE batch_id=? AND rel_path=?",
                        (float(_st_at), float(_st_at), fields["updated_at"],
                         int(old["batch_id"]), _top))
            except Exception:
                pass
        c.commit()
        if (old and "status" in fields and not int(old.get("is_dir") or 0)
                and old.get("status") != fields.get("status")):
            _dir_stats_move_conn(
                c, old["batch_id"], old["rel_path"], int(old.get("file_size") or 0),
                old.get("status"), fields.get("status"))
            c.commit()


def get_upload_file(uid):
    """按 id 取一条上传记录"""
    with _LOCK:
        c = get_conn()
        return _row(c.execute("SELECT * FROM upload_files WHERE id=?", (int(uid),)).fetchone())


def get_upload_file_by_rel(batch_id, rel_path):
    """按 (batch_id, rel_path) 取一条上传记录（唯一索引点查）。"""
    with _LOCK:
        c = get_conn()
        return _row(c.execute(
            "SELECT * FROM upload_files WHERE batch_id=? AND rel_path=?",
            (int(batch_id), str(rel_path or ""))).fetchone())


def list_active_upload_timings():
    """已开始但未结束的上传文件（用于实时计算任务耗时）。"""
    with _LOCK:
        c = get_conn()
        return [dict(r) for r in c.execute(
            "SELECT id,batch_id,rel_path,started_at FROM upload_files "
            "WHERE started_at IS NOT NULL AND COALESCE(is_dir,0)=0 "
            "AND COALESCE(virtual,0)=0 "
            "AND status IN ('pending','running','paused','retrying','queueing')")]


def list_upload_intervals_prefix(batch_id, rel_prefix=None):
    """取某目录子树下所有文件的活动时间片段数据（用于计算文件夹总耗时）。"""
    with _LOCK:
        c = get_conn()
        sql = ("SELECT rel_path,status,hash_status,started_at,finished_at,"
               "active_since,active_sec,active_segments FROM upload_files "
               "WHERE batch_id=? AND COALESCE(is_dir,0)=0 "
               "AND COALESCE(virtual,0)=0")
        vals = [int(batch_id)]
        rp = str(rel_prefix or "").strip("/")
        if rp:
            sql += " AND (rel_path=? OR rel_path LIKE ? ESCAPE '\\')"
            vals.extend([rp, _like_prefix(rp)])
        return [dict(r) for r in c.execute(sql, vals)]


def get_upload_batch(batch_id):
    with _LOCK:
        c = get_conn()
        return _row(c.execute("SELECT * FROM upload_batches WHERE id=?", (batch_id,)).fetchone())


def list_upload_files(batch_id) -> list:
    with _LOCK:
        c = get_conn()
        return [dict(r) for r in c.execute(
            "SELECT * FROM upload_files WHERE batch_id=? ORDER BY rel_path", (batch_id,))]


def latest_upload_batch(drive=None):
    with _LOCK:
        c = get_conn()
        if drive:
            r = c.execute("SELECT id FROM upload_batches WHERE drive=? ORDER BY id DESC LIMIT 1",
                          (drive,)).fetchone()
        else:
            r = c.execute("SELECT id FROM upload_batches ORDER BY id DESC LIMIT 1").fetchone()
        return int(r["id"]) if r else None


def claim_pending_uploads(limit=20) -> list:
    """原子领取待上传条目：先取候选，再逐条 CAS 改为 running。
    只有真正把 status 从 pending 改成 running 的进程/线程才能拿到该条，
    避免调度循环每轮重复捞到同一批任务（线程爆炸）。"""
    out = []
    with _LOCK:
        c = get_conn()
        rows = c.execute(
            """SELECT uf.*, ub.target_id AS remote_parent
               FROM upload_files uf
               JOIN upload_batches ub ON ub.id = uf.batch_id
               WHERE uf.status = 'pending'
                 AND COALESCE(uf.is_dir, 0) = 0
                 AND COALESCE(uf.virtual, 0) = 0
               ORDER BY uf.id
               LIMIT ?""",
            (int(limit),),
        ).fetchall()
        for r in rows:
            d0 = dict(r)
            cur = c.execute(
                "UPDATE upload_files SET status='running', progress=0, error=NULL "
                "WHERE id=? AND status='pending'",
                (d0["id"],),
            )
            if cur.rowcount == 1:
                d0["status"] = "running"
                out.append(d0)
        c.commit()
    return out


def claim_pending_hashes(limit=20) -> list:
    """原子领取「需要算哈希」的条目：hash_status IS NULL 且 status='pending'。
    领取后置 hash_status='hashing'。"""
    out = []
    with _LOCK:
        c = get_conn()
        rows = c.execute(
            """SELECT uf.*, ub.target_id AS remote_parent, ub.instant AS instant
               FROM upload_files uf
               JOIN upload_batches ub ON ub.id = uf.batch_id
               WHERE uf.status = 'pending'
                 AND COALESCE(uf.is_dir, 0) = 0
                 AND COALESCE(uf.virtual, 0) = 0
                 AND COALESCE(ub.hold, 0) = 0
                 AND (uf.hash_status IS NULL OR uf.hash_status = '')
               ORDER BY uf.id
               LIMIT ?""",
            (int(limit),),
        ).fetchall()
        for r in rows:
            d0 = dict(r)
            _now = time.time()
            cur = c.execute(
                "UPDATE upload_files SET hash_status='hashing', progress=0, hash_speed=0, "
                "updated_at=?, started_at=COALESCE(started_at, ?), "
                "active_since=COALESCE(active_since, ?) "
                "WHERE id=? AND (hash_status IS NULL OR hash_status='')",
                (_now, _now, _now, d0["id"]),
            )
            if cur.rowcount == 1:
                d0["hash_status"] = "hashing"
                if not d0.get("started_at"):
                    d0["started_at"] = _now
                out.append(d0)
        c.commit()
    return out


def count_hashed_pending() -> int:
    """还有多少「哈希完成、等上传」的条目（用于上传优先调度）"""
    with _LOCK:
        c = get_conn()
        r = c.execute(
            "SELECT COUNT(*) FROM upload_files "
            "WHERE status='pending' AND hash_status='hashed' "
            "AND COALESCE(is_dir,0)=0 AND COALESCE(virtual,0)=0"
        ).fetchone()
        return int(r[0]) if r else 0


def claim_hashed_uploads(limit=20) -> list:
    """取「哈希已完成」的条目去上传（status='pending' 且 hash_status='hashed'）。
    注意：这里只取候选，不置 running —— 真正开始上传（拿到并发位）时再置，"""
    out = []
    with _LOCK:
        c = get_conn()
        rows = c.execute(
            """SELECT uf.*, ub.target_id AS remote_parent,
                      ub.instant AS instant
               FROM upload_files uf
               JOIN upload_batches ub ON ub.id = uf.batch_id
               WHERE uf.status = 'pending'
                 AND COALESCE(uf.is_dir, 0) = 0
                 AND COALESCE(uf.virtual, 0) = 0
                 AND COALESCE(ub.hold, 0) = 0
                 AND uf.hash_status = 'hashed'
                 AND COALESCE(uf.probe_pending, 0) = 0
               ORDER BY uf.id
               LIMIT ?""",
            (int(limit),),
        ).fetchall()
        out = [dict(r) for r in rows]
    return out


def reset_hashing_on_start() -> int:
    """进程重启时把所有残留 hashing 重置为待算（旧进程的哈希线程已不存在）。"""
    with _LOCK:
        c = get_conn()
        _now = time.time()
        _close_active_segments_conn(c, "hash_status='hashing'", (), _now)
        cur = c.execute(
            "UPDATE upload_files SET hash_status=NULL, hash_progress=0, progress=0, hash_speed=0, updated_at=? "
            "WHERE hash_status='hashing'", (_now,))
        c.commit()
        return int(cur.rowcount or 0)


def reset_probe_pending_on_start() -> int:
    with _LOCK:
        c = get_conn()
        cur = c.execute("UPDATE upload_files SET probe_pending=0 WHERE COALESCE(probe_pending,0)=1")
        c.commit()
        return int(cur.rowcount or 0)


def reset_stale_hashing(minutes=15) -> list:
    """回收卡死的哈希任务：hashing 超过 N 分钟视为进程异常退出，重置回待算。
    没有 updated_at 的老数据一律视为 stale（升级后第一次启动会全量重置）。"""
    import time as _t
    cutoff = _t.time() - minutes * 60
    out = []
    with _LOCK:
        c = get_conn()
        rows = c.execute(
            "SELECT id FROM upload_files "
            "WHERE hash_status='hashing' "
            "  AND (updated_at IS NULL OR updated_at < ?)",
            (cutoff,),
        ).fetchall()
        for r in rows:
            cur = c.execute(
                "UPDATE upload_files SET hash_status=NULL, hash_progress=0, progress=0, hash_speed=0, updated_at=? "
                "WHERE id=? AND hash_status='hashing'",
                (_t.time(), r[0]),
            )
            if cur.rowcount == 1:
                out.append(r[0])
        c.commit()
    return out


def mark_upload_running(uid) -> bool:
    """拿到并发位后才把任务从 pending 翻成 running（CAS，防重复）"""
    with _LOCK:
        c = get_conn()
        _now = time.time()
        cur = c.execute(
            "UPDATE upload_files SET status='running', error=NULL, "
            "started_at=COALESCE(started_at, ?), "
            "active_since=COALESCE(active_since, ?), updated_at=? "
            "WHERE id=? AND status='pending'",
            (_now, _now, _now, int(uid)),
        )
        c.commit()
        return cur.rowcount == 1


def list_pending_uploads(limit=20) -> list:
    """取待上传条目（附带批次的目标目录）"""
    with _LOCK:
        c = get_conn()
        rows = c.execute(
            """SELECT uf.*, ub.target_id AS remote_parent
               FROM upload_files uf
               JOIN upload_batches ub ON ub.id = uf.batch_id
               WHERE uf.status = 'pending'
                 AND COALESCE(uf.is_dir, 0) = 0
                 AND COALESCE(uf.virtual, 0) = 0
               ORDER BY uf.id
               LIMIT ?""",
            (int(limit),),
        ).fetchall()
        return [dict(r) for r in rows]


def set_upload_files_status(batch_id, top, status, only_from=None) -> int:
    """按批次 + 顶层条目批量改状态。top=None 表示整批。"""
    with _LOCK:
        c = get_conn()
        where = ["batch_id=?"]
        vals = [int(batch_id)]
        if top:
            where.append("(rel_path=? OR rel_path LIKE ? ESCAPE '\\')")
            vals.extend([top, _like_prefix(top)])
        if only_from:
            where.append("status IN (" + ",".join("?" * len(only_from)) + ")")
            vals.extend(list(only_from))
        if status == "paused":
            # 暂停前闭合活动片段（须在状态改为 paused 之前按旧状态筛选）
            _close_active_segments_conn(
                c, " AND ".join(where), vals, time.time())
        cur = c.execute("UPDATE upload_files SET status=? WHERE " + " AND ".join(where),
                        [status] + vals)
        if status == "paused":
            _now = time.time()
            where2 = ["batch_id=?"]
            vals2 = [int(batch_id)]
            if top:
                where2.append("(rel_path=? OR rel_path LIKE ? ESCAPE '\\')")
                vals2.extend([top, _like_prefix(top)])
            c.execute(
                "UPDATE upload_files SET hash_status='paused', "
                "progress=0, hash_speed=0, updated_at=? WHERE " + " AND ".join(where2)
                + " AND hash_status='hashing'",
                [_now] + vals2,
            )
        c.commit()
        return cur.rowcount


def get_upload_task(task_id):
    with _LOCK:
        c = get_conn()
        r = c.execute("SELECT * FROM upload_tasks WHERE id=?", (int(task_id),)).fetchone()
        return dict(r) if r else None


def list_upload_tasks():
    with _LOCK:
        c = get_conn()
        return [dict(r) for r in c.execute(
            "SELECT ut.* FROM upload_tasks ut "
            "LEFT JOIN upload_batches ub ON ub.id=ut.batch_id "
            "WHERE COALESCE(ub.hold,0)=0 ORDER BY ut.id ASC").fetchall()]


def delete_upload_task(task_id) -> int:
    with _LOCK:
        c = get_conn()
        cur = c.execute("DELETE FROM upload_tasks WHERE id=?", (int(task_id),))
        c.commit()
        return int(cur.rowcount or 0)


def start_all_uploads() -> int:
    """上传全部开始：pending/paused/failed → pending；清错误，保留 multipart 续传状态。"""
    with _LOCK:
        c = get_conn()
        _now = time.time()
        cur = c.execute(
            "UPDATE upload_files SET status='pending', error=NULL, updated_at=?, "
            "hash_status=CASE WHEN hash_status IN ('failed','paused') THEN NULL ELSE hash_status END, "
            "hash_progress=CASE WHEN hash_status='failed' THEN 0 ELSE hash_progress END, "
            "hash_error=CASE WHEN hash_status='failed' THEN NULL ELSE hash_error END, "
            "active_since=CASE WHEN active_since IS NULL AND "
            "  (started_at IS NOT NULL OR COALESCE(active_sec,0)>0) THEN ? ELSE active_since END "
            "WHERE status IN ('pending','paused','failed')",
            (_now, _now),
        )
        c.commit()
        try:
            for _b in [int(r[0]) for r in c.execute(
                    "SELECT DISTINCT batch_id FROM upload_files")]:
                rebuild_upload_dir_stats(_b)
        except Exception:
            pass
        return int(cur.rowcount or 0)


def pause_all_uploads(error=None, drive=None) -> int:
    """上传暂停：可按 drive 只停某个账号；error 用于空间不足提示。"""
    with _LOCK:
        c = get_conn()
        _now = time.time()
        dfilter = " AND drive=?" if drive else ""
        _st = ("pending", "running", "paused") if error is not None else ("pending", "running")
        _vals = [_now] + ((drive,) if drive else ())
        _close_active_segments_conn(
            c, "status IN ('pending','running')" + dfilter,
            ((drive,) if drive else ()), _now)
        if error is None:
            cur = c.execute(
                "UPDATE upload_files SET status='paused', updated_at=? "
                "WHERE status IN ('pending','running')" + dfilter,
                _vals)
        else:
            cur = c.execute(
                "UPDATE upload_files SET status='paused', error=?, updated_at=? "
                "WHERE status IN ('pending','running','paused')" + dfilter,
                (str(error), _now) + ((drive,) if drive else ()))
        c.execute(
            "UPDATE upload_files SET hash_status='paused', "
            "progress=0, hash_speed=0, updated_at=? WHERE hash_status='hashing'",
            (_now,),
        )
        c.commit()
        return int(cur.rowcount or 0)


def resume_upload_files(batch_id, top=None) -> int:
    """单条/子树恢复：paused → pending，并清掉空间不足错误。"""
    with _LOCK:
        c = get_conn()
        where = ["batch_id=?", "status='paused'"]
        vals = [int(batch_id)]
        if top:
            where.append("(rel_path=? OR rel_path LIKE ? ESCAPE '\\')")
            vals.extend([top, _like_prefix(top)])
        _now = time.time()
        cur = c.execute(
            "UPDATE upload_files SET status='pending', error=NULL, updated_at=?, "
            "active_since=CASE WHEN active_since IS NULL AND "
            "  (started_at IS NOT NULL OR COALESCE(active_sec,0)>0) THEN ? ELSE active_since END "
            "WHERE " + " AND ".join(where),
            [_now, _now] + vals,
        )
        where2 = ["batch_id=?"]
        vals2 = [int(batch_id)]
        if top:
            where2.append("(rel_path=? OR rel_path LIKE ? ESCAPE '\\')")
            vals2.extend([top, _like_prefix(top)])
        c.execute(
            "UPDATE upload_files SET hash_status=NULL, updated_at=? WHERE "
            + " AND ".join(where2) + " AND hash_status='paused'",
            [time.time()] + vals2,
        )
        c.commit()
        return int(cur.rowcount or 0)


def find_same_upload_task(drive, rel_path, exclude_batch_id):
    """查找同网盘、同顶层名称的其它活跃上传任务（用于把失败重试合并回去）。"""
    with _LOCK:
        c = get_conn()
        r = c.execute(
            "SELECT ut.id,ut.batch_id,ut.rel_path,ut.status "
            "FROM upload_tasks ut LEFT JOIN upload_batches ub ON ub.id=ut.batch_id "
            "WHERE ut.drive=? AND ut.rel_path=? AND ut.batch_id<>? "
            "  AND COALESCE(ub.hold,0)=0 "
            "  AND ut.status IN ('running','pending','hashing','retrying','paused') "
            "ORDER BY CASE WHEN ut.status IN "
            "  ('running','pending','hashing','retrying') THEN 0 ELSE 1 END, "
            "  ut.id DESC LIMIT 1",
            (str(drive or ""), str(rel_path or ""), int(exclude_batch_id or 0)),
        ).fetchone()
        return _row(r)


def merge_failed_upload_files(src_batch_id, top=None, dst_batch_id=None) -> int:
    """重试失败文件时如果已有同名活跃任务，把失败文件合并回目标批次原路径位置。"""
    with _LOCK:
        c = get_conn()
        where = ["batch_id=?", "status='failed'"]
        vals = [int(src_batch_id)]
        if top:
            where.append("(rel_path=? OR rel_path LIKE ? ESCAPE '\\')")
            vals.extend([top, _like_prefix(top)])
        rows = [dict(r) for r in c.execute(
            "SELECT * FROM upload_files WHERE " + " AND ".join(where), vals)]
        if not rows:
            return 0
        now = time.time()
        n = 0
        for r in rows:
            rel = r.get("rel_path") or ""
            dst = c.execute(
                "SELECT id,status FROM upload_files WHERE batch_id=? AND rel_path=?",
                (int(dst_batch_id), rel)).fetchone()
            if dst:
                if (dst["status"] or "") == "failed":
                    c.execute(
                        "UPDATE upload_files SET status='pending', progress=0, "
                        "error=NULL, started_at=NULL, finished_at=NULL, updated_at=? "
                        "WHERE id=?", (now, int(dst["id"])))
                c.execute("DELETE FROM upload_files WHERE id=?", (int(r["id"]),))
            else:
                # 目标批次没有该文件：把原记录移回目标批次（保留原 id 与原相对路径）
                c.execute(
                    "UPDATE upload_files SET batch_id=?, status='pending', progress=0, "
                    "error=NULL, started_at=NULL, finished_at=NULL, task_id=NULL, "
                    "updated_at=? WHERE id=?",
                    (int(dst_batch_id), now, int(r["id"])))
            n += 1
        c.commit()
        return n


def retry_upload_files(batch_id, top=None) -> int:
    """重试失败上传：状态回 pending；哈希失败过就清空哈希重新算，上传失败则复用已有哈希。"""
    import time as _t
    with _LOCK:
        c = get_conn()
        where = ["batch_id=?", "status='failed'"]
        vals = [int(batch_id)]
        if top:
            where.append("(rel_path=? OR rel_path LIKE ? ESCAPE '\\')")
            vals.extend([top, _like_prefix(top)])
        cur = c.execute(
            "UPDATE upload_files SET status='pending', progress=0, error=NULL, "
            "hash_status=CASE WHEN hash_status='failed' THEN NULL ELSE hash_status END, "
            "hash_progress=CASE WHEN hash_status='failed' THEN 0 ELSE hash_progress END, "
            "hash_error=CASE WHEN hash_status='failed' THEN NULL ELSE hash_error END, "
            "updated_at=? WHERE " + " AND ".join(where),
            [_t.time()] + vals,
        )
        c.commit()
        rebuild_upload_dir_stats(batch_id)
        return cur.rowcount


def retry_all_failed_uploads() -> int:
    """重试全部失败上传（所有批次），哈希失败过的重新算。"""
    import time as _t
    with _LOCK:
        c = get_conn()
        bids = [int(r[0]) for r in c.execute(
            "SELECT DISTINCT batch_id FROM upload_files WHERE status='failed'")]
        cur = c.execute(
            "UPDATE upload_files SET status='pending', progress=0, error=NULL, "
            "hash_status=CASE WHEN hash_status='failed' THEN NULL ELSE hash_status END, "
            "hash_progress=CASE WHEN hash_status='failed' THEN 0 ELSE hash_progress END, "
            "hash_error=CASE WHEN hash_status='failed' THEN NULL ELSE hash_error END, "
            "updated_at=? WHERE status='failed'",
            (_t.time(),),
        )
        c.commit()
        for bid in bids:
            try:
                rebuild_upload_dir_stats(bid)
            except Exception:
                pass
        return cur.rowcount


def delete_upload_files(batch_id, top) -> int:
    """删除批次里的某个顶层条目（top=None 删整批）。

    删除子文件/子目录后，被清空的父目录保留为空目录上传任务；
    显式删除某个子文件夹时，该文件夹本身不重建，但父级仍可保留为空目录。
    """
    with _LOCK:
        c = get_conn()
        top = (str(top).strip("/") if top else "")
        deleted = []
        if top:
            deleted = [dict(r) for r in c.execute(
                "SELECT rel_path,is_dir FROM upload_files "
                "WHERE batch_id=? AND (rel_path=? OR rel_path LIKE ? ESCAPE '\\')",
                (int(batch_id), top, _like_prefix(top))).fetchall()]
            cur = c.execute("DELETE FROM upload_files WHERE batch_id=? AND (rel_path=? OR rel_path LIKE ? ESCAPE '\\')",
                            (int(batch_id), top, _like_prefix(top)))
        else:
            cur = c.execute("DELETE FROM upload_files WHERE batch_id=?", (int(batch_id),))
        # 被清空的目录 -> 创建空目录任务，避免父文件夹任务消失
        if top and deleted:
            top_is_dir = any(
                (str(r["rel_path"] or "").strip("/") == top and int(r["is_dir"] or 0) == 1)
                or (str(r["rel_path"] or "").strip("/").startswith(top + "/"))
                for r in deleted
            )
            dirs = set()
            for r in deleted:
                rel = str(r["rel_path"] or "").strip("/")
                if not rel:
                    continue
                for d in _upload_dir_ancestors(rel):
                    dirs.add(d)
            if top_is_dir:
                dirs.discard(top)
            b = c.execute("SELECT drive,base_dir FROM upload_batches WHERE id=?",
                          (int(batch_id),)).fetchone()
            if b:
                for d in sorted(dirs, key=lambda x: x.count("/"), reverse=True):
                    if not d:
                        continue
                    left = c.execute(
                        "SELECT 1 FROM upload_files WHERE batch_id=? "
                        "AND (rel_path=? OR rel_path LIKE ? ESCAPE '\\') LIMIT 1",
                        (int(batch_id), d, _like_prefix(d))).fetchone()
                    if left:
                        continue
                    parent_rel = d.rsplit("/", 1)[0] if "/" in d else ""
                    c.execute(
                        "INSERT OR IGNORE INTO upload_files "
                        "(batch_id,drive,rel_path,local_path,file_name,file_size,"
                        "is_dir,parent_rel,status) VALUES(?,?,?,?,?,0,1,?,'pending')",
                        (int(batch_id), b["drive"], d,
                         os.path.join(b["base_dir"] or "", d),
                         d.rsplit("/", 1)[-1], parent_rel),
                    )
        left = c.execute("SELECT COUNT(*) FROM upload_files WHERE batch_id=?",
                         (int(batch_id),)).fetchone()[0]
        if left == 0:
            c.execute("DELETE FROM upload_batches WHERE id=?", (int(batch_id),))
            c.execute("DELETE FROM upload_tasks WHERE batch_id=?", (int(batch_id),))
        c.commit()
        rebuild_upload_dir_stats(batch_id)
        return cur.rowcount


def list_upload_files_with_mp_state() -> list:
    """取还挂着未完成 OSS multipart 状态的上传条目。"""
    with _LOCK:
        c = get_conn()
        rows = c.execute(
            "SELECT * FROM upload_files "
            "WHERE mp_state IS NOT NULL AND mp_state != ''"
        ).fetchall()
        return [dict(r) for r in rows]


def fail_interrupted_uploads() -> int:
    """进程重启后，把上次残留的 running 上传标记为 failed，避免永久卡住。
    不自动重传，防止“远端已成功但状态没来得及写回”时产生重复文件。"""
    with _LOCK:
        c = get_conn()
        _now = time.time()
        _close_active_segments_conn(c, "status='running'", (), _now)
        cur = c.execute(
            "UPDATE upload_files SET status='failed', "
            "error='服务重启，上传被中断；请确认远端后重试', updated_at=? "
            "WHERE status='running'",
            (_now,),
        )
        c.commit()
        return cur.rowcount


def resume_interrupted_uploads() -> tuple:
    """进程重启：有 multipart 状态的 running 上传回到 pending 续传；无状态的标 failed。"""
    resumed = failed = 0
    with _LOCK:
        c = get_conn()
        _now = time.time()
        _close_active_segments_conn(c, "status='running'", (), _now)
        rows = c.execute(
            "SELECT id, mp_state, is_dir FROM upload_files WHERE status='running'"
        ).fetchall()
        for r in rows:
            if (r["mp_state"] or "").strip() or int(r["is_dir"] or 0) == 1:
                c.execute(
                    "UPDATE upload_files SET status='pending', error=NULL, "
                    "active_since=CASE WHEN started_at IS NOT NULL THEN ? ELSE NULL END, "
                    "updated_at=? WHERE id=?", (_now, _now, r["id"]))
                resumed += 1
            else:
                c.execute(
                    "UPDATE upload_files SET status='failed', "
                    "error='服务重启，上传被中断；请重试', updated_at=? "
                    "WHERE id=?", (_now, r["id"]))
                failed += 1
        c.commit()
    return resumed, failed


def list_pending_dirs(limit=100) -> list:
    out = []
    with _LOCK:
        c = get_conn()
        rows = c.execute(
            """SELECT uf.*, ub.target_id AS remote_parent
               FROM upload_files uf
               JOIN upload_batches ub ON ub.id = uf.batch_id
               WHERE uf.status='pending' AND COALESCE(uf.is_dir,0)=1
                 AND COALESCE(uf.virtual,0)=0
                 AND COALESCE(ub.hold,0)=0
               ORDER BY LENGTH(uf.rel_path), uf.id LIMIT ?""",
            (int(limit),),
        ).fetchall()
        out = [dict(r) for r in rows]
    return out


def get_upload_dir_by_rel(batch_id, rel):
    with _LOCK:
        c = get_conn()
        r = c.execute(
            "SELECT * FROM upload_files WHERE batch_id=? AND rel_path=? AND is_dir=1",
            (int(batch_id), rel),
        ).fetchone()
        return dict(r) if r else None


def count_upload_running() -> int:
    with _LOCK:
        c = get_conn()
        r = c.execute("SELECT COUNT(*) FROM upload_files WHERE status='running'").fetchone()
        return int(r[0] if r else 0)


# ---------- 文件夹/子目录进度账本 ----------
def folder_stats_rows(task_id):
    with _LOCK:
        c = get_conn()
        return {r["rel_dir"]: dict(r)
                for r in c.execute("SELECT * FROM folder_stats WHERE task_id=?", (task_id,))}


def folder_stats_all(task_ids):
    ids = [int(x) for x in (task_ids or [])]
    out = {}
    if not ids:
        return out
    with _LOCK:
        c = get_conn()
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            ph = ",".join("?" * len(chunk))
            for r in c.execute(
                    f"SELECT * FROM folder_stats WHERE task_id IN ({ph})", chunk):
                out.setdefault(r["task_id"], {})[r["rel_dir"]] = dict(r)
    return out


def folder_stats_has(task_id):
    with _LOCK:
        c = get_conn()
        return c.execute("SELECT 1 FROM folder_stats WHERE task_id=? LIMIT 1",
                         (task_id,)).fetchone() is not None


def folder_stats_replace(task_id, totals):
    with _LOCK:
        c = get_conn()
        c.execute("DELETE FROM folder_stats WHERE task_id=?", (task_id,))
        for rel, size in (totals or {}).items():
            c.execute(
                "INSERT INTO folder_stats(task_id,rel_dir,total_size,"
                "done_deleted_bytes,removed_size) VALUES (?,?,?,0,0)",
                (task_id, rel, int(size or 0)))
        c.commit()


def folder_stats_add(task_id, rel_dirs, add_total=0, add_done_deleted=0,
                     add_removed=0):
    rels = set(rel_dirs or [])
    if not rels:
        return
    with _LOCK:
        c = get_conn()
        for rel in rels:
            c.execute(
                "INSERT OR IGNORE INTO folder_stats(task_id,rel_dir,"
                "total_size,done_deleted_bytes,removed_size) VALUES (?,?,0,0,0)",
                (task_id, rel))
            c.execute(
                "UPDATE folder_stats SET total_size=total_size+?, "
                "done_deleted_bytes=done_deleted_bytes+?, "
                "removed_size=removed_size+? WHERE task_id=? AND rel_dir=?",
                (int(add_total), int(add_done_deleted), int(add_removed),
                 task_id, rel))
        c.commit()


def folder_stats_delete(task_id):
    with _LOCK:
        c = get_conn()
        c.execute("DELETE FROM folder_stats WHERE task_id=?", (task_id,))
        c.commit()


def folder_stats_delete_subtree(task_id, rel_prefix):
    with _LOCK:
        c = get_conn()
        if rel_prefix:
            c.execute(
                "DELETE FROM folder_stats WHERE task_id=? AND "
                "(rel_dir=? OR rel_dir LIKE ? ESCAPE '\\')",
                (task_id, rel_prefix, _like_prefix(rel_prefix)))
        else:
            c.execute("DELETE FROM folder_stats WHERE task_id=?", (task_id,))
        c.commit()


def find_parent_file_by_task_id(task_id):
    with _LOCK:
        c = get_conn()
        r = c.execute("SELECT * FROM download_files WHERE task_id=? LIMIT 1",
                      (task_id,)).fetchone()
        return dict(r) if r else None


# ---------- 转存下载任务 ----------
_TRANSFER_FIELDS = {
    "name", "drive", "share_url", "share_code", "source_folder_id",
    "source_folder_name", "source_folder_path", "recursive", "cloud_parent_id", "cloud_parent_path",
    "cloud_target_id", "local_parent", "download_local", "save_mode",
    "other_enabled", "other_cloud_drive", "other_cloud_parent_id",
    "other_cloud_parent_path", "other_save_mode", "other_instant_ok",
    "cloud_join_target", "local_join_target",
    "lang_folder_enabled", "lang_folder_name",
    "season_folder_enabled", "season_folder_name",
    "target_folder", "filter_json",
    "rename_rule", "rename_repl", "rename_full", "rename_mode", "episode_regex", "mapping",
    "media_library_guid", "media_library_name", "cron", "cron_enabled", "last_cron_key",
    "task_type", "movie_files", "parsed_once",
    "unzip_enabled", "unzip_password",
    "keep_langs", "keep_ids", "merge_versions", "force_include_ids", "force_exclude_ids", "rename_overrides", "merge_pick",
    "merge_enabled", "merge_role", "merge_pair_task_id", "merge_output_dir",
    "merge_cloud_temp_parent_id", "merge_cloud_temp_parent_path",
    "merge_upload_drive", "merge_upload_parent_id", "merge_upload_parent_path",
    "scrape_enabled", "scrape_category", "scrape_tmdb_id", "scrape_tmdb_kind",
    "scrape_tmdb_title", "scrape_tmdb_year", "scrape_tmdb_poster",
    "scrape_overwrite", "scrape_thumb", "scrape_meta_id",
    "scrape_trace", "scrape_trace_count", "scrape_season",
    "enabled", "status", "queue_at",
    "last_run_at", "last_finish_at", "last_error", "last_error_kind",
}


def create_transfer_task(fields: dict) -> int:
    now = time.time()
    data = {k: v for k, v in (fields or {}).items() if k in _TRANSFER_FIELDS}
    data.setdefault("status", "idle")
    data.setdefault("enabled", 1)
    data.setdefault("cron_enabled", 1)
    data["created_at"] = now
    data["updated_at"] = now
    cols = list(data.keys())
    with _LOCK:
        c = get_conn()
        cur = c.execute(
            "INSERT INTO transfer_tasks (" + ",".join(cols) + ") VALUES ("
            + ",".join("?" * len(cols)) + ")",
            [data[k] for k in cols])
        c.commit()
        return int(cur.lastrowid)


def update_transfer_task(task_id: int, **fields):
    data = {k: v for k, v in (fields or {}).items() if k in _TRANSFER_FIELDS}
    if not data:
        return
    data["updated_at"] = time.time()
    cols = ", ".join(k + "=?" for k in data)
    with _LOCK:
        c = get_conn()
        c.execute("UPDATE transfer_tasks SET " + cols + " WHERE id=?",
                  list(data.values()) + [task_id])
        c.commit()


def get_transfer_task(task_id: int):
    with _LOCK:
        c = get_conn()
        return _row(c.execute("SELECT * FROM transfer_tasks WHERE id=?",
                              (task_id,)).fetchone())


def list_transfer_tasks(task_type=None):
    """转存任务列表；task_type 传 series/variety 时只返回该类型。"""
    sql = "SELECT * FROM transfer_tasks"
    args = []
    if str(task_type or "").lower() in ("series", "variety"):
        sql += " WHERE COALESCE(task_type,'series')=?"
        args.append(str(task_type).lower())
    sql += " ORDER BY id ASC"
    with _LOCK:
        c = get_conn()
        return [dict(r) for r in c.execute(sql, args)]


def delete_transfer_task_records(task_id: int):
    hidden_ids = []
    with _LOCK:
        c = get_conn()
        for r in c.execute(
                "SELECT download_tasks FROM transfer_runs WHERE task_id=?",
                (task_id,)).fetchall():
            hidden_ids.extend(_download_id_list(r[0]))
        for r in c.execute(
                "SELECT download_tasks FROM transfer_watch WHERE task_id=?",
                (task_id,)).fetchall():
            hidden_ids.extend(_download_id_list(r[0]))
        c.execute("DELETE FROM transfer_logs WHERE task_id=?", (task_id,))
        c.execute("DELETE FROM transfer_watch WHERE task_id=?", (task_id,))
        c.execute("DELETE FROM transfer_runs WHERE task_id=?", (task_id,))
        c.execute("DELETE FROM transfer_merge_subs WHERE main_task_id=? OR "
                  "sub_task_id=?", (task_id, task_id))
        c.execute("DELETE FROM transfer_merge_sources WHERE task_id=?",
                  (task_id,))
        c.execute("DELETE FROM transfer_tasks WHERE id=?", (task_id,))
        c.commit()
    try:
        delete_hidden_download_tasks(hidden_ids)
    except Exception:
        pass


def get_transfer_run(run_id: int):
    with _LOCK:
        c = get_conn()
        r = c.execute("SELECT * FROM transfer_runs WHERE id=?",
                      (int(run_id),)).fetchone()
        return dict(r) if r else None


def start_transfer_run(task_id: int, trigger: str = "manual") -> int:
    now = time.time()
    with _LOCK:
        c = get_conn()
        cur = c.execute(
            "INSERT INTO transfer_runs (task_id, trigger, status, started_at) "
            "VALUES (?,?,?,?)", (task_id, trigger, "running", now))
        c.commit()
        return int(cur.lastrowid)


def update_transfer_run(run_id: int, **fields):
    allowed = {"status", "finished_at", "matched", "saved", "skipped",
               "downloaded", "download_tasks", "error", "error_kind",
               "media_status", "media_error", "cross_status", "cross_error",
               "scrape_status", "scrape_error", "scrape_json", "name_map",
               "files_json", "merge_status", "merge_error", "merge_skip",
               "merge_subs", "merge_sources_json",
               "merge_cloud_target_id", "merge_cloud_temp_id"}
    data = {k: v for k, v in (fields or {}).items() if k in allowed}
    if not data:
        return
    cols = ", ".join(k + "=?" for k in data)
    with _LOCK:
        c = get_conn()
        c.execute("UPDATE transfer_runs SET " + cols + " WHERE id=?",
                  list(data.values()) + [run_id])
        c.commit()


def finish_transfer_run(run_id: int, status: str, **fields):
    fields["status"] = status
    fields["finished_at"] = time.time()
    update_transfer_run(run_id, **fields)
    try:
        cleanup_hidden_downloads_for_run(run_id, "series")
    except Exception:
        pass


def mark_interrupted_cross_runs():
    """服务重启后跨盘线程必然中断：电影任务标失败；转存任务由 transfer 恢复续传。"""
    with _LOCK:
        c = get_conn()
        c.execute("UPDATE movie_runs SET cross_status='failed', "
                  "cross_error='服务重启，跨盘转存中断' "
                  "WHERE cross_status='running'")
        c.commit()


def get_transfer_run(run_id: int):
    with _LOCK:
        c = get_conn()
        return _row(c.execute("SELECT * FROM transfer_runs WHERE id=?",
                              (run_id,)).fetchone())


def list_transfer_runs(task_id: int | None = None, limit: int = 200):
    with _LOCK:
        c = get_conn()
        if task_id:
            rows = c.execute(
                "SELECT * FROM transfer_runs WHERE task_id=? "
                "ORDER BY id DESC LIMIT ?", (task_id, int(limit))).fetchall()
        else:
            rows = c.execute(
                "SELECT * FROM transfer_runs ORDER BY id DESC LIMIT ?",
                (int(limit),)).fetchall()
        return [dict(r) for r in rows]


def latest_transfer_runs(task_ids) -> dict:
    ids = [int(x) for x in (task_ids or [])]
    if not ids:
        return {}
    ph = ",".join("?" * len(ids))
    with _LOCK:
        c = get_conn()
        rows = c.execute(
            "SELECT r.* FROM transfer_runs r JOIN ("
            "  SELECT task_id, MAX(id) AS mid FROM transfer_runs"
            "  WHERE task_id IN (" + ph + ") GROUP BY task_id"
            ") m ON r.id=m.mid", ids).fetchall()
    return {int(r["task_id"]): dict(r) for r in rows}


def add_transfer_log(run_id: int, task_id: int, level: str, step: str,
                     message: str, data=None):
    try:
        payload = json.dumps(data, ensure_ascii=False) if data is not None else ""
    except Exception:
        payload = ""
    with _LOCK:
        c = get_conn()
        c.execute(
            "INSERT INTO transfer_logs (run_id, task_id, ts, level, step, "
            "message, data) VALUES (?,?,?,?,?,?,?)",
            (run_id, task_id, time.time(), level or "info", step or "",
             message or "", payload))
        c.commit()


def list_transfer_logs(run_id: int, after_id: int = 0, limit: int = 5000,
                       task_id: int | None = None):
    with _LOCK:
        c = get_conn()
        sql = "SELECT * FROM transfer_logs WHERE run_id=? AND id>?"
        vals = [run_id, int(after_id)]
        if task_id is not None:
            sql += " AND task_id=?"
            vals.append(int(task_id))
        sql += " ORDER BY id ASC LIMIT ?"
        vals.append(int(limit))
        rows = c.execute(sql, vals).fetchall()
        return [dict(r) for r in rows]


def clear_transfer_history(task_id: int | None = None, logs_only: bool = False):
    hidden_ids = []
    with _LOCK:
        c = get_conn()
        if task_id:
            c.execute("DELETE FROM transfer_logs WHERE task_id=?", (task_id,))
            if not logs_only:
                for r in c.execute(
                        "SELECT download_tasks FROM transfer_runs "
                        "WHERE task_id=?", (task_id,)).fetchall():
                    hidden_ids.extend(_download_id_list(r[0]))
                c.execute("DELETE FROM transfer_runs WHERE task_id=?", (task_id,))
        else:
            c.execute("DELETE FROM transfer_logs")
            if not logs_only:
                for r in c.execute(
                        "SELECT download_tasks FROM transfer_runs").fetchall():
                    hidden_ids.extend(_download_id_list(r[0]))
                c.execute("DELETE FROM transfer_runs")
        c.commit()
    if hidden_ids:
        try:
            delete_hidden_download_tasks(hidden_ids)
        except Exception:
            pass


def create_transfer_watch(task_id: int, run_id: int, download_tasks,
                          local_target: str = "", media_guid: str = "",
                          media_name: str = "") -> int:
    now = time.time()
    payload = json.dumps(download_tasks or [], ensure_ascii=False)
    with _LOCK:
        c = get_conn()
        cur = c.execute(
            "INSERT INTO transfer_watch (task_id, run_id, download_tasks, "
            "local_target, media_guid, media_name, status, created_at, "
            "updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (task_id, run_id, payload, local_target or "", media_guid or "",
             media_name or "", "waiting", now, now))
        c.commit()
        return int(cur.lastrowid)


def list_waiting_transfer_watches():
    with _LOCK:
        c = get_conn()
        return [dict(r) for r in c.execute(
            "SELECT * FROM transfer_watch WHERE status IN ('waiting','running') "
            "ORDER BY id ASC")]


def update_transfer_watch(watch_id: int, **fields):
    allowed = {"status", "error", "media_guid", "media_name", "download_tasks"}
    data = {k: v for k, v in (fields or {}).items() if k in allowed}
    if not data:
        return
    data["updated_at"] = time.time()
    cols = ", ".join(k + "=?" for k in data)
    with _LOCK:
        c = get_conn()
        c.execute("UPDATE transfer_watch SET " + cols + " WHERE id=?",
                  list(data.values()) + [watch_id])
        c.commit()


def delete_transfer_watch(watch_id: int):
    with _LOCK:
        c = get_conn()
        c.execute("DELETE FROM transfer_watch WHERE id=?", (watch_id,))
        c.commit()


# ---------- 转存任务音轨合并（一主多副） ----------
def list_merge_sub_tasks(main_task_id: int):
    """指向某个主任务的副任务（仅剧集任务）。"""
    with _LOCK:
        c = get_conn()
        rows = c.execute(
            "SELECT * FROM transfer_tasks WHERE merge_enabled=1 AND "
            "merge_role='sub' AND merge_pair_task_id=? AND "
            "COALESCE(task_type,'series')='series' ORDER BY id ASC",
            (int(main_task_id),)).fetchall()
        return [dict(r) for r in rows]


def count_merge_sub_tasks(main_task_id: int) -> int:
    with _LOCK:
        c = get_conn()
        row = c.execute(
            "SELECT COUNT(*) FROM transfer_tasks WHERE merge_enabled=1 AND "
            "merge_role='sub' AND merge_pair_task_id=? AND "
            "COALESCE(task_type,'series')='series'",
            (int(main_task_id),)).fetchone()
        return int(row[0] or 0) if row else 0


def detach_merge_subs(main_task_id: int):
    """主任务被删除时，解除副任务配对并关闭音轨合并，恢复为普通任务。"""
    with _LOCK:
        c = get_conn()
        c.execute(
            "UPDATE transfer_tasks SET merge_enabled=0, merge_pair_task_id=0, "
            "merge_role='', updated_at=? WHERE merge_enabled=1 AND "
            "merge_role='sub' AND merge_pair_task_id=?",
            (time.time(), int(main_task_id)))
        c.commit()


def submit_merge_sub(main_task_id: int, sub_task_id: int, sub_run_id: int,
                     payload: dict) -> int:
    """副任务提交落盘清单；覆盖该副任务之前未认领的提交。"""
    now = time.time()
    body = json.dumps(payload or {}, ensure_ascii=False)
    with _LOCK:
        c = get_conn()
        c.execute(
            "DELETE FROM transfer_merge_subs WHERE main_task_id=? AND "
            "sub_task_id=? AND status IN ('submitted','skipped')",
            (int(main_task_id), int(sub_task_id)))
        cur = c.execute(
            "INSERT INTO transfer_merge_subs (main_task_id, sub_task_id, "
            "sub_run_id, main_run_id, payload, status, created_at, updated_at) "
            "VALUES (?,?,?,0,?,'submitted',?,?)",
            (int(main_task_id), int(sub_task_id), int(sub_run_id), body, now, now))
        c.commit()
        return int(cur.lastrowid)


def get_merge_sub(main_task_id: int, sub_task_id: int):
    """取某副任务最新一条未被消费的提交（submitted / claimed）。"""
    with _LOCK:
        c = get_conn()
        row = c.execute(
            "SELECT * FROM transfer_merge_subs WHERE main_task_id=? AND "
            "sub_task_id=? AND status IN ('submitted','claimed') "
            "ORDER BY id DESC LIMIT 1",
            (int(main_task_id), int(sub_task_id))).fetchone()
        return dict(row) if row else None


def update_merge_sub(sub_id: int, **fields):
    allowed = {"main_run_id", "payload", "status", "merge_task_id",
               "sub_run_id"}
    data = {k: v for k, v in (fields or {}).items() if k in allowed}
    if not data:
        return
    data["updated_at"] = time.time()
    cols = ", ".join(k + "=?" for k in data)
    with _LOCK:
        c = get_conn()
        c.execute("UPDATE transfer_merge_subs SET " + cols + " WHERE id=?",
                  list(data.values()) + [int(sub_id)])
        c.commit()


def list_merge_subs_for_run(main_run_id: int):
    with _LOCK:
        c = get_conn()
        rows = c.execute(
            "SELECT * FROM transfer_merge_subs WHERE main_run_id=? "
            "ORDER BY id ASC", (int(main_run_id),)).fetchall()
        return [dict(r) for r in rows]


def revert_merge_subs(main_run_id: int):
    """主任务失败/停止时，把这轮已认领的提交退回，方便下次重试。"""
    with _LOCK:
        c = get_conn()
        c.execute(
            "UPDATE transfer_merge_subs SET status='submitted', main_run_id=0, "
            "updated_at=? WHERE main_run_id=? AND status='claimed'",
            (time.time(), int(main_run_id)))
        c.commit()


def delete_merge_subs_for_task(task_id: int):
    with _LOCK:
        c = get_conn()
        c.execute(
            "DELETE FROM transfer_merge_subs WHERE main_task_id=? OR "
            "sub_task_id=?", (int(task_id), int(task_id)))
        c.commit()


# ---------- 音轨合并：副音轨来源（链接） ----------
_MERGE_SOURCE_FIELDS = {
    "sort", "drive", "share_url", "share_code", "filter_json",
    "rename_enabled", "rename_mode", "rename_rule", "rename_repl",
    "rename_full", "episode_regex", "mapping", "merge_versions",
    "merge_pick", "keep_langs", "keep_ids", "force_include_ids",
    "force_exclude_ids", "rename_overrides",
}


def list_merge_sources(task_id: int) -> list:
    with _LOCK:
        c = get_conn()
        rows = c.execute(
            "SELECT * FROM transfer_merge_sources WHERE task_id=? "
            "ORDER BY sort ASC, id ASC", (int(task_id),)).fetchall()
        return [dict(r) for r in rows]


def replace_merge_sources(task_id: int, items: list):
    """整表替换某主任务的副音轨来源，保持传入顺序。"""
    now = time.time()
    cols = ["task_id"] + sorted(_MERGE_SOURCE_FIELDS) + [
        "created_at", "updated_at"]
    with _LOCK:
        c = get_conn()
        c.execute("DELETE FROM transfer_merge_sources WHERE task_id=?",
                  (int(task_id),))
        for i, item in enumerate(items or []):
            data = {k: v for k, v in (item or {}).items()
                    if k in _MERGE_SOURCE_FIELDS}
            data["task_id"] = int(task_id)
            data.setdefault("sort", i)
            data["created_at"] = now
            data["updated_at"] = now
            c.execute(
                "INSERT INTO transfer_merge_sources (" + ",".join(cols)
                + ") VALUES (" + ",".join("?" * len(cols)) + ")",
                [data.get(k) for k in cols])
        c.commit()


def delete_merge_sources_for_task(task_id: int):
    with _LOCK:
        c = get_conn()
        c.execute("DELETE FROM transfer_merge_sources WHERE task_id=?",
                  (int(task_id),))
        c.commit()


def list_merge_recovery_runs():
    """服务重启后需要处理的合并运行（等待中的不用管，合并中的必须转失败）。"""
    with _LOCK:
        c = get_conn()
        rows = c.execute(
            "SELECT * FROM transfer_runs WHERE status IN ('running','downloading') "
            "AND merge_status IN ('preparing','merging','uploading') "
            "ORDER BY id ASC").fetchall()
        return [dict(r) for r in rows]


# ---------- 电影任务（一次性） ----------
_MOVIE_FIELDS = {
    "name", "drive", "share_url", "share_code",
    "cloud_parent_id", "cloud_parent_path", "target_folder",
    "local_parent", "download_local",
    "save_mode", "movie_files", "media_library_guid", "media_library_name",
    "other_enabled", "other_cloud_drive", "other_cloud_parent_id",
    "other_cloud_parent_path", "other_save_mode",
    "scrape_enabled", "scrape_category", "scrape_tmdb_id", "scrape_tmdb_kind",
    "scrape_tmdb_title", "scrape_tmdb_year", "scrape_tmdb_poster",
    "scrape_overwrite", "scrape_thumb", "scrape_meta_id",
    "status", "last_run_at", "last_finish_at", "last_error", "last_error_kind",
}


def create_movie_task(fields: dict) -> int:
    now = time.time()
    data = {k: v for k, v in (fields or {}).items() if k in _MOVIE_FIELDS}
    data.setdefault("status", "idle")
    data["created_at"] = now
    data["updated_at"] = now
    cols = list(data.keys())
    with _LOCK:
        c = get_conn()
        cur = c.execute(
            "INSERT INTO movie_tasks (" + ",".join(cols) + ") VALUES ("
            + ",".join("?" * len(cols)) + ")",
            [data[k] for k in cols])
        c.commit()
        return int(cur.lastrowid)


def update_movie_task(task_id: int, **fields):
    data = {k: v for k, v in (fields or {}).items() if k in _MOVIE_FIELDS}
    if not data:
        return
    data["updated_at"] = time.time()
    cols = ", ".join(k + "=?" for k in data)
    with _LOCK:
        c = get_conn()
        c.execute("UPDATE movie_tasks SET " + cols + " WHERE id=?",
                  list(data.values()) + [task_id])
        c.commit()


def get_movie_task(task_id: int):
    with _LOCK:
        c = get_conn()
        return _row(c.execute("SELECT * FROM movie_tasks WHERE id=?",
                              (task_id,)).fetchone())


def list_movie_tasks():
    with _LOCK:
        c = get_conn()
        return [dict(r) for r in c.execute(
            "SELECT * FROM movie_tasks ORDER BY id ASC")]


def delete_movie_task_records(task_id: int):
    hidden_ids = []
    with _LOCK:
        c = get_conn()
        for r in c.execute(
                "SELECT download_tasks FROM movie_runs WHERE task_id=?",
                (task_id,)).fetchall():
            hidden_ids.extend(_download_id_list(r[0]))
        for r in c.execute(
                "SELECT download_tasks FROM movie_watch WHERE task_id=?",
                (task_id,)).fetchall():
            hidden_ids.extend(_download_id_list(r[0]))
        c.execute("DELETE FROM movie_logs WHERE task_id=?", (task_id,))
        c.execute("DELETE FROM movie_watch WHERE task_id=?", (task_id,))
        c.execute("DELETE FROM movie_runs WHERE task_id=?", (task_id,))
        c.execute("DELETE FROM movie_tasks WHERE id=?", (task_id,))
        c.commit()
    try:
        delete_hidden_download_tasks(hidden_ids)
    except Exception:
        pass


def clear_movie_tasks_all():
    hidden_ids = []
    with _LOCK:
        c = get_conn()
        for r in c.execute(
                "SELECT download_tasks FROM movie_runs").fetchall():
            hidden_ids.extend(_download_id_list(r[0]))
        for r in c.execute(
                "SELECT download_tasks FROM movie_watch").fetchall():
            hidden_ids.extend(_download_id_list(r[0]))
        c.execute("DELETE FROM movie_logs")
        c.execute("DELETE FROM movie_watch")
        c.execute("DELETE FROM movie_runs")
        c.execute("DELETE FROM movie_tasks")
        c.commit()
    if hidden_ids:
        try:
            delete_hidden_download_tasks(hidden_ids)
        except Exception:
            pass


# ---------- 视频站任务 ----------
_CAIJI_FIELDS = {
    "name", "kind", "site_id", "site_name", "vod_id", "line_name", "episodes",
    "start_index", "total_eps", "save_mode", "local_dir", "drive",
    "cloud_parent_id", "cloud_parent_path", "schedule", "status",
    "done_eps", "done_list", "failed_eps", "last_check_at",
    "last_schedule_date", "last_ep_count",
    "last_run_at", "last_finish_at", "last_error",
    "filter_json", "rename_rule", "rename_repl", "rename_full",
    "media_library_guid", "media_library_name",
}


def create_caiji_task(fields: dict) -> int:
    now = time.time()
    data = {k: v for k, v in (fields or {}).items() if k in _CAIJI_FIELDS}
    data.setdefault("status", "idle")
    data["created_at"] = now
    data["updated_at"] = now
    cols = list(data.keys())
    with _LOCK:
        c = get_conn()
        cur = c.execute(
            "INSERT INTO caiji_tasks (" + ",".join(cols) + ") VALUES ("
            + ",".join("?" * len(cols)) + ")",
            [data[k] for k in cols])
        c.commit()
        return int(cur.lastrowid)


def update_caiji_task(task_id: int, **fields):
    data = {k: v for k, v in (fields or {}).items() if k in _CAIJI_FIELDS}
    if not data:
        return
    data["updated_at"] = time.time()
    cols = ", ".join(k + "=?" for k in data)
    with _LOCK:
        c = get_conn()
        c.execute("UPDATE caiji_tasks SET " + cols + " WHERE id=?",
                  list(data.values()) + [task_id])
        c.commit()


def get_caiji_task(task_id: int):
    with _LOCK:
        c = get_conn()
        return _row(c.execute("SELECT * FROM caiji_tasks WHERE id=?",
                              (task_id,)).fetchone())


def list_caiji_tasks():
    with _LOCK:
        c = get_conn()
        return [dict(r) for r in c.execute(
            "SELECT * FROM caiji_tasks ORDER BY id ASC")]


def delete_caiji_task_records(task_id: int):
    with _LOCK:
        c = get_conn()
        c.execute("DELETE FROM caiji_logs WHERE task_id=?", (task_id,))
        c.execute("DELETE FROM caiji_runs WHERE task_id=?", (task_id,))
        c.execute("DELETE FROM caiji_tasks WHERE id=?", (task_id,))
        c.commit()


def clear_caiji_movie_tasks():
    """只清空电影任务（剧集任务需保留以追新集）"""
    with _LOCK:
        c = get_conn()
        ids = [r[0] for r in c.execute(
            "SELECT id FROM caiji_tasks WHERE kind='movie'")]
        for tid in ids:
            c.execute("DELETE FROM caiji_logs WHERE task_id=?", (tid,))
            c.execute("DELETE FROM caiji_runs WHERE task_id=?", (tid,))
            c.execute("DELETE FROM caiji_tasks WHERE id=?", (tid,))
        c.commit()
        return len(ids)


def start_caiji_run(task_id: int, trigger: str = "manual") -> int:
    now = time.time()
    with _LOCK:
        c = get_conn()
        cur = c.execute(
            "INSERT INTO caiji_runs (task_id, trigger, status, started_at) "
            "VALUES (?,?,?,?)", (task_id, trigger, "running", now))
        c.commit()
        return int(cur.lastrowid)


def finish_caiji_run(run_id: int, status: str = "done", done: int = 0,
                     failed: int = 0, total: int = 0, error: str = ""):
    with _LOCK:
        c = get_conn()
        c.execute(
            "UPDATE caiji_runs SET status=?, finished_at=?, done=?, failed=?, "
            "total=?, error=? WHERE id=?",
            (status, time.time(), done, failed, total, error or "", run_id))
        c.commit()


def set_caiji_run_total(run_id: int, total: int):
    with _LOCK:
        c = get_conn()
        c.execute("UPDATE caiji_runs SET total=? WHERE id=?", (total, run_id))
        c.commit()


def add_caiji_log(run_id: int, task_id: int, message: str,
                  level: str = "info", step: str = "", data: str = ""):
    with _LOCK:
        c = get_conn()
        c.execute(
            "INSERT INTO caiji_logs (run_id, task_id, ts, level, step, message, data) "
            "VALUES (?,?,?,?,?,?,?)",
            (run_id, task_id, time.time(), level, step or "", message or "",
             data or ""))
        c.commit()


def list_caiji_runs(task_id: int, limit: int = 20):
    with _LOCK:
        c = get_conn()
        return [dict(r) for r in c.execute(
            "SELECT * FROM caiji_runs WHERE task_id=? ORDER BY id DESC LIMIT ?",
            (task_id, limit))]


def list_caiji_logs(run_id: int, after_id: int = 0, limit: int = 500):
    with _LOCK:
        c = get_conn()
        return [dict(r) for r in c.execute(
            "SELECT * FROM caiji_logs WHERE run_id=? AND id>? "
            "ORDER BY id ASC LIMIT ?", (run_id, after_id, limit))]


def start_movie_run(task_id: int, trigger: str = "manual") -> int:
    now = time.time()
    with _LOCK:
        c = get_conn()
        cur = c.execute(
            "INSERT INTO movie_runs (task_id, trigger, status, started_at) "
            "VALUES (?,?,?,?)", (task_id, trigger, "running", now))
        c.commit()
        return int(cur.lastrowid)


def update_movie_run(run_id: int, **fields):
    allowed = {"status", "finished_at", "matched", "saved", "skipped",
               "downloaded", "download_tasks", "error", "error_kind",
               "media_status", "media_error", "cross_status", "cross_error",
               "scrape_status", "scrape_error", "scrape_json", "name_map"}
    data = {k: v for k, v in (fields or {}).items() if k in allowed}
    if not data:
        return
    cols = ", ".join(k + "=?" for k in data)
    with _LOCK:
        c = get_conn()
        c.execute("UPDATE movie_runs SET " + cols + " WHERE id=?",
                  list(data.values()) + [run_id])
        c.commit()


def finish_movie_run(run_id: int, status: str, **fields):
    fields["status"] = status
    fields["finished_at"] = time.time()
    update_movie_run(run_id, **fields)
    try:
        cleanup_hidden_downloads_for_run(run_id, "movie")
    except Exception:
        pass


def get_movie_run(run_id: int):
    with _LOCK:
        c = get_conn()
        return _row(c.execute("SELECT * FROM movie_runs WHERE id=?",
                              (run_id,)).fetchone())


def list_movie_runs(task_id: int | None = None, limit: int = 200):
    with _LOCK:
        c = get_conn()
        if task_id:
            rows = c.execute(
                "SELECT * FROM movie_runs WHERE task_id=? "
                "ORDER BY id DESC LIMIT ?", (task_id, int(limit))).fetchall()
        else:
            rows = c.execute(
                "SELECT * FROM movie_runs ORDER BY id DESC LIMIT ?",
                (int(limit),)).fetchall()
        return [dict(r) for r in rows]


def add_movie_log(run_id: int, task_id: int, level: str, step: str,
                  message: str, data=None):
    try:
        payload = json.dumps(data, ensure_ascii=False) if data is not None else ""
    except Exception:
        payload = ""
    with _LOCK:
        c = get_conn()
        c.execute(
            "INSERT INTO movie_logs (run_id, task_id, ts, level, step, "
            "message, data) VALUES (?,?,?,?,?,?,?)",
            (run_id, task_id, time.time(), level or "info", step or "",
             message or "", payload))
        c.commit()


def list_movie_logs(run_id: int, after_id: int = 0, limit: int = 5000,
                    task_id: int | None = None):
    with _LOCK:
        c = get_conn()
        sql = "SELECT * FROM movie_logs WHERE run_id=? AND id>?"
        vals = [run_id, int(after_id)]
        if task_id is not None:
            sql += " AND task_id=?"
            vals.append(int(task_id))
        sql += " ORDER BY id ASC LIMIT ?"
        vals.append(int(limit))
        rows = c.execute(sql, vals).fetchall()
        return [dict(r) for r in rows]


def create_movie_watch(task_id: int, run_id: int, download_tasks,
                       local_target: str = "", media_guid: str = "",
                       media_name: str = "") -> int:
    now = time.time()
    payload = json.dumps(download_tasks or [], ensure_ascii=False)
    with _LOCK:
        c = get_conn()
        cur = c.execute(
            "INSERT INTO movie_watch (task_id, run_id, download_tasks, "
            "local_target, media_guid, media_name, status, created_at, "
            "updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (task_id, run_id, payload, local_target or "", media_guid or "",
             media_name or "", "waiting", now, now))
        c.commit()
        return int(cur.lastrowid)


def list_waiting_movie_watches():
    with _LOCK:
        c = get_conn()
        return [dict(r) for r in c.execute(
            "SELECT * FROM movie_watch WHERE status IN ('waiting','running') "
            "ORDER BY id ASC")]


def update_movie_watch(watch_id: int, **fields):
    allowed = {"status", "error", "media_guid", "media_name", "download_tasks"}
    data = {k: v for k, v in (fields or {}).items() if k in allowed}
    if not data:
        return
    data["updated_at"] = time.time()
    cols = ", ".join(k + "=?" for k in data)
    with _LOCK:
        c = get_conn()
        c.execute("UPDATE movie_watch SET " + cols + " WHERE id=?",
                  list(data.values()) + [watch_id])
        c.commit()


def delete_movie_watch(watch_id: int):
    with _LOCK:
        c = get_conn()
        c.execute("DELETE FROM movie_watch WHERE id=?", (watch_id,))
        c.commit()


def transfer_task_counts(task_type=None):
    out = {"total": 0, "idle": 0, "running": 0, "downloading": 0,
           "expired": 0, "stopped": 0, "failed": 0}
    sql = "SELECT status, COUNT(*) n FROM transfer_tasks"
    args = []
    if str(task_type or "").lower() in ("series", "variety"):
        sql += " WHERE COALESCE(task_type,'series')=?"
        args.append(str(task_type).lower())
    sql += " GROUP BY status"
    with _LOCK:
        c = get_conn()
        for r in c.execute(sql, args):
            st = r["status"] or "idle"
            out[st] = int(r["n"])
            out["total"] += int(r["n"])
    return out


def download_progress_detail(task_ids, limit=200) -> list:
    """返回转存任务对应下载文件的明细（用于详情页实时进度）。"""
    ids = []
    for x in task_ids or []:
        try:
            ids.append(int(x))
        except (TypeError, ValueError):
            continue
    out = []
    if not ids:
        return out
    with _LOCK:
        c = get_conn()
        for tid in ids:
            t = c.execute("SELECT * FROM download_tasks WHERE id=?",
                          (tid,)).fetchone()
            if not t:
                continue
            if int(t["is_dir"] or 0):
                rows = c.execute(
                    "SELECT d.* FROM download_files f "
                    "JOIN download_tasks d ON d.id=f.task_id "
                    "WHERE f.parent_task_id=? AND f.is_dir=0 "
                    "ORDER BY d.id", (tid,)).fetchall()
                for r in rows:
                    out.append({
                        "id": r["id"], "name": r["file_name"],
                        "target_dir": r["target_dir"],
                        "size": int(r["file_size"] or 0),
                        "status": r["status"] or "pending",
                        "progress": float(r["progress"] or 0),
                        "downloaded": int(r["downloaded"] or 0),
                        "speed": int(r["speed"] or 0),
                        "error": r["error"] or "",
                    })
            else:
                out.append({
                    "id": t["id"], "name": t["file_name"],
                    "target_dir": t["target_dir"],
                    "size": int(t["file_size"] or 0),
                    "status": t["status"] or "pending",
                    "progress": float(t["progress"] or 0),
                    "downloaded": int(t["downloaded"] or 0),
                    "speed": int(t["speed"] or 0),
                    "error": t["error"] or "",
                })
            if len(out) >= limit:
                break
    return out


def download_tasks_finished(task_ids) -> dict:
    ids = []
    for x in task_ids or []:
        try:
            ids.append(int(x))
        except (TypeError, ValueError):
            continue
    if not ids:
        return {"finished": True, "any_done": False, "items": []}
    items = []
    finished = True
    any_done = False
    with _LOCK:
        c = get_conn()
        for tid in ids:
            t = c.execute("SELECT * FROM download_tasks WHERE id=?",
                          (tid,)).fetchone()
            if not t:
                items.append({"id": tid, "status": "missing",
                              "finished": True, "done": False})
                continue
            if int(t["is_dir"] or 0):
                rows = c.execute(
                    "SELECT f.is_dir AS fdir, f.status AS fstatus, "
                    "d.status AS tstatus FROM download_files f "
                    "LEFT JOIN download_tasks d ON d.id=f.task_id "
                    "WHERE f.parent_task_id=? AND f.is_dir=0", (tid,)).fetchall()
                total = len(rows)
                done = 0
                failed = 0
                active = 0
                for r in rows:
                    st = r["tstatus"] or r["fstatus"] or "pending"
                    if st == "done":
                        done += 1
                    elif st == "failed":
                        failed += 1
                    else:
                        active += 1
                if total == 0:
                    st = t["status"] or "pending"
                    is_fin = st in ("done", "failed")
                    if st == "done":
                        done = 1
                else:
                    is_fin = active == 0
                items.append({"id": tid, "status": t["status"],
                              "finished": bool(is_fin), "done": done > 0,
                              "total": total, "done_n": done,
                              "failed_n": failed, "active_n": active})
                if not is_fin:
                    finished = False
                if done > 0:
                    any_done = True
            else:
                st = t["status"] or "pending"
                is_fin = st in ("done", "failed")
                items.append({"id": tid, "status": st,
                              "finished": bool(is_fin),
                              "done": st == "done"})
                if not is_fin:
                    finished = False
                if st == "done":
                    any_done = True
    return {"finished": finished, "any_done": any_done, "items": items}

# ---------- 跨盘转存任务 ----------
_CROSS_TASK_FIELDS = {
    "name", "source_drive", "target_drive", "target_parent_id",
    "target_parent_path", "conflict", "is_dir", "source_file_id",
    "source_parent_path", "local_dir", "scanned",
    "status", "files_total", "files_done",
    "files_failed", "files_skipped", "total_size", "done_size", "speed",
    "error", "created_at", "updated_at", "started_at", "finished_at",
    "instant_ok",
}
_CROSS_FILE_FIELDS = {
    "task_id", "source_file_id", "parent_path", "rel_path", "name", "size",
    "is_dir", "md5", "sha1", "final_name", "probed",
    "files_total", "files_done", "files_failed", "files_skipped", "size_total",
    "status", "mode", "speed", "progress", "size_done", "error",
    "target_file_id", "created_at", "updated_at", "finished_at",
}


def create_cross_task(fields: dict) -> int:
    now = time.time()
    data = {k: v for k, v in (fields or {}).items() if k in _CROSS_TASK_FIELDS}
    data.setdefault("status", "pending")
    data["created_at"] = now
    data["updated_at"] = now
    cols = list(data.keys())
    with _LOCK:
        c = get_conn()
        cur = c.execute(
            "INSERT INTO cross_tasks (" + ",".join(cols) + ") VALUES ("
            + ",".join("?" * len(cols)) + ")", [data[k] for k in cols])
        c.commit()
        return int(cur.lastrowid)


def add_cross_files(task_id: int, files: list) -> None:
    now = time.time()
    rows = []
    for f in files or []:
        rel = str(f.get("rel_path") or "")
        parent = rel.rsplit("/", 1)[0] if "/" in rel else ""
        rows.append((
            int(task_id), str(f.get("source_file_id") or ""),
            str(f.get("parent_path") if f.get("parent_path") is not None else parent),
            rel, str(f.get("name") or ""),
            int(f.get("size") or 0), 1 if f.get("is_dir") else 0,
            str(f.get("md5") or ""), str(f.get("sha1") or ""),
            int(f.get("files_total") or 0), int(f.get("files_done") or 0),
            int(f.get("files_failed") or 0), int(f.get("files_skipped") or 0),
            int(f.get("size_total") or 0),
            str(f.get("status") or "pending"), now, now))
    if not rows:
        return
    with _LOCK:
        c = get_conn()
        sql = ("INSERT OR IGNORE INTO cross_files (task_id, source_file_id,"
               " parent_path, rel_path, name, size, is_dir, md5, sha1,"
               " files_total, files_done, files_failed, files_skipped,"
               " size_total, status, created_at, updated_at) "
               "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)")
        for i in range(0, len(rows), 1000):
            c.executemany(sql, rows[i:i + 1000])
        c.commit()


def replace_cross_files(task_id: int, files: list, scanned: int = 1,
                        status: str | None = None) -> None:
    """原子替换一个跨盘任务的明细：删旧 + 插新 + 计数 + scanned 一次提交。

    扫描中断时不会留下「有明细但 scanned=0」或「scanned=1 但没明细」的中间态。
    """
    now = time.time()
    rows = []
    for f in files or []:
        rel = str(f.get("rel_path") or "")
        parent = rel.rsplit("/", 1)[0] if "/" in rel else ""
        rows.append((
            int(task_id), str(f.get("source_file_id") or ""),
            str(f.get("parent_path") if f.get("parent_path") is not None else parent),
            rel, str(f.get("name") or ""),
            int(f.get("size") or 0), 1 if f.get("is_dir") else 0,
            str(f.get("md5") or ""), str(f.get("sha1") or ""),
            int(f.get("files_total") or 0), int(f.get("files_done") or 0),
            int(f.get("files_failed") or 0), int(f.get("files_skipped") or 0),
            int(f.get("size_total") or 0),
            str(f.get("status") or "pending"), now, now))
    with _LOCK:
        c = get_conn()
        c.execute("DELETE FROM cross_files WHERE task_id=?", (int(task_id),))
        if rows:
            sql = ("INSERT OR IGNORE INTO cross_files (task_id, source_file_id,"
                   " parent_path, rel_path, name, size, is_dir, md5, sha1,"
                   " files_total, files_done, files_failed, files_skipped,"
                   " size_total, status, created_at, updated_at) "
                   "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)")
            for i in range(0, len(rows), 1000):
                c.executemany(sql, rows[i:i + 1000])
        r = c.execute(
            "SELECT COUNT(*) total,"
            " SUM(CASE WHEN status='done' THEN 1 ELSE 0 END) done,"
            " SUM(CASE WHEN status='failed' THEN 1 ELSE 0 END) failed,"
            " SUM(CASE WHEN status='skipped' THEN 1 ELSE 0 END) skipped,"
            " SUM(CASE WHEN is_dir=0 THEN COALESCE(size,0) ELSE 0 END) total_size,"
            " SUM(CASE WHEN is_dir=0 THEN COALESCE(size_done,0) ELSE 0 END) done_size"
            " FROM cross_files WHERE task_id=?", (int(task_id),)).fetchone()
        sets = ["scanned=?", "files_total=?", "files_done=?", "files_failed=?",
                "files_skipped=?", "total_size=?", "done_size=?", "updated_at=?"]
        vals = [int(scanned or 0), int(r["total"] or 0), int(r["done"] or 0),
                int(r["failed"] or 0), int(r["skipped"] or 0),
                int(r["total_size"] or 0), int(r["done_size"] or 0), now]
        if status is not None:
            sets.append("status=?")
            vals.append(status)
        vals.append(int(task_id))
        c.execute("UPDATE cross_tasks SET " + ", ".join(sets) + " WHERE id=?", vals)
        c.commit()


def get_cross_task(task_id: int):
    with _LOCK:
        c = get_conn()
        return _row(c.execute("SELECT * FROM cross_tasks WHERE id=?",
                              (task_id,)).fetchone())


def list_cross_tasks():
    with _LOCK:
        c = get_conn()
        return [dict(r) for r in c.execute(
            "SELECT * FROM cross_tasks ORDER BY id DESC")]


def list_cross_files(task_id: int):
    with _LOCK:
        c = get_conn()
        return [dict(r) for r in c.execute(
            "SELECT * FROM cross_files WHERE task_id=? ORDER BY id ASC",
            (task_id,))]


def get_cross_file(file_id: int):
    with _LOCK:
        c = get_conn()
        return _row(c.execute("SELECT * FROM cross_files WHERE id=?",
                              (file_id,)).fetchone())


def update_cross_task(task_id: int, **fields):
    data = {k: v for k, v in (fields or {}).items() if k in _CROSS_TASK_FIELDS}
    if not data:
        return
    data["updated_at"] = time.time()
    cols = ", ".join(k + "=?" for k in data)
    with _LOCK:
        c = get_conn()
        c.execute("UPDATE cross_tasks SET " + cols + " WHERE id=?",
                  list(data.values()) + [int(task_id)])
        c.commit()


def update_cross_file(file_id: int, **fields):
    data = {k: v for k, v in (fields or {}).items() if k in _CROSS_FILE_FIELDS}
    if not data:
        return
    data["updated_at"] = time.time()
    cols = ", ".join(k + "=?" for k in data)
    with _LOCK:
        c = get_conn()
        c.execute("UPDATE cross_files SET " + cols + " WHERE id=?",
                  list(data.values()) + [int(file_id)])
        c.commit()


def delete_cross_task(task_id: int) -> None:
    with _LOCK:
        c = get_conn()
        c.execute("DELETE FROM cross_files WHERE task_id=?", (int(task_id),))
        c.execute("DELETE FROM cross_tasks WHERE id=?", (int(task_id),))
        c.commit()


def clear_cross_tasks(status: str | None = None) -> int:
    with _LOCK:
        c = get_conn()
        if status:
            ids = [r[0] for r in c.execute(
                "SELECT id FROM cross_tasks WHERE status=?", (status,))]
            for tid in ids:
                c.execute("DELETE FROM cross_files WHERE task_id=?", (tid,))
                c.execute("DELETE FROM cross_tasks WHERE id=?", (tid,))
        else:
            c.execute("DELETE FROM cross_files")
            c.execute("DELETE FROM cross_tasks")
        c.commit()
        return len(ids) if status else 1


def cross_pending_tasks():
    with _LOCK:
        c = get_conn()
        # 与任务列表展示顺序一致（列表按 id DESC，顶部是最新添加/最靠前的任务）
        return [dict(r) for r in c.execute(
            "SELECT * FROM cross_tasks WHERE status IN ('pending','running') "
            "ORDER BY id DESC")]


def cross_running_files(task_id: int):
    """跨盘任务当前正在处理的文件（用于目录行显示 校验中/上传中/秒传中 与速度）。"""
    with _LOCK:
        c = get_conn()
        return [dict(r) for r in c.execute(
            "SELECT id, rel_path, name, mode, speed, progress, size_done, size "
            "FROM cross_files WHERE task_id=? AND is_dir=0 AND status='running' "
            "ORDER BY id ASC", (int(task_id),))]


def reset_cross_running():
    """服务重启：running 任务与文件回到待处理。"""
    with _LOCK:
        c = get_conn()
        c.execute("UPDATE cross_tasks SET status='pending' "
                  "WHERE status IN ('running','scanning')")
        c.execute("UPDATE cross_files SET status='pending', speed=0 "
                  "WHERE status='running'")
        c.commit()


def refresh_cross_counts(task_id: int):
    with _LOCK:
        c = get_conn()
        r = c.execute(
            "SELECT COUNT(*) total,"
            " SUM(CASE WHEN status='done' THEN 1 ELSE 0 END) done,"
            " SUM(CASE WHEN status='failed' THEN 1 ELSE 0 END) failed,"
            " SUM(CASE WHEN status='skipped' THEN 1 ELSE 0 END) skipped,"
            # 大小只按文件行累加：目录行的 size_done 是子文件字节的聚合，
            # 一起算会重复计数（曾出现 done_size 43GB > 实际 18.7GB）。
            " SUM(CASE WHEN is_dir=0 THEN COALESCE(size,0) ELSE 0 END) total_size,"
            " SUM(CASE WHEN is_dir=0 AND status IN ('done','skipped') THEN COALESCE(size,0)"
            "          WHEN is_dir=0 THEN COALESCE(size,0) * COALESCE(progress,0) / 100.0"
            "          ELSE 0 END) done_size"
            " FROM cross_files WHERE task_id=?", (int(task_id),)).fetchone()
        c.execute(
            "UPDATE cross_tasks SET files_total=?, files_done=?,"
            " files_failed=?, files_skipped=?, total_size=?, done_size=?,"
            " updated_at=? WHERE id=?",
            (int(r["total"] or 0), int(r["done"] or 0),
             int(r["failed"] or 0), int(r["skipped"] or 0),
             int(r["total_size"] or 0), int(r["done_size"] or 0),
             time.time(), int(task_id)))
        c.commit()


def cross_stats():
    with _LOCK:
        c = get_conn()
        out = {"running": 0, "done": 0, "failed": 0, "total": 0}
        for r in c.execute("SELECT status, COUNT(*) n FROM cross_tasks GROUP BY status"):
            n = int(r["n"] or 0)
            st = r["status"] or "pending"
            out["total"] += n
            if st in ("pending", "running", "paused", "scanning"):
                out["running"] += n
            elif st == "done":
                out["done"] += n
            elif st == "failed":
                out["failed"] += n
        return out

def cross_dir_aggs(task_id: int, parent_rel: str) -> dict:
    """按「父目录的直接子项」聚合每个子项的真实计数（只统计文件行）。

    目录行上的 files_done 等字段是 bump_cross_dirs 累加出来的，
    重跑/重试后可能重复累加（曾出现 done>total），这里直接按子孙文件现算。
    """
    rel = str(parent_rel or "").strip("/")
    prefix = (rel + "/") if rel else ""
    with _LOCK:
        c = get_conn()
        rows = c.execute(
            "SELECT seg,"
            " SUM(CASE WHEN is_dir=0 THEN 1 ELSE 0 END) files,"
            # 子目录自己那一行不算它自己的子目录：只有更深层的目录才算
            " SUM(CASE WHEN is_dir=1 AND instr(rest,'/')>0 THEN 1 ELSE 0 END) subdirs,"
            # 子孙里还没建好的目录（含自己）：用于判断「进行中」还能不能展示
            " SUM(CASE WHEN is_dir=1 AND status IN ('pending','running','paused')"
            "          THEN 1 ELSE 0 END) dirs_wait,"
            " SUM(CASE WHEN is_dir=0 AND status='done' THEN 1 ELSE 0 END) done,"
            " SUM(CASE WHEN is_dir=0 AND status='failed' THEN 1 ELSE 0 END) failed,"
            " SUM(CASE WHEN is_dir=0 AND status='skipped' THEN 1 ELSE 0 END) skipped,"
            " SUM(CASE WHEN is_dir=0 AND status='paused' THEN 1 ELSE 0 END) paused,"
            " SUM(CASE WHEN is_dir=0 THEN COALESCE(size,0) ELSE 0 END) size_total,"
            " SUM(CASE WHEN is_dir=0 AND status IN ('done','skipped') THEN COALESCE(size,0)"
            "          WHEN is_dir=0 THEN COALESCE(size,0) * COALESCE(progress,0) / 100.0"
            "          ELSE 0 END) size_done"
            " FROM (SELECT CASE WHEN instr(rest,'/')>0"
            "                    THEN substr(rest,1,instr(rest,'/')-1) ELSE rest END seg,"
            "              rest, is_dir, status, size, size_done, progress"
            "       FROM (SELECT substr(rel_path, ?) rest, is_dir, status, size, size_done, progress"
            "             FROM cross_files WHERE task_id=? AND rel_path LIKE ? ESCAPE '\\'"
            "               AND rel_path<>?))"
            " GROUP BY seg",
            (len(prefix) + 1, int(task_id), _like_escape(prefix) + "%", prefix)).fetchall()
    out = {}
    for r in rows:
        out[str(r["seg"] or "")] = {
            "files": int(r["files"] or 0),
            "subdirs": int(r["subdirs"] or 0),
            "dirs_wait": int(r["dirs_wait"] or 0),
            "total": int(r["files"] or 0),
            "done": int(r["done"] or 0),
            "failed": int(r["failed"] or 0),
            "skipped": int(r["skipped"] or 0),
            "paused": int(r["paused"] or 0),
            "size_total": int(r["size_total"] or 0),
            "size_done": int(r["size_done"] or 0),
        }
    return out


def cross_dir_children(task_id: int, parent_path: str):
    with _LOCK:
        c = get_conn()
        return [dict(r) for r in c.execute(
            "SELECT * FROM cross_files WHERE task_id=? AND parent_path=? "
            "ORDER BY is_dir DESC, name ASC",
            (int(task_id), str(parent_path or "")))]


def bump_cross_dirs(task_id: int, rel_path: str, done: int = 0,
                    failed: int = 0, skipped: int = 0, size_done: int = 0):
    rel = str(rel_path or "").strip("/")
    parts = rel.split("/")
    if len(parts) < 2:
        return
    anc = ["/".join(parts[:i]) for i in range(1, len(parts))]
    sets, vals = [], []
    if done:
        sets.append("files_done=files_done+?")
        vals.append(int(done))
    if failed:
        sets.append("files_failed=files_failed+?")
        vals.append(int(failed))
    if skipped:
        sets.append("files_skipped=files_skipped+?")
        vals.append(int(skipped))
    if size_done:
        sets.append("size_done=size_done+?")
        vals.append(int(size_done))
    if not sets:
        return
    qmarks = ",".join("?" * len(anc))
    with _LOCK:
        c = get_conn()
        c.execute("UPDATE cross_files SET " + ", ".join(sets)
                  + " WHERE task_id=? AND is_dir=1 AND rel_path IN (" + qmarks + ")",
                  vals + [int(task_id)] + anc)
        c.commit()

def cross_running_mode(task_id: int) -> str:
    """当前正在跑（中转中）的文件用的是哪种方式，用于任务行显示。"""
    with _LOCK:
        c = get_conn()
        r = c.execute(
            "SELECT mode FROM cross_files WHERE task_id=? AND is_dir=0 "
            "AND status='running' ORDER BY id LIMIT 1",
            (int(task_id),)).fetchone()
        return str((r["mode"] if r else "") or "")


def cross_mode_counts(task_id: int) -> dict:
    """统计某任务已完成文件的秒传/中转数量。"""
    out = {"instant": 0, "relay": 0}
    with _LOCK:
        c = get_conn()
        for r in c.execute(
                "SELECT mode, COUNT(*) n FROM cross_files "
                "WHERE task_id=? AND is_dir=0 AND status='done' "
                "GROUP BY mode", (int(task_id),)):
            m = str(r["mode"] or "")
            if m == "instant":
                out["instant"] += int(r["n"] or 0)
            elif m == "relay":
                out["relay"] += int(r["n"] or 0)
    return out

def delete_cross_files(task_id: int, rel: str | None = None,
                       file_ids: list | None = None) -> int:
    with _LOCK:
        c = get_conn()
        if file_ids:
            qmarks = ",".join("?" * len(file_ids))
            cur = c.execute("DELETE FROM cross_files WHERE task_id=? AND id IN ("
                            + qmarks + ")", [int(task_id)] + [int(x) for x in file_ids])
        elif rel:
            cur = c.execute(
                "DELETE FROM cross_files WHERE task_id=? AND "
                "(rel_path=? OR rel_path LIKE ? ESCAPE '\\')",
                (int(task_id), str(rel), _like_prefix(rel)))
        else:
            return 0
        c.commit()
        return cur.rowcount or 0


def retry_cross_files(task_id: int, rel: str | None = None,
                      file_ids: list | None = None) -> int:
    """失败/跳过/暂停的文件重新排队（子项「重试」）。"""
    with _LOCK:
        c = get_conn()
        if file_ids:
            qmarks = ",".join("?" * len(file_ids))
            cur = c.execute(
                "UPDATE cross_files SET status='pending', error=NULL, mode='',"
                " speed=0, progress=0, size_done=0, finished_at=NULL"
                " WHERE task_id=? AND is_dir=0 AND status IN"
                " ('failed','skipped','paused') AND id IN (" + qmarks + ")",
                [int(task_id)] + [int(x) for x in file_ids])
        elif rel:
            cur = c.execute(
                "UPDATE cross_files SET status='pending', error=NULL, mode='',"
                " speed=0, progress=0, size_done=0, finished_at=NULL"
                " WHERE task_id=? AND is_dir=0 AND status IN"
                " ('failed','skipped','paused') AND"
                " (rel_path=? OR rel_path LIKE ? ESCAPE '\\')",
                (int(task_id), str(rel), _like_prefix(rel)))
        else:
            cur = c.execute(
                "UPDATE cross_files SET status='pending', error=NULL, mode='',"
                " speed=0, progress=0, size_done=0, finished_at=NULL"
                " WHERE task_id=? AND is_dir=0 AND status IN"
                " ('failed','skipped','paused')", (int(task_id),))
        c.commit()
        return cur.rowcount or 0


def pause_cross_files(task_id: int, rel: str | None = None) -> int:
    with _LOCK:
        c = get_conn()
        if rel:
            cur = c.execute(
                "UPDATE cross_files SET status='paused', speed=0 "
                "WHERE task_id=? AND is_dir=0 AND "
                "(rel_path=? OR rel_path LIKE ? ESCAPE '\\')",
                (int(task_id), str(rel), _like_prefix(rel)))
        else:
            cur = c.execute(
                "UPDATE cross_files SET status='paused', speed=0 "
                "WHERE task_id=? AND is_dir=0 AND status IN "
                "('pending','running','failed')", (int(task_id),))
        c.commit()
        return cur.rowcount or 0


def resume_cross_files(task_id: int, rel: str | None = None) -> int:
    with _LOCK:
        c = get_conn()
        if rel:
            cur = c.execute(
                "UPDATE cross_files SET status='pending', error=NULL, speed=0 "
                "WHERE task_id=? AND is_dir=0 AND status='paused' AND "
                "(rel_path=? OR rel_path LIKE ? ESCAPE '\\')",
                (int(task_id), str(rel), _like_prefix(rel)))
        else:
            cur = c.execute(
                "UPDATE cross_files SET status='pending', error=NULL, speed=0 "
                "WHERE task_id=? AND is_dir=0 AND status='paused'", (int(task_id),))
        c.commit()
        return cur.rowcount or 0


def set_cross_file_status(task_id: int, file_id: int, status: str) -> None:
    with _LOCK:
        c = get_conn()
        c.execute("UPDATE cross_files SET status=?, speed=0, error=NULL "
                  "WHERE task_id=? AND id=?", (status, int(task_id), int(file_id)))
        c.commit()


# ---------- 手动编辑集标记（刮削/追溯命中即跳过） ----------
def _manual_mark_keys(override: dict) -> set:
    ov = override or {}
    keys = set()
    for key in (ov.get("episodes") or {}).keys():
        parts = str(key).split(":", 1)
        if (len(parts) == 2 and parts[0].strip().lstrip("-").isdigit()
                and parts[1].strip().isdigit()):
            keys.add((int(parts[0]), int(parts[1])))
    for key in (ov.get("deleted_episodes") or []):
        parts = str(key).split(":", 1)
        if (len(parts) == 2 and parts[0].strip().lstrip("-").isdigit()
                and parts[1].strip().isdigit()):
            keys.add((int(parts[0]), int(parts[1])))
    return keys


def sync_scrape_manual_marks(tmdb_id, meta_id=0, override=None,
                             source: str = "") -> int:
    """把某作品的手动编辑集同步进标记表（override.episodes 的镜像）。

    恢复默认（override 里不再有该集）时会删除对应标记。
    """
    tid = int(tmdb_id or 0)
    if tid <= 0:
        return 0
    keys = _manual_mark_keys(override or {})
    now = time.time()
    with _LOCK:
        c = get_conn()
        mid = int(meta_id or 0)
        old = {(int(r["season"]), int(r["episode"]))
               for r in c.execute(
                   "SELECT season, episode FROM scrape_manual_marks "
                   "WHERE tmdb_id=? AND meta_id=?", (tid, mid)).fetchall()}
        for s, e in old - keys:
            c.execute("DELETE FROM scrape_manual_marks "
                      "WHERE tmdb_id=? AND meta_id=? AND season=? AND episode=?",
                      (tid, mid, s, e))
        for s, e in keys:
            c.execute(
                "INSERT INTO scrape_manual_marks"
                "(tmdb_id,meta_id,season,episode,source,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?) "
                "ON CONFLICT(tmdb_id,meta_id,season,episode) DO UPDATE SET "
                "source=excluded.source, updated_at=excluded.updated_at",
                (tid, mid, s, e, str(source or ""), now, now))
        c.commit()
    return len(keys)


def scrape_manual_mark_set(tmdb_id) -> set:
    """返回某作品所有手动编辑过的 (season, episode)。"""
    tid = int(tmdb_id or 0)
    if tid <= 0:
        return set()
    with _LOCK:
        c = get_conn()
        rows = c.execute(
            "SELECT season, episode FROM scrape_manual_marks "
            "WHERE tmdb_id=?", (tid,)).fetchall()
    return {(int(r["season"]), int(r["episode"])) for r in rows}


def clear_scrape_manual_marks(tmdb_id) -> int:
    tid = int(tmdb_id or 0)
    if tid <= 0:
        return 0
    with _LOCK:
        c = get_conn()
        cur = c.execute("DELETE FROM scrape_manual_marks WHERE tmdb_id=?",
                        (tid,))
        c.commit()
        return cur.rowcount or 0
