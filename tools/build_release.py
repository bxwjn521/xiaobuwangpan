#!/usr/bin/env python3
"""构建并发布小布网盘(xiaobu-wangpan)在线升级 Release。

用法示例:
  python3 tools/build_release.py \
    --version 1.1.16 \
    --key /path/to/private_ed25519.pem \
    --out /tmp/opencode/wangpan-dist \
    --changelog "修复..." \
    --publish

更新包只包含 app/、static/ 和 VERSION，不包含数据目录与自带运行时(bin/、venv/)。
"""
import argparse
import hashlib
import http.client
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REPO_SLUG_DEFAULT = "bxwjn521/xiaobuwangpan"
PROJECT_ID = "wangpan"
REPLACE_DIRS = ["app", "static"]
REPLACE_FILES = ["VERSION"]
ARCHES = ("x86_64", "aarch64")


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def add_file(tf, src, arcname):
    src = Path(src)
    ti = tf.gettarinfo(str(src), arcname=arcname)
    ti.uid = ti.gid = 0
    ti.uname = ti.gname = "root"
    try:
        mode = os.stat(src).st_mode & 0o777
    except OSError:
        mode = 0o644
    if mode & 0o111:
        mode = 0o755
    else:
        mode = 0o644
    ti.mode = mode
    ti.mtime = int(time.time())
    with open(src, "rb") as f:
        tf.addfile(ti, f)


def add_rel(tf, src_root, rel):
    src = Path(src_root) / rel
    if src.is_file():
        add_file(tf, src, rel)
        return True
    if not src.is_dir():
        return False
    ti = tarfile.TarInfo(rel.rstrip("/"))
    ti.type = tarfile.DIRTYPE
    ti.mode = 0o755
    ti.uid = ti.gid = 0
    ti.uname = ti.gname = "root"
    ti.mtime = int(time.time())
    tf.addfile(ti)
    for dirpath, dirnames, filenames in os.walk(src):
        dirnames[:] = sorted([d for d in dirnames if d != "__pycache__"])
        rel_dir = Path(dirpath).relative_to(src_root).as_posix()
        if rel_dir != rel.rstrip("/"):
            dti = tarfile.TarInfo(rel_dir)
            dti.type = tarfile.DIRTYPE
            dti.mode = 0o755
            dti.uid = dti.gid = 0
            dti.uname = dti.gname = "root"
            dti.mtime = int(time.time())
            tf.addfile(dti)
        for fn in sorted(filenames):
            if fn.endswith(".pyc") or fn == "__pycache__" or fn == ".DS_Store":
                continue
            full = Path(dirpath) / fn
            rel_full = full.relative_to(src_root).as_posix()
            add_file(tf, full, rel_full)
    return True


def build_core_tar(src_root, out_path):
    src_root = Path(src_root)
    with tarfile.open(out_path, "w:gz", compresslevel=9) as tf:
        for rel in REPLACE_DIRS:
            if not add_rel(tf, src_root, rel):
                raise RuntimeError(f"缺少源码目录: {src_root}/{rel}")
        for rel in REPLACE_FILES:
            if not add_rel(tf, src_root, rel):
                raise RuntimeError(f"缺少源码文件: {src_root}/{rel}")
    return out_path


def sign_manifest(manifest_path, sig_path, key_path):
    r = subprocess.run(
        ["openssl", "pkeyutl", "-sign", "-inkey", str(key_path), "-rawin",
         "-in", str(manifest_path), "-out", str(sig_path) + ".bin"],
        capture_output=True, text=True, timeout=60,
    )
    if r.returncode != 0:
        raise RuntimeError(f"签名失败: {r.stderr}")
    raw = Path(str(sig_path) + ".bin").read_bytes()
    Path(str(sig_path) + ".bin").unlink()
    if len(raw) != 64:
        raise RuntimeError("签名长度异常")
    Path(sig_path).write_text(raw.hex() + "\n", encoding="utf-8")


def read_token():
    tok = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if tok:
        return tok.strip()
    hosts = Path("/root/.config/gh/hosts.yml")
    if hosts.exists():
        m = re.search(r"oauth_token:\s*(\S+)", hosts.read_text(encoding="utf-8"))
        if m:
            return m.group(1).strip()
    raise RuntimeError("未找到 GitHub Token（设置 GITHUB_TOKEN 或 gh hosts.yml）")


