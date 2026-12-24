"""V5 图谱检索：Kuzu 实体解析、事实查询、子图与角色过滤。

Kuzu 0.11.3 在 Windows 上打不开含中文的路径。这里使用仓库内的相对
ASCII 路径（默认 v5_export/kuzu/v5.kuzu），并先把工作目录切到项目根，
不在项目外建目录或联结。
"""
from __future__ import annotations

import json
import os
import threading
import time
from decimal import Decimal
from pathlib import Path
from typing import Any

import psycopg2

from .policy import (
    ROOT,
    can_see_graph_label,
    graph_labels,
    redact_attributes,
)
from . import sales_scope

DB_KW = {
    "dbname": os.getenv("V5_PG_DB", "v5"),
    "user": os.getenv("V5_PG_USER", "postgres"),
    "host": os.getenv("V5_PG_HOST", "127.0.0.1"),
    "port": int(os.getenv("V5_PG_PORT", "5432")),
}
_PASSWORD = os.getenv("V5_PG_PASSWORD")
if _PASSWORD:
    DB_KW["password"] = _PASSWORD

GRAPH_PATH = os.getenv("V5_GRAPH_PATH", "v5_export/kuzu/v5.kuzu")
ONTOLOGY_PATH = ROOT / "ontology" / "v5_ontology.json"

REL_ZH = {
    "rel_subscription_customer": "订阅客户",
    "rel_training_job_cluster": "训练集群",
    "rel_lead_converted_customer": "转化客户",
    "rel_invoice_order": "关联订单",
    "rel_gpu_order_cluster": "GPU集群",
    "rel_experiment_dataset": "数据集",
    "rel_receipt_invoice": "关联发票",
    "rel_order_customer": "下单客户",
    "rel_receipt_customer": "回款客户",
    "rel_api_incident_tenant": "涉事租户",
    "rel_contract_customer": "客户",
    "rel_contract_product_line": "产品线",
    "rel_order_product_line": "产品线",
    "rel_product_product_line": "所属产品线",
    "rel_order_contract": "所属合同",
    "rel_invoice_customer": "开票客户",
    "rel_asset_owner": "负责人",
    "rel_employee_manager": "直属上级",
    "rel_asset_cluster": "所属集群",
    "rel_api_key_tenant": "所属租户",
    "rel_employee_team": "所属小组",
    "rel_task_project": "所属项目",
    "rel_api_tenant_customer": "所属客户",
    "rel_quota_plan_tenant": "所属租户",
    "rel_gpu_order_customer": "客户",
    "rel_hardware_failure_cluster": "故障集群",
    "rel_training_job_customer": "客户",
    "rel_agent_app_customer": "客户",
    "rel_agent_app_template": "模板",
    "rel_agent_app_subscription": "订阅",
    "rel_project_customer": "客户",
    "rel_project_contract": "关联合同",
    "rel_milestone_project": "所属项目",
    "rel_sprint_project": "所属项目",
    "rel_task_sprint": "所属迭代",
    "rel_task_assignee": "负责人",
    "rel_bug_project": "所属项目",
    "rel_test_case_project": "所属项目",
    "rel_deploy_record_project": "所属项目",
    "rel_acceptance_project": "所属项目",
    "rel_change_order_project": "所属项目",
    "rel_purchase_request_applicant": "申请人",
    "rel_employee_department": "所属部门",
    "rel_employee_level": "职级",
    "rel_department_head": "部门负责人",
    "rel_team_department": "所属部门",
    "rel_team_leader": "小组负责人",
    "rel_lead_owner": "负责人",
    "rel_contract_owner": "负责人",
    "rel_project_pm": "项目经理",
    "rel_asset_department": "使用部门",
    "rel_experiment_engineer": "负责工程师",
    "rel_purchase_request_department": "申请部门",
    "rel_purchase_request_approver": "审批人",
    "rel_bug_assignee": "负责人",
    "rel_competition_intel_deal_customer": "竞对客户",
    "rel_refund_customer": "退款客户",
    "rel_model_version_model_catalog": "模型目录",
}

WHAT_ALIASES = {
    "金额": ["total_amount", "amount", "contract_amount"],
    "合同金额": ["total_amount", "contract_amount"],
    "到期": ["expiry_date", "end_date"],
    "到期日": ["expiry_date", "end_date"],
    "状态": ["status", "cooperation_status"],
    "根因": ["root_cause"],
    "原因": ["root_cause"],
    "职级": ["level"],
    "级别": ["level"],
    "部门": ["department"],
    "职位": ["position"],
    "岗位": ["position"],
    "负责人": ["owner", "manager_id", "applicant", "approver", "assignee", "leader", "head", "pm"],
    "上级": ["manager_id"],
    "日期": ["date", "sign_date", "start_date", "hire_date"],
    "集群": ["cluster_id"],
    "故障": ["hardware_failure"],
    "回款": ["receipt"],
    "订单": ["order"],
    "客户": ["customer"],
    "员工": ["employee"],
    "项目": ["project"],
    "任务": ["task"],
    "产品": ["product"],
    "产品线": ["product_line"],
}

