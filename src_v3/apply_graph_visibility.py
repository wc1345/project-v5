"""图侧的可见性：边跟着来源文档走，节点取来源的并集。

- **边**：`e.visibility` = 它来自那份文档的可见性（精确，查询时按它过滤）
- **节点**：`n.visibility` = 所有来源边可见性的并集（宽松）——
  知道「林恪」这个名字存在不等于知道事故里的细节，细节在边上；
  但节点也不能完全不标，否则一线能看见只出现在 exec 文档里的名字。

跑：
  E:/项目/.venv/Scripts/python.exe src_v3/apply_graph_visibility.py
  ... --check dept:SRE   以这个身份问一句，看 14 那份还能不能捞到
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = Path(__file__).resolve().parent.parent
VIS = ROOT / "data" / "company" / "visibility.json"


def env() -> dict:
    d = {}
    for line in (ROOT.parent / ".env").read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            d[k.strip()] = v.strip()
    return d


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", default="")
    args = ap.parse_args()

    vis = {k: v for k, v in json.loads(VIS.read_text(encoding="utf-8")).items()
           if not k.startswith("_")}

    from neo4j import GraphDatabase
    e = env()
    drv = GraphDatabase.driver(e.get("NEO4J_URI", "bolt://localhost:7687"),
                               auth=(e.get("NEO4J_USER", "neo4j"), e.get("NEO4J_PASS", "")))
    with drv.session() as s:
        if args.check:
            role = args.check
            # 以某个身份：边可见 + 节点可见 才查得到
            q = ("MATCH (a)-[r]->(b) WHERE r.ontology='v1' "
                 "AND ('all' IN r.visibility OR $role IN r.visibility) "
                 "RETURN r.doc_id AS d, count(*) AS n ORDER BY n DESC")
            rows = s.run(q, role=role).data()
            print(f"角色 {role}：可见边 {sum(r['n'] for r in rows)} 条，来自 {len(rows)} 份文档")
            for r in rows:
                print(f"  {r['d']:34s} {r['n']}")
            leak = s.run("MATCH ()-[r]->() WHERE r.ontology='v1' AND r.doc_id='14-销售FAQ-对客口径' "
                         "AND NOT ('all' IN r.visibility OR $role IN r.visibility) "
                         "RETURN count(r) AS c", role=role).single()["c"]
            print(f"  （14-销售FAQ 对它是隐藏的，隐藏边数 {leak}）")
            drv.close()
            return 0

        docs: dict[str, list[str]] = {}
        for r in s.run("MATCH ()-[r]->() WHERE r.ontology='v1' AND r.doc_id IS NOT NULL "
                       "RETURN DISTINCT r.doc_id AS d").data():
            docs[r["d"]] = vis.get(r["d"], [])
        for d, v in docs.items():
            s.run("MATCH ()-[r]->() WHERE r.ontology='v1' AND r.doc_id=$d SET r.visibility=$v",
                  d=d, v=v)
        print(f"边可见性：{len(docs)} 份文档 → {sum(1 for v in docs.values() if not v)} 份无人可见")

        # 节点：来源并集
        rows = s.run("MATCH (n)-[r]-() WHERE r.ontology='v1' AND r.visibility IS NOT NULL "
                     "RETURN elementId(n) AS i, collect(r.visibility) AS vs").data()
        n_plug = 0
        for r in rows:
            vs = r["vs"]
            if any("all" in v for v in vs):
                merged = ["all"]
            else:
                merged = sorted({x for v in vs for x in v})
            s.run("MATCH (n) WHERE elementId(n)=$i SET n.visibility=$v", i=r["i"], v=merged)
            n_plug += 1
        print(f"节点可见性：{n_plug} 个节点按来源并集写好")

        total = s.run("MATCH ()-[r]->() WHERE r.ontology='v1' RETURN count(r) AS c").single()["c"]
        marked = s.run("MATCH ()-[r]->() WHERE r.ontology='v1' AND r.visibility IS NOT NULL "
                       "RETURN count(r) AS c").single()["c"]
        print(f"边 {total} 条，标了可见性的 {marked} 条")
    drv.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
