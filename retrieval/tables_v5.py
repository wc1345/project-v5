"""V5 表格适配器：目录 + 通用只读查询（P2.2c-1，按角色表白名单开放）。

所有 SQL 都用参数化条件和 psycopg2.sql.Identifier；模型只传表名、列名和等值条件，
不能传 SQL 片段。角色能在 `roles_v5.json.data_tables` 里声明可查表；字段脱敏同样
读取角色卡的 `redact_attributes`。sales 暂不开放，等个人账号行级绑定。
"""
from __future__ import annotations

import datetime as dt
import os
from decimal import Decimal
from typing import Any

import psycopg2
from psycopg2 import sql

from .policy import role_config

DB_KW = {
    "dbname": os.getenv("V5_PG_DB", "v5"),
    "user": os.getenv("V5_PG_USER", "postgres"),
    "host": os.getenv("V5_PG_HOST", "127.0.0.1"),
    "port": int(os.getenv("V5_PG_PORT", "5432")),
}
_PASSWORD = os.getenv("V5_PG_PASSWORD")
if _PASSWORD:
    DB_KW["password"] = _PASSWORD

SPECIAL_TABLES = {
    "v5_chunks",
    "entity_registry",
    "alias_evidence",
    "alias_conflicts",
    "entity_candidates",
    "_ingest_log",
    "pipeline_runs",
    "app_user",
}
_TABLES_CACHE: list[str] | None = None
_COLUMNS_CACHE: dict[str, list[dict[str, str]]] = {}


def _connect():
    return psycopg2.connect(**DB_KW)


def _jsonable(value: Any) -> Any:
    if isinstance(value, Decimal):
        if value == value.to_integral_value():
            return int(value)
        return float(value)
    if isinstance(value, (dt.date, dt.datetime)):
        return value.isoformat()
    if isinstance(value, (bytes, memoryview)):
        return bytes(value).decode("utf-8", errors="replace")
    return value


def _all_tables() -> list[str]:
    global _TABLES_CACHE
    if _TABLES_CACHE is not None:
        return _TABLES_CACHE
    conn = _connect()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT table_name FROM information_schema.tables
                WHERE table_schema = 'public' AND table_type = 'BASE TABLE'
                ORDER BY table_name
                """
            )
            _TABLES_CACHE = [row[0] for row in cur.fetchall()]
    finally:
        conn.close()
    return _TABLES_CACHE


def _base_tables() -> list[str]:
    return [name for name in _all_tables() if name not in SPECIAL_TABLES]


def _declared_tables(role: str) -> list[str]:
    try:
        cfg = role_config(role)
    except ValueError:
        return []
    return list(cfg.get("data_tables") or [])


def allowed_tables(role: str) -> list[str]:
    declared = _declared_tables(role)
    if "*" in declared:
        return _base_tables()
    return [
        name
        for name in declared
        if name not in SPECIAL_TABLES
    ]


def redacted_columns(role: str, table: str) -> list[str]:
    try:
        cfg = role_config(role)
    except ValueError:
        return []
    return list((cfg.get("redact_attributes") or {}).get(table) or [])


def _visible_columns(role: str, table: str) -> list[dict[str, str]]:
    denied = set(redacted_columns(role, table))
    return [col for col in _columns(table) if col["name"] not in denied]


def catalog(role: str | None = None) -> dict[str, Any]:
    tables = allowed_tables(role) if role else _base_tables()
    enabled = bool(allowed_tables(role)) if role else True
    return {
        "enabled": enabled,
        "phase": 2,
        "base_tables": tables,
        "base_table_count": len(_base_tables()),
        "note": (
            f"通用 find_rows / aggregate 已接 PG；当前角色可查 {len(tables)} 张表。"
            if enabled
            else "当前角色没有通用表格白名单；sales 等个人账号行级绑定后再开。"
        ),
    }


def _columns(table: str) -> list[dict[str, str]]:
    if table in _COLUMNS_CACHE:
        return _COLUMNS_CACHE[table]
    if table not in _base_tables():
        raise ValueError(f"表不存在或不允许：{table}")
    conn = _connect()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT column_name, data_type
                FROM information_schema.columns
                WHERE table_schema = 'public' AND table_name = %s
                ORDER BY ordinal_position
                """,
                (table,),
            )
            cols = [
                {"name": name, "type": data_type}
                for name, data_type in cur.fetchall()
            ]
    finally:
        conn.close()
    _COLUMNS_CACHE[table] = cols
    return cols


def columns_info(role: str, table: str) -> dict[str, Any]:
    if table not in allowed_tables(role):
        return {
            "tool": "describe",
            "role": role,
            "table": table,
            "error": "denied",
            "columns": [],
            "note": "这张表不在当前角色的表格白名单里，不能查看列目录。",
        }
    try:
        cols = _visible_columns(role, table)
    except ValueError as exc:
        return {
            "tool": "describe",
            "role": role,
            "table": table,
            "error": "not_allowed",
            "columns": [],
            "note": str(exc),
        }
    return {
        "tool": "describe",
        "role": role,
        "table": table,
        "columns": cols,
        "note": f"{table} 共 {len(cols)} 列。",
    }


