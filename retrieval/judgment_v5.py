# -*- coding: utf-8 -*-
"""第三步判断类工具的 V5 实现：profile / compare / assess / verify。

边界：
- 只读；所有数据来自 graph_v5（图谱一跳）/ tables_v5（角色表白名单 + 销售行级 + 字段脱敏）/ metrics_v5（指标角色门禁）。
- 角色权限在检索层执行；工具层只负责组织结果，不替模型下判断。
"""
from __future__ import annotations

import re
from typing import Any

from . import graph_v5, metrics_v5, semantic_v5, tables_v5

ENTITY_LIMIT = 6
_NAME_SPLIT = re.compile(r"[,，、;；\n]+")
_NUM_RE = re.compile(
    r"(?<![A-Za-z0-9_.])(-?\d+(?:\.\d+)?)\s*"
    r"(亿|万|%|元|人|份|条|个|次|卡|台|天|小时|分钟|年|月)?"
)
_UNIT_HINT = ("亿", "万", "%", "元", "人", "份", "条", "个", "次", "卡", "台", "天", "小时", "分钟")


# ---------- profile ----------
def profile(
    name: str,
    role: str,
    what: str = "",
    limit: int = 160,
    employee_id: str = "",
) -> dict[str, Any]:
    result = graph_v5.entity_profile(
        name,
        role,
        what=what or "",
        limit=limit,
        include_graph=True,
        employee_id=employee_id,
    )
    result["tool"] = "profile"
    return result


# ---------- compare ----------
def _split_names(names: Any) -> list[str]:
    if isinstance(names, (list, tuple)):
        items = [str(item).strip() for item in names]
    else:
        items = [part.strip() for part in _NAME_SPLIT.split(str(names or ""))]
    out: list[str] = []
    for item in items:
        if item and item not in out:
            out.append(item)
    return out


def compare(
    names: Any,
    role: str,
    dimension: str = "",
    limit_per: int = 40,
    employee_id: str = "",
) -> dict[str, Any]:
    who = _split_names(names)
    if not who:
        return {
            "tool": "compare",
            "role": role,
            "dimension": dimension or "",
            "n": 0,
            "cols": [],
            "table": None,
            "note": "没给要比的实体；用逗号隔开几个名字或编号。",
            "error": "invalid_request",
        }
    if len(who) > ENTITY_LIMIT:
        who = who[:ENTITY_LIMIT]
    cols: list[dict[str, Any]] = []
    table_rows: list[list[Any]] = []
    active_errors: list[str] = []
    for name in who:
        prof = graph_v5.entity_profile(
            name,
            role,
            what=dimension or "",
            limit=limit_per,
            include_graph=False,
            employee_id=employee_id,
            strict_what=bool((dimension or "").strip()),
        )
        entity = prof.get("entity")
        label = ""
        if entity:
            label = f"{entity.get('label_cn') or entity.get('type')}·{entity.get('name')}"
        col: dict[str, Any] = {
            "name": name,
            "entity": entity,
            "n": prof.get("n", 0),
            "groups": prof.get("groups") or [],
            "facts": prof.get("facts") or [],
            "note": prof.get("note") or "",
        }
        if prof.get("error"):
            col["error"] = prof.get("error")
            if prof.get("candidates"):
                col["candidates"] = prof.get("candidates")
            active_errors.append(str(prof.get("error")))
        cols.append(col)
        for group in col["groups"]:
            for item in group.get("items") or []:
                table_rows.append([
                    label or name,
                    group.get("rel"),
                    item.get("object"),
                    item.get("source"),
                ])
    table = None
    if table_rows:
        table = {
            "title": f"{dimension or '档案'} · 横向对照（{len(who)} 个实体）",
            "columns": ["实体", "关系/字段", "值", "出处"],
            "rows": table_rows[:60],
        }
    missing = [col["name"] for col in cols if col.get("error")]
    empty = [col["name"] for col in cols if not col.get("error") and not col.get("n")]
    note = f"横向对照 {len(cols)} 个实体，维度「{dimension or '全部'}」。"
    if missing:
        note += f" 无法取的实体：{'、'.join(missing)}（详见各列 error/note）。"
    if empty:
        note += f" 这些实体在该维度没有事实：{'、'.join(empty)}。"
    out: dict[str, Any] = {
        "tool": "compare",
        "role": role,
        "dimension": dimension or "",
        "n": len(cols),
        "cols": cols,
        "table": table,
        "rows": table_rows[:60],
        "source": "Kuzu v5",
        "note": note,
    }
    if active_errors and len(active_errors) == len(cols) and len(set(active_errors)) == 1:
        out["error"] = active_errors[0]
    return out


