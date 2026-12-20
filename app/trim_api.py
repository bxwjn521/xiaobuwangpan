"""飞牛开放 API 客户端：通过 Unix Socket 调用 trimapp 接口。"""
import http.client
import json
import os
import socket
import uuid

SOCKET_PATH = os.environ.get(
    "TRIM_API_SOCKET", "/var/run/trim_open_gateway_apiscope.socket")


class _UnixHTTPConnection(http.client.HTTPConnection):
    def __init__(self, path, timeout=10):
        super().__init__("localhost", timeout=timeout)
        self._socket_path = path

    def connect(self):
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self._socket_path)
        self.sock = sock


def available() -> bool:
    """当前是否具备调用开放 API 的环境（FPK 安装版）。"""
    return bool(os.environ.get("TRIM_API_TOKEN")) and (
        os.path.exists(SOCKET_PATH) or bool(os.environ.get("TRIM_API_SOCKET")))


def call(req: str, data: dict | None = None) -> dict:
    token = (os.environ.get("TRIM_API_TOKEN") or "").strip()
    appname = (os.environ.get("TRIM_APPNAME") or "xiaobu-wangpan").strip()
    if not token:
        raise RuntimeError("当前不在飞牛应用环境中，无法调用目录授权接口")
    body = json.dumps({
        "reqId": uuid.uuid4().hex,
        "req": req,
        "appName": appname,
        "data": data or {},
    }, ensure_ascii=False).encode("utf-8")
    conn = _UnixHTTPConnection(SOCKET_PATH)
    try:
        conn.request("POST", "/api/v1/trimapp", body, {
            "Content-Type": "application/json",
            "Authorization": "Bearer " + token,
        })
        resp = conn.getresponse()
        raw = resp.read()
    finally:
        conn.close()
    try:
        result = json.loads(raw.decode("utf-8"))
    except Exception as exc:
        raise RuntimeError(f"开放 API 返回异常：{exc}")
    if not isinstance(result, dict):
        raise RuntimeError("开放 API 返回格式异常")
    return result
