# -*- coding: utf-8 -*-
"""gen_review_sheet.py — 生成《本体评审清单》，把 67 类对象压缩成可逐行确认的表格。

产物：docs/本体评审清单.md
用法：..\\ai企业\\.venv\\Scripts\\python.exe tools\\gen_review_sheet.py
"""
from __future__ import annotations

import re
import sqlite3
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "本体评审清单.md"
DB = ROOT / "data" / "db" / "ai_company_v2.db"
ID_LIKE = re.compile(r"^[A-Z]{2,}-\d+$")


def main() -> int:
    onto = yaml.safe_load((ROOT / "dsh" / "ontology" / "ontology.yaml")
                          .read_text(encoding="utf-8"))
    mp = yaml.safe_load((ROOT / "dsh" / "ontology" / "mapping.yaml")
                        .read_text(encoding="utf-8"))
    objects = onto.get("objects") or {}
    relations = onto.get("relations") or {}
    mapping = mp.get("tables") or {}

    con = sqlite3.connect(DB)
    counts = {r[0]: r[1] for r in con.execute(
        "SELECT object_type, COUNT(*) FROM object_instance GROUP BY 1")}

    lines = [
        "# 本体评审清单（自动生成）",
        "",
        f"版本：{onto.get('version')}　状态：{onto.get('status')}　"
        f"对象 {len(objects)} / 关系 {len(relations)} / 映射 {len(mapping)}",
        "",
        "评审方式：逐行确认「主键、展示列、属性类型、单位、外键、权限」；"
        "有问题的行在备注里写改法，改完以 YAML 为准，不再跑生成器。",
        "",
        "## 1. 对象清单",
        "",
        "| 类型 | 中文 | 域 | 主键 | 展示列 | 属性 | 外键 | 枚举 | 行数 | 权限 | 备注 |",
        "|---|---|---|---|---|---:|---:|---:|---:|---|---|",
    ]

    risky_display, risky_composite, risky_enum, risky_perm, fk_rows = [], [], [], [], []
    for t, spec in objects.items():
        attrs = spec.get("attributes") or {}
        fks = {k: v["references"]["type"] for k, v in attrs.items()
               if (v.get("references") or {}).get("type")}
        enums = [k for k, v in attrs.items() if v.get("type") == "enum"]
        key_cols = spec.get("key_columns") or [spec.get("key")]
        rule = spec.get("display") or {}
        if rule.get("src") == "prop":
            disp = f"prop:{rule.get('field')}"
        elif rule.get("src") == "template":
            disp = f"template:{rule.get('fmt')}"
        else:
            disp = f"col:{spec.get('display_column')}"
        perm = spec.get("observed_permissions") or {}
        perm_s = "、".join(f"{p}:{c}" for p, c in
                           sorted(perm.items(), key=lambda kv: -kv[1])) or "internal"
        note = []
        if rule.get("src", "column") == "column" and spec.get("display_column") == spec.get("key"):
            note.append("展示列=主键")
            risky_display.append(t)
        if len(key_cols) > 1:
            note.append("复合主键")
            risky_composite.append(t)
        if not fks and enums:
            for e in enums:
                vals = (attrs[e].get("values") or [])[:3]
                if vals and all(ID_LIKE.match(str(x)) for x in vals):
                    note.append(f"{e}像外键")
                    risky_enum.append(f"{t}.{e}")
        if perm and "internal" not in perm:
            risky_perm.append(t)
        lines.append(
            f"| `{t}` | {spec.get('label')} | {spec.get('domain')} | "
            f"`{spec.get('key')}` | `{disp}` | {len(attrs)} | {len(fks)} | "
            f"{len(enums)} | {counts.get(t, 0)} | {perm_s} | {'；'.join(note)} |")
        for col, target in fks.items():
            fk_rows.append((t, col, target))

    lines += [
        "",
        "## 2. 外键清单（确认 target 是否正确）",
        "",
        "| 表 | 列 | 指向类型 |",
        "|---|---|---|",
    ]
    for t, col, target in fk_rows:
        lines.append(f"| `{t}` | `{col}` | `{target}` |")

    lines += [
        "",
        "## 3. 关系清单（确认方向、基数、端点）",
        "",
        "| 关系 | 中文 | 端点 | 基数 | 边数 |",
        "|---|---|---|---:|---:|",
    ]
    for rname, rel in relations.items():
        for p in rel.get("pairs") or []:
            lines.append(
                f"| `{rname}` | {rel.get('label')} | {p.get('from')} → {p.get('to')} | "
                f"{p.get('cardinality')} | {p.get('count')} |")

    lines += [
        "",
        "## 4. 需要重点确认的项",
        "",
        f"- 展示列=主键（{len(risky_display)}）：{', '.join(risky_display)}",
        f"- 复合主键（{len(risky_composite)}）：{', '.join(risky_composite) or '无'}",
        f"- 疑似漏识别的外键（{len(risky_enum)}）：{', '.join(risky_enum) or '无'}",
        f"- 权限含非 internal（{len(risky_perm)}）：{', '.join(risky_perm) or '无'}",
        "",
        "## 5. 评审问题（逐条回答即可）",
        "",
        "1. 展示列=主键的类型，是否应改用 `name/title/version` 之外的字段？",
        "2. 金额类属性统一用「元」，是否有万元/亿元口径需要显式标注？",
        "3. 枚举值是否完整？是否有历史值需要保留？",
        "4. 外键指向是否正确？是否有同名前缀导致错配？",
        "5. 复合主键是否需要拆成独立业务键？",
        "6. 权限为 sensitive 的类型（如薪资、标注任务）是否符合预期？",
        "7. 关系基数与业务语义是否一致？是否有 1:n 被写成 n:1？",
        "8. 17 个指标的口径与别名是否覆盖老板/销售/研发/行政四个视角？",
        "9. 流程/规则最小集（合同履约、工单状态机、SLA）是否本期纳入？",
        "10. 哪些类型可以暂不开放给问答（先保证高频类型）？",
    ]
    OUT.write_text("\n".join(lines), encoding="utf-8")
    print(f"review sheet -> {OUT}")
    print(f"objects={len(objects)} fk={len(fk_rows)} relations={len(relations)}")
    print(f"display=key {len(risky_display)}; composite {len(risky_composite)}; "
          f"suspect_enum_fk {len(risky_enum)}; non_internal {len(risky_perm)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
