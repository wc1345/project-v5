# -*- coding: utf-8 -*-
"""gen_manifest.py — 生成 data/raw/manifest.yaml 草案（P1）

每个 raw 文件登记：所属域、对象类型、负责人、来源系统、更新频率、权限、停止条件。
草案中的"待确认"字段由业务评审补齐。

用法：..\\ai企业\\.venv\\Scripts\\python.exe tools\\gen_manifest.py
"""
from __future__ import annotations

import yaml
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / "raw"
OUT = RAW / "manifest.yaml"


def main() -> int:
    onto = yaml.safe_load((ROOT / "dsh" / "ontology" / "ontology.yaml")
                          .read_text(encoding="utf-8"))
    objects = onto.get("objects") or {}

    structured = {}
    for t, spec in objects.items():
        perm = spec.get("observed_permissions") or {}
        structured[t] = {
            "file": spec.get("source"),
            "domain": spec.get("domain"),
            "object_types": [t],
            "owner": "待确认",
            "source_system": "legacy_clean_snapshot",
            "update_freq": "待确认",
            "permission_level": max(perm, key=perm.get) if perm else "internal",
            "effective_date": "2026-12-11",
            "stop_condition": "待确认",
        }
    structured["_edges"] = {
        "file": "raw/structured/_edges.csv",
        "domain": "cross",
        "object_types": [],
        "kind": "relation_source",
        "owner": "待确认",
        "source_system": "legacy_clean_snapshot",
        "update_freq": "待确认",
        "permission_level": "internal",
        "effective_date": "2026-12-11",
        "stop_condition": "待确认",
    }

    legacy = []
    for p in sorted((RAW / "legacy_samples").rglob("*")):
        if p.is_file():
            legacy.append({
                "file": str(p.relative_to(RAW)).replace("\\", "/"),
                "role": "样例/展示",
                "note": "旧项目生成的展示文件，不作为事实源",
            })

    docs_manifest = RAW / "docs" / "manifest.yaml"
    docs_count = 0
    if docs_manifest.exists():
        docs_count = len((yaml.safe_load(docs_manifest.read_text(encoding="utf-8"))
                          or {}).get("docs") or [])

    manifest = {
        "version": "0.1.0-draft",
        "updated_at": "2026-12-11",
        "principle": "raw 是唯一可编辑源；clean 与 db 均为构建产物",
        "canonical": {
            "object_type": "raw/canonical/object_type.csv",
            "relation_type": "raw/canonical/relation_type.csv",
            "object_instance": "raw/canonical/object_instance.csv",
            "relation_instance": "raw/canonical/relation_instance.csv",
            "note": "P2 起 canonical 是唯一构建源；structured/ 业务表保留人类阅读",
        },
        "structured": structured,
        "docs": {
            "manifest": "raw/docs/manifest.yaml",
            "count": docs_count,
            "note": "P4 模拟企业文档，frontmatter 标 synthetic",
        },
        "legacy_samples": legacy,
    }
    OUT.write_text(yaml.safe_dump(manifest, allow_unicode=True, sort_keys=False,
                                  default_flow_style=False, width=1000),
                   encoding="utf-8")
    print(f"manifest -> {OUT}")
    print(f"structured={len(structured)} legacy_samples={len(legacy)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
