"""V3 · 把对上本体的三元组写进 Neo4j。

跟 V2（:UL）彻底分开：V3 的节点标签一律 `V3_<类英文名>`，边类型用本体里给的英文名。
一条边带 lineage：chunk_id / doc_id / evidence / 原始的 rel 与两端类型名 —— 缺了这个没法做增量。

节点唯一性靠 (label, name)。同一条事实在不同块里出现，会留多条边（各自带自己的 chunk_id），
不合并——合并就把「哪一段说的」丢了。

跑法：
  E:/项目/.venv/Scripts/python.exe src_v3/import_graph_v3.py --dry
  E:/项目/.venv/Scripts/python.exe src_v3/import_graph_v3.py
  ... --drop   先删掉所有 V3_ 标签的节点再导（重置用，只动 V3）
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT_DIR = Path(__file__).resolve().parent.parent          # E:\项目\1
ENV = ROOT_DIR.parent / ".env"                              # E:\项目\.env
SRC = ROOT_DIR / "data" / "v3" / "triples_fixed.jsonl"   # 由 fix_edges.py 从 triples_v1 修出来的
ONT = ROOT_DIR / "data" / "v3" / "ontology.json"

PREFIX = "V3_"
OTHER_LABEL = PREFIX + "Other"


def load_env() -> dict:
    env = {}
    if ENV.exists():
        for line in ENV.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip()
    return env


def label_of(cls_cn: str, cls_en: dict[str, str]) -> str:
    en = cls_en.get(cls_cn)
    return PREFIX + en if en else OTHER_LABEL


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--drop", action="store_true")
    args = ap.parse_args()

    ont = json.loads(ONT.read_text(encoding="utf-8"))
    cls_en = {c["name"]: c["en"] for c in ont["classes"]}
    rows = [json.loads(l) for l in SRC.read_text(encoding="utf-8").splitlines() if l.strip()]

    rels = Counter(r["rel_en"] for r in rows)
    labels = Counter(label_of(r["head_cls"], cls_en) for r in rows)
    labels.update(label_of(r["tail_cls"], cls_en) for r in rows)
    print(f"边 {len(rows)}｜关系类型 {len(rels)}｜节点标签 {len(labels)}")
    print("  边:", " ".join(f"{k}{v}" for k, v in rels.most_common(6)), "…")
    if args.dry:
        return 0

    from neo4j import GraphDatabase
    env = load_env()
    drv = GraphDatabase.driver(env.get("NEO4J_URI", "bolt://localhost:7687"),
                               auth=(env.get("NEO4J_USER", "neo4j"), env.get("NEO4J_PASS", "")))

    with drv.session() as s:
        if args.drop:
            n = s.run(f"MATCH (n) WHERE any(l IN labels(n) WHERE l STARTS WITH '{PREFIX}') "
                      f"DETACH DELETE n RETURN count(*) AS c").single()["c"]
            print(f"删掉 V3 节点 {n} 个")

        # 索引：每类按 name 唯一
        for lab in set(labels) | {OTHER_LABEL}:
            s.run(f"CREATE CONSTRAINT {lab}_name IF NOT EXISTS FOR (n:{lab}) REQUIRE n.name IS UNIQUE")

        q = (
            "UNWIND $rows AS r "
            "MERGE (h:{hl} {{name: r.head}}) "
            "MERGE (t:{tl} {{name: r.tail}}) "
            "MERGE (h)-[e:{rel} {{chunk_id: r.chunk_id}}]->(t) "
            "SET e.doc_id = r.docId, e.evidence = r.evidence, "
            "    e.rel_raw = r.rel, e.head_type_raw = r.head_type_raw, "
            "    e.tail_type_raw = r.tail_type_raw, e.ontology = r.version"
        )
        # 按 (head 标签, rel 类型, tail 标签) 分组——Cypher 里标签和关系类型不能参数化
        groups: dict[tuple[str, str, str], list[dict]] = {}
        for r in rows:
            key = (label_of(r["head_cls"], cls_en), r["rel_en"], label_of(r["tail_cls"], cls_en))
            groups.setdefault(key, []).append({**r, "version": ont["version"]})

        done = 0
        for (hl, rel, tl), batch in groups.items():
            s.run(q.format(hl=hl, tl=tl, rel=rel), rows=batch)
            done += len(batch)
        print(f"写入 {done} 条边，{len(groups)} 个 (头标签,关系,尾标签) 组合")

        got = s.run(
            f"MATCH (n) WHERE any(l IN labels(n) WHERE l STARTS WITH '{PREFIX}') "
            f"RETURN count(n) AS nodes").single()["nodes"]
        edges = s.run(
            "MATCH ()-[e]->() WHERE e.ontology = $v RETURN count(e) AS c",
            v=ont["version"]).single()["c"]
        print(f"库里：V3 节点 {got}，V3 边 {edges}")

        print("\n按类：")
        for lab in sorted(labels):
            c = s.run(f"MATCH (n:{lab}) RETURN count(n) AS c").single()["c"]
            print(f"  {lab:16s} {c}")

        # 抽查一条：能不能倒查回原文
        one = s.run(
            "MATCH (a)-[e]->(b) WHERE e.ontology = $v AND e.rel_raw = '根因' "
            "RETURN a.name AS h, b.name AS t, e.chunk_id AS cid, e.evidence AS ev LIMIT 1",
            v=ont["version"]).single()
        if one:
            print(f"\n抽查：{one['h']} → {one['t']}  ({one['cid']})\n  ev: {one['ev']}")
    drv.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
