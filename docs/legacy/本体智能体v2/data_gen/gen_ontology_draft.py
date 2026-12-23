# -*- coding: utf-8 -*-
"""gen_ontology_draft.py — 从 raw 结构化表 + DB + 现有配置生成本体草案。

定位：P1 的一次性起草工具。产出 `dsh/ontology/ontology.yaml` 与 `mapping.yaml`
后，以 YAML 为唯一口径，人工评审后不再自动覆盖。

用法：
    ..\\ai企业\\.venv\\Scripts\\python.exe data_gen\\gen_ontology_draft.py
"""
from __future__ import annotations

import csv
import json
import re
import sqlite3
import sys
from collections import Counter, defaultdict
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from dsh.kg_config import DISPLAY_RULES, ROLE_PERM_MAP, TYPE_DOMAIN  # noqa: E402

DB = ROOT / "data" / "db" / "ai_company_v2.db"
STRUCT = ROOT / "data" / "raw" / "structured"
CFG = ROOT / "dsh" / "config"
OUT = ROOT / "dsh" / "ontology"

ID_PAT = re.compile(r"^([A-Za-z]+)-\d+")
FULL_ID_PAT = re.compile(r"^([A-Za-z]+)-\d+$")
DATE_PAT = re.compile(r"^\d{4}-\d{2}-\d{2}$")
DATETIME_PAT = re.compile(r"^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}")


def load_json(name: str) -> dict:
    return json.loads((CFG / name).read_text(encoding="utf-8"))


def read_csv(path: Path, limit: int = 300) -> tuple[list[str], list[list[str]]]:
    with open(path, encoding="utf-8-sig", newline="") as f:
        reader = csv.reader(f)
        headers = next(reader)
        rows = [r for _, r in zip(range(limit), reader)]
    return headers, rows


def guess_unit(col: str) -> str | None:
    c = col.lower()
    if any(k in c for k in ("amount", "cost", "price", "revenue", "salary", "budget", "paid")):
        return "元"
    if c.endswith("_pct") or "rate" in c or "ratio" in c:
        return "%"
    if c.endswith("_k"):
        return "K"
    if "token" in c:
        return "token"
    if c.endswith("_days"):
        return "天"
    if c.endswith("_hours"):
        return "小时"
    if c in ("quantity", "count") or c.endswith("_count"):
        return "件"
    if "gpu" in c and "count" in c:
        return "卡"
    return None


def infer_type(values: list[str], col: str) -> dict:
    vals = [v for v in values if v != ""]
    nullable = len(vals) < len(values)
    if not vals:
        return {"type": "string", "nullable": True}

    def _num(v: str) -> bool:
        try:
            float(v.replace(",", ""))
            return True
        except ValueError:
            return False

    if sum(_num(v) for v in vals) / len(vals) >= 0.9:
        ints = all(float(v.replace(",", "")).is_integer() for v in vals)
        out = {"type": "integer" if ints else "decimal", "nullable": nullable}
        unit = guess_unit(col)
        if unit:
            out["unit"] = unit
        return out

    if sum(bool(DATE_PAT.match(v)) for v in vals) / len(vals) >= 0.9:
        return {"type": "date", "nullable": nullable}
    if sum(bool(DATETIME_PAT.match(v)) for v in vals) / len(vals) >= 0.9:
        return {"type": "datetime", "nullable": nullable}

    distinct = sorted(set(vals))
    if len(distinct) <= 10 and max(len(x) for x in distinct) <= 24:
        return {"type": "enum", "values": distinct, "nullable": nullable}
    return {"type": "string", "nullable": nullable}


