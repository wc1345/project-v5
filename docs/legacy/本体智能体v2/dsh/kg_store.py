# -*- coding: utf-8 -*-
"""图谱取数层：连接、精确查找、关系遍历、聚合、排名。

从 main.py 拆出（单文件 3200 行已到维护极限）。
"""
import json
import os
import sqlite3
from pathlib import Path
from typing import Any

from .kg_config import DATE_AXIS, display_name, perm_clause, rel_cn

_ROOT = Path(__file__).resolve().parents[1]
DB_PATH = os.environ.get(
    "KG_DB",
    str(_ROOT / "data" / "db" / "ai_company_v2.db")
)


def get_db() -> sqlite3.Connection:
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    return con


def query_object(object_type: str, object_id: str) -> dict | None:
    """按类型+ID 查单个对象"""
    con = get_db()
    try:
        row = con.execute(
            "SELECT object_type, object_id, name, properties, permission_level FROM object_instance "
            "WHERE object_type=? AND object_id=?", (object_type, object_id)
        ).fetchone()
        if not row: return None
        props = json.loads(row["properties"]) if row["properties"] else {}
        return {"type": row["object_type"], "id": row["object_id"], "name": row["name"],
                "properties": props, "permission_level": row["permission_level"]}
    finally:
        con.close()


def search_object_by_name(object_type: str, name_pattern: str, limit: int = 10,
                          allowed_types: set[str] | None = None) -> list[dict]:
    con = get_db()
    try:
        if allowed_types and object_type not in allowed_types:
            return []  # 权限拦截
        p_clause, p_params = perm_clause()
        # object_id 精确匹配：交易类 name 列存编码（合同 HT-0001），
        # 主数据类 name 是中文（部门 研发中心），按 ID 直查两种都要能命中
        rows = con.execute(
            "SELECT object_type, object_id, name, properties FROM object_instance "
            f"WHERE object_type=? AND (object_id=? OR name LIKE ? OR properties LIKE ?) "
            f"AND {p_clause} LIMIT ?",
            (object_type, name_pattern, f"%{name_pattern}%", f"%{name_pattern}%",
             *p_params, limit)
        ).fetchall()
        return [{"type": r["object_type"], "id": r["object_id"], "name": r["name"],
                 "properties": json.loads(r["properties"] or "{}")} for r in rows]
    finally:
        con.close()


def walk_edges(start_type: str, start_id: str, target_type: str | None = None,
               relation_type: str | None = None, direction: str = "out",
               max_hops: int = 3, limit: int = 50,
               allowed_types: set[str] | None = None,
               role: str | None = None) -> list[dict]:
    """沿关系图遍历（单跳；JOIN 方式，避免递归 CTE 列歧义）。

    role 显式传入时按该角色做行级权限过滤；不传则沿用当前请求上下文里的角色。
    """
    con = get_db()
    try:
        if allowed_types and start_type not in allowed_types:
            return []  # 权限拦截
        p_clause, p_params = perm_clause(role)
        # 起点本身也要过行级权限：否则可以从一条 sensitive 记录出发往外看
        start_ok = con.execute(
            f"SELECT 1 FROM object_instance WHERE object_type=? AND object_id=? AND {p_clause}",
            (start_type, start_id, *p_params)).fetchone()
        if not start_ok:
            return []
        if direction == "out":
            sql = "SELECT r.from_type, r.from_id, r.to_type, r.to_id, r.relation_type " \
                  "FROM relation_instance r WHERE r.to_type=? AND r.to_id=?"
        else:
            sql = "SELECT r.from_type, r.from_id, r.to_type, r.to_id, r.relation_type " \
                  "FROM relation_instance r WHERE r.from_type=? AND r.from_id=?"
        params: list[Any] = [start_type, start_id]
        if target_type:
            sql += f" AND r.{'from' if direction=='out' else 'to'}_type=?"
            params.append(target_type)
        if relation_type:
            sql += " AND r.relation_type=?"
            params.append(relation_type)
        sql += f" LIMIT {limit}"
        rows = con.execute(sql, params).fetchall()
        result = []
        for r in rows:
            item = {"from_type": r["from_type"], "from_id": r["from_id"],
                    "to_type": r["to_type"], "to_id": r["to_id"],
                    "relation": r["relation_type"],
                    "relation_cn": rel_cn(r["relation_type"]),
                    "direction": direction}
            # 邻居节点：out 查的是指向起点的边，邻居在 from 侧；反之在 to 侧
            nb_type, nb_id = ((r["from_type"], r["from_id"]) if direction == "out"
                              else (r["to_type"], r["to_id"]))
            if allowed_types and nb_type not in allowed_types:
                continue
            # 查邻居对象（带行级权限）：查不到 = 不存在或无权，直接跳过，不泄露其存在性
            obj = con.execute(
                f"SELECT name, properties FROM object_instance "
                f"WHERE object_type=? AND object_id=? AND {p_clause}",
                (nb_type, nb_id, *p_params)
            ).fetchone()
            if not obj:
                continue
            item["name"] = obj["name"]
            item["properties"] = json.loads(obj["properties"] or "{}")
            # 把中文名也塞 name
            cn_name = item["properties"].get("name")
            if cn_name:
                item["display_name"] = cn_name
            result.append(item)
        return result[:limit]
    finally:
        con.close()


