# -*- coding: utf-8 -*-
"""可视化层：多跳关系网、最短路径、右栏载荷。

从 main.py 拆出（单文件 3200 行已到维护极限）。
"""
from __future__ import annotations

import contextvars
import json
import os
import re
import sqlite3
import time
import urllib.request
from collections import defaultdict
from datetime import date, datetime
from pathlib import Path
from typing import Any
from .kg_config import (PROCESS_TYPES, TYPE_DOMAIN, display_name, guard,
                            metric_for, rel_cn, type_cn, visible_types)
from .kg_store import get_db, search_object_by_name


REL_PRI = {
    "belongs_to": 0, "for": 0, "signed_with": 0, "has_skill": 0,
    "pays": 1, "issued_for": 1, "includes": 1, "trains": 1, "uses": 1, "powers": 1,
    "delivers": 1, "based_on": 1, "held_by": 1, "handled_by": 1, "improves": 1, "paid_to": 1,
    "authored_by": 2, "created_by": 2, "reviews": 2, "assigned_to": 2, "about": 2,
    "concludes": 2, "derives_from": 2, "refunds": 2,
    "related_to": 3, "has_tag": 3, "annotates": 3,
}
MAX_BLOCKS = int(os.environ.get("KG_MAX_BLOCKS", "60"))
PER_PARENT_TYPE = 3          # 每个父节点对同一类型最多贡献几个
DEPTH_LOW_DEG = 15           # 一跳邻居少于此值 → 自动加到 3 跳


def _neighbors(con: sqlite3.Connection, key: tuple[str, str], limit: int = 400) -> list[tuple]:
    t, i = key
    out: list[tuple] = []
    for r in con.execute(
        "SELECT to_type,to_id,relation_type FROM relation_instance "
        "WHERE from_type=? AND from_id=? LIMIT ?", (t, i, limit)
    ):
        out.append(((r["to_type"], r["to_id"]), r["relation_type"], "out"))
    for r in con.execute(
        "SELECT from_type,from_id,relation_type FROM relation_instance "
        "WHERE to_type=? AND to_id=? LIMIT ?", (t, i, limit)
    ):
        out.append(((r["from_type"], r["from_id"]), r["relation_type"], "in"))
    return out


def _fetch_meta(con: sqlite3.Connection, keys) -> dict[tuple[str, str], dict]:
    by_type: dict[str, list[str]] = defaultdict(list)
    for t, i in keys:
        by_type[t].append(i)
    meta: dict[tuple[str, str], dict] = {}
    for t, ids in by_type.items():
        uniq = list(dict.fromkeys(ids))
        for c in range(0, len(uniq), 400):
            part = uniq[c:c + 400]
            ph = ",".join("?" * len(part))
            for r in con.execute(
                f"SELECT object_type,object_id,name,properties FROM object_instance "
                f"WHERE object_type=? AND object_id IN ({ph})", [t, *part]
            ):
                props = json.loads(r["properties"] or "{}")
                k = (r["object_type"], r["object_id"])
                meta[k] = {
                    "name": display_name(t, r["object_id"], r["name"], props),
                    "props": props,
                }
    return meta


def _node_payload(key: tuple[str, str], depth: int, meta: dict) -> dict:
    t, i = key
    m = meta.get(key, {})
    return {
        "key": f"{t}|{i}", "type": t, "id": i,
        "type_cn": type_cn(t),
        "name": m.get("name", i), "depth": depth,
        "domain": TYPE_DOMAIN.get(t, "other"),
        "process": t in PROCESS_TYPES,
    }


