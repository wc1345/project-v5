# -*- coding: utf-8 -*-
"""多轮对话上下文：归一化历史、解析指代、补全期间，供 agent 检索使用。

前端把本地会话最近几轮压缩成 [{question, answer}] 传给后端；这里把
“它/这个客户/上个月呢”这类追问补全成可检索的独立问题，并生成给模型看的
上下文说明。历史只用于理解指代，本轮事实仍必须由工具重新查询。
"""
from __future__ import annotations

import datetime as dt
import re
from typing import Any

from retrieval import graph_v5

_ENTITY_ID_RE = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]{2,}-\d{3,}(?![\d-])")
_PERIOD_RE = re.compile(
    r"(20\d{2}\s*年?\s*(?:Q[1-4]|第?[一二三四1-4]季度|\d{1,2}\s*月|上半年|下半年)?)"
)
_PRONOUNS = sorted(
    [
        "这个客户", "这家客户", "该客户", "这个项目", "这个合同", "这份合同",
        "这个员工", "这个产品", "这家公司", "该公司", "这个产品线", "这条线",
        "它", "他", "她", "这个", "那个", "这家", "那家", "上述", "前面",
        "刚才", "他们", "它们",
    ],
    key=len,
    reverse=True,
)
_FOLLOW_PREFIXES = (
    "那", "换成", "改成", "改为", "再看", "对比", "还有", "继续", "同比",
    "环比", "上个月", "上月", "本月", "这个月", "上个季度", "上季度",
    "去年同期", "同期", "今年", "去年",
)
_RELATIVE_REPLACEMENTS = {
    "上个月": "上月",
    "上月": "上月",
    "本月": "本月",
    "这个月": "本月",
    "上个季度": "上季度",
    "上季度": "上季度",
    "本季度": "本季度",
    "这个季度": "本季度",
}
_RELATIVE_OUTPUT = {
    "上月": lambda today: _shift_month(today, -1),
    "本月": lambda today: f"{today.year}年{today.month}月",
    "上季度": lambda today: _shift_quarter(today, -1),
    "本季度": lambda today: _quarter_text(today.year, (today.month - 1) // 3 + 1),
}


def _shift_month(today: dt.date, delta: int) -> str:
    year, month = today.year, today.month + delta
    while month <= 0:
        year -= 1
        month += 12
    while month > 12:
        year += 1
        month -= 12
    return f"{year}年{month}月"


def _quarter_text(year: int, quarter: int) -> str:
    return f"{year}年Q{quarter}"


def _shift_quarter(today: dt.date, delta: int) -> str:
    quarter = (today.month - 1) // 3 + 1 + delta
    year = today.year
    while quarter <= 0:
        year -= 1
        quarter += 4
    while quarter > 4:
        year += 1
        quarter -= 4
    return _quarter_text(year, quarter)


def normalize_history(history: Any, limit: int = 4) -> list[dict[str, str]]:
    """接受 [{question, answer}] 或 [{role, content}]，返回最近 limit 轮。"""
    if not isinstance(history, (list, tuple)):
        return []
    turns: list[dict[str, str]] = []
    pending_question = ""
    for raw in history:
        if not isinstance(raw, dict):
            continue
        if raw.get("question") is not None:
            question = str(raw.get("question") or "").strip()
            answer = str(raw.get("answer") or "").strip()
            if question:
                turns.append({"question": question[:400], "answer": answer[:600]})
            continue
        role = str(raw.get("role") or "").strip().lower()
        content = str(raw.get("content") or raw.get("text") or "").strip()
        if role == "user":
            pending_question = content[:400]
        elif role in {"assistant", "ai"} and pending_question and content:
            turns.append({"question": pending_question, "answer": content[:600]})
            pending_question = ""
    return turns[-limit:]


def _extract_period(text: str) -> str:
    value = (text or "").strip()
    if not value:
        return ""
    for token in _RELATIVE_REPLACEMENTS:
        if token in value:
            return token
    match = _PERIOD_RE.search(value)
    if not match:
        return ""
    label = re.sub(r"\s+", " ", match.group(1)).strip()
    # 单独的年份作用有限，只保留 4 位年份也够触发期间继承
    return label


def _collect_entities(
    text: str, role: str, employee_id: str, limit: int = 3
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    try:
        mentions = graph_v5.mentioned_entities(
            text, role, limit=limit, employee_id=employee_id
        )
    except Exception:
        mentions = []
    for item in mentions:
        key = str(item.get("id") or item.get("name") or "")
        if key and key not in seen:
            seen.add(key)
            out.append(
                {
                    "id": str(item.get("id") or ""),
                    "name": str(item.get("name") or ""),
                    "type": str(item.get("type") or ""),
                    "label_cn": str(item.get("label_cn") or ""),
                }
            )
    for entity_id in _ENTITY_ID_RE.findall(text or ""):
        if any(item.get("id", "").upper() == entity_id.upper() for item in out):
            continue
        try:
            resolved = graph_v5.resolve_entity(entity_id, role, employee_id)
            best = resolved.get("found")
        except Exception:
            best = None
        if best:
            key = str(best.get("id") or entity_id)
            if key not in seen:
                seen.add(key)
                out.append(
                    {
                        "id": key,
                        "name": str(best.get("name") or entity_id),
                        "type": str(best.get("type") or ""),
                        "label_cn": str(best.get("label_cn") or ""),
                    }
                )
        else:
            if entity_id.upper() not in seen:
                seen.add(entity_id.upper())
                out.append(
                    {
                        "id": entity_id,
                        "name": entity_id,
                        "type": "",
                        "label_cn": "",
                    }
                )
        if len(out) >= limit:
            break
    return out[:limit]


def _replace_relative(question: str, today: dt.date) -> str:
    text = question
    for token, canonical in _RELATIVE_REPLACEMENTS.items():
        if token in text:
            text = text.replace(token, _RELATIVE_OUTPUT[canonical](today))
    return text


def build_context(
    question: str,
    history: Any,
    role: str,
    employee_id: str = "",
    today: dt.date | None = None,
) -> dict[str, Any]:
    """生成上下文：standalone 是补全指代/期间后的独立问题。"""
    today = today or dt.date.today()
    q = (question or "").strip()
    turns = normalize_history(history)
    base: dict[str, Any] = {
        "original": q,
        "standalone": q,
        "is_followup": False,
        "entities": [],
        "period": "",
        "prior_question": turns[-1]["question"] if turns else "",
        "prior_answer": turns[-1]["answer"] if turns else "",
        "turns": turns,
    }
    if not turns:
        return base

    recent = turns[-3:]
    prior_entities: list[dict[str, Any]] = []
    prior_period = ""
    for turn in reversed(recent):
        if not prior_period:
            prior_period = _extract_period(turn["question"])
        if len(prior_entities) < 3:
            for item in _collect_entities(turn["question"], role, employee_id, limit=3):
                if all(existing.get("id") != item.get("id") for existing in prior_entities):
                    prior_entities.append(item)
                if len(prior_entities) >= 3:
                    break

    current_entities = _collect_entities(q, role, employee_id, limit=3)
    current_period = _extract_period(q)
    entity_ids_current = {str(item.get("id") or "").upper() for item in current_entities}
    entity_names_current = {str(item.get("name") or "") for item in current_entities if item.get("name")}
    prior_has_other = bool(entity_ids_current)

    has_pronoun = any(token in q for token in _PRONOUNS)
    compact_q = q.rstrip("？?！!。 \t")
    # 只有明确指代、句尾“呢”追问或“那/换成/上个月…”开头才算承接上一轮；
    # 短但与上文无关的新问题（如“张北的故障根因是什么”）不强行串上下文。
    is_ellipsis = (
        compact_q in {"呢", "然后呢", "还有呢", "那呢", "详细呢", "继续"}
        or (compact_q.endswith("呢") and len(compact_q) <= 24)
        or (q.startswith(_FOLLOW_PREFIXES) and len(compact_q) <= 24)
    )
    is_followup = bool(has_pronoun or is_ellipsis)
    standalone = _replace_relative(q, today)

    primary_entity = prior_entities[0] if prior_entities else None
    if primary_entity and (has_pronoun or (is_followup and not current_entities)):
        entity_name = str(primary_entity.get("name") or primary_entity.get("id") or "")
        # 当前问题已经提到实体名时不再替换
        if entity_name and entity_name not in standalone:
            changed = False
            if has_pronoun:
                for token in _PRONOUNS:
                    if token in standalone:
                        standalone = standalone.replace(token, entity_name, 1)
                        changed = True
                        break
            if not changed and is_followup:
                standalone = f"{entity_name} {standalone}".strip()

    inherited_period = ""
    if not _extract_period(standalone) and prior_period and (is_followup or has_pronoun):
        if prior_period in _RELATIVE_REPLACEMENTS:
            inherited_period = _RELATIVE_OUTPUT[_RELATIVE_REPLACEMENTS[prior_period]](today)
        else:
            inherited_period = prior_period
        if inherited_period:
            standalone = f"{standalone} {inherited_period}".strip()

    standalone = re.sub(r"\s+", " ", standalone).strip()
    if is_followup:
        entities = current_entities or prior_entities
        period = current_period or inherited_period or prior_period
    else:
        entities = current_entities
        period = current_period
    if period in _RELATIVE_REPLACEMENTS:
        period = _RELATIVE_OUTPUT[_RELATIVE_REPLACEMENTS[period]](today)
    base.update(
        {
            "standalone": standalone or q,
            "is_followup": is_followup,
            "entities": entities,
            "period": period,
        }
    )
    return base


def format_prompt(context: dict[str, Any]) -> str:
    """给模型的对话上下文段落；历史不是本轮证据。"""
    turns = context.get("turns") or []
    if not turns:
        return ""
    lines = [
        "**对话上下文（前几轮，只用于理解指代和沿用条件；本轮事实必须重新查工具）：**",
    ]
    for turn in turns[-3:]:
        answer = (turn.get("answer") or "").strip().replace("\n", " ")
        if answer:
            lines.append(f"- 问：{turn.get('question')}\n  答：{answer[:220]}")
        else:
            lines.append(f"- 问：{turn.get('question')}")
    if context.get("is_followup"):
        entities = context.get("entities") or []
        if entities:
            lines.append(
                "上下文里的实体："
                + "；".join(
                    f"{item.get('name')}（{item.get('label_cn') or item.get('type') or '实体'}，编号 {item.get('id')}）"
                    for item in entities[:3]
                )
            )
        if context.get("period"):
            lines.append(f"上下文期间：{context['period']}")
        lines.append(
            f"当前问题按上下文补全为：{context.get('standalone')}；"
            "请按补全后的问题检索/调用工具，不要直接把历史回答里的旧数字当成本轮答案。"
        )
    else:
        lines.append("当前问题看起来是新问题：以当前问题为准，不要套用上一轮的实体、期间或数字。")
    return "\n".join(lines)
