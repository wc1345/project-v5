# -*- coding: utf-8 -*-
"""kg_router.py — 快 / 慢路径判定（确定性规则，不猜）

为什么需要：单类型计数、具名实体单跳这类问题，原有 graph_qa 又快又准；
只有"多类型串联 / 跨表比较"才值得交给智能体多步取数。
本模块只做分流，不取数、不生成答案。

判定顺序（自上而下，命中即返回）：
  1. 识别不到任何对象类型      → reject（拒答，不猜）
  2. 到期 / 过期类事实查询      → fast
  3. 比较词 + ≥2 个类型         → slow（跨表比较/差值/占比）
  4. ≥2 个类型 + 串联线索       → slow（具名实体或"参与/负责/对应"等动词）
  5. 其余                       → fast
"""
from __future__ import annotations

import re

from .kg_config import metric_for
from .kg_nlu import parse_question

# 跨表比较/差值/占比
COMPARE_WORDS = ("超过", "大于", "高于", "低于", "小于", "相比", "对比",
                 "差额", "差值", "占比", "比例", "分别")
# 需要串联多个类型的线索词（不含裸"的"：那会把"员工最多的部门"误判成慢路径）
CHAIN_WORDS = ("参与", "使用", "用了", "负责", "对应", "买的", "买了", "签的",
               "里的", "中的", "名下", "关联", "关系", "谁")
EXPIRY_WORDS = ("到期", "过期", "expiry", "expire")
RANK_WORDS = re.compile(r"最高|最大|最多|最贵|最烧|top|排名|前\s*\d+", re.I)


def _ordered_types(parsed: dict) -> list[str]:
    out: list[str] = []
    for e in (parsed.get("type_words") or []) + (parsed.get("named") or []):
        t = e.get("type")
        if t and t not in out:
            out.append(t)
    return out


def route_question(question: str, role: str, history: list[dict] | None = None) -> dict:
    """返回 {mode: fast|slow|reject, reason, types, named, parsed}。"""
    parsed = parse_question(question, role, history)
    types = _ordered_types(parsed)
    type_words = [e["type"] for e in (parsed.get("type_words") or [])]
    named = parsed.get("named") or []
    q = question
    base = {"parsed": parsed, "types": types,
            "named": [e.get("name") for e in named],
            "type_words": type_words}

    if not types:
        # "今年和去年 Q1 营收差额"这类问题没有类型词，但指标口径已在
        # METRICS 里声明过（营收/利润…），不算猜测，交给快路径。
        if metric_for(question):
            return {**base, "mode": "fast", "reason": "指标口径已声明，快路径可答"}
        return {**base, "mode": "reject", "reason": "未识别到图谱对象类型，不做猜测"}

    if any(w in q for w in EXPIRY_WORDS):
        return {**base, "mode": "fast", "reason": "到期类事实查询，快路径可答"}

    # 按客户分组的两路金额比较（"哪些客户合同总额高于订单总额"）：
    # 快路径有专门口径，不能交给全局"合同 vs 订单"比较
    if ("哪些" in q and "客户" in q and "合同" in q and "订单" in q
            and any(w in q for w in ("高于", "超过", "大于", "多于"))):
        return {**base, "mode": "fast", "reason": "按客户分组的双指标比较，快路径可答"}

    # 先限定范围再排名（部门→项目预算、模型→实验 GPU 成本）：快路径有专用口径。
    # "预算/成本"这类度量词会被误认成 budget / cost_record 类型，不能据此判慢。
    # 必须带度量词且不是"部门→团队→成员"这类链路问法，否则仍是慢路径。
    metric_hit = any(w in q for w in ("预算", "原值", "成本", "金额", "花费"))
    if named and RANK_WORDS.search(q) and "团队" not in q and "小组" not in q:
        SCOPED = {"department": {"project", "asset"}, "model": {"experiment"}}
        for e in named:
            if SCOPED.get(e.get("type"), set()) & set(type_words) and metric_hit:
                return {**base, "mode": "fast",
                        "reason": "具名实体范围内排名，快路径有专用口径"}

    if len(types) >= 2 and any(w in q for w in COMPARE_WORDS):
        return {**base, "mode": "slow", "reason": "跨对象比较/差值/占比，需多步聚合"}

    chain_hit = any(w in q for w in CHAIN_WORDS)
    # 具名实体 + 单类型词 = 单跳，快路径能答（"字节跳动的合同"）；
    # 两个以上类型词，或具名实体 + 串联动词且不问度量，才需要慢路径。
    # "执行中的合同金额"里的"中的"只是定语，带度量词时快路径有专用口径。
    if len(type_words) >= 2 and (named or chain_hit):
        return {**base, "mode": "slow", "reason": "多个对象类型需要串联取数"}
    if named and type_words and chain_hit and not metric_hit:
        return {**base, "mode": "slow", "reason": "具名实体需要沿关系串联取数"}
    if len(named) >= 2 and chain_hit:
        return {**base, "mode": "slow", "reason": "多个具名实体需要关系串联"}

    return {**base, "mode": "fast", "reason": "单类型/单跳问题，快路径可答"}
