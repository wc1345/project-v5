# -*- coding: utf-8 -*-
"""kg_tools.py — 图谱能力对外工具（供 DSH / MCP / HTTP 编排调用）

把引擎里写死的取数逻辑抽成 4 个受约束工具，让 harness 负责"选工具、多步调用、汇总"：
  kg_search      按名称/属性找对象
  kg_spec_query  受约束 QuerySpec 的计数/求和/分组
  kg_walk        沿关系遍历（支持 1–3 跳，真正的 BFS）
  kg_evidence    取证据子图
  kg_enumerate   枚举（对象清单 / 声明维度取值）
  kg_text_search 关键词检索（对象名称/属性；P4 扩展文档块）
  kg_cite        引用卡片（对象级；P4 扩展 doc_id+section）
  kg_answer      确定性引擎兜底（agent 工具链无解时才用）

所有工具都：只读、按角色注入权限、返回 JSON 可序列化结果。
S2 收敛：参数 Schema 校验（非法参数直接拒绝）+ 闸门装饰器（角色无效/越权一律拦下）。
"""
import functools
import json
import re

from .kg_config import ROLE_CONFIG, display_name, perm_clause, type_cn, visible_types
from .kg_spec import SpecError, SEMANTIC, compile_sql
from .kg_store import get_db, search_object_by_name

ROLES = frozenset(ROLE_CONFIG.keys())
DISPATCH: dict[str, callable] = {}


def _provenance_ids(obs: list[dict]) -> tuple[set[str], set[int]]:
    """收集前序工具真正返回过的对象 id 与文档块 id。"""
    obj_ids: set[str] = set()
    chunk_ids: set[int] = set()
    for o in obs or []:
        res = o.get("result") or {}
        for it in res.get("items") or []:
            if it.get("chunk_id") is not None:
                try:
                    chunk_ids.add(int(it["chunk_id"]))
                except (TypeError, ValueError):
                    pass
            oid = it.get("id") or it.get("object_id") or it.get("doc_id")
            if oid:
                obj_ids.add(str(oid))
        for p in res.get("paths") or []:
            if p.get("id"):
                obj_ids.add(str(p["id"]))
        for r in res.get("rows") or []:
            oid = r.get("object_id") or r.get("id")
            if oid:
                obj_ids.add(str(oid))
        for n in res.get("nodes") or []:
            oid = n.get("object_id") or n.get("id")
            if oid:
                obj_ids.add(str(oid))
        for c in res.get("citations") or []:
            oid = c.get("object_id") or c.get("id") or c.get("doc_id")
            if oid:
                obj_ids.add(str(oid))
    return obj_ids, chunk_ids


def check_provenance(name: str, args: dict, obs: list[dict]) -> str | None:
    """P3.6 调用来源校验：参数里的 id 必须来自前序工具结果。

    只约束"跨工具引用"的参数，不改变工具本身的 Schema：
      kg_walk.object_id  ← kg_search / kg_walk 的 items / paths
      kg_evidence.ids    ← 前序 items / paths / nodes / citations
      kg_cite.ids        ← 前序对象 id；chunk_ids ← kg_text_search 的 chunk_id
    """
    obj_ids, chunk_ids = _provenance_ids(obs)
    if name == "kg_walk":
        oid = str(args.get("object_id") or "")
        if oid and oid not in obj_ids:
            return f"provenance：kg_walk.object_id={oid} 不是前序工具返回的对象"
    elif name == "kg_evidence":
        bad = [str(i) for i in args.get("ids") or [] if str(i) not in obj_ids]
        if bad:
            return f"provenance：kg_evidence.ids 含未出现过的对象 {bad[:3]}"
    elif name == "kg_cite":
        if args.get("chunk_ids"):
            bad = []
            for cid in args["chunk_ids"]:
                try:
                    if int(cid) not in chunk_ids:
                        bad.append(cid)
                except (TypeError, ValueError):
                    bad.append(cid)
            if bad:
                return f"provenance：kg_cite.chunk_ids 含未检索到的块 {bad[:3]}"
        elif args.get("ids"):
            bad = [str(i) for i in args["ids"] if str(i) not in obj_ids]
            if bad:
                return f"provenance：kg_cite.ids 含未出现过的对象 {bad[:3]}"
    return None


def _rows(con, sql, params):
    return [dict(r) for r in con.execute(sql, params).fetchall()]


