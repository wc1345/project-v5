"""V5 工具实现：describe / search_docs / ask_kg / ask / find_rows / aggregate / verify / profile / compare / assess。

工具返回形状尽量沿用 V4（hits / facts / note），但数据全部来自 V5 适配器。
`ask` 走指标语义层；`find_rows`、`aggregate` 走角色级只读表格；
`profile` / `compare` / `assess` / `verify` 是第三步判断类工具。
"""
from __future__ import annotations

import copy
import json
import threading
import time
from typing import Any

from retrieval import docs_v5, graph_v5, judgment_v5, metrics_v5, semantic_v5, tables_v5
from retrieval.policy import load_roles

# 跨请求短 TTL 缓存：只存成功的只读工具结果，按角色/员工/参数隔离，不改变证据内容。
_CACHE_LOCK = threading.Lock()
_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_CACHE_MAX = 256


def _cached(
    tool: str,
    role: str,
    employee_id: str,
    args: dict[str, Any],
    ttl: float,
    fn,
) -> dict[str, Any]:
    key = (
        tool
        + "|"
        + role
        + "|"
        + (employee_id or "")
        + "|"
        + json.dumps(args, ensure_ascii=False, sort_keys=True, default=str)
    )
    now = time.time()
    with _CACHE_LOCK:
        entry = _CACHE.get(key)
        if entry is not None:
            if entry[0] > now:
                return copy.deepcopy(entry[1])
            _CACHE.pop(key, None)
    result = fn()
    if isinstance(result, dict) and not result.get("error"):
        with _CACHE_LOCK:
            if len(_CACHE) >= _CACHE_MAX:
                cur = time.time()
                for stale_key in [k for k, (exp, _) in _CACHE.items() if exp <= cur]:
                    _CACHE.pop(stale_key, None)
                if len(_CACHE) >= _CACHE_MAX:
                    oldest = min(_CACHE, key=lambda k: _CACHE[k][0])
                    _CACHE.pop(oldest, None)
            _CACHE[key] = (now + ttl, copy.deepcopy(result))
    return result


