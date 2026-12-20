"""刮削中心：整理预览计划（预览结果即最终结果）。

第 4 步预览时把每个作品的完整动作存进 `scrape_rename_plans`，
执行整理时按这份计划走（不再请求 TMDB / 模板），文件对不上才重算该作品。
一次任务一份计划，执行完 / 关闭窗口即删。
"""
from __future__ import annotations

from . import scrape_db as sdb


def load(token: str) -> dict | None:
    return sdb.get_plan(token)


def find_item(plan: dict | None, item: dict) -> dict | None:
    """按作品路径找到计划里的那一条。"""
    if not plan:
        return None
    path = str((item or {}).get("path") or "")
    for ent in ((plan.get("payload") or {}).get("items") or []):
        if str(ent.get("path") or "") == path:
            return ent
    return None


def actions_for(task: dict, item: dict, plan: dict | None = None):
    """取计划里该作品的动作；没有 / 过期返回 None（调用方重算）。"""
    from . import scrape_rename as sr

    plan = plan if plan is not None else load(task.get("plan_token") or "")
    ent = find_item(plan, item)
    if not ent:
        return None
    actions = ent.get("actions") or []
    if not actions:
        return None
    if (task.get("source_type") or "local") != "cloud" and sr.actions_stale(actions):
        return None
    return actions
