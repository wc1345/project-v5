# -*- coding: utf-8 -*-
"""V5 通用语义查询（semantic_query）与受控多跳关联查询（link_query）。

semantic_query：按“指标 + 维度 + 期间 + 过滤”查询白名单指标定义，
自动套用角色表白名单、字段脱敏和销售本人行级范围；不接受 SQL。
link_query：读取 data/v5/schema/schema.json 的声明/候选外键，按 1–5 跳
单链路做受控 JOIN；链路里的每张表都必须在当前角色可查表白名单内。
"""
from __future__ import annotations

import calendar
import datetime as dt
import json
import re
from collections import deque
from decimal import Decimal
from typing import Any, Callable

import psycopg2
from psycopg2 import sql

from . import graph_v5, tables_v5
from .policy import ROOT

_SCHEMA: dict[str, Any] | None = None
_EDGES: list[dict[str, Any]] | None = None
_TABLE_ALIASES: dict[str, str] | None = None


def _connect():
    return psycopg2.connect(**tables_v5.DB_KW)


def _schema() -> dict[str, Any]:
    global _SCHEMA
    if _SCHEMA is None:
        _SCHEMA = json.loads(
            (ROOT / "data" / "v5" / "schema" / "schema.json").read_text(encoding="utf-8")
        )
    return _SCHEMA


def _jsonable(value: Any) -> Any:
    if isinstance(value, Decimal):
        if value == value.to_integral_value():
            return int(value)
        return float(value)
    if isinstance(value, (dt.date, dt.datetime)):
        return value.isoformat()
    return value


def _col(alias: str, name: str) -> sql.Composable:
    return sql.SQL("{}.{}").format(sql.Identifier(alias), sql.Identifier(name))


def _visible_map(role: str, table: str) -> dict[str, str]:
    """表可见列：列名 → 类型；被脱敏的列不在这里。"""
    denied = set(tables_v5.redacted_columns(role, table))
    return {
        col["name"]: col["type"]
        for col in tables_v5._columns(table)
        if col["name"] not in denied
    }


def _method_error(
    tool: str, role: str, message: str, error: str = "invalid_request"
) -> dict[str, Any]:
    return {
        "tool": tool,
        "role": role,
        "error": error,
        "entities": [],
        "rows": [],
        "columns": [],
        "table": None,
        "chart": None,
        "n": 0,
        "note": message,
    }


# ===================== 通用：过滤条件 =====================
_FILTER_OPS = {
    "eq": "=",
    "ne": "<>",
    "gt": ">",
    "gte": ">=",
    "lt": "<",
    "lte": "<=",
    "like": "LIKE",
    "not_like": "NOT LIKE",
}


def _iter_filters(filters: Any) -> list[tuple[str, Any]]:
    if filters is None or filters == {} or filters == []:
        return []
    if isinstance(filters, dict):
        if "column" in filters and ("value" in filters or "op" in filters):
            return [(str(filters.get("column") or ""), filters)]
        return [(str(key), value) for key, value in filters.items()]
    if isinstance(filters, (list, tuple)):
        out: list[tuple[str, Any]] = []
        for item in filters:
            if not isinstance(item, dict):
                raise ValueError("filters 的每一项必须是对象")
            if "column" in item:
                out.append((str(item.get("column") or ""), item))
            else:
                for key, value in item.items():
                    out.append((str(key), value))
        return out
    raise ValueError("filters 必须是对象或对象数组")


def _compile_filters(
    filters: Any,
    resolver: Callable[[str], tuple[str, str]],
) -> tuple[list[sql.Composable], list[Any]]:
    parts: list[sql.Composable] = []
    params: list[Any] = []
    for raw_column, spec in _iter_filters(filters):
        column = (raw_column or "").strip()
        if not column:
            raise ValueError("filters 里有空列名")
        alias, col_name = resolver(column)
        col_sql = _col(alias, col_name)
        if isinstance(spec, dict) and ("op" in spec or "value" in spec):
            op = str(spec.get("op") or "eq").strip().lower()
            value = spec.get("value")
        else:
            op = "eq"
            value = spec
        if op in _FILTER_OPS:
            if value is None:
                parts.append(
                    col_sql + sql.SQL(" IS NOT NULL" if op == "ne" else " IS NULL")
                )
                continue
            if op == "like" and isinstance(value, str) and "%" not in value and "_" not in value:
                value = f"%{value}%"
            parts.append(col_sql + sql.SQL(" " + _FILTER_OPS[op] + " %s"))
            params.append(value)
        elif op in {"in", "not_in"}:
            if not isinstance(value, (list, tuple)):
                raise ValueError(f"filters 的 {op} 需要数组值")
            vals = list(value)
            if not vals:
                parts.append(sql.SQL("FALSE" if op == "in" else "TRUE"))
                continue
            marks = sql.SQL(", ").join(sql.Placeholder() for _ in vals)
            parts.append(col_sql + sql.SQL(f" {'IN' if op == 'in' else 'NOT IN'} (") + marks + sql.SQL(")"))
            params.extend(vals)
        elif op == "between":
            if not isinstance(value, (list, tuple)) or len(value) != 2:
                raise ValueError("filters 的 between 需要 [起, 止] 两个值")
            parts.append(col_sql + sql.SQL(" BETWEEN %s AND %s"))
            params.extend([value[0], value[1]])
        elif op in {"is_null", "not_null"}:
            parts.append(col_sql + sql.SQL(" IS NULL" if op == "is_null" else " IS NOT NULL"))
        else:
            raise ValueError(f"filters 不支持操作符：{op}")
    return parts, params


# ===================== 通用：期间 =====================
_QUARTER_CN = {"一": 1, "二": 2, "三": 3, "四": 4}


def _month_bounds(year: int, month: int) -> tuple[str, str]:
    if not 1 <= month <= 12:
        raise ValueError(f"月份不合法：{month}")
    return f"{year:04d}-{month:02d}", f"{year:04d}-{month:02d}"


def _quarter_label(year: int, quarter: int) -> str:
    return f"{year:04d}Q{quarter}"


def _quarter_of_month(month_text: str) -> str:
    year, month = month_text.split("-")
    return f"{year}Q{(int(month) - 1) // 3 + 1}"


