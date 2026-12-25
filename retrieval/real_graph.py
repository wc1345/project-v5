# -*- coding: utf-8 -*-
"""真实企业独立图谱检索（v5_export/kuzu_real/real.kuzu + ontology/real_ontology.json）。

- 只读打开独立真实图，不读取模拟图 `v5_export/kuzu/v5.kuzu`；
- 节点/关系定义来自 `ontology/real_ontology.json`（8 类节点 / 11 类关系）；
- 实体解析/搜索使用 `v5_real.real_entity_registry` 与 `real_alias_evidence`（脱敏名称）；
- 只有持有 `v5_real.real_user_permissions.data:real` 的真实域账号可读。
Kuzu 0.11 在 Windows 上打不开含中文的绝对路径：先切到项目根，再用相对 ASCII 路径。
"""
from __future__ import annotations

import json
import os
import threading
from decimal import Decimal
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
GRAPH_PATH = os.environ.get("V5_REAL_GRAPH_PATH", "v5_export/kuzu_real/real.kuzu")
ONTOLOGY_PATH = ROOT / "ontology" / "real_ontology.json"
REAL_DB = os.environ.get("V5_REAL_PG_DB", "v5_real")

_LOCK = threading.RLock()
_CONN = None
_DB = None
_ONTOLOGY: dict[str, Any] | None = None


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
            raise FileNotFoundError(f"真实 Kùzu 图不存在：{path}")
        _DB = kuzu.Database(path, read_only=True)
        _CONN = kuzu.Connection(_DB)
        return _CONN


def clear_cache() -> None:
    global _CONN, _DB, _ONTOLOGY
    with _LOCK:
        for obj in (_CONN, _DB):
            try:
                if obj is not None:
                    obj.close()
            except Exception:  # noqa: BLE001
                pass
        _CONN = None
        _DB = None
        _ONTOLOGY = None


def _ontology() -> dict[str, Any]:
    global _ONTOLOGY
    if _ONTOLOGY is None:
        _ONTOLOGY = json.loads(ONTOLOGY_PATH.read_text(encoding="utf-8"))
    return _ONTOLOGY


def _node_types() -> dict[str, dict[str, Any]]:
    return _ontology().get("node_types") or {}


def _relation_types() -> dict[str, dict[str, Any]]:
    return _ontology().get("relation_types") or {}


def label_cn(label: str) -> str:
    return (_node_types().get(label) or {}).get("label_cn") or label


def rel_cn(rel: str) -> str:
    return (_relation_types().get(rel) or {}).get("label_cn") or rel


def _plain(value: Any) -> Any:
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (list, tuple)):
        return [_plain(x) for x in value]
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in value.items()}
    if hasattr(value, "isoformat"):
        try:
            return value.isoformat()
        except Exception:  # noqa: BLE001
            return str(value)
    return value


def _pg():
    pw = os.environ.get("V5_PG_PASSWORD")
    kw = {
        "dbname": REAL_DB,
        "user": os.environ.get("V5_REAL_PG_USER", "postgres"),
        "host": os.environ.get("V5_PG_HOST", "127.0.0.1"),
        "port": int(os.environ.get("V5_PG_PORT", "5432")),
        "connect_timeout": 5,
    }
    if pw:
        kw["password"] = pw
    import psycopg2

    return psycopg2.connect(**kw)


def authorize(uid: str) -> dict:
    """校验真实域独立权限 data:real；无权限抛 PermissionError。"""
    uid = str(uid or "").strip()
    if not uid:
        raise PermissionError("缺少真实域账号")
    conn = _pg()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT a.uid, a.display_name, a.dept, a.position "
                "FROM real_user_permissions p JOIN real_accounts a ON a.uid = p.uid "
                "WHERE p.uid = %s AND p.perm = 'data:real' AND a.status = 'active'",
                (uid,),
            )
            row = cur.fetchone()
    finally:
        conn.close()
    if not row:
        raise PermissionError(f"账号 {uid} 没有真实数据域权限 data:real（独立真实图谱仅真实账号可读）")
    return {"uid": row[0], "name": row[1], "dept": row[2], "position": row[3]}


# ---------------- 实体解析 / 搜索 ----------------