# ---------- resolve_entity ----------
def _term_candidates(query: str) -> list[dict[str, Any]]:
    """把查询词对照已接入指标/口径术语，返回可能的标准口径。"""
    q = (query or "").strip()
    if not q:
        return []
    low = q.lower()
    keys: list[str] = []
    resolved = metrics_v5.resolve_metric(q)
    if resolved:
        keys.append(resolved)
    for alias, key in getattr(metrics_v5, "_METRIC_ALIASES", {}).items():
        low_alias = str(alias).lower()
        if low == low_alias or (len(low) >= 2 and (low in low_alias or low_alias in low)):
            keys.append(key)
    for key, info in metrics_v5.METRICS.items():
        title = str(info.get("title") or "")
        if low == key.lower() or low == title.lower() or (len(low) >= 2 and low in title.lower()):
            keys.append(key)
    terms: list[dict[str, Any]] = []
    seen: set[str] = set()
    for key in keys:
        if key in seen or key not in metrics_v5.METRICS:
            continue
        seen.add(key)
        info = metrics_v5.METRICS[key]
        terms.append(
            {
                "term": q,
                "kind": "metric",
                "key": key,
                "title": info.get("title"),
                "source": info.get("source"),
                "unit": info.get("unit"),
                "roles": sorted(info.get("roles") or []),
                "note": f"已接入指标口径，可用 ask 或 semantic_query 查询（{info.get('title')}）。",
            }
        )
    # 通用语义指标（semantic_query）也纳入术语口径
    sem_key = semantic_v5.resolve_metric_name(q)
    if not sem_key:
        for item in semantic_v5.metric_catalog():
            if low == item["key"].lower() or low == item["title"].lower():
                sem_key = item["key"]
                break
            if len(low) >= 2 and any(
                low == str(alias).lower() or (len(low) >= 3 and low in str(alias).lower())
                for alias in item.get("aliases") or []
            ):
                sem_key = item["key"]
                break
    if sem_key and sem_key not in seen:
        for item in semantic_v5.metric_catalog():
            if item["key"] != sem_key:
                continue
            seen.add(sem_key)
            terms.append(
                {
                    "term": q,
                    "kind": "semantic_metric",
                    "key": item["key"],
                    "title": item["title"],
                    "source": item["source"],
                    "unit": item["unit"],
                    "dimensions": item.get("dimensions") or [],
                    "note": (
                        f"语义指标（{item['title']}），可用 semantic_query 按指标+维度+期间+过滤查询；"
                        f"可用维度：{'、'.join(item.get('dimensions') or []) or '无'}。"
                    ),
                }
            )
            break
    return terms


def resolve_entity(
    name: str,
    role: str,
    kind: str = "",
    context: str = "",
    limit: int = 8,
    employee_id: str = "",
) -> dict[str, Any]:
    """把模糊称呼解析成标准实体/候选/术语口径，供 clarify 与前端点选。"""
    q = (name or "").strip()
    base: dict[str, Any] = {
        "tool": "resolve_entity",
        "role": role,
        "query": q,
        "kind": kind or "",
        "context": context or "",
        "status": "not_found",
        "entity": None,
        "candidates": [],
        "terms": [],
        "note": "",
    }
    if not q:
        base.update({"error": "invalid_request", "note": "实体名不能为空。"})
        return base
    try:
        resolved = graph_v5.resolve_entity(q, role, employee_id)
    except Exception as exc:
        base.update({"error": "query_error", "note": f"实体解析失败：{exc}"})
        return base
    terms = _term_candidates(q)
    base["terms"] = terms

    raw_candidates = list(resolved.get("candidates") or [])
    kind_filter = (kind or "").strip().lower()
    if kind_filter:
        raw_candidates = [
            item
            for item in raw_candidates
            if kind_filter
            in {
                str(item.get("type") or "").lower(),
                str(item.get("label_cn") or "").lower(),
                str(item.get("label") or "").lower(),
            }
        ]
    # context 里出现类别中文名时优先排前，但仍保留全部候选
    if context:
        raw_candidates.sort(
            key=lambda item: (
                0 if str(item.get("label_cn") or "") and str(item.get("label_cn")) in context else 1,
                str(item.get("id") or ""),
            )
        )
    capped = raw_candidates[: max(1, min(int(limit or 8), 12))]
    candidates = [
        {
            "id": str(item.get("id") or ""),
            "name": str(item.get("name") or ""),
            "label": str(item.get("type") or ""),
            "type": str(item.get("type") or ""),
            "label_cn": str(item.get("label_cn") or ""),
            "description": f"{item.get('label_cn') or item.get('type') or '实体'} · {item.get('id') or ''}".strip(" ·"),
        }
        for item in capped
    ]
    base["candidates"] = candidates

    if not candidates:
        if resolved.get("denied"):
            base.update(
                {
                    "status": "denied",
                    "error": "not_visible",
                    "note": "有匹配实体，但不在当前角色的可见范围；不要猜它的属性。",
                }
            )
        elif terms:
            base.update(
                {
                    "status": "term",
                    "note": (
                        f"“{q}”没有对应具体实体，但命中 {len(terms)} 个术语/指标口径；"
                        "可用 ask 或 semantic_query 查询，不必当实体查。"
                    ),
                }
            )
        else:
            base.update(
                {
                    "error": "not_found",
                    "note": resolved.get("error") or f"实体账本里没有 {q}。",
                }
            )
        return base

    how = str(resolved.get("how") or "")
    if len(candidates) == 1:
        best = candidates[0]
        base.update(
            {
                "status": "resolved",
                "entity": {
                    "id": best["id"],
                    "name": best["name"],
                    "label": best["label"],
                    "type": best["type"],
                    "label_cn": best["label_cn"],
                    "how": how or "exact",
                },
                "note": (
                    f"解析为 {best['name']}（{best['label_cn']}，编号 {best['id']}，"
                    f"{how or 'exact'}）。"
                    + ("名字是模糊匹配，使用时请核对。" if how == "fuzzy" else "")
                ),
            }
        )
        return base

    base.update(
        {
            "status": "ambiguous",
            "error": "ambiguous",
            "note": (
                f"“{q}”匹配到 {len(candidates)} 个候选（可能同名或跨类别）；"
                "不要硬猜，先向用户确认或在 clarify 块里让用户点选。"
            ),
        }
    )
    return base


