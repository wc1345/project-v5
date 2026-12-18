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
        "roles": {"boss", "sales"},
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
        "roles": {"boss", "sales"},
        "source": "contract",
        "unit": "份",
    },
    "sales_summary": {
        "title": "销售本人经营金额",
        "roles": {"sales"},
        "source": "revenue_detail;order;receipt",
        "unit": "万元",
    },
    "product_line_customers": {
        "title": "产品线服务客户",
        "roles": {"boss"},
        "source": "contract.product_line;business_line_mapping",
        "unit": "万元",
    },
    "gross_margin": {
        "title": "毛利率",
        "roles": {"boss"},
        "source": "revenue_monthly",
        "unit": "%",
    },
    "budget_execution": {
        "title": "预算执行",
        "roles": {"boss", "admin"},
        "source": "budget",
        "unit": "%",
    },
    "api_usage": {
        "title": "API 用量与错误率",
        "roles": {"boss", "rd"},
        "source": "api_usage_daily",
        "unit": "",
    },
    "gpu_utilization": {
        "title": "GPU 利用率",
        "roles": {"boss", "rd"},
        "source": "gpu_usage_daily",
        "unit": "%",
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


def _year_of(question: str) -> int:
    match = re.search(r"(20\d{2})", question)
    return int(match.group(1)) if match else DEFAULT_YEAR


def _quarter_of(question: str) -> int | None:
    normalized = question.replace(" ", "").upper()
    match = re.search(r"Q([1-4])", normalized)
    if match:
        return int(match.group(1))
    match = re.search(r"第?([一二三四1-4])季度", question)
    if match:
        return {"一": 1, "二": 2, "三": 3, "四": 4}.get(
            match.group(1), int(match.group(1)) if match.group(1).isdigit() else 0
        ) or None
    month_match = re.search(r"(\d{1,2})\s*月", question)
    if month_match:
        month = int(month_match.group(1))
        if 1 <= month <= 12:
            return (month + 2) // 3
    return None


def _pct(numerator: Any, denominator: Any, digits: int = 1) -> float | None:
    if not denominator:
        return None
    return round(float(numerator) / float(denominator) * 100, digits)


def detect_intent(question: str) -> dict[str, Any]:
    q = (question or "").strip()
    lower = q.lower()
    if any(word in q for word in ("产品线", "业务线")) and any(
        word in q
        for word in (
            "哪些公司", "哪些客户", "有哪些客户", "客户有哪些", "客户名单",
            "客户列表", "服务哪些", "服务对象", "都服务", "服务了哪些",
        )
    ):
        return {"intent": "product_line_customers"}
    if "合同" in q and ("状态" in q or "分布" in q):
        return {"intent": "contract_status"}
    if "预算" in q and any(
        word in q for word in ("执行", "使用", "消耗", "实际", "情况", "部门")
    ):
        return {"intent": "budget_execution"}
    if (
        ("api" in lower or "接口" in q or "token" in lower)
        and any(word in lower for word in ("用量", "调用", "请求", "错误率", "失败率", "token"))
    ):
        return {"intent": "api_usage"}
    if (
        ("gpu" in lower or "算力" in q or "显卡" in q)
        and any(word in q for word in ("利用率", "使用率", "空闲率", "利用情况"))
    ):
        return {"intent": "gpu_utilization"}
    if "毛利" in q:
        return {"intent": "gross_margin"}
    top = re.search(r"(?:top\s*(\d+)|前\s*(\d+))", lower)
    if top and "客户" in q:
        count = int(top.group(1) or top.group(2) or 5)
        return {"intent": "top_customers", "limit": max(1, min(count, 20))}
    if (
        any(word in q for word in ("我名下", "本人", "我的"))
        and any(
            word in q
            for word in ("营收", "收入", "回款", "收款", "订单金额", "订单额")
        )
    ):
        return {"intent": "sales_summary", **_period_dict(q)}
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


_METRIC_ALIASES = {
    "分产品线营收": "revenue_by_line",
    "分业务线营收": "revenue_by_line",
    "各产品线营收": "revenue_by_line",
    "营收": "revenue_by_line",
    "top客户": "top_customers",
    "top 客户": "top_customers",
    "在职人数": "headcount",
    "在职员工人数": "headcount",
    "合同状态": "contract_status",
    "毛利率": "gross_margin",
    "预算执行": "budget_execution",
    "预算执行率": "budget_execution",
    "api用量": "api_usage",
    "api 用量": "api_usage",
    "api 用量与错误率": "api_usage",
    "gpu利用率": "gpu_utilization",
    "gpu 利用率": "gpu_utilization",
    "销售本人经营金额": "sales_summary",
}


def resolve_metric(metric: str) -> str | None:
    """把 verify 传进来的 metric（意图 key / 中文标题 / 常见别名）解析成意图 key。"""
    m = (metric or "").strip()
    if not m:
        return None
    if m in METRICS:
        return m
    low = m.lower()
    if low in _METRIC_ALIASES:
        return _METRIC_ALIASES[low]
    if m in _METRIC_ALIASES:
        return _METRIC_ALIASES[m]
    for key, info in METRICS.items():
        if m == info["title"]:
            return key
    for key, info in METRICS.items():
        title = info["title"]
        if m in title or title in m:
            return key
    return None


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


def _top_customers(
    question: str, role: str, limit: int, employee_id: str = ""
) -> dict[str, Any]:
    intent = "top_customers"
    result = _base_result(question, role, intent)
    start, end, label, year = _period(question)
    owner = tables_v5.employee_name(employee_id) if role == "sales" else None
    scope_sql = ""
    params: list[Any] = [start, end]
    if owner:
        scope_sql = (
            " AND customer_name IN ("
            "SELECT customer_name FROM contract WHERE owner = %s "
            "UNION SELECT target_name FROM customer_followup WHERE owner = %s)"
        )
        params.extend([owner, owner])
    params.append(limit)
    conn = _connect()
    try:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                SELECT customer_name, SUM(amount)
                FROM revenue_detail
                WHERE month BETWEEN %s AND %s
                {scope_sql}
                GROUP BY customer_name
                ORDER BY SUM(amount) DESC
                LIMIT %s
                """,
                params,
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
                + (
                    "已按登录销售个人账号的本人名下客户范围过滤。"
                    if role == "sales"
                    else ""
                )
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


def _contract_status(
    question: str, role: str, employee_id: str = ""
) -> dict[str, Any]:
    intent = "contract_status"
    result = _base_result(question, role, intent)
    owner = tables_v5.employee_name(employee_id) if role == "sales" else None
    conn = _connect()
    try:
        with conn.cursor() as cur:
            if owner:
                cur.execute(
                    """
                    SELECT status, COUNT(*), SUM(total_amount)
                    FROM contract
                    WHERE owner = %s
                    GROUP BY status
                    ORDER BY COUNT(*) DESC, status
                    """,
                    (owner,),
                )
            else:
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
            "note": (
                "按 contract.status 分组，合同数为份数，合同金额由 total_amount 换算为万元。"
                + (
                    "已按登录销售个人账号的本人名下合同范围过滤。"
                    if role == "sales"
                    else ""
                )
            ),
        }
    )
    return result


def _bar(
    title: str,
    categories: list[str],
    values: list[float | None],
    series_name: str,
    unit: str,
) -> dict[str, Any] | None:
    if not categories or any(value is None for value in values):
        return None
    return {
        "type": "bar",
        "title": title,
        "categories": categories,
        "series": [{"name": series_name, "data": [float(v) for v in values]}],
        "unit": unit,
    }


def _gross_margin(question: str, role: str) -> dict[str, Any]:
    intent = "gross_margin"
    result = _base_result(question, role, intent)
    start, end, label, year = _period(question)
    grouped = any(word in question for word in ("产品线", "业务线", "各线", "分线"))
    conn = _connect()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT business_line, SUM(revenue), SUM(direct_cost), SUM(gross_profit)
                FROM revenue_monthly
                WHERE month BETWEEN %s AND %s
                GROUP BY business_line
                ORDER BY SUM(revenue) DESC
                """,
                (start, end),
            )
            raw_rows = cur.fetchall()
    finally:
        conn.close()
    detail = [row for row in raw_rows if row[0] != "合计"]
    total_row = next((row for row in raw_rows if row[0] == "合计"), None)
    if total_row is None and detail:
        total_row = (
            "合计",
            sum(row[1] for row in detail),
            sum(row[2] for row in detail),
            sum(row[3] for row in detail),
        )
    title = f"{label} 分业务线毛利率" if grouped else f"{label} 毛利率"
    table_rows: list[list[Any]] = []
    categories: list[str] = []
    margin_values: list[float | None] = []
    rows: list[dict[str, Any]] = []

    def add_row(line: str, revenue: Any, cost: Any, profit: Any) -> None:
        margin = _pct(profit, revenue, 1)
        rows.append(
            {
                "业务线": line,
                "营业收入(万元)": _num(float(revenue) / 10000),
                "毛利(万元)": _num(float(profit) / 10000),
                "毛利率(%)": margin,
            }
        )
        table_rows.append(
            [
                line,
                _num(float(revenue) / 10000),
                _num(float(profit) / 10000),
                margin,
            ]
        )
        if grouped and line != "合计":
            categories.append(line)
            margin_values.append(margin)

    if grouped:
        for row in detail:
            add_row(*row)
    if total_row:
        add_row(*total_row)
    total_margin = _pct(total_row[3], total_row[1], 1) if total_row else None
    table = {
        "title": title,
        "columns": ["业务线", "营业收入（万元）", "毛利（万元）", "毛利率（%）"],
        "rows": table_rows,
    }
    chart = _bar(title, categories, margin_values, "毛利率", "%") if grouped else None
    result.update(
        {
            "period": label,
            "entities": [{"name": label, "label": "时间", "how": "exact"}],
            "rows": rows,
            "columns": table["columns"],
            "table": table,
            "chart": chart,
            "n": len(rows),
            "total": total_margin,
            "note": (
                f"{label} 按 revenue_monthly 汇总，不含成本明细口径；毛利率 = 毛利 / 营业收入，"
                "毛利率以百分比展示；明细与合计都按原始金额计算后四舍五入。"
            ),
        }
    )
    return result