def api(token, method, path, data=None, timeout=60):
    body = json.dumps(data).encode() if data is not None else None
    req = urllib.request.Request(
        "https://api.github.com" + path, data=body, method=method,
        headers={
            "Authorization": "Bearer " + token,
            "Accept": "application/vnd.github+json",
            "User-Agent": "xiaobu-wangpan-release",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read().decode()
            return r.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        raw = e.read().decode()
        try:
            return e.code, json.loads(raw) if raw else {}
        except Exception:
            return e.code, {"message": raw}


def upload_asset(token, slug, release_id, path, name=None, timeout=1800):
    path = Path(path)
    name = name or path.name
    size = path.stat().st_size
    conn = http.client.HTTPSConnection("uploads.github.com", timeout=timeout)
    q = urllib.parse.urlencode({"name": name})
    conn.putrequest("POST", f"/repos/{slug}/releases/{release_id}/assets?{q}")
    conn.putheader("Authorization", "Bearer " + token)
    conn.putheader("Accept", "application/vnd.github+json")
    conn.putheader("User-Agent", "xiaobu-wangpan-release")
    conn.putheader("Content-Type", "application/octet-stream")
    conn.putheader("Content-Length", str(size))
    conn.endheaders()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            conn.send(chunk)
    resp = conn.getresponse()
    body = resp.read().decode(errors="replace")
    conn.close()
    if resp.status not in (201, 200):
        raise RuntimeError(f"上传 {name} 失败: HTTP {resp.status} {body[:500]}")
    return json.loads(body)


def publish_release(slug, token, tag, title, body, files, log=print):
    st, rel = api(token, "GET", f"/repos/{slug}/releases/tags/{tag}")
    if st == 200:
        release = rel
        log(f"Release {tag} 已存在，更新说明并替换同名资源")
        api(token, "PATCH", f"/repos/{slug}/releases/{release['id']}", {"body": body, "name": title})
    elif st == 404:
        st, rel = api(token, "POST", f"/repos/{slug}/releases", {
            "tag_name": tag,
            "name": title,
            "body": body,
            "draft": False,
            "prerelease": False,
        })
        if st != 201:
            raise RuntimeError(f"创建 Release 失败: HTTP {st} {rel}")
        release = rel
    else:
        raise RuntimeError(f"查询 Release 失败: HTTP {st} {rel}")
    existing = {a["name"]: a["id"] for a in api(token, "GET", f"/repos/{slug}/releases/{release['id']}/assets?per_page=100")[1] or []}
    for f in files:
        f = Path(f)
        name = f.name
        if name in existing:
            api(token, "DELETE", f"/repos/{slug}/releases/assets/{existing[name]}")
        log(f"上传 {name} ({f.stat().st_size // 1024} KB)...")
        upload_asset(token, slug, release["id"], f, name)
    return release


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--version", default="")
    ap.add_argument("--key", default=os.environ.get("XIAOBU_SIGN_KEY", ""))
    ap.add_argument("--out", default="/tmp/opencode/wangpan-dist")
    ap.add_argument("--repo", default=REPO_SLUG_DEFAULT)
    ap.add_argument("--changelog", default="")
    ap.add_argument("--changelog-file", default="")
    ap.add_argument("--release-body", default="")
    ap.add_argument("--release-body-file", default="")
    ap.add_argument("--min-version", default="")
    ap.add_argument("--extra-file", action="append", default=[])
    ap.add_argument("--publish", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    version_file = ROOT / "VERSION"
    if not version_file.exists():
        raise RuntimeError(f"缺少版本文件: {version_file}")
    version = version_file.read_text(encoding="utf-8").strip()
    if not version:
        raise RuntimeError("VERSION 文件为空")
    if args.version and args.version != version:
        raise RuntimeError(f"VERSION={version} 与 --version={args.version} 不一致")
    args.version = version
    changelog = args.changelog
    if args.changelog_file:
        changelog = Path(args.changelog_file).read_text(encoding="utf-8")
    release_body = args.release_body
    if args.release_body_file:
        release_body = Path(args.release_body_file).read_text(encoding="utf-8")
    if not args.key:
        raise RuntimeError("必须指定 Ed25519 私钥 --key（可用 XIAOBU_SIGN_KEY 环境变量）")

    tag = "v" + version
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    print(f"构建小布网盘 {version} -> {out}")

    core_name = f"wangpan-core-{version}.tar.gz"
    core_fp = out / core_name
    print(f"构建 {core_name} ...")
    build_core_tar(ROOT, core_fp)

    published_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    base_url = f"https://github.com/{args.repo}/releases/download/{tag}"
    core_meta = {
        "url": f"{base_url}/{core_name}",
        "sha256": sha256_file(core_fp),
        "size": core_fp.stat().st_size,
    }
    manifest = {
        "schema": 1,
        "release": tag,
        "published_at": published_at,
        "changelog": changelog,
        "projects": {
            PROJECT_ID: {
                "version": version,
                "min_version": args.min_version,
                "full_required": False,
                "published_at": published_at,
                "changelog": changelog,
                "core": {arch: dict(core_meta) for arch in ARCHES},
            }
        },
    }
    manifest_path = out / "latest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    sig_path = out / "latest.json.sig"
    sign_manifest(manifest_path, sig_path, args.key)
    files = [core_fp, manifest_path, sig_path]
    for ef in args.extra_file:
        fp = Path(ef)
        if not fp.exists():
            raise RuntimeError(f"额外文件不存在: {fp}")
        files.append(fp)

    print("构建完成:")
    for f in files:
        print(f"  {f.name}  {f.stat().st_size} bytes  sha256={sha256_file(f)[:16]}...")
    if args.publish and not args.dry_run:
        token = read_token()
        body = release_body if release_body != "" else changelog
        rel = publish_release(args.repo, token, tag, f"小布网盘 {version}", body, files)
        print(f"Release 发布完成: {rel.get('html_url') or tag}")
    else:
        print("未发布（未指定 --publish 或 dry-run）")


if __name__ == "__main__":
    main()