# ---------- assess ----------
def _agg(
    role: str,
    table: str,
    column: str,
    op: str,
    where: dict[str, Any] | None = None,
    group_by: list[str] | None = None,
    limit: int = 20,
    employee_id: str = "",
) -> dict[str, Any]:
    return tables_v5.aggregate(
        role,
        table,
        column,
        op,
        where=where,
        group_by=group_by,
        limit=limit,
        employee_id=employee_id,
    )


def _ok(res: dict[str, Any]) -> bool:
    return not res.get("error")


def _group_map(res: dict[str, Any], group_cols: list[str], value_col: str = "值") -> dict[str, Any]:
    if not _ok(res):
        return {}
    out: dict[str, Any] = {}
    for row in res.get("rows") or []:
        key = " / ".join(str(row.get(col)) for col in group_cols)
        val = row.get(value_col)
        if isinstance(val, float) and val == val and abs(val) >= 1000:
            val = round(val, 1)
        out[key] = val
    return out


def _num_round(value: Any) -> Any:
    if isinstance(value, float):
        if abs(value) >= 1000:
            return round(value, 1)
        return round(value, 2)
    return value


def _dim_error(dim: dict[str, Any], reason: str, error: str = "denied") -> dict[str, Any]:
    return {"status": error, "note": reason}


def _contract_dim(role: str, where: dict[str, Any], employee_id: str) -> dict[str, Any]:
    cnt = _agg(role, "contract", "*", "count", where=where, employee_id=employee_id)
    if not _ok(cnt):
        return _dim_error(cnt, str(cnt.get("note") or "无权限"), str(cnt.get("error") or "denied"))
    dim: dict[str, Any] = {"份数": (cnt.get("rows") or [{}])[0].get("值", 0)}
    amt = _agg(role, "contract", "total_amount", "sum", where=where, employee_id=employee_id)
    if _ok(amt):
        dim["合同金额(万元)"] = _num_round(float((amt.get("rows") or [{}])[0].get("值") or 0) / 10000)
    else:
        dim["合同金额"] = "当前角色不可见（字段已脱敏或无权限）"
    st = _agg(role, "contract", "*", "count", where=where, group_by=["status"], employee_id=employee_id, limit=20)
    if _ok(st):
        dim["状态分布"] = _group_map(st, ["status"])
    tp = _agg(role, "contract", "*", "count", where=where, group_by=["type"], employee_id=employee_id, limit=20)
    if _ok(tp):
        dim["类型分布"] = _group_map(tp, ["type"])
    return dim


def _order_dim(role: str, where: dict[str, Any], employee_id: str) -> dict[str, Any]:
    cnt = _agg(role, "order", "*", "count", where=where, employee_id=employee_id)
    if not _ok(cnt):
        return _dim_error(cnt, str(cnt.get("note") or "无权限"), str(cnt.get("error") or "denied"))
    dim: dict[str, Any] = {"笔数": (cnt.get("rows") or [{}])[0].get("值", 0)}
    amt = _agg(role, "order", "amount", "sum", where=where, employee_id=employee_id)
    if _ok(amt):
        dim["订单金额(万元)"] = _num_round(float((amt.get("rows") or [{}])[0].get("值") or 0) / 10000)
    st = _agg(role, "order", "*", "count", where=where, group_by=["status"], employee_id=employee_id, limit=20)
    if _ok(st):
        dim["状态分布"] = _group_map(st, ["status"])
    return dim


def _receipt_dim(role: str, where: dict[str, Any], employee_id: str) -> dict[str, Any]:
    cnt = _agg(role, "receipt", "*", "count", where=where, employee_id=employee_id)
    if not _ok(cnt):
        return _dim_error(cnt, str(cnt.get("note") or "无权限"), str(cnt.get("error") or "denied"))
    dim: dict[str, Any] = {"笔数": (cnt.get("rows") or [{}])[0].get("值", 0)}
    amt = _agg(role, "receipt", "amount", "sum", where=where, employee_id=employee_id)
    if _ok(amt):
        dim["金额(万元)"] = _num_round(float((amt.get("rows") or [{}])[0].get("值") or 0) / 10000)
    ov_where = {**where, "status": "逾期"}
    ov = _agg(role, "receipt", "amount", "sum", where=ov_where, employee_id=employee_id)
    if _ok(ov):
        ov_cnt = _agg(role, "receipt", "*", "count", where=ov_where, employee_id=employee_id)
        dim["逾期笔数"] = (ov_cnt.get("rows") or [{}])[0].get("值", 0) if _ok(ov_cnt) else None
        dim["逾期金额(万元)"] = _num_round(float((ov.get("rows") or [{}])[0].get("值") or 0) / 10000)
    return dim


