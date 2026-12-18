# -*- coding: utf-8 -*-
"""阶段 6 的增量版：只往已有 Kùzu 图里补「新节点 / 新边」，不重建整张图。

做法：
  · 节点：逐表从 PG 读出所有行，Kùzu 里已有 `_key` 的跳过，只 CREATE 缺的
  · 边：对每种关系表，Kùzu 里已有 (a._key, b._key) 的跳过，只 CREATE 缺的
  · 不改 schema（40 张节点表、39 种关系表照旧）；要改 schema 还是跑全量 build_graph_kuzu.py

用法：
    python tools/build_graph_kuzu_incr.py            # 对 E:\\v5_graph\\v5.kuzu
    python tools/build_graph_kuzu_incr.py --graph X   # 指定别的图文件（测试用）
    python tools/build_graph_kuzu_incr.py --dry-run   # 只看缺多少，不写

注意：写图时文件要有独占锁；MCP 的 kuzu_query 每次查完都会关库，撞上了等一会儿再跑。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import kuzu
from psycopg2 import sql

import build_graph_kuzu as base


def _edges_list():
    """和全量建图同口径：从 SCHEMA 的 fk 列推出关系表，同名关系只留第一个。"""
    seen, edges = set(), []
    for src, tdef in base.SCHEMA.items():
        if src not in base.ENTITY_TABLES:
            continue
        for col, meta in tdef["columns"].items():
            target = meta.get("fk_declared") or (meta.get("fk_candidate") or {}).get("to")
            if not target or "." not in target:
                continue
            dst, dcol = target.split(".", 1)
            dcol = dcol.split("（")[0].strip()
            if dst not in base.ENTITY_TABLES or dcol not in base.SCHEMA[dst]["columns"]:
                continue
            if base.SCHEMA[dst]["columns"][dcol]["distinct"] != base.SCHEMA[dst]["rows"]:
                continue
            k = (src, col, dst, dcol)
            if k in seen:
                continue
            seen.add(k)
            edges.append(k)
    return edges


def _rel_name(src, col):
    return "rel_" + src + "_" + col.replace("_id", "").replace("_name", "").strip("_")


def _read_pg_rows(cur, t, names):
    cur.execute(sql.SQL("SELECT {} FROM {}").format(
        sql.SQL(", ").join(sql.Identifier(x) for x in names), sql.Identifier(t)))
    return cur.fetchall()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--graph", default=str(base.OUT))
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    graph = Path(a.graph)
    if not graph.exists():
        sys.exit(f"没有现成图：{graph}（第一次请先跑全量 build_graph_kuzu.py）")

    db = kuzu.Database(str(graph))
    k = kuzu.Connection(db)
    pgc = base.pg()
    cur = pgc.cursor()

    # ---------- 节点：只补缺的 ----------
    node_total_new = 0
    for t in base.ENTITY_TABLES:
        try:
            res = k.execute(f"MATCH (n:{base.q(t)}) RETURN n.{base.q('_key')}")
            existing = set()
            while res.has_next():
                existing.add(str(res.get_next()[0]))
        except Exception as e:  # noqa: BLE001
            print(f"[跳过 {t}] 读现有节点失败: {str(e).splitlines()[0][:90]}")
            continue

        cols = {cname: base.col_type(cname, meta) for cname, meta in base.SCHEMA[t]["columns"].items()}
        pk = base.SCHEMA[t]["pk"]
        names = list(cols.keys())
        rows = _read_pg_rows(cur, t, names)
        pk_idx = [names.index(p) for p in pk]
        miss = []
        for r in rows:
            key = base.key_of([r[i] for i in pk_idx], pk)
            if key in existing:
                continue
            d = {"_key": key}
            for name, v, typ in zip(names, r, (cols[n] for n in names)):
                d[name] = base.clean(v, typ)
            miss.append(d)
        if not miss:
            continue
        if not a.dry_run:
            stmt = (f"UNWIND $rows AS r CREATE (n:{base.q(t)} {{"
                    + ", ".join(f"{base.q(n)}: r.`{n}`" for n in ["_key"] + names) + "})")
            try:
                k.execute(stmt, {"rows": miss})
            except Exception as e:  # noqa: BLE001
                print(f"[补节点失败] {t}: {str(e).splitlines()[0][:90]}")
                continue
        node_total_new += len(miss)
        print(f"  + 节点 {t}: {len(miss)}")

    # ---------- 边：只补缺的 ----------
    edge_total_new = 0
    made_rel = set()
    for src, col, dst, dcol in _edges_list():
        rel = _rel_name(src, col)
        if rel in made_rel:
            continue
        made_rel.add(rel)
        try:
            res = k.execute(
                f"MATCH (a:{base.q(src)})-[e:{base.q(rel)}]->(b:{base.q(dst)}) "
                f"RETURN a.{base.q('_key')}, b.{base.q('_key')}"
            )
            have = set()
            while res.has_next():
                r = res.get_next()
                have.add((str(r[0]), str(r[1])))
        except Exception as e:  # noqa: BLE001
            print(f"[跳过 {rel}] 读现有边失败: {str(e).splitlines()[0][:90]}")
            continue

        pk_src, pk_dst = base.SCHEMA[src]["pk"], base.SCHEMA[dst]["pk"]
        q_sql = sql.SQL("SELECT {s}, {d} FROM {st} s JOIN {dt} d ON s.{sc} = d.{dc} "
                        "WHERE s.{sc} IS NOT NULL").format(
            s=sql.SQL(", ").join(sql.SQL("s.{}").format(sql.Identifier(p)) for p in pk_src),
            d=sql.SQL(", ").join(sql.SQL("d.{}").format(sql.Identifier(p)) for p in pk_dst),
            st=sql.Identifier(src), dt=sql.Identifier(dst),
            sc=sql.Identifier(col), dc=sql.Identifier(dcol))
        cur.execute(q_sql)
        rows = cur.fetchall()
        if not rows:
            continue
        ns, nd = len(pk_src), len(pk_dst)
        miss = []
        for r in rows:
            ks = base.key_of(r[:ns], pk_src)
            kd = base.key_of(r[ns:ns + nd], pk_dst)
            if (ks, kd) in have:
                continue
            miss.append({"a": ks, "b": kd, "v": col})
        if not miss:
            continue
        if not a.dry_run:
            try:
                k.execute(
                    f"UNWIND $rows AS r MATCH (a:{base.q(src)} {{{base.q('_key')}: r.a}}), "
                    f"(b:{base.q(dst)} {{{base.q('_key')}: r.b}}) CREATE (a)-[:{base.q(rel)} {{via: r.v}}]->(b)",
                    {"rows": miss},
                )
            except Exception as e:  # noqa: BLE001
                print(f"[补边失败] {rel}: {str(e).splitlines()[0][:90]}")
                continue
        edge_total_new += len(miss)
        print(f"  + 边 {rel}: {len(miss)}")

    print(f"\n增量完成：新节点 {node_total_new}，新边 {edge_total_new}" + ("（dry-run 未写）" if a.dry_run else ""))

    # 对账：图里当前总数
    try:
        nt = 0
        for t in base.ENTITY_TABLES:
            try:
                nt += k.execute(f"MATCH (n:{base.q(t)}) RETURN count(n)").get_next()[0]
            except Exception:  # noqa: BLE001
                pass
        et = 0
        for rel in made_rel:
            try:
                et += k.execute(f"MATCH ()-[e:{base.q(rel)}]->() RETURN count(e)").get_next()[0]
            except Exception:  # noqa: BLE001
                pass
        print(f"图现在：节点 {nt}，边 {et}")
    except Exception:  # noqa: BLE001
        pass
    k.close()
    db.close()
    pgc.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