def build_subgraph(center: tuple[str, str], role: str, depth: int | None = None,
                   per_type: int | None = None, max_blocks: int = MAX_BLOCKS,
                   expand_type: str | None = None) -> dict:
    """
    配额 BFS。关键：**先按类型分组、再按配额裁剪** ——
    若先按每节点邻居数截断，高基数类型（如 deploy_record）会按字母序吃光名额，
    把真正的核心类型（task/order）挤掉。
    """
    ctype, cid = center
    if not guard(ctype, role):
        return {"blocked": True, "reason": f"角色 {role} 无权查看「{ctype}」",
                "center": None, "nodes": [], "edges": []}

    con = get_db()
    try:
        center_meta = _fetch_meta(con, [center])
        if center not in center_meta:
            return {"blocked": True, "reason": "对象不存在", "center": None,
                    "nodes": [], "edges": []}

        first_nb = _neighbors(con, center)
        visible_first = [n for n in first_nb if guard(n[0][0], role)]
        hidden_perm = len(first_nb) - len(visible_first)
        d1 = len(visible_first)
        n_types_1 = len({n[0][0] for n in visible_first})

        if depth is None:
            depth = 3 if d1 < DEPTH_LOW_DEG else 2
        depth = max(1, min(3, int(depth)))
        if per_type is None:
            # 邻居类型少（如模型→实验）→ 单类型要多给名额，否则图太稀
            if n_types_1 <= 2:
                per_type = 8
            elif d1 < DEPTH_LOW_DEG:
                per_type = 5
            elif d1 <= 30:
                per_type = 4
            else:
                per_type = 3

        seen: dict[tuple, int] = {center: 0}
        real: list[tuple] = [center]
        agg: list[tuple] = []
        edges: list[dict] = []
        folded: dict[str, int] = defaultdict(int)
        frontier = [center]
        nb_cache: dict[tuple, list] = {center: first_nb}

        for d in range(1, depth + 1):
            by_type: dict[str, dict[tuple, tuple]] = defaultdict(dict)
            for node in frontier:
                if node not in nb_cache:
                    nb_cache[node] = _neighbors(con, node)
                per: dict[str, list] = defaultdict(list)
                for k, rel, direction in nb_cache[node]:
                    if k in seen or k == node:
                        continue
                    if not guard(k[0], role):
                        hidden_perm += 1
                        continue
                    per[k[0]].append((k, rel, direction))
                for t, items in per.items():
                    # 第 1 跳只有一个父节点，per_parent 不该成为瓶颈；全局 per_type 才是约束
                    cap = 999 if d == 1 else PER_PARENT_TYPE
                    items.sort(key=lambda x: (REL_PRI.get(x[1], 5), x[0][1]))
                    for k, rel, direction in items[:cap]:
                        by_type[t].setdefault(k, (rel, direction, node))

            nxt: list[tuple] = []
            for t, items in sorted(by_type.items(), key=lambda kv: -len(kv[1])):
                ordered = sorted(items.items(),
                                 key=lambda kv: (REL_PRI.get(kv[1][0], 5), kv[0][1]))
                cap = 999 if (expand_type == t and d == 1) else per_type
                keep, drop = ordered[:cap], ordered[cap:]
                if drop:
                    folded[f"{d}:{t}"] += len(drop)
                    agg.append((d, t, len(drop)))
                for k, (rel, direction, parent) in keep:
                    if k in seen:
                        continue
                    seen[k] = d
                    real.append(k)
                    edges.append({"source": f"{parent[0]}|{parent[1]}",
                                  "target": f"{k[0]}|{k[1]}",
                                  "relation": rel, "relation_cn": rel_cn(rel),
                                  "dir": direction})
                    nxt.append(k)
            frontier = nxt
            if len(real) + len(agg) >= max_blocks:
                break

        meta = _fetch_meta(con, real)
        nodes = [_node_payload(k, seen[k], meta) for k in real]
        for d, t, cnt in agg:
            nodes.append({
                "key": f"agg|{d}|{t}", "type": t, "type_cn": type_cn(t),
                "id": f"agg-{d}-{t}",
                "name": f"+{cnt} 个{type_cn(t)}", "depth": d,
                "domain": TYPE_DOMAIN.get(t, "other"), "agg": True, "count": cnt,
            })
        by_depth: dict[str, int] = defaultdict(int)
        for k, d in seen.items():
            by_depth[str(d)] += 1
        return {
            "blocked": False,
            "center": _node_payload(center, 0, meta),
            "nodes": nodes,
            "edges": edges,
            "stats": {
                "depth": depth, "per_type": per_type, "max_blocks": max_blocks,
                "degree_1hop": d1, "shown": len(nodes), "folded": sum(folded.values()),
                "hidden_by_permission": hidden_perm,
                "by_depth": dict(by_depth),
                "truncated": len(nodes) >= max_blocks,
                "auto_depth": depth == (3 if d1 < DEPTH_LOW_DEG else 2),
            },
        }
    finally:
        con.close()