def _project_dim(role: str, where: dict[str, Any], employee_id: str) -> dict[str, Any]:
    cnt = _agg(role, "project", "*", "count", where=where, employee_id=employee_id)
    if not _ok(cnt):
        return _dim_error(cnt, str(cnt.get("note") or "无权限"), str(cnt.get("error") or "denied"))
    dim: dict[str, Any] = {"项目数": (cnt.get("rows") or [{}])[0].get("值", 0)}
    st = _agg(role, "project", "*", "count", where=where, group_by=["status"], employee_id=employee_id, limit=20)
    if _ok(st):
        dim["状态分布"] = _group_map(st, ["status"])
    budget = _agg(role, "project", "budget", "sum", where=where, employee_id=employee_id)
    if _ok(budget):
        dim["预算合计(万元)"] = _num_round(float((budget.get("rows") or [{}])[0].get("值") or 0) / 10000)
    return dim


def _assess_dims(
    etype: str,
    eid: str,
    ename: str,
    role: str,
    employee_id: str,
    prof: dict[str, Any],
) -> dict[str, dict[str, Any]]:
    dims: dict[str, dict[str, Any]] = {}
    groups = prof.get("groups") or []
    dims["档案"] = {
        "一跳事实数": prof.get("n", 0),
        "关系种类数": len(groups),
        "主要关系": {g["rel"]: g["n"] for g in groups[:8]},
    }

    if etype == "employee":
        dims["签单"] = _contract_dim(role, {"owner": ename}, employee_id)
        dims["负责项目"] = _project_dim(role, {"pm_name": ename}, employee_id)
        fu = _agg(role, "customer_followup", "*", "count", where={"owner": ename}, employee_id=employee_id)
        dims["客户跟进"] = (
            {"条数": (fu.get("rows") or [{}])[0].get("值", 0)}
            if _ok(fu)
            else _dim_error(fu, str(fu.get("note") or "无权限"), str(fu.get("error") or "denied"))
        )
        tr = _agg(role, "training_record", "*", "count", where={"employee_id": eid}, employee_id=employee_id)
        if _ok(tr):
            hours = _agg(role, "training_record", "hours", "sum", where={"employee_id": eid}, employee_id=employee_id)
            dims["培训"] = {
                "人次": (tr.get("rows") or [{}])[0].get("值", 0),
                **({"学时": _num_round((hours.get("rows") or [{}])[0].get("值", 0))} if _ok(hours) else {}),
            }
    elif etype == "customer":
        dims["合同"] = _contract_dim(role, {"customer_name": ename}, employee_id)
        dims["订单"] = _order_dim(role, {"customer_name": ename}, employee_id)
        dims["回款"] = _receipt_dim(role, {"customer_name": ename}, employee_id)
        dims["项目"] = _project_dim(role, {"customer_name": ename}, employee_id)
        rev = _agg(role, "revenue_detail", "amount", "sum", where={"customer_name": ename}, employee_id=employee_id)
        if _ok(rev):
            dims["营收"] = {
                "累计确认收入(万元)": _num_round(float((rev.get("rows") or [{}])[0].get("值") or 0) / 10000)
            }
        fu = _agg(role, "customer_followup", "*", "count", where={"target_name": ename}, employee_id=employee_id)
        if _ok(fu):
            dims["客户跟进"] = {"条数": (fu.get("rows") or [{}])[0].get("值", 0)}
    elif etype == "contract":
        dims["订单"] = _order_dim(role, {"contract_id": eid}, employee_id)
    elif etype == "project":
        ms = _agg(role, "milestone", "*", "count", where={"project_id": eid}, employee_id=employee_id)
        if _ok(ms):
            delay = _agg(role, "milestone", "delay_days", "sum", where={"project_id": eid}, employee_id=employee_id)
            dist = _agg(role, "milestone", "*", "count", where={"project_id": eid}, group_by=["status"], employee_id=employee_id)
            dims["里程碑"] = {
                "数量": (ms.get("rows") or [{}])[0].get("值", 0),
                "延期天数合计": _num_round((delay.get("rows") or [{}])[0].get("值", 0)) if _ok(delay) else None,
                **({"状态分布": _group_map(dist, ["status"])} if _ok(dist) else {}),
            }
        task = _agg(role, "task", "*", "count", where={"project_id": eid}, employee_id=employee_id)
        if _ok(task):
            dist = _agg(role, "task", "*", "count", where={"project_id": eid}, group_by=["status"], employee_id=employee_id)
            dims["任务"] = {
                "数量": (task.get("rows") or [{}])[0].get("值", 0),
                **({"状态分布": _group_map(dist, ["status"])} if _ok(dist) else {}),
            }
        bug = _agg(role, "bug", "*", "count", where={"project_id": eid}, employee_id=employee_id)
        if _ok(bug):
            sev = _agg(role, "bug", "*", "count", where={"project_id": eid}, group_by=["severity"], employee_id=employee_id)
            st = _agg(role, "bug", "*", "count", where={"project_id": eid}, group_by=["status"], employee_id=employee_id)
            dims["缺陷"] = {
                "数量": (bug.get("rows") or [{}])[0].get("值", 0),
                **({"严重程度分布": _group_map(sev, ["severity"])} if _ok(sev) else {}),
                **({"状态分布": _group_map(st, ["status"])} if _ok(st) else {}),
            }
        acc = _agg(role, "acceptance", "*", "count", where={"project_id": eid}, employee_id=employee_id)
        if _ok(acc):
            dist = _agg(role, "acceptance", "*", "count", where={"project_id": eid}, group_by=["result"], employee_id=employee_id)
            dims["验收"] = {
                "验收单数": (acc.get("rows") or [{}])[0].get("值", 0),
                **({"结论分布": _group_map(dist, ["result"])} if _ok(dist) else {}),
            }
        co = _agg(role, "change_order", "*", "count", where={"project_id": eid}, employee_id=employee_id)
        if _ok(co):
            fee = _agg(role, "change_order", "fee_delta", "sum", where={"project_id": eid}, employee_id=employee_id)
            dims["变更"] = {
                "变更单数": (co.get("rows") or [{}])[0].get("值", 0),
                **({"变更金额合计": _num_round((fee.get("rows") or [{}])[0].get("值", 0))} if _ok(fee) else {}),
            }
    elif etype == "gpu_cluster":
        hf = _agg(role, "hardware_failure", "*", "count", where={"cluster_id": eid}, employee_id=employee_id)
        if _ok(hf):
            cards = _agg(role, "hardware_failure", "affected_cards", "sum", where={"cluster_id": eid}, employee_id=employee_id)
            down = _agg(role, "hardware_failure", "downtime_hours", "sum", where={"cluster_id": eid}, employee_id=employee_id)
            dist = _agg(role, "hardware_failure", "*", "count", where={"cluster_id": eid}, group_by=["type"], employee_id=employee_id)
            dims["硬件故障"] = {
                "起数": (hf.get("rows") or [{}])[0].get("值", 0),
                "受影响卡数": (cards.get("rows") or [{}])[0].get("值", 0) if _ok(cards) else None,
                "停机小时": _num_round((down.get("rows") or [{}])[0].get("值", 0)) if _ok(down) else None,
                **({"类型分布": _group_map(dist, ["type"])} if _ok(dist) else {}),
            }
        rev = _agg(role, "gpu_revenue_month", "revenue", "sum", where={"cluster_id": eid}, employee_id=employee_id)
        if _ok(rev):
            dims["GPU 月收入"] = {
                "累计收入(万元)": _num_round(float((rev.get("rows") or [{}])[0].get("值") or 0) / 10000)
            }
        go = _agg(role, "gpu_order", "*", "count", where={"cluster_id": eid}, employee_id=employee_id)
        if _ok(go):
            cards = _agg(role, "gpu_order", "cards", "sum", where={"cluster_id": eid}, employee_id=employee_id)
            dims["GPU 订单"] = {
                "订单数": (go.get("rows") or [{}])[0].get("值", 0),
                **({"卡数": _num_round((cards.get("rows") or [{}])[0].get("值", 0))} if _ok(cards) else {}),
            }
    elif etype == "api_tenant":
        usage = _agg(role, "api_usage_daily", "requests", "sum", where={"tenant_id": eid}, employee_id=employee_id)
        if _ok(usage):
            tok_in = _agg(role, "api_usage_daily", "tokens_in", "sum", where={"tenant_id": eid}, employee_id=employee_id)
            tok_out = _agg(role, "api_usage_daily", "tokens_out", "sum", where={"tenant_id": eid}, employee_id=employee_id)
            err = _agg(role, "api_usage_daily", "error_count", "sum", where={"tenant_id": eid}, employee_id=employee_id)
            dims["API 用量"] = {
                "请求数": _num_round((usage.get("rows") or [{}])[0].get("值", 0)),
                "Token 数": _num_round(
                    float((tok_in.get("rows") or [{}])[0].get("值") or 0)
                    + float((tok_out.get("rows") or [{}])[0].get("值") or 0)
                ) if _ok(tok_in) and _ok(tok_out) else None,
                "错误数": _num_round((err.get("rows") or [{}])[0].get("值", 0)) if _ok(err) else None,
            }
        inc = _agg(role, "api_incident", "*", "count", where={"tenant_id": eid}, employee_id=employee_id)
        if _ok(inc):
            dist = _agg(role, "api_incident", "*", "count", where={"tenant_id": eid}, group_by=["type"], employee_id=employee_id)
            dims["API 事件"] = {
                "起数": (inc.get("rows") or [{}])[0].get("值", 0),
                **({"类型分布": _group_map(dist, ["type"])} if _ok(dist) else {}),
            }
    return dims


