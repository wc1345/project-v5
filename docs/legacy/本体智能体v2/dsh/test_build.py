# -*- coding: utf-8 -*-
"""test_build.py — P2 构建契约（离线）

验收：
  1. build_report.json 逻辑指纹与 P0 一致，rejected=0；
  2. clean 产出 67 个对象表 + 边表；
  3. lineage 行数 = 对象数 + 边数；
  4. 抽样 200 条对象 / 200 条边，lineage 能回到 canonical 的同一行；
  5. 0 条悬空边；权限分布与 P0 快照一致。
"""
import csv
import json
import os
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / "data" / "build"
CANON = ROOT / "data" / "raw" / "canonical"
DB = ROOT / "data" / "db" / "ai_company_v2.db"
BASE = BUILD / "baseline_snapshot.db"

PASS, FAIL = "✅", "❌"
results = []


def check(name, ok, detail=""):
    results.append((name, ok, detail))
    print(f"  {PASS if ok else FAIL} {name}" + ("" if ok else f"   ← {detail}"))


report = json.loads((BUILD / "build_report.json").read_text(encoding="utf-8"))

print("\n=== 1. 构建报告 ===")
check("逻辑指纹与 P0 一致", report.get("logical_match") is True,
      str(report.get("logical_sha256")))
check("rejected=0", report.get("rejected_total") == 0, str(report.get("rejected")))
check("对象 138,474", report.get("counts", {}).get("objects") == 138474,
      str(report.get("counts")))
check("关系 172,020", report.get("counts", {}).get("edges") == 172020,
      str(report.get("counts")))

print("\n=== 2. clean 产出 ===")
obj_files = list((BUILD / "clean" / "object").glob("*.csv"))
check("clean 对象表 67 个", len(obj_files) == 67, str(len(obj_files)))
check("clean 边表存在", (BUILD / "clean" / "edge" / "edges.csv").exists())

print("\n=== 3. lineage ===")
lineage = list(csv.DictReader(open(BUILD / "lineage.csv", encoding="utf-8")))
n_obj = sum(1 for r in lineage if r["entity_kind"] == "object")
n_edge = sum(1 for r in lineage if r["entity_kind"] == "edge")
check("lineage 对象行数", n_obj == 138474, str(n_obj))
check("lineage 边行数", n_edge == 172020, str(n_edge))

# 抽样回验：source_row 指回 canonical 的同一 key
obj_keys = []
with open(CANON / "object_instance.csv", encoding="utf-8-sig", newline="") as f:
    rd = csv.reader(f)
    next(rd)
    for r in rd:
        obj_keys.append(f"{r[0]}:{r[1]}")
edge_keys = []
with open(CANON / "relation_instance.csv", encoding="utf-8-sig", newline="") as f:
    rd = csv.reader(f)
    next(rd)
    for r in rd:
        edge_keys.append(f"{r[0]}|{r[1]}:{r[2]}->{r[3]}:{r[4]}")

obj_line = [r for r in lineage if r["entity_kind"] == "object"]
edge_line = [r for r in lineage if r["entity_kind"] == "edge"]
bad_obj = [r for r in obj_line[::max(1, len(obj_line) // 200)][:200]
           if obj_keys[int(r["source_row"]) - 2] != r["key"]]
bad_edge = [r for r in edge_line[::max(1, len(edge_line) // 200)][:200]
            if edge_keys[int(r["source_row"]) - 2] != r["key"]]
check("对象抽样 200 条可回溯", not bad_obj, str(bad_obj[:2]))
check("边抽样 200 条可回溯", not bad_edge, str(bad_edge[:2]))

print("\n=== 4. DB 一致性 ===")
con = sqlite3.connect(DB)
orphan = con.execute(
    "SELECT COUNT(*) FROM relation_instance r "
    "WHERE NOT EXISTS (SELECT 1 FROM object_instance o "
    "  WHERE o.object_type=r.from_type AND o.object_id=r.from_id) "
    "   OR NOT EXISTS (SELECT 1 FROM object_instance o "
    "  WHERE o.object_type=r.to_type AND o.object_id=r.to_id)").fetchone()[0]
check("悬空边 0", orphan == 0, str(orphan))
perm_new = dict(con.execute(
    "SELECT permission_level, COUNT(*) FROM object_instance GROUP BY 1").fetchall())
con.close()
con = sqlite3.connect(BASE)
perm_base = dict(con.execute(
    "SELECT permission_level, COUNT(*) FROM object_instance GROUP BY 1").fetchall())
con.close()
check("权限分布与 P0 一致", perm_new == perm_base, f"{perm_new} vs {perm_base}")

passed = sum(1 for _, ok, _ in results if ok)
print(f"\n结果：{passed}/{len(results)} 通过")
sys.exit(0 if passed == len(results) else 1)