def resolve_entity(name: str) -> dict[str, Any]:
    q = str(name or "").strip()
    if not q:
        return {"found": None, "how": None, "candidates": [], "error": "实体名为空"}
    conn = _pg()
    rows: list[tuple] = []
    how = None
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, type, name FROM real_entity_registry "
                "WHERE id = %s OR name = %s ORDER BY (id = %s) DESC, length(name), id LIMIT 12",
                (q, q, q),
            )
            rows = cur.fetchall()
            if rows:
                how = "exact"
            else:
                cur.execute(
                    "SELECT r.id, r.type, r.name FROM real_alias_evidence a "
                    "JOIN real_entity_registry r ON r.id = a.node_id "
                    "WHERE a.alias = %s ORDER BY r.id LIMIT 12",
                    (q,),
                )
                rows = cur.fetchall()
                if rows:
                    how = "alias"
            if not rows:
                cur.execute(
                    "SELECT id, type, name FROM real_entity_registry "
                    "WHERE name ILIKE %s OR id ILIKE %s "
                    "ORDER BY (lower(name) = lower(%s)) DESC, length(name), id LIMIT 24",
                    (f"%{q}%", f"%{q}%", q),
                )
                rows = cur.fetchall()
                if rows:
                    how = "fuzzy"
            if not rows:
                cur.execute(
                    "SELECT r.id, r.type, r.name FROM real_alias_evidence a "
                    "JOIN real_entity_registry r ON r.id = a.node_id "
                    "WHERE a.alias ILIKE %s ORDER BY length(a.alias), r.id LIMIT 24",
                    (f"%{q}%",),
                )
                rows = cur.fetchall()
                if rows:
                    how = "alias_fuzzy"
    finally:
        conn.close()
    seen: set[str] = set()
    candidates: list[dict] = []
    for pid, ptype, pname in rows:
        key = str(pid)
        if key in seen:
            continue
        seen.add(key)
        candidates.append({"id": key, "type": ptype, "name": pname, "label_cn": label_cn(ptype)})
    if not candidates:
        # 兜底：按图节点 _key 直接找（条款/规则等不一定进注册表）
        kuzu_found = _resolve_by_kuzu_key(q)
        if kuzu_found:
            return {"found": kuzu_found, "how": "graph_key", "candidates": [kuzu_found], "error": None}
        return {"found": None, "how": None, "candidates": [], "error": f"真实图谱里没有 {q}"}
    return {"found": candidates[0], "how": how, "candidates": candidates, "error": None}


def _resolve_by_kuzu_key(q: str) -> dict | None:
    try:
        conn = _connect()
    except Exception:  # noqa: BLE001
        return None
    for label in _node_types():
        try:
            r = conn.execute(
                f"MATCH (n:`{label}`) WHERE n._key = $q RETURN n LIMIT 1", {"q": q}
            )
        except Exception:  # noqa: BLE001
            continue
        if r.has_next():
            node = _plain(r.get_next()[0])
            if isinstance(node, dict):
                return {"id": str(node.get("_key")), "type": label,
                        "name": _node_display(label, node), "label_cn": label_cn(label)}
    return None


def search_entities(q: str, uid: str, limit: int = 16) -> dict[str, Any]:
    """真实图谱实体搜索（供前端 /api/graph/search 与 MCP 使用）。"""
    authorize(uid)
    text = str(q or "").strip()
    if not text:
        return {"items": []}
    conn = _pg()
    rows: list[tuple] = []
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, type, name FROM real_entity_registry "
                "WHERE name ILIKE %s OR id ILIKE %s "
                "ORDER BY (lower(name) = lower(%s)) DESC, length(name), id LIMIT 60",
                (f"%{text}%", f"%{text}%", text),
            )
            rows = cur.fetchall()
            cur.execute(
                "SELECT r.id, r.type, r.name FROM real_alias_evidence a "
                "JOIN real_entity_registry r ON r.id = a.node_id "
                "WHERE a.alias ILIKE %s ORDER BY (lower(a.alias) = lower(%s)) DESC, length(a.alias), r.id LIMIT 40",
                (f"%{text}%", text),
            )
            rows += cur.fetchall()
    finally:
        conn.close()
    out: list[dict] = []
    seen: set[str] = set()
    for pid, ptype, pname in rows:
        key = str(pid)
        if key in seen:
            continue
        seen.add(key)
        out.append({"id": key, "label": pname, "type": ptype, "typeLabel": label_cn(ptype)})
        if len(out) >= max(1, min(int(limit or 16), 60)):
            break
    return {"items": out}


# ---------------- 图遍历 ----------------

