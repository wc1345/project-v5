# -*- coding: utf-8 -*-
"""新来的表没配过映射：先出一份草稿，别让它在管线里消失。

现在的行为分两种，都比较难看：

    文件名对不上任何映射 → --all 直接跳过，数据静默丢掉
    文件名对上但列变了   → 缺列，SystemExit（12-10 已改成记一条 skipped 继续）

这个文件补「第三种」：**给它出一份映射草稿**，人看一眼就能拍板。

做法是两级，规则在前、模型在后（12-08 定的口径：规则优先，模型兜底）：

    ① 列名词典：把现有 12 份映射里出现过的列名 → 它管什么（主键/名字/属性/外键）
       收成一张表。楔石这套数据的表头基本是同一批词，命中率会很高。
    ② 值形状：值长成 CUST-001 这种就是外键；纯人名、部门名再去比花名册和架构图。
    ③ 剩下真认不出的列，标成「要人定」，不猜。

草稿默认只打印、不落盘。加 --save 才写进 mappings/_草稿.json（**不自动生效**）。

    python src_v4/draft_mapping.py --file "E:\\项目\\1\\data\\v4\\raw\\03_项目交付\\工单清单.xlsx"
    python src_v4/draft_mapping.py --file ... --save
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections import Counter

sys.stdout.reconfigure(errors="replace")

ROOT = r"E:\项目\1"
MAP_DIR = os.path.join(ROOT, "src_v4", "mappings")
DRAFT = os.path.join(MAP_DIR, "_草稿.json")

# 编码值的形状：前缀 + 任意段数字字母。CT-2026-001 这种两段式也要认——
# 第一版只写了一段，结果连 V4 自己的合同号都匹配不上（12-10 踩过）。
CODE_RE = re.compile(r"^[A-Z][A-Z0-9]*(-[0-9A-Za-z]+)+$")
DATE_RE = re.compile(r"^\d{4}-\d{2}(-\d{2})?$")
NUM_RE = re.compile(r"^-?\d+(\.\d+)?$")

# 日期列按列名给谓词：只写「发生于」会把「解决日期」和「提交日期」说成一件事
DATE_REL = [
    (r"解决|修复|完成|关闭|处理完", "解决于"),
    (r"到期|结束|失效", "到期于"),
    (r"提交|发起|发现|开始|开设|签署|上线|入职|签约|购", "发生于"),
]


def load_dictionary() -> dict:
    """把现有映射里的列名用法收成词典。

    返回：
      ids    {列名}           → 当主键用过的列名
      names  {列名}           → 当名字用过的列名
      rels   {列名: 谓词}      → 当属性用过的列名，以及它配的谓词
      edges  {列名: (类, 关系)} → 当外键用过的列名
    """
    ids, names, rels, edges = set(), set(), {}, {}
    if not os.path.isdir(MAP_DIR):
        return {"ids": ids, "names": names, "rels": rels, "edges": edges}
    for f in sorted(os.listdir(MAP_DIR)):
        if not f.endswith(".json") or f.startswith("_"):
            continue
        d = json.load(open(os.path.join(MAP_DIR, f), encoding="utf-8"))
        for m in d.get("mappings", []):
            if m.get("id_col"):
                ids.add(m["id_col"])
            ids.update(m.get("id_cols", []) or [])
            if m.get("name_col"):
                names.add(m["name_col"])
            for v in m.get("value_cols", []):
                if isinstance(v, dict):
                    rels[v["col"]] = v.get("rel") or m.get("rel_zh", "")
                else:
                    rels[v] = m.get("rel_zh", "")
            for e in m.get("edges", []):
                edges[e["from_col"]] = (e.get("target_class", ""), e.get("rel_zh", ""))
            if m.get("owner_col"):
                edges[m["owner_col"]] = ("人员", "负责")
    return {"ids": ids, "names": names, "rels": rels, "edges": edges}


def load_known_names() -> tuple[set, set]:
    """花名册里的人和架构图里的部门，用来判一列是不是指向人员/组织。

    读不到就返回空集——空集不会误判，只会让这一列进「要人定」。
    """
    people, depts = set(), set()
    import csv
    import io
    root = os.path.join(ROOT, "data", "v4", "raw")
    for dirpath, _d, files in os.walk(root):
        for n in files:
            p = os.path.join(dirpath, n)
            if "花名册" in n and n.endswith(".xlsx"):
                try:
                    import openpyxl
                    wb = openpyxl.load_workbook(p, read_only=True, data_only=True)
                    it = wb.worksheets[0].iter_rows(values_only=True)
                    hdr = [str(h).strip() if h else "" for h in next(it)]
                    col = hdr.index("姓名") if "姓名" in hdr else None
                    if col is not None:
                        for r in it:
                            if r and r[col]:
                                people.add(str(r[col]).strip())
                except Exception:       # noqa: BLE001 —— 读不到就当没有
                    pass
            elif "组织架构" in n and n.endswith(".mermaid"):
                try:
                    txt = open(p, encoding="utf-8", errors="replace").read()
                    for t in re.findall(r'\["([^"]+)"\]', txt):
                        head = re.split(r"[｜|]", t)[0].strip()
                        if head:
                            depts.add(head)
                except OSError:
                    pass
    return people, depts


def read_any(path: str):
    """读一张表 → (列名, [行])。跟 mappers 那边的读法保持一致。"""
    ext = os.path.splitext(path)[1].lower()
    raw = open(path, "rb").read()
    text = None
    for enc in ("utf-8-sig", "utf-8", "gbk", "gb18030"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if ext == ".xlsx":
        import openpyxl
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        it = wb.worksheets[0].iter_rows(values_only=True)
        hdr = [str(h).strip() if h is not None else "" for h in next(it)]
        rows = [{h: r[i] if i < len(r) else None for i, h in enumerate(hdr)}
                for r in it if any(v not in (None, "") for v in r)]
        return hdr, rows
    if ext == ".csv":
        import csv
        import io
        rows = list(csv.DictReader(io.StringIO(text)))
        return (list(rows[0].keys()) if rows else []), rows
    if ext == ".json":
        d = json.loads(text)
        if isinstance(d, dict):
            for k in ("records", "items", "rows", "data", "stages", "positions"):
                if isinstance(d.get(k), list):
                    d = d[k]
                    break
        return (list(d[0].keys()) if d else []), d
    raise SystemExit(f"不认识的表格类型：{ext}")


def draft(path: str) -> dict:
    hdr, rows = read_any(path)
    if not rows:
        raise SystemExit("表里没有数据行")
    dic = load_dictionary()
    people, depts = load_known_names()
    name = os.path.basename(path)

    def column_values(col):
        return [str(r.get(col)).strip() for r in rows if r.get(col) not in (None, "")]

    stats = {}
    for c in hdr:
        vals = column_values(c)
        stats[c] = {
            "n": len(vals),
            "uniq": len(set(vals)),
            "sample": vals[:3],
            "is_code": all(CODE_RE.match(v) for v in vals) if vals else False,
            "is_date": all(DATE_RE.match(v) for v in vals) if vals else False,
            "is_num": all(NUM_RE.match(v.replace(",", "")) for v in vals) if vals else False,
            "all_people": bool(vals) and all(v in people for v in vals),
            "all_dept": bool(vals) and all(v in depts for v in vals),
        }

    # ① 主键。分开单挑最容易错：5 行工单来自 5 个客户，「客户编号」恰好唯一，
    # 就被选成了主键（12-10 真踩过）。所以先认「这表自己的号」：
    # 列名里带本表核心词（工单清单 → 工单）并且唯一，才是它自己的主键。
    core = re.split(r"[_\-（(]", os.path.splitext(name)[0])[0]
    core = re.sub(r"\d{4}.*$", "", core).replace("清单", "").replace("表", "")
    id_col = next((c for c in hdr
                   if core and core in c and stats[c]["uniq"] == stats[c]["n"]), "")
    if not id_col:
        id_col = next((c for c in hdr if c in dic["ids"] and stats[c]["uniq"] == stats[c]["n"]), "")
    if not id_col:
        id_col = next((c for c in hdr if stats[c]["uniq"] == stats[c]["n"]
                       and stats[c]["is_code"]), "")

    # ② 「X名称」+「X编号」成对出现时，名称列是外键的展示名，不是本行的名字，
    # 标成 ignore（脏写法留证），本行的名字另找。
    ignore, pairs = [], []
    for c in hdr:
        m = re.match(r"^(.+)名称$", str(c))
        if m and f"{m.group(1)}编号" in hdr:
            ignore.append(c)
            pairs.append((m.group(1), c))

    name_col = next((c for c in hdr if c in dic["names"] and c != id_col and c not in ignore), "")
    if not name_col:
        name_col = next((c for c in hdr if c != id_col and c not in ignore
                         and stats[c]["n"] and not stats[c]["is_num"] and not stats[c]["is_code"]), "")

    used = {id_col, name_col, *ignore}
    value_cols, edges, todo = [], [], []

    for c in hdr:
        if c in used or not stats[c]["n"]:
            continue
        s = stats[c]
        # ③ 外键：编码形状、全人名、全部门名，或者词典里当外键用过
        if c in dic["edges"]:
            cls, rel = dic["edges"][c]
            # 词典抄来的关系未必对：客户编号在合同里是「签署方」，在工单里可能是「提交方」。
            # 标出来，人一眼能看到哪几条是抄的。
            edges.append({"rel_zh": rel or "属于", "target_class": cls or "组织",
                          "from_col": c, "as_value": not s["is_code"], "_from_dict": True})
            used.add(c); continue
        if s["is_code"]:
            prefix = stats[c]["sample"][0].split("-")[0] if s["sample"] else ""
            edges.append({"rel_zh": "属于", "target_class": "组织", "from_col": c,
                          "as_value": False, "_prefix": prefix})
            used.add(c); continue
        if s["all_people"]:
            edges.append({"rel_zh": "负责", "target_class": "人员", "from_col": c, "as_value": True})
            used.add(c); continue
        if s["all_dept"]:
            edges.append({"rel_zh": "属于", "target_class": "组织", "from_col": c, "as_value": True})
            used.add(c); continue
        # ④ 属性：词典里给过的谓词优先
        if c in dic["rels"]:
            value_cols.append({"col": c, "rel": dic["rels"][c], "_from_dict": True})
            used.add(c); continue
        rel = guess_rel(c, s)
        if rel:
            value_cols.append({"col": c, "rel": rel})
        else:
            todo.append(c)

    m = {
        "key": os.path.splitext(name)[0],
        "title": os.path.splitext(name)[0],
        "match": os.path.splitext(name)[0],
        "root_class": "",            # 要人定：本体里挑一个（人员/组织/产品/技术/文档/参数值/口径/指标/流程/事故）
        "id_col": id_col,
        "name_col": name_col,
        "rel_zh": "属性为",
        "value_cols": value_cols,
        "edges": edges,
        "ignore_cols": ignore,
        "notes": "草稿：规则生成，没生效。root_class 和 todo 里的列要人拍板。",
        "draft": True,
        "_todo": todo,
        "_source": name,
        "_pairs": [{"prefix": p, "name_col": c} for p, c in pairs],
    }
    return {"mapping": m, "stats": stats, "hdr": hdr, "rows": len(rows)}


def guess_rel(col: str, s: dict) -> str:
    """列名 → 谓词。规则只有几条，认不出就返回空（进 todo，不猜）。"""
    if s["is_date"]:
        for pat, rel in DATE_REL:
            if re.search(pat, col):
                return rel
        return "发生于"
    if s["is_num"]:
        return f"{col}为"
    if re.search(r"状态$|阶段$", col):
        return "状态为"
    if re.search(r"名称$|题目$|标题$", col):
        return "名称为"
    if len(col) <= 6 and s["uniq"] <= max(12, s["n"] // 3):
        return f"{col}为"      # 短列名 + 取值重复度高 → 像枚举属性
    return ""


def main() -> int:
    ap = argparse.ArgumentParser(description="没配映射的表 → 出一份草稿")
    ap.add_argument("--file", required=True)
    ap.add_argument("--save", action="store_true", help="写进 mappings/_草稿.json（不生效）")
    a = ap.parse_args()

    if not os.path.isfile(a.file):
        raise SystemExit(f"没有这个文件：{a.file}")
    r = draft(a.file)
    m, st = r["mapping"], r["stats"]

    print(f"草稿：{r['mapping']['_source']}  {r['rows']} 行 / {len(r['hdr'])} 列\n")
    print(f"  主键  {m['id_col'] or '（没定，要人挑）'}")
    print(f"  名字  {m['name_col'] or '（没定）'}")
    print("  属性：")
    for v in m["value_cols"]:
        print(f"    {v['col']:16s} → {v['rel']}" + ("   （谓词是从别的表抄的，未必对）" if v.get("_from_dict") else ""))
    print("  外键：")
    for e in m["edges"]:
        print(f"    {e['from_col']:16s} → {e['target_class']}/{e['rel_zh']}"
              + (f"（{e.get('_prefix')}-…）" if e.get("_prefix") else "")
              + ("  按名字连" if e.get("as_value") else "  按编码连")
              + ("   （词典抄的，关系未必对）" if e.get("_from_dict") else ""))
    if m["_todo"]:
        print("  要人定的列（没猜）：")
        for c in m["_todo"]:
            s = st[c]
            print(f"    {c:16s} 样例 {s['sample']}  唯一 {s['uniq']}/{s['n']}")
    if m["ignore_cols"]:
        print("  故意不抽（外键的展示名，脏写法留证）：")
        for c in m["ignore_cols"]:
            print(f"    {c}")

    print("\n  root_class 还没定：本体里挑一个（人员/组织/产品/技术/文档/参数值/口径/指标/流程/事故）")
    if a.save:
        existing = []
        if os.path.isfile(DRAFT):
            existing = json.load(open(DRAFT, encoding="utf-8")).get("mappings", [])
        existing = [x for x in existing if x.get("key") != m["key"]] + [m]
        os.makedirs(MAP_DIR, exist_ok=True)
        with open(DRAFT, "w", encoding="utf-8") as f:
            json.dump({"mappings": existing}, f, ensure_ascii=False, indent=2)
        print(f"\n  存进 {DRAFT}（**不生效**：load_mappings 只读非 _ 开头的文件）")
        print("  看完觉得行，把它挪进 v4_表格.json 并补 root_class，删掉 draft 字段")
    return 0


if __name__ == "__main__":
    sys.exit(main())
