# -*- coding: utf-8 -*-
"""kg_ontology.py — 本体与映射的加载、校验与版本读取。

口径：`dsh/ontology/ontology.yaml` 是对象/关系/指标/权限的唯一来源；
`mapping.yaml` 是 raw 表头到本体属性的唯一映射。两者不一致时，构建应失败。
"""
from __future__ import annotations

import csv
import os
import sqlite3
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
ONTOLOGY_PATH = ROOT / "dsh" / "ontology" / "ontology.yaml"
MAPPING_PATH = ROOT / "dsh" / "ontology" / "mapping.yaml"
DB_PATH = os.environ.get("KG_DB", str(ROOT / "data" / "db" / "ai_company_v2.db"))


def load_ontology(path: Path | None = None) -> dict[str, Any]:
    p = path or ONTOLOGY_PATH
    return yaml.safe_load(p.read_text(encoding="utf-8")) or {}


def load_mapping(path: Path | None = None) -> dict[str, Any]:
    p = path or MAPPING_PATH
    return yaml.safe_load(p.read_text(encoding="utf-8")) or {}


def ontology_version() -> str:
    return str(load_ontology().get("version") or "unknown")


def _csv_header(path: Path) -> list[str]:
    with open(path, encoding="utf-8-sig", newline="") as f:
        return next(csv.reader(f))


def validate(db_path: str | None = None) -> tuple[list[str], list[str], dict[str, Any]]:
    """返回 (errors, warnings, summary)。errors 非空表示本体不可用。"""
    errors: list[str] = []
    warnings: list[str] = []
    onto = load_ontology()
    mapping = load_mapping()

    objects = onto.get("objects") or {}
    relations = onto.get("relations") or {}
    metrics = onto.get("metrics") or {}
    perms = onto.get("permissions") or {}

    if not onto.get("version"):
        errors.append("ontology.yaml 缺少 version")
    if not objects:
        errors.append("ontology.yaml 没有 objects")
    if not relations:
        errors.append("ontology.yaml 没有 relations")

    con = sqlite3.connect(db_path or DB_PATH)
    try:
        db_types = {r[0] for r in con.execute(
            "SELECT DISTINCT object_type FROM object_instance")}
        db_obj_cnt = con.execute("SELECT COUNT(*) FROM object_instance").fetchone()[0]
        db_rel_cnt = con.execute("SELECT COUNT(*) FROM relation_instance").fetchone()[0]
        db_pairs = {(r[0], r[1], r[2]) for r in con.execute(
            "SELECT DISTINCT relation_type, from_type, to_type FROM relation_instance")}
        db_rel_types = {p[0] for p in db_pairs}

        missing = sorted(db_types - set(objects))
        extra = sorted(set(objects) - db_types)
        if missing:
            errors.append(f"DB 中 {len(missing)} 个类型未进本体：{missing[:8]}")
        if extra:
            warnings.append(f"本体中 {len(extra)} 个类型在 DB 无实例：{extra[:8]}")

        onto_pairs = set()
        for rel_name, rel in relations.items():
            pairs = rel.get("pairs") or []
            if not pairs:
                errors.append(f"关系 {rel_name} 没有 pairs")
            for p in pairs:
                f, t = p.get("from"), p.get("to")
                if f not in objects or t not in objects:
                    errors.append(f"关系 {rel_name} 的端点未定义：{f}->{t}")
                onto_pairs.add((rel_name, f, t))

        if db_pairs - onto_pairs:
            sample = sorted(db_pairs - onto_pairs)[:5]
            errors.append(f"DB 有 {len(db_pairs - onto_pairs)} 组关系未进本体：{sample}")
        if onto_pairs - db_pairs:
            warnings.append(f"本体声明了 {len(onto_pairs - db_pairs)} 组 DB 中暂无实例的关系")

        for key, m in metrics.items():
            if m.get("object_type") not in objects:
                errors.append(f"指标 {key} 指向未定义类型 {m.get('object_type')}")

        levels = perms.get("levels") or []
        if len(levels) < 2:
            errors.append("permissions.levels 不完整")
        for role, allowed in (perms.get("role_map") or {}).items():
            bad = [x for x in allowed if x not in levels]
            if bad:
                errors.append(f"角色 {role} 的权限级别未声明：{bad}")

        # mapping 校验
        for table, spec in (mapping.get("tables") or {}).items():
            if spec.get("kind") == "relation_source":
                continue
            otype = spec.get("object_type")
            if otype not in objects:
                errors.append(f"mapping.{table} 指向未定义类型 {otype}")
                continue
            rel_file = spec.get("file")
            path = ROOT / "data" / rel_file if rel_file else None
            if not path or not path.exists():
                errors.append(f"mapping.{table} 文件不存在：{rel_file}")
                continue
            header = _csv_header(path)
            declared = list((spec.get("columns") or {}).keys())
            absent = [h for h in header if h not in declared]
            if absent:
                errors.append(f"mapping.{table} 漏列：{absent[:6]}")
            for h in declared:
                if h not in header:
                    errors.append(f"mapping.{table} 声明了不存在的列：{h}")
            for key_col in spec.get("key_columns") or []:
                if key_col not in header:
                    errors.append(f"mapping.{table} 主键列不存在：{key_col}")
            if not rel_file.startswith("raw/"):
                errors.append(f"mapping.{table} 的 file 必须位于 raw/：{rel_file}")

        for otype, spec in objects.items():
            source = spec.get("source")
            if source and not (ROOT / "data" / source).exists():
                warnings.append(f"{otype}.source 不存在：{source}")
            attrs = spec.get("attributes") or {}
            for name, a in attrs.items():
                ref = (a.get("references") or {}).get("type")
                if ref and ref not in objects:
                    errors.append(f"{otype}.{name} 外键指向未定义类型 {ref}")

        stats = onto.get("stats") or {}
        if stats.get("objects") and stats["objects"] != db_obj_cnt:
            warnings.append(f"stats.objects={stats['objects']} 与 DB={db_obj_cnt} 不一致")
        if stats.get("relations") and stats["relations"] != db_rel_cnt:
            warnings.append(f"stats.relations={stats['relations']} 与 DB={db_rel_cnt} 不一致")

        summary = {
            "version": onto.get("version"),
            "status": onto.get("status"),
            "object_types": len(objects),
            "relation_types": len(relations),
            "metrics": len(metrics),
            "mapping_tables": len(mapping.get("tables") or {}),
            "db_objects": db_obj_cnt,
            "db_relations": db_rel_cnt,
            "db_types": len(db_types),
            "db_relation_types": len(db_rel_types),
            "errors": len(errors),
            "warnings": len(warnings),
        }
        return errors, warnings, summary
    finally:
        con.close()


def main() -> int:
    errors, warnings, s = validate()
    print(f"本体版本：{s['version']}（{s['status']}）")
    print(f"对象类型：{s['object_types']}  关系类型：{s['relation_types']}  "
          f"指标：{s['metrics']}  映射表：{s['mapping_tables']}")
    print(f"DB：{s['db_objects']} 对象 / {s['db_relations']} 关系 / "
          f"{s['db_types']} 类型 / {s['db_relation_types']} 关系类型")
    for w in warnings:
        print(f"  ⚠️  {w}")
    for e in errors:
        print(f"  ❌  {e}")
    print(f"错误 {len(errors)} / 警告 {len(warnings)}")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