def main() -> int:
    display = load_json("display_name.json")
    labels = display.get("labels") or {}
    rel_labels = (load_json("relation_labels.json").get("relations") or {})
    metrics_cfg = load_json("metrics.json").get("metrics") or {}

    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    types = [r[0] for r in con.execute(
        "SELECT DISTINCT object_type FROM object_instance ORDER BY 1")]
    counts = {r[0]: r[1] for r in con.execute(
        "SELECT object_type, COUNT(*) FROM object_instance GROUP BY 1")}
    business_key = {r["code"]: r["business_key"] for r in con.execute(
        "SELECT code, business_key FROM object_type")}

    perm_obs: dict[str, set] = defaultdict(set)
    for r in con.execute(
            "SELECT object_type, permission_level, COUNT(*) c FROM object_instance "
            "GROUP BY 1,2"):
        perm_obs[r[0]].add((r[1], r[2]))

    # ID 前缀 → 候选类型（同一前缀可能被多个类型使用，如 DEP 同时是部门与部署）
    ids_by_type: dict[str, set] = defaultdict(set)
    prefix_types: dict[str, set] = defaultdict(set)
    for t, oid in con.execute("SELECT object_type, object_id FROM object_instance"):
        ids_by_type[t].add(oid)
        m = FULL_ID_PAT.match(oid or "")
        if m:
            prefix_types[m.group(1)].add(t)

    objects: dict = {}
    tables: dict = {}
    display_rules = DISPLAY_RULES.get("rules") or {}
    default_rule = DISPLAY_RULES.get("default") or {"src": "column"}
    for t in types:
        path = STRUCT / f"{t}.csv"
        headers, rows = read_csv(path)
        # 主键列：优先 business_key；复合主键按 object_id 的 "::" 识别
        key_cols = [business_key.get(t) or headers[0]]
        sample_ids = [r[0] for r in con.execute(
            "SELECT object_id FROM object_instance WHERE object_type=? LIMIT 5", (t,))]
        if any("::" in (x or "") for x in sample_ids) and len(headers) >= 2:
            key_cols = headers[:2]
        name_col = next((h for h in headers if h in ("name", "title")), key_cols[0])
        rule = display_rules.get(t) or default_rule
        if rule.get("src") == "prop" and rule.get("field") in headers:
            display_col = rule["field"]
        elif rule.get("src") == "template":
            display_col = None
        else:
            display_col = name_col

        attrs: dict = {}
        columns: dict = {}
        for i, h in enumerate(headers):
            if h in key_cols:
                columns[h] = {"role": "key"}
                continue
            if h == display_col:
                columns[h] = {"role": "display"}
                continue
            vals = [r[i] if i < len(r) else "" for r in rows]
            spec = infer_type(vals, h)
            # 外键识别：不只看后缀，只要样本里多数值符合 "PREFIX-数字" 且前缀能映射到类型
            pc: Counter = Counter()
            non_empty = [v for v in vals if v]
            for v in non_empty:
                m = ID_PAT.match(v)
                if m:
                    pc[m.group(1)] += 1
            if pc and non_empty and sum(pc.values()) / len(non_empty) >= 0.5:
                prefix = pc.most_common(1)[0][0]
                best_t, best_hit = None, 0
                for cand in prefix_types.get(prefix, set()):
                    hit = sum(1 for v in non_empty if v in ids_by_type[cand])
                    if hit > best_hit:
                        best_t, best_hit = cand, hit
                if (best_t and best_t != t
                        and best_hit / len(non_empty) >= 0.5):
                    spec = {"type": "reference",
                            "nullable": spec.get("nullable", False),
                            "references": {"type": best_t}}
                    columns[h] = {"role": "foreign_key", "target_type": best_t,
                                  "target_key": business_key.get(best_t)}
                    attrs[h] = spec
                    continue
            attrs[h] = spec
            columns[h] = {"role": "attribute"}

        domain = TYPE_DOMAIN.get(t, "knowledge")
        objects[t] = {
            "label": labels.get(t, t),
            "domain": domain,
            "key": key_cols[0],
            "key_columns": key_cols,
            "display_column": display_col or key_cols[0],
            "display": rule,
            "count": counts.get(t, 0),
            "source": f"raw/structured/{t}.csv",
            "attributes": attrs,
        }
        if len(perm_obs[t]) > 1 or (perm_obs[t] and "internal" not in {p for p, _ in perm_obs[t]}):
            objects[t]["observed_permissions"] = {
                p: c for p, c in sorted(perm_obs[t], key=lambda x: -x[1])}
        tables[t] = {
            "file": f"raw/structured/{t}.csv",
            "object_type": t,
            "key_columns": key_cols,
            "columns": columns,
        }

    tables["_edges"] = {
        "file": "raw/structured/_edges.csv",
        "kind": "relation_source",
        "columns": {
            "from_type": {"role": "subject_type"},
            "from_id": {"role": "subject_id"},
            "to_type": {"role": "object_type"},
            "to_id": {"role": "object_id"},
            "relation_type": {"role": "predicate"},
            "source_system": {"role": "meta"},
            "confidence": {"role": "meta"},
            "effective_from": {"role": "meta"},
            "effective_to": {"role": "meta"},
        },
    }

    # 关系：按 relation_type 聚合，pairs 列允许端点组合
    rel_rows = con.execute(
        "SELECT relation_type, from_type, to_type, COUNT(*) c, "
        "COUNT(DISTINCT from_id) df, COUNT(DISTINCT to_id) dt "
        "FROM relation_instance GROUP BY 1,2,3 ORDER BY 1").fetchall()
    relations: dict = {}
    for r in rel_rows:
        c, df, dt = r["c"], r["df"], r["dt"]
        card = "1:1" if c == df == dt else ("n:1" if c == df else ("1:n" if c == dt else "n:n"))
        rel = relations.setdefault(r["relation_type"], {
            "label": rel_labels.get(r["relation_type"], r["relation_type"]),
            "pairs": [],
        })
        rel["pairs"].append({
            "from": r["from_type"], "to": r["to_type"],
            "cardinality": card, "count": c,
        })

    metrics = {}
    for k, v in metrics_cfg.items():
        if v.get("object_type") in types:
            metrics[k] = {
                "object_type": v["object_type"],
                "field": v.get("field"),
                "agg": v.get("agg", "SUM"),
                "unit": v.get("unit"),
                "aliases": v.get("aliases", []),
                **({"strict_note": v["strict_note"]} if v.get("strict_note") else {}),
                **({"sensitive": True} if v.get("sensitive") else {}),
            }

    levels = sorted({x for v in ROLE_PERM_MAP.values() for x in v})
    ontology = {
        "version": "0.1.0-draft",
        "updated_at": "2026-12-11",
        "status": "draft",
        "stats": {
            "objects": sum(counts.values()),
            "relations": sum(r["c"] for r in rel_rows),
            "object_types": len(objects),
            "relation_types": len(relations),
        },
        "build_source": {
            "objects": "raw/canonical/object_instance.csv",
            "relations": "raw/canonical/relation_instance.csv",
            "note": "P2 起以 canonical 为构建源；structured/ 下的业务表保留作人类阅读",
        },
        "objects": objects,
        "relations": relations,
        "metrics": metrics,
        "permissions": {
            "levels": levels,
            "role_map": {r: list(v) for r, v in ROLE_PERM_MAP.items()},
        },
    }
    mapping = {
        "version": "0.1.0-draft",
        "updated_at": "2026-12-11",
        "status": "draft",
        "tables": tables,
    }

    OUT.mkdir(parents=True, exist_ok=True)
    header = ("# 自动生成草案：请评审后手改，以本文件为唯一口径。\n"
              "# 生成：data_gen/gen_ontology_draft.py\n")
    (OUT / "ontology.yaml").write_text(
        header + yaml.safe_dump(ontology, allow_unicode=True, sort_keys=False,
                                default_flow_style=False, width=1000),
        encoding="utf-8")
    (OUT / "mapping.yaml").write_text(
        header + yaml.safe_dump(mapping, allow_unicode=True, sort_keys=False,
                                default_flow_style=False, width=1000),
        encoding="utf-8")
    print(f"objects={len(objects)} relations={len(relations)} metrics={len(metrics)} "
          f"tables={len(tables)}")
    print(f"-> {OUT / 'ontology.yaml'}")
    print(f"-> {OUT / 'mapping.yaml'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