def _parse_period(period: str | None) -> tuple[str, str, str] | None:
    """把期间文本解析成 (起月 YYYY-MM, 止月 YYYY-MM, 标签)；空表示不限。"""
    raw = (period or "").strip()
    if not raw or raw in {"全部", "全部期间", "所有", "所有期间", "全期间", "不限"}:
        return None
    compact = re.sub(r"\s+", "", raw)
    today = dt.date.today()

    # 相对期间
    if any(word in compact for word in ("上个月", "上月")):
        year, month = today.year, today.month - 1
        if month == 0:
            year, month = year - 1, 12
        start, end = _month_bounds(year, month)
        return start, end, raw
    if any(word in compact for word in ("本月", "这个月", "当月")):
        start, end = _month_bounds(today.year, today.month)
        return start, end, raw
    if "去年" in compact and not re.search(r"20\d{2}", compact):
        compact = compact.replace("去年", f"{today.year - 1}年")
    elif "今年" in compact and not re.search(r"20\d{2}", compact):
        compact = compact.replace("今年", f"{today.year}年")

    # 区间
    match = re.fullmatch(
        r"(20\d{2})年?(?:[-/]?(\d{1,2})月?)?(?:~|～|至|到|—|\.\.)(?:(20\d{2})年?)?(?:[-/]?(\d{1,2})月?)?",
        compact,
    )
    if match:
        y1, m1, y2, m2 = match.groups()
        y2 = y2 or y1
        sm = int(m1 or 1)
        em = int(m2 or 12)
        start, _ = _month_bounds(int(y1), sm)
        _, end = _month_bounds(int(y2), em)
        if start > end:
            raise ValueError("期间起止顺序不对")
        return start, end, raw

    # 季度
    match = re.search(r"(20\d{2})年?(?:Q|q)([1-4])", compact)
    if not match:
        match = re.search(r"(20\d{2})年?第?([一二三四1-4])季度", compact)
    if match:
        year = int(match.group(1))
        token = match.group(2)
        quarter = _QUARTER_CN.get(token) or int(token)
        start_month = (quarter - 1) * 3 + 1
        end_month = start_month + 2
        return (
            f"{year:04d}-{start_month:02d}",
            f"{year:04d}-{end_month:02d}",
            raw,
        )

    # 半年
    match = re.search(r"(20\d{2})年?(上|下)半年", compact)
    if match:
        year = int(match.group(1))
        if match.group(2) == "上":
            return f"{year:04d}-01", f"{year:04d}-06", raw
        return f"{year:04d}-07", f"{year:04d}-12", raw

    # 月份：2026-11 / 2026/11 / 2026年11月
    match = re.search(r"(20\d{2})[年\-/](\d{1,2})月?", compact)
    if match:
        start, end = _month_bounds(int(match.group(1)), int(match.group(2)))
        return start, end, raw

    # 年份
    match = re.fullmatch(r"(20\d{2})年?", compact)
    if match:
        year = int(match.group(1))
        return f"{year:04d}-01", f"{year:04d}-12", raw

    raise ValueError(
        f"期间写法看不懂：{raw}；支持 2026、2026 Q3、2026-11、2026年11月、2026-01~2026-06"
    )


def _period_sql(
    date_spec: tuple[str, str] | None,
    bounds: tuple[str, str, str] | None,
    alias: str,
) -> tuple[list[sql.Composable], list[Any]]:
    if not bounds:
        return [], []
    if not date_spec:
        raise ValueError("该指标没有日期/月份字段，不能按期间过滤")
    column, kind = date_spec
    start_month, end_month, _ = bounds
    if kind == "month":
        return [ _col(alias, column) + sql.SQL(" BETWEEN %s AND %s") ], [start_month, end_month]
    if kind == "date":
        expr = sql.SQL("to_char(({})::date, 'YYYY-MM')").format(_col(alias, column))
        return [expr + sql.SQL(" BETWEEN %s AND %s")], [start_month, end_month]
    if kind == "quarter":
        return [
            _col(alias, column) + sql.SQL(" BETWEEN %s AND %s")
        ], [_quarter_of_month(start_month), _quarter_of_month(end_month)]
    raise ValueError(f"未知日期类型：{kind}")


def _time_dim_sql(
    date_spec: tuple[str, str] | None, alias: str, unit: str
) -> tuple[sql.Composable, str]:
    if not date_spec:
        raise ValueError("该指标没有时间字段，不能按月/季度分组")
    column, kind = date_spec
    if unit == "month":
        if kind == "month":
            return _col(alias, column), "月份"
        if kind == "date":
            return (
                sql.SQL("to_char(({})::date, 'YYYY-MM')").format(_col(alias, column)),
                "月份",
            )
        raise ValueError("按季度表不能按月分组，请用 季度 维度")
    if kind == "quarter":
        return _col(alias, column), "季度"
    if kind == "date":
        return (
            sql.SQL("to_char(({})::date, 'YYYY') || 'Q' || to_char(({})::date, 'Q')").format(
                _col(alias, column), _col(alias, column)
            ),
            "季度",
        )
    # month 文本：YYYY-MM → YYYYQn
    return (
        sql.SQL("substring({} from 1 for 4) || 'Q' || cast(cast(floor((cast(substring({} from 6 for 2) as int) - 1) / 3) + 1 as int) as text)").format(
            _col(alias, column), _col(alias, column)
        ),
        "季度",
    )