def tool(name: str):
    """闸门装饰器：角色校验 + role 注入 contextvar + 异常转 error。

    任何入口（MCP / HTTP / 进程内）都绕不过这一层；角色缺失或非法直接拒绝。
    """
    def deco(fn):
        @functools.wraps(fn)
        def wrapper(role, *args, **kwargs):
            if role not in ROLES:
                return {"error": f"角色 {role!r} 无效（可选：{sorted(ROLES)}）"}
            from .kg_config import _ROLE_VAR
            token = _ROLE_VAR.set(role)
            try:
                return fn(role, *args, **kwargs)
            except SpecError as e:
                return {"error": f"spec 不合规：{e}"}
            except Exception as e:  # noqa: BLE001
                return {"error": f"{type(e).__name__}: {e}"}
            finally:
                _ROLE_VAR.reset(token)
        DISPATCH[name] = wrapper
        return wrapper
    return deco


@tool("kg_search")
def kg_search(role: str, object_type: str, keyword: str, limit: int = 10) -> dict:
    if object_type not in visible_types(role):
        return {"error": f"角色 {role} 无权访问 {object_type}"}
    rows = search_object_by_name(object_type, keyword, limit=limit)
    return {"object_type": object_type, "count": len(rows),
            # 员工/客户的中文名在 properties 里，name 列常常只是编码
            "items": [{"id": r["id"],
                       "name": display_name(object_type, r["id"], r["name"],
                                            r.get("properties") or {})}
                      for r in rows]}


@tool("kg_spec_query")
def kg_spec_query(role: str, spec: dict) -> dict:
    if spec.get("object_type") not in visible_types(role):
        return {"error": f"角色 {role} 无权访问 {spec.get('object_type')}"}
    sql, params = compile_sql(spec, role)
    con = get_db()
    try:
        rows = _rows(con, sql, params)
        # 分组值是编码（TEAM-009 / DEP-004）时补中文名，避免把编码抛给调用方
        grp = spec.get("group_by")
        vmap = ((SEMANTIC.get(spec.get("object_type")) or {}).get("value_maps") or {}).get(grp)
        if vmap and rows and "grp" in rows[0]:
            otype, field = vmap
            codes = [r["grp"] for r in rows if r.get("grp")]
            names: dict[str, str] = {}
            if codes:
                marks = ",".join("?" * len(codes))
                for r in con.execute(
                        f"SELECT object_id, name FROM object_instance "
                        f"WHERE object_type=? AND object_id IN ({marks})",
                        (otype, *codes)).fetchall():
                    names[r["object_id"]] = r["name"]
            for r in rows:
                r["grp_name"] = names.get(r.get("grp"), r.get("grp"))
    finally:
        con.close()
    return {"spec": spec, "rows": rows, "count": len(rows)}


