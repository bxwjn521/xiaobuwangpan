"""本地 / 网盘 整理逻辑一致性对比测试（不碰真实数据）。"""
import copy
import os
import shutil
import sys

sys.path.insert(0, "/vol1/1000/Docker/opencode/disk/网盘")

from app import scrape_rename as sr
from app import scrape_cloud as sc
from app import scrape_tmdb

# 屏蔽外部依赖（TMDB / DB）
scrape_tmdb.season_map_for = lambda *a, **k: {}
sr._season_episode_titles = lambda *a, **k: {}
sr.sdb.update_item = lambda *a, **k: None
sr.sdb.add_log = lambda *a, **k: None
sr._save_history = lambda *a, **k: None
from app import scrape_db as sdb
sdb.update_item = lambda *a, **k: None
sdb.add_log = lambda *a, **k: None


class FakeAdapter:
    def __init__(self):
        self.nodes = {}
        self.seq = 0

    def _new(self, name, parent, is_dir):
        self.seq += 1
        fid = "f%d" % self.seq
        self.nodes[fid] = {"name": name, "parent": str(parent), "is_dir": is_dir}
        return fid

    def add_dir(self, parent, name):
        return self._new(name, parent, True)

    def add_file(self, parent, name):
        return self._new(name, parent, False)

    def list_dir(self, fid):
        fid = str(fid)
        return [{"id": i, "name": n["name"], "is_dir": n["is_dir"], "size": 1}
                for i, n in self.nodes.items() if n["parent"] == fid]

    def mkdir(self, parent, name):
        for i, n in self.nodes.items():
            if n["parent"] == str(parent) and n["name"] == name and n["is_dir"]:
                return i
        return self.add_dir(parent, name)

    def rename(self, fid, name):
        self.nodes[fid]["name"] = name

    def move(self, ids, target):
        for i in ids:
            self.nodes[i]["parent"] = str(target)

    def delete(self, ids, parent_id="0"):
        for i in list(ids):
            kids = [k for k, v in self.nodes.items() if v["parent"] == i]
            for c in kids:
                self.delete([c])
            self.nodes.pop(i, None)

    def path(self, fid):
        parts = []
        cur = fid
        while cur in self.nodes:
            parts.append(self.nodes[cur]["name"])
            cur = self.nodes[cur]["parent"]
        return "/".join(reversed(parts))

    def files(self):
        return sorted(self.path(i) for i, n in self.nodes.items() if not n["is_dir"])

    def dirs(self):
        return sorted(self.path(i) for i, n in self.nodes.items() if n["is_dir"])


def build_local(base, files):
    """files: [(相对路径, 是否目录)]，按顺序创建。"""
    shutil.rmtree(base, ignore_errors=True)
    os.makedirs(base, exist_ok=True)
    for rel, is_dir in files:
        p = os.path.join(base, rel)
        if is_dir:
            os.makedirs(p, exist_ok=True)
        else:
            os.makedirs(os.path.dirname(p) or base, exist_ok=True)
            open(p, "w").close()


def build_cloud(files):
    a = FakeAdapter()
    ids = {"": "0"}

    def ensure_dir(rel):
        if not rel:
            return "0"
        if rel in ids:
            return ids[rel]
        fid = a.add_dir(ensure_dir(os.path.dirname(rel).replace(os.sep, "/")),
                        os.path.basename(rel))
        ids[rel] = fid
        return fid

    for rel, is_dir in files:
        name = os.path.basename(rel)
        parent = os.path.dirname(rel).replace(os.sep, "/")
        pid = ensure_dir(parent)
        if is_dir:
            if rel in ids:
                continue
            ids[rel] = a.add_dir(pid, name)
        else:
            a.add_file(pid, name)
    return a, ids


def local_files(base):
    out = []
    for root, dirs, fs in os.walk(base):
        for f in fs:
            out.append(os.path.relpath(os.path.join(root, f), base).replace(os.sep, "/"))
    return sorted(out)


