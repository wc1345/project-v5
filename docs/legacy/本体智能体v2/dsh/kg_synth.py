# -*- coding: utf-8 -*-
"""kg_synth.py — P6：LLM 综合回答层（只表述，不取数）。

边界：
  · 输入必须包含工具返回的已核验证据；
  · 答案里的数字必须能在证据/事实摘要中找到；
  · 文档结论必须带 doc_id 或 §章节；
  · 不满足则返回 None，调用方退回确定性答案。
"""
from __future__ import annotations

import json
import os
import re
import time

from .kg_llm import _llm_chat, llm_config

NUM = re.compile(r"(?<![\w.\-])\d[\d,]*\.?\d*")
DOC = re.compile(r"DOC-[A-Z]+-\d+")
DATA_SEC = re.compile(r"【数据】(.*?)(?=【(?:结论|依据|口径|来源)】|$)", re.S)
UNIT = re.compile(r"([\d,]+(?:\.\d+)?)\s*(亿元|万元|元|%|人|条|份|个|笔|"
                  r"分钟|小时|天|点|K|GB|token)", re.I)
COUNT_UNITS = {"人", "条", "份", "个", "笔", "家", "名", "组", "次"}


DOC_SYNTH_WORDS = ("为什么", "原因", "怎么", "如何", "流程", "制度", "规定",
                   "规范", "SOP", "sop", "条款", "例外", "口径", "定义",
                   "区别", "依据", "复盘", "教训", "写了什么", "提到")


def enabled() -> bool:
    return (os.environ.get("KG_LLM_ENABLED", "0") == "1"
            and os.environ.get("KG_LLM_SYNTH", "1") != "0")


def should_synthesize(plan_name: str, question: str) -> bool:
    """只对解释/文档类答案做 LLM 表述；数值/关系/枚举直接交工具答案。

    这样既符合“LLM 只做语言工位”的定位，也避免数值题被综合层拖慢。
    """
    return plan_name == "text_docs" or any(w in (question or "") for w in DOC_SYNTH_WORDS)


def _trim(res: dict) -> dict:
    out = {}
    for k, v in (res or {}).items():
        if isinstance(v, list):
            out[k] = v[:20]
        elif isinstance(v, str) and len(v) > 600:
            out[k] = v[:600]
        else:
            out[k] = v
    return out


def build_evidence(plan: str, obs: list[dict], fallback: str) -> dict:
    items = []
    for o in obs:
        args = {k: v for k, v in (o.get("args") or {}).items() if k != "role"}
        items.append({
            "tool": o.get("tool"),
            "args": args,
            "note": (o.get("result") or {}).get("note", ""),
            "result": _trim(o.get("result") or {}),
        })
    return {"plan": plan, "formatted_summary": fallback,
            "facts_summary": fallback, "tool_results": items}


def _norm_numbers(text: str) -> set[str]:
    text = re.sub(r"§\s*\d+", "", text or "")
    return {m.group(0).replace(",", "") for m in NUM.finditer(text)}


def _unit_map(text: str) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for m in UNIT.finditer(text or ""):
        out.setdefault(m.group(1).replace(",", ""), set()).add(m.group(2).lower())
    return out


def validate_data_section(answer: str, evidence: dict) -> tuple[bool, str]:
    """P3.6：【数据】段规则校验。

    · 数据段里的每个数字都必须带单位；
    · 数字必须能在证据里找到；
    · 金额单位必须与证据一致；计数单位（条/份/个…）视为同一族。
    """
    m = DATA_SEC.search(answer or "")
    if not m:
        return True, "ok"          # 没有数据段时保持向后兼容
    block = re.sub(r"(?m)^\s*\d+\s*[.、)]\s*", "", m.group(1))
    nums = [n for n in _norm_numbers(block)
            if not (len(n) == 4 and n.isdigit() and 1900 <= int(n) <= 2100)]
    if not nums:
        return False, "【数据】段没有数字"
    corpus = json.dumps(evidence, ensure_ascii=False).replace(",", "")
    known_units = _unit_map(corpus)
    pairs = [(x.group(1).replace(",", ""), x.group(2).lower())
             for x in UNIT.finditer(block)]
    paired = {n for n, _ in pairs}
    missing = [n for n in nums if n not in paired]
    if missing:
        return False, f"【数据】段存在无单位数字：{missing[:3]}"
    for n, u in pairs:
        if n not in corpus:
            return False, f"【数据】段数字不在证据：{n}"
        known = known_units.get(n) or set()
        if not known:
            continue
        if u in known:
            continue
        if u in COUNT_UNITS and known & COUNT_UNITS:
            continue
        return False, f"【数据】段单位与证据不一致：{n}{u} vs {sorted(known)}"
    return True, "ok"


def validate(answer: str, evidence: dict) -> tuple[bool, str]:
    if not answer or len(answer) < 10:
        return False, "答案过短"
    if len(answer) > 2500:
        return False, "答案过长"
    corpus = json.dumps(evidence, ensure_ascii=False).replace(",", "")
    bad = [n for n in _norm_numbers(answer) if n not in corpus]
    if bad:
        return False, f"出现证据中没有的数字：{bad[:5]}"
    has_doc = "doc_id" in corpus or "DOC-" in corpus
    if has_doc and not (DOC.search(answer) or "§" in answer):
        return False, "文档结论缺少 doc_id/章节引用"
    return validate_data_section(answer, evidence)


def synthesize(question: str, role: str, plan: str, obs: list[dict],
               fallback: str) -> dict | None:
    if not enabled():
        return None
    evidence = build_evidence(plan, obs, fallback)
    system = (
        "你是企业知识助手。只能使用【已核验证据】中的事实与引用，禁止补充常识或猜测。"
        "规则：1) 优先使用 formatted_summary 中已经排版好的数字与单位（亿元/万元/元/条），"
        "不要输出未格式化的长数字、JSON、字段名或查询条件；"
        "2) 数字必须原样来自证据，禁止改写、四舍五入或估算；"
        "3) 涉及文档的结论必须保留 doc_id 与 §章节；"
        "4) 证据不足时直接说无法确定；"
        "5) 输出用【结论】【数据】【依据】【口径】分段，没有的段可省略；"
        "6) 面向业务用户，用中文自然表述，不要暴露内部工具名。"
    )
    user = json.dumps({
        "question": question, "role": role,
        "已核验证据": evidence,
    }, ensure_ascii=False)
    t0 = time.monotonic()
    timeout = float(os.environ.get("KG_LLM_SYNTH_TIMEOUT", "6"))
    raw = _llm_chat([{"role": "system", "content": system},
                     {"role": "user", "content": user}], timeout=timeout)
    ms = int((time.monotonic() - t0) * 1000)
    if not raw:
        return {"ok": False, "reason": "LLM 无返回", "ms": ms}
    answer = raw.strip()
    ok, reason = validate(answer, evidence)
    return {
        "ok": ok, "reason": reason, "ms": ms,
        "model": llm_config().get("model"),
        "answer": answer if ok else None,
    }