def build_path(a: tuple[str, str], b: tuple[str, str], role: str, max_hops: int = 4) -> dict:
    """双向 BFS 最短路径：只画路径上的节点（多跳业务问题的正确打开方式）"""
    for k in (a, b):
        if not guard(k[0], role):
            return {"blocked": True, "reason": f"角色 {role} 无权查看「{k[0]}」", "nodes": [], "edges": []}
    con = get_db()
    try:
        meta_all = _fetch_meta(con, [a, b])
        if a not in meta_all or b not in meta_all:
            return {"blocked": True, "reason": "端点对象不存在", "nodes": [], "edges": []}

        front_a: dict[tuple | None, tuple | None] = {a: None}
        front_b: dict[tuple | None, tuple | None] = {b: None}
        rel_a: dict[tuple, str] = {}
        rel_b: dict[tuple, str] = {}
        blocked_types: dict[str, int] = defaultdict(int)
        meet = None

        for _ in range(max_hops):
            if meet:
                break
            for front, other, rels in ((front_a, front_b, rel_a), (front_b, front_a, rel_b)):
                new_front: dict[tuple, tuple] = {}
                for node in list(front.keys()):
                    if node is None:
                        continue
                    for k, rel, _direction in _neighbors(con, node):
                        if not guard(k[0], role):
                            blocked_types[k[0]] += 1
                            continue
                        if k in front or k in new_front:
                            continue
                        new_front[k] = node
                        rels[k] = rel
                        if k in other:
                            meet = k
                            break
                    if meet:
                        break
                front.update(new_front)
                if meet:
                    break

        if not meet:
            blocked_hint = ""
            if blocked_types:
                top = sorted(blocked_types.items(), key=lambda x: -x[1])[:3]
                blocked_hint = "；可能被权限截断的中间类型：" + ", ".join(f"{t}×{n}" for t, n in top)
            return {"blocked": False, "found": False, "nodes": [], "edges": [],
                    "reason": f"{max_hops} 跳内未找到通路{blocked_hint}",
                    "blocked_types": dict(blocked_types)}

        # 双向探测只用来圈定范围；真正的路径在范围内做单源 BFS。
        # 否则两个前沿重叠时回溯会绕圈 → 出现重复节点、跳数超过上限。
        visited = set(front_a) | set(front_b) | {a, b}
        parent: dict[tuple, tuple | None] = {a: None}
        rels: dict[tuple, str] = {}
        queue = [a]
        while queue:
            node = queue.pop(0)
            if node == b:
                break
            for k, rel, _direction in _neighbors(con, node):
                if k in parent or k not in visited or not guard(k[0], role):
                    continue
                parent[k] = node
                rels[k] = rel
                queue.append(k)

        if b not in parent:
            return {"blocked": False, "found": False, "nodes": [], "edges": [],
                    "reason": f"{max_hops} 跳内未找到通路",
                    "blocked_types": dict(blocked_types)}

        keys: list[tuple] = []
        cur: tuple | None = b
        while cur is not None:
            keys.append(cur)
            cur = parent.get(cur)
        keys.reverse()
        if len(keys) - 1 > max_hops:
            return {"blocked": False, "found": False, "nodes": [], "edges": [],
                    "reason": f"最短通路需要 {len(keys) - 1} 跳，超过上限 {max_hops}",
                    "blocked_types": dict(blocked_types)}

        edges: list[dict] = []
        for i in range(1, len(keys)):
            edges.append({"source": f"{keys[i-1][0]}|{keys[i-1][1]}",
                          "target": f"{keys[i][0]}|{keys[i][1]}",
                          "relation": rels.get(keys[i], ""),
                  "relation_cn": rel_cn(rels.get(keys[i], "")), "dir": "out"})

        meta = _fetch_meta(con, keys)
        nodes = [_node_payload(k, i, meta) for i, k in enumerate(keys)]
        return {"blocked": False, "found": True, "hops": len(keys) - 1,
                "nodes": nodes, "edges": edges,
                "stats": {"shown": len(nodes), "hops": len(keys) - 1}}
    finally:
        con.close()