@tool("kg_walk")
def kg_walk(role: str, object_type: str, object_id: str,
            target_type: str | None = None, max_hops: int = 2, limit: int = 50) -> dict:
    """真正的多跳遍历（BFS）。之前的 walk_edges 签名有 max_hops 但只查一跳。"""
    vis = visible_types(role)
    if object_type not in vis:
        return {"error": f"角色 {role} 无权访问 {object_type}"}
    if target_type and target_type not in vis:
        return {"error": f"角色 {role} 无权访问 {target_type}"}
    max_hops = max(1, min(int(max_hops), 3))
    guard_edges = 0

    def _hit():
        return sum(1 for p in paths if not target_type or p["type"] == target_type)

    con = get_db()
    try:
        # 目标定向：按关系模式算"每个类型到目标的距离"，扩张时优先近的、
        # 每跳只保留前 FRONTIER_CAP 个节点。
        # 不用双向闭包（那会把 git_commit 之类也拉进来，第 2 跳爆到 2 万节点）。
        dist: dict[str, int] = {}
        if target_type:
            pairs = [(r[0], r[1]) for r in con.execute(
                "SELECT DISTINCT from_type, to_type FROM relation_instance")]
            dist = {target_type: 0}
            for d in range(1, max_hops + 2):
                grow = {a for a, b in pairs if b in dist and a not in dist}
                grow |= {b for a, b in pairs if a in dist and b not in dist}
                for t in grow:
                    dist[t] = d

        FRONTIER_CAP = 400

        def _expandable(t: str) -> bool:
            return (not target_type) or (t in dist)

        visited = {(object_type, object_id)}
        frontier = [(object_type, object_id)]
        paths: list[dict] = []
        for hop in range(1, max_hops + 1):
            nxt = []
            for ft, fid in frontier:
                edges = _rows(con, (
                    "SELECT from_type, from_id, to_type, to_id, relation_type "
                    "FROM relation_instance WHERE (from_type=? AND from_id=?) "
                    "UNION ALL "
                    "SELECT from_type, from_id, to_type, to_id, relation_type "
                    "FROM relation_instance WHERE (to_type=? AND to_id=?)"),
                    (ft, fid, ft, fid))
                for e in edges:
                    is_from = (e["from_type"] == ft and e["from_id"] == fid)
                    tt, tid = (e["to_type"], e["to_id"]) if is_from else (e["from_type"], e["from_id"])
                    if tt not in vis or (tt, tid) in visited:
                        continue
                    if not _expandable(tt):
                        continue          # 与目标无关的类型不展开，避免扇出爆炸
                    visited.add((tt, tid))
                    paths.append({"hop": hop, "type": tt, "id": tid,
                                  "relation": e["relation_type"],
                                  "direction": "out" if is_from else "in"})
                    nxt.append((tt, tid))
                    guard_edges += 1
                    # 按"命中的目标数"截断，而不是总边数：
                    # CUST-001 有 104 条边，前几条全是联系人，按总数截断会永远拿不到合同
                    if _hit() >= limit or guard_edges > 100000:
                        break
                if _hit() >= limit or guard_edges > 100000:
                    break
            # 优先展开"离目标更近"的类型，并限制每跳宽度，防止扇出爆炸
            if target_type:
                nxt.sort(key=lambda x: dist.get(x[0], 99))
            frontier = nxt[:FRONTIER_CAP]
            if not frontier or _hit() >= limit or guard_edges > 100000:
                break
            if target_type and any(p["type"] == target_type for p in paths):
                break

        matched = [p for p in paths if not target_type or p["type"] == target_type]
        names = {}
        if matched:
            ids = [p["id"] for p in matched[:limit]]
            marks = ",".join("?" * len(ids))
            # 行级权限：salary_record 这类 sensitive 行对非 boss 必须过滤掉，
            # 否则沿关系跳两跳就能绕过类型级可见性
            clause, cparams = perm_clause()
            allowed = set()
            for r in con.execute(
                    f"SELECT object_type, object_id, name, properties FROM object_instance "
                    f"WHERE object_id IN ({marks}) AND {clause}",
                    (*ids, *cparams)).fetchall():
                row = dict(r)
                names[row["object_id"]] = display_name(
                    row["object_type"], row["object_id"], row["name"],
                    json.loads(row.get("properties") or "{}"))
                allowed.add(row["object_id"])
            matched = [p for p in matched if p["id"] in allowed]
        for p in matched:
            p["name"] = names.get(p["id"], "")
        return {"start": {"type": object_type, "id": object_id},
                "target_type": target_type, "max_hops": max_hops,
                "count": len(matched), "total": len(matched),
                "paths": matched[:limit]}
    finally:
        con.close()


