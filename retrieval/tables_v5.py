"""V5 表格适配器：目录 + 通用只读查询（P2.2a，先只对 boss 开放）。

所有 SQL 都用参数化条件和 psycopg2.sql.Identifier；模型只传表名、列名和等值条件，
不能传 SQL 片段。当前通用工具只开放给 boss，其他角色只能走各自受限的 ask 指标。
"""
from __future__ import annotations

import datetime as dt
import os
from decimal import Decimal
from typing import Any

import psycopg2
from psycopg2 import sql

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
}
GENERIC_ROLES = {"boss"}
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


def allowed_tables(role: str) -> list[str]:
    if role not in GENERIC_ROLES:
        return []
    return _base_tables()


def catalog(role: str | None = None) -> dict[str, Any]:
    tables = allowed_tables(role) if role else _base_tables()
    return {
        "enabled": bool(GENERIC_ROLES),
        "phase": 2,
        "base_tables": tables,
        "base_table_count": len(_base_tables()),
        "note": (
            "通用 find_rows / aggregate 已接 PG；当前只对 boss 开放单表只读查询。"
            if role in GENERIC_ROLES
            else "当前角色没有通用表格工具；表格权限后续按角色放开。"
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
    if role not in GENERIC_ROLES:
        return {
            "tool": "describe",
            "role": role,
            "table": table,
            "error": "denied",
            "columns": [],
            "note": "当前角色没有通用表格工具，不能查看列目录。",
        }
    try:
        cols = _columns(table)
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
    if role not in GENERIC_ROLES:
        raise PermissionError("当前角色没有通用表格工具")
    if table not in _base_tables():
        raise ValueError(f"表不存在或不允许：{table}")
    cols = _columns(table)
    names = [col["name"] for col in cols]
    if columns is not None:
        bad = [name for name in columns if name not in names]
        if bad:
            raise ValueError(f"{table} 没有列：{', '.join(bad)}")
    return cols, names


def _where_clause(where: dict[str, Any] | None, valid: list[str]) -> tuple[sql.Composable, list[Any]]:
    if not where:
        return sql.SQL(""), []
    if not isinstance(where, dict):
        raise ValueError("where 必须是字段到值的对象")
    parts: list[sql.Composable] = []
    params: list[Any] = []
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
) -> dict[str, Any]:
    try:
        cols, valid = _validate(role, table, columns)
        names = list(columns) if columns else valid
        if not names:
            raise ValueError("columns 不能为空")
        where_sql, params = _where_clause(where, valid)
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
        "note": f"只读查询 {table}，等值条件 {where or '无'}，按 {names[0]} 升序取 {limit} 行。",
    }


def aggregate(
    role: str,
    table: str,
    column: str,
    op: str,
    where: dict[str, Any] | None = None,
    group_by: list[str] | None = None,
    limit: int = 20,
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
        where_sql, params = _where_clause(where, valid)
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
        ),
    }
