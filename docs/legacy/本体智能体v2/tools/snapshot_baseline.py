# -*- coding: utf-8 -*-
"""snapshot_baseline.py — P0 基线冻结：记录 DB、raw、本体的可复现指纹。

产物：data/build/baseline.json
用法：..\\ai企业\\.venv\\Scripts\\python.exe tools\\snapshot_baseline.py
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "data" / "db" / "ai_company_v2.db"
STRUCT = ROOT / "data" / "raw" / "structured"
LEGACY = ROOT / "data" / "raw" / "legacy_samples"
OUT = ROOT / "data" / "build" / "baseline.json"


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def main() -> int:
    con = sqlite3.connect(DB)
    objects = con.execute("SELECT COUNT(*) FROM object_instance").fetchone()[0]
    relations = con.execute("SELECT COUNT(*) FROM relation_instance").fetchone()[0]
    types = con.execute("SELECT COUNT(DISTINCT object_type) FROM object_instance").fetchone()[0]
    rel_types = con.execute(
        "SELECT COUNT(DISTINCT relation_type) FROM relation_instance").fetchone()[0]
    con.close()

    files = []
    for p in sorted(STRUCT.glob("*.csv")):
        files.append({
            "path": str(p.relative_to(ROOT)),
            "bytes": p.stat().st_size,
            "rows": max(0, sum(1 for _ in open(p, encoding="utf-8-sig")) - 1),
            "sha256": sha256(p),
        })

    onto_path = ROOT / "dsh" / "ontology" / "ontology.yaml"
    onto = yaml.safe_load(onto_path.read_text(encoding="utf-8")) if onto_path.exists() else {}

    baseline = {
        "captured_at": datetime.now().isoformat(timespec="seconds"),
        "db": {
            "path": str(DB.relative_to(ROOT)),
            "bytes": DB.stat().st_size,
            "sha256": sha256(DB),
            "objects": objects,
            "relations": relations,
            "object_types": types,
            "relation_types": rel_types,
        },
        "raw": {
            "structured_files": len(files),
            "structured_bytes": sum(f["bytes"] for f in files),
            "legacy_samples": len([p for p in LEGACY.rglob("*") if p.is_file()]),
            "files": files,
        },
        "ontology": {
            "path": str(onto_path.relative_to(ROOT)),
            "version": onto.get("version"),
            "status": onto.get("status"),
            "stats": onto.get("stats"),
        },
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(baseline, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"baseline -> {OUT}")
    print(f"objects={objects} relations={relations} types={types} rel_types={rel_types}")
    print(f"structured_files={len(files)} legacy_samples={baseline['raw']['legacy_samples']}")
    print(f"db_sha256={baseline['db']['sha256'][:16]}…")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
