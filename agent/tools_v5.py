"""V5 工具实现：describe / search_docs / ask_kg / ask / find_rows / aggregate。

工具返回形状尽量沿用 V4（hits / facts / note），但数据全部来自 V5 适配器。
`ask` 当前只接四类核心指标；`find_rows`、`aggregate` 等通用表格工具后续再接。
"""
from __future__ import annotations

from typing import Any

from retrieval import docs_v5, graph_v5, metrics_v5, tables_v5
from retrieval.policy import load_roles


def _doc_sample(role: str, employee_id: str = "") -> dict[str, Any]:
    visible, hidden = docs_v5.list_documents(role, employee_id)
    ordered = sorted(visible.items(), key=lambda item: (-item[1], item[0]))
    sample = dict(ordered[:80])
    return {
        "visible": sample,
        "visible_total": len(visible),
        "visible_chunks": sum(visible.values()),
        "visible_more": max(0, len(visible) - len(sample)),
        "hidden": hidden[:40],
        "hidden_total": len(hidden),
    }


def tool_describe(
    role: str, table: str = "", employee_id: str = ""
) -> dict[str, Any]:
    graph = graph_v5.catalog(role, employee_id=employee_id)
    docs = _doc_sample(role, employee_id)
    table_catalog = tables_v5.catalog(role)
    table_columns = tables_v5.columns_info(role, table) if table else None
    metrics = metrics_v5.supported_for(role)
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
        "docs_hidden": docs["hidden"],
        "docs_hidden_total": docs["hidden_total"],
        "tables": table_catalog,
        "metrics": metrics,
        "vector": {"ready": vector_ready, "reason": vector_reason},
        "note": (
            f"图里可见 {len(graph['classes'])} 类，另有 {graph['hidden_classes']} 类不在当前角色范围；"
            f"可见文档 {docs['visible_total']} 份、{docs['visible_chunks']} 块，"
            f"另有 {docs['hidden_total']} 份不可见。"
            f"数据层 {table_catalog['base_table_count']} 张原始表，"
            f"当前角色通用表格工具可用 {len(table_catalog['base_tables'])} 张；"
            f"当前指标 ask 支持：{'、'.join(metrics) or '无'}。"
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
) -> dict[str, Any]:
    return tables_v5.find_rows(
        role,
        table,
        where=where,
        columns=columns,
        limit=limit,
        employee_id=employee_id,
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


def role_tools(role: str) -> list[str]:
    cfg = (load_roles().get(role) or {})
    return list(cfg.get("tools") or [])
