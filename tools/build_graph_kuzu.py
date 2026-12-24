# -*- coding: utf-8 -*-
"""阶段 6：把 PG 里的表建成 Kùzu 图（本地嵌入式，不开服务）。

- 节点：40 张实体表，一行一个节点（约 2 万）
- 边：实体表之间的外键（数据推断 + 字典声明），PG 里 JOIN 出来灌进去
- 明细表（日用量/薪酬/考勤/测试执行）不进图，留在 PG 当事实

Kùzu 两个坑（实测）：
  1. 表名/列名撞上 Cypher 保留字（order / end / version…）要用反引号包起来
  2. 不支持复合主键 → 每张表额外加一列 `_key`（把主键值拼起来）当主键
  3. 路径不能有中文 → 默认用项目内相对 ASCII 路径，可通过 V5_GRAPH_PATH 覆盖

输出：V5_GRAPH_PATH（默认 v5_export/kuzu/v5.kuzu）
"""
import json
import re
import shutil
import sys
import time
from pathlib import Path

import kuzu
import psycopg2
from psycopg2 import sql

from common import ROOT, graph_path

SCHEMA = json.load(open(ROOT / "data" / "v5" / "schema" / "schema.json", encoding="utf-8"))
OUT = graph_path()

ENTITY_TABLES = [
    "customer", "lead", "employee", "department", "team", "product", "product_line",
    "job_level_system", "contract", "order", "invoice", "receipt", "refund",
    "project", "milestone", "sprint", "acceptance", "gpu_cluster", "gpu_order",
    "asset", "api_tenant", "api_key", "quota_plan", "model_catalog", "model_version",
    "agent_app", "agent_template", "subscription", "dataset", "experiment",
    "training_job", "hardware_failure", "api_incident", "change_order",
    "competition_intel", "purchase_request", "deploy_record", "task", "bug", "test_case",
]

TEXT_TYPES = {"text", "enum", "code", "month", "quarter", "date", "empty", "bool"}
STR_NAME_HINTS = ("phone", "email", "code", "version", "level")

# 单列无法唯一匹配、需要按组合键相连的边（目标表同一业务键可能有多行）
COMPOSITE_RELATIONS = [
    {
        "from": "model_version",
        "to": "model_catalog",
        "left": ["model_name", "version"],
        "right": ["model_name", "version"],
        "rel": "rel_model_version_model_catalog",
        "via": "model_name+version",
    },
]


def q(name):
    """Kùzu 的标识符一律加反引号。"""
    return "`" + name + "`"


def pg():
    return psycopg2.connect(dbname="v5", user="postgres", host="127.0.0.1")


def col_type(cname, meta):
    if meta["type"] in TEXT_TYPES:
        return "STRING"
    low = cname.lower()
    if low.endswith("_id") or low == "id" or any(h in low for h in STR_NAME_HINTS):
        return "STRING"
    return "DOUBLE"


def clean(v, typ):
    if v is None:
        return None
    if typ == "DOUBLE":
        try:
            return float(v)
        except (TypeError, ValueError):
            return None
    return str(v)


def key_of(row, pk):
    return "|".join("" if row[i] is None else str(row[i]) for i in range(len(pk)))


def _rm(p):
    if p.exists():
        shutil.rmtree(p) if p.is_dir() else p.unlink()


def swap_in(new: Path, out: Path):
    """新图建好后换上去：out → .old，new → out，删 .old；换失败把旧的改回 out。"""
    old = out.with_name(out.name + ".old")
    _rm(old)
    if out.exists():
        last = None
        for _ in range(10):                 # 正在跑的查询会在几秒内关掉，重试一下
            try:
                out.rename(old)
                last = None
                break
            except OSError as e:
                last = e
                time.sleep(0.5)
        if last is not None:
            raise RuntimeError("旧图被占用，没法换名（还有进程连着它？）：%s" % last)
    try:
        new.rename(out)
    except Exception:
        if not out.exists() and old.exists():
            old.rename(out)
        raise
    _rm(old)