def _fmt_cn(val: Any, unit: str = "元") -> str:
    try:
        v = float(val)
    except (TypeError, ValueError):
        return str(val)
    if unit == "元":
        if abs(v) >= 1e8:
            return f"{v / 1e8:,.2f} 亿"
        if abs(v) >= 1e4:
            return f"{v / 1e4:,.2f} 万"
        return f"{v:,.0f} 元"
    if unit == "条":
        return f"{v:,.0f} 条"
    return f"{v:,.1f}{unit}"


def build_viz(question: str, role: str, parsed: dict, result: dict) -> dict | None:
    """严格模式的可视化载荷：无数据 → None（右栏保持关闭，页面维持干净）"""
    if not result.get("success"):
        return None
    data = result.get("data")
    intent = parsed.get("intent", "")
    hit = metric_for(question)
    cards: list[dict] = []
    chart = None

    rows = data if isinstance(data, list) else []
    numeric = [(r.get("group") or r.get("name") or "", r.get("value"))
               for r in rows if isinstance(r, dict) and r.get("value") is not None]
    numeric = [(g, v) for g, v in numeric if isinstance(v, (int, float))]

    if numeric:
        total = sum(v for _, v in numeric)
        # 单位/标签优先用规划器给的（计数 vs 金额差别很大：
        # 168 份合同不能写成"168 元"，指标键 contract_amount 也不能直接露给用户）
        unit = result.get("agg_unit") or (hit[1].get("unit", "元") if hit else "元")
        if result.get("agg_label"):
            label = result["agg_label"]
        elif hit:
            label = (hit[1].get("aliases") or [hit[0]])[0]
        else:
            label = "合计"
        cards.append({"label": f"{label} 合计", "value": total, "fmt": _fmt_cn(total, unit)})
        if len(numeric) >= 2:
            top = sorted(numeric, key=lambda x: -x[1])[:10]
            chart = {
                "type": "bar", "unit": unit,
                "categories": [g or "—" for g, _ in top],
                "series": [{"name": label, "data": [v for _, v in top]}],
                "horizontal": intent == "ranking",
            }
    _total = result.get("total")
    _shown = len(numeric) if numeric else (len(data) if isinstance(data, list) else 0)
    if _total is None:
        _total = _shown
    _rec = (f"共 {_total} 条（显示前 {_shown} 条）" if _total > _shown else f"{_total} 条")
    if numeric and len(numeric) >= 2:
        cards.append({"label": "记录数", "value": _total, "fmt": _rec})
    elif isinstance(data, list):
        cards.append({"label": "记录数", "value": _total, "fmt": _rec})
    elif isinstance(data, dict):
        for k, v in list((data.get("properties") or {}).items())[:4]:
            cards.append({"label": str(k), "value": v, "fmt": str(v)})

    # 图谱：只用「具名」实体做中心。
    # 类型词（"产品""合同""客户"）不是具体对象，拿它去 LIKE 搜会随机命中一个，
    # 于是问"Q3各产品线营收"却画出某个产品的关系网——纯误导，宁可不画。
    graph = None
    vis = visible_types(role)
    center_ent = next((e for e in parsed.get("entities", [])
                       if e.get("type") in vis and e.get("kind") == "named"), None)
    if center_ent and center_ent.get("type") not in ("_query",):
        found = search_object_by_name(center_ent["type"], center_ent["name"], limit=1,
                                      allowed_types=vis)
        if found:
            graph = build_subgraph((found[0]["type"], found[0]["id"]), role)
    if graph is None:
        graph = build_evidence_subgraph(question, role, result.get("evidence") or [], vis)

    # 多跳答案：把**目标类型**的节点放到中心。
    # 否则问"这个项目有什么 bug"时，中心仍是项目，用户看到的是项目的关系网，
    # 会以为系统没跳到 bug 上。
    _hops = [r for r in rows if isinstance(r, dict) and r.get("hop") and r.get("type")]
    if _hops:
        _g2 = build_subgraph((_hops[0]["type"], _hops[0]["id"]), role)
        if _g2:
            graph = _g2

    if not cards and not graph and not chart:
        return None
    return {
        "kind": "+".join(x for x, ok in (("cards", bool(cards)), ("chart", bool(chart)),
                                         ("graph", bool(graph))) if ok),
        "cards": cards, "chart": chart, "graph": graph,
        "metric": hit[0] if hit else None,
    }


