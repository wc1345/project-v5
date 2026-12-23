# -*- coding: utf-8 -*-
"""test_p25.py — P2.5 契约：业务表回填后能逐字段重建 canonical。"""
import csv
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

ALIGNED = ROOT / "data" / "raw" / "tables_aligned"
CANON = ROOT / "data" / "raw" / "canonical"
BACKFILL = ROOT / "data" / "build" / "p25_backfill_report.json"
VERIFY = ROOT / "data" / "build" / "p25_verify.json"

PASS, FAIL = "✅", "❌"
results = []


def check(name, ok, detail=""):
    results.append((name, ok))
    print(f"  {PASS if ok else FAIL} {name}" + ("" if ok else f"   ← {detail}"))


def ids(path: Path, col: str = "object_id") -> set[str]:
    with open(path, encoding="utf-8-sig", newline="") as f:
        return {r[col] for r in csv.DictReader(f)}


report = json.loads(BACKFILL.read_text(encoding="utf-8")) if BACKFILL.exists() else {}

print("\n=== 1. 回填产物 ===")
check("tables_aligned 存在", ALIGNED.exists(), str(ALIGNED))
check("回填 67 张对象表", report.get("tables") == 67, str(report.get("tables")))
check("回填 138,474 行对象", report.get("aligned_rows") == 138474,
      str(report.get("aligned_rows")))
check("按主键对齐 65 表", len(report.get("by_key") or []) == 65,
      str(len(report.get("by_key") or [])))
check("按位置对齐 = budget/revenue_detail",
      report.get("by_position") == ["budget", "revenue_detail"],
      str(report.get("by_position")))
check("重复回填无新增差异（幂等）",
      report.get("conflict_rows") == 0 and not report.get("derived"),
      f"conflicts={report.get('conflict_rows')} derived={report.get('derived')}")
edges = report.get("edges") or {}
check("边 = 172,020 且无缺口",
      edges.get("canonical") == 172020 and edges.get("canonical_only") == 0
      and edges.get("structured_only") == 0, str(edges))

print("\n=== 2. 治理列与 canonical_id ===")
canon_cnt = {}
for r in csv.DictReader(open(CANON / "object_instance.csv", encoding="utf-8")):
    canon_cnt[r["object_type"]] = canon_cnt.get(r["object_type"], 0) + 1

for t in ("contract", "customer", "revenue_monthly", "budget", "revenue_detail"):
    f = ALIGNED / f"{t}.csv"
    with open(f, encoding="utf-8-sig", newline="") as fh:
        rdr = csv.DictReader(fh)
        rows = list(rdr)
        cols = rdr.fieldnames or []
    got_ids = {r.get("canonical_id") for r in rows}
    check(f"{t} 行数 = canonical", len(rows) == canon_cnt.get(t, -1),
          f"{len(rows)} vs {canon_cnt.get(t)}")
    check(f"{t} canonical_id 唯一", len(got_ids) == len(rows),
          str(len(got_ids) - len(rows)))
    check(f"{t} 治理列齐全",
          all(c in cols for c in ("canonical_id", "canonical_name",
                                  "permission_level", "source_system",
                                  "effective_from", "confidence")),
          str([c for c in cols if c.startswith("canonical")]))
    # source_system / confidence 在 canonical 里本就允许为空（如 revenue_detail）
    check(f"{t} 治理值非空",
          all(r.get("canonical_name") and r.get("permission_level")
              for r in rows[:20]))

print("\n=== 3. 逐字段重建校验 ===")
p = subprocess.run([sys.executable, str(ROOT / "data_gen" / "build_from_tables.py")],
                   cwd=str(ROOT), capture_output=True, text=True,
                   encoding="utf-8", errors="replace")
check("重建脚本返回 0", p.returncode == 0, (p.stderr or "")[-300:])
check("重建输出 PASS", "P2.5 校验：PASS" in (p.stdout or ""),
      (p.stdout or "")[-300:])
verify = json.loads(VERIFY.read_text(encoding="utf-8")) if VERIFY.exists() else {}
check("对象 138,474 / 不一致 0",
      verify.get("objects_built") == 138474 and verify.get("objects_bad") == 0,
      str(verify.get("objects_bad")))
check("关系 172,020 / 不一致 0",
      verify.get("edges_built") == 172020 and verify.get("edges_bad") == 0,
      str(verify.get("edges_bad")))

print("\n=== 4. apply 状态 ===")
APPLY = ROOT / "data" / "build" / "p25_apply_report.json"
BACKUP = ROOT / "data" / "raw" / "structured_pre_p25"
STRUCT = ROOT / "data" / "raw" / "structured"
apply = json.loads(APPLY.read_text(encoding="utf-8")) if APPLY.exists() else {}
check("apply 报告存在且应用 68 个 CSV",
      apply.get("applied_files") == 68, str(apply.get("applied_files")))
check("原 structured 已备份 68 个文件",
      BACKUP.exists() and len([p for p in BACKUP.glob("*") if p.is_file()]) == 68,
      str(len(list(BACKUP.glob("*"))) if BACKUP.exists() else 0))
for name in ("contract.csv", "revenue_detail.csv", "_edges.csv"):
    same = ((STRUCT / name).exists() and (ALIGNED / name).exists()
            and (STRUCT / name).read_bytes() == (ALIGNED / name).read_bytes())
    check(f"structured/{name} 与回填表一致", same)
with open(BACKUP / "revenue_detail.csv", encoding="utf-8-sig", newline="") as f:
    old_rows = sum(1 for _ in csv.DictReader(f))
check("备份保留 revenue_detail 旧 4,000 行", old_rows == 4000, str(old_rows))

passed = sum(1 for _, ok in results if ok)
print(f"\n结果：{passed}/{len(results)} 通过")
sys.exit(0 if passed == len(results) else 1)
