"""解析 DeepSeek 模型泄漏到 content 里的 DSML 工具调用标记（v1.70.2）。

DeepSeek API 正常情况下把工具调用放在 ``message.tool_calls``；但部分模型/网关会把
工具调用协议直接写成正文（DSML 标记），例如::

    <｜｜DSML｜｜ calls>
    <｜｜DSML｜｜ invoke name="calc_cit_prepay">
    <｜｜DSML｜｜ parameter name="year">2026</｜｜DSML｜｜ parameter>
    </｜｜DSML｜｜ invoke>
    </｜｜DSML｜｜ calls>

若直接展示会漏出 ``<details>`` / DSML 原始标记，且工具不会被执行。本模块做三件事：

1. 从 content 中解析出工具调用（name / arguments），交给 Agent 工具循环执行；
2. 从可见文本中移除 DSML 标记和 ``<details>`` 推理外壳，避免污染回复；
3. 对残缺/未知 DSML 标记做清理，绝不把原始标记展示给用户。

兼容单竖线 `<｜DSML｜ calls>`、双竖线 `<｜｜DSML｜｜ calls>`，以及
``calls`` / ``tool_calls`` / ``function_calls`` 包装名。
"""

from __future__ import annotations

import html
import json
import re
from typing import Any

#: DSML 竖线标记（全角 ｜ 或半角 |，1~3 个）与 DSML 字样
_BAR = r"[｜|]{1,3}"
_DSML = rf"{_BAR}\s*DSML\s*{_BAR}"
_OPEN = rf"<\s*{_DSML}\s*"
_CLOSE = rf"</\s*{_DSML}\s*"

_INVOKE_RE = re.compile(rf"{_OPEN}invoke\b([^>]*)>(.*?){_CLOSE}invoke\s*>", re.S)
_PARAM_RE = re.compile(rf"{_OPEN}parameter\b([^>]*)>(.*?){_CLOSE}parameter\s*>", re.S)
_WRAP_OPEN_RE = re.compile(rf"{_OPEN}(?:calls|tool_calls|function_calls)\s*>", re.I)
_WRAP_CLOSE_RE = re.compile(rf"{_CLOSE}(?:calls|tool_calls|function_calls)\s*>", re.I)
_ANY_DSML_TAG_RE = re.compile(rf"</?\s*{_DSML}\s*[^>]*>", re.I)
_DETAILS_RE = re.compile(r"<details\b[^>]*>(.*?)</details\s*>", re.S | re.I)
_SUMMARY_RE = re.compile(r"<summary\b[^>]*>(.*?)</summary\s*>", re.S | re.I)
_HTML_TAG_RE = re.compile(r"</?(?:details|summary|div|span|p|br|pre|code)\b[^>]*>", re.I)


def _attr(attrs: str, key: str) -> str:
    """从标签属性串中取属性值；支持单/双引号或无引号。"""
    match = re.search(
        rf"\b{re.escape(key)}\s*=\s*(?:\"([^\"]*)\"|'([^']*)'|([^\s>]+))",
        attrs or "",
        re.I,
    )
    if not match:
        return ""
    return next((group for group in match.groups() if group is not None), "")


def _parse_param_value(raw: str) -> Any:
    value = (raw or "").strip()
    # 去掉可能的 CDATA 包裹
    if value.startswith("<![CDATA[") and value.endswith("]]>"):
        return value[9:-3].strip()
    value = html.unescape(value)
    if value == "":
        return ""
    # JSON 对象 / 数组 / 带引号字符串
    if value[0] in "[{\"":
        try:
            return json.loads(value)
        except (ValueError, TypeError):
            pass
    low = value.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    if low in ("null", "none"):
        return None
    if re.fullmatch(r"-?\d+", value):
        try:
            return int(value)
        except ValueError:
            pass
    if re.fullmatch(r"-?\d+\.\d+", value):
        try:
            return float(value)
        except ValueError:
            pass
    return value