def build_evidence_subgraph(question: str, role: str, evidence: list, vis: frozenset) -> dict | None:
    """把「问题」当中心节点，证据记录挂一圈，再各带 1 跳真实邻居 → 溯源图"""
    keys: list[tuple[str, str]] = []
    for e in evidence:
        t, i = e.get("type"), e.get("id")
        if t and i and guard(t, role) and (t, i) not in keys:
            keys.append((t, i))
        if len(keys) >= 12:
            break
    if not keys:
        return None
    con = get_db()
    try:
        meta = _fetch_meta(con, keys)
        nodes = [{"key": "_q", "type": "_query", "id": "q", "name": question[:40],
                  "depth": 0, "domain": "query", "process": False}]
        edges = []
        seen = set(keys)
        by_type: dict[str, int] = defaultdict(int)
        for k in keys:
            nodes.append({**_node_payload(k, 1, meta), "highlight": True})
            edges.append({"source": "_q", "target": f"{k[0]}|{k[1]}",
                          "relation": "命中", "dir": "out"})
            by_type[k[0]] += 1
            if len(nodes) >= MAX_BLOCKS - 10:
                break
        # 每个证据节点补 1 跳真实邻居（每类型最多 2 个）
        extra_budget = MAX_BLOCKS - len(nodes)
        for k in keys:
            if extra_budget <= 0:
                break
            per: dict[str, int] = defaultdict(int)
            for nb, rel, _d in _neighbors(con, k, limit=60):
                if nb in seen or not guard(nb[0], role) or per[nb[0]] >= 2:
                    continue
                seen.add(nb)
                per[nb[0]] += 1
                extra_budget -= 1
                nodes.append(_node_payload(nb, 2, _fetch_meta(con, [nb])))
                edges.append({"source": f"{k[0]}|{k[1]}", "target": f"{nb[0]}|{nb[1]}",
                              "relation": rel, "relation_cn": rel_cn(rel), "dir": "out"})
                if extra_budget <= 0:
                    break
        return {
            "blocked": False,
            "center": nodes[0],
            "nodes": nodes, "edges": edges,
            "stats": {"shown": len(nodes), "evidence": len(keys),
                      "by_type": dict(by_type), "mode": "evidence"},
        }
    finally:
        con.close()


# 图谱相关 HTTP 路由在 main.py（本模块只提供纯函数）

