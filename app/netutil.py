"""对外 HTTP 请求的网络层：只走 IPv4。

背景：本机公网 IPv6 不可用，而部分站点（Cloudflare 等）同时有 AAAA 记录。
httpx/httpcore 默认会按 getaddrinfo 顺序先试 IPv6，每个地址都要等满连接超时，
表现为「网站明明能访问，却一直超时/测速失败」。这里统一只解析 IPv4。
"""
from __future__ import annotations

import logging
import socket

import httpcore
import httpx

_log = logging.getLogger("netutil")


class IPv4Backend(httpcore.SyncBackend):
    """只解析并连接 IPv4 地址的 httpcore 后端。"""

    def connect_tcp(self, host, port, timeout=None, local_address=None,
                    socket_options=None):
        try:
            infos = socket.getaddrinfo(host, port, socket.AF_INET,
                                       socket.SOCK_STREAM)
        except OSError as e:
            raise httpcore.ConnectError(str(e))
        if not infos:
            raise httpcore.ConnectError("没有可用的 IPv4 地址")
        last = None
        for _family, _socktype, _proto, _canon, addr in infos:
            try:
                return super().connect_tcp(addr[0], port, timeout,
                                           local_address, socket_options)
            except (httpcore.NetworkError, httpcore.TimeoutException) as e:
                last = e
        raise last or httpcore.ConnectError("IPv4 连接失败")


class IPv4Transport(httpx.HTTPTransport):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        try:
            self._pool._network_backend = IPv4Backend()
        except Exception as e:
            # 注入失败会静默退回 IPv6；至少留一条线索，方便排查「能上网但采集超时」
            _log.warning("IPv4 网络后端注入失败，可能退回 IPv6：%s", e)


def ipv4_transport() -> httpx.HTTPTransport:
    """给 httpx.Client 用的 IPv4-only transport（每次新建，随 Client 关闭）。"""
    return IPv4Transport()