_CONN = None
_DB = None
_LOCK = threading.RLock()
_ONTOLOGY: dict[str, Any] | None = None
_CATALOG_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_MENTION_CACHE: tuple[float, list[tuple[str, str, str]]] | None = None


def _ontology() -> dict[str, Any]:
    global _ONTOLOGY
    if _ONTOLOGY is None:
        _ONTOLOGY = json.loads(ONTOLOGY_PATH.read_text(encoding="utf-8"))
    return _ONTOLOGY


def _node_types() -> dict[str, dict[str, Any]]:
    return _ontology()["node_types"]


def _relation_types() -> dict[str, dict[str, Any]]:
    return _ontology()["relation_types"]


def label_cn(label: str) -> str:
    return (_node_types().get(label) or {}).get("label_cn") or label


def suggest_what(text: str) -> str:
    """从问题里挑一个可作 ask_kg.what 的中文标签/字段词（只做提示）。"""
    value = text or ""
    candidates: list[str] = []
    for label in _node_types():
        cn = label_cn(label)
        if cn and cn in value:
            candidates.append(cn)
    for word in WHAT_ALIASES:
        if word in value:
            candidates.append(word)
    if not candidates:
        return ""
    return sorted(set(candidates), key=lambda item: (-len(item), item))[0]


def _connect():
    global _CONN, _DB
    if _CONN is not None:
        return _CONN
    import kuzu

    with _LOCK:
        if _CONN is not None:
            return _CONN
        path = GRAPH_PATH
        if not os.path.isabs(path):
            os.chdir(ROOT)
        if not os.path.exists(path):
            raise FileNotFoundError(f"Kuzu 图文件不存在：{path}")
        _DB = kuzu.Database(path, read_only=True)
        _CONN = kuzu.Connection(_DB)
        return _CONN


def clear_cache() -> None:
    """清图侧进程内缓存并关掉缓存的 Kùzu 连接（数据/本体重建后由 /cache/clear 调；下次查询重新打开）。"""
    global _CONN, _DB, _ONTOLOGY, _MENTION_CACHE
    with _LOCK:
        conn, db = _CONN, _DB
        _CONN = None
        _DB = None
        _ONTOLOGY = None
        _MENTION_CACHE = None
        _CATALOG_CACHE.clear()
        for o in (conn, db):
            try:
                if o is not None:
                    o.close()
            except Exception:  # noqa: BLE001
                pass


def _plain(value: Any) -> Any:
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _plain(item) for key, item in value.items()}
    if hasattr(value, "isoformat"):
        try:
            return value.isoformat()
        except Exception:
            pass
    return value


def _pg_connect():
    return psycopg2.connect(**DB_KW)


def _node_display(attrs: dict[str, Any], fallback: str) -> str:
    for key in ("name", "display", "title", "label"):
        value = attrs.get(key)
        if value not in (None, ""):
            return str(value)
    return str(attrs.get("_key") or fallback)


def _graph_label(label: str, attrs: dict[str, Any], fallback: str) -> str:
    """图里节点标签：人名/客户名等用短名称，单号类实体用编号，避免标签挤在一起。"""
    if label in {
        "customer", "employee", "department", "team", "product", "product_line", "lead",
    }:
        return _node_display(attrs, fallback)
    return str(attrs.get("_key") or _node_display(attrs, fallback))


def _fetch_node(label: str, key: str) -> dict[str, Any] | None:
    conn = _connect()
    r = conn.execute(
        f"MATCH (n:`{label}`) WHERE n._key = $key RETURN n LIMIT 1",
        {"key": key},
    )
    if not r.has_next():
        return None
    node = r.get_next()[0]
    return _plain(node) if isinstance(node, dict) else None


def _registry_row(pid: str) -> dict[str, Any] | None:
    conn = _pg_connect()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, type, name, source_table, status FROM entity_registry "
                "WHERE id = %s LIMIT 1",
                (pid,),
            )
            row = cur.fetchone()
    finally:
        conn.close()
    if not row:
        return None
    return {
        "id": row[0],
        "type": row[1],
        "name": row[2],
        "source_table": row[3],
        "status": row[4],
    }


def _visible_type(role: str, label: str | None) -> bool:
    return bool(label) and can_see_graph_label(role, label)


