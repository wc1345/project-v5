"""核对 12 道题：每条预期边在图里在不在，顺手把证据原文抓出来，生成题面 md。"""
import json, os, sys
from neo4j import GraphDatabase
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
Q = os.path.join(HERE, "..", "data", "questions_v2.json")
OUT = os.path.join(HERE, "..", "docs", "12道题-v2.md")

env = {}
for line in open(os.path.join(ROOT, ".env"), encoding="utf-8"):
    line = line.strip()
    if line and not line.startswith("#") and "=" in line:
        k, v = line.split("=", 1); env[k.strip()] = v.strip()
d = GraphDatabase.driver(env.get("NEO4J_URI", "bolt://localhost:7687"),
                         auth=(env.get("NEO4J_USER", "neo4j"), env.get("NEO4J_PASS", "")))
qs = json.load(open(Q, encoding="utf-8"))
lines = ["# 12 道题 · v2（ultralytics 文档）", "",
         "生成：`src/check_questions.py`，每条预期边都在 Neo4j `:UL` 图上核过，没核到的会标 ✗。",
         "边的方向照图库原样：多数是「原因/修法 → 现象」。", ""]
bad = 0
with d.session() as s:
    for q in qs:
        lines.append(f"## {q['id']} · {q['型']}")
        lines.append("")
        lines.append(f"**问**：{q['q']}")
        lines.append("")
        lines.append("**预期答**：")
        for a in q["ans"]:
            lines.append(f"- {a}")
        lines.append("")
        lines.append("**图上的依据**：")
        for h, rel, t in q["edges"]:
            row = s.run(f"MATCH (a:UL {{name:$h}})-[e:{rel}]->(b:UL {{name:$t}}) RETURN e.evidence AS ev", h=h, t=t).single()
            if row:
                ev = (row["ev"] or "").replace("\n", " ")[:220]
                lines.append(f"- `{h}` -{rel}-> `{t}`　原文：{ev}")
            else:
                bad += 1
                lines.append(f"- ✗ 图上没有：`{h}` -{rel}-> `{t}`")
        lines.append("")
open(OUT, "w", encoding="utf-8").write("\n".join(lines))
print(f"12 道题核对完，缺边 {bad} 条 → {os.path.normpath(OUT)}")