def _validate(role: str, table: str, columns: list[str] | None = None) -> tuple[list[dict[str, str]], list[str]]:
    if table not in allowed_tables(role):
        raise PermissionError(f"表不在当前角色的表格白名单：{table}")
    cols = _visible_columns(role, table)
    names = [col["name"] for col in cols]
    if columns is not None:
        bad = [name for name in columns if name not in names]
        if bad:
            raise ValueError(f"{table} 没有列或该列已脱敏：{', '.join(bad)}")
    return cols, names


_EMPLOYEE_NAME_CACHE: dict[str, str] = {}


def _employee_name(employee_id: str) -> str:
    if not employee_id:
        raise PermissionError("销售表格工具需要个人账号绑定的 employee_id")
    if employee_id in _EMPLOYEE_NAME_CACHE:
        return _EMPLOYEE_NAME_CACHE[employee_id]
    conn = _connect()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT name FROM employee WHERE employee_id = %s AND status = '在职'",
                (employee_id,),
            )
            row = cur.fetchone()
    finally:
        conn.close()
    if not row:
        raise PermissionError("个人账号没有绑定有效的在职员工")
    _EMPLOYEE_NAME_CACHE[employee_id] = str(row[0])
    return _EMPLOYEE_NAME_CACHE[employee_id]


def employee_name(employee_id: str) -> str:
    """供指标行级过滤使用的在职员工姓名。"""
    return _employee_name(employee_id)


def _row_condition(
    role: str,
    table: str,
    employee_id: str,
) -> tuple[sql.Composable | None, list[Any]]:
    """销售通用表格的行级条件；其他角色不附加。"""
    if role != "sales":
        return None, []
    owner = _employee_name(employee_id)
    if table == "contract":
        return sql.SQL("owner = %s"), [owner]
    if table == "order":
        return (
            sql.SQL(
                "contract_id IN (SELECT contract_id FROM contract WHERE owner = %s)"
            ),
            [owner],
        )
    if table == "receipt":
        return (
            sql.SQL(
                "invoice_id IN ("
                "SELECT i.invoice_id FROM invoice i "
                "JOIN \"order\" o ON o.order_id = i.order_id "
                "JOIN contract c ON c.contract_id = o.contract_id "
                "WHERE c.owner = %s)"
            ),
            [owner],
        )
    if table == "customer_followup":
        return sql.SQL("owner = %s"), [owner]
    if table == "customer":
        return (
            sql.SQL(
                "name IN ("
                "SELECT customer_name FROM contract WHERE owner = %s "
                "UNION SELECT target_name FROM customer_followup WHERE owner = %s)"
            ),
            [owner, owner],
        )
    raise PermissionError(f"销售角色没有为 {table} 配置本人范围过滤")


def _where_clause(
    where: dict[str, Any] | None,
    valid: list[str],
    row_sql: sql.Composable | None = None,
    row_params: list[Any] | None = None,
) -> tuple[sql.Composable, list[Any]]:
    parts: list[sql.Composable] = []
    params: list[Any] = []
    if row_sql is not None:
        parts.append(row_sql)
        params.extend(row_params or [])
    if where:
        if not isinstance(where, dict):
            raise ValueError("where 必须是字段到值的对象")
        for column, value in where.items():
            if column not in valid:
                raise ValueError(f"where 里的列不存在：{column}")
            if value is None:
                parts.append(sql.SQL("{} IS NULL").format(sql.Identifier(column)))
            else:
                parts.append(
                    sql.SQL("{} = %s").format(sql.Identifier(column))
                )
                params.append(value)
    if not parts:
        return sql.SQL(""), []
    return sql.SQL(" WHERE ") + sql.SQL(" AND ").join(parts), params


def _limit(value: Any, default: int = 20) -> int:
    try:
        limit = int(value)
    except (TypeError, ValueError):
        limit = default
    return max(1, min(limit, 50))


def _error(tool: str, role: str, table: str, message: str, error: str = "invalid_request") -> dict[str, Any]:
    return {
        "tool": tool,
        "role": role,
        "table": table,
        "error": error,
        "rows": [],
        "n": 0,
        "note": message,
    }