def _budget_execution(question: str, role: str) -> dict[str, Any]:
    intent = "budget_execution"
    result = _base_result(question, role, intent)
    year = _year_of(question)
    quarter = _quarter_of(question)
    conn = _connect()
    try:
        with conn.cursor() as cur:
            if quarter:
                scope = f"{year}Q{quarter}"
                cur.execute(
                    """
                    SELECT department, SUM(budget_amount), SUM(actual_amount)
                    FROM budget
                    WHERE quarter = %s
                    GROUP BY department
                    ORDER BY SUM(actual_amount) / NULLIF(SUM(budget_amount), 0) DESC NULLS LAST
                    """,
                    (scope,),
                )
                label = f"{year} Q{quarter}"
            else:
                scope = f"{year}Q%"
                cur.execute(
                    """
                    SELECT department, SUM(budget_amount), SUM(actual_amount)
                    FROM budget
                    WHERE quarter LIKE %s
                    GROUP BY department
                    ORDER BY SUM(actual_amount) / NULLIF(SUM(budget_amount), 0) DESC NULLS LAST
                    """,
                    (scope,),
                )
                label = f"{year} 年"
            raw_rows = cur.fetchall()
    finally:
        conn.close()
    title = f"{label} 各部门预算执行"
    rows: list[dict[str, Any]] = []
    table_rows: list[list[Any]] = []
    categories: list[str] = []
    rates: list[float | None] = []
    total_budget = 0.0
    total_actual = 0.0
    for department, budget, actual in raw_rows:
        rate = _pct(actual, budget, 1)
        budget_wan = _num(float(budget) / 10000)
        actual_wan = _num(float(actual) / 10000)
        total_budget += float(budget)
        total_actual += float(actual)
        rows.append(
            {
                "部门": department,
                "预算(万元)": budget_wan,
                "实际(万元)": actual_wan,
                "执行率(%)": rate,
            }
        )
        table_rows.append([department, budget_wan, actual_wan, rate])
        categories.append(department)
        rates.append(rate)
    total_rate = _pct(total_actual, total_budget, 1)
    if rows:
        table_rows.append(
            [
                "合计",
                _num(total_budget / 10000),
                _num(total_actual / 10000),
                total_rate,
            ]
        )
    table = {
        "title": title,
        "columns": ["部门", "预算（万元）", "实际（万元）", "执行率（%）"],
        "rows": table_rows,
    }
    month_match = re.search(r"(\d{1,2})\s*月", question)
    month_note = (
        f"问题提到 {month_match.group(1)} 月，预算表按季度汇总，这里返回包含该月的季度。"
        if month_match and quarter
        else ""
    )
    result.update(
        {
            "period": label,
            "entities": [{"name": label, "label": "时间", "how": "exact"}],
            "rows": rows,
            "columns": table["columns"],
            "table": table,
            "chart": _bar(title, categories, rates, "执行率", "%") if rows else None,
            "n": len(rows),
            "total": total_rate,
            "note": (
                f"按 budget 表 {label} 按部门汇总；执行率 = actual_amount / budget_amount；"
                f"{month_note}"
            ).strip(),
        }
    )
    return result


