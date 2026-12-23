# -*- coding: utf-8 -*-
"""test_ontology.py — 本体层契约测试（离线）

验收：
  1. ontology.yaml / mapping.yaml 可加载，版本与状态齐全；
  2. 67 个对象类型、27 种关系、68 张映射表；
  3. DB 的类型与关系对全部被本体覆盖；
  4. 映射文件存在、表头无漏列、外键目标类型已定义；
  5. 权限五档、四角色齐全；指标指向已定义类型。
"""
import os
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("KG_DB", str(ROOT / "data" / "db" / "ai_company_v2.db"))

from dsh.kg_ontology import (load_mapping, load_ontology,  # noqa: E402
                             validate)

PASS, FAIL = "✅", "❌"
results = []


def check(name, ok, detail=""):
    results.append((name, ok, detail))
    print(f"  {PASS if ok else FAIL} {name}" + ("" if ok else f"   ← {detail}"))


onto = load_ontology()
mapping = load_mapping()
errors, warnings, summary = validate()
con = sqlite3.connect(os.environ["KG_DB"])
db_types = {r[0] for r in con.execute("select distinct object_type from object_instance")}
db_pairs = {(r[0], r[1], r[2]) for r in con.execute(
    "select distinct relation_type, from_type, to_type from relation_instance")}
db_obj = con.execute("select count(*) from object_instance").fetchone()[0]
db_rel = con.execute("select count(*) from relation_instance").fetchone()[0]

print("\n=== 1. 文件与版本 ===")
check("ontology.yaml 可加载", bool(onto))
check("mapping.yaml 可加载", bool(mapping))
check("有版本号且为草案", bool(onto.get("version")) and onto.get("status") == "draft",
      f"{onto.get('version')} / {onto.get('status')}")

print("\n=== 2. 覆盖度 ===")
check("对象类型 67", len(onto.get("objects") or {}) == 67, str(len(onto.get("objects") or {})))
check("关系类型 27", len(onto.get("relations") or {}) == 27, str(len(onto.get("relations") or {})))
check("DB 类型全部进本体", not (db_types - set(onto.get("objects") or {})),
      str(sorted(db_types - set(onto.get("objects") or {}))[:5]))

onto_pairs = set()
for rname, rel in (onto.get("relations") or {}).items():
    for p in rel.get("pairs") or []:
        onto_pairs.add((rname, p.get("from"), p.get("to")))
check("DB 关系对全部进本体", not (db_pairs - onto_pairs),
      str(sorted(db_pairs - onto_pairs)[:5]))

print("\n=== 3. 映射 ===")
tables = mapping.get("tables") or {}
check("映射表 68 张", len(tables) == 68, str(len(tables)))
missing_files = [t for t, s in tables.items()
                 if s.get("kind") != "relation_source"
                 and not (ROOT / "data" / (s.get("file") or "")).exists()]
check("映射文件都存在", not missing_files, str(missing_files[:3]))

print("\n=== 4. 指标与权限 ===")
metrics = onto.get("metrics") or {}
bad_metrics = [k for k, v in metrics.items()
               if v.get("object_type") not in (onto.get("objects") or {})]
check("指标指向已定义类型", not bad_metrics, str(bad_metrics[:3]))
perms = onto.get("permissions") or {}
check("权限五档", len(perms.get("levels") or []) == 5, str(perms.get("levels")))
check("四角色映射", set((perms.get("role_map") or {}).keys()) == {"boss", "rd", "sales", "admin"},
      str(sorted((perms.get("role_map") or {}).keys())))

print("\n=== 5. 统计与校验器 ===")
check("stats 对象数一致", (onto.get("stats") or {}).get("objects") == db_obj,
      f"{ (onto.get('stats') or {}).get('objects') } vs {db_obj}")
check("stats 关系数一致", (onto.get("stats") or {}).get("relations") == db_rel,
      f"{ (onto.get('stats') or {}).get('relations') } vs {db_rel}")
check("校验器 0 错误", not errors, "；".join(errors[:3]))

passed = sum(1 for _, ok, _ in results if ok)
total = len(results)
print(f"\n结果：{passed}/{total} 通过")
if warnings:
    print(f"警告 {len(warnings)} 条（不阻断）")
sys.exit(0 if passed == total else 1)