def resolve_entity(
    name: str, role: str, employee_id: str = ""
) -> dict[str, Any]:
    """把用户/模型给的名字解析为账本中的实体。

    返回 found / candidates / denied。精确 id、精确 name、别名、子串依次匹配；
    角色不可见的实体不返回内容，只在 hidden 中计数。
    """
    q = (name or "").strip()
    if not q:
        return {"found": None, "candidates": [], "denied": False, "hidden": 0,
                "error": "实体名为空"}

    conn = _pg_connect()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, type, name, status FROM entity_registry
                WHERE id ILIKE %s OR name = %s
                ORDER BY (id ILIKE %s) DESC, id
                LIMIT 12
                """,
                (q, q, q),
            )
            exact_rows = cur.fetchall()
            alias_rows: list[tuple] = []
            if not exact_rows:
                cur.execute(
                    """
                    SELECT r.id, r.type, r.name, r.status, a.method
                    FROM alias_evidence a
                    JOIN entity_registry r ON r.id = a.node_id
                    WHERE a.alias = %s
                    LIMIT 12
                    """,
                    (q,),
                )
                alias_rows = cur.fetchall()
            if not exact_rows and not alias_rows:
                cur.execute(
                    """
                    SELECT id, type, name, status FROM entity_registry
                    WHERE name ILIKE %s OR id ILIKE %s
                    ORDER BY (name ILIKE %s) DESC, id
                    LIMIT 24
                    """,
                    (f"%{q}%", f"%{q}%", f"%{q}%"),
                )
                exact_rows = cur.fetchall()
    finally:
        conn.close()

    raw: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in exact_rows:
        pid, ptype, pname, status = row[:4]
        key = str(pid)
        if key in seen:
            continue
        seen.add(key)
        raw.append({"id": pid, "type": ptype, "name": pname, "status": status})
    for row in alias_rows:
        pid, ptype, pname, status, method = row[:5]
        key = str(pid)
        if key in seen:
            continue
        seen.add(key)
        raw.append({"id": pid, "type": ptype, "name": pname, "status": status,
                    "alias_method": method})

    visible: list[dict[str, Any]] = []
    hidden = 0
    for item in raw:
        item["label"] = item["type"]
        item["label_cn"] = label_cn(item["type"])
        if sales_scope.graph_visible(
            role, item["type"], str(item["id"]), employee_id
        ):
            visible.append(item)
        else:
            hidden += 1

    # 精确 id/name 优先于模糊子串；别名标记为 alias。
    exact_visible = [item for item in visible if str(item["id"]).lower() == q.lower()
                     or item["name"] == q]
    if exact_visible:
        best = exact_visible[0]
        how = "exact"
        candidates = exact_visible
    elif alias_rows:
        best = visible[0] if visible else None
        how = "alias"
        candidates = visible
    elif visible:
        best = visible[0]
        how = "fuzzy"
        candidates = visible
    else:
        best = None
        how = None
        candidates = []

    result: dict[str, Any] = {
        "found": best,
        "how": how,
        "candidates": candidates,
        "denied": best is None and hidden > 0,
        "hidden": hidden,
        "error": None,
    }
    if best is None and hidden == 0:
        result["error"] = f"实体账本里没有 {q}"
    return result


def _relations_for(label: str) -> list[tuple[str, dict[str, Any], str]]:
    """返回 (关系表, 关系定义, direction)。direction 是 out/in。"""
    out = []
    for rel_name, spec in _relation_types().items():
        if spec.get("from") == label:
            out.append((rel_name, spec, "out"))
        if spec.get("to") == label:
            out.append((rel_name, spec, "in"))
    return out


def _raw_neighbors(
    label: str, key: str, rel_names: list[str] | None = None
) -> list[dict[str, Any]]:
    conn = _connect()
    out: list[dict[str, Any]] = []
    for rel_name, spec, direction in _relations_for(label):
        if rel_names is not None and rel_name not in rel_names:
            continue
        other_label = spec["to"] if direction == "out" else spec["from"]
        if direction == "out":
            query = (
                f"MATCH (a:`{label}` {{_key: $key}})-[e:`{rel_name}`]->(b:`{other_label}`) "
                "RETURN b"
            )
        else:
            query = (
                f"MATCH (a:`{other_label}`)-[e:`{rel_name}`]->(b:`{label}` {{_key: $key}}) "
                "RETURN a"
            )
        try:
            r = conn.execute(query, {"key": key})
        except Exception:
            continue
        while r.has_next():
            node = _plain(r.get_next()[0])
            if not isinstance(node, dict):
                continue
            out.append(
                {
                    "label": other_label,
                    "node": node,
                    "rel_name": rel_name,
                    "via": spec.get("via"),
                    "direction": direction,
                }
            )
    return out


def _node_payload(label: str, attrs: dict[str, Any], role: str) -> dict[str, Any]:
    safe = redact_attributes(role, label, attrs)
    return {
        "id": str(attrs.get("_key")),
        "label": _graph_label(label, attrs, str(attrs.get("_key"))),
        "type": label,
        "typeLabel": label_cn(label),
        "props": safe,
    }


def _fact_from_attr(
    label: str, key: str, node_name: str, attr: str, value: Any
) -> dict[str, Any]:
    return {
        "subject": node_name,
        "rel": attr,
        "object": value,
        "source": f"Kuzu:{label}.{attr}",
        "kind": "attribute",
        "attr": attr,
        "source_label": label,
        "source_label_cn": label_cn(label),
        "subject_key": key,
    }


def _fact_from_edge(
    label: str, key: str, node_name: str, neighbor: dict[str, Any]
) -> dict[str, Any]:
    other_label = neighbor["label"]
    other = neighbor["node"]
    other_name = _node_display(other, str(other.get("_key")))
    rel_name = neighbor["rel_name"]
    rel_zh = REL_ZH.get(rel_name, rel_name)
    direction = neighbor["direction"]
    if direction == "out":
        subject, obj = node_name, other_name
    else:
        subject, obj = other_name, node_name
    return {
        "subject": subject,
        "rel": rel_zh,
        "relation": rel_name,
        "via": neighbor.get("via"),
        "object": obj,
        "source": f"Kuzu:{rel_name}",
        "kind": "relation",
        "source_label": label if direction == "out" else other_label,
        "target_label": other_label if direction == "out" else label,
        "source_label_cn": label_cn(label if direction == "out" else other_label),
        "target_label_cn": label_cn(other_label if direction == "out" else label),
        "subject_key": key if direction == "out" else str(other.get("_key")),
    }


def _fact_matches(fact: dict[str, Any], what: str) -> bool:
    needle = what.strip().lower()
    if not needle:
        return True
    needles = [needle] + [
        alias.lower() for alias in WHAT_ALIASES.get(what.strip(), [])
    ]
    haystack = " ".join(
        str(fact.get(key) or "")
        for key in (
            "rel",
            "relation",
            "via",
            "attr",
            "object",
            "source",
            "source_label",
            "target_label",
            "source_label_cn",
            "target_label_cn",
        )
    ).lower()
    return any(item in haystack for item in needles)


def ask_kg(
    name: str,
    role: str,
    what: str = "",
    reverse: bool = False,
    limit: int = 80,
    include_graph: bool = True,
    employee_id: str = "",
) -> dict[str, Any]:
    with _LOCK:
        resolved = resolve_entity(name, role, employee_id)
        best = resolved["found"]
        candidate_list = resolved["candidates"]
        base: dict[str, Any] = {
            "tool": "ask_kg",
            "role": role,
            "query": name,
            "what": what or "",
            "reverse": bool(reverse),
            "entities": [
                {
                    "name": item["name"],
                    "id": item["id"],
                    "label": item["type"],
                    "label_cn": item["label_cn"],
                    "how": resolved.get("how") or "exact",
                }
                for item in candidate_list[:8]
            ],
            "facts": [],
            "n": 0,
            "note": "",
        }
        if best is None:
            if resolved["denied"]:
                base["error"] = "not_visible"
                base["note"] = "有匹配实体，但不在当前角色的可见范围；不要猜它的属性。"
            else:
                base["error"] = "not_found"
                base["note"] = resolved.get("error") or "实体账本里没有这个名字。"
            return base

        # 模糊命中多个候选时先不硬猜：把候选交回给 agent 决定/澄清。
        if resolved.get("how") == "fuzzy" and len(candidate_list) > 1:
            base["error"] = "ambiguous"
            base["candidates"] = [
                {"id": item["id"], "name": item["name"], "label": item["type"],
                 "label_cn": item["label_cn"]}
                for item in candidate_list[:10]
            ]
            base["note"] = (
                f"名字 {name} 匹配到多个实体（{len(candidate_list)} 个），"
                "先向用户确认是哪一条；候选已列在 candidates。"
            )
            return base

        label = best["type"]
        key = str(best["id"])
        node = _fetch_node(label, key)
        if node is None:
            base["error"] = "graph_missing"
            base["note"] = "实体账本里有，但图谱里没有对应节点（数据未同步）。"
            return base

        node_name = _node_display(node, key)
        raw_attrs = redact_attributes(role, label, node)
        facts: list[dict[str, Any]] = []
        for attr, value in raw_attrs.items():
            if value is None:
                continue
            facts.append(_fact_from_attr(label, key, node_name, attr, _plain(value)))

        neighbors = _raw_neighbors(label, key)
        incoming_visible = 0
        for neighbor in neighbors:
            neighbor_key = str((neighbor.get("node") or {}).get("_key") or "")
            if not sales_scope.graph_visible(
                role, neighbor["label"], neighbor_key, employee_id
            ):
                continue
            if neighbor["direction"] == "in":
                incoming_visible += 1
            if reverse and neighbor["direction"] != "in":
                continue
            if not reverse and neighbor["direction"] == "in":
                continue
            facts.append(_fact_from_edge(label, key, node_name, neighbor))

        what_text = (what or "").strip()
        if what_text:
            matched = [fact for fact in facts if _fact_matches(fact, what_text)]
            if matched:
                facts = matched
            else:
                base["note"] = (
                    f"what={what_text!r} 没有精确匹配到字段/关系，已返回该实体的全部事实，"
                    "请在结果里自己筛选，不要编造不存在的字段。"
                )

        # 属性在前、关系在后；结果有上限但 base["n"] 保留过滤后总数。
        facts.sort(key=lambda fact: (fact["kind"] != "attribute", fact["rel"]))
        total = len(facts)
        base["facts"] = facts[: max(1, min(int(limit or 80), 200))]
        base["n"] = total
        base["entity"] = {
            "id": best["id"],
            "type": label,
            "label_cn": label_cn(label),
            "name": best["name"],
            "how": resolved.get("how"),
        }
        base["node"] = _node_payload(label, node, role)
        note_parts = [
            f"按 {role} 的角色范围返回 {len(base['facts'])}/{total} 条事实"
            + ("（reverse=true，只列指向它的事实）" if reverse else "")
        ]
        if resolved.get("how") == "fuzzy":
            note_parts.append(f"名字是模糊匹配（{best['name']}），使用时请核对。")
        if not reverse and incoming_visible:
            note_parts.append(
                f"另有 {incoming_visible} 条指向该实体的入边（如合同/订单归属），"
                "需要时用 reverse=true 或 profile 查看"
            )
        if base["note"]:
            note_parts.append(base["note"])
        base["note"] = "；".join(note_parts) + "。"

        if include_graph:
            base["graph"] = subgraph_by_key(
                label, key, role, depth=1, employee_id=employee_id
            )
        return base


def entity_profile(
    name: str,
    role: str,
    what: str = "",
    limit: int = 160,
    include_graph: bool = True,
    employee_id: str = "",
    strict_what: bool = False,
) -> dict[str, Any]:
    """一个实体的一跳全量档案：属性 + 出入边，按关系类分组。

    与 ask_kg 的差别：ask_kg 默认只给出边、可 reverse 只查入边；
    profile 同时收属性、出边和入边，并按关系分组，适合「这个客户/人/项目有什么」。
    权限与 ask_kg 共用：实体可见性、销售个人范围、字段脱敏都在这里过滤。
    """
    with _LOCK:
        resolved = resolve_entity(name, role, employee_id)
        best = resolved["found"]
        candidate_list = resolved["candidates"]
        base: dict[str, Any] = {
            "tool": "profile",
            "role": role,
            "query": name,
            "what": what or "",
            "entities": [
                {
                    "name": item["name"],
                    "id": item["id"],
                    "label": item["type"],
                    "label_cn": item["label_cn"],
                    "how": resolved.get("how") or "exact",
                }
                for item in candidate_list[:8]
            ],
            "entity": None,
            "groups": [],
            "facts": [],
            "n": 0,
            "shown": 0,
            "note": "",
        }
        if best is None:
            if resolved["denied"]:
                base["error"] = "not_visible"
                base["note"] = "有匹配实体，但不在当前角色的可见范围；不能查看它的档案。"
            else:
                base["error"] = "not_found"
                base["note"] = resolved.get("error") or "实体账本里没有这个名字。"
            return base
        if resolved.get("how") == "fuzzy" and len(candidate_list) > 1:
            base["error"] = "ambiguous"
            base["candidates"] = [
                {"id": item["id"], "name": item["name"], "label": item["type"],
                 "label_cn": item["label_cn"]}
                for item in candidate_list[:10]
            ]
            base["note"] = (
                f"名字 {name} 匹配到多个实体（{len(candidate_list)} 个），"
                "先向用户确认是哪一条；候选已列在 candidates。"
            )
            return base

        label = best["type"]
        key = str(best["id"])
        node = _fetch_node(label, key)
        if node is None:
            base["error"] = "graph_missing"
            base["note"] = "实体账本里有，但图谱里没有对应节点（数据未同步）。"
            return base

        node_name = _node_display(node, key)
        safe = redact_attributes(role, label, node)
        facts: list[dict[str, Any]] = []
        for attr, value in safe.items():
            if value is None:
                continue
            fact = _fact_from_attr(label, key, node_name, attr, _plain(value))
            if attr in {
                "date", "sign_date", "received", "issued", "hire_date", "created",
                "publish_date", "start", "end", "order_date", "expiry_date",
                "online_date", "month", "quarter", "actual_end", "planned_end",
            }:
                fact["date"] = str(value)
            facts.append(fact)

        neighbor_rows = _raw_neighbors(label, key)
        for neighbor in neighbor_rows:
            neighbor_key = str((neighbor.get("node") or {}).get("_key") or "")
            if not sales_scope.graph_visible(
                role, neighbor["label"], neighbor_key, employee_id
            ):
                continue
            fact = _fact_from_edge(label, key, node_name, neighbor)
            fact["direction"] = (
                "out" if str(fact.get("subject_key") or key) == key else "in"
            )
            facts.append(fact)

        # 同一属性/关系可能从两侧遍历到（自环或重复边），按业务键去重。
        seen: set[tuple] = set()
        unique: list[dict[str, Any]] = []
        for fact in facts:
            k = (
                fact.get("kind"),
                fact.get("rel"),
                fact.get("object"),
                fact.get("source"),
                fact.get("subject_key"),
            )
            if k in seen:
                continue
            seen.add(k)
            unique.append(fact)
        facts = unique

        what_text = (what or "").strip()
        note_parts: list[str] = []
        if what_text:
            matched = [fact for fact in facts if _fact_matches(fact, what_text)]
            if matched:
                facts = matched
            elif strict_what:
                facts = []
                note_parts.append(f"维度 {what_text!r} 没有匹配的事实。")
            else:
                note_parts.append(
                    f"what={what_text!r} 没有精确匹配到字段/关系，已返回全部事实，"
                    "请在结果里自己筛选。"
                )

        facts.sort(
            key=lambda fact: (
                fact.get("kind") != "attribute",
                str(fact.get("rel") or ""),
                str(fact.get("object") or ""),
            )
        )
        total = len(facts)
        max_limit = max(1, min(int(limit or 160), 300))
        shown = facts[:max_limit]
        grouped: dict[str, list[dict[str, Any]]] = {}
        for fact in shown:
            rel = str(fact.get("rel") or fact.get("attr") or "其他")
            item = {
                "subject": fact.get("subject"),
                "rel": rel,
                "object": fact.get("object"),
                "source": fact.get("source"),
                "kind": fact.get("kind"),
                "direction": (
                    "attribute" if fact.get("kind") == "attribute"
                    else fact.get("direction") or "out"
                ),
            }
            if fact.get("relation"):
                item["relation"] = fact.get("relation")
            if fact.get("date"):
                item["date"] = fact.get("date")
            grouped.setdefault(rel, []).append(item)
        groups = [
            {"rel": rel, "n": len(items), "items": items}
            for rel, items in sorted(grouped.items(), key=lambda item: (-len(item[1]), item[0]))
        ]
        base.update(
            {
                "entity": {
                    "id": best["id"],
                    "type": label,
                    "label_cn": label_cn(label),
                    "name": best["name"],
                    "how": resolved.get("how"),
                },
                "facts": shown,
                "groups": groups,
                "n": total,
                "shown": len(shown),
                "note": "；".join(
                    [
                        f"按 {role} 的角色范围取到 {len(shown)}/{total} 条一跳事实，"
                        f"分为 {len(groups)} 组"
                    ]
                    + (
                        [f"名字是模糊匹配（{best['name']}），使用时请核对"]
                        if resolved.get("how") == "fuzzy"
                        else []
                    )
                    + note_parts
                ) + "。",
            }
        )
        if include_graph:
            base["graph"] = subgraph_by_key(
                label, key, role, depth=1, employee_id=employee_id
            )
        return base


def subgraph_by_key(
    label: str,
    key: str,
    role: str,
    depth: int | str | None = 2,
    max_nodes: int = 80,
    employee_id: str = "",
    expand_type: str | None = None,
) -> dict[str, Any]:
    root = _fetch_node(label, key)
    if root is None:
        return {"error": "图谱里没有实体", "nodes": [], "edges": []}
    if not sales_scope.graph_visible(role, label, key, employee_id):
        return {"error": "not_visible", "nodes": [], "edges": []}

    # 1 跳可见邻居数：自动深度与参考本体智能体 v2 一致（邻居少时自动展开到 3 跳）
    first_neighbors = [
        item for item in _raw_neighbors(label, key)
        if sales_scope.graph_visible(
            role, item["label"], str((item.get("node") or {}).get("_key") or ""), employee_id
        )
    ]
    degree_1hop = len(first_neighbors)
    n_types_1 = len({item["label"] for item in first_neighbors})
    if n_types_1 <= 2:
        per_type = 8
    elif degree_1hop < 15:
        per_type = 5
    elif degree_1hop <= 30:
        per_type = 4
    else:
        per_type = 3
    auto_depth = False
    if depth is None or str(depth).lower() in {"", "0", "auto"}:
        auto_depth = True
        depth = 3 if degree_1hop < 15 else 2
    else:
        try:
            depth = int(depth)
        except (TypeError, ValueError):
            depth = 2
    depth = max(1, min(depth, 3))

    seen: dict[tuple[str, str], dict[str, Any]] = {}
    frontier: list[tuple[str, str]] = [(label, key)]
    edges: dict[str, dict[str, Any]] = {}
    depths: dict[str, int] = {key: 0}
    folded: dict[str, int] = {}
    truncated = False
    max_real = max(1, max_nodes - 1)
    nb_cache: dict[tuple[str, str], list[dict[str, Any]]] = {
        (label, key): first_neighbors
    }

    for current_depth in range(1, depth + 1):
        if not frontier:
            break
        candidates: dict[str, list[dict[str, Any]]] = {}
        scheduled: set[str] = set()
        for cur_label, cur_key in frontier:
            if (cur_label, cur_key) not in nb_cache:
                nb_cache[(cur_label, cur_key)] = _raw_neighbors(cur_label, cur_key)
            for neighbor in nb_cache[(cur_label, cur_key)]:
                other_label = neighbor["label"]
                node = neighbor["node"]
                other_key = str(node.get("_key"))
                if other_key == key or other_key in depths or other_key in scheduled:
                    continue
                if not sales_scope.graph_visible(
                    role, other_label, other_key, employee_id
                ):
                    continue
                a, b = cur_key, other_key
                if neighbor["direction"] == "in":
                    a, b = b, a
                edge_id = f"{cur_key}|{neighbor['rel_name']}|{other_key}"
                edge = edges.get(edge_id) or {
                    "id": edge_id,
                    "source": a,
                    "target": b,
                    "label": REL_ZH.get(neighbor["rel_name"], neighbor["rel_name"]),
                }
                scheduled.add(other_key)
                candidates.setdefault(other_label, []).append(
                    {
                        "key": other_key,
                        "label": other_label,
                        "node": node,
                        "edge": edge,
                        "parent": cur_key,
                    }
                )

        next_frontier: list[tuple[str, str]] = []
        # 先按类型分组、再按配额裁剪，避免高基数类型挤光名额（与 v2 的配额 BFS 一致）
        for other_label, items in sorted(
            candidates.items(),
            key=lambda kv: (
                0 if (expand_type == kv[0] and current_depth == 1) else 1,
                -len(kv[1]),
                kv[0],
            ),
        ):
            if current_depth >= 2:
                per_parent: dict[str, int] = {}
                trimmed: list[dict[str, Any]] = []
                for item in items:
                    parent = item["parent"]
                    count = per_parent.get(parent, 0)
                    if count >= 3:
                        continue
                    per_parent[parent] = count + 1
                    trimmed.append(item)
                dropped_parent = len(items) - len(trimmed)
                if dropped_parent:
                    folded[f"{current_depth}:{other_label}"] = (
                        folded.get(f"{current_depth}:{other_label}", 0) + dropped_parent
                    )
                items = trimmed
            cap = 999 if (expand_type == other_label and current_depth == 1) else per_type
            keep, drop = items[:cap], items[cap:]
            if drop:
                folded[f"{current_depth}:{other_label}"] = (
                    folded.get(f"{current_depth}:{other_label}", 0) + len(drop)
                )
            for item in keep:
                if len(depths) >= max_real:
                    truncated = True
                    break
                other_key = item["key"]
                if other_key in depths:
                    continue
                depths[other_key] = current_depth
                seen[other_key] = {"label": other_label, "node": item["node"]}
                edges.setdefault(item["edge"]["id"], item["edge"])
                next_frontier.append((other_label, other_key))
            if truncated:
                break
        frontier = next_frontier
        if truncated:
            break

    seen.pop(key, None)
    nodes = [
        {**_node_payload(label, root, role), "depth": 0}
    ]
    for other_key, item in seen.items():
        payload = _node_payload(item["label"], item["node"], role)
        payload["depth"] = depths.get(other_key, 1)
        nodes.append(payload)
    # 被配额折叠的邻居用「+N 个类型」聚合节点呈现，前端点击可展开该类型
    for token, count in sorted(folded.items(), key=lambda item: item[0]):
        d_text, other_label = token.split(":", 1)
        d = int(d_text)
        nodes.append(
            {
                "id": f"agg:{d}:{other_label}",
                "label": f"+{count} 个{label_cn(other_label)}",
                "type": other_label,
                "typeLabel": label_cn(other_label),
                "depth": d,
                "props": {"count": str(count), "折叠": "是"},
                "agg": True,
                "count": count,
            }
        )
    node_ids = {node["id"] for node in nodes}
    edges_list = [
        edge for edge in edges.values()
        if edge["source"] in node_ids and edge["target"] in node_ids
    ]
    root_payload = nodes[0]
    by_depth: dict[str, int] = {}
    for node in nodes:
        by_depth[str(node.get("depth", 0))] = by_depth.get(str(node.get("depth", 0)), 0) + 1
    return {
        "center": {
            "id": root_payload["id"],
            "label": root_payload["label"],
            "type": root_payload["type"],
            "typeLabel": root_payload["typeLabel"],
        },
        "nodes": nodes,
        "edges": edges_list,
        "stats": {
            "nodes": len(nodes),
            "edges": len(edges_list),
            "depth": depth,
            "auto_depth": auto_depth,
            "degree_1hop": degree_1hop,
            "per_type": per_type,
            "folded": sum(folded.values()),
            "by_depth": by_depth,
            "truncated": truncated,
        },
    }


def subgraph(
    focus: str,
    role: str,
    depth: int | str | None = 2,
    max_nodes: int = 80,
    employee_id: str = "",
    expand_type: str | None = None,
) -> dict[str, Any]:
    with _LOCK:
        resolved = resolve_entity(focus, role, employee_id)
        best = resolved["found"]
        if best is None:
            if resolved["denied"]:
                return {"error": "该实体不在当前角色可见范围"}
            return {"error": resolved.get("error") or "没有找到这个实体"}
        data = subgraph_by_key(
            best["type"],
            str(best["id"]),
            role,
            depth,
            max_nodes,
            employee_id=employee_id,
            expand_type=expand_type,
        )
        if "error" not in data:
            data["center"]["label"] = best["name"]
            # 用账本里的名字作为根节点显示名
            for node in data["nodes"]:
                if node["id"] == str(best["id"]):
                    node["label"] = best["name"]
        return data


def search_entities(
    q: str, role: str, limit: int = 16, employee_id: str = ""
) -> dict[str, Any]:
    text = (q or "").strip()
    if not text:
        return {"items": []}
    conn = _pg_connect()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, type, name FROM entity_registry
                WHERE name ILIKE %s OR id ILIKE %s
                ORDER BY (lower(name) = lower(%s)) DESC, length(name), id
                LIMIT 60
                """,
                (f"%{text}%", f"%{text}%", text),
            )
            rows = cur.fetchall()
    finally:
        conn.close()
    items = []
    for pid, ptype, pname in rows:
        if not sales_scope.graph_visible(role, ptype, str(pid), employee_id):
            continue
        items.append(
            {
                "id": pid,
                "label": pname,
                "type": ptype,
                "typeLabel": label_cn(ptype),
            }
        )
        if len(items) >= limit:
            break
    return {"items": items}