def cloud_files(a, root_path):
    return sorted(p[len(root_path) + 1:] for p in a.files() if p.startswith(root_path + "/"))


def run_local(name, files, item, task, tpl):
    base = "/tmp/opencode/cmp_local"
    build_local(base, files)
    task = dict(task, source_path=base)
    it = copy.deepcopy(item)
    it["path"] = os.path.join(base, it["path"])
    for s in it.get("seasons") or []:
        for e in s["episodes"]:
            e["path"] = os.path.join(base, e["path"])
    actions = sr.mark_conflicts(sr.plan(it, task, tpl))
    res = sr.apply_actions(it, task, actions)
    res["item"] = it
    return local_files(base), res, actions


def run_cloud(name, files, item, task, tpl):
    a, ids = build_cloud(files)
    root = "/"
    task = dict(task, source_path="/", source_id="0")
    it = copy.deepcopy(item)
    orig_path = it["path"]
    it["path"] = "/" + it["path"].lstrip("/")
    it["file_id"] = ids.get(orig_path, "") or it.get("file_id", "")
    it["parent_id"] = ids.get(os.path.dirname(orig_path).replace(os.sep, "/"), "0")
    seasons = []
    for s in item.get("seasons") or []:
        s2 = dict(s)
        eps = []
        for e in s["episodes"]:
            e2 = dict(e)
            rel = e["path"]
            parent_rel = os.path.dirname(rel).replace(os.sep, "/")
            e2["path"] = "/" + rel.lstrip("/")
            e2["parent_id"] = ids.get(parent_rel, "0")
            e2["file_id"] = "missing"
            # 找真实文件 id
            for i, n in a.nodes.items():
                if n["name"] == os.path.basename(rel) and not n["is_dir"]:
                    e2["file_id"] = i
            eps.append(e2)
        s2["episodes"] = eps
        s2["dir_id"] = ids.get(os.path.dirname(s["episodes"][0]["path"]).replace(os.sep, "/"), "")
        s2["path"] = "/" + os.path.dirname(s["episodes"][0]["path"]).lstrip("/")
        seasons.append(s2)
    it["seasons"] = seasons
    actions = sc.mark_conflicts_cloud(sc.plan_for_item(it, task, a, tpl), a)
    res = sc.apply_for_item(it, task, actions, a)
    res["item"] = it
    return sorted(p.lstrip("/") for p in a.files()), res, actions


def compare(title, files, item, task, tpl, expect=None):
    lf, lres, la = run_local(title, files, item, task, tpl)
    cf, cres, ca = run_cloud(title, files, item, task, tpl)
    ok = lf == cf
    print("[%s] %s" % ("一致" if ok else "不一致", title))
    if not ok:
        only_l = [x for x in lf if x not in cf]
        only_c = [x for x in cf if x not in lf]
        print("   仅本地:", only_l[:8])
        print("   仅网盘:", only_c[:8])
    if expect is not None and lf != sorted(expect):
        print("   与预期不符，实际:", lf[:8])
    print("   本地结果:", lf[:6], "…" if len(lf) > 6 else "")
    lp = (lres.get("new_path") or "").replace("/tmp/opencode/cmp_local/", "")
    cp = (cres.get("new_path") or "").lstrip("/")
    if lp != cp:
        print("   作品根路径不一致: 本地=%r 网盘=%r" % (lp, cp))
    # 集路径也要求一致
    lep = [e["path"].replace("/tmp/opencode/cmp_local/", "")
           for s in lres.get("item", {}).get("seasons", []) for e in s["episodes"]]
    cep = [e["path"].lstrip("/") for s in cres.get("item", {}).get("seasons", [])
           for e in s["episodes"]]
    if sorted(lep) != sorted(cep):
        print("   集路径不一致:", sorted(lep)[:4], sorted(cep)[:4])
    return ok


TASK = {"id": 1, "source_path": "/NO", "source_id": "0", "category": "tv"}
TPL = dict(sr.DEFAULT_TEMPLATES)