# ===================== semantic_query =====================
_METRICS: dict[str, dict[str, Any]] = {
    "contract_amount": {
        "title": "合同金额",
        "aliases": ["合同总额", "合同总金额"],
        "table": "contract",
        "measure": {"op": "sum", "column": "total_amount", "scale": 0.0001},
        "unit": "万元",
        "value_label": "合同金额",
        "date": ("sign_date", "date"),
        "dims": {
            "客户": "customer_name",
            "产品线": "product_line",
            "状态": "status",
            "类型": "type",
            "负责人": "owner",
            "合同编号": "contract_id",
        },
    },
    "contract_count": {
        "title": "合同数",
        "aliases": ["合同份数", "合同数量"],
        "table": "contract",
        "measure": {"op": "count"},
        "unit": "份",
        "value_label": "合同数",
        "date": ("sign_date", "date"),
        "dims": {
            "客户": "customer_name",
            "产品线": "product_line",
            "状态": "status",
            "类型": "type",
            "负责人": "owner",
        },
    },
    "order_amount": {
        "title": "订单金额",
        "aliases": ["订单总额"],
        "table": "order",
        "measure": {"op": "sum", "column": "amount", "scale": 0.0001},
        "unit": "万元",
        "value_label": "订单金额",
        "date": ("order_date", "date"),
        "dims": {
            "客户": "customer_name",
            "产品线": "product_line",
            "状态": "status",
            "合同": "contract_id",
        },
    },
    "order_count": {
        "title": "订单数",
        "aliases": ["订单数量", "订单笔数"],
        "table": "order",
        "measure": {"op": "count"},
        "unit": "笔",
        "value_label": "订单数",
        "date": ("order_date", "date"),
        "dims": {
            "客户": "customer_name",
            "产品线": "product_line",
            "状态": "status",
            "合同": "contract_id",
        },
    },
    "invoice_amount": {
        "title": "开票金额",
        "aliases": ["发票金额"],
        "table": "invoice",
        "measure": {"op": "sum", "column": "amount", "scale": 0.0001},
        "unit": "万元",
        "value_label": "开票金额",
        "date": ("issued", "date"),
        "dims": {
            "客户": "customer_name",
            "状态": "status",
            "开票阶段": "billing_stage",
            "来源": "source",
            "订单": "order_id",
        },
    },
    "receipt_amount": {
        "title": "回款金额",
        "aliases": ["回款", "收款金额"],
        "table": "receipt",
        "measure": {"op": "sum", "column": "amount", "scale": 0.0001},
        "unit": "万元",
        "value_label": "回款金额",
        "date": ("received", "date"),
        "dims": {
            "客户": "customer_name",
            "状态": "status",
            "发票": "invoice_id",
            "分期": "installment",
        },
    },
    "receipt_count": {
        "title": "回款笔数",
        "aliases": ["回款数"],
        "table": "receipt",
        "measure": {"op": "count"},
        "unit": "笔",
        "value_label": "回款笔数",
        "date": ("received", "date"),
        "dims": {
            "客户": "customer_name",
            "状态": "status",
            "发票": "invoice_id",
            "分期": "installment",
        },
    },
    "receipt_overdue_rate": {
        "title": "回款逾期金额占比",
        "aliases": ["回款逾期率", "逾期回款占比"],
        "table": "receipt",
        "measure": {
            "op": "ratio",
            "num": {
                "op": "sum_cond",
                "column": "amount",
                "cond_column": "status",
                "cond_value": "逾期",
            },
            "den": {"op": "sum", "column": "amount"},
            "scale": 100,
        },
        "unit": "%",
        "value_label": "逾期金额占比",
        "digits": 1,
        "date": ("received", "date"),
        "dims": {
            "客户": "customer_name",
            "分期": "installment",
        },
    },
    "refund_amount": {
        "title": "退款金额",
        "aliases": ["退款"],
        "table": "refund",
        "measure": {"op": "sum", "column": "amount", "scale": 0.0001},
        "unit": "万元",
        "value_label": "退款金额",
        "date": ("refund_date", "date"),
        "dims": {"客户": "customer_name", "状态": "status", "原因": "reason"},
    },
    "revenue_amount": {
        "title": "营业收入（明细口径）",
        "aliases": ["营收", "收入"],
        "table": "revenue_detail",
        "measure": {"op": "sum", "column": "amount", "scale": 0.0001},
        "unit": "万元",
        "value_label": "营业收入",
        "date": ("month", "month"),
        "dims": {"客户": "customer_name", "业务线": "business_line"},
    },
    "gross_margin": {
        "title": "毛利率",
        "aliases": ["毛利"],
        "table": "revenue_monthly",
        "measure": {
            "op": "ratio",
            "num": {"op": "sum", "column": "gross_profit"},
            "den": {"op": "sum", "column": "revenue"},
            "scale": 100,
        },
        "unit": "%",
        "value_label": "毛利率",
        "digits": 1,
        "date": ("month", "month"),
        "dims": {"业务线": "business_line"},
        "fixed": [("business_line", "<>", "合计")],
    },
    "headcount": {
        "title": "在职人数",
        "aliases": ["在职员工人数", "员工人数"],
        "table": "employee",
        "measure": {"op": "count", "scale": 1},
        "unit": "人",
        "value_label": "在职人数",
        "date": None,
        "dims": {
            "部门": "department",
            "小组": "team_id",
            "职级": "level",
            "职位": "position",
            "职族": "job_family",
        },
        "fixed": [("status", "=", "在职")],
    },
    "budget_execution": {
        "title": "预算执行率",
        "aliases": ["预算执行", "预算使用率"],
        "table": "budget",
        "measure": {
            "op": "ratio",
            "num": {"op": "sum", "column": "actual_amount"},
            "den": {"op": "sum", "column": "budget_amount"},
            "scale": 100,
        },
        "unit": "%",
        "value_label": "预算执行率",
        "digits": 1,
        "date": ("quarter", "quarter"),
        "dims": {"部门": "department"},
    },
    "budget_amount": {
        "title": "预算金额",
        "aliases": ["预算总额"],
        "table": "budget",
        "measure": {"op": "sum", "column": "budget_amount", "scale": 0.0001},
        "unit": "万元",
        "value_label": "预算金额",
        "date": ("quarter", "quarter"),
        "dims": {"部门": "department"},
    },
    "api_requests": {
        "title": "API 请求数",
        "aliases": ["API 调用量", "API 调用次数"],
        "table": "api_usage_daily",
        "measure": {"op": "sum", "column": "requests"},
        "unit": "次",
        "value_label": "请求数",
        "digits": 0,
        "date": ("date", "date"),
        "dims": {"租户": "tenant_id", "模型": "model_name", "计费模式": "billing_mode"},
    },
    "api_tokens": {
        "title": "API Token 数",
        "aliases": ["Token 消耗", "Token 数"],
        "table": "api_usage_daily",
        "measure": {"op": "sum_add", "columns": ["tokens_in", "tokens_out"]},
        "unit": "token",
        "value_label": "Token 数",
        "digits": 0,
        "date": ("date", "date"),
        "dims": {"租户": "tenant_id", "模型": "model_name", "计费模式": "billing_mode"},
    },
    "api_error_rate": {
        "title": "API 错误率",
        "aliases": ["API 失败率"],
        "table": "api_usage_daily",
        "measure": {
            "op": "ratio",
            "num": {"op": "sum", "column": "error_count"},
            "den": {"op": "sum", "column": "requests"},
            "scale": 100,
        },
        "unit": "%",
        "value_label": "错误率",
        "digits": 2,
        "date": ("date", "date"),
        "dims": {"租户": "tenant_id", "模型": "model_name", "计费模式": "billing_mode"},
    },
    "gpu_utilization": {
        "title": "GPU 利用率",
        "aliases": ["GPU 利用", "算力利用率"],
        "table": "gpu_usage_daily",
        "measure": {
            "op": "ratio",
            "num": {"op": "sum", "column": "utilized_hours"},
            "den": {"op": "sum", "column": "card_hours"},
            "scale": 100,
        },
        "unit": "%",
        "value_label": "GPU 利用率",
        "digits": 1,
        "date": ("date", "date"),
        "dims": {"集群": "cluster_id", "客户": "customer_name", "型号": "gpu_model"},
    },
    "gpu_card_hours": {
        "title": "GPU 卡时",
        "aliases": ["GPU 使用时长", "卡时"],
        "table": "gpu_usage_daily",
        "measure": {"op": "sum", "column": "card_hours"},
        "unit": "卡时",
        "value_label": "卡时",
        "digits": 1,
        "date": ("date", "date"),
        "dims": {"集群": "cluster_id", "客户": "customer_name", "型号": "gpu_model"},
    },
    "project_count": {
        "title": "项目数",
        "aliases": ["项目数量"],
        "table": "project",
        "measure": {"op": "count"},
        "unit": "个",
        "value_label": "项目数",
        "date": ("start", "date"),
        "dims": {
            "客户": "customer_name",
            "状态": "status",
            "产品": "product_name",
            "项目经理": "pm_name",
        },
    },
    "bug_count": {
        "title": "缺陷数",
        "aliases": ["Bug 数", "缺陷数量"],
        "table": "bug",
        "measure": {"op": "count"},
        "unit": "个",
        "value_label": "缺陷数",
        "date": ("found_date", "date"),
        "dims": {
            "项目": "project_id",
            "严重级别": "severity",
            "状态": "status",
            "负责人": "assignee",
        },
    },
    "customer_count": {
        "title": "服务客户数（合同去重）",
        "aliases": ["客户数", "合同客户数"],
        "table": "contract",
        "measure": {"op": "count_distinct", "column": "customer_name"},
        "unit": "家",
        "value_label": "客户数",
        "digits": 0,
        "date": ("sign_date", "date"),
        "dims": {"产品线": "product_line", "负责人": "owner"},
    },
}