def _assess_table(name: str, dims: dict[str, dict[str, Any]]) -> dict[str, Any]:
    rows: list[list[Any]] = []
    for dim_name, values in dims.items():
        if values.get("status"):
            continue
        for key, value in values.items():
            if isinstance(value, dict):
                text = "；".join(f"{k}:{v}" for k, v in value.items())
            elif isinstance(value, list):
                text = "、".join(str(v) for v in value)
            else:
                text = value
            rows.append([dim_name, key, text, "PG v5 / 图谱"])
    return {
        "title": f"{name} · 可计算维度",
        "columns": ["维度", "指标", "值", "来源"],
        "rows": rows[:40],
    }


def assess(name: str, role: str, employee_id: str = "") -> dict[str, Any]:
    prof = graph_v5.entity_profile(
        name,
        role,
        limit=160,
        include_graph=False,
        employee_id=employee_id,
    )
    if prof.get("error"):
        out: dict[str, Any] = {
            "tool": "assess",
            "role": role,
            "name": name,
            "entity": None,
            "n": 0,
            "dims": {},
            "table": None,
            "note": prof.get("note") or "",
            "error": prof.get("error"),
        }
        if prof.get("candidates"):
            out["candidates"] = prof.get("candidates")
        return out
    entity = prof.get("entity") or {}
    etype = str(entity.get("type") or "")
    eid = str(entity.get("id") or "")
    ename = str(entity.get("name") or "")
    dims = _assess_dims(etype, eid, ename, role, employee_id, prof)
    ok_dims = [key for key, value in dims.items() if not value.get("status")]
    limited = [key for key, value in dims.items() if value.get("status")]
    note = (
        f"{name}（{entity.get('label_cn') or etype}，{eid}）可计算维度："
        f"{'、'.join(ok_dims) or '仅档案'}。"
        "这里只给照表算出来的数，不下好坏判断；要判断好坏请用 compare 摆同维度参照。"
    )
    if limited:
        note += f" 当前角色/个人范围下未能计算的维度：{'、'.join(limited)}（权限或字段限制）。"
    return {
        "tool": "assess",
        "role": role,
        "name": name,
        "entity": entity,
        "n": prof.get("n", 0),
        "dims": dims,
        "table": _assess_table(name, dims),
        "source": "Kuzu v5 + PG v5",
        "note": note,
    }


