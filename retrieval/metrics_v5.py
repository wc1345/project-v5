"""V5 指标语义层（P2.1，四个核心指标）。

V4 的 ask 工具是“把整个问题交给语义层”。这里先把它收敛到四类
高价值且能安全参数化的指标：分产品线营收、Top 客户、在职人数、合同状态。
后续指标继续加在这里，不把 SQL 交给模型自由生成。
"""
from __future__ import annotations

import re
from typing import Any

import psycopg2

from . import tables_v5

DEFAULT_YEAR = 2026
METRICS: dict[str, dict[str, Any]] = {
    "revenue_by_line": {
        "title": "分产品线营收",
        "roles": {"boss"},
        "source": "revenue_monthly",
        "unit": "万元",
    },
    "top_customers": {
        "title": "Top 客户营收",
        "roles": {"boss"},
        "source": "revenue_detail",
        "unit": "万元",
    },
    "headcount": {
        "title": "在职员工人数",
        "roles": {"boss", "admin"},
        "source": "employee.status",
        "unit": "人",
    },
    "contract_status": {
        "title": "合同状态分布",
        "roles": {"boss"},
        "source": "contract",
        "unit": "份",
    },
}

def _connect():
    return psycopg2.connect(**tables_v5.DB_KW)


def _num(value: Any, digits: int = 1) -> float:
    if value is None:
        return 0.0
    return round(float(value), digits)


def _period(question: str) -> tuple[str, str, str, int]:
    years = re.findall(r"(20\d{2})", question)
    year = int(years[0]) if years else DEFAULT_YEAR
    normalized = question.replace(" ", "").upper()
    quarter = None
    match = re.search(r"Q([1-4])", normalized)
    if match:
        quarter = int(match.group(1))
    else:
        match = re.search(r"第([一二三四])季度", question)
        if match:
            quarter = {"一": 1, "二": 2, "三": 3, "四": 4}[match.group(1)]
    if quarter:
        start_month = (quarter - 1) * 3 + 1
        end_month = start_month + 2
        return (
            f"{year}-{start_month:02d}",
            f"{year}-{end_month:02d}",
            f"{year} Q{quarter}",
            year,
        )
    month_match = re.search(r"(?:1[0-2]|0?[1-9])\s*月", question)
    if month_match:
        month = int(re.search(r"\d+", month_match.group(0)).group(0))
        month_str = f"{year}-{month:02d}"
        return month_str, month_str, month_str, year
    return f"{year}-01", f"{year}-12", f"{year} 年", year


def detect_intent(question: str) -> dict[str, Any]:
    q = (question or "").strip()
    lower = q.lower()
    if "合同" in q and ("状态" in q or "分布" in q):
        return {"intent": "contract_status"}
    top = re.search(r"(?:top\s*(\d+)|前\s*(\d+))", lower)
    if top and "客户" in q:
        count = int(top.group(1) or top.group(2) or 5)
        return {"intent": "top_customers", "limit": max(1, min(count, 20))}
    if "在职" in q or ("人数" in q and ("部门" in q or "员工" in q)):
        return {
            "intent": "headcount",
            "group_by": "department" if ("各部门" in q or "部门" in q) else None,
        }
    if ("营收" in q or "收入" in q) and any(
        word in q for word in ("产品线", "业务线", "各线", "分线")
    ):
        return {"intent": "revenue_by_line", **_period_dict(q)}
    if "top" in lower and "客户" in q:
        return {"intent": "top_customers", "limit": 5}
    return {"intent": None}


def _period_dict(question: str) -> dict[str, Any]:
    start, end, label, year = _period(question)
    return {"start": start, "end": end, "period_label": label, "year": year}


def can_answer(role: str, intent: str) -> bool:
    return role in (METRICS.get(intent) or {}).get("roles", set())


def supported_for(role: str) -> list[str]:
    return [
        info["title"]
        for key, info in METRICS.items()
        if can_answer(role, key)
    ]