def _doc_sample(
    role: str,
    employee_id: str = "",
    page: int = 1,
    page_size: int = 20,
    include_docs: bool = True,
    dataset: str = "synthetic",
) -> dict[str, Any]:
    visible, hidden = docs_v5.list_documents(role, employee_id, dataset)
    ordered = sorted(visible.items(), key=lambda item: (-item[1], item[0]))
    total = len(ordered)
    try:
        size = max(5, min(int(page_size or 20), 60))
    except (TypeError, ValueError):
        size = 20
    pages = max(1, (total + size - 1) // size)
    try:
        current = max(1, min(int(page or 1), pages))
    except (TypeError, ValueError):
        current = 1
    start = (current - 1) * size
    sample = dict(ordered[start : start + size]) if include_docs else {}
    shown = len(sample) if include_docs else 0
    return {
        "visible": sample,
        "visible_total": total,
        "visible_chunks": sum(visible.values()),
        "visible_more": max(0, total - start - shown) if include_docs else max(0, total),
        "visible_page": current,
        "visible_page_size": size,
        "visible_pages": pages,
        "hidden": hidden[:20] if include_docs else [],
        "hidden_total": len(hidden),
        "include_docs": bool(include_docs),
    }


def tool_describe(
    role: str,
    table: str = "",
    employee_id: str = "",
    page: int = 1,
    page_size: int = 20,
    include_docs: bool = True,
    dataset: str = "synthetic",
) -> dict[str, Any]:
    return _cached(
        "describe",
        role,
        employee_id,
        {
            "table": table or "",
            "page": int(page or 1),
            "page_size": int(page_size or 20),
            "include_docs": bool(include_docs),
            "dataset": dataset or "synthetic",
        },
        30,
        lambda: _tool_describe_impl(
            role,
            table=table,
            employee_id=employee_id,
            page=page,
            page_size=page_size,
            include_docs=include_docs,
            dataset=dataset,
        ),
    )


def _tool_describe_impl(
    role: str,
    table: str = "",
    employee_id: str = "",
    page: int = 1,
    page_size: int = 20,
    include_docs: bool = True,
    dataset: str = "synthetic",
) -> dict[str, Any]:
    graph = graph_v5.catalog(role, employee_id=employee_id)
    docs = _doc_sample(
        role,
        employee_id,
        page=page,
        page_size=page_size,
        include_docs=include_docs,
        dataset=dataset,
    )
    table_catalog = tables_v5.catalog(role)
    table_columns = tables_v5.columns_info(role, table) if table else None
    metrics = metrics_v5.supported_for(role)
    semantic_metrics = [
        {
            "key": item["key"],
            "title": item["title"],
            "unit": item["unit"],
            "dimensions": item.get("dimensions") or [],
        }
        for item in semantic_v5.metric_catalog(role)
    ]
    vector_ready, vector_reason = docs_v5.vector_status()
    result = {
        "tool": "describe",
        "role": role,
        "classes": graph["classes"],
        "predicates": graph["predicates"],
        "hidden_classes": graph["hidden_classes"],
        "docs_visible": docs["visible"],
        "docs_visible_total": docs["visible_total"],
        "docs_visible_chunks": docs["visible_chunks"],
        "docs_visible_more": docs["visible_more"],
        "docs_visible_page": docs["visible_page"],
        "docs_visible_page_size": docs["visible_page_size"],
        "docs_visible_pages": docs["visible_pages"],
        "docs_hidden": docs["hidden"],
        "docs_hidden_total": docs["hidden_total"],
        "tables": table_catalog,
        "metrics": metrics,
        "semantic_metrics": semantic_metrics,
        "vector": {"ready": vector_ready, "reason": vector_reason},
        "note": (
            f"图里可见 {len(graph['classes'])} 类，另有 {graph['hidden_classes']} 类不在当前角色范围；"
            f"可见文档 {docs['visible_total']} 份、{docs['visible_chunks']} 块，"
            f"当前列第 {docs['visible_page']}/{docs['visible_pages']} 页（每页 {docs['visible_page_size']} 份；"
            f"page/page_size 可翻页，include_docs=false 可只看目录），"
            f"另有 {docs['hidden_total']} 份不可见。"
            f"数据层 {table_catalog['base_table_count']} 张原始表，"
            f"当前角色通用表格工具可用 {len(table_catalog['base_tables'])} 张；"
            f"当前指标 ask 支持：{'、'.join(metrics) or '无'}；"
            f"semantic_query 可用 {len(semantic_metrics)} 个指标（见 semantic_metrics）。"
        ),
    }
    if table_columns is not None:
        result["table_columns"] = table_columns
    return result


def _flat_hits(hits: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for hit in hits:
        out.append(
            {
                "doc": hit.get("doc_id"),
                "doc_id": hit.get("doc_id"),
                "chunk_id": hit.get("chunk_id"),
                "section": hit.get("section"),
                "heading": hit.get("heading"),
                "chunk_type": hit.get("chunk_type"),
                "text": (hit.get("text") or "")[:800],
                "source_file": hit.get("source_file"),
                "line_start": hit.get("line_start"),
                "line_end": hit.get("line_end"),
                "doc_date": hit.get("doc_date"),
                "doc_type": hit.get("doc_type"),
                "permission": hit.get("permission"),
                "score": hit.get("score"),
                "retrieval": hit.get("retrieval"),
            }
        )
    return out


def tool_search(
    q: str, role: str, k: int = 4, employee_id: str = ""
) -> dict[str, Any]:
    return _cached(
        "search_docs",
        role,
        employee_id,
        {"q": q, "k": int(k or 4)},
        45,
        lambda: _tool_search_impl(q, role, k=k, employee_id=employee_id),
    )


def _tool_search_impl(
    q: str, role: str, k: int = 4, employee_id: str = ""
) -> dict[str, Any]:
    result = docs_v5.search_docs(q, role, k=k, employee_id=employee_id)
    hits = _flat_hits(result.get("hits") or [])
    return {
        "tool": "search_docs",
        "role": role,
        "query": q,
        "n": len(hits),
        "mode": result.get("mode"),
        "vector_ready": result.get("vector_ready"),
        "visible_chunks": result.get("visible_chunks"),
        "note": result.get("note") or "",
        "hits": hits,
    }


def tool_kg(
    name: str,
    role: str,
    what: str = "",
    reverse: bool = False,
    employee_id: str = "",
) -> dict[str, Any]:
    return _cached(
        "ask_kg",
        role,
        employee_id,
        {"name": name, "what": what or "", "reverse": bool(reverse)},
        30,
        lambda: _tool_kg_impl(
            name, role, what=what, reverse=reverse, employee_id=employee_id
        ),
    )


def _tool_kg_impl(
    name: str,
    role: str,
    what: str = "",
    reverse: bool = False,
    employee_id: str = "",
) -> dict[str, Any]:
    result = graph_v5.ask_kg(
        name=name,
        role=role,
        what=what or "",
        reverse=bool(reverse),
        include_graph=True,
        employee_id=employee_id,
    )
    # 工具结果给模型的字段沿用 V4 的 facts / entities / note；graph 只给适配器用。
    result["tool"] = "ask_kg"
    result["role"] = role
    return result


def tool_ask(q: str, role: str, employee_id: str = "") -> dict[str, Any]:
    return _cached(
        "ask",
        role,
        employee_id,
        {"q": q},
        30,
        lambda: _tool_ask_impl(q, role, employee_id=employee_id),
    )


def _tool_ask_impl(q: str, role: str, employee_id: str = "") -> dict[str, Any]:
    result = metrics_v5.ask(q, role, employee_id=employee_id)
    result["tool"] = "ask"
    result["role"] = role
    return result


def tool_find_rows(
    role: str,
    table: str,
    where: dict[str, Any] | None = None,
    columns: list[str] | None = None,
    limit: int = 20,
    employee_id: str = "",
    order_by: str | None = None,
    descending: bool = False,
) -> dict[str, Any]:
    return tables_v5.find_rows(
        role,
        table,
        where=where,
        columns=columns,
        limit=limit,
        employee_id=employee_id,
        order_by=order_by,
        descending=descending,
    )


def tool_aggregate(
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


def tool_profile(
    name: str,
    role: str,
    what: str = "",
    limit: int = 160,
    employee_id: str = "",
) -> dict[str, Any]:
    return judgment_v5.profile(
        name,
        role,
        what=what or "",
        limit=limit,
        employee_id=employee_id,
    )


def tool_compare(
    names: str,
    role: str,
    dimension: str = "",
    limit_per: int = 40,
    employee_id: str = "",
) -> dict[str, Any]:
    return judgment_v5.compare(
        names,
        role,
        dimension=dimension or "",
        limit_per=limit_per,
        employee_id=employee_id,
    )


def tool_verify(
    claim: str,
    metric: str,
    role: str,
    where: Any = None,
    op: str = "count",
    employee_id: str = "",
) -> dict[str, Any]:
    return judgment_v5.verify(
        claim,
        metric,
        role,
        where=where,
        op=op,
        employee_id=employee_id,
    )


def tool_assess(
    name: str,
    role: str,
    employee_id: str = "",
) -> dict[str, Any]:
    return judgment_v5.assess(
        name,
        role,
        employee_id=employee_id,
    )


def tool_semantic_query(
    role: str,
    metric: str,
    period: str = "",
    dimension: str = "",
    filters: Any = None,
    limit: int = 20,
    employee_id: str = "",
) -> dict[str, Any]:
    return _cached(
        "semantic_query",
        role,
        employee_id,
        {
            "metric": metric,
            "period": period or "",
            "dimension": dimension or "",
            "filters": filters,
            "limit": int(limit or 20),
        },
        30,
        lambda: semantic_v5.semantic_query(
            metric,
            role,
            period=period or "",
            dimension=dimension or "",
            filters=filters,
            limit=limit,
            employee_id=employee_id,
        ),
    )


def tool_link_query(
    role: str,
    start: str = "",
    start_table: str = "",
    start_column: str = "",
    target: str = "",
    path: Any = "",
    hops: int = 4,
    filters: Any = None,
    columns: Any = None,
    limit: int = 20,
    employee_id: str = "",
) -> dict[str, Any]:
    return _cached(
        "link_query",
        role,
        employee_id,
        {
            "start": start or "",
            "start_table": start_table or "",
            "start_column": start_column or "",
            "target": target or "",
            "path": path or "",
            "hops": int(hops or 4),
            "filters": filters,
            "columns": columns,
            "limit": int(limit or 20),
        },
        30,
        lambda: semantic_v5.link_query(
            start,
            role,
            start_table=start_table or "",
            start_column=start_column or "",
            target=target or "",
            path=path or "",
            hops=hops,
            filters=filters,
            columns=columns,
            limit=limit,
            employee_id=employee_id,
        ),
    )


def tool_resolve_entity(
    name: str,
    role: str,
    kind: str = "",
    context: str = "",
    limit: int = 8,
    employee_id: str = "",
) -> dict[str, Any]:
    return judgment_v5.resolve_entity(
        name,
        role,
        kind=kind or "",
        context=context or "",
        limit=limit,
        employee_id=employee_id,
    )


def role_tools(role: str) -> list[str]:
    cfg = (load_roles().get(role) or {})
    return list(cfg.get("tools") or [])