files_tv = [
    ("Re从零", True),
    ("Re从零/S01", True),
    ("Re从零/S01/01.mp4", False),
    ("Re从零/S01/02.mp4", False),
    ("Re从零/S02", True),
    ("Re从零/S02/01.mp4", False),
    ("Re从零/Specials", True),
    ("Re从零/Specials/01.mp4", False),
    ("Re从零/tvshow.nfo", False),
    ("Re从零/poster.jpg", False),
]
item_tv = {
    "id": 1, "kind": "tv", "name": "Re从零", "path": "Re从零",
    "group": "Re从零",
    "meta": {"tmdb_id": 1, "title": "Re从零", "year": "2016"},
    "seasons": [
        {"season": 1, "episodes": [
            {"path": "Re从零/S01/01.mp4", "name": "01.mp4", "episode": 1, "season": 1},
            {"path": "Re从零/S01/02.mp4", "name": "02.mp4", "episode": 2, "season": 1}]},
        {"season": 2, "episodes": [
            {"path": "Re从零/S02/01.mp4", "name": "01.mp4", "episode": 1, "season": 2}]},
        {"season": 0, "episodes": [
            {"path": "Re从零/Specials/01.mp4", "name": "01.mp4", "episode": 1, "season": 0}]},
    ],
}

i = 0
i += compare("剧集+大IP分组(默认模板)", files_tv, item_tv, TASK, TPL)

tpl2 = dict(TPL); tpl2["season_folder"] = ""
i += compare("剧集+季文件夹模板为空", files_tv, item_tv, TASK, tpl2)

tpl3 = dict(TPL); tpl3["tv_folder"] = ""
i += compare("剧集+剧集文件夹模板为空", files_tv, item_tv, TASK, tpl3)

files_tv_flat = [
    ("上载新生", True),
    ("上载新生/S01", True),
    ("上载新生/S01/a.mp4", False),
]
item_tv_flat = {
    "id": 2, "kind": "tv", "name": "上载新生", "path": "上载新生", "group": "",
    "meta": {"tmdb_id": 2, "title": "上载新生", "year": "2020"},
    "seasons": [{"season": 1, "episodes": [
        {"path": "上载新生/S01/a.mp4", "name": "a.mp4", "episode": 1, "season": 1}]}],
}
i += compare("剧集无分组(保持原结构)", files_tv_flat, item_tv_flat, TASK, TPL)

mv_files = [
    ("某片 (2024)", True),
    ("某片 (2024)/某片.mp4", False),
    ("某片 (2024)/某片.nfo", False),
]
mv_item = {
    "id": 3, "kind": "movie", "name": "某片", "path": "某片 (2024)/某片.mp4",
    "meta": {"tmdb_id": 3, "title": "某片", "year": "2024"},
    "seasons": [{"season": 0, "episodes": [
        {"path": "某片 (2024)/某片.mp4", "name": "某片.mp4", "episode": 0, "season": 0}]}],
}
tm = {"id": 1, "source_path": "/NO", "source_id": "0", "category": "movie"}
i += compare("电影已在同名文件夹", mv_files, mv_item, tm, TPL)

mv_item2 = dict(mv_item)
mv_item2["path"] = "下载/某片.mp4"
files_mv2 = [("下载", True), ("下载/某片.mp4", False), ("下载/某片.nfo", False)]
mv_item2["seasons"] = [{"season": 0, "episodes": [
    {"path": "下载/某片.mp4", "name": "某片.mp4", "episode": 0, "season": 0}]}]
i += compare("电影在下载目录(建文件夹)", files_mv2, mv_item2, tm, TPL)

tpl4 = dict(TPL); tpl4["movie_folder"] = ""
i += compare("电影文件夹模板为空", files_mv2, mv_item2, tm, tpl4)

print("\n综合:", "全部一致" if i == 7 else "%d/7 一致" % i)

