"""启动 uvicorn：同时监听 IPv4 和 IPv6，避免只绑定 IPv6 导致 127.0.0.1/局域网 IP 访问被拒。"""
import argparse
import os
import socket
import sys

import uvicorn


def _bind(family: int, host: str, port: int) -> socket.socket:
    sock = socket.socket(family, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    if family == socket.AF_INET6:
        try:
            sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
        except OSError:
            pass
    try:
        sock.bind((host, port))
        sock.listen(2048)
    except OSError:
        sock.close()
        raise
    sock.set_inheritable(True)
    return sock


def build_sockets(port: int):
    sockets = []
    errors = []
    for family, host in ((socket.AF_INET, "0.0.0.0"),
                         (socket.AF_INET6, "::")):
        try:
            sockets.append(_bind(family, host, port))
        except OSError as exc:
            errors.append(f"{host}:{port}: {exc}")
    return sockets, errors


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="xiaobu-wangpan server")
    parser.add_argument("--port", type=int,
                        default=int(os.environ.get("PAN_PORT")
                                    or os.environ.get("TRIM_SERVICE_PORT")
                                    or "0"))
    args = parser.parse_args(argv)
    port = args.port
    if port < 1 or port > 65535:
        print("缺少有效服务端口", file=sys.stderr)
        return 2
    sockets, errors = build_sockets(port)
    if not sockets:
        print("监听端口失败: " + "; ".join(errors), file=sys.stderr)
        return 1
    for err in errors:
        print(f"[serve] 跳过监听 {err}", file=sys.stderr, flush=True)
    print(f"[serve] listening on 0.0.0.0:{port} and [::]:{port}", flush=True)
    config = uvicorn.Config(
        "app.main:app",
        log_level="info",
        access_log=True,
        proxy_headers=True,
    )
    server = uvicorn.Server(config)
    server.run(sockets=sockets)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