def find_rows(
    role: str,
    table: str,
    where: dict[str, Any] | None = None,
    columns: list[str] | None = None,
    limit: int = 20,
    employee_id: str = "",
) -> dict[str, Any]:
    try:
        cols, valid = _validate(role, table, columns)
        names = list(columns) if columns else valid
        if not names:
            raise ValueError("columns 不能为空")
        row_sql, row_params = _row_condition(role, table, employee_id)
        where_sql, params = _where_clause(where, valid, row_sql, row_params)
        limit = _limit(limit)
        query = (
            sql.SQL("SELECT {} FROM {}").format(
                sql.SQL(", ").join(sql.Identifier(name) for name in names),
                sql.Identifier(table),
            )
            + where_sql
            + sql.SQL(" ORDER BY {} ASC LIMIT %s").format(sql.Identifier(names[0]))
        )
        conn = _connect()
        try:
            with conn.cursor() as cur:
                cur.execute(query, params + [limit])
                raw = cur.fetchall()
        finally:
            conn.close()
    except PermissionError as exc:
        return _error("find_rows", role, table, str(exc), "denied")
    except (ValueError, psycopg2.Error) as exc:
        return _error("find_rows", role, table, f"查询参数不合法：{exc}")
    rows = [
        {name: _jsonable(value) for name, value in zip(names, row)}
        for row in raw
    ]
    title = f"{table} 明细"
    return {
        "tool": "find_rows",
        "role": role,
        "table_name": table,
        "where": where or {},
        "columns": names,
        "rows": rows,
        "n": len(rows),
        "metric": title,
        "title": title,
        "source": f"PG:v5.{table}",
        "table": {
            "title": f"{title}（{len(rows)} 行）",
            "columns": names,
            "rows": [[row[name] for name in names] for row in rows],
        },
        "chart": None,
        "note": (
            f"只读查询 {table}，等值条件 {where or '无'}，按 {names[0]} 升序取 {limit} 行。"
            + ("已按登录员工的本人名下范围过滤。" if row_sql is not None else "")
        ),
    }


def aggregate(
    role: str,
    table: str,
    column: str,
    op: str,
    where: dict[str, Any] | None = None,
    group_by: list[str] | None = None,
    limit: int = 20,
    employee_id: str = "",
) -> dict[str, Any]:
    op = (op or "").strip().lower()
    if op not in {"count", "sum", "avg", "min", "max"}:
        return _error("aggregate", role, table, "op 只支持 count / sum / avg / min / max", "invalid_request")
    if isinstance(group_by, str):
        group_by = [group_by]
    group_by = list(group_by or [])
    if len(group_by) > 2:
        return _error("aggregate", role, table, "group_by 最多两个字段", "invalid_request")
    try:
        _, valid = _validate(role, table)
        if op == "count" and column in ("", "*"):
            agg = sql.SQL("COUNT(*)")
        else:
            if column not in valid:
                raise ValueError(f"{table} 没有列：{column}")
            agg = sql.SQL("{}({})").format(
                sql.SQL(op.upper()), sql.Identifier(column)
            )
        for name in group_by:
            if name not in valid:
                raise ValueError(f"{table} 没有列：{name}")
        row_sql, row_params = _row_condition(role, table, employee_id)
        where_sql, params = _where_clause(where, valid, row_sql, row_params)
        limit = _limit(limit)
        selects = [sql.Identifier(name) for name in group_by] + [agg]
        query = sql.SQL("SELECT {} FROM {}").format(
            sql.SQL(", ").join(selects), sql.Identifier(table)
        ) + where_sql
        if group_by:
            query += sql.SQL(" GROUP BY ") + sql.SQL(", ").join(
                sql.Identifier(name) for name in group_by
            )
        query += sql.SQL(" ORDER BY 1 IS NULL, 1 ASC") if not group_by else sql.SQL(" ORDER BY 2 DESC")
        query += sql.SQL(" LIMIT %s")
        conn = _connect()
        try:
            with conn.cursor() as cur:
                cur.execute(query, params + [limit])
                raw = cur.fetchall()
        finally:
            conn.close()
    except PermissionError as exc:
        return _error("aggregate", role, table, str(exc), "denied")
    except (ValueError, psycopg2.Error) as exc:
        return _error("aggregate", role, table, f"查询参数不合法：{exc}")
    result_columns = group_by + ["值"]
    rows = [
        {name: _jsonable(value) for name, value in zip(result_columns, row)}
        for row in raw
    ]
    value_col = f"{op.upper()}({column})"
    title = f"{table} · {value_col}"
    chart = None
    if group_by and rows:
        categories = [" / ".join(str(row[name]) for name in group_by) for row in rows]
        chart = {
            "type": "bar",
            "title": title,
            "categories": categories,
            "series": [
                {
                    "name": value_col,
                    "data": [float(row["值"]) for row in rows if isinstance(row["值"], (int, float))],
                }
            ],
        }
        if len(chart["series"][0]["data"]) != len(rows):
            chart = None
    return {
        "tool": "aggregate",
        "role": role,
        "table_name": table,
        "where": where or {},
        "columns": result_columns,
        "rows": rows,
        "n": len(rows),
        "metric": title,
        "title": title,
        "source": f"PG:v5.{table}",
        "table": {
            "title": title,
            "columns": result_columns,
            "rows": [[row[name] for name in result_columns] for row in rows],
        },
        "chart": chart,
        "note": (
            f"只读聚合：{table} 对 {column} 做 {op.upper()}，等值条件 {where or '无'}，"
            f"分组 {group_by or '无'}，按结果值降序取 {limit} 行。"
            + ("已按登录员工的本人名下范围过滤。" if row_sql is not None else "")
        ),
    }
