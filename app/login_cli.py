"""命令行设置登录账号密码。

用法（在应用目录下，带上运行环境变量）：
  TRIM_PKGVAR=/vol1/@appdata/xiaobu-wangpan \
  bin/python-runtime/bin/python3 -m app.login_cli set <账号> <密码>

仅用于安装向导之外的手工部署/忘记密码重置。
"""
import sys

from . import login as app_login


def main(argv: list[str]) -> int:
    if len(argv) < 3 or argv[0] != "set":
        print("用法: python3 -m app.login_cli set <账号> <密码>")
        return 1
    name = argv[1].strip()
    password = argv[2]
    if not name:
        print("账号不能为空")
        return 1
    if not app_login.password_ok(password):
        print(f"密码至少 {app_login._MIN_PASSWORD} 位")
        return 1
    app_login.save(name, password)
    print("ok: 登录账号已设置")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
