"""刮削中心：实时进度（进程内，供运行页顶部进度条轮询）。

进度按「动作/文件数」等权计：
- 整理阶段：计划里的每一条动作（mkdir/move/rename/rmdir）算 1 步
- 生成阶段：每个 NFO/图片（含跳过的）算 1 步
skip/failed 也计入已完成，保证进度条能走到 100%。
"""
from __future__ import annotations

import threading
import time

_PHASE_CN = {"rename": "整理", "generate": "生成"}


class ScrapePaused(Exception):
    """当前文件处理完后立即停下（暂停/取消）。"""


_STOP_CHECK = {"fn": None}


def set_stop_check(fn):
    """由执行器注入：返回 True 表示需要立刻停（每个文件/动作前检查）。"""
    _STOP_CHECK["fn"] = fn


def should_stop() -> bool:
    fn = _STOP_CHECK.get("fn")
    if not fn:
        return False
    try:
        return bool(fn())
    except Exception:
        return False


class Progress:
    def __init__(self):
        self._lock = threading.RLock()
        self.reset(0)

    def reset(self, task_id=0):
        with self._lock:
            self.task_id = int(task_id or 0)
            self.running = False
            self.phase = ""
            self.total = 0
            self.done = 0
            self.rename_total = 0
            self.rename_done = 0
            self.gen_total = 0
            self.gen_done = 0
            self.failed = 0
            self.skipped = 0
            self.text = ""
            self.item = ""
            self.finished = False
            self.started_at = 0.0
            self.updated_at = 0.0

    # ---------- 生命周期 ----------
    def start(self, task_id, rename_total=0, gen_total=0,
              rename_done=0, gen_done=0):
        with self._lock:
            self.reset(task_id)
            self.running = True
            self.rename_total = max(0, int(rename_total or 0))
            self.gen_total = max(0, int(gen_total or 0))
            # 续跑：已完成的不重复计入分母
            self.rename_done = min(int(rename_done or 0), self.rename_total)
            self.gen_done = min(int(gen_done or 0), self.gen_total)
            self.total = self.rename_total + self.gen_total
            self.done = self.rename_done + self.gen_done
            self.started_at = time.time()
            self.updated_at = self.started_at
            self.text = "准备开始…"

    def finish(self, text="", fill=True):
        with self._lock:
            self.running = False
            self.finished = True
            if fill:
                # 有步骤没执行（例如作品级失败提前退出）：按「跳过」补齐，
                # 既保证进度条能到 100%，也保持 total = rename + gen 的完整性
                missing = self.total - self.done
                if missing > 0:
                    self.done = self.total
                    self.skipped += missing
            self.text = text or ("完成：%d 个文件/动作，失败 %d 个"
                                 % (self.done, self.failed))
            self.updated_at = time.time()

    def set_phase(self, phase):
        with self._lock:
            self.phase = phase
            self.updated_at = time.time()

    def add_total(self, n):
        """整理计划重算时修正整理段分母。"""
        with self._lock:
            n = int(n or 0)
            self.rename_total += n
            self.total += n
            self.updated_at = time.time()

    def set_item(self, name):
        with self._lock:
            self.item = str(name or "")
            self.updated_at = time.time()

    def set_text(self, text):
        with self._lock:
            self.text = str(text or "")
            self.updated_at = time.time()

    def step_done(self, ok=True, skipped=False):
        with self._lock:
            self.done += 1
            if self.phase == "rename":
                self.rename_done += 1
            else:
                self.gen_done += 1
            if not ok:
                self.failed += 1
            elif skipped:
                self.skipped += 1
            self.updated_at = time.time()

    def snapshot(self) -> dict:
        with self._lock:
            total = max(self.total, 1)
            percent = round(min(100.0, self.done * 100.0 / total), 1)
            return {
                "task_id": self.task_id,
                "running": self.running,
                "finished": self.finished,
                "phase": self.phase,
                "phase_cn": _PHASE_CN.get(self.phase, ""),
                "total": self.total,
                "done": self.done,
                "percent": percent if self.total else 0,
                "rename_total": self.rename_total,
                "rename_done": self.rename_done,
                "gen_total": self.gen_total,
                "gen_done": self.gen_done,
                "failed": self.failed,
                "skipped": self.skipped,
                "text": self.text,
                "item": self.item,
                "updated_at": self.updated_at,
            }


PROGRESS = Progress()


def snapshot(task_id=0) -> dict:
    snap = PROGRESS.snapshot()
    if task_id and int(task_id) != int(snap.get("task_id") or 0):
        # 该任务还没开始跑（或已被删）：返回同结构空进度
        snap.update({
            "task_id": int(task_id), "running": False, "finished": False,
            "phase": "", "phase_cn": "", "total": 0, "done": 0, "percent": 0,
            "rename_total": 0, "rename_done": 0, "gen_total": 0, "gen_done": 0,
            "failed": 0, "skipped": 0, "text": "等待开始…", "item": "",
        })
    return snap