# ---------- verify ----------
def _parse_where(where: Any) -> dict[str, Any]:
    if where is None or where == "":
        return {}
    if isinstance(where, dict):
        return {str(key): value for key, value in where.items() if value is not None and value != ""}
    if isinstance(where, str):
        text = where.strip()
        if not text:
            return {}
        parts = [part for part in re.split(r"[;；\s]+", text) if part]
        out: dict[str, Any] = {}
        for part in parts:
            if "=" not in part:
                raise ValueError(f"where 条件格式应为 列=值：{part}")
            key, _, value = part.partition("=")
            key, value = key.strip(), value.strip()
            if not key:
                raise ValueError(f"where 条件缺少列名：{part}")
            out[key] = value
        return out
    raise ValueError("where 必须是对象或「列=值」字符串")


def extract_claim_number(claim: str) -> dict[str, Any] | None:
    """从说法里找被核对的数字（支持千分位/负号/万/亿/% 等）。"""
    text = (claim or "").replace(",", "").replace("，", "")
    candidates: list[tuple[float, str, str]] = []
    for match in _NUM_RE.finditer(text):
        raw = match.group(1)
        unit = match.group(2) or ""
        try:
            value = float(raw)
        except Exception:
            continue
        is_year = bool(re.fullmatch(r"(19|20)\d{2}", raw)) and unit in ("", "年")
        if is_year:
            continue
        candidates.append((value, unit, match.group(0).strip()))
    if not candidates:
        return None
    preferred = [item for item in candidates if item[1] in _UNIT_HINT]
    value, unit, raw = preferred[-1] if preferred else candidates[-1]
    number_part = re.search(r"-?\d+(?:\.\d+)?", raw.replace(",", ""))
    decimals = len(number_part.group(0).split(".")[1]) if number_part and "." in number_part.group(0) else 0
    return {"value": value, "unit": unit, "raw": raw, "decimals": decimals}


def _claim_tolerance(parsed: dict[str, Any], target_unit: str, got: float, claim: str) -> float:
    unit = parsed.get("unit") or ""
    decimals = int(parsed.get("decimals") or 0)
    base_tol = 0.5 * (10 ** -decimals)
    factor = 1.0
    if target_unit == "%":
        factor = 1.0
    elif target_unit == "万元":
        if unit == "元":
            factor = 1 / 10000
        elif unit == "亿":
            factor = 10000
    else:
        if unit == "亿":
            factor = 1e8
        elif unit == "万":
            factor = 1e4
    tol = max(base_tol * factor, abs(got) * 0.0001, 1e-6)
    if any(word in claim for word in ("约", "大约", "左右", "近")):
        tol = max(tol, abs(got) * 0.02)
    return tol


def _normalize_claim(value: float, unit: str, target_unit: str) -> float:
    if target_unit == "%":
        return value
    if target_unit == "万元":
        if unit == "亿":
            return value * 10000
        if unit == "元":
            return value / 10000
        return value
    if unit == "亿":
        return value * 1e8
    if unit == "万":
        return value * 1e4
    return value


def _field_score(field: str, claim: str) -> int:
    low = claim.lower()
    name = field.lower()
    score = 0
    wants_pct = "%" in claim or "率" in claim
    is_pct_field = "%" in field or "率" in field
    if wants_pct and is_pct_field:
        score += 4
    if not wants_pct and is_pct_field:
        score -= 2
    keyword_pairs = [
        ("逾期", "逾期"), ("回款", "回款"), ("订单", "订单"), ("营收", "营收"),
        ("收入", "收入"), ("请求", "请求"), ("调用", "请求"), ("token", "token"),
        ("错误", "错误"), ("预算", "预算"), ("实际", "实际"), ("在职", "在职"),
        ("合同数", "合同数"), ("合同金额", "合同金额"), ("金额", "金额"),
    ]
    for claim_kw, field_kw in keyword_pairs:
        if claim_kw in low and field_kw in name:
            score += 3
    if ("金额" in claim or "万元" in claim or "万" in claim) and "金额" in field:
        score += 1
    return score


