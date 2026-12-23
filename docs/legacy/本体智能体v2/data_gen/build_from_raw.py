# -*- coding: utf-8 -*-
"""build_from_raw.py — P2 构建器：raw/canonical → 三闸校验 → clean → DB。

原则：
  · raw 是唯一输入；clean 与 DB 全部可删除重建；
  · 三闸：类型白名单（67）、关系/端点白名单（27 种 pairs）、权限级别白名单；
  · 每条对象/边都记录 source_file + source_row 到 lineage.csv；
  · 重建结果与 data/build/p0_logical.json 做逻辑指纹比对。

用法：
    ..\\ai企业\\.venv\\Scripts\\python.exe data_gen\\build_from_raw.py
    ..\\ai企业\\.venv\\Scripts\\python.exe data_gen\\build_from_raw.py --no-db
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import shutil
import sqlite3
import sys
import time
from collections import Counter
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
CANON = ROOT / "data" / "raw" / "canonical"
CLEAN = ROOT / "data" / "build" / "clean"
BUILD = ROOT / "data" / "build"
DB = ROOT / "data" / "db" / "ai_company_v2.db"
ONTO = yaml.safe_load((ROOT / "dsh" / "ontology" / "ontology.yaml")
                      .read_text(encoding="utf-8"))

OBJ_COLS = ["object_type", "object_id", "name", "properties", "permission_scope",
            "permission_level", "source_system", "effective_from", "effective_to",
            "confidence"]
REL_COLS = ["relation_type", "from_type", "from_id", "to_type", "to_id", "properties",
            "source_system", "effective_from", "effective_to", "confidence"]

SQLITE_DDL = """
CREATE TABLE IF NOT EXISTS object_type(
  code TEXT PRIMARY KEY, label TEXT, description TEXT, business_key TEXT,
  source_system TEXT, permission_level TEXT, properties_schema TEXT, version TEXT
);
CREATE TABLE IF NOT EXISTS relation_type(
  code TEXT PRIMARY KEY, label TEXT, description TEXT, direction TEXT,
  from_types TEXT, to_types TEXT, pairs TEXT, properties_schema TEXT, version TEXT
);
CREATE TABLE IF NOT EXISTS object_instance(
  object_type TEXT, object_id TEXT, name TEXT, properties TEXT,
  permission_scope TEXT, permission_level TEXT, source_system TEXT,
  effective_from TEXT, effective_to TEXT, confidence REAL,
  PRIMARY KEY(object_type, object_id)
);
CREATE TABLE IF NOT EXISTS relation_instance(
  relation_type TEXT, from_type TEXT, from_id TEXT, to_type TEXT, to_id TEXT,
  properties TEXT, source_system TEXT, effective_from TEXT, effective_to TEXT,
  confidence REAL,
  PRIMARY KEY(relation_type, from_type, from_id, to_type, to_id, effective_from)
);
CREATE INDEX IF NOT EXISTS idx_ri_from ON relation_instance(from_type, from_id);
CREATE INDEX IF NOT EXISTS idx_ri_to   ON relation_instance(to_type, to_id);
CREATE INDEX IF NOT EXISTS idx_oi_name ON object_instance(object_type, name);
CREATE INDEX IF NOT EXISTS idx_oi_perm ON object_instance(permission_level);
"""


def read_csv(path: Path) -> tuple[list[str], list[list[str]]]:
    with open(path, encoding="utf-8-sig", newline="") as f:
        reader = csv.reader(f)
        return next(reader), list(reader)


def write_csv(path: Path, cols: list[str], rows: list[list]) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(cols)
        w.writerows(rows)
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-db", action="store_true", help="只产出 clean，不重建 DB")
    args = ap.parse_args(argv)

    t0 = time.time()
    objects_def = ONTO.get("objects") or {}
    rel_pairs = set()
    for rname, rel in (ONTO.get("relations") or {}).items():
        for p in rel.get("pairs") or []:
            rel_pairs.add((rname, p.get("from"), p.get("to")))
    levels = set((ONTO.get("permissions") or {}).get("levels") or [])

    rejected: list[dict] = []
    def reject(kind, key, reason, src, row):
        rejected.append({"kind": kind, "key": key, "reason": reason,
                         "source_file": src, "source_row": row})

    # ---------------- 1. 对象 ----------------
    src_obj = "raw/canonical/object_instance.csv"
    _, obj_rows = read_csv(CANON / "object_instance.csv")
    objects = []
    seen = set()
    by_type: dict[str, list[list]] = {}
    for i, r in enumerate(obj_rows, start=2):
        d = dict(zip(OBJ_COLS, r))
        oid = (d["object_id"] or "").strip()
        otype = (d["object_type"] or "").strip()
        if not oid or not otype:
            reject("key", f"{otype}:{oid}", "主键为空", src_obj, i)
            continue
        if otype not in objects_def:
            reject("type", f"{otype}:{oid}", f"类型 {otype} 未在本体声明", src_obj, i)
            continue
        if d["permission_level"] and d["permission_level"] not in levels:
            reject("permission", f"{otype}:{oid}",
                   f"权限 {d['permission_level']} 未声明", src_obj, i)
            continue
        if (otype, oid) in seen:
            reject("duplicate", f"{otype}:{oid}", "对象主键重复", src_obj, i)
            continue
        seen.add((otype, oid))
        objects.append([d[c] for c in OBJ_COLS])
        by_type.setdefault(otype, []).append([d[c] for c in OBJ_COLS])

    # ---------------- 2. 关系 ----------------
    src_rel = "raw/canonical/relation_instance.csv"
    _, rel_rows = read_csv(CANON / "relation_instance.csv")
    edges = []
    for i, r in enumerate(rel_rows, start=2):
        d = dict(zip(REL_COLS, r))
        rtype = (d["relation_type"] or "").strip()
        ft, fi = (d["from_type"] or "").strip(), (d["from_id"] or "").strip()
        tt, ti = (d["to_type"] or "").strip(), (d["to_id"] or "").strip()
        key = f"{rtype}|{ft}:{fi}->{tt}:{ti}"
        if rtype not in (ONTO.get("relations") or {}):
            reject("relation", key, f"关系 {rtype} 未声明", src_rel, i)
            continue
        if (rtype, ft, tt) not in rel_pairs:
            reject("pair", key, f"端点组合 {ft}->{tt} 未声明", src_rel, i)
            continue
        if (ft, fi) not in seen or (tt, ti) not in seen:
            reject("endpoint", key, "端点对象不存在", src_rel, i)
            continue
        try:
            float(d["confidence"] or 1.0)
        except ValueError:
            reject("confidence", key, f"confidence={d['confidence']}", src_rel, i)
            continue
        edges.append([d[c] for c in REL_COLS])

    # ---------------- 3. clean ----------------
    if CLEAN.exists():
        shutil.rmtree(CLEAN)
    CLEAN.mkdir(parents=True, exist_ok=True)
    hashes = {}
    hashes["object_instance"] = write_csv(
        CLEAN / "object_instance.csv", OBJ_COLS, objects)
    for t, rows in sorted(by_type.items()):
        hashes[f"object/{t}"] = write_csv(
            CLEAN / "object" / f"{t}.csv", OBJ_COLS, rows)
    hashes["relation_instance"] = write_csv(
        CLEAN / "edge" / "edges.csv", REL_COLS, edges)
    for name in ("object_type.csv", "relation_type.csv"):
        src = CANON / name
        dst = CLEAN / name
        dst.write_bytes(src.read_bytes())
        hashes[name] = hashlib.sha256(dst.read_bytes()).hexdigest()

    # ---------------- 4. lineage ----------------
    with open(BUILD / "lineage.csv", "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["entity_kind", "key", "source_file", "source_row"])
        for i, r in enumerate(objects, start=2):
            d = dict(zip(OBJ_COLS, r))
            w.writerow(["object", f"{d['object_type']}:{d['object_id']}", src_obj, i])
        for i, r in enumerate(edges, start=2):
            d = dict(zip(REL_COLS, r))
            w.writerow(["edge",
                        f"{d['relation_type']}|{d['from_type']}:{d['from_id']}->"
                        f"{d['to_type']}:{d['to_id']}",
                        src_rel, i])

    with open(BUILD / "rejected.csv", "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["kind", "key", "reason", "source_file", "source_row"])
        w.writeheader()
        w.writerows(rejected)

    # ---------------- 5. DB ----------------
    if not args.no_db:
        if DB.exists():
            DB.unlink()
        con = sqlite3.connect(DB)
        con.executescript(SQLITE_DDL)
        for name, table in (("object_type.csv", "object_type"),
                            ("relation_type.csv", "relation_type")):
            cols, rows = read_csv(CANON / name)
            con.executemany(
                f"INSERT OR REPLACE INTO {table} VALUES ({','.join('?' * len(cols))})",
                rows)
        con.executemany(
            f"INSERT OR REPLACE INTO object_instance VALUES ({','.join('?' * len(OBJ_COLS))})",
            [[v if v != "" else None for v in r] for r in objects])
        con.executemany(
            f"INSERT OR REPLACE INTO relation_instance VALUES ({','.join('?' * len(REL_COLS))})",
            [[v if v != "" else None for v in r] for r in edges])
        con.commit()
        con.close()

    # ---------------- 6. 逻辑指纹与比对 ----------------
    baseline = json.loads((BUILD / "p0_logical.json").read_text(encoding="utf-8"))
    current_hash = None
    counts = {"objects": len(objects), "edges": len(edges)}
    if not args.no_db:
        con = sqlite3.connect(DB)
        cur = {
            "objects": con.execute("SELECT COUNT(*) FROM object_instance").fetchone()[0],
            "edges": con.execute("SELECT COUNT(*) FROM relation_instance").fetchone()[0],
            "types": con.execute("SELECT COUNT(DISTINCT object_type) FROM object_instance").fetchone()[0],
            "rel_types": con.execute("SELECT COUNT(DISTINCT relation_type) FROM relation_instance").fetchone()[0],
        }
        con.close()
        # 重建库的逻辑指纹（与 baseline 同一 SQL）
        con = sqlite3.connect(DB)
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
        con.close()
        current_hash = h.hexdigest()
        counts.update(cur)

    report = {
        "built_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "source": {"objects": src_obj, "relations": src_rel},
        "counts": counts,
        "rejected": dict(Counter(r["kind"] for r in rejected)),
        "rejected_total": len(rejected),
        "baseline": baseline,
        "logical_sha256": current_hash,
        "logical_match": current_hash == baseline.get("logical_sha256"),
        "clean_hashes": hashes,
        "elapsed_s": round(time.time() - t0, 2),
    }
    (BUILD / "build_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"objects={len(objects)} edges={len(edges)} rejected={len(rejected)}")
    print(f"counts={counts}")
    print(f"logical_match={report['logical_match']}")
    if rejected:
        print("rejected by kind:", report["rejected"])
    print(f"report -> {BUILD / 'build_report.json'}")
    return 0 if report["logical_match"] or args.no_db else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
