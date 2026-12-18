"""销售个人账号的本人范围数据（图谱、文档共享）。

当前都是角色级权限；启用个人销售账号后，图谱实体和文档再按
app_user.employee_id 收窄到本人合同/订单/发票/回款/客户等。
"""
from __future__ import annotations

import time
from typing import Any

import psycopg2

from . import tables_v5
from .policy import can_see_graph_label

SHARED_GRAPH_LABELS = {"product_line", "product", "agent_app", "agent_template"}
_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_CACHE_TTL = 60.0


def _connect():
    return psycopg2.connect(**tables_v5.DB_KW)


def _empty_scope() -> dict[str, Any]:
    return {
        "owner": "",
        "customer_names": set(),
        "lead_names": set(),
        "ids": {
            label: set()
            for label in (
                "contract",
                "order",
                "invoice",
                "receipt",
                "customer",
                "lead",
                "refund",
                "subscription",
                "gpu_order",
                "acceptance",
            )
        },
    }


def ownership(employee_id: str) -> dict[str, Any]:
    if not employee_id:
        return _empty_scope()
    now = time.time()
    cached = _CACHE.get(employee_id)
    if cached and now - cached[0] < _CACHE_TTL:
        return cached[1]
    try:
        owner = tables_v5.employee_name(employee_id)
    except PermissionError:
        return _empty_scope()
    scope = _empty_scope()
    scope["owner"] = owner
    conn = _connect()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT customer_name FROM contract WHERE owner = %s
                UNION SELECT target_name FROM customer_followup WHERE owner = %s
                """,
                (owner, owner),
            )
            customer_names = {str(row[0]) for row in cur.fetchall() if row[0]}
            scope["customer_names"] = customer_names
            cur.execute("SELECT name FROM lead WHERE owner = %s", (owner,))
            scope["lead_names"] = {str(row[0]) for row in cur.fetchall() if row[0]}
            queries: dict[str, tuple[str, tuple[Any, ...]]] = {
                "contract": (
                    "SELECT contract_id FROM contract WHERE owner = %s",
                    (owner,),
                ),
                "order": (
                    "SELECT o.order_id FROM \"order\" o JOIN contract c "
                    "ON c.contract_id = o.contract_id WHERE c.owner = %s",
                    (owner,),
                ),
                "invoice": (
                    "SELECT i.invoice_id FROM invoice i JOIN \"order\" o "
                    "ON o.order_id = i.order_id JOIN contract c "
                    "ON c.contract_id = o.contract_id WHERE c.owner = %s",
                    (owner,),
                ),
                "receipt": (
                    "SELECT r.receipt_id FROM receipt r JOIN invoice i "
                    "ON i.invoice_id = r.invoice_id JOIN \"order\" o "
                    "ON o.order_id = i.order_id JOIN contract c "
                    "ON c.contract_id = o.contract_id WHERE c.owner = %s",
                    (owner,),
                ),
                "customer": (
                    "SELECT customer_id FROM customer WHERE name = ANY(%s)",
                    (sorted(customer_names),),
                ),
                "lead": (
                    "SELECT lead_id FROM lead WHERE owner = %s",
                    (owner,),
                ),
                "refund": (
                    "SELECT refund_id FROM refund WHERE customer_name = ANY(%s)",
                    (sorted(customer_names),),
                ),
                "subscription": (
                    "SELECT subscription_id FROM subscription "
                    "WHERE customer_name = ANY(%s)",
                    (sorted(customer_names),),
                ),
                "gpu_order": (
                    "SELECT order_id FROM gpu_order WHERE customer_name = ANY(%s)",
                    (sorted(customer_names),),
                ),
                "acceptance": (
                    "SELECT a.acceptance_id FROM acceptance a "
                    "JOIN project p ON p.project_id = a.project_id "
                    "WHERE p.customer_name = ANY(%s)",
                    (sorted(customer_names),),
                ),
            }
            for label, (query, params) in queries.items():
                cur.execute(query, params)
                scope["ids"][label] = {
                    str(row[0]) for row in cur.fetchall() if row[0]
                }
    finally:
        conn.close()
    _CACHE[employee_id] = (now, scope)
    return scope


def graph_visible(
    role: str,
    label: str,
    key: str,
    employee_id: str = "",
) -> bool:
    if not can_see_graph_label(role, label):
        return False
    if role != "sales":
        return True
    if label in SHARED_GRAPH_LABELS:
        return True
    return str(key) in ownership(employee_id)["ids"].get(label, set())


def doc_scope(employee_id: str) -> tuple[str, list[str]]:
    """文档过滤用：本人姓名 + 本人客户/线索名。"""
    scope = ownership(employee_id)
    return scope["owner"], sorted(scope["customer_names"] | scope["lead_names"])