def extract_dsml_tool_calls(text: str) -> tuple[list[dict[str, Any]], str]:
    """从正文中解析 DSML 工具调用，返回 ``(tool_calls, 清理后的文本)``。

    ``tool_calls`` 结构：``[{"id", "name", "arguments"}]``，与原生 tool_calls 一致。
    """
    raw = str(text or "")
    calls: list[dict[str, Any]] = []
    for match in _INVOKE_RE.finditer(raw):
        attrs, body = match.group(1), match.group(2)
        name = _attr(attrs, "name").strip()
        if not name:
            # 有些输出把 name 写成子标签 <... name="...">；尽力捞取
            nested = re.search(r'name\s*=\s*["\']([^"\']+)["\']', attrs + body[:200])
            if nested:
                name = nested.group(1).strip()
        if not name:
            continue
        arguments: dict[str, Any] = {}
        for param in _PARAM_RE.finditer(body):
            key = _attr(param.group(1), "name").strip()
            if not key:
                continue
            arguments[key] = _parse_param_value(param.group(2))
        calls.append(
            {
                "id": f"dsml_call_{len(calls) + 1}",
                "name": name,
                "arguments": arguments,
            }
        )
    cleaned = _INVOKE_RE.sub("", raw)
    # 移除整个未成功解析的 invoke 块（例如被截断/缺失闭合标签），避免漏出标记。
    cleaned = re.sub(rf"{_OPEN}invoke\b.*?(?:$|{_CLOSE}invoke\s*>)", "", cleaned, flags=re.S)
    cleaned = _WRAP_OPEN_RE.sub("", cleaned)
    cleaned = _WRAP_CLOSE_RE.sub("", cleaned)
    cleaned = _ANY_DSML_TAG_RE.sub("", cleaned)
    # 清理残留的 DSML token 字样
    cleaned = re.sub(rf"[｜|]{{1,3}}\s*DSML\s*[｜|]{{1,3}}", "", cleaned, flags=re.I)
    return calls, cleaned


def _strip_details(text: str) -> tuple[str, str]:
    """把 ``<details><summary>…</summary>…</details>`` 推理块拆出，返回 (可见文本, 推理文本)。"""
    raw = str(text or "")
    blocks = [m.group(1) for m in _DETAILS_RE.finditer(raw)]
    reasoning_parts: list[str] = []
    for block in blocks:
        summary_match = _SUMMARY_RE.search(block)
        summary = _plain(summary_match.group(1)) if summary_match else ""
        body = _plain(_SUMMARY_RE.sub("", block))
        pieces = [part for part in (summary, body) if part]
        if pieces:
            reasoning_parts.append("\n\n".join(pieces))
    outside = _DETAILS_RE.sub("", raw)
    outside = _plain(outside)
    reasoning = "\n\n".join(reasoning_parts).strip()
    if outside:
        return outside, reasoning
    # 如果整段回复都在 <details> 里（例如只有推理+工具调用），保留推理文本为可见内容，避免空回复。
    if reasoning:
        return reasoning, reasoning
    return "", reasoning


def _plain(text: str) -> str:
    value = _ANY_DSML_TAG_RE.sub("", str(text or ""))
    value = _WRAP_OPEN_RE.sub("", value)
    value = _WRAP_CLOSE_RE.sub("", value)
    value = _HTML_TAG_RE.sub("", value)
    value = re.sub(rf"[｜|]{{1,3}}\s*DSML\s*[｜|]{{1,3}}", "", value, flags=re.I)
    value = re.sub(r"[ \t]+\n", "\n", value)
    value = re.sub(r"\n{3,}", "\n\n", value)
    return value.strip()


def parse_model_content(text: str) -> tuple[str, str, list[dict[str, Any]]]:
    """统一入口：返回 ``(可见文本, 推理文本, DSML tool_calls)``。"""
    raw = str(text or "")
    calls, cleaned = extract_dsml_tool_calls(raw)
    visible, reasoning = _strip_details(cleaned)
    return visible, reasoning, calls


__all__ = ["extract_dsml_tool_calls", "parse_model_content"]