@tool("kg_evidence")
def kg_evidence(role: str, ids: list[str], limit: int = 20) -> dict:
    """取证据子图：节点 + 边，供前端渲染或给模型看。"""
    vis = visible_types(role)
    ids = [str(i) for i in (ids or [])][:limit]
    if not ids:
        return {"nodes": [], "edges": []}
    clause, params = perm_clause()
    marks = ",".join("?" * len(ids))
    con = get_db()
    try:
        nodes = _rows(con, (
            f"SELECT object_type, object_id, name, properties, effective_from "
            f"FROM object_instance WHERE object_id IN ({marks}) AND {clause}"),
            (*ids, *params))
        nodes = [n for n in nodes if n["object_type"] in vis]
        keep = {n["object_id"] for n in nodes}
        edges = []
        if keep:
            id_list = list(keep)
            m2 = ",".join("?" * len(id_list))
            edges = _rows(con, (
                f"SELECT from_type, from_id, to_type, to_id, relation_type "
                f"FROM relation_instance WHERE from_id IN ({m2}) OR to_id IN ({m2})"),
                (*id_list, *id_list))
            edges = [e for e in edges
                     if e["from_type"] in vis and e["to_type"] in vis]
        # 去重 + 按关系类型分组，每类限量：否则 CUST-001 的 104 条边里
        # 大量 followup/lead 的 about 边会把真正的合同、订单挤掉
        seen = set()
        groups: dict[str, list[dict]] = {}
        for e in edges:
            key = (e["from_type"], e["from_id"], e["to_type"], e["to_id"], e["relation_type"])
            if key in seen:
                continue
            seen.add(key)
            # 两端都在种子集合里的边最相关，排同组最前
            e["_internal"] = (e["from_id"] in keep and e["to_id"] in keep)
            groups.setdefault(e["relation_type"], []).append(e)
        picked = []
        for rel, items in sorted(groups.items(), key=lambda kv: -len(kv[1])):
            items.sort(key=lambda x: (not x["_internal"], x["from_id"]))
            picked.extend(items[:2])                 # 每类最多 2 条
            if len(picked) >= limit * 2:
                break
        edges = picked
        for n in nodes:
            n["type_cn"] = type_cn(n["object_type"])
            n["properties"] = json.loads(n.get("properties") or "{}")
        return {"nodes": nodes[:limit], "edges": edges[:limit * 2],
                "relation_groups": {k: len(v) for k, v in groups.items()}}
    finally:
        con.close()


def _like_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


@tool("kg_enumerate")
def kg_enumerate(role: str, object_type: str, dimension: str | None = None,
                 limit: int = 50, filters: list | None = None) -> dict:
    """枚举：不给 dimension 时列对象；给了则按声明维度分组计数。

    filters 支持等值过滤（如 cont_type=试用合同），用于“试用合同有哪些”；
    列表分支同时返回过滤后的总数，避免把 LIMIT 当成总数（曾把 61 条答成 50 个）。
    """
    vis = visible_types(role)
    if object_type not in vis:
        return {"error": f"角色 {role} 无权访问 {object_type}"}
    sem = SEMANTIC.get(object_type) or {}
    clause, cparams = perm_clause(role)
    where = [clause]
    wparams: list = list(cparams)
    for f in filters or []:
        field = str((f or {}).get("field") or "")
        if (f or {}).get("op") != "eq" or not re.fullmatch(r"[a-z_]+", field):
            continue
        where.append(f"json_extract(properties, '$.{field}') = ?")
        wparams.append(f.get("value"))
    where_sql = " AND ".join(where)
    con = get_db()
    try:
        total = con.execute(
            f"SELECT COUNT(*) FROM object_instance WHERE object_type=? AND {where_sql}",
            (object_type, *wparams)).fetchone()[0]
        if dimension:
            if dimension not in (sem.get("dimensions") or {}):
                return {"error": f"{object_type} 未声明维度 {dimension}"
                                 f"（可选：{list(sem.get('dimensions') or {})}）"}
            rows = _rows(con, (
                f"SELECT json_extract(properties, '$.{dimension}') AS value, "
                f"COUNT(*) AS count FROM object_instance "
                f"WHERE object_type=? AND {where_sql} "
                f"GROUP BY value HAVING value IS NOT NULL "
                f"ORDER BY count DESC, value LIMIT ?"),
                (object_type, *wparams, limit))
            vmap = (sem.get("value_maps") or {}).get(dimension)
            if vmap and rows:
                otype, field = vmap
                codes = [r["value"] for r in rows if r.get("value")]
                names = {}
                if codes:
                    marks = ",".join("?" * len(codes))
                    for r in con.execute(
                            f"SELECT object_id, {field} AS label FROM object_instance "
                            f"WHERE object_type=? AND object_id IN ({marks})",
                            (otype, *codes)).fetchall():
                        names[r["object_id"]] = r["label"]
                for r in rows:
                    r["label"] = names.get(r.get("value"), r.get("value"))
            else:
                for r in rows:
                    r["label"] = r.get("value")
            return {"object_type": object_type, "dimension": dimension,
                    "values": rows, "total": len(rows), "count": total,
                    "note": f"枚举 {object_type}.{dimension}，返回 {len(rows)} 组"}
        rows = _rows(con, (
            f"SELECT object_id AS value, name AS label, properties "
            f"FROM object_instance WHERE object_type=? AND {where_sql} "
            f"ORDER BY name LIMIT ?"),
            (object_type, *wparams, limit))
        # 交易类的 name 列常常只是编码（合同 HT-0001），展示名要按 display_name 取标题
        for r in rows:
            props = json.loads(r.pop("properties", None) or "{}")
            if not r.get("label") or r["label"] == r["value"]:
                r["label"] = display_name(object_type, r["value"], r.get("label"), props)
        return {"object_type": object_type, "dimension": None,
                "values": rows, "total": len(rows), "count": total,
                "note": f"列出 {object_type} 共 {total} 个（返回前 {len(rows)} 个）"}
    finally:
        con.close()