# ---------------- 扫描一致性 ----------------
SCAN_TREE = [
    ("综艺", True),
    ("综艺/奔跑吧兄弟", True),
    ("综艺/奔跑吧兄弟/奔跑吧兄弟", True),
    ("综艺/奔跑吧兄弟/奔跑吧兄弟/S01/01.mp4", False),
    ("综艺/奔跑吧兄弟/奔跑吧特别篇", True),
    ("综艺/奔跑吧兄弟/奔跑吧特别篇/天路篇", True),
    ("综艺/奔跑吧兄弟/奔跑吧特别篇/天路篇/01.mp4", False),
    ("综艺/奔跑吧兄弟/奔跑吧特别篇/天路篇/02.mp4", False),
    ("综艺/奔跑吧兄弟/奔跑吧特别篇/茶马古道篇", True),
    ("综艺/奔跑吧兄弟/奔跑吧特别篇/茶马古道篇/20240301 第3期上.mp4", False),
    ("综艺/奔跑吧兄弟/奔跑吧特别篇/茶马古道篇/20240201 第2期.mp4", False),
    ("综艺/你好星期六", True),
    ("综艺/你好星期六/S01/01.mp4", False),
    ("综艺/你好星期六/S02/01.mp4", False),
    ("综艺/你好星期六/Specials/a.mp4", False),
    ("动漫", True),
    ("动漫/Re从零", True),
    ("动漫/Re从零/S01/01.mp4", False),
    ("动漫/Re从零/新编集版", True),
    ("动漫/Re从零/新编集版/S01/01.mp4", False),
    ("动漫/七龙珠", True),
    ("动漫/七龙珠/龙珠Z", True),
    ("动漫/七龙珠/龙珠Z/S01/01.mp4", False),
    ("动漫/七龙珠/龙珠", True),
    ("动漫/七龙珠/龙珠/S01/01.mp4", False),
    ("动漫/单季番", True),
    ("动漫/单季番/S01/01.mp4", False),
    ("动漫/单季番/S01/02.mp4", False),
]

def scan_local_sig(root):
    items = scan_local(root, "auto", category="variety")
    out = []
    for it in items:
        out.append((
            it["name"], it.get("group") or "", it["kind"],
            tuple((s["season"], tuple(e["episode"] for e in s["episodes"]))
                  for s in it["seasons"]),
        ))
    return sorted(out)

def scan_cloud_sig(root):
    a, ids = build_cloud(SCAN_TREE)
    rid = ids.get(root, "0")
    # 只扫这个根目录：临时把其它顶层目录挪到根之外
    for i, n in list(a.nodes.items()):
        if n["parent"] == "0" and n["name"] != root:
            n["parent"] = "__skip__"
    items = sc.scan_cloud(a, rid, "/" + root, "auto", category="variety")
    out = []
    for it in items:
        out.append((
            it["name"], it.get("group") or "", it["kind"],
            tuple((s["season"], tuple(e["episode"] for e in s["episodes"]))
                  for s in it["seasons"]),
        ))
    return sorted(out)

base = "/tmp/opencode/cmp_scan"
build_local(base, [])
for rel, is_dir in SCAN_TREE:
    p = os.path.join(base, rel)
    if is_dir:
        os.makedirs(p, exist_ok=True)
    else:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        open(p, "w").close()

from app.scrape_scan import scan_local
l = scan_local_sig(os.path.join(base, "综艺")) + scan_local_sig(os.path.join(base, "动漫"))
c = [x for x in scan_cloud_sig("综艺")] + [x for x in scan_cloud_sig("动漫")]
print("\n扫描一致性:", "一致" if l == c else "不一致")
if l != c:
    for x in l:
        if x not in c:
            print("   仅本地:", x)
    for x in c:
        if x not in l:
            print("   仅网盘:", x)