def _metric_columns(measure: dict[str, Any]) -> set[str]:
    cols: set[str] = set()
    for key in ("column", "cond_column"):
        if measure.get(key):
            cols.add(str(measure[key]))
    for col in measure.get("columns") or []:
        cols.add(str(col))
    for key in ("num", "den"):
        if isinstance(measure.get(key), dict):
            cols |= _metric_columns(measure[key])
    return cols


def _agg_piece(spec: dict[str, Any], alias: str) -> sql.Composable:
    op = spec.get("op")
    scale = float(spec.get("scale", 1) or 1)
    if op == "count":
        expr = sql.SQL("COUNT(*)")
    elif op == "count_distinct":
        expr = sql.SQL("COUNT(DISTINCT {})").format(_col(alias, str(spec["column"])))
    elif op == "sum":
        expr = sql.SQL("SUM({})").format(_col(alias, str(spec["column"])))
    elif op == "avg":
        expr = sql.SQL("AVG({})").format(_col(alias, str(spec["column"])))
    elif op == "sum_add":
        add = sql.SQL(" + ").join(_col(alias, str(c)) for c in spec.get("columns") or [])
        expr = sql.SQL("SUM({})").format(add)
    elif op == "sum_cond":
        expr = sql.SQL("SUM(CASE WHEN {} = {} THEN {} ELSE 0 END)").format(
            _col(alias, str(spec["cond_column"])),
            sql.Literal(spec.get("cond_value")),
            _col(alias, str(spec["column"])),
        )
    else:
        raise ValueError(f"未知聚合方式：{op}")
    if scale != 1:
        expr = sql.SQL("({} * {})").format(expr, sql.Literal(scale))
    return expr


def _measure_sql(measure: dict[str, Any], alias: str) -> sql.Composable:
    if measure.get("op") == "ratio":
        num = _agg_piece({**(measure.get("num") or {}), "scale": 1}, alias)
        den = _agg_piece({**(measure.get("den") or {}), "scale": 1}, alias)
        scale = float(measure.get("scale", 100) or 100)
        return sql.SQL("({} / NULLIF({}, 0) * {})").format(num, den, sql.Literal(scale))
    return _agg_piece(measure, alias)


def _shape_number(value: Any, info: dict[str, Any]) -> Any:
    if value is None:
        return None
    number = float(value)
    if info.get("digits") is not None:
        digits = int(info["digits"])
    elif info.get("unit") in {"万元", "元"}:
        digits = 2
    elif info.get("unit") in {"份", "笔", "张", "人", "家", "个", "次", "token"}:
        digits = 0
    else:
        digits = 1
    return int(round(number)) if digits == 0 else round(number, digits)


def _resolve_metric_key(metric: str, role: str) -> str | None:
    text = (metric or "").strip()
    if not text:
        return None
    if text in _METRICS:
        return text
    low = text.lower()
    for key, info in _METRICS.items():
        if low == key.lower() or text == info["title"] or text in (info.get("aliases") or []):
            return key
    for key, info in _METRICS.items():
        if any(alias in text for alias in [info["title"], *(info.get("aliases") or [])]):
            return key
    return None


def resolve_metric_name(metric: str) -> str | None:
    """供 resolve_entity / 术语查询解析指标 key 或中文别名。"""
    return _resolve_metric_key(metric, "")


def metric_catalog(role: str | None = None) -> list[dict[str, Any]]:
    """返回语义指标目录（可按角色表权限过滤），供 describe / resolve_entity 使用。"""
    allowed = set(tables_v5.allowed_tables(role)) if role else None
    out: list[dict[str, Any]] = []
    for key, info in _METRICS.items():
        if allowed is not None and info["table"] not in allowed:
            continue
        out.append(
            {
                "key": key,
                "title": info["title"],
                "aliases": list(info.get("aliases") or []),
                "table": info["table"],
                "unit": info["unit"],
                "source": f"PG:v5.{info['table']}",
                "dimensions": list((info.get("dims") or {}).keys()),
                "has_date": bool(info.get("date")),
            }
        )
    return out


def _supported_metric_hint(role: str) -> str:
    allowed = set(tables_v5.allowed_tables(role))
    items = [
        f"{key}（{info['title']}）"
        for key, info in _METRICS.items()
        if info["table"] in allowed
    ]
    return "、".join(items) or "无"