def _fetch_node(label: str, key: str) -> dict[str, Any] | None:
    r = _connect().execute(
        f"MATCH (n:`{label}`) WHERE n._key = $key RETURN n LIMIT 1", {"key": key}
    )
    if not r.has_next():
        return None
    node = _plain(r.get_next()[0])
    return node if isinstance(node, dict) else None


def _relations_for(label: str) -> list[tuple[str, dict[str, Any], str]]:
    out = []
    for rel_name, spec in _relation_types().items():
        if spec.get("from") == label:
            out.append((rel_name, spec, "out"))
        if spec.get("to") == label:
            out.append((rel_name, spec, "in"))
    return out


def _raw_neighbors(label: str, key: str) -> list[dict[str, Any]]:
    conn = _connect()
    out: list[dict[str, Any]] = []
    for rel_name, spec, direction in _relations_for(label):
        other_label = spec.get("to") if direction == "out" else spec.get("from")
        if direction == "out":
            query = (f"MATCH (a:`{label}` {{_key: $key}})-[e:`{rel_name}`]->(b:`{other_label}`) "
                     "RETURN b")
        else:
            query = (f"MATCH (a:`{other_label}`)-[e:`{rel_name}`]->(b:`{label}` {{_key: $key}}) "
                     "RETURN a")
        try:
            r = conn.execute(query, {"key": key})
        except Exception:  # noqa: BLE001
            continue
        while r.has_next():
            node = _plain(r.get_next()[0])
            if not isinstance(node, dict):
                continue
            out.append({
                "label": other_label, "node": node, "rel_name": rel_name,
                "direction": direction,
            })
    return out


def _node_display(label: str, attrs: dict[str, Any]) -> str:
    key = str(attrs.get("_key") or "")
    if label == "Employee":
        return str(attrs.get("display_name") or attrs.get("uid") or key)
    if label == "Department":
        return str(attrs.get("name") or key)
    if label == "Position":
        return str(attrs.get("name") or key)
    if label == "GovernanceRole":
        role = str(attrs.get("role") or "")
        holder = str(attrs.get("holder_display") or "")
        return f"{role}·{holder}".strip("·") or key
    if label == "PolicyDocument":
        return str(attrs.get("title") or key)
    if label == "PolicyClause":
        h = str(attrs.get("heading") or attrs.get("chunk_id") or key)
        return h if len(h) <= 44 else h[:42] + "…"
    if label == "ApprovalScenario":
        return str(attrs.get("name") or attrs.get("kind") or key)
    if label == "PolicyRule":
        return str(attrs.get("name") or attrs.get("rule_key") or key)
    return str(attrs.get("name") or attrs.get("title") or key)


def _node_payload(label: str, attrs: dict[str, Any]) -> dict[str, Any]:
    props: dict[str, Any] = {}
    for k, v in (attrs or {}).items():
        if k in ("_key", "_id", "_label", "_src", "_dst", "sha256"):
            continue
        if k == "text" and isinstance(v, str) and len(v) > 300:
            v = v[:300] + "…"
        props[str(k)] = _plain(v)
    return {
        "id": str(attrs.get("_key")),
        "label": _node_display(label, attrs),
        "type": label,
        "typeLabel": label_cn(label),
        "props": props,
    }


_ORG_LABELS = ("Department", "Employee", "Position", "GovernanceRole")
_ORG_ALIASES = {"组织架构", "公司组织架构", "整体人员架构", "人员架构", "公司架构", "全员",
                "公司", "组织", "全公司人员架构", "组织关系"}
_ORG_QUESTION_KEYS = ("组织架构", "人员架构", "公司架构", "组织图", "公司组织", "整体人员",
                      "组织关系", "汇报关系", "人员构成", "全员架构")
_DEPT_ALIASES = {"我们部门", "本部门", "我的部门", "我部门", "我们组的成员", "我们组", "部门成员"}


def _user_dept(uid: str) -> str:
    conn = _pg()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT department FROM real_employee WHERE uid=%s LIMIT 1", (str(uid),))
            r = cur.fetchone()
            return str(r[0]) if r and r[0] else ""
    except Exception:  # noqa: BLE001
        return ""
    finally:
        conn.close()


