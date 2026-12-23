# -*- coding: utf-8 -*-
"""kg_compose.py — 答案装配：只把工具返回的结构化数据排版，不补事实。

规则：
  · 数字只来自工具返回；
  · 文档/引用必须带来源；
  · 取不到就返回 None，由 agent 拒答。
"""
from __future__ import annotations

from .kg_config import rel_cn, type_cn
from .kg_spec import SEMANTIC

MEASURE_CN = {
    "total_amount": "金额", "amount": "金额", "profit": "利润", "cost": "成本",
    "cost_total": "成本", "cost_amount": "成本", "revenue_2026": "营收",
    "revenue_2025": "营收", "base_salary": "基本工资", "bonus": "奖金",
    "deduction": "扣款", "total": "合计", "estimated_value": "预计金额",
    "planned_amount": "计划金额", "actual_amount": "实际金额",
    "story_point": "故事点", "gpu_hours": "GPU 时长", "size_k": "数据量",
    "duration_min": "耗时", "quantity": "数量", "tax_amount": "税额",
    "amount_paid": "已收金额", "score": "评分", "probability_pct": "概率",
    "perf_score": "性能分", "value": "指标值",
}


def _fmt_money(v: float) -> str:
    a = abs(v)
    if a >= 1e8:
        return f"{v / 1e8:.2f} 亿元"
    if a >= 1e4:
        return f"{v / 1e4:.2f} 万元"
    return f"{v:,.2f} 元"


def fmt_value(v, unit: str | None) -> str:
    try:
        num = float(v)
    except (TypeError, ValueError):
        return str(v)
    if unit == "元":
        return _fmt_money(num)
    if unit:
        return f"{num:,.2f}{unit}"
    return f"{num:,.2f}"


def _unit_of(spec: dict, sem: dict) -> str | None:
    measure = spec.get("measure")
    if not measure:
        return None
    return ((sem.get("measures") or {}).get(measure) or {}).get("unit")


def compose_spec(spec: dict, res: dict) -> tuple[str, dict] | None:
    """spec 查询 → (答案文本, 可视化载荷)。"""
    rows = (res or {}).get("rows") or []
    if not rows:
        return None
    sem = SEMANTIC.get(spec.get("object_type")) or {}
    label = sem.get("label") or spec.get("object_type")
    unit = _unit_of(spec, sem)
    agg = (spec.get("agg") or "count").lower()

    # objects 模式：对象列表，可能按数值字段排序
    if (spec.get("mode") or "aggregate") == "objects":
        lines = [f"{label}（按 {((spec.get('sort') or {}).get('field')) or '对象'} 排序）："]
        for r in rows[:20]:
            name = r.get("name") or r.get("object_id") or r.get("id")
            val = r.get("value")
            extra = f" — {fmt_value(val, unit)}" if val is not None else ""
            lines.append(f"  · {name}{extra}")
        viz = {"type": "table", "rows": rows[:50]}
        return "\n".join(lines), viz

    grp = spec.get("group_by")
    if grp:
        grp_cn = (sem.get("dimensions") or {}).get(grp) or grp
        lines = [f"{label}按「{grp_cn}」分组（共 {len(rows)} 组）："]
        for r in rows[:30]:
            g = r.get("grp_name") or r.get("grp") or "（空）"
            if agg == "count":
                lines.append(f"  · {g}：{int(r.get('value') or 0)} 条")
            else:
                lines.append(f"  · {g}：{fmt_value(r.get('value'), unit)}")
        viz = {"type": "table", "rows": rows[:50]}
        return "\n".join(lines), viz

    v = rows[0].get("value")
    if agg == "count":
        text = f"{label}共 {int(v)} 条"
    else:
        word = {"sum": "合计", "avg": "平均", "max": "最大", "min": "最小"}.get(agg, agg)
        measure_cn = MEASURE_CN.get(spec.get("measure") or "", "")
        text = f"{label}{measure_cn}{word}：{fmt_value(v, unit)}"
    viz = {"type": "table", "rows": rows}
    return text, viz


def compose_walk(start_name: str, target_type: str, res: dict) -> tuple[str, dict] | None:
    paths = (res or {}).get("paths") or []
    if not paths:
        return None
    lines = [f"从「{start_name}」出发，沿关系找到 {res.get('count', len(paths))} 个"
             f"「{type_cn(target_type)}」（最多 3 跳，以下为前 {min(len(paths), 15)} 个）："]
    for p in paths[:15]:
        lines.append(f"  · {p.get('name') or p.get('id')}（{p.get('id')}）")
    viz = {"type": "list", "items": paths[:50]}
    return "\n".join(lines), viz


def compose_evidence(start_name: str, target_type: str | None,
                     res: dict) -> tuple[str, dict] | None:
    """walk 空结果的降级：列直接关联证据，不假装找到了目标类型。"""
    nodes = (res or {}).get("nodes") or []
    edges = (res or {}).get("edges") or []
    if not edges:
        return None
    label = type_cn(target_type) if target_type else "目标对象"
    names = {n.get("object_id"): n.get("name") for n in nodes}
    lines = [f"从「{start_name}」出发没有找到「{label}」，"
             f"直接关联证据：{len(nodes)} 个对象、{len(edges)} 条边。"]
    for e in edges[:10]:
        f = names.get(e.get("from_id")) or e.get("from_id")
        t = names.get(e.get("to_id")) or e.get("to_id")
        lines.append(f"  · {f} —{rel_cn(e.get('relation_type'))}→ {t}")
    return "\n".join(lines), {"type": "graph", "nodes": nodes[:30],
                              "edges": edges[:30]}