def _numeric_fields(row: dict[str, Any]) -> list[tuple[str, float]]:
    fields = []
    for key, value in (row or {}).items():
        if isinstance(value, bool):
            continue
        if isinstance(value, (int, float)):
            fields.append((str(key), float(value)))
    return fields


def _pick_metric_value(result: dict[str, Any], claim: str) -> dict[str, Any]:
    """从 ask/ask_metric 的结果里挑出跟说法对应的数值。"""
    unit = str(result.get("unit") or "")
    total = result.get("total")
    rows = [row for row in (result.get("rows") or []) if isinstance(row, dict)]
    intent = str(result.get("intent") or "")
    candidates: list[dict[str, Any]] = []
    for row in rows:
        fields = _numeric_fields(row)
        label = next((str(value) for value in row.values() if isinstance(value, str)), "")
        for field, value in fields:
            candidates.append({"row": label, "field": field, "value": value, "score": _field_score(field, claim)})

    def choose_from(row: dict[str, Any]) -> dict[str, Any] | None:
        fields = _numeric_fields(row)
        if not fields:
            return None
        scored = sorted(
            ((_field_score(name, claim), name, value) for name, value in fields),
            key=lambda item: -item[0],
        )
        if scored[0][0] > 0:
            return {"value": scored[0][2], "unit": unit, "label": scored[0][1], "candidates": candidates}
        if len(fields) == 1:
            return {"value": fields[0][1], "unit": unit, "label": fields[0][0], "candidates": candidates}
        return None

    # 说法点名了某一行（部门/业务线/客户/集群/状态）时，先按行匹配，再退回 total。
    if rows:
        matched_rows = [
            row for row in rows
            if any(isinstance(value, str) and len(value) >= 2 and value in claim for value in row.values())
        ]
        if matched_rows:
            chosen = choose_from(matched_rows[0])
            if chosen:
                return chosen

    if isinstance(total, (int, float)) and not isinstance(total, bool):
        return {"value": float(total), "unit": unit, "label": "total", "candidates": candidates}
    if not rows:
        return {"value": None, "unit": unit, "label": "", "candidates": []}
    if len(rows) == 1:
        chosen = choose_from(rows[0])
        if chosen:
            return chosen
    # 多行且没有行名命中：只有明确汇总口径时才求和，否则让调用方看候选。
    if intent == "contract_status":
        target = None
        if "金额" in claim:
            target = next((name for row in rows for name, _ in _numeric_fields(row) if "金额" in name), None)
        elif any(kw in claim for kw in ("合同", "份", "数量")):
            target = next((name for row in rows for name, _ in _numeric_fields(row) if "合同数" in name), None)
        if target:
            vals = [value for row in rows for name, value in _numeric_fields(row) if name == target]
            return {"value": sum(vals), "unit": unit, "label": f"合计({target})", "candidates": candidates}
    if intent == "sales_summary":
        for row in rows:
            fields = _numeric_fields(row)
            if not fields:
                continue
            label = next((str(value) for value in row.values() if isinstance(value, str)), "")
            score = 0
            for kw in ("逾期", "回款", "订单", "营收", "收入"):
                if kw in claim and kw in label:
                    score += 2
            if ("营收" in claim or "收入" in claim) and "营业收入" in label:
                score += 2
            if score > 0:
                return {"value": fields[0][1], "unit": unit, "label": fields[0][0], "candidates": candidates}
    # 如果只有单一数值字段且没有维度行命中，把候选带回，不硬猜。
    return {"value": None, "unit": unit, "label": "", "candidates": candidates[:12]}