def org_overview(uid: str) -> dict[str, Any]:
    """公司整体组织架构图（部门 + 员工 + 岗位 + 治理角色，全部来自真实客户独立图）。"""
    authorize(uid)
    conn = _connect()
    nodes: list[dict[str, Any]] = []
    by_key: dict[str, dict[str, Any]] = {}
    for label in _ORG_LABELS:
        try:
            r = conn.execute(f"MATCH (n:`{label}`) RETURN n")
        except Exception:  # noqa: BLE001
            continue
        while r.has_next():
            attrs = _plain(r.get_next()[0])
            if not isinstance(attrs, dict):
                continue
            payload = _node_payload(label, attrs)
            payload["depth"] = 1
            nodes.append(payload)
            by_key[payload["id"]] = {"label": label, "payload": payload}
    edges: list[dict[str, Any]] = []
    seen: set[str] = set()
    for rel_name, spec in _relation_types().items():
        frm, to = spec.get("from"), spec.get("to")
        if frm not in _ORG_LABELS or to not in _ORG_LABELS:
            continue
        try:
            r = conn.execute(f"MATCH (a:`{frm}`)-[e:`{rel_name}`]->(b:`{to}`) RETURN a._key, b._key")
        except Exception:  # noqa: BLE001
            continue
        while r.has_next():
            row = r.get_next()
            a, b = str(row[0]), str(row[1])
            eid = f"{a}|{rel_name}|{b}"
            if eid in seen:
                continue
            seen.add(eid)
            edges.append({"id": eid, "source": a, "target": b, "label": rel_cn(rel_name)})
    node_ids = {n["id"] for n in nodes}
    edges = [e for e in edges if e["source"] in node_ids and e["target"] in node_ids]
    center_node = (
        next((n for n in nodes if n.get("label") == "总经办"), None)
        or next((n for n in nodes if n.get("label") == "蒋总"), None)
        or (nodes[0] if nodes else None)
    )
    for n in nodes:
        if center_node and n["id"] == center_node["id"]:
            n["depth"] = 0
    by_depth: dict[str, int] = {}
    for n in nodes:
        by_depth[str(n.get("depth", 1))] = by_depth.get(str(n.get("depth", 1)), 0) + 1
    center = {
        "id": center_node["id"], "label": "公司组织架构",
        "type": center_node["type"], "typeLabel": center_node["typeLabel"],
    } if center_node else {"id": "", "label": "公司组织架构", "type": "Department"}
    return {
        "center": center,
        "nodes": nodes,
        "edges": edges,
        "stats": {
            "nodes": len(nodes), "edges": len(edges), "depth": 2,
            "auto_depth": False, "degree_1hop": len(nodes),
            "by_depth": by_depth, "truncated": False, "mode": "org",
        },
    }


def auto_subgraph(question: str, uid: str) -> dict[str, Any] | None:
    """问答结果没有显式图谱时，按问题自动挑一个真实子图（组织/部门/岗位/人物/制度）。"""
    authorize(uid)
    q = str(question or "").strip()
    if not q:
        return None
    if any(k in q for k in _ORG_QUESTION_KEYS) or (
        any(k in q for k in ("公司", "全公司")) and any(k in q for k in ("架构", "人员", "成员", "部门", "组织"))
    ):
        return org_overview(uid)
    if any(k in q for k in _DEPT_ALIASES):
        dept = _user_dept(uid)
        if dept:
            g = subgraph(dept, uid, depth=2)
            if not g.get("error"):
                return g
    conn = _pg()
    rows: list[tuple] = []
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, type, name FROM real_entity_registry "
                "WHERE length(name) >= 2 AND strpos(%s, name) > 0 "
                "ORDER BY length(name) DESC, id LIMIT 5",
                (q,),
            )
            rows = cur.fetchall()
            if not rows:
                cur.execute(
                    "SELECT r.id, r.type, r.name FROM real_alias_evidence a "
                    "JOIN real_entity_registry r ON r.id = a.node_id "
                    "WHERE length(a.alias) >= 2 AND strpos(%s, a.alias) > 0 "
                    "ORDER BY length(a.alias) DESC, r.id LIMIT 5",
                    (q,),
                )
                rows = cur.fetchall()
            if not rows:
                cur.execute(
                    "SELECT id, type, name FROM real_entity_registry "
                    "WHERE length(name) >= 3 AND strpos(%s, left(name, length(name) - 1)) > 0 "
                    "ORDER BY length(name) DESC, id LIMIT 5",
                    (q,),
                )
                rows = cur.fetchall()
    finally:
        conn.close()
    for pid, _ptype, _pname in rows:
        g = subgraph(str(pid), uid, depth=2)
        if g.get("nodes"):
            return g
    return None