def _base_result(question: str, role: str, intent: str) -> dict[str, Any]:
    info = METRICS[intent]
    return {
        "tool": "ask",
        "role": role,
        "query": question,
        "intent": intent,
        "metric": info["title"],
        "title": info["title"],
        "source": info["source"],
        "unit": info["unit"],
        "entities": [],
        "rows": [],
        "columns": [],
        "table": None,
        "chart": None,
        "n": 0,
        "note": "",
    }


def _table_and_chart(
    title: str,
    columns: list[str],
    rows: list[list[Any]],
    unit: str,
    *,
    series_name: str = "数值",
    horizontal: bool = False,
    chart: bool = True,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    rows = [list(row) for row in rows]
    table = {"title": title, "columns": columns, "rows": rows}
    spec = None
    if chart and rows:
        spec = {
            "type": "bar",
            "title": title,
            "categories": [str(row[0]) for row in rows],
            "series": [{"name": series_name, "data": [float(row[1]) for row in rows]}],
            "unit": unit,
            "horizontal": horizontal,
        }
    return table, spec


def _revenue_by_line(question: str, role: str) -> dict[str, Any]:
    intent = "revenue_by_line"
    result = _base_result(question, role, intent)
    start, end, label, year = _period(question)
    conn = _connect()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT business_line, SUM(revenue)
                FROM revenue_monthly
                WHERE month BETWEEN %s AND %s AND business_line <> '合计'
                GROUP BY business_line
                ORDER BY SUM(revenue) DESC
                """,
                (start, end),
            )
            raw_rows = cur.fetchall()
    finally:
        conn.close()
    rows = [[line, _num(amount / 10000)] for line, amount in raw_rows]
    total = _num(sum(amount for _, amount in raw_rows) / 10000)
    table, chart = _table_and_chart(
        f"{label} 各产品线营收",
        ["产品线", "营收（万元）"],
        rows,
        "万元",
        series_name="营收",
    )
    table["rows"].append(["合计", total])
    result.update(
        {
            "period": label,
            "entities": [{"name": label, "label": "时间", "how": "exact"}],
            "rows": [{"产品线": line, "营收(万元)": value} for line, value in rows],
            "columns": ["产品线", "营收（万元）"],
            "table": table,
            "chart": chart,
            "n": len(rows),
            "total": total,
            "note": (
                f"{label} 按 revenue_monthly 的业务线汇总，金额换算为万元，不含“合计”行；"
                f"明细合计 {total} 万元（按原始值合计，明细项各自四舍五入）。"
            ),
        }
    )
    return result


def _top_customers(question: str, role: str, limit: int) -> dict[str, Any]:
    intent = "top_customers"
    result = _base_result(question, role, intent)
    start, end, label, year = _period(question)
    conn = _connect()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT customer_name, SUM(amount)
                FROM revenue_detail
                WHERE month BETWEEN %s AND %s
                GROUP BY customer_name
                ORDER BY SUM(amount) DESC
                LIMIT %s
                """,
                (start, end, limit),
            )
            raw_rows = cur.fetchall()
    finally:
        conn.close()
    rows = [[name, _num(amount / 10000)] for name, amount in raw_rows]
    total = _num(sum(amount for _, amount in raw_rows) / 10000)
    table, chart = _table_and_chart(
        f"{label} Top {limit} 客户营收",
        ["客户", "营收（万元）"],
        rows,
        "万元",
        series_name="营收",
        horizontal=True,
    )
    table["rows"].append(["合计", total])
    result.update(
        {
            "period": label,
            "limit": limit,
            "entities": [
                {"name": label, "label": "时间", "how": "exact"},
                {"name": f"Top {limit}", "label": "数量", "how": "exact"},
            ],
            "rows": [{"客户": name, "营收(万元)": value} for name, value in rows],
            "columns": ["客户", "营收（万元）"],
            "table": table,
            "chart": chart,
            "n": len(rows),
            "total": total,
            "note": (
                f"{label} 按 revenue_detail 的客户累计营收，金额换算为万元，取前 {limit} 名；"
                f"这 {limit} 家合计 {total} 万元（明细项各自四舍五入）。"
            ),
        }
    )
    return result


