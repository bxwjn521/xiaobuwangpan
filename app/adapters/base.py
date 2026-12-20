"""网盘适配层抽象基类：所有网盘实现同一套接口"""
import time
from abc import ABC, abstractmethod


class AuthExpired(Exception):
    """登录态失效，需要人工处理（重扫码 / 重填账密）"""

    def __init__(self, drive: str, message: str = "登录态已失效"):
        self.drive = drive
        self.message = message
        super().__init__(f"[{drive}] {message}")


class DriveError(Exception):
    """网盘接口调用失败（非鉴权类）"""

    def __init__(self, drive: str, message: str, code=None):
        self.drive = drive
        self.message = message
        self.code = code
        super().__init__(f"[{drive}] {message}")


class ShareInvalid(DriveError):
    """分享链接解析失败（取消/过期/屏蔽/提取码错误等非临时问题）。"""


class ResumeInvalid(Exception):
    """断点续传状态失效（源文件变化/服务端会话过期等），应回退为从头上传。"""


class DriveAdapter(ABC):
    key: str = ""
    display_name: str = ""
    capabilities: dict = {}
    account_id: str = ""

    # ---------- 账号绑定 ----------
    def bind_account(self, aid: str) -> None:
        """由 registry 注入账号 id：同一类型可以有多个适配器实例。"""
        self.account_id = aid or self.key
        try:
            self._on_account_bound()
        except Exception:
            pass

    def _on_account_bound(self) -> None:
        """子类重写：账号切换后重新加载自己缓存的登录态字段。"""

    def _acct(self) -> dict:
        from .. import config
        return config.get_account(self.account_id) or {}

    def _acct_data(self) -> dict:
        return dict(self._acct().get("data") or {})

    def _save_data(self, data: dict) -> None:
        from .. import config
        config.update_account_data(self.account_id, data or {})

    @staticmethod
    def _fmt_expire(v) -> str:
        """到期时间戳（秒/毫秒）→ YYYY-MM-DD。"""
        try:
            n = int(v or 0)
            if not n:
                return ""
            if n > 1e12:
                n //= 1000
            return time.strftime("%Y-%m-%d", time.localtime(n))
        except Exception:
            return ""

    # ---------- 认证 ----------
    @abstractmethod
    def login_status(self) -> dict:
        """{ok: bool, account: str|None, expire_at: int|None}"""

    @abstractmethod
    def ensure_auth(self) -> None:
        """确保可用；失效抛 AuthExpired"""

    # ---------- 读 ----------
    @abstractmethod
    def list_dir(self, folder_id: str) -> list:
        """[{id, name, size, is_dir, mtime}]"""

    @abstractmethod
    def get_download_url(self, file_id: str) -> str:
        """返回可直接下载的 URL"""

    def quota(self) -> dict:
        return {"used": None, "total": None}

    # ---------- 写（P1 暂不实现） ----------
    def mkdir(self, parent_id: str, name: str) -> str:
        raise NotImplementedError

    def delete(self, ids: list, parent_id: str = "0") -> None:
        """进回收站。parent_id = 这些文件当前所在的父目录（夸克删除必须带上）"""
        raise NotImplementedError

    def move(self, ids: list, target_id: str) -> None:
        raise NotImplementedError

    def copy(self, ids: list, target_id: str) -> None:
        raise NotImplementedError

    def rename(self, file_id: str, new_name: str) -> None:
        raise NotImplementedError

    def upload(self, local_path: str, parent_id: str, on_progress=None,
               on_bytes=None, before_bytes=None, allow_instant=True,
               should_cancel=None, on_multipart=None, on_part=None,
               up_info=None, on_stage=None) -> str:
        raise NotImplementedError

    def probe_instant(self, local_path: str, parent_id: str,
                      md5: str = "", sha1: str = ""):
        """只做秒传探测：命中返回远端 id，未命中返回 None。"""
        return None

    def probe_instant_by_hash(self, parent_id: str, name: str, size: int,
                              md5: str = "", sha1: str = "", on_hit=None):
        """只凭 hash + 文件名 + 大小申请秒传，不读本地文件。

        命中返回远端文件 id；未命中或该盘不支持返回 None。
        未命中时可能已在服务端创建上传会话，由服务端自行过期。
        """
        return None

    def instant_probe_hint(self) -> str:
        """返回该盘秒传所需的参数说明，用于降级日志。"""
        return ""

    def file_hash(self, file_id: str) -> dict:
        """读取远端文件已有的 hash，返回 {'md5': ..., 'sha1': ...}。

        拿不到时返回空 dict；各盘按自己的能力实现。
        """
        return {}

    def exists(self, parent_id: str, name: str):
        raise NotImplementedError

    def wait_task(self, task_id: str, timeout: float = 60.0) -> bool:
        return True

    def query_task(self, task_id: str, timeout: float = 600.0) -> dict:
        return {}

    # ---------- 直链空间 ----------
    def enable_direct_link(self, file_id: str) -> dict:
        raise NotImplementedError

    def disable_direct_link(self, file_id: str) -> dict:
        raise NotImplementedError

    def direct_link_info(self) -> dict:
        raise NotImplementedError

    def get_direct_links(self, ids: list, link_type: int = 1) -> dict:
        raise NotImplementedError

    def list_direct_links(self, page: int = 1, page_size: int = 100) -> dict:
        raise NotImplementedError

    # ---------- 我的分享 ----------
    def list_my_shares(self, page: int = 1, page_size: int = 50) -> dict:
        raise NotImplementedError

    def create_share(self, file_id: str, name: str = "", expire_days: int = 0,
                     access_mode: str = "none", access_code: str = "",
                     guest_fill: bool = False, free_extract: bool = True,
                     paid: bool = False, pay_amount: float = 0,
                     resource_desc: str = "",
                     auto_fill_code: bool = False) -> dict:
        raise NotImplementedError

    def cancel_shares(self, ids: list) -> dict:
        raise NotImplementedError

    def get_share_template(self) -> dict:
        raise NotImplementedError

    def set_share_template(self, template: str) -> dict:
        raise NotImplementedError

    # ---------- 回收站 ----------
    def list_trash(self, page: int = 1, page_size: int = 50) -> dict:
        raise NotImplementedError

    def restore_trash(self, ids: list) -> dict:
        raise NotImplementedError

    def purge_trash(self, ids: list) -> dict:
        raise NotImplementedError

    def empty_trash(self) -> dict:
        raise NotImplementedError

    # ---------- 分享（P4 实现） ----------
    def resolve_share(self, url: str, code: str = "") -> dict:
        raise NotImplementedError

    def list_share(self, share_ctx: dict, folder_id: str) -> list:
        raise NotImplementedError

    def save_share(self, share_ctx: dict, ids: list, target_id: str) -> dict:
        raise NotImplementedError
