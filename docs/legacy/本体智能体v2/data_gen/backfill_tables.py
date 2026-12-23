# -*- coding: utf-8 -*-
"""backfill_tables.py — P2.5：把 canonical 的治理字段与属性回填到业务表。

原则：
  · 不覆盖 `data/raw/structured/`，回填结果写 `data/raw/tables_aligned/`；
  · canonical 是 v1 权威值，字段冲突以 canonical 为准，并逐条记入报告；
  · 每张表补 `canonical_id` 与 name/permission_scope/permission_level/
    source_system/effective_from/effective_to/confidence；
  · 行对齐顺序：主键（含复合键/分隔符自动探测）→ 全表位置 → canonical 派生；
  · `_edges.csv` 同步补齐 canonical-only 的 7,286 条边。

用法：
    ..\\ai企业\\.venv\\Scripts\\python.exe data_gen\\backfill_tables.py
"""
from __future__ import annotations

import csv
import json
from collections import Counter
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / "raw"
STRUCT = RAW / "structured"
ALIGNED = RAW / "tables_aligned"
CANON = RAW / "canonical"
BUILD = ROOT / "data" / "build"
REPORT = BUILD / "p25_backfill_report.json"
SCHEMA = ALIGNED / "_schema.yaml"

MAPPING = yaml.safe_load(
    (ROOT / "dsh" / "ontology" / "mapping.yaml").read_text(encoding="utf-8"))
TABLES = MAPPING["tables"]
GOV_COLS = ["canonical_name", "permission_scope", "permission_level", "source_system",
            "effective_from", "effective_to", "confidence"]
REL_COLS = ["relation_type", "from_type", "from_id", "to_type", "to_id",
            "properties", "source_system", "effective_from", "effective_to",
            "confidence"]


def read_csv(path: Path) -> tuple[list[str], list[dict]]:
    with open(path, encoding="utf-8-sig", newline="") as f:
        r = csv.DictReader(f)
        cols = [c.lstrip("\ufeff") for c in (r.fieldnames or [])]
        rows = [{str(k).lstrip("\ufeff"): (v if v is not None else "")
                 for k, v in row.items() if k is not None} for row in r]
    return cols, rows


