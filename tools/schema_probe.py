# -*- coding: utf-8 -*-
"""阶段 1：从 CSV 里长出字段级 schema。

字典只给了表级的 rows/file/sha256，没给「哪列是键、哪列是属性、哪列连到谁」。
这一步把这些从数据里推出来：

  列类型（int/float/date/month/datetime/bool/enum/text）
  唯一度、空值率、样例值
  候选主键（单列 → 复合键）
  外键候选（拿值去别的表里找包含关系）

输出：
  data/v5/schema/schema.json    机器读
  data/v5/schema/schema_report.md  人看
"""
import csv
import json
import os
import re
import sys
from collections import Counter
from pathlib import Path

import yaml

from common import ROOT, data_dir

DATA = data_dir()
OUT = ROOT / "data" / "v5" / "schema"

CODE_RE = re.compile(r"^[A-Z]{2,4}-\d{3,}$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
MONTH_RE = re.compile(r"^\d{4}-\d{2}$")
Q_RE = re.compile(r"^\d{4}Q[1-4]$")
INT_RE = re.compile(r"^-?\d+$")
FLOAT_RE = re.compile(r"^-?\d+\.\d+$")


def load_tables():
    d = yaml.safe_load(open(DATA / "数据字典.yaml", encoding="utf-8-sig"))
    return d


def read_table(path: Path):
    with open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def infer_type(values):
    """按样本判类型，返回 (type, 说明)。"""
    vs = [v for v in values if v and v.strip()]
    if not vs:
        return "empty", {}
    n = len(vs)
    hits = Counter()
    for v in vs:
        v = v.strip()
        if DATE_RE.match(v):
            hits["date"] += 1
        elif MONTH_RE.match(v):
            hits["month"] += 1
        elif Q_RE.match(v):
            hits["quarter"] += 1
        elif CODE_RE.match(v):
            hits["code"] += 1
        elif INT_RE.match(v):
            hits["int"] += 1
        elif FLOAT_RE.match(v):
            hits["float"] += 1
        elif v in ("是", "否", "true", "false", "True", "False"):
            hits["bool"] += 1
    if hits:
        t, c = hits.most_common(1)[0]
        if c / n >= 0.9:
            return t, {"ratio": round(c / n, 3)}
    distinct = len(set(vs))
    if distinct <= 30 and distinct < n * 0.5:
        return "enum", {"distinct": distinct}
    return "text", {}


# 像「键」的列名 / 像「度量」的列名。复合键只在键列里挑，
# 不然高基数的金额列会把组合唯一性抢走（第一版就踩了这个）。
KEY_NAME_RE = re.compile(
    r"(^id$|_id$|^date$|^month$|^quarter$|^name$|_name$|^display$|^code$|^level$|^version$|^type$|^stage$|^status$)"
)
MEASURE_RE = re.compile(
    r"(amount|cost|price|salary|score|rate|hours|tokens|count|revenue|profit|budget|qty|num|total|avg|sum|p50|p95|commission|tax|fee|days|kw)"
)


def key_columns(cols):
    """按「像键的程度」排序：id/name/date 优先，度量列排最后。

    注意：`commission_id` 这种带 _id 的列，虽然含 measure 词（commission）也得算键。
    第一版就是这里判错，把销售佣金的主键认成了 display。
    """
    keys, others, measures = [], [], []
    for c in cols:
        low = c.lower()
        if re.search(r"(^id$|_id$|^name$|_name$)", low):
            keys.append(c)
        elif MEASURE_RE.search(low):
            measures.append(c)
        elif KEY_NAME_RE.search(low):
            keys.append(c)
        else:
            others.append(c)
    return keys, others, measures


def find_pk(rows, cols):
    """先找单列唯一，再在键列里找两列、三列组合。"""
    n = len(rows)
    if n == 0:
        return [], 0.0
    keys, others, measures = key_columns(cols)

    # 一张表连一个「像键」的列都没有（比如业务线映射只有 product_line），
    # 那就退回用非度量列
    if not keys:
        keys, others = others, []

    # ① 单列唯一：只在「像键」的列里认（金额列碰巧唯一不算主键）
    for c in keys:
        vals = [r.get(c, "") for r in rows]
        if len(set(vals)) == n and all(v.strip() for v in vals):
            return [c], 1.0

    pool = keys + others          # 度量列不进组合
    pool = sorted(keys, key=lambda c: -len({r.get(c, "") for r in rows})) + \
           sorted(others, key=lambda c: -len({r.get(c, "") for r in rows}))
    for i in range(len(pool)):
        for j in range(i + 1, len(pool)):
            a, b = pool[i], pool[j]
            if len({(r.get(a, ""), r.get(b, "")) for r in rows}) == n:
                return [a, b], 1.0
    for i in range(len(pool)):
        for j in range(i + 1, len(pool)):
            for k in range(j + 1, len(pool)):
                a, b, c = pool[i], pool[j], pool[k]
                if len({(r.get(a, ""), r.get(b, ""), r.get(c, "")) for r in rows}) == n:
                    return [a, b, c], 1.0
    return [], 0.0


def main():
    dic = load_tables()
    tables = dic["tables"]
    OUT.mkdir(parents=True, exist_ok=True)

    schema = {}
    # 先建「值集合」索引，用来找外键
    value_index = {}   # table -> col -> set(values)
    for name, t in tables.items():
        fp = DATA / t["file"]
        if not fp.exists():
            continue
        rows = read_table(fp)
        if not rows:
            continue
        cols = list(rows[0].keys())
        value_index[name] = {c: {r.get(c, "").strip() for r in rows if (r.get(c) or "").strip()} for c in cols}
        schema[name] = {"file": t["file"], "rows": len(rows), "columns": {}}

        for c in cols:
            vals = [r.get(c, "") for r in rows]
            nonempty = [v for v in vals if v.strip()]
            typ, extra = infer_type(vals)
            entry = {
                "type": typ,
                "null_rate": round(1 - len(nonempty) / len(vals), 3),
                "distinct": len(set(nonempty)),
                "samples": nonempty[:3],
            }
            entry.update(extra)
            schema[name]["columns"][c] = entry

        pk, _ = find_pk(rows, cols)
        schema[name]["pk"] = pk
        schema[name]["pk_source"] = "inferred"

    # 人工修正：自动推出来不对的，写 tools/schema_overrides.json（表名 → 主键列数组）
    ov_path = Path(__file__).resolve().parent / "schema_overrides.json"
    if ov_path.exists():
        ov = json.load(open(ov_path, encoding="utf-8"))
        for tname, pk in ov.items():
            if tname in schema:
                schema[tname]["pk"] = pk
                schema[tname]["pk_source"] = "override"

    # 外键候选：某列的值有 ≥95% 落在另一表的某列里
    # 只拿「像 id / 像名字」的列去连，日期、状态、金额不参与，不然满屏噪声
    print("找外键候选…")
    FK_COL_RE = re.compile(r"(^id$|_id$|^name$|_name$|^display$|^code$)")
    for tname, cols in value_index.items():
        for cname, vals in cols.items():
            if not vals or len(vals) < 3 or not FK_COL_RE.search(cname.lower()):
                continue
            # 自己这张表里就唯一的列（主键、全表唯一的名字）不是外键，是身份
            if len(vals) == schema[tname]["rows"]:
                continue
            best = None
            for t2, cols2 in value_index.items():
                for c2, vals2 in cols2.items():
                    if not vals2 or not FK_COL_RE.search(c2.lower()):
                        continue
                    if c2 == cname and not cname.lower().endswith("_id"):
                        continue         # 同名的 name/display 列互连是噪声；同名的 _id 列才是正经外键
                    inter = len(vals & vals2)
                    ratio = inter / len(vals)
                    if ratio >= 0.95 and len(vals) >= 3:
                        # 同分时优先连到「对端那一列在这张表里唯一」的，
                        # 不然会连反（customer.name → customer_service_rel.customer_name）
                        is_unique = 1 if len(vals2) == schema[t2]["rows"] else 0
                        # 列名和表名对得上（order_id → order）优先，不然 invoice.order_id 会连到 sales_commission.order_id
                        prefix_match = 1 if t2 == cname.lower().replace("_id", "") else 0
                        cand = (round(ratio, 3), is_unique, prefix_match, -len(vals2), t2, c2, len(vals))
                        if best is None or cand > best:
                            best = cand
            if best:
                schema[tname]["columns"][cname]["fk_candidate"] = {
                    "to": f"{best[4]}.{best[5]}", "coverage": best[0], "n": best[6]
                }

    # 把字典里声明的 lineage 也挂上去：数据推断 + 字典声明，两份放一起看
    declared = 0
    for ln in dic.get("lineage", []):
        head = ln.split("->")[0].strip()
        tail = ln.split("->")[1].strip() if "->" in ln else ""
        if "." not in head or "." not in tail.split("（")[0]:
            continue                     # 附件、聚合口径这类不是列对列，留给人看
        t, c = head.split(".", 1)
        c = c.split("(")[0].strip()
        tgt = tail.split("（")[0].split("；")[0].strip()
        if t in schema and c in schema[t]["columns"]:
            schema[t]["columns"][c]["fk_declared"] = tgt
            declared += 1

    json.dump(schema, open(OUT / "schema.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1)

    # 人看的报告
    lines = ["# V5 字段级 schema 草案（自动生成）", ""]
    lines.append(f"表 {len(schema)} 张。主键是从数据里推的：先试单列唯一，不行再试两列、三列。")
    lines.append("")
    lines.append("| 表 | 行 | 主键 | 列数 | 外键候选 |")
    lines.append("|---|---|---|---|---|")
    no_pk = []
    for name, s in schema.items():
        if not s["pk"]:
            no_pk.append(name)
        fks = [f"{c}→{v['fk_candidate']['to']}" for c, v in s["columns"].items() if "fk_candidate" in v]
        lines.append(f"| {name} | {s['rows']} | {', '.join(s['pk']) or '**推不出**'} | {len(s['columns'])} | {len(fks)} |")
    lines.append("")
    if no_pk:
        lines.append(f"**推不出主键的表 {len(no_pk)} 张**：{', '.join(no_pk)}")
    lines.append("")
    lines.append("## 外键候选（按表）")
    for name, s in schema.items():
        fks = [(c, v["fk_candidate"]) for c, v in s["columns"].items() if "fk_candidate" in v]
        if fks:
            lines.append(f"### {name}")
            for c, f in fks:
                lines.append(f"- `{c}` → `{f['to']}`（覆盖 {f['coverage']*100:.0f}%，{f['n']} 个值）")
    open(OUT / "schema_report.md", "w", encoding="utf-8").write("\n".join(lines))

    print(f"写出 {OUT/'schema.json'}")
    print(f"写出 {OUT/'schema_report.md'}")
    print(f"表 {len(schema)}，推不出主键 {len(no_pk)} 张")
    tot_fk = sum(1 for s in schema.values() for c in s["columns"].values() if "fk_candidate" in c)
    print(f"外键候选 {tot_fk} 条（字典里声明了 {len(dic['lineage'])} 条）")


if __name__ == "__main__":
    sys.exit(main())