def mentioned_entities(
    text: str, role: str, limit: int = 2, employee_id: str = ""
) -> list[dict[str, Any]]:
    """找出问题里直接出现的实体名，供系统预检索 ask_kg 使用。

    这是给 agent 省一轮实体解析的提示，不是替 agent 做判断；最终仍由
    ask_kg + 角色过滤返回事实。只接受长度 >= 2 的实体名，长名字优先。
    """
    global _MENTION_CACHE
    question = (text or "").strip()
    if not question:
        return []
    now = time.time()
    if _MENTION_CACHE is None or now - _MENTION_CACHE[0] > 60:
        conn = _pg_connect()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT id, type, name FROM entity_registry "
                    "WHERE length(name) >= 2 ORDER BY length(name) DESC, id"
                )
                rows = [(str(pid), str(ptype), str(pname)) for pid, ptype, pname in cur.fetchall()]
        finally:
            conn.close()
        _MENTION_CACHE = (now, rows)
    rows = _MENTION_CACHE[1]
    selected: list[dict[str, Any]] = []
    used_ids: set[str] = set()
    used_names: list[str] = []
    for pid, ptype, pname in rows:
        if not sales_scope.graph_visible(role, ptype, str(pid), employee_id):
            continue
        if pname not in question:
            continue
        # 一个名字包含另一个已选名字时只保留更长的那个，避免“字节跳动”
        # 和“字节跳动·框架合同…”同时触发两条事实查询。
        if any(pname == other or pname in other for other in used_names):
            continue
        if pid in used_ids:
            continue
        used_ids.add(pid)
        used_names.append(pname)
        selected.append(
            {
                "id": pid,
                "type": ptype,
                "name": pname,
                "label_cn": label_cn(ptype),
            }
        )
        if len(selected) >= limit:
            break
    return selected