def _api_usage(question: str, role: str) -> dict[str, Any]:
    intent = "api_usage"
    result = _base_result(question, role, intent)
    start, end, label, year = _period(question)
    conn = _connect()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT COALESCE(SUM(requests), 0),
                       COALESCE(SUM(tokens_in + tokens_out), 0),
                       COALESCE(SUM(error_count), 0)
                FROM api_usage_daily
                WHERE to_char(date, 'YYYY-MM') BETWEEN %s AND %s
                """,
                (start, end),
            )
            requests, tokens, errors = cur.fetchone()
    finally:
        conn.close()
    requests_i = int(requests or 0)
    tokens_i = int(tokens or 0)
    errors_i = int(errors or 0)
    title = f"{label} API 用量与错误率"
    rows: list[dict[str, Any]] = []
    table = None
    if requests_i > 0:
        rate = _pct(errors_i, requests_i, 2)
        rows.append(
            {
                "请求数": requests_i,
                "Token数": tokens_i,
                "错误数": errors_i,
                "错误率(%)": rate,
            }
        )
        table = {
            "title": title,
            "columns": ["请求数", "Token 数", "错误数", "错误率（%）"],
            "rows": [[requests_i, tokens_i, errors_i, rate]],
        }
    result.update(
        {
            "period": label,
            "entities": [{"name": label, "label": "时间", "how": "exact"}],
            "rows": rows,
            "columns": ["请求数", "Token 数", "错误数", "错误率（%）"],
            "table": table,
            "chart": None,
            "n": len(rows),
            "note": (
                f"{label} 按 api_usage_daily 汇总；错误率 = error_count / requests，"
                "Token 数 = tokens_in + tokens_out。"
                if requests_i > 0
                else f"{label} 在 api_usage_daily 中没有记录。"
            ),
        }
    )
    return result


def _gpu_utilization(question: str, role: str) -> dict[str, Any]:
    intent = "gpu_utilization"
    result = _base_result(question, role, intent)
    start, end, label, year = _period(question)
    conn = _connect()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT cluster_id, SUM(card_hours), SUM(utilized_hours)
                FROM gpu_usage_daily
                WHERE to_char(date, 'YYYY-MM') BETWEEN %s AND %s
                GROUP BY cluster_id
                ORDER BY SUM(utilized_hours) / NULLIF(SUM(card_hours), 0) DESC NULLS LAST
                """,
                (start, end),
            )
            raw_rows = cur.fetchall()
    finally:
        conn.close()
    title = f"{label} 分集群 GPU 利用率"
    rows: list[dict[str, Any]] = []
    table_rows: list[list[Any]] = []
    categories: list[str] = []
    rates: list[float | None] = []
    total_card_hours = 0.0
    total_utilized = 0.0
    for cluster_id, card_hours, utilized_hours in raw_rows:
        rate = _pct(utilized_hours, card_hours, 1)
        card_wan = _num(float(card_hours), 1)
        utilized_wan = _num(float(utilized_hours), 1)
        total_card_hours += float(card_hours)
        total_utilized += float(utilized_hours)
        rows.append(
            {
                "集群": cluster_id,
                "卡时": card_wan,
                "利用卡时": utilized_wan,
                "利用率(%)": rate,
            }
        )
        table_rows.append([cluster_id, card_wan, utilized_wan, rate])
        categories.append(cluster_id)
        rates.append(rate)
    total_rate = _pct(total_utilized, total_card_hours, 1)
    if rows:
        table_rows.append(
            ["合计", _num(total_card_hours, 1), _num(total_utilized, 1), total_rate]
        )
    table = {
        "title": title,
        "columns": ["集群", "卡时", "利用卡时", "利用率（%）"],
        "rows": table_rows,
    }
    result.update(
        {
            "period": label,
            "entities": [{"name": label, "label": "时间", "how": "exact"}],
            "rows": rows,
            "columns": table["columns"],
            "table": table,
            "chart": _bar(title, categories, rates, "利用率", "%") if rows else None,
            "n": len(rows),
            "total": total_rate if rows else None,
            "note": (
                f"{label} 按 gpu_usage_daily 按集群汇总；利用率 = utilized_hours / card_hours。"
                if rows
                else f"{label} 在 gpu_usage_daily 中没有记录。"
            ),
        }
    )
    return result