def verify(
    claim: str,
    metric: str,
    role: str,
    where: Any = None,
    op: str = "count",
    employee_id: str = "",
) -> dict[str, Any]:
    """按表列或指标重算一个数，和 claim 里的数字比对。"""
    claim = (claim or "").strip()
    metric = (metric or "").strip()
    op = (op or "count").strip().lower()
    base: dict[str, Any] = {
        "tool": "verify",
        "role": role,
        "claim": claim,
        "metric": metric,
        "op": op,
        "where": {},
        "ok": None,
        "claim_value": None,
        "claim_unit": "",
        "claim_normalized": None,
        "table_value": None,
        "unit": "",
        "mode": "",
        "source": "",
        "note": "",
    }
    if not claim:
        base["error"] = "invalid_request"
        base["note"] = "claim 不能为空：请把要核的说法原样放进来。"
        return base
    if not metric:
        base["error"] = "invalid_request"
        base["note"] = "metric 不能为空：用 表名.列名（如 contract.total_amount）或指标名（如在职员工人数）。"
        return base
    try:
        norm_where = _parse_where(where)
    except ValueError as exc:
        base["error"] = "invalid_request"
        base["note"] = str(exc)
        return base
    base["where"] = norm_where
    parsed = extract_claim_number(claim)
    if parsed:
        base["claim_value"] = parsed["value"]
        base["claim_unit"] = parsed["unit"]

    # 1) 表列模式：table.column，或只给表名 + count
    mode = ""
    table = ""
    column = ""
    if "." in metric:
        head, _, tail = metric.partition(".")
        if tables_v5.table_exists(head):
            mode, table, column = "aggregate", head, tail
    elif metric in tables_v5.allowed_tables(role) or tables_v5.table_exists(metric):
        mode, table, column = "aggregate", metric, "*"

    if mode == "aggregate":
        base["mode"] = "aggregate"
        if table not in tables_v5.allowed_tables(role):
            base["error"] = "denied"
            base["note"] = f"表 {table} 不在当前角色 {role} 的表格白名单；不能用来核对。"
            return base
        if column not in ("", "*") and column in tables_v5.redacted_columns(role, table):
            base["error"] = "denied"
            base["note"] = f"{table}.{column} 当前角色 {role} 不可见（字段已脱敏）；不能用来核对。"
            return base
        if column in ("", "*") and op != "count":
            base["error"] = "invalid_request"
            base["note"] = f"只给表名 {table} 只能做 count；要 {op} 请用 {table}.<列名>。"
            return base
        agg = tables_v5.aggregate(
            role,
            table,
            column,
            op,
            where=norm_where,
            limit=1,
            employee_id=employee_id,
        )
        if agg.get("error"):
            base["error"] = str(agg.get("error"))
            base["note"] = str(agg.get("note") or "按表重算失败")
            return base
        rows = agg.get("rows") or []
        if not rows:
            base["note"] = f"按 {table} 的 {op.upper()}({column}) 重算没有返回结果。"
            return base
        got = rows[0].get("值")
        label = f"{op.upper()}({column or '*'})"
        source = f"PG:v5.{table}"
        unit = ""
        target_unit = ""
        if str(column).lower().endswith(("margin", "rate")):
            # 比率列在库里是 0–1 小数；说法用百分数时换算成百分比。
            if parsed and parsed["unit"] == "%" and isinstance(got, (int, float)) and abs(got) <= 1.0:
                got = float(got) * 100
                target_unit = "%"
        base.update({"table_value": got, "unit": unit, "source": source})
        metric_title = label
    else:
        intent = metrics_v5.resolve_metric(metric)
        if not intent:
            if tables_v5.table_exists(metric.split(".", 1)[0]):
                base["error"] = "denied"
                base["note"] = f"表 {metric.split('.', 1)[0]} 不在当前角色 {role} 的表格白名单；不能用来核对。"
            else:
                base["error"] = "unsupported"
                base["note"] = (
                    f"没有这个 metric：{metric}。可用 表名.列名（如 contract.total_amount）"
                    "或指标 key/中文名（如 headcount / 在职员工人数）。"
                )
            return base
        base["mode"] = "metric"
        res = metrics_v5.ask_metric(intent, claim, role, employee_id=employee_id)
        if res.get("error"):
            base["error"] = str(res.get("error"))
            base["note"] = str(res.get("note") or "按指标重算失败")
            if res.get("table"):
                base["table"] = res.get("table")
            return base
        picked = _pick_metric_value(res, claim)
        got = picked.get("value")
        unit = picked.get("unit") or ""
        target_unit = unit
        source = str(res.get("source") or "")
        metric_title = f"{res.get('metric') or metric} · {picked.get('label') or 'total'}"
        base.update({
            "table_value": got,
            "unit": unit,
            "source": source,
            "metric_title": res.get("metric") or metric,
            "intent": intent,
            "table": res.get("table"),
            "chart": res.get("chart"),
        })
        if got is None:
            base["candidates"] = picked.get("candidates") or []
            base["note"] = (
                f"指标 {metric_title} 返回了多行，没法确定说法对应哪一行/哪一个字段；"
                "请把 claim 写清主体或改用 表名.列名 重算。"
            )
            return base

    if parsed is None:
        base["note"] = f"说法里没认出数字；{metric_title} 重算结果是 {got}{unit}。"
        return base
    claimed = _normalize_claim(parsed["value"], parsed["unit"], target_unit)
    base["claim_normalized"] = claimed
    if got is None:
        base["note"] = f"{metric_title} 没有算出数值。"
        return base
    try:
        got_num = float(got)
    except (TypeError, ValueError):
        base["note"] = f"{metric_title} 返回的不是数值：{got}"
        return base
    tol = _claim_tolerance(parsed, target_unit, got_num, claim)
    diff = got_num - claimed
    ok = abs(diff) <= tol
    base["ok"] = bool(ok)
    base["tolerance"] = round(tol, 4)
    base["diff"] = round(diff, 4)
    base["diff_pct"] = round(diff / got_num * 100, 2) if got_num else None
    got_display = f"{got_num:,.2f}".rstrip("0").rstrip(".")
    decimals = int(parsed.get("decimals") or 0)
    claim_display = f"{parsed['value']:,.{decimals}f}{parsed['unit']}"
    base["note"] = (
        (f"对上了：说法 {claim_display}，{metric_title} 重算为 {got_display}{unit}（容差 ±{tol:g}）。"
         if ok else
         f"对不上：说法 {claim_display}，{metric_title} 重算为 {got_display}{unit}，差 {diff:+.2f}{unit}。")
        + " 先核对口径（列、where、期间、范围）是否一致；不要直接说谁在造假。"
    )
    rows_table = [
        ["说法", f"{claim_display}"],
        ["重算值", f"{got_display}{unit}"],
        ["是否一致", "一致" if ok else "不一致"],
    ]
    base["rows"] = [{"项": row[0], "值": row[1]} for row in rows_table]
    base["table"] = {
        "title": f"数值核对 · {metric_title}",
        "columns": ["项", "值"],
        "rows": rows_table,
    }
    base["n"] = 1
    return base