def semantic_query(
    metric: str,
    role: str,
    period: str = "",
    dimension: str = "",
    filters: Any = None,
    limit: int = 20,
    employee_id: str = "",
) -> dict[str, Any]:
    key = _resolve_metric_key(metric, role)
    if not key:
        return _method_error(
            "semantic_query",
            role,
            f"没有这个指标：{metric}。可用语义指标：{_supported_metric_hint(role)}",
            "unsupported",
        )
    info = _METRICS[key]
    table = info["table"]
    base: dict[str, Any] = {
        "tool": "semantic_query",
        "role": role,
        "query": metric,
        "metric_key": key,
        "metric": info["title"],
        "title": info["title"],
        "source": f"PG:v5.{table}",
        "unit": info["unit"],
        "period": "",
        "dimensions": [],
        "filters": filters or {},
        "entities": [],
        "rows": [],
        "columns": [],
        "table": None,
        "chart": None,
        "n": 0,
        "total": None,
        "note": "",
    }
    if table not in tables_v5.allowed_tables(role):
        base.update(
            {
                "error": "denied",
                "note": f"当前角色 {role} 没有表 {table} 的查询权限，不能算 {info['title']}。",
            }
        )
        return base
    try:
        visible = _visible_map(role, table)
        denied_cols = set(tables_v5.redacted_columns(role, table))
        needed = _metric_columns(info["measure"])
        for col, _, _ in info.get("fixed") or []:
            needed.add(str(col))
        if needed & denied_cols:
            raise PermissionError(
                f"指标 {info['title']} 需要的字段（{'、'.join(sorted(needed & denied_cols))}）"
                f"在当前角色 {role} 下已脱敏"
            )
        missing = [col for col in needed if col not in visible]
        if missing:
            raise ValueError(f"指标定义引用了不存在的列：{'、'.join(missing)}")

        bounds = _parse_period(period)
        if bounds:
            base["period"] = bounds[2]
            base["entities"] = [{"name": bounds[2], "label": "时间", "how": "exact"}]
        else:
            base["period"] = "全部期间"

        aliases = {str(k): str(v) for k, v in (info.get("dims") or {}).items()}

        def resolve_filter(raw: str) -> tuple[str, str]:
            name = raw.strip()
            if "." in name:
                tname, cname = name.split(".", 1)
                if tname != table:
                    raise ValueError(f"指标 {key} 只查表 {table}，过滤条件不能指定 {tname}")
                name = cname
            name = aliases.get(name, name)
            if name in denied_cols:
                raise PermissionError(f"字段 {name} 在当前角色下已脱敏")
            if name not in visible:
                raise ValueError(f"表 {table} 没有列或别名：{raw}")
            return "t", name

        # 维度
        dim_defs: list[dict[str, Any]] = []
        if dimension:
            raw_dims = (
                dimension
                if isinstance(dimension, (list, tuple))
                else re.split(r"[,，、+/；;\s]+", str(dimension).strip())
            )
            for item in [str(x).strip() for x in raw_dims if str(x).strip()]:
                if item in {"月份", "月度", "按月", "month"}:
                    expr, label = _time_dim_sql(info.get("date"), "t", "month")
                    dim_defs.append({"expr": expr, "label": label, "time": True})
                    continue
                if item in {"季度", "quarter"}:
                    expr, label = _time_dim_sql(info.get("date"), "t", "quarter")
                    dim_defs.append({"expr": expr, "label": label, "time": True})
                    continue
                col = aliases.get(item, item)
                if col in denied_cols:
                    raise PermissionError(f"维度字段 {col} 在当前角色下已脱敏")
                if col not in visible:
                    allowed_dims = "、".join(aliases) or "无"
                    raise ValueError(
                        f"指标 {key} 不支持维度 {item}；可用维度：{allowed_dims}、月份/季度（有日期字段时）"
                    )
                dim_defs.append({"expr": _col("t", col), "label": item if item in aliases else col, "time": False})
        if len(dim_defs) > 2:
            raise ValueError("dimension 最多两个维度")

        where_parts: list[sql.Composable] = []
        params: list[Any] = []
        for col, op, value in info.get("fixed") or []:
            col_sql = _col("t", str(col))
            if op == "=":
                where_parts.append(col_sql + sql.SQL(" = ") + sql.Literal(value))
            elif op == "<>":
                where_parts.append(col_sql + sql.SQL(" <> ") + sql.Literal(value))
        p_parts, p_params = _period_sql(info.get("date"), bounds, "t")
        where_parts.extend(p_parts)
        params.extend(p_params)
        f_parts, f_params = _compile_filters(filters, resolve_filter)
        where_parts.extend(f_parts)
        params.extend(f_params)
        where_sql = (
            sql.SQL(" WHERE ") + sql.SQL(" AND ").join(where_parts) if where_parts else sql.SQL("")
        )

        agg_sql = _measure_sql(info["measure"], "t")
        limit = max(1, min(int(limit or 20), 100))
        if dim_defs:
            select_parts = [d["expr"] for d in dim_defs] + [agg_sql + sql.SQL(" AS ") + sql.Identifier("值")]
            query = (
                sql.SQL("SELECT ") + sql.SQL(", ").join(select_parts)
                + sql.SQL(" FROM {} AS {}").format(sql.Identifier(table), sql.Identifier("t"))
                + where_sql
                + sql.SQL(" GROUP BY ") + sql.SQL(", ").join(d["expr"] for d in dim_defs)
            )
            any_time = any(d["time"] for d in dim_defs)
            if any_time:
                query += sql.SQL(" ORDER BY ") + sql.SQL(", ").join(
                    sql.SQL("{} ASC").format(d["expr"]) for d in dim_defs
                )
            else:
                query += sql.SQL(" ORDER BY 2 DESC NULLS LAST")
            query += sql.SQL(" LIMIT %s")
        else:
            query = (
                sql.SQL("SELECT ") + agg_sql + sql.SQL(" AS ") + sql.Identifier("值")
                + sql.SQL(" FROM {} AS {}").format(sql.Identifier(table), sql.Identifier("t"))
                + where_sql
            )
        total_query = (
            sql.SQL("SELECT ") + agg_sql
            + sql.SQL(" FROM {} AS {}").format(sql.Identifier(table), sql.Identifier("t"))
            + where_sql
        )
        row_sql, row_params = (None, [])
        if role == "sales":
            row_sql, row_params = tables_v5._row_condition(role, table, employee_id, alias="t")
        if row_sql is not None:
            if where_parts:
                # 把销售行级条件也并进 where；重新构造比拼接字符串更稳
                where_parts = [row_sql] + where_parts
                params = row_params + params
                where_sql = sql.SQL(" WHERE ") + sql.SQL(" AND ").join(where_parts)
            else:
                where_parts = [row_sql]
                params = row_params + params
                where_sql = sql.SQL(" WHERE ") + row_sql
            if dim_defs:
                query = (
                    sql.SQL("SELECT ") + sql.SQL(", ").join(
                        [d["expr"] for d in dim_defs]
                        + [agg_sql + sql.SQL(" AS ") + sql.Identifier("值")]
                    )
                    + sql.SQL(" FROM {} AS {}").format(sql.Identifier(table), sql.Identifier("t"))
                    + where_sql
                    + sql.SQL(" GROUP BY ") + sql.SQL(", ").join(d["expr"] for d in dim_defs)
                )
                any_time = any(d["time"] for d in dim_defs)
                if any_time:
                    query += sql.SQL(" ORDER BY ") + sql.SQL(", ").join(
                        sql.SQL("{} ASC").format(d["expr"]) for d in dim_defs
                    )
                else:
                    query += sql.SQL(" ORDER BY 2 DESC NULLS LAST")
                query += sql.SQL(" LIMIT %s")
            else:
                query = (
                    sql.SQL("SELECT ") + agg_sql + sql.SQL(" AS ") + sql.Identifier("值")
                    + sql.SQL(" FROM {} AS {}").format(sql.Identifier(table), sql.Identifier("t"))
                    + where_sql
                )
            total_query = (
                sql.SQL("SELECT ") + agg_sql
                + sql.SQL(" FROM {} AS {}").format(sql.Identifier(table), sql.Identifier("t"))
                + where_sql
            )

        conn = _connect()
        try:
            with conn.cursor() as cur:
                if dim_defs:
                    cur.execute(query, params + [limit + 1])
                    raw = cur.fetchall()
                else:
                    cur.execute(query, params)
                    raw = cur.fetchall()
                cur.execute(total_query, params)
                total_row = cur.fetchone()
        finally:
            conn.close()
    except PermissionError as exc:
        base.update({"error": "denied", "note": str(exc)})
        return base
    except ValueError as exc:
        base.update({"error": "invalid_request", "note": str(exc)})
        return base
    except psycopg2.Error as exc:
        base.update({"error": "query_error", "note": f"查询失败：{str(exc).splitlines()[0][:200]}"})
        return base

    total = _shape_number(total_row[0] if total_row else None, info)
    if info["measure"].get("op") in {"count", "count_distinct", "sum", "sum_add"} and total is None:
        total = 0
    base["total"] = total
    labels = [d["label"] for d in dim_defs]
    value_header = (
        f"{info['value_label']}（{info['unit']}）" if info["unit"] else info["value_label"]
    )
    result_columns = labels + [value_header]
    if dim_defs:
        truncated = len(raw) > limit
        raw = raw[:limit]
        rows = []
        for row in raw:
            item = {}
            for label, val in zip(labels, row[: len(labels)]):
                item[label] = _jsonable(val)
            item[value_header] = _shape_number(row[-1], info)
            rows.append(item)
        table_rows = [[row[label] for label in labels] + [row[value_header]] for row in rows]
        title = f"{base['period']} {info['title']}（按{'、'.join(labels)}）"
        chart = None
        if rows and all(isinstance(row[value_header], (int, float)) for row in rows):
            categories = [
                " / ".join(str(row[label]) for label in labels) for row in rows
            ]
            chart = {
                "type": "line" if any(d["time"] for d in dim_defs) else "bar",
                "title": title,
                "categories": categories,
                "series": [{"name": info["value_label"], "data": [float(row[value_header]) for row in rows]}],
            }
            if info["unit"]:
                chart["unit"] = info["unit"]
        base.update(
            {
                "dimensions": labels,
                "columns": result_columns,
                "rows": rows,
                "table": {"title": title, "columns": result_columns, "rows": table_rows},
                "chart": chart,
                "n": len(rows),
                "truncated": truncated,
                "note": (
                    f"{base['period']} 按 PG:{table}.{info['value_label']} 汇总"
                    f"（{info['unit'] or '无单位'}），维度：{'、'.join(labels)}，"
                    f"过滤：{filters or '无'}"
                    + (f"；取前 {limit} 行，还有更多" if truncated else "")
                    + ("；已按登录销售个人账号的本人名下范围过滤" if role == "sales" else "")
                    + f"；合计口径 {total}。"
                ),
            }
        )
        if truncated:
            base["rows"] = rows
    else:
        rows = [{value_header: total}]
        title = f"{base['period']} {info['title']}"
        base.update(
            {
                "columns": [value_header],
                "rows": rows,
                "table": {
                    "title": title,
                    "columns": [value_header],
                    "rows": [[total]],
                },
                "chart": None,
                "n": 1 if total is not None else 0,
                "truncated": False,
                "note": (
                    f"{base['period']} 按 PG:{table} 计算 {info['title']}（{info['unit'] or '无单位'}），"
                    f"过滤：{filters or '无'}"
                    + ("；已按登录销售个人账号的本人名下范围过滤" if role == "sales" else "")
                    + "。"
                ),
            }
        )
    return base