def compose_enum(object_type: str, dimension: str | None, res: dict) -> tuple[str, dict] | None:
    values = (res or {}).get("values") or []
    if not values:
        return None
    label = (SEMANTIC.get(object_type) or {}).get("label") or type_cn(object_type)
    if dimension:
        dim_cn = ((SEMANTIC.get(object_type) or {}).get("dimensions") or {}).get(dimension) or dimension
        lines = [f"{label}按「{dim_cn}」共 {len(values)} 组："]
        for v in values[:50]:
            lines.append(f"  · {v.get('label') or v.get('value')}：{v.get('count', 1)} 条")
    else:
        # 用工具返回的过滤后总数，不能拿列表长度当总数（LIMIT 会截断）
        total = (res or {}).get("count")
        head = f"{label}共 {total if isinstance(total, int) else len(values)} 个"
        if isinstance(total, int) and total > len(values):
            head += f"（列出前 {len(values)} 个）"
        lines = [head + "："]
        for v in values[:50]:
            lines.append(f"  · {v.get('label') or v.get('value')}")
    viz = {"type": "list", "items": values[:100]}
    return "\n".join(lines), viz


def compose_text(res: dict) -> tuple[str, dict] | None:
    items = (res or {}).get("items") or []
    if not items:
        return None
    lines = [f"关键词命中 {len(items)} 条："]
    for i in items[:10]:
        lines.append(f"  · [{i.get('type_cn')}] {i.get('name')}（{i.get('object_id')}）")
    viz = {"type": "list", "items": items[:20]}
    return "\n".join(lines), viz


# ID 直查时优先展示的业务字段（不同对象类型共用一个顺序，取到的才显示）
_LOOKUP_FIELDS = (("title", "标题"), ("status", "状态"), ("cont_type", "合同类型"),
                  ("total_amount", "金额"), ("sign_date", "签约日"),
                  ("effective_date", "生效日"), ("expiry_date", "到期日"),
                  ("cust_code", "客户编码"), ("owner_emp", "负责人编码"),
                  ("currency", "币种"), ("payment_terms", "付款方式"))


def compose_lookup(object_id: str, res: dict) -> tuple[str, dict]:
    """按 ID 查对象（HT-0001）：把证据节点里的字段排版成一张卡片。

    找不到时如实说没有这个编码，不拿别的对象顶上。
    """
    nodes = (res or {}).get("nodes") or []
    if not nodes:
        return (f"图谱里没有找到 ID 为「{object_id}」的对象，请确认编码是否正确。",
                {"type": "list", "items": []})
    n = nodes[0]
    props = n.get("properties") or {}
    label = type_cn(n.get("object_type")) or "对象"
    lines = [f"【{label}】{n.get('name') or object_id}（{n.get('object_id')}）"]
    shown = 0
    for key, cn in _LOOKUP_FIELDS:
        v = props.get(key)
        if v in (None, "", []):
            continue
        if key == "total_amount":
            v = fmt_value(v, "元")
        lines.append(f"  · {cn}：{v}")
        shown += 1
        if shown >= 8:
            break
    return "\n".join(lines), {
        "type": "list",
        "items": [{"name": n.get("name"), "id": n.get("object_id"),
                   "type": n.get("object_type")}],
    }


def compose_docs(search_res: dict, cite_res: dict | None = None,
                 prefer_section: str | None = None) -> tuple[str, dict] | None:
    """文档检索结果 + 引用卡片 → 带依据的答案。

    prefer_section 是问题明确点名的章节（事实/教训/原因…），
    必须排在依据首位，不能被同文档的其他章节抢走结论。
    """
    items = (search_res or {}).get("items") or []
    if not items:
        return None
    cites = (cite_res or {}).get("citations") or []
    rows = cites or items
    prefer = ("原因", "例外", "教训", "时间线", "流程")
    rows = sorted(rows, key=lambda c: (
        0 if (prefer_section and c.get("section") == prefer_section) else 1,
        0 if (c.get("section") in prefer) else 1))
    first = rows[0]
    concl = (first.get("snippet") or "")[:100].replace("\n", " ")
    lines = [f"根据文档：{concl}…", f"共命中 {len(items)} 块，引用 {len(rows)} 条："]
    for c in rows[:10]:
        title = c.get("title") or c.get("doc_id") or ""
        section = c.get("section") or "正文"
        doc_id = c.get("doc_id") or ""
        snippet = (c.get("snippet") or "")[:160].replace("\n", " ")
        lines.append(f"  【依据】《{title}》§{section}（{doc_id}）：「{snippet}」")
    viz = {"type": "list", "items": rows[:10]}
    return "\n".join(lines), viz
