"""各网盘端到端自检：上传两个小视频 → 扫描 → 整理（plan+apply）→ 校验 → 清理。

只在各自创建的 _wk_e2e_* 目录里操作，结束会删掉整个测试目录。
"""
import os
import sys
import time
import traceback

sys.path.insert(0, "/vol1/1000/Docker/opencode/disk/网盘")

from app import scrape_rename as sr
from app import scrape_cloud as sc

# 不打 TMDB / 不写库
sr._season_episode_titles = lambda *a, **k: {}
import app.scrape_tmdb as tmdb
tmdb.season_map_for = lambda *a, **k: {}
sr.sdb.update_item = lambda *a, **k: None
sr.sdb.add_log = lambda *a, **k: None
sr._save_history = lambda *a, **k: None
import app.scrape_db as sdb
sdb.update_item = lambda *a, **k: None
sdb.add_log = lambda *a, **k: None

from app.registry import get_adapter

DRIVES = ["quark", "pan123", "115", "guangya", "baidu", "cloud189", "alipan"]
ROOTS = ["0", "/", "root", "-11", ""]
TMP = "/tmp/opencode/e2e_files"


def pick_root(ad):
    for c in ROOTS:
        try:
            ad.list_dir(c)
            return c
        except Exception:
            continue
    return None


def find(ad, parent, name):
    for x in ad.list_dir(parent):
        if str(x.get("name")) == name:
            return x
    return None


def retry(fn, *a, **k):
    last = None
    for i in range(3):
        try:
            return fn(*a, **k)
        except Exception as e:
            last = e
            msg = str(e)
            if any(x in msg for x in ("不存在", "not found", "已存在", "auth", "401", "403")):
                raise
            time.sleep(1.2 * (i + 1))
    raise last


def run(drive):
    print("==== %s" % drive, flush=True)
    try:
        ad = get_adapter(drive)
    except Exception as e:
        print("  适配器失败:", e)
        return False
    root = pick_root(ad)
    if root is None:
        print("  无法确定根目录")
        return False
    stamp = time.strftime("%Y%m%d%H%M%S")
    box_name = "_wk_e2e_%s" % stamp
    box = show = season = None
    ok = True
    try:
        box = retry(ad.mkdir, root, box_name)
        show = retry(ad.mkdir, box, "某综艺")
        season = retry(ad.mkdir, show, "S01")
        # 上传两个小文件
        for i in (1, 2):
            src = os.path.join(TMP, "%02d.mp4" % i)
            try:
                retry(ad.upload, src, season)
            except TypeError:
                retry(ad.upload, src, season, None)
        print("  上传完成", flush=True)

        # 扫描（验证各网盘 walk/识别）
        items = sc.scan_cloud(ad, show, "/" + box_name + "/某综艺", "tv",
                              category="variety")
        if len(items) != 1:
            raise RuntimeError("扫描结果数量异常: %d" % len(items))
        it = items[0]
        print("  扫描: %s 季%d 集%d" % (it["name"], it["season_count"], it["episode_count"]), flush=True)
        if it["episode_count"] != 2:
            raise RuntimeError("集数不对: %d" % it["episode_count"])

        # 整理
        it["id"] = 1
        it["meta"] = {"tmdb_id": 999001, "title": "示例综艺", "year": "2024"}
        it["tmdb_id"] = 999001
        task = {"id": 0, "source_path": "/" + box_name, "source_id": box,
                "category": "variety", "source_type": "cloud", "drive": drive}
        tpl = sr.load_templates()
        acts = sc.mark_conflicts_cloud(sc.plan_for_item(it, task, ad, tpl), ad)
        res = sc.apply_for_item(it, task, acts, ad)
        print("  整理: 成功%d 失败%d 跳过%d" % (res["done"], res["failed"], res["skipped"]), flush=True)
        if res["failed"]:
            raise RuntimeError("整理有失败项: %s" % [d for d in res["details"] if d["status"] == "failed"][:2])

        # 校验结果
        showrow = find(ad, box, "示例综艺")
        if not showrow:
            raise RuntimeError("目标剧集目录不存在")
        secrow = find(ad, showrow["id"], "S01")
        if not secrow:
            raise RuntimeError("目标季目录不存在")
        names = sorted(x["name"] for x in ad.list_dir(secrow["id"]))
        print("  结果文件:", names, flush=True)
        want = ["示例综艺 - S01E01.mp4", "示例综艺 - S01E02.mp4"]
        if not all(w in names for w in want):
            raise RuntimeError("文件名不符合预期: %s" % names)
        print("  PASS", flush=True)
    except Exception as e:
        ok = False
        print("  FAIL:", e, flush=True)
        traceback.print_exc()
    finally:
        try:
            if box:
                retry(ad.delete, [box], root)
        except Exception as e:
            print("  清理失败:", e, flush=True)
        try:
            left = [x["name"] for x in ad.list_dir(root)
                    if str(x.get("name") or "").startswith("_wk_e2e_")]
            print("  清理后残留:", left or "无", flush=True)
        except Exception:
            pass
    return ok


os.makedirs(TMP, exist_ok=True)
for i in (1, 2):
    with open(os.path.join(TMP, "%02d.mp4" % i), "wb") as f:
        f.write(b"\x00" * 4096)

results = {}
for d in DRIVES:
    try:
        results[d] = run(d)
    except Exception as e:
        results[d] = False
        print(" 异常:", e)
print("\n汇总:")
for d in DRIVES:
    print("  %-9s %s" % (d, "OK" if results.get(d) else "FAIL"))