# ---- 篇章 + 大 IP 分组 ----
files_ch = [
    ("奔跑吧兄弟", True),
    ("奔跑吧兄弟/奔跑吧特别篇", True),
    ("奔跑吧兄弟/奔跑吧特别篇/天路篇", True),
    ("奔跑吧兄弟/奔跑吧特别篇/天路篇/01.mp4", False),
    ("奔跑吧兄弟/奔跑吧特别篇/天路篇/02.mp4", False),
]
item_ch = {
    "id": 9, "kind": "tv", "name": "天路篇", "path": "奔跑吧兄弟/奔跑吧特别篇/天路篇",
    "group": "奔跑吧兄弟",
    "meta": {"tmdb_id": 9, "title": "奔跑吧·特别篇", "year": "2020"},
    "seasons": [{"season": 1, "episodes": [
        {"path": "奔跑吧兄弟/奔跑吧特别篇/天路篇/01.mp4", "name": "01.mp4", "episode": 1, "season": 1},
        {"path": "奔跑吧兄弟/奔跑吧特别篇/天路篇/02.mp4", "name": "02.mp4", "episode": 2, "season": 1}]}],
}
i2 = compare("篇章+大IP分组", files_ch, item_ch, dict(TASK, category="variety"), TPL)

# ---- 目标已存在时两边都跳过 ----
files_dup = [
    ("节目", True),
    ("节目/S01", True),
    ("节目/S01/01.mp4", False),
    ("节目/节目 - S01E01.mp4", False),
]
item_dup = {
    "id": 10, "kind": "tv", "name": "节目", "path": "节目", "group": "",
    "meta": {"tmdb_id": 10, "title": "节目", "year": "2024"},
    "seasons": [{"season": 1, "episodes": [
        {"path": "节目/S01/01.mp4", "name": "01.mp4", "episode": 1, "season": 1}]}],
}
lf, lres, la = run_local("dup", files_dup, item_dup, dict(TASK), TPL)
cf, cres, ca = run_cloud("dup", files_dup, item_dup, dict(TASK), TPL)
print("[%s] 目标已存在：本地失败/跳过 %s，网盘失败/跳过 %s" % (
    "一致" if lf == cf else "不一致", (lres["failed"], lres["skipped"]),
    (cres["failed"], cres["skipped"])))

# ---- 更多结构：年份季 / 第N季 / Season / 单数字季 / 特别篇 / 跳过目录 ----
MORE_TREE = [
    ("综艺X", True),
    ("综艺X/某综艺", True),
    ("综艺X/某综艺/2023/01.mp4", False),
    ("综艺X/某综艺/2024/01.mp4", False),
    ("综艺X/某综艺/2024/02.mp4", False),
    ("综艺X/某综艺/特别篇/a.mp4", False),
    ("综艺X/某综艺/@eaDir/ignored.mp4", False),
    ("综艺X/某综艺/.hidden/x.mp4", False),
    ("剧集X", True),
    ("剧集X/某剧", True),
    ("剧集X/某剧/第2季/01.mp4", False),
    ("剧集X/某剧/Season 3/01.mp4", False),
    ("剧集X/某剧/4/01.mp4", False),
    ("剧集X/某剧/01.mp4", False),
    ("剧集X/某剧/花絮/extra.mp4", False),
]

def sig(items):
    return sorted((it["name"], it.get("group") or "", it["kind"],
                   tuple((s["season"], tuple(e["episode"] for e in s["episodes"]))
                         for s in it["seasons"])) for it in items)

base2 = "/tmp/opencode/cmp_more"
build_local(base2, [])
for rel, is_dir in MORE_TREE:
    pth = os.path.join(base2, rel)
    if is_dir:
        os.makedirs(pth, exist_ok=True)
    else:
        os.makedirs(os.path.dirname(pth), exist_ok=True)
        open(pth, "w").close()

l1 = sig(scan_local(os.path.join(base2, "综艺X"), "auto", category="variety"))
l2 = sig(scan_local(os.path.join(base2, "剧集X"), "auto", category="variety"))