def aggregate_metric(object_type: str, metric_field: str | None, agg_func: str = "SUM",
                     time_filter: dict | None = None, extra_filter: dict | None = None,
                     group_by: str | None = None,
                     allowed_types: set[str] | None = None) -> list[dict]:
    """按时间 + 分组聚合数值字段"""
    con = get_db()
    try:
        if allowed_types and object_type not in allowed_types:
            return []  # 权限拦截
        if agg_func.upper() not in ("SUM","AVG","MAX","MIN","COUNT"):
            agg_func = "SUM"
        if not metric_field:
            agg_expr = "COUNT(*)"
        elif metric_field.startswith("$."):
            agg_expr = f"{agg_func}(CAST(json_extract(properties, '{metric_field}') AS REAL))"
        else:
            agg_expr = f"{agg_func}(CAST(json_extract(properties, '$.{metric_field}') AS REAL))"
        where = ["1=1"]
        params: list[Any] = [object_type]
        where.append("object_type=?")
        if time_filter:
            y = time_filter.get("year")
            q = time_filter.get("quarter")
            mo = time_filter.get("month")
            axis = (DATE_AXIS.get("fields") or {}).get(object_type) or {}
            if axis.get("mode") == "year_month":
                # 收入类表：用 properties 里的 year/month，不是 effective_from
                if y:
                    where.append(f"CAST(json_extract(properties,'$.{axis.get('year_field', 'year')}') AS INTEGER)=?")
                    params.append(int(y))
                if q:
                    qm = {"Q1": (1, 2, 3), "Q2": (4, 5, 6), "Q3": (7, 8, 9), "Q4": (10, 11, 12)}.get(q)
                    if qm:
                        where.append(
                            f"CAST(json_extract(properties,'$.{axis.get('month_field', 'month')}') AS INTEGER) IN (?,?,?)")
                        params.extend(qm)
                if mo and not q:
                    where.append(
                        f"CAST(json_extract(properties,'$.{axis.get('month_field', 'month')}') AS INTEGER)=?")
                    params.append(int(mo))
            else:
                # 其余类型：用已回填的 effective_from 列（P0 已覆盖 27 个类型）
                if y:
                    where.append("effective_from LIKE ?")
                    params.append(f"{int(y)}%")
                if q:
                    qm = {"Q1": ("01", "02", "03"), "Q2": ("04", "05", "06"),
                          "Q3": ("07", "08", "09"), "Q4": ("10", "11", "12")}[q]
                    where.append("SUBSTR(effective_from,6,2) IN (?,?,?)")
                    params.extend(qm)
                if mo and not q:
                    where.append("SUBSTR(effective_from,6,2)=?")
                    params.append(f"{int(mo):02d}")
        if extra_filter:
            for k, v in extra_filter.items():
                where.append(f"json_extract(properties, '{k}') = ?"); params.append(str(v))
        p_clause, p_params = perm_clause()
        where.append(p_clause); params.extend(p_params)
        gb_clause = ""
        if group_by:
            gb_clause = f" GROUP BY json_extract(properties, '{group_by}')"
        sql = f"SELECT {agg_expr} AS val {f', json_extract(properties, \"{group_by}\") AS grp' if group_by else ''} FROM object_instance WHERE {' AND '.join(where)}{gb_clause}"
        rows = con.execute(sql, params).fetchall()
        out = []
        for r in rows:
            val = r["val"] or 0
            try: val = float(val)
            except: pass
            out.append({"value": val, "group": r["grp"] if group_by else ""})
        return out
    finally:
        con.close()


def rank_objects(object_type: str, metric_field: str, agg_func: str = "SUM",
                 top_n: int = 10, group_by_field: str = "$.name",
                 allowed_types: set[str] | None = None) -> list[dict]:
    """聚合排名"""
    con = get_db()
    try:
        if allowed_types and object_type not in allowed_types:
            return []  # 权限拦截
        if agg_func.upper() not in ("SUM","AVG","MAX","MIN","COUNT"):
            agg_func = "SUM"
        agg_expr = f"{agg_func}(CAST(json_extract(properties, '{metric_field}') AS REAL))"
        group_expr = f"json_extract(properties, '{group_by_field}')"
        p_clause, p_params = perm_clause()
        sql = f"SELECT {group_expr} AS grp, {agg_expr} AS val FROM object_instance " \
              f"WHERE object_type=? AND {p_clause} GROUP BY grp ORDER BY val DESC LIMIT ?"
        rows = con.execute(sql, (object_type, *p_params, top_n)).fetchall()
        return [{"name": r["grp"], "value": float(r["val"] or 0)} for r in rows]
    finally:
        con.close()