# ===================== link_query =====================
def _table_cn(table: str) -> str:
    for cn, label in (_table_aliases_map() or {}).items():
        if label == table and not re.match(r"^[a-z_]+$", cn):
            return cn
    return table


def _table_aliases_map() -> dict[str, str]:
    global _TABLE_ALIASES
    if _TABLE_ALIASES is not None:
        return _TABLE_ALIASES
    mapping: dict[str, str] = {}
    try:
        ontology = json.loads(
            (ROOT / "ontology" / "v5_ontology.json").read_text(encoding="utf-8")
        )
        for label, meta in (ontology.get("node_types") or {}).items():
            cn = str((meta or {}).get("label_cn") or "").strip()
            mapping[label.lower()] = label
            if cn:
                mapping[cn] = label
    except Exception:
        pass
    mapping.update(
        {
            "客户": "customer",
            "合同": "contract",
            "订单": "order",
            "发票": "invoice",
            "回款": "receipt",
            "收款": "receipt",
            "退款": "refund",
            "线索": "lead",
            "员工": "employee",
            "部门": "department",
            "小组": "team",
            "团队": "team",
            "产品线": "product_line",
            "产品": "product",
            "项目": "project",
            "里程碑": "milestone",
            "迭代": "sprint",
            "任务": "task",
            "缺陷": "bug",
            "验收": "acceptance",
            "变更单": "change_order",
            "采购申请": "purchase_request",
            "资产": "asset",
            "集群": "gpu_cluster",
            "模型": "model_catalog",
            "模型版本": "model_version",
            "训练任务": "training_job",
            "实验": "experiment",
            "数据集": "dataset",
            "故障": "hardware_failure",
            "事故": "api_incident",
            "营收明细": "revenue_detail",
            "退款": "refund",
        }
    )
    _TABLE_ALIASES = mapping
    return mapping


def _normalize_table(raw: str) -> str:
    text = (raw or "").strip()
    if not text:
        return ""
    aliases = _table_aliases_map()
    lowered = text.lower()
    if lowered in aliases:
        return aliases[lowered]
    return text


def _lineage_edges() -> list[dict[str, Any]]:
    global _EDGES
    if _EDGES is not None:
        return _EDGES
    schema = _schema()
    base = set(tables_v5._base_tables())
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str, str]] = set()
    for src, tdef in schema.items():
        if src not in base:
            continue
        for col, meta in (tdef.get("columns") or {}).items():
            declared = meta.get("fk_declared")
            candidate = meta.get("fk_candidate")
            raw_targets: list[str] = []
            if isinstance(declared, str):
                raw_targets.extend(declared.split("|"))
            if isinstance(candidate, dict) and candidate.get("to"):
                raw_targets.append(str(candidate["to"]))
            for raw in raw_targets:
                part = raw.strip()
                if "." not in part:
                    continue
                dst, dcol = part.split(".", 1)
                dst = dst.strip()
                dcol = dcol.split("（")[0].split("(")[0].strip()
                if dst not in base or dst not in schema:
                    continue
                if dcol not in (schema[dst].get("columns") or {}):
                    continue
                dedupe = (src, col, dst, dcol)
                if dedupe in seen:
                    continue
                seen.add(dedupe)
                cov = 0.0
                if isinstance(candidate, dict) and str(candidate.get("to") or "").strip() == part:
                    try:
                        cov = float(candidate.get("coverage") or 0)
                    except (TypeError, ValueError):
                        cov = 0.0
                dst_pk = schema[dst].get("pk") or []
                out.append(
                    {
                        "src": src,
                        "src_col": col,
                        "dst": dst,
                        "dst_col": dcol,
                        "declared": bool(isinstance(declared, str) and part in declared),
                        "coverage": cov,
                        "dst_is_pk": dcol in dst_pk,
                    }
                )
    _EDGES = out
    return out


def _pick_edge(a: str, b: str) -> dict[str, Any] | None:
    candidates = [
        edge
        for edge in _lineage_edges()
        if (edge["src"] == a and edge["dst"] == b) or (edge["src"] == b and edge["dst"] == a)
    ]
    if not candidates:
        return None
    candidates.sort(
        key=lambda e: (
            0 if e["declared"] else 1,
            0 if e["dst_is_pk"] else 1,
            -float(e.get("coverage") or 0),
            e["src"],
            e["src_col"],
            e["dst"],
            e["dst_col"],
        )
    )
    return candidates[0]


def _find_path(
    start: str, target: str, allowed: set[str], max_hops: int
) -> list[str] | None:
    if start == target:
        return [start]
    neighbors: dict[str, list[str]] = {}
    for edge in _lineage_edges():
        src, dst = edge["src"], edge["dst"]
        if src not in allowed or dst not in allowed:
            continue
        if src == dst:
            continue
        neighbors.setdefault(src, []).append(dst)
        neighbors.setdefault(dst, []).append(src)
    queue: deque[list[str]] = deque([[start]])
    seen = {start}
    while queue:
        path = queue.popleft()
        if len(path) - 1 >= max_hops:
            continue
        node = path[-1]
        for nxt in sorted(set(neighbors.get(node) or [])):
            if nxt in path:
                continue
            new_path = path + [nxt]
            if nxt == target:
                return new_path
            if nxt not in seen:
                seen.add(nxt)
                queue.append(new_path)
    return None