def _compact(text: str) -> str:
    return re.sub(r"\s+", "", text or "")


def _product_line_customers(question: str, role: str) -> dict[str, Any]:
    """产品线/业务线服务的客户名单（按 contract.product_line 聚合）。

    图谱没有产品线→客户边，但合同/订单表有 product_line 文本列；
    业务线名（如“解决方案”）先按 business_line_mapping 映射到产品线。
    """
    intent = "product_line_customers"
    result = _base_result(question, role, intent)
    conn = _connect()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT name FROM product_line ORDER BY length(name) DESC")
            pl_names = [str(row[0]) for row in cur.fetchall() if row[0]]
            cur.execute(
                "SELECT product_line, business_line FROM business_line_mapping"
            )
            mapping = [(str(a), str(b)) for a, b in cur.fetchall() if a and b]
    finally:
        conn.close()

    q = (question or "").strip()
    q_compact = _compact(q)
    matched_pl = sorted(
        [name for name in pl_names if _compact(name) in q_compact],
        key=len,
        reverse=True,
    )
    business_lines = sorted({b for _, b in mapping}, key=len, reverse=True)
    matched_bl = [
        name for name in business_lines
        if name in q or _compact(name) in q_compact
    ]
    if matched_pl:
        kind = "产品线"
        target = matched_pl[0]
        product_lines = [target]
    elif matched_bl:
        kind = "业务线"
        target = matched_bl[0]
        product_lines = sorted({pl for pl, bl in mapping if bl == target})
    else:
        available = "、".join(pl_names) or "无"
        result.update(
            {
                "error": "unsupported",
                "note": (
                    f"没认出具体产品线或业务线名称。可用产品线：{available}；"
                    "业务线：大模型API / GPU算力 / Agent平台 / 解决方案。"
                ),
            }
        )
        return result

    conn = _connect()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT customer_name, COUNT(*) AS n, COALESCE(SUM(total_amount), 0) AS amt
                FROM contract
                WHERE product_line = ANY(%s)
                GROUP BY customer_name
                ORDER BY amt DESC, customer_name
                """,
                (product_lines,),
            )
            raw_rows = cur.fetchall()
            cur.execute(
                "SELECT DISTINCT product_line FROM contract WHERE product_line = ANY(%s) ORDER BY 1",
                (product_lines,),
            )
            active_contract_pls = [str(row[0]) for row in cur.fetchall() if row[0]]
            cur.execute(
                'SELECT DISTINCT product_line FROM "order" WHERE product_line = ANY(%s) ORDER BY 1',
                (product_lines,),
            )
            active_order_pls = [str(row[0]) for row in cur.fetchall() if row[0]]
    finally:
        conn.close()

    rows = [
        {
            "客户": customer,
            "合同数": int(count or 0),
            "合同金额(万元)": _num(float(amount or 0) / 10000),
        }
        for customer, count, amount in raw_rows
    ]
    total_contracts = sum(row["合同数"] for row in rows)
    total_amount = _num(sum(float(amount or 0) for _, _, amount in raw_rows) / 10000)
    title = f"{target}{kind}服务的客户"
    table = {
        "title": title,
        "columns": ["客户", "合同数", "合同金额（万元）"],
        "rows": [[row["客户"], row["合同数"], row["合同金额(万元)"]] for row in rows],
    }
    chart = _bar(
        title,
        [row["客户"] for row in rows[:15]],
        [row["合同金额(万元)"] for row in rows[:15]],
        "合同金额",
        "万元",
    )
    if chart:
        chart["horizontal"] = True
    note_parts = [
        f"按 contract.product_line 统计{kind}「{target}」服务的客户："
        f"{len(rows)} 家、{total_contracts} 份合同、合计 {total_amount} 万元（按合同金额降序）。"
    ]
    if kind == "业务线":
        note_parts.append(
            f"业务线映射自 business_line_mapping：{target} → {'、'.join(product_lines)}。"
        )
    note_parts.append(
        "其中合同表有记录的产品线："
        + ("、".join(active_contract_pls) if active_contract_pls else "无")
        + "；订单表有记录的产品线："
        + ("、".join(active_order_pls) if active_order_pls else "无")
        + "。"
    )
    result.update(
        {
            "entities": [
                {"name": target, "label": kind, "how": "exact"},
            ],
            "product_line": target,
            "mapped_product_lines": product_lines,
            "rows": rows,
            "columns": table["columns"],
            "table": table,
            "chart": chart,
            "n": len(rows),
            "total": total_amount,
            "note": "".join(note_parts),
        }
    )
    return result


def _sales_summary(
    question: str, role: str, employee_id: str
) -> dict[str, Any]:
    intent = "sales_summary"
    result = _base_result(question, role, intent)
    start, end, label, year = _period(question)
    owner = tables_v5.employee_name(employee_id)
    want_revenue = "营收" in question or "收入" in question
    want_receipt = "回款" in question or "收款" in question
    want_order = "订单金额" in question or "订单额" in question
    labels: list[str] = []
    values: list[float] = []
    rows: list[dict[str, Any]] = []
    conn = _connect()
    try:
        with conn.cursor() as cur:
            if want_revenue:
                cur.execute(
                    """
                    SELECT COALESCE(SUM(amount), 0)
                    FROM revenue_detail
                    WHERE month BETWEEN %s AND %s
                      AND customer_name IN (
                          SELECT customer_name FROM contract WHERE owner = %s
                          UNION SELECT target_name FROM customer_followup WHERE owner = %s
                      )
                    """,
                    (start, end, owner, owner),
                )
                value = _num(float(cur.fetchone()[0] or 0) / 10000)
                labels.append("本人营业收入")
                values.append(value)
            if want_order:
                cur.execute(
                    """
                    SELECT COALESCE(SUM(o.amount), 0)
                    FROM "order" o
                    JOIN contract c ON c.contract_id = o.contract_id
                    WHERE c.owner = %s
                      AND to_char(o.order_date, 'YYYY-MM') BETWEEN %s AND %s
                    """,
                    (owner, start, end),
                )
                value = _num(float(cur.fetchone()[0] or 0) / 10000)
                labels.append("本人订单金额")
                values.append(value)
            if want_receipt:
                cur.execute(
                    """
                    SELECT COALESCE(SUM(r.amount), 0),
                           COALESCE(SUM(CASE WHEN r.status = '逾期' THEN r.amount ELSE 0 END), 0)
                    FROM receipt r
                    JOIN invoice i ON i.invoice_id = r.invoice_id
                    JOIN "order" o ON o.order_id = i.order_id
                    JOIN contract c ON c.contract_id = o.contract_id
                    WHERE c.owner = %s
                      AND to_char(r.received, 'YYYY-MM') BETWEEN %s AND %s
                    """,
                    (owner, start, end),
                )
                receipt, overdue = cur.fetchone()
                labels.extend(["本人回款金额", "本人逾期回款金额"])
                values.extend(
                    [
                        _num(float(receipt or 0) / 10000),
                        _num(float(overdue or 0) / 10000),
                    ]
                )
    finally:
        conn.close()
    rows = [
        {"指标": label_name, "金额(万元)": value}
        for label_name, value in zip(labels, values)
    ]
    title = f"{label} 销售本人经营金额"
    table = {
        "title": title,
        "columns": ["指标", "金额（万元）"],
        "rows": [[label_name, value] for label_name, value in zip(labels, values)],
    }
    result.update(
        {
            "period": label,
            "entities": [{"name": label, "label": "时间", "how": "exact"}],
            "rows": rows,
            "columns": ["指标", "金额（万元）"],
            "table": table,
            "chart": _bar(title, labels, values, "金额", "万元"),
            "n": len(rows),
            "note": (
                f"{label} 仅统计登录销售个人账号的本人名下范围；营业收入按 revenue_detail 客户归集，"
                "订单按 order_date，回款按 receipt.received，回款逾期取 receipt.status='逾期'。"
            ),
        }
    )
    return result


def _run_intent(
    intent: str,
    q: str,
    role: str,
    detected: dict[str, Any],
    employee_id: str = "",
) -> dict[str, Any]:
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
    if role == "sales" and intent in {
        "top_customers",
        "contract_status",
        "sales_summary",
    } and not employee_id:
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
            "note": "销售指标需要个人账号绑定的 employee_id；角色演示账号没有本人范围。",
        }
    try:
        if intent == "revenue_by_line":
            return _revenue_by_line(q, role)
        if intent == "top_customers":
            return _top_customers(
                q,
                role,
                int(detected.get("limit") or 5),
                employee_id=employee_id,
            )
        if intent == "headcount":
            return _headcount(q, role, detected.get("group_by"))
        if intent == "contract_status":
            return _contract_status(q, role, employee_id=employee_id)
        if intent == "sales_summary":
            return _sales_summary(q, role, employee_id)
        if intent == "gross_margin":
            return _gross_margin(q, role)
        if intent == "budget_execution":
            return _budget_execution(q, role)
        if intent == "product_line_customers":
            return _product_line_customers(q, role)
        if intent == "api_usage":
            return _api_usage(q, role)
        return _gpu_utilization(q, role)
    except PermissionError as exc:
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
            "note": str(exc),
        }


def ask(question: str, role: str, employee_id: str = "") -> dict[str, Any]:
    q = (question or "").strip()
    detected = detect_intent(q)
    intent = detected.get("intent")
    if not intent:
        supported = "、".join(supported_for(role)) or "无"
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
                f"当前角色可用的 ask 指标：{supported}。"
                "其他问题请用 search_docs / ask_kg。"
            ),
        }
    return _run_intent(intent, q, role, detected, employee_id=employee_id)


def ask_metric(
    metric: str, question: str, role: str, employee_id: str = ""
) -> dict[str, Any]:
    """verify 等工具按指定指标重算，不依赖问句里的关键词判断意图。"""
    q = (question or "").strip()
    intent = resolve_metric(metric)
    if not intent:
        supported = "、".join(supported_for(role)) or "无"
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
                f"没有这个指标：{metric}。当前角色可用的 ask 指标：{supported}。"
            ),
        }
    detected = detect_intent(q)
    detected["intent"] = intent
    return _run_intent(intent, q, role, detected, employee_id=employee_id)
