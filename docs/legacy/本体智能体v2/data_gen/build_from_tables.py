# -*- coding: utf-8 -*-
"""build_from_tables.py — P2.5 验收：业务表（回填后）→ canonical 逐字段校验。

输入：
  data/raw/tables_aligned/*.csv   （backfill_tables.py 的产物）
  data/raw/tables_aligned/_edges.csv
  data/raw/tables_aligned/_schema.yaml
输出：
  data/build/canonical_from_tables/object_instance.csv
  data/build/canonical_from_tables/relation_instance.csv
  data/build/p25_verify.json

判定：对象/边逐条与 data/raw/canonical 对比，任何字段不一致即失败。
"""
from __future__ import annotations

import csv
import json
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / "raw"
ALIGNED = RAW / "tables_aligned"
CANON = RAW / "canonical"
OUT = ROOT / "data" / "build" / "canonical_from_tables"
REPORT = ROOT / "data" / "build" / "p25_verify.json"

MAPPING = yaml.safe_load(
    (ROOT / "dsh" / "ontology" / "mapping.yaml").read_text(encoding="utf-8"))
TABLES = MAPPING["tables"]
SCHEMA = yaml.safe_load((ALIGNED / "_schema.yaml").read_text(encoding="utf-8"))
PROP_KEYS = {t: v.get("property_keys") or []
             for t, v in (SCHEMA.get("objects") or {}).items()}

OBJ_COLS = ["object_type", "object_id", "name", "properties", "permission_scope",
            "permission_level", "source_system", "effective_from", "effective_to",
            "confidence"]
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


def build_objects() -> list[dict]:
    out: list[dict] = []
    for tname, spec in TABLES.items():
        if tname == "_edges" or spec.get("kind") == "relation_source":
            continue
        otype = spec.get("object_type") or tname
        _, rows = read_csv(ALIGNED / f"{tname}.csv")
        keys = PROP_KEYS.get(otype) or []
        for r in rows:
            # canonical 里有些属性就是空串，必须保留；只排除未出现在回填列里的键
            props = {k: r.get(k, "") for k in keys if k in r}
            out.append({
                "object_type": otype,
                "object_id": r.get("canonical_id") or r.get("object_id") or "",
                "name": r.get("canonical_name", ""),
                "properties": json.dumps(props, ensure_ascii=False),
                "permission_scope": r.get("permission_scope", ""),
                "permission_level": r.get("permission_level", ""),
                "source_system": r.get("source_system", ""),
                "effective_from": r.get("effective_from", ""),
                "effective_to": r.get("effective_to", ""),
                "confidence": r.get("confidence", ""),
            })
    return out


def _props(text: str) -> dict:
    try:
        return json.loads(text or "{}")
    except Exception:
        return {}


def verify(objects: list[dict], edges: list[dict]) -> dict:
    _, cobj = read_csv(CANON / "object_instance.csv")
    _, cedge = read_csv(CANON / "relation_instance.csv")
    cmap = {(r["object_type"], r["object_id"]): r for r in cobj}
    omap = {(r["object_type"], r["object_id"]): r for r in objects}
    bad = []
    for key in sorted(set(cmap) | set(omap)):
        c, o = cmap.get(key), omap.get(key)
        if not c or not o:
            bad.append({"key": list(key), "why": "缺失"})
            continue
        if c["name"] != o["name"]:
            bad.append({"key": list(key), "why": f"name {c['name']} != {o['name']}"})
            continue
        for f in ("permission_scope", "permission_level", "source_system",
                  "effective_from", "effective_to"):
            if c[f] != o[f]:
                bad.append({"key": list(key), "why": f"{f} {c[f]} != {o[f]}"})
                break
        else:
            if abs(float(c["confidence"] or 1) - float(o["confidence"] or 1)) > 1e-9:
                bad.append({"key": list(key), "why": "confidence"})
            elif _props(c["properties"]) != _props(o["properties"]):
                bad.append({"key": list(key), "why": "properties"})
        if len(bad) >= 20:
            break

    cek = {(r["relation_type"], r["from_type"], r["from_id"], r["to_type"], r["to_id"]): r
           for r in cedge}
    oek = {(r["relation_type"], r["from_type"], r["from_id"], r["to_type"], r["to_id"]): r
           for r in edges}
    ebad = []
    for key in sorted(set(cek) | set(oek)):
        c, o = cek.get(key), oek.get(key)
        if not c or not o:
            ebad.append({"key": list(key), "why": "缺失"})
        elif (_props(c["properties"]) != _props(o["properties"])
              or any(c[f] != o[f] for f in ("source_system", "effective_from",
                                            "effective_to"))
              or abs(float(c["confidence"] or 1) - float(o["confidence"] or 1)) > 1e-9):
            ebad.append({"key": list(key), "why": "字段不一致"})
        if len(ebad) >= 10:
            break

    return {
        "objects_canon": len(cobj), "objects_built": len(objects),
        "objects_bad": len(bad), "object_samples": bad[:10],
        "edges_canon": len(cedge), "edges_built": len(edges),
        "edges_bad": len(ebad), "edge_samples": ebad[:5],
        "ok": len(cobj) == len(objects) and len(cedge) == len(edges)
              and not bad and not ebad,
    }


def main() -> int:
    objects = build_objects()
    _, erows = read_csv(ALIGNED / "_edges.csv")
    edges = [{c: r.get(c, "") for c in REL_COLS} for r in erows]
    result = verify(objects, edges)

    write_csv(OUT / "object_instance.csv", OBJ_COLS, objects)
    write_csv(OUT / "relation_instance.csv", REL_COLS, edges)
    REPORT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"对象：canonical {result['objects_canon']} / 重建 {result['objects_built']}，"
          f"不一致 {result['objects_bad']}")
    print(f"关系：canonical {result['edges_canon']} / 重建 {result['edges_built']}，"
          f"不一致 {result['edges_bad']}")
    for s in result["object_samples"][:5]:
        print("  object:", s)
    for s in result["edge_samples"][:3]:
        print("  edge:", s)
    print(f"report -> {REPORT}")
    print("P2.5 校验：" + ("PASS" if result["ok"] else "FAIL"))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
