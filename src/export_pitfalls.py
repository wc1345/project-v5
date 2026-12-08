"""导出当前图里的坑（Pitfall）节点，切成批文件给 WorkBuddy 判同义。

输出：
  data/merge2/grp_NN.txt    每批 40 个名字，带度数和一个例子边

用法：
  E:/项目/.venv/Scripts/python.exe src/export_pitfalls.py
"""
import json
import os
import sys
from collections import defaultdict
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "merge2"
PER_BATCH = 40
LABEL = "UL"


def load_env():
    env = {}
    for line in open(ROOT.parent / ".env", encoding="utf-8"):
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip()
    return env


def main():
    env = load_env()
    from neo4j import GraphDatabase
    drv = GraphDatabase.driver(env.get("NEO4J_URI", "bolt://localhost:7687"),
                               auth=(env.get("NEO4J_USER", "neo4j"), env.get("NEO4J_PASS", "")))
    with drv.session() as s:
        rows = s.run(
            f"MATCH (n:{LABEL} {{kind:'Pitfall'}}) "
            "OPTIONAL MATCH (n)-[r]-(m) "
            "RETURN n.name AS name, COUNT { (n)--() } AS deg, "
            "       collect(startNode(r).name + ' --' + type(r) + '--> ' + endNode(r).name)[..2] AS links, "
            "       collect(r.evidence)[0] AS ev "
            "ORDER BY deg DESC, name"
        ).data()
    drv.close()

    if OUT.exists():
        for f in OUT.glob("grp_*.txt"):
            f.unlink()
    OUT.mkdir(parents=True, exist_ok=True)

    batches = [rows[i:i + PER_BATCH] for i in range(0, len(rows), PER_BATCH)]
    for bi, batch in enumerate(batches, 1):
        lines = [f"# 第 {bi} 批，共 {len(batches)} 批（{len(batch)} 个名字）", ""]
        for i, r in enumerate(batch, 1):
            lines.append(f"{i:2d}. {r['name']}   [Pitfall，连 {r['deg']} 条边]")
            for lk in (r["links"] or [])[:1]:
                lines.append(f"    例：{lk}")
            ev = (r["ev"] or "").strip().replace("\n", " ")
            if ev:
                lines.append(f"    原文：{ev[:150]}")
            lines.append("")
        (OUT / f"grp_{bi:02d}.txt").write_text("\n".join(lines), encoding="utf-8")

    print(f"坑节点 {len(rows)} 个，{len(batches)} 批，写到 {OUT}")
    print("前 10 个：")
    for r in rows[:10]:
        print(f"  {r['name']}（{r['deg']}）")


if __name__ == "__main__":
    main()
