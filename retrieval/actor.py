# -*- coding: utf-8 -*-
"""当前登录用户的检索策略 actor：把 V5 权限包翻译成 retrieval 各模块认的角色配置。

- 可见文档 scope / 可查表：PG 权限中间表（v5_user_permissions → v5_permission_scopes / v5_permission_tables）；
- 角色键 role（boss / sales / admin / rd）：由 scope 推出，供指标门禁、销售行级、字段脱敏等既有逻辑用；
- 员工绑定（employee_id）：tools/permission_packages.json 的 profiles，用于销售个人行级与前端 employeeId；
- 图可见类型：由可查表对照 ontology/v5_ontology.json 的 source_table 推出。
没有授权 scope 的用户返回 None。
"""
from __future__ import annotations

import json
import os
from functools import lru_cache
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
PKG = ROOT / "tools" / "permission_packages.json"
ONTOLOGY = ROOT / "ontology" / "v5_ontology.json"

# 销售个人行级覆盖的表（和 retrieval/tables_v5._row_condition、sales_scope 对齐）。
# 这些表走自由 SQL（v5_sql）会绕过行级过滤，所以有行级/脱敏的账号 v5_sql 不给查，
# 只能走 find_rows / aggregate / ask / semantic_query / link_query / 图谱这些会过滤的工具。
ROW_LEVEL_TABLES = {
    "contract", "order", "receipt", "customer_followup", "customer",
    "invoice", "refund", "lead", "subscription", "gpu_order", "acceptance",
}


def _pg():
    import psycopg2

    kw = {
        "dbname": os.getenv("V5_PG_DB", "v5"),
        "user": os.getenv("V5_PG_USER", "postgres"),
        "host": os.getenv("V5_PG_HOST", "127.0.0.1"),
        "port": int(os.getenv("V5_PG_PORT", "5432")),
        "connect_timeout": 3,
    }
    password = os.getenv("V5_PG_PASSWORD")
    if password:
        kw["password"] = password
    return psycopg2.connect(**kw)


def _package() -> dict:
    try:
        return json.loads(PKG.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


@lru_cache(maxsize=1)
def _ontology_node_types() -> dict[str, dict]:
    try:
        data = json.loads(ONTOLOGY.read_text(encoding="utf-8"))
        return data.get("node_types") or {}
    except Exception:  # noqa: BLE001
        return {}


_SYNTH_CORE_SCOPES = {"internal", "sales", "rd", "admin", "hr"}
_CORE_SCOPES = _SYNTH_CORE_SCOPES | {"real"}


def role_from_scopes(scopes: list[str] | set[str]) -> str | None:
    """由权限 scope 推出角色键（唯一一份，MCP 和 experience 共用）。
    只认核心 scope（inbox:<uid> 这种仅作者可见的 scope 不算角色）；
    匹配不上任何角色返回 None（= 无角色，fail-closed）。
    12-24：新增 "real" 角色——只授 data:real 的真实组织账号（只看真实域，不混拟造业务表）。
    真实域账号只有 real 一个 scope；模拟域 boss 需要 internal/sales/rd/admin/hr 五个全有（不含 real）。"""
    s = set(scopes or ()) & _CORE_SCOPES
    if not s:
        return None
    if s == {"real"}:
        return "real"
    if "real" in s:
        return None  # 两域 scope 混授：fail-closed，不猜角色
    if _SYNTH_CORE_SCOPES <= s:
        return "boss"
    if "sales" in s:
        return "sales"
    if "admin" in s or "hr" in s:
        return "admin"
    if "rd" in s:
        return "rd"
    return None


def role_key(scopes: list[str] | set[str]) -> str:
    """兼容旧调用：匹配不上时返回空串（不再默认 rd/sales）。"""
    return role_from_scopes(scopes) or ""


def labels_for_tables(tables: list[str] | set[str]) -> list[str]:
    """可由可查表反推出的图节点类型；全部可见时返回 ['*']。"""
    node_types = _ontology_node_types()
    if not node_types:
        return ["*"]
    allowed = set(tables)
    labels = [
        label
        for label, info in node_types.items()
        if (info or {}).get("source_table") in allowed
    ]
    if len(labels) >= len(node_types):
        return ["*"]
    return sorted(labels)


def build_actor(uid: str) -> dict[str, Any] | None:
    """按 V5 权限中间表构造 actor；没授权返回 None。"""
    try:
        conn = _pg()
    except Exception:  # noqa: BLE001
        return None
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT DISTINCT s.scope FROM v5_user_permissions up "
                "JOIN v5_permission_scopes s ON s.perm = up.perm WHERE up.uid = %s ORDER BY s.scope",
                (uid,),
            )
            scopes = [str(r[0]) for r in cur.fetchall()]
            cur.execute(
                "SELECT DISTINCT t.table_name FROM v5_user_permissions up "
                "JOIN v5_permission_tables t ON t.perm = up.perm WHERE up.uid = %s",
                (uid,),
            )
            tables = sorted({str(r[0]) for r in cur.fetchall()})
    except Exception:  # noqa: BLE001
        return None
    finally:
        conn.close()
    if not scopes:
        return None
    role = role_from_scopes(scopes)
    if role is None:
        return None
    # 仅作者可见的 inbox 块（permission='inbox:<uid>'）：本人可见，不算角色 scope
    scopes = sorted(set(scopes) | {f"inbox:{uid}"})
    profiles = _package().get("profiles") or {}
    employee_id = str((profiles.get(uid) or {}).get("employee_id") or "")
    redact: dict[str, list[str]] = {}
    if "rd" in scopes and "sales" not in scopes:
        redact = {"contract": ["total_amount"]}
    return {
        "uid": uid,
        "role": role,
        "scopes": scopes,
        "tables": tables,
        "graph_labels": labels_for_tables(tables),
        "redact_attributes": redact,
        "employee_id": employee_id,
    }


def sql_blocked_tables(actor: dict[str, Any]) -> set[str]:
    """v5_sql 不能查的表：销售个人行级表 + 有字段脱敏的表。"""
    blocked: set[str] = set()
    if actor.get("role") == "sales":
        blocked |= ROW_LEVEL_TABLES
    for table, cols in (actor.get("redact_attributes") or {}).items():
        if cols:
            blocked.add(table)
    return blocked