def subgraph(focus: str, uid: str, depth: int | str | None = 2,
             max_nodes: int = 80, expand_type: str | None = None) -> dict[str, Any]:
    """以 focus（名称或 id）为中心展开真实图谱子图，返回前端 GraphData 结构。"""
    authorize(uid)
    f = str(focus or "").strip()
    if f in _ORG_ALIASES:
        return org_overview(uid)
    if f in _DEPT_ALIASES:
        dept = _user_dept(uid)
        if dept:
            focus = dept
    res = resolve_entity(focus)
    best = res.get("found")
    if not best:
        return {"error": res.get("error") or f"真实图谱里没有实体 {focus}", "nodes": [], "edges": []}
    label, key = str(best["type"]), str(best["id"])
    root = _fetch_node(label, key)
    if root is None:
        return {"error": f"真实图谱里没有节点 {focus}", "nodes": [], "edges": []}

    first_neighbors = _raw_neighbors(label, key)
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

    seen: dict[str, dict[str, Any]] = {}
    edges: dict[str, dict[str, Any]] = {}
    depths: dict[str, int] = {key: 0}
    truncated = False
    max_real = max(1, int(max_nodes) - 1)
    nb_cache: dict[tuple[str, str], list[dict[str, Any]]] = {(label, key): first_neighbors}

    frontier: list[tuple[str, str]] = [(label, key)]
    for cur_depth in range(1, depth + 1):
        if not frontier:
            break
        candidates: dict[str, list[dict[str, Any]]] = {}
        scheduled: set[str] = set()
        for cur_label, cur_key in frontier:
            for neighbor in nb_cache.get((cur_label, cur_key)) or _raw_neighbors(cur_label, cur_key):
                other_label = neighbor["label"]
                node = neighbor["node"]
                other_key = str(node.get("_key") or "")
                if not other_key or other_key == key or other_key in depths or other_key in scheduled:
                    continue
                a, b = cur_key, other_key
                if neighbor["direction"] == "in":
                    a, b = b, a
                edge_id = f"{cur_key}|{neighbor['rel_name']}|{other_key}"
                edge = edges.get(edge_id) or {
                    "id": edge_id, "source": a, "target": b,
                    "label": rel_cn(neighbor["rel_name"]),
                }
                scheduled.add(other_key)
                candidates.setdefault(other_label, []).append({
                    "key": other_key, "label": other_label, "node": node,
                    "edge": edge, "parent": cur_key,
                })
        next_frontier: list[tuple[str, str]] = []
        for other_label, items in sorted(
            candidates.items(),
            key=lambda kv: (
                0 if (expand_type == kv[0] and cur_depth == 1) else 1,
                -len(kv[1]), kv[0],
            ),
        ):
            cap = 999 if (expand_type == other_label and cur_depth == 1) else per_type
            keep = items[:cap]
            for item in keep:
                if len(depths) >= max_real:
                    truncated = True
                    break
                other_key = item["key"]
                if other_key in depths:
                    continue
                depths[other_key] = cur_depth
                seen[other_key] = {"label": other_label, "node": item["node"]}
                edges.setdefault(item["edge"]["id"], item["edge"])
                next_frontier.append((other_label, other_key))
            if truncated:
                break
        frontier = next_frontier
        if truncated:
            break

    nodes = [{**_node_payload(label, root), "depth": 0}]
    for other_key, item in seen.items():
        payload = _node_payload(item["label"], item["node"])
        payload["depth"] = depths.get(other_key, 1)
        nodes.append(payload)
    node_ids = {n["id"] for n in nodes}
    edges_list = [e for e in edges.values() if e["source"] in node_ids and e["target"] in node_ids]
    by_depth: dict[str, int] = {}
    for n in nodes:
        by_depth[str(n.get("depth", 0))] = by_depth.get(str(n.get("depth", 0)), 0) + 1
    root_payload = nodes[0]
    return {
        "center": {
            "id": root_payload["id"], "label": root_payload["label"],
            "type": root_payload["type"], "typeLabel": root_payload["typeLabel"],
        },
        "nodes": nodes,
        "edges": edges_list,
        "stats": {
            "nodes": len(nodes), "edges": len(edges_list), "depth": depth,
            "auto_depth": auto_depth, "degree_1hop": degree_1hop,
            "per_type": per_type, "by_depth": by_depth, "truncated": truncated,
        },
    }