def _headcount(question: str, role: str, group_by: str | None) -> dict[str, Any]:
    intent = "headcount"
    result = _base_result(question, role, intent)
    conn = _connect()
    try:
        with conn.cursor() as cur:
            if group_by == "department":
                cur.execute(
                    """
                    SELECT department, COUNT(*)
                    FROM employee
                    WHERE status = '在职'
                    GROUP BY department
                    ORDER BY COUNT(*) DESC, department
                    """
                )
                raw_rows = cur.fetchall()
            else:
                cur.execute(
                    "SELECT COUNT(*) FROM employee WHERE status = '在职'"
                )
                raw_rows = [("在职员工", cur.fetchone()[0])]
    finally:
        conn.close()
    rows = [[name, int(count)] for name, count in raw_rows]
    title = "各部门在职人数" if group_by == "department" else "在职员工人数"
    table, chart = _table_and_chart(
        title,
        ["部门", "在职人数"] if group_by == "department" else ["统计口径", "在职人数"],
        rows,
        "人",
        series_name="在职人数",
        chart=group_by == "department",
    )
    total = sum(row[1] for row in rows)
    if group_by != "department":
        total = rows[0][1] if rows else 0
    result.update(
        {
            "entities": [{"name": "当前快照", "label": "时间", "how": "exact"}],
            "rows": [
                (
                    {"部门": name, "在职人数": value}
                    if group_by == "department"
                    else {"统计口径": name, "在职人数": value}
                )
                for name, value in rows
            ],
            "columns": table["columns"],
            "table": table,
            "chart": chart,
            "n": len(rows),
            "total": total,
            "note": "按 employee.status='在职' 统计，快照为当前数据。",
        }
    )
    return result


def _contract_status(question: str, role: str) -> dict[str, Any]:
    intent = "contract_status"
    result = _base_result(question, role, intent)
    conn = _connect()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT status, COUNT(*), SUM(total_amount)
                FROM contract
                GROUP BY status
                ORDER BY COUNT(*) DESC, status
                """
            )
            raw_rows = cur.fetchall()
    finally:
        conn.close()
    rows = [[status, int(count), _num(amount / 10000)] for status, count, amount in raw_rows]
    table, chart = _table_and_chart(
        "合同状态分布",
        ["状态", "合同数", "合同金额（万元）"],
        rows,
        "份",
        series_name="合同数",
    )
    result.update(
        {
            "entities": [{"name": "当前合同", "label": "范围", "how": "exact"}],
            "rows": [
                {"状态": status, "合同数": count, "合同金额(万元)": amount}
                for status, count, amount in rows
            ],
            "columns": table["columns"],
            "table": table,
            "chart": chart,
            "n": len(rows),
            "note": "按 contract.status 分组，合同数为份数，合同金额由 total_amount 换算为万元。",
        }
    )
    return result


def ask(question: str, role: str) -> dict[str, Any]:
    q = (question or "").strip()
    detected = detect_intent(q)
    intent = detected.get("intent")
    if not intent:
        return {
            "tool": "ask",
            "role": role,
            "query": q,
            "intent": None,
            "error": "unsupported",
            "entities": [],
            "rows": [],
            "n": 0,
            "note": (
                "当前 ask 只支持四类指标：分产品线营收、Top 客户营收、在职员工人数、"
                "合同状态分布。其他问题请用 search_docs / ask_kg。"
            ),
        }
    if intent not in METRICS:
        return {
            "tool": "ask",
            "role": role,
            "query": q,
            "intent": intent,
            "error": "unsupported",
            "entities": [],
            "rows": [],
            "n": 0,
            "note": f"指标 {intent} 尚未接入。",
        }
    if not can_answer(role, intent):
        info = METRICS[intent]
        return {
            "tool": "ask",
            "role": role,
            "query": q,
            "intent": intent,
            "metric": info["title"],
            "source": info["source"],
            "unit": info["unit"],
            "error": "denied",
            "entities": [],
            "rows": [],
            "n": 0,
            "note": f"当前角色 {role} 没有“{info['title']}”的数据权限。",
        }
    if intent == "revenue_by_line":
        return _revenue_by_line(q, role)
    if intent == "top_customers":
        return _top_customers(q, role, int(detected.get("limit") or 5))
    if intent == "headcount":
        return _headcount(q, role, detected.get("group_by"))
    return _contract_status(q, role)
