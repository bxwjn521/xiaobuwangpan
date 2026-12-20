"""各网盘适配器写入能力自检（mkdir/rename/move/delete），只在自己创建的临时目录里操作。"""
import sys
import time
import traceback

sys.path.insert(0, "/vol1/1000/Docker/opencode/disk/网盘")

from app.registry import get_adapter

DRIVES = ["quark", "pan123", "115", "guangya", "baidu", "cloud189", "alipan"]
ROOT_CANDIDATES = ["0", "/", "root", "-11", ""]


def pick_root(ad):
    for cand in ROOT_CANDIDATES:
        try:
            rows = ad.list_dir(cand)
            return cand, rows
        except Exception:
            continue
    return None, None


def find(ad, parent, name):
    for x in ad.list_dir(parent):
        if str(x.get("name")) == name:
            return x
    return None


def retry(fn, *a, **k):
    import time as _t
    last = None
    for i in range(3):
        try:
            return fn(*a, **k)
        except Exception as e:
            last = e
            msg = str(e)
            if any(x in msg for x in ("不存在", "not found", "已存在", "auth", "401", "403")):
                raise
            _t.sleep(1.2 * (i + 1))
    raise last


def run(drive):
    print("==== %s" % drive)
    try:
        ad = get_adapter(drive)
    except Exception as e:
        print("  取适配器失败:", e)
        return False
    root, rows = pick_root(ad)
    if root is None:
        print("  列根目录失败（无法确定根 id）")
        return False
    print("  根 id=%r，根下 %d 项" % (root, len(rows)))
    stamp = time.strftime("%Y%m%d%H%M%S")
    name = "_wk_test_%s" % stamp
    name2 = "_wk_test2_%s" % stamp
    a = b = None
    ok = True
    try:
        # mkdir
        a = ad.mkdir(root, name)
        if not a:
            raise RuntimeError("mkdir 未返回 id")
        if not find(ad, root, name):
            raise RuntimeError("mkdir 后列表里找不到")
        print("  mkdir  OK ->", a)

        # 嵌套 mkdir
        b = ad.mkdir(a, "child")
        if not find(ad, a, "child"):
            raise RuntimeError("嵌套 mkdir 后找不到")
        print("  嵌套 mkdir OK ->", b)

        # rename（目录）：baidu 的目录 id 是路径，改完要重新查
        ad.rename(b, "child2")
        row = find(ad, a, "child2")
        if not row:
            raise RuntimeError("rename 后找不到 child2")
        b = row.get("id") or b
        print("  rename OK")

        # move：再建一个目录，把 child2 移进去
        c = ad.mkdir(root, name2)
        retry(ad.move, [b], c)
        if not find(ad, c, "child2"):
            raise RuntimeError("move 后目标目录里找不到")
        print("  move OK")

        # delete：删 child2 与两个测试目录
        retry(ad.delete, [b], c)
        if find(ad, c, "child2"):
            raise RuntimeError("delete 后仍然存在")
        print("  delete OK")
    except Exception as e:
        ok = False
        print("  失败:", e)
        traceback.print_exc()
    finally:
        # 清理：先删子目录，再删测试目录
        for fid, parent in ((b, None), (c, root), (a, root)):
            if not fid:
                continue
            try:
                ad.delete([fid], parent or root)
            except Exception:
                pass
        for nm in (name, name2):
            try:
                row = find(ad, root, nm)
                if row:
                    ad.delete([row.get("id")], root)
            except Exception:
                pass
        left = [x.get("name") for x in ad.list_dir(root)
                if str(x.get("name") or "").startswith("_wk_test")]
        print("  清理后残留:", left or "无")
    return ok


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