def cloud_scan_one(root):
    a, ids = build_cloud(MORE_TREE)
    for i, n in list(a.nodes.items()):
        if n["parent"] == "0" and n["name"] != root:
            n["parent"] = "__skip__"
    return sig(sc.scan_cloud(a, ids[root], "/" + root, "auto", category="variety"))

c1 = cloud_scan_one("综艺X")
c2 = cloud_scan_one("剧集X")
print("\n扩展扫描一致性:", "一致" if (l1, l2) == (c1, c2) else "不一致")
if l1 != c1:
    print("  综艺 仅本地:", [x for x in l1 if x not in c1])
    print("  综艺 仅网盘:", [x for x in c1 if x not in l1])
if l2 != c2:
    print("  剧集 仅本地:", [x for x in l2 if x not in c2])
    print("  剧集 仅网盘:", [x for x in c2 if x not in l2])

# ---- 根目录本身是单剧 / 电影扫描 ----
print()
a, ids = build_cloud([("剧", True), ("剧/S01/01.mp4", False), ("剧/S02/01.mp4", False)])
for i, n in list(a.nodes.items()):
    if n["parent"] == "0" and n["name"] != "剧":
        n["parent"] = "__skip__"
cloud_single = sig(sc.scan_cloud(a, ids["剧"], "/剧", "auto", category="tv"))
loc_single = sig(scan_local(os.path.join(base2, "综艺X", "某综艺"), "auto", category="variety")) if False else None
# 用独立目录验证本地
base3 = "/tmp/opencode/cmp_single/剧"
build_local(base3, [("S01/01.mp4", False), ("S02/01.mp4", False)])
loc_single = sig(scan_local(base3, "auto", category="tv"))
print("根目录本身是单剧:", "一致" if loc_single == cloud_single else "不一致",
      loc_single, cloud_single if loc_single != cloud_single else "")

mv_tree = [("电影", True), ("电影/某片 (2024)", True), ("电影/某片 (2024)/某片.mp4", False),
           ("电影/老片", True), ("电影/老片/老片.2001.1080p.mp4", False)]
a2, ids2 = build_cloud(mv_tree)
for i, n in list(a2.nodes.items()):
    if n["parent"] == "0" and n["name"] != "电影":
        n["parent"] = "__skip__"
cloud_mv = sorted((x["name"], x["year"]) for x in sc.scan_cloud(a2, ids2["电影"], "/电影", "auto", category="movie"))
base4 = "/tmp/opencode/cmp_mv"
build_local(base4, [("某片 (2024)", True), ("某片 (2024)/某片.mp4", False),
                    ("老片", True), ("老片/老片.2001.1080p.mp4", False)])
loc_mv = sorted((x["name"], x["year"]) for x in scan_local(base4, "auto", category="movie"))
print("电影扫描:", "一致" if loc_mv == cloud_mv else "不一致", loc_mv, "" if loc_mv == cloud_mv else cloud_mv)

# ---- 目标已存在：两边都跳过 ----
files_dup2 = [("节目", True), ("节目/S01", True), ("节目/S01/01.mp4", False),
              ("节目/S01/节目 - S01E01.mp4", False)]
item_dup2 = {"id": 11, "kind": "tv", "name": "节目", "path": "节目", "group": "",
             "meta": {"tmdb_id": 11, "title": "节目", "year": "2024"},
             "seasons": [{"season": 1, "episodes": [
                 {"path": "节目/S01/01.mp4", "name": "01.mp4", "episode": 1, "season": 1}]}]}
lf2, lres2, _ = run_local("dup2", files_dup2, item_dup2, dict(TASK), TPL)
cf2, cres2, _ = run_cloud("dup2", files_dup2, item_dup2, dict(TASK), TPL)
print("目标已存在:", "一致" if lf2 == cf2 else "不一致",
      "本地(失败,跳过)=%s 网盘(失败,跳过)=%s" % ((lres2["failed"], lres2["skipped"]),
                                                 (cres2["failed"], cres2["skipped"])))