def main():
    OUT.parent.mkdir(parents=True, exist_ok=True)
    NEW = OUT.with_name(OUT.name + ".new")
    _rm(NEW)                                 # 上次中途被杀留下的半截新图，直接清掉
    db = kuzu.Database(str(NEW))
    conn = kuzu.Connection(db)
    c = pg()
    cur = c.cursor()

    # ---------- 节点表 ----------
    cols_of = {}
    for t in ENTITY_TABLES:
        tdef = SCHEMA[t]
        cols = {cname: col_type(cname, meta) for cname, meta in tdef["columns"].items()}
        cols_of[t] = cols
        defs = [f"{q(cname)} {typ}" for cname, typ in cols.items()]
        defs.append(f"{q('_key')} STRING, PRIMARY KEY ({q('_key')})")
        try:
            conn.execute(f"CREATE NODE TABLE {q(t)} ({', '.join(defs)})")
        except Exception as e:
            print(f"[建节点表失败] {t}: {str(e).splitlines()[0][:110]}")

    # ---------- 灌节点 ----------
    per_table = {}
    for t in ENTITY_TABLES:
        cols = cols_of[t]
        pk = SCHEMA[t]["pk"]
        names = list(cols.keys())
        cur.execute(sql.SQL("SELECT {} FROM {}").format(
            sql.SQL(", ").join(sql.Identifier(x) for x in names), sql.Identifier(t)))
        rows = cur.fetchall()
        if not rows:
            per_table[t] = (0, 0)
            continue
        pk_idx = [names.index(p) for p in pk]
        batch = []
        for r in rows:
            d = {"_key": key_of([r[i] for i in pk_idx], pk)}
            for name, v, typ in zip(names, r, (cols[n] for n in names)):
                d[name] = clean(v, typ)
            batch.append(d)
        stmt = (f"UNWIND $rows AS r CREATE (n:{q(t)} {{"
                + ", ".join(f"{q(n)}: r.`{n}`" for n in ["_key"] + names) + "})")
        try:
            conn.execute(stmt, {"rows": batch})
            got = conn.execute(f"MATCH (n:{q(t)}) RETURN count(n)").get_next()[0]
        except Exception as e:
            print(f"[灌节点失败] {t}: {str(e).splitlines()[0][:110]}")
            got = 0
        per_table[t] = (len(rows), got)

    # ---------- 边 ----------
    seen, edges = set(), []
    for src, tdef in SCHEMA.items():
        if src not in ENTITY_TABLES:
            continue
        for col, meta in tdef["columns"].items():
            target = meta.get("fk_declared") or (meta.get("fk_candidate") or {}).get("to")
            if not target or "." not in target:
                continue
            dst, dcol = target.split(".", 1)
            dcol = dcol.split("（")[0].strip()
            if dst not in ENTITY_TABLES or dcol not in SCHEMA[dst]["columns"]:
                continue
            # 目标列必须是目标表里唯一的（比如 customer.name），否则一条会连出一堆
            if SCHEMA[dst]["columns"][dcol]["distinct"] != SCHEMA[dst]["rows"]:
                continue
            k = (src, col, dst, dcol)
            if k in seen:
                continue
            seen.add(k)
            edges.append(k)

    edge_stat = []
    made = {}          # 关系表名 → (from, to)，同名的复用
    for src, col, dst, dcol in edges:
        rel = "rel_" + src + "_" + col.replace("_id", "").replace("_name", "").strip("_")
        pk_src, pk_dst = SCHEMA[src]["pk"], SCHEMA[dst]["pk"]
        # 在 PG 里 JOIN 出两端的主键值（目标列不一定是目标表主键，比如 customer.name）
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
        if rel in made:
            # 同一对端点被两列连着（agent_app.template_id 和 template_name）→ 只留一条
            print(f"  跳过 {src}.{col}：{rel} 已经由别的列建过")
            continue
        else:
            try:
                conn.execute(f"CREATE REL TABLE {q(rel)} (FROM {q(src)} TO {q(dst)}, via STRING)")
                made[rel] = (src, dst)
            except Exception as e:
                print(f"[建边表失败] {rel}: {str(e).splitlines()[0][:100]}")
                continue
        batch = [{"a": key_of(r[:ns], pk_src), "b": key_of(r[ns:ns + nd], pk_dst), "v": col}
                 for r in rows]
        try:
            conn.execute(
                f"UNWIND $rows AS r MATCH (a:{q(src)} {{{q('_key')}: r.a}}), "
                f"(b:{q(dst)} {{{q('_key')}: r.b}}) CREATE (a)-[:{q(rel)} {{via: r.v}}]->(b)",
                {"rows": batch})
            n = conn.execute(f"MATCH ()-[e:{q(rel)}]->() RETURN count(e)").get_next()[0]
        except Exception as e:
            print(f"[灌边失败] {rel}: {str(e).splitlines()[0][:100]}")
            n = 0
        edge_stat.append((rel, len(rows), n))

    # ---------- 组合键边（如模型版本 → 模型目录：model_name + version） ----------
    for spec in COMPOSITE_RELATIONS:
        src, dst = spec["from"], spec["to"]
        rel = spec["rel"]
        left, right = spec["left"], spec["right"]
        if src not in ENTITY_TABLES or dst not in ENTITY_TABLES:
            continue
        if any(col not in SCHEMA[src]["columns"] for col in left) or any(
            col not in SCHEMA[dst]["columns"] for col in right
        ):
            continue
        pk_src, pk_dst = SCHEMA[src]["pk"], SCHEMA[dst]["pk"]
        join_on = sql.SQL(" AND ").join(
            sql.SQL("s.{} = d.{}").format(sql.Identifier(lc), sql.Identifier(rc))
            for lc, rc in zip(left, right)
        )
        not_null = sql.SQL(" AND ").join(
            sql.SQL("s.{} IS NOT NULL").format(sql.Identifier(lc)) for lc in left
        )
        q_sql = sql.SQL("SELECT {s}, {d} FROM {st} s JOIN {dt} d ON {join} WHERE {nn}").format(
            s=sql.SQL(", ").join(sql.SQL("s.{}").format(sql.Identifier(p)) for p in pk_src),
            d=sql.SQL(", ").join(sql.SQL("d.{}").format(sql.Identifier(p)) for p in pk_dst),
            st=sql.Identifier(src),
            dt=sql.Identifier(dst),
            join=join_on,
            nn=not_null,
        )
        cur.execute(q_sql)
        rows = cur.fetchall()
        if not rows:
            continue
        if rel in made:
            print(f"  跳过组合键边 {rel}：关系表已存在")
            continue
        try:
            conn.execute(f"CREATE REL TABLE {q(rel)} (FROM {q(src)} TO {q(dst)}, via STRING)")
            made[rel] = (src, dst)
        except Exception as e:
            print(f"[建边表失败] {rel}: {str(e).splitlines()[0][:100]}")
            continue
        ns, nd = len(pk_src), len(pk_dst)
        batch = [
            {"a": key_of(r[:ns], pk_src), "b": key_of(r[ns : ns + nd], pk_dst), "v": spec["via"]}
            for r in rows
        ]
        try:
            conn.execute(
                f"UNWIND $rows AS r MATCH (a:{q(src)} {{{q('_key')}: r.a}}), "
                f"(b:{q(dst)} {{{q('_key')}: r.b}}) CREATE (a)-[:{q(rel)} {{via: r.v}}]->(b)",
                {"rows": batch},
            )
            n = conn.execute(f"MATCH ()-[e:{q(rel)}]->() RETURN count(e)").get_next()[0]
        except Exception as e:
            print(f"[灌边失败] {rel}: {str(e).splitlines()[0][:100]}")
            n = 0
        edge_stat.append((rel, len(rows), n))

    # ---------- 候选转正节点（entity_registry 里 CAND-* 且 confirmed；12-24）----------
    # 转正的候选不进业务表：单建一张最小节点表（表名 = entity_registry.type，默认 candidate）
    try:
        cur.execute("SELECT id, name, type FROM entity_registry WHERE id LIKE 'CAND-%%' AND status='confirmed' ORDER BY id")
        promo_rows = cur.fetchall()
    except Exception as e:  # noqa: BLE001
        promo_rows = []
        print("[候选节点] 读 entity_registry 失败:", str(e).splitlines()[0][:120])
    promo_by_label: dict[str, list] = {}
    for pid, nm, typ in promo_rows:
        lab = re.sub(r"[^a-z0-9_]", "", str(typ or "candidate").lower()) or "candidate"
        promo_by_label.setdefault(lab, []).append({"k": str(pid), "n": str(nm or "")})
    promo_n = 0
    for lab, rows in promo_by_label.items():
        try:
            res = conn.execute("CALL show_tables() RETURN *")
            have = set()
            while res.has_next():
                rr = res.get_next()
                have.add(str(rr[1]))
            if lab not in have:
                conn.execute(f"CREATE NODE TABLE {q(lab)} (_key STRING, name STRING, PRIMARY KEY (_key))")
            conn.execute(f"UNWIND $rows AS r CREATE (x:{q(lab)} {{_key: r.k, name: r.n}})", {"rows": rows})
            promo_n += len(rows)
        except Exception as e:  # noqa: BLE001
            print(f"[候选节点] {lab} 灌失败: {str(e).splitlines()[0][:120]}")
    if promo_n:
        print(f"候选转正节点 {promo_n} 个（{', '.join(promo_by_label)}）")

    # ---------- 对账 ----------
    print("\n=== 节点（PG 行数 → 图里）===")
    bad = 0
    for t in ENTITY_TABLES:
        a, b = per_table.get(t, (0, 0))
        if a != b:
            bad += 1
            print(f"  ! {t:24s} {a:>6d} → {b}")
    print(f"  40 张表里对不上的：{bad} 张")
    print(f"  节点合计 {sum(v[1] for v in per_table.values())}")
    print("\n=== 边 ===")
    print(f"  关系表 {len(edge_stat)} 种，边 {sum(e[2] for e in edge_stat)} 条")
    for rel, want, got in edge_stat:
        if want != got:
            print(f"  ! {rel:32s} PG {want} → 图 {got}")
    print("\n输出:", OUT)
    c.close()
    # 先关库（Kùzu 关闭时才落盘）再换目录；中途被杀时旧图原样还在 OUT
    conn.close()
    db.close()
    swap_in(NEW, OUT)
    print("已切换：", OUT)


if __name__ == "__main__":
    sys.exit(main())