@tool("kg_text_search")
def kg_text_search(role: str, query: str, top_k: int = 5,
                   object_type: str | None = None, mode: str = "auto",
                   domain: str | None = None, doc_type: str | None = None,
                   section: str | None = None) -> dict:
    """关键词检索：mode=doc 查文档块；object 查对象；auto 先对象后文档。"""
    q = (query or "").strip()
    if not q:
        return {"error": "query 不能为空"}
    if mode not in ("auto", "doc", "object"):
        return {"error": f"mode={mode} 非法（auto/doc/object）"}
    vis = visible_types(role)

    if mode == "doc":
        from .kg_rag import anchor_doc_family, ensure_section, has_index, search_docs
        if has_index():
            # 先按全文召回文档，再把指定章节块补进来；
            # 不能一开始就硬过滤章节，否则"教训写在原因段"的文档会被挤掉。
            res = search_docs(role, q, top_k, domain, doc_type)
            if section:
                # 题目点名的文档族没排到首位时，先按族补召回（采购规范 → 采购制度），
                # 再回补章节；否则会把「代码规范」的教训当成采购制度的教训。
                res = anchor_doc_family(role, q, res, section, top_k, domain, doc_type)
                items = ensure_section(role, section, res.get("items") or [], top_k)
                res = dict(res)
                res["items"] = items
                res["total"] = len(items)
                res["note"] = (res.get("note") or "") + f" · 章节回补 {section}"
            if res.get("items") or mode == "doc":
                return res
        return {"items": [], "total": 0, "note": "文档索引未构建或 0 命中"}

    if object_type:
        if object_type not in vis:
            return {"error": f"角色 {role} 无权访问 {object_type}"}
        types = [object_type]
    else:
        types = sorted(vis)
    if not types:
        return {"items": [], "total": 0, "note": "当前角色没有可见类型"}
    clause, cparams = perm_clause(role)
    marks = ",".join("?" * len(types))
    like = f"%{_like_escape(q)}%"
    con = get_db()
    try:
        rows = _rows(con, (
            f"SELECT object_type, object_id, name, properties FROM object_instance "
            f"WHERE object_type IN ({marks}) "
            f"AND (name LIKE ? ESCAPE '\\' OR properties LIKE ? ESCAPE '\\') "
            f"AND {clause} "
            f"ORDER BY CASE "
            f"  WHEN json_extract(properties,'$.name') = ? THEN 0 "
            f"  WHEN json_extract(properties,'$.title') = ? THEN 0 "
            f"  WHEN json_extract(properties,'$.name') LIKE ? ESCAPE '\\' THEN 1 "
            f"  WHEN json_extract(properties,'$.title') LIKE ? ESCAPE '\\' THEN 1 "
            f"  WHEN name LIKE ? ESCAPE '\\' THEN 2 ELSE 3 END, name "
            f"LIMIT ?"),
            (*types, like, like, *cparams, q, q, like, like, like, top_k))
        items = []
        for r in rows:
            props = json.loads(r["properties"] or "{}")
            pname = str(props.get("name") or props.get("title") or "")
            name_hit = q in (r["name"] or "") or q in pname
            snippet = (pname if q in pname
                       else (r["name"] if q in (r["name"] or "")
                             else (r["properties"] or "")[:160]))
            items.append({
                "object_type": r["object_type"], "object_id": r["object_id"],
                "name": display_name(r["object_type"], r["object_id"], r["name"], props),
                "type_cn": type_cn(r["object_type"]),
                "snippet": snippet, "score": 1.0 if name_hit else 0.6,
                "source": "object",
            })
        if items or mode == "object":
            return {"items": items, "total": len(items),
                    "note": f"在 {len(types)} 个可见类型中检索「{q}」，命中 {len(items)} 条"}
        from .kg_rag import has_index, search_docs
        if has_index():
            return search_docs(role, q, top_k, domain, doc_type)
        return {"items": [], "total": 0,
                "note": f"在 {len(types)} 个可见类型中检索「{q}」，命中 0 条"}
    finally:
        con.close()