def write_csv(path: Path, cols: list[str], rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def load_canonical() -> tuple[dict[str, list[dict]], list[dict]]:
    _, rows = read_csv(CANON / "object_instance.csv")
    by_type: dict[str, list[dict]] = {}
    for r in rows:
        by_type.setdefault(r["object_type"], []).append(r)
    _, edges = read_csv(CANON / "relation_instance.csv")
    return by_type, edges


def _key_expr(spec: dict, rows: list[dict], canon_ids: set[str]) -> tuple[str | None, str | None]:
    """找一个能生成 canonical_id 的表达式：单列或复合列 + 分隔符。"""
    keys = spec.get("key_columns") or []
    cols = list(rows[0]) if rows else []
    if not keys or not rows:
        return None, None
    # 单列直接命中（跳过回填后新增的治理列，保证重复回填结果稳定）
    skip = {"canonical_id", "canonical_name", "permission_scope",
            "permission_level", "source_system", "effective_from",
            "effective_to", "confidence"}
    for c in cols:
        if c in skip:
            continue
        vals = {str(r.get(c, "")) for r in rows}
        if vals == canon_ids:
            return c, None
    # 复合键 + 分隔符
    for sep in ("::", "·", "|"):
        vals = {sep.join(str(r.get(k, "")) for k in keys) for r in rows}
        if vals == canon_ids:
            return "+".join(keys), sep
    return None, None


def _row_id(row: dict, expr: str, sep: str | None) -> str:
    if "+" in expr and sep is not None:
        return sep.join(str(row.get(k, "")) for k in expr.split("+"))
    return str(row.get(expr, ""))


def _positional_ok(struct_rows: list[dict], canon_rows: list[dict]) -> bool:
    if len(struct_rows) != len(canon_rows) or not struct_rows:
        return False
    shared = [c for c in struct_rows[0]
              if c in json.loads(canon_rows[0]["properties"] or "{}")]
    if not shared:
        return False
    hit = tot = 0
    for s, c in zip(struct_rows, canon_rows):
        cp = json.loads(c["properties"] or "{}")
        for col in shared:
            tot += 1
            hit += int(str(s.get(col, "")) == str(cp.get(col, "")))
    return tot > 0 and hit / tot >= 0.99


def main() -> int:
    canon_by_type, canon_edges = load_canonical()
    prop_keys: dict[str, list[str]] = {}
    for t, rows in canon_by_type.items():
        keys: list[str] = []
        for r in rows:
            for k in json.loads(r["properties"] or "{}"):
                if k not in keys:
                    keys.append(k)
        prop_keys[t] = keys

    ALIGNED.mkdir(parents=True, exist_ok=True)
    report = {"tables": 0, "objects": 0, "aligned_rows": 0,
              "by_key": [], "by_position": [], "derived": [],
              "conflict_rows": 0, "conflict_columns": Counter(),
              "unmatched_structured": {}, "tables_detail": {}}

    for tname, spec in TABLES.items():
        if tname == "_edges" or spec.get("kind") == "relation_source":
            continue
        otype = spec.get("object_type") or tname
        canon_rows = canon_by_type.get(otype, [])
        cols, srows = read_csv(STRUCT / f"{tname}.csv")
        canon_ids = {r["object_id"] for r in canon_rows}
        report["tables"] += 1
        report["objects"] += len(canon_rows)

        expr, sep = _key_expr(spec, srows, canon_ids)
        mode = "by_key"
        smap: dict[str, dict] = {}
        if expr:
            for r in srows:
                smap.setdefault(_row_id(r, expr, sep), r)
        elif _positional_ok(srows, canon_rows):
            mode = "by_position"
            smap = {c["object_id"]: s for s, c in zip(srows, canon_rows)}
        else:
            mode = "derived"
        report[mode].append(tname)

        # 目标列：原列 + canonical_id + 缺失属性列 + 治理列
        out_cols = list(cols)
        for c in ["canonical_id"] + prop_keys.get(otype, []) + GOV_COLS:
            if c not in out_cols:
                out_cols.append(c)

        conflicts = Counter()
        aligned: list[dict] = []
        for c in canon_rows:
            oid = c["object_id"]
            src = smap.get(oid, {})
            cp = json.loads(c["properties"] or "{}")
            row = {k: src.get(k, "") for k in cols}
            # 共享属性以 canonical 为准
            for k, v in cp.items():
                if k in row and str(row[k]) != str(v):
                    if str(row[k]).strip():
                        conflicts[k] += 1
                row[k] = str(v)
            row["canonical_id"] = oid
            row["canonical_name"] = c.get("name", "")
            for g in GOV_COLS:
                if g != "canonical_name":
                    row[g] = c.get(g, "")
            aligned.append(row)

        report["aligned_rows"] += len(aligned)
        report["conflict_rows"] += sum(conflicts.values())
        report["conflict_columns"].update(conflicts)
        extra = len(srows) - len(smap) if mode != "derived" else len(srows)
        if extra:
            report["unmatched_structured"][tname] = extra
        write_csv(ALIGNED / f"{tname}.csv", out_cols, aligned)
        report["tables_detail"][tname] = {
            "object_type": otype, "rows": len(aligned),
            "structured_rows": len(srows), "mode": mode,
            "id_expr": expr, "id_sep": sep,
            "added_columns": [c for c in out_cols if c not in cols],
            "conflicts": sum(conflicts.values()),
        }

    # ---------------- 边：canonical 为权威，补齐缺口 ----------------
    ecols, erows = read_csv(STRUCT / "_edges.csv")
    eset = {(r["relation_type"], r["from_type"], r["from_id"], r["to_type"], r["to_id"])
            for r in erows}
    aligned_edges = []
    canon_only = 0
    for e in canon_edges:
        key = (e["relation_type"], e["from_type"], e["from_id"], e["to_type"], e["to_id"])
        if key not in eset:
            canon_only += 1
        aligned_edges.append({c: e.get(c, "") for c in REL_COLS})
    write_csv(ALIGNED / "_edges.csv", REL_COLS, aligned_edges)
    report["edges"] = {"structured": len(erows), "canonical": len(canon_edges),
                       "canonical_only": canon_only,
                       "structured_only": len(eset - {
                           (e["relation_type"], e["from_type"], e["from_id"],
                            e["to_type"], e["to_id"]) for e in canon_edges})}

    # 属性 schema：构建器据此还原 properties（避免把 message 这类非 canonical 列带进去）
    SCHEMA.write_text(yaml.safe_dump(
        {"version": "0.1.0", "objects": {
            t: {"property_keys": keys} for t, keys in sorted(prop_keys.items())}},
        allow_unicode=True, sort_keys=False, width=120), encoding="utf-8")

    report["conflict_columns"] = dict(report["conflict_columns"])
    BUILD.mkdir(parents=True, exist_ok=True)
    REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"回填表：{report['tables']}，对象：{report['objects']}，行：{report['aligned_rows']}")
    print(f"按主键：{len(report['by_key'])}，按位置：{report['by_position']}，"
          f"canonical 派生：{report['derived']}")
    print(f"字段冲突：{report['conflict_rows']} 行，列：{report['conflict_columns']}")
    print(f"边：结构化 {report['edges']['structured']} / canonical "
          f"{report['edges']['canonical']}，补齐 {report['edges']['canonical_only']}")
    print(f"report -> {REPORT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
