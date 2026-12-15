# -*- coding: utf-8 -*-
"""阶段 7b：实体注册表 + 别名证据层 + 冲突表 + 候选。

规则（12-15 定的方案）：
  · 别名不写「表」，写「证据」：每条 alias → node 的连线都带来源（哪块文字、什么方法）
  · 匹配四步：编号 → 全名精确 → 语义 → 候选（语义这步暂缺，留接口）
  · 冲突表：一个别名指向多个 id → 自动降级进争议
  · 稳定门槛：同一个别名累计 ≥3 次，或有一条带编号的证据
  · 同类型硬约束：人配人、客户配客户

输出（PG v5）：
  entity_registry   id, type, name, source_table, status
  alias_evidence    alias, node_id, type, method, evidence, chunk_id
  alias_conflicts   alias, node_ids, detail
  entity_candidates name, evidence, n
"""
import json
import re
from collections import defaultdict
from pathlib import Path

import psycopg2

ROOT = Path(__file__).resolve().parent.parent
SCHEMA = json.load(open(ROOT / "data" / "v5" / "schema" / "schema.json", encoding="utf-8"))
ENTITY_TABLES = [
    "customer", "lead", "employee", "department", "team", "product", "product_line",
    "job_level_system", "contract", "order", "invoice", "receipt", "refund",
    "project", "milestone", "sprint", "acceptance", "gpu_cluster", "gpu_order",
    "asset", "api_tenant", "api_key", "quota_plan", "model_catalog", "model_version",
    "agent_app", "agent_template", "subscription", "dataset", "experiment",
    "training_job", "hardware_failure", "api_incident", "change_order",
    "competition_intel", "purchase_request", "deploy_record", "task", "bug", "test_case",
]
ID_RE = re.compile(r"\b[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)+\b")


def q(ident):
    return '"' + ident.replace('"', '""') + '"'