@tool("kg_cite")
def kg_cite(role: str, ids: list[str] | None = None,
            chunk_ids: list[int] | None = None, limit: int = 20) -> dict:
    """引用卡片：chunk_ids 走文档引用；ids 走对象引用。"""
    if chunk_ids:
        from .kg_rag import cite_chunks
        return cite_chunks(role, chunk_ids)
    vis = visible_types(role)
    wanted = []
    for i in ids or []:
        s = str(i)
        if s and s not in wanted:
            wanted.append(s)
    wanted = wanted[:limit]
    if not wanted:
        return {"error": "ids 与 chunk_ids 至少提供一个"}
    clause, cparams = perm_clause(role)
    marks = ",".join("?" * len(wanted))
    con = get_db()
    try:
        rows = _rows(con, (
            f"SELECT object_type, object_id, name FROM object_instance "
            f"WHERE object_id IN ({marks}) AND {clause}"),
            (*wanted, *cparams))
        citations = []
        for r in rows:
            if r["object_type"] not in vis:
                continue
            citations.append({
                "object_type": r["object_type"], "object_id": r["object_id"],
                "name": r["name"], "type_cn": type_cn(r["object_type"]),
                "source": "graph",
            })
        blocked = len(wanted) - len(citations)
        return {"citations": citations, "blocked": blocked,
                "note": f"请求 {len(wanted)} 个对象，返回 {len(citations)} 个引用，"
                        f"挡掉 {blocked} 个"}
    finally:
        con.close()


@tool("kg_answer")
def kg_answer(role: str, question: str) -> dict:
    """确定性引擎兜底：只有 agent 的 spec/walk/enumerate 都无解时才调用。

    保留它是为了保证覆盖率；答案仍由受权限约束的引擎产出，并注明兜底来源。
    """
    from .kg_engine import graph_qa
    out = graph_qa(question, role)
    if out.get("refused") or not out.get("answer"):
        return {"refused": True, "answer": out.get("answer") or "",
                "note": "确定性引擎未取到可靠数据"}
    return {
        "answer": out.get("answer"),
        "intent": out.get("intent"),
        "confidence": out.get("confidence"),
        "denied": bool(out.get("denied")),
        "visualization": out.get("visualization"),
        "evidence": out.get("evidence") or [],
        "note": f"确定性引擎兜底（intent={out.get('intent')}）",
    }