def _parse_link_path(raw: Any) -> list[str]:
    if isinstance(raw, (list, tuple)):
        parts = [str(item).strip() for item in raw]
    else:
        parts = [p.strip() for p in re.split(r"\s*(?:->|→|=>|>|,|，|/)\s*", str(raw or ""))]
    return [_normalize_table(part) for part in parts if part]


def link_query(
    start: str = "",
    role: str = "boss",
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
    base_tables = set(tables_v5._base_tables())
    allowed = set(tables_v5.allowed_tables(role))

    def fail(message: str, error: str = "invalid_request", **extra: Any) -> dict[str, Any]:
        result = _method_error("link_query", role, message, error)
        result.update({"path": [], "rows": [], "columns": []})
        result.update(extra)
        return result

    try:
        hops_i = max(1, min(int(hops or 4), 5))
    except (TypeError, ValueError):
        hops_i = 4

    path_tables = _parse_link_path(path) if path else []
    start_table_n = _normalize_table(start_table)
    target_n = _normalize_table(target)

    if path_tables:
        bad = [t for t in path_tables if t not in base_tables]
        if bad:
            return fail(f"path 里有不存在的表：{'、'.join(bad)}")
        if start_table_n and start_table_n != path_tables[0]:
            return fail(f"start_table={start_table_n} 与 path 起点 {path_tables[0]} 不一致")
        if target_n and target_n != path_tables[-1]:
            return fail(f"target={target_n} 与 path 终点 {path_tables[-1]} 不一致")
        start_table_n = path_tables[0]
        target_n = path_tables[-1]
    else:
        if start_table_n:
            if start_table_n not in base_tables:
                return fail(f"起点表不存在：{start_table}")
            if start_table_n not in allowed:
                return fail(
                    f"当前角色 {role} 没有起点表 {start_table_n} 的查询权限", "denied"
                )
        elif start:
            resolved = graph_v5.resolve_entity(start, role, employee_id)
            best = resolved.get("found")
            if not best:
                if resolved.get("denied"):
                    return fail("有匹配实体，但不在当前角色的可见范围。", "denied")
                return fail(
                    f"认不出起点 {start} 属于哪张表；请传 start_table（如 customer / contract / project）"
                )
            if resolved.get("how") == "fuzzy" and len(resolved.get("candidates") or []) > 1:
                candidates = [
                    {
                        "id": item.get("id"),
                        "name": item.get("name"),
                        "label": item.get("type"),
                        "label_cn": item.get("label_cn"),
                    }
                    for item in (resolved.get("candidates") or [])[:8]
                ]
                return fail(
                    f"起点 {start} 匹配到多个实体，请确认或传 start_table。",
                    "ambiguous",
                    candidates=candidates,
                )
            start_table_n = _normalize_table(str(best.get("type") or ""))
            if start_table_n not in base_tables:
                return fail(f"实体类型 {best.get('type')} 没有对应表")
            if start_table_n not in allowed:
                return fail(
                    f"当前角色 {role} 没有表 {start_table_n} 的查询权限", "denied"
                )
        if not target_n:
            return fail("请传 target（目标表名/中文名，如 receipt、回款）或 path（如 customer->contract->order->invoice->receipt）")
        if target_n not in base_tables:
            return fail(f"目标表不存在：{target}")
        if target_n not in allowed:
            return fail(
                f"当前角色 {role} 没有目标表 {target_n} 的查询权限", "denied"
            )
        if not start_table_n:
            return fail("缺少起点表；请传 start_table 或直接传 path")
        path_tables = _find_path(start_table_n, target_n, allowed, hops_i)
        if not path_tables:
            return fail(
                f"在 {hops_i} 跳内没有找到从 {start_table_n} 到 {target_n} 的血缘链路；"
                "可显式传 path=表1->表2->...（最多 5 跳）。"
            )

    denied = [t for t in path_tables if t not in allowed]
    if denied:
        return fail(
            f"链路里的表不在当前角色 {role} 的可查白名单内：{'、'.join(denied)}", "denied"
        )

    # 链路连接
    joins: list[sql.Composable] = []
    join_desc: list[str] = []
    edge_pairs: list[tuple[str, str, dict[str, Any]]] = []
    for index in range(len(path_tables) - 1):
        left, right = path_tables[index], path_tables[index + 1]
        edge = _pick_edge(left, right)
        if edge is None:
            return fail(f"血缘里没有 {left} 与 {right} 之间的直接关联")
        if edge["src"] == left and edge["dst"] == right:
            on_sql = _col(f"t{index}", edge["src_col"]) + sql.SQL(" = ") + _col(f"t{index + 1}", edge["dst_col"])
            join_desc.append(f"{left}.{edge['src_col']}={right}.{edge['dst_col']}")
        else:
            on_sql = _col(f"t{index}", edge["dst_col"]) + sql.SQL(" = ") + _col(f"t{index + 1}", edge["src_col"])
            join_desc.append(f"{right}.{edge['src_col']}={left}.{edge['dst_col']}")
        joins.append(
            sql.SQL(" JOIN {} AS {} ON {}").format(
                sql.Identifier(right), sql.Identifier(f"t{index + 1}"), on_sql
            )
        )
        edge_pairs.append((left, right, edge))

    visible_by_table: dict[str, dict[str, str]] = {}
    denied_by_table: dict[str, set[str]] = {}
    for table in path_tables:
        visible_by_table[table] = _visible_map(role, table)
        denied_by_table[table] = set(tables_v5.redacted_columns(role, table))

    where_parts: list[sql.Composable] = []
    params: list[Any] = []

    # 起点条件
    start_value = (start or "").strip()
    start_note = "全部行"
    if start_value:
        alias0 = "t0"
        start_col_n = (start_column or "").strip()
        if start_col_n:
            if "." in start_col_n:
                tname, cname = start_col_n.split(".", 1)
                if _normalize_table(tname) not in path_tables:
                    return fail(f"start_column 的表 {tname} 不在链路里")
                if _normalize_table(tname) != path_tables[0]:
                    return fail("start_column 必须属于起点表")
                start_col_n = cname
            if start_col_n in denied_by_table[path_tables[0]]:
                return fail(f"起点列 {start_col_n} 在当前角色下已脱敏", "denied")
            if start_col_n not in visible_by_table[path_tables[0]]:
                return fail(f"起点表 {path_tables[0]} 没有列 {start_col_n}")
            where_parts.append(_col(alias0, start_col_n) + sql.SQL(" = %s"))
            params.append(start_value)
            start_note = f"{path_tables[0]}.{start_col_n}={start_value}"
        else:
            schema_t = _schema().get(path_tables[0]) or {}
            pk_cols = list(schema_t.get("pk") or [])
            match_cols: list[str] = []
            for col in pk_cols + ["name", "display", "title"]:
                if col in visible_by_table[path_tables[0]] and col not in match_cols:
                    match_cols.append(col)
            if not match_cols:
                return fail(
                    f"起点表 {path_tables[0]} 没有可匹配的编号/名称列；请传 start_column"
                )
            or_parts = []
            for col in match_cols:
                or_parts.append(_col(alias0, col) + sql.SQL(" = %s"))
                params.append(start_value)
            where_parts.append(sql.SQL("(") + sql.SQL(" OR ").join(or_parts) + sql.SQL(")"))
            start_note = f"{path_tables[0]}（{'/'.join(match_cols)}）={start_value}"

    # 过滤条件（默认落在目标表；可用 表名.列名 指定链路里的表）
    def resolve_filter(raw: str) -> tuple[str, str]:
        name = (raw or "").strip()
        if "." in name:
            tname, cname = name.split(".", 1)
            tname = _normalize_table(tname)
            if tname not in path_tables:
                raise ValueError(f"过滤条件里的表 {tname} 不在链路里")
            if cname in denied_by_table[tname]:
                raise PermissionError(f"字段 {tname}.{cname} 在当前角色下已脱敏")
            if cname not in visible_by_table[tname]:
                raise ValueError(f"表 {tname} 没有列 {cname}")
            return f"t{path_tables.index(tname)}", cname
        cname = name
        target_t = path_tables[-1]
        if cname in denied_by_table[target_t]:
            raise PermissionError(f"字段 {target_t}.{cname} 在当前角色下已脱敏")
        if cname not in visible_by_table[target_t]:
            raise ValueError(
                f"目标表 {target_t} 没有列 {cname}；跨表过滤请写成 表名.列名"
            )
        return f"t{path_tables.index(target_t)}", cname

    try:
        f_parts, f_params = _compile_filters(filters, resolve_filter)
    except PermissionError as exc:
        return fail(str(exc), "denied")
    except ValueError as exc:
        return fail(str(exc))
    where_parts.extend(f_parts)
    params.extend(f_params)

    # 销售行级范围
    if role == "sales":
        for index, table in enumerate(path_tables):
            try:
                row_sql, row_params = tables_v5._row_condition(
                    role, table, employee_id, alias=f"t{index}"
                )
            except PermissionError as exc:
                return fail(str(exc), "denied")
            if row_sql is not None:
                where_parts.append(sql.SQL("(") + row_sql + sql.SQL(")"))
                params.extend(row_params)

    # 选择列
    output: list[tuple[str, int, str]] = []  # (输出列名, 表索引, 列名)
    seen_labels: set[str] = set()
    if columns:
        raw_cols = (
            columns
            if isinstance(columns, (list, tuple))
            else re.split(r"[,，、\s]+", str(columns).strip())
        )
        for raw in [str(item).strip() for item in raw_cols if str(item).strip()]:
            if "." in raw:
                tname, cname = raw.split(".", 1)
                tname = _normalize_table(tname)
                if tname not in path_tables:
                    return fail(f"选择的列 {raw} 的表不在链路里")
                if cname in denied_by_table[tname]:
                    return fail(f"列 {raw} 在当前角色下已脱敏", "denied")
                if cname not in visible_by_table[tname]:
                    return fail(f"表 {tname} 没有列 {cname}")
                label = f"{tname}.{cname}"
                idx = path_tables.index(tname)
            else:
                target_t = path_tables[-1]
                if raw in denied_by_table[target_t]:
                    return fail(f"列 {raw} 在当前角色下已脱敏", "denied")
                if raw not in visible_by_table[target_t]:
                    return fail(
                        f"目标表 {target_t} 没有列 {raw}；需要其他表的列请写成 表名.列名"
                    )
                label = raw
                idx = len(path_tables) - 1
                cname = raw
            if label not in seen_labels:
                seen_labels.add(label)
                output.append((label, idx, cname))
    else:
        target_t = path_tables[-1]
        for cname in visible_by_table[target_t]:
            label = cname
            if label not in seen_labels:
                seen_labels.add(label)
                output.append((label, len(path_tables) - 1, cname))
        for index, table in enumerate(path_tables[:-1]):
            pk_cols = list((_schema().get(table) or {}).get("pk") or [])
            if not pk_cols:
                continue
            pk = pk_cols[0]
            if pk in denied_by_table[table]:
                continue
            label = f"{table}.{pk}"
            if label not in seen_labels:
                seen_labels.add(label)
                output.append((label, index, pk))
    if not output:
        return fail("没有可返回的可见列")

    select_sql = sql.SQL(", ").join(
        _col(f"t{idx}", cname) + sql.SQL(" AS ") + sql.Identifier(label)
        for label, idx, cname in output
    )
    limit = max(1, min(int(limit or 20), 50))
    from_sql = sql.SQL("{} AS {}").format(
        sql.Identifier(path_tables[0]), sql.Identifier("t0")
    )
    query = (
        sql.SQL("SELECT ") + select_sql
        + sql.SQL(" FROM ") + from_sql
        + sql.SQL("").join(joins)
    )
    if where_parts:
        query += sql.SQL(" WHERE ") + sql.SQL(" AND ").join(where_parts)
    query += sql.SQL(" ORDER BY 1 ASC LIMIT %s")

    try:
        conn = _connect()
        try:
            with conn.cursor() as cur:
                cur.execute(query, params + [limit + 1])
                raw_rows = cur.fetchall()
        finally:
            conn.close()
    except PermissionError as exc:
        return fail(str(exc), "denied")
    except ValueError as exc:
        return fail(str(exc))
    except psycopg2.Error as exc:
        return fail(f"关联查询失败：{str(exc).splitlines()[0][:200]}", "query_error")

    truncated = len(raw_rows) > limit
    names = [label for label, _, _ in output]
    rows = [
        {name: _jsonable(value) for name, value in zip(names, row)}
        for row in raw_rows[:limit]
    ]
    path_cn = " → ".join(_table_cn(t) for t in path_tables)
    title = f"{path_cn} 关联明细"
    return {
        "tool": "link_query",
        "role": role,
        "query": start or "",
        "start": start_value,
        "start_table": path_tables[0],
        "target_table": path_tables[-1],
        "path": path_tables,
        "path_cn": path_cn,
        "joins": join_desc,
        "filters": filters or {},
        "entities": [
            {"name": start_note, "label": "起点", "how": "exact"}
        ],
        "columns": names,
        "rows": rows,
        "table": {
            "title": title,
            "columns": names,
            "rows": [[row[name] for name in names] for row in rows],
        },
        "chart": None,
        "n": len(rows),
        "truncated": truncated,
        "source": "PG:v5." + "+".join(path_tables),
        "note": (
            f"按血缘链路 {path_cn}（{'；'.join(join_desc) or '单表'}）查询，"
            f"起点：{start_note}，过滤：{filters or '无'}，按第一列升序取 {limit} 行"
            + ("，还有更多记录" if truncated else "")
            + ("；已按登录销售个人账号的本人名下范围过滤" if role == "sales" else "")
            + "。"
        ),
    }