def warmup(roles: tuple[str, ...] = ("boss", "admin", "rd")) -> None:
    """启动时后台预热实体名索引与角色图谱目录缓存。"""
    try:
        mentioned_entities("预热", "boss", limit=1)
    except Exception:
        pass
    for role in roles:
        try:
            catalog(role)
        except Exception:
            pass


def catalog(role: str, employee_id: str = "") -> dict[str, Any]:
    """图谱目录：当前角色能看到的类、关系和数量。"""
    now = time.time()
    cache_key = f"{role}|{employee_id}" if role == "sales" else role
    cached = _CATALOG_CACHE.get(cache_key)
    if cached and now - cached[0] < 30:
        return cached[1]
    sales_scope_data = (
        sales_scope.ownership(employee_id) if role == "sales" else None
    )
    with _LOCK:
        conn = _connect()
        classes: list[dict[str, Any]] = []
        predicates: list[dict[str, Any]] = []
        hidden_classes = 0
        node_counts: dict[str, int] = {}
        # 一次拿全类别的节点数；失败时按类逐个兜底。
        try:
            r = conn.execute("MATCH (n) RETURN label(n) AS lb, count(*) AS n")
            while r.has_next():
                lb, n = r.get_next()
                node_counts[str(lb)] = int(n)
        except Exception:
            node_counts = {}
        for label in _node_types():
            if not can_see_graph_label(role, label):
                hidden_classes += 1
                continue
            if sales_scope_data is not None and label not in sales_scope.SHARED_GRAPH_LABELS:
                count = len(sales_scope_data["ids"].get(label, set()))
            else:
                count = node_counts.get(label)
                if count is None:
                    try:
                        r = conn.execute(f"MATCH (n:`{label}`) RETURN count(n)")
                        count = int(r.get_next()[0]) if r.has_next() else 0
                    except Exception:
                        count = 0
            classes.append({"cls": label_cn(label), "type": label, "n": count})
        for rel_name, spec in _relation_types().items():
            if not can_see_graph_label(role, spec["from"]) or not can_see_graph_label(
                role, spec["to"]
            ):
                continue
            try:
                r = conn.execute(f"MATCH ()-[e:`{rel_name}`]->() RETURN count(e)")
                n = int(r.get_next()[0]) if r.has_next() else 0
            except Exception:
                n = 0
            if sales_scope_data is not None:
                n = 0
            predicates.append(
                {
                    "rel": REL_ZH.get(rel_name, rel_name),
                    "relation": rel_name,
                    "from": spec["from"],
                    "to": spec["to"],
                    "via": spec.get("via"),
                    "n": n,
                }
            )
        data = {
            "classes": sorted(classes, key=lambda item: (-item["n"], item["type"])),
            "predicates": sorted(predicates, key=lambda item: (-item["n"], item["relation"])),
            "hidden_classes": hidden_classes,
            "labels": graph_labels(role),
        }
    _CATALOG_CACHE[cache_key] = (now, data)
    return data