# ---------------- MCP 工具清单（DSH 侧读取，也是参数 Schema 唯一来源） ----------------
TOOLS = [
    {
        "name": "kg_search",
        "description": "按名称或属性在指定对象类型里查找实体，返回 id 与名称。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "role": {"type": "string", "enum": ["boss", "rd", "sales", "admin"]},
                "object_type": {"type": "string", "description": "对象类型，如 customer / contract"},
                "keyword": {"type": "string"},
                "limit": {"type": "integer", "default": 10, "minimum": 1, "maximum": 100},
            },
            "required": ["role", "object_type", "keyword"],
        },
    },
    {
        "name": "kg_spec_query",
        "description": "按受约束的 QuerySpec 做计数/求和/分组（字段必须在语义层声明过）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "role": {"type": "string", "enum": ["boss", "rd", "sales", "admin"]},
                "spec": {"type": "object", "description":
                         "示例：{\"object_type\":\"contract\",\"agg\":\"count\","
                         "\"group_by\":\"status\"}"},
            },
            "required": ["role", "spec"],
        },
    },
    {
        "name": "kg_walk",
        "description": "沿关系图从某个对象出发做 1–3 跳遍历，可指定目标类型。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "role": {"type": "string", "enum": ["boss", "rd", "sales", "admin"]},
                "object_type": {"type": "string"},
                "object_id": {"type": "string"},
                "target_type": {"type": "string"},
                "max_hops": {"type": "integer", "default": 2, "minimum": 1, "maximum": 3},
                "limit": {"type": "integer", "default": 50, "minimum": 1, "maximum": 200},
            },
            "required": ["role", "object_type", "object_id"],
        },
    },
    {
        "name": "kg_evidence",
        "description": "根据对象 id 列表取证据子图（节点 + 关系边）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "role": {"type": "string", "enum": ["boss", "rd", "sales", "admin"]},
                "ids": {"type": "array", "items": {"type": "string"}},
                "limit": {"type": "integer", "default": 20, "minimum": 1, "maximum": 100},
            },
            "required": ["role", "ids"],
        },
    },
    {
        "name": "kg_enumerate",
        "description": "枚举对象或某个已声明维度的取值与数量（如部门状态、客户行业）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "role": {"type": "string", "enum": ["boss", "rd", "sales", "admin"]},
                "object_type": {"type": "string"},
                "dimension": {"type": "string"},
                "limit": {"type": "integer", "default": 50, "minimum": 1, "maximum": 200},
                "filters": {"type": "array", "items": {"type": "object"}},
            },
            "required": ["role", "object_type"],
        },
    },
    {
        "name": "kg_text_search",
        "description": "关键词检索对象名称/属性（P4 扩展为文档块检索）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "role": {"type": "string", "enum": ["boss", "rd", "sales", "admin"]},
                "query": {"type": "string"},
                "top_k": {"type": "integer", "default": 5, "minimum": 1, "maximum": 10},
                "object_type": {"type": "string"},
                "mode": {"type": "string", "enum": ["auto", "doc", "object"]},
                "domain": {"type": "string"},
                "doc_type": {"type": "string"},
                "section": {"type": "string"},
            },
            "required": ["role", "query"],
        },
    },
    {
        "name": "kg_cite",
        "description": "引用卡片：chunk_ids 返回文档引用（doc_id+section），ids 返回对象引用。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "role": {"type": "string", "enum": ["boss", "rd", "sales", "admin"]},
                "ids": {"type": "array", "items": {"type": "string"}},
                "chunk_ids": {"type": "array", "items": {"type": "integer"}},
                "limit": {"type": "integer", "default": 20, "minimum": 1, "maximum": 50},
            },
            "required": ["role"],
        },
    },
    {
        "name": "kg_answer",
        "description": "确定性引擎兜底：spec/walk/enumerate 都无解时才调用。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "role": {"type": "string", "enum": ["boss", "rd", "sales", "admin"]},
                "question": {"type": "string"},
            },
            "required": ["role", "question"],
        },
    },
]

_TOOL_MAP = {t["name"]: t for t in TOOLS}


def validate_args(name: str, args) -> str | None:
    """按工具 Schema 校验参数，返回错误信息或 None。非法参数一律拒绝，不靠 TypeError 兜底。"""
    tool = _TOOL_MAP.get(name)
    if not tool:
        return f"未知工具 {name}"
    if not isinstance(args, dict):
        return "arguments 必须是对象"
    schema = tool["inputSchema"]
    props = schema.get("properties") or {}
    for key in schema.get("required") or []:
        if key not in args:
            return f"缺少参数 {key}"
    for key, val in args.items():
        spec = props.get(key)
        if spec is None:
            return f"未知参数 {key}"
        typ = spec.get("type")
        if typ == "string" and not isinstance(val, str):
            return f"参数 {key} 必须是字符串"
        if typ == "integer":
            if isinstance(val, bool) or not isinstance(val, int):
                return f"参数 {key} 必须是整数"
            if "minimum" in spec and val < spec["minimum"]:
                return f"参数 {key} 不能小于 {spec['minimum']}"
            if "maximum" in spec and val > spec["maximum"]:
                return f"参数 {key} 不能大于 {spec['maximum']}"
        if typ == "object" and not isinstance(val, dict):
            return f"参数 {key} 必须是对象"
        if typ == "array":
            if not isinstance(val, list):
                return f"参数 {key} 必须是数组"
            item_typ = (spec.get("items") or {}).get("type")
            if item_typ == "string" and any(not isinstance(x, str) for x in val):
                return f"参数 {key} 的元素必须是字符串"
        if "enum" in spec and val not in spec["enum"]:
            return f"参数 {key}={val!r} 不在可选值 {spec['enum']} 内"
    return None


def call_tool(name: str, args: dict) -> dict:
    """统一入口（MCP / HTTP 共用）：先校验 Schema，再过闸门装饰器。"""
    err = validate_args(name, args)
    if err:
        return {"error": err}
    return DISPATCH[name](**args)