def main():
    import jieba
    jieba.load_userdict(str(ROOT / "data" / "v5" / "dict" / "user_dict.txt"))
    jieba.initialize()

    conn = psycopg2.connect(dbname="v5", user="postgres", host="127.0.0.1")
    cur = conn.cursor()
    cur.execute("DROP TABLE IF EXISTS alias_evidence")
    cur.execute("DROP TABLE IF EXISTS alias_conflicts")
    cur.execute("DROP TABLE IF EXISTS entity_registry")
    cur.execute("""CREATE TABLE entity_registry (
        id text primary key, type text not null, name text, source_table text,
        status text default 'confirmed')""")

    name2ids = defaultdict(set)
    id_type = {}
    n_reg = 0
    for t in ENTITY_TABLES:
        pk = SCHEMA[t]["pk"]
        cols = SCHEMA[t]["columns"]
        name_col = next((c for c in ("name", "display", "title") if c in cols), None)
        key_expr = " || '|' || ".join(f"coalesce({q(p)}::text,'')" for p in pk)
        name_expr = f"coalesce({q(name_col)}::text, '')" if name_col else "''"
        cur.execute(f"SELECT {key_expr}, {name_expr} FROM {q(t)}")
        rows = cur.fetchall()
        for k, nm in rows:
            nm = (nm or "").strip()
            cur.execute("INSERT INTO entity_registry VALUES (%s,%s,%s,%s,'confirmed')",
                        (k, t, nm, t))
            id_type[k] = t
            if nm:
                name2ids[nm].add(k)
        n_reg += len(rows)
    conn.commit()
    print(f"注册表 {n_reg} 条")

    cur.execute("""CREATE TABLE alias_evidence (
        alias text not null, node_id text not null, type text, method text not null,
        evidence text not null, chunk_id text, primary key (alias, node_id, method, evidence))""")

    # 扫所有 chunks：编号 + jieba 分词命中名字
    cur.execute("SELECT chunk_id, text, entities FROM v5_chunks")
    ev = []
    seen_ev = set()
    matched_entities = set()
    cand = defaultdict(set)   # 没匹配上的实体名 → chunks

    for chunk_id, text, ents in cur.fetchall():
        text = text or ""
        # 1) 编号
        for tok in set(ID_RE.findall(text)):
            if tok in id_type:
                key = (tok, tok, id_type[tok], "id", chunk_id)
                if key not in seen_ev:
                    seen_ev.add(key)
                    ev.append((tok, tok, id_type[tok], "id", chunk_id, chunk_id))
        # 2) jieba 分词里正好是注册表名字的 token —— 只认「名字唯一」的
        #    （终验/方案评审 这种 41 个项目各有一个的名字不是别名，进冲突表）
        toks = set(jieba.cut(text))
        for tk in toks:
            if tk in name2ids and len(name2ids[tk]) == 1:
                nid = next(iter(name2ids[tk]))
                key = (tk, nid, id_type[nid], "name", chunk_id)
                if key not in seen_ev:
                    seen_ev.add(key)
                    ev.append((tk, nid, id_type[nid], "name", chunk_id, chunk_id))
        # 3) 叙事索引给的 entities（人名/客户名）
        for e in (ents or []):
            e = str(e).strip()
            if not e:
                continue
            if e in name2ids and len(name2ids[e]) == 1:
                matched_entities.add(e)
                nid = next(iter(name2ids[e]))
                key = (e, nid, id_type[nid], "index_entity", chunk_id)
                if key not in seen_ev:
                    seen_ev.add(key)
                    ev.append((e, nid, id_type[nid], "index_entity", chunk_id, chunk_id))
            elif e not in name2ids:
                cand[e].add(chunk_id)

    from psycopg2.extras import execute_values
    execute_values(cur, "INSERT INTO alias_evidence (alias,node_id,type,method,evidence,chunk_id) VALUES %s "
                        "ON CONFLICT DO NOTHING", ev, page_size=1000)
    conn.commit()
    print(f"别名证据 {len(ev)} 条")

    # 冲突表：注册表里就有重名（一行对应多个 id）的名字 → 不能当别名用
    cur.execute("CREATE TABLE alias_conflicts (alias text primary key, node_ids text, detail text)")
    multi = {nm: ids for nm, ids in name2ids.items() if len(ids) > 1}
    for nm, ids in multi.items():
        cur.execute("INSERT INTO alias_conflicts VALUES (%s,%s,%s)",
                    (nm, ",".join(sorted(ids)), "注册表里重名，指向多个节点，不作别名使用"))
    # 证据里如果还出现一个别名多 id（理论上不该有），也记下来
    cur.execute("""SELECT alias, array_agg(DISTINCT node_id) FROM alias_evidence
                   GROUP BY alias HAVING count(DISTINCT node_id) > 1""")
    for alias, ids in cur.fetchall():
        cur.execute("INSERT INTO alias_conflicts VALUES (%s,%s,%s) ON CONFLICT (alias) DO NOTHING",
                    (alias, ",".join(ids), "证据冲突：同一别名指向多个节点"))
    conn.commit()
    print(f"重名/冲突 {len(multi)} 条")
    for a, ids in list(multi.items())[:10]:
        print("   ", a, "→", len(ids), "个 id（", list(sorted(ids))[:3], "…）")

    # 候选：索引里出现、但注册表里没有的实体
    # 候选表不重建：inbox 入口写进来的候选要留着；这里只补文档来的那几条
    cur.execute("""CREATE TABLE IF NOT EXISTS entity_candidates (
        name text primary key, n int, evidence text,
        status text default 'candidate', first_seen timestamptz default now(), last_seen timestamptz)""")
    for nm, chunks in cand.items():
        cur.execute("""INSERT INTO entity_candidates (name, n, evidence, last_seen)
                       VALUES (%s,%s,%s, now())
                       ON CONFLICT (name) DO UPDATE SET n=EXCLUDED.n, evidence=EXCLUDED.evidence, last_seen=now()
                       WHERE entity_candidates.status IS DISTINCT FROM 'confirmed'""",
                    (nm, len(chunks), ",".join(list(chunks)[:3])))
    conn.commit()
    print(f"候选（没匹配上注册表的）{len(cand)} 个")
    for nm in list(cand)[:15]:
        print("   ", nm, len(cand[nm]))

    # 稳定别名：≥3 次 或 有编号证据
    cur.execute("""SELECT alias, count(*), count(*) FILTER (WHERE method='id') AS n_id
                   FROM alias_evidence GROUP BY alias HAVING count(*) >= 3 OR count(*) FILTER (WHERE method='id') > 0""")
    print(f"稳定别名 {len(cur.fetchall())} 个 / 全部别名 {len(set(e[0] for e in ev))} 个")
    conn.close()


if __name__ == "__main__":
    main()
