# -*- coding: utf-8 -*-
"""bootstrap_raw_v1.py — P2 一次性物化：把已验收的 P0 库写成 raw/canonical。

背景：体检发现旧项目 raw/structured 与 ai_company_v2.db 来自两次不同生成，
      29,567 个对象、37,286 条边不一致。若直接用现 raw 重建，会推翻 540 条测试。
      因此先把已验收的库物化成 raw 的 v1 权威快照；之后所有修改都从 raw/canonical 出发。

产物：
  data/raw/canonical/object_type.csv
  data/raw/canonical/relation_type.csv
  data/raw/canonical/object_instance.csv
  data/raw/canonical/relation_instance.csv
  data/build/baseline_snapshot.db   （P0 只读对照库）
  data/build/p0_logical.json        （逻辑指纹，用于重建比对）
"""
from __future__ import annotations

import csv
import hashlib
import json
import shutil
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "data" / "db" / "ai_company_v2.db"
CANON = ROOT / "data" / "raw" / "canonical"
BUILD = ROOT / "data" / "build"


def export(con: sqlite3.Connection, table: str, cols: list[str], path: Path) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = con.execute(f"SELECT {','.join(cols)} FROM {table}").fetchall()
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(cols)
        for r in rows:
            w.writerow(["" if v is None else v for v in r])
    return len(rows)


def logical_hash(con: sqlite3.Connection) -> str:
    h = hashlib.sha256()
    for r in con.execute(
            "SELECT object_type,object_id,name,properties,permission_scope,"
            "permission_level,source_system,effective_from,effective_to,confidence "
            "FROM object_instance ORDER BY object_type,object_id"):
        h.update(("O|" + "|".join("" if v is None else str(v) for v in r) + "\n")
                 .encode("utf-8"))
    for r in con.execute(
            "SELECT relation_type,from_type,from_id,to_type,to_id,properties,"
            "source_system,effective_from,effective_to,confidence "
            "FROM relation_instance ORDER BY relation_type,from_type,from_id,to_type,to_id,effective_from"):
        h.update(("E|" + "|".join("" if v is None else str(v) for v in r) + "\n")
                 .encode("utf-8"))
    return h.hexdigest()


def main() -> int:
    BUILD.mkdir(parents=True, exist_ok=True)
    shutil.copy2(DB, BUILD / "baseline_snapshot.db")

    con = sqlite3.connect(DB)
    n_obj_type = export(con, "object_type",
                        ["code", "label", "description", "business_key", "source_system",
                         "permission_level", "properties_schema", "version"],
                        CANON / "object_type.csv")
    n_rel_type = export(con, "relation_type",
                        ["code", "label", "description", "direction", "from_types",
                         "to_types", "pairs", "properties_schema", "version"],
                        CANON / "relation_type.csv")
    n_obj = export(con, "object_instance",
                   ["object_type", "object_id", "name", "properties", "permission_scope",
                    "permission_level", "source_system", "effective_from", "effective_to",
                    "confidence"],
                   CANON / "object_instance.csv")
    n_rel = export(con, "relation_instance",
                   ["relation_type", "from_type", "from_id", "to_type", "to_id",
                    "properties", "source_system", "effective_from", "effective_to",
                    "confidence"],
                   CANON / "relation_instance.csv")
    digest = logical_hash(con)
    counts = {
        "object_type": n_obj_type,
        "relation_type": n_rel_type,
        "object_instance": n_obj,
        "relation_instance": n_rel,
    }
    con.close()

    (BUILD / "p0_logical.json").write_text(json.dumps({
        "logical_sha256": digest,
        "counts": counts,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    print("canonical ->", CANON)
    print("counts:", counts)
    print("logical_sha256:", digest)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
