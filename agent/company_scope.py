"""AI 助手：跨公司只读查询的公司识别与数据目录切换（v1.70.0）。

用户可以用公司全称/简称（如「霖尚」「云睿」「霖尚科技」）询问系统内其他公司账套的
收入、费用、利润；查询只读、不修改当前公司，也不改变侧边栏「当前公司」。
写操作仍只允许当前公司。
"""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

import config
import workspace

_GENERIC = {"昆明", "云南", "禄劝", "科技", "网络", "有限", "公司", "开发", "技术", "信息", "服务"}


def company_choices() -> list[dict[str, str]]:
    """系统内公司列表（只返回展示/匹配需要的字段）。"""
    result: list[dict[str, str]] = []
    try:
        for row in workspace.list_companies():
            result.append({
                "id": str(row.get("id") or ""),
                "name": str(row.get("name") or ""),
                "short_name": str(row.get("short_name") or ""),
            })
    except Exception:  # noqa: BLE001
        pass
    return result


def _match_score(text: str, company: dict[str, str]) -> int:
    q = str(text or "").replace(" ", "").replace("　", "")
    if not q:
        return 0
    best = 0
    terms = [company.get("name") or "", company.get("short_name") or "", company.get("id") or ""]
    for term in terms:
        term = term.replace(" ", "")
        if not term:
            continue
        if term in q:
            best = max(best, 100 + len(term))
        # 用户可能只说简称/字号（如「霖尚」「云睿」）：取前缀片段匹配，排除泛化词。
        for length in range(2, min(8, len(term)) + 1):
            fragment = term[:length]
            if fragment in _GENERIC:
                continue
            if fragment in q and len(fragment) >= 2:
                best = max(best, 10 + len(fragment))
    return best


def resolve_company(query: Any) -> dict[str, Any] | None:
    """按公司全称/简称/ID 找公司；query 为空返回当前公司。"""
    text = str(query or "").strip()
    if not text:
        try:
            return workspace.active_company()
        except Exception:  # noqa: BLE001
            return None
    try:
        companies = workspace.list_companies()
    except Exception:  # noqa: BLE001
        companies = []
    scored = [(_match_score(text, row), row) for row in companies]
    scored = [(score, row) for score, row in scored if score > 0]
    if not scored:
        return None
    scored.sort(key=lambda pair: pair[0], reverse=True)
    # 同分时优先当前公司；避免把「昆明」「云南」等泛词当公司。
    top_score = scored[0][0]
    top = [row for score, row in scored if score == top_score]
    try:
        active_id = workspace.active_company_id()
    except Exception:  # noqa: BLE001
        active_id = ""
    for row in top:
        if str(row.get("id")) == active_id:
            return dict(row)
    return dict(top[0])


@contextmanager
def company_data_scope(company: dict[str, Any] | None) -> Iterator[None]:
    """临时把数据目录切到目标公司（不持久化、不改变当前公司），退出后恢复。"""
    if not company:
        yield
        return
    target_id = str(company.get("id") or "")
    try:
        original_id = workspace.active_company_id()
    except Exception:  # noqa: BLE001
        original_id = ""
    try:
        target_dir = workspace.company_dir(target_id).resolve() if target_id else None
    except Exception:  # noqa: BLE001
        target_dir = None
    try:
        current_dir = Path(config.DATA_DIR).resolve()
    except Exception:  # noqa: BLE001
        current_dir = None
    # 即使 registry 的 active 已是目标公司，也要确认 DATA_DIR 真正指向目标账套。
    switched = bool(target_id and target_dir is not None and target_dir != current_dir)
    if switched:
        workspace.activate(target_id, persist=False)
    try:
        yield
    finally:
        if switched and original_id:
            workspace.activate(original_id, persist=False)


__all__ = ["company_choices", "resolve_company", "company_data_scope"]
