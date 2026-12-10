# -*- coding: utf-8 -*-
"""V4 造数自检：外键闭环。

V4 有 16 个源，一处对不上整张图就碎。这个脚本只查一件事：
**每个编码值，都能在它该出现的主表里找到吗。**

不查格式、不查内容真假——那些在看文件的时候看。这里只查「指向」。

    python src_v4/check_v4raw.py                    # 默认查 data/v4/raw
    python src_v4/check_v4raw.py --root E:\\raw\\raw  # 查参考数据（会报一堆，正常）
"""
from __future__ import annotations

import argparse
import collections
import io
import os
import re
import sys

sys.stdout.reconfigure(errors="replace")

# 编码前缀 → 它该在哪张主表里被定义。（前缀不是标准，是楔石这套数据的约定）
OWNER = {
    "EMP": "员工花名册",
    "CUST": "客户清单",
    "CT": "合同清单",       # 12-10：造数用 CT-，不是 HT-。说明第 105 行写的就是 CT-2026-xxx
    "DEP": "部门编码对照",
    "TEAM": "部门编码对照",
}
# 主表里「定义该编码」的列名，中文表头也算。只认 `_code` 后缀会把「工号」「客户编号」
# 当成外键，整张表报断链——12-10 第一次跑就是被这个判据坑的，数据没问题。
ID_COLS = {
    "EMP": {"emp_code", "工号", "员工编号", "员工工号"},
    "CUST": {"cust_code", "客户编号", "客户编码"},
    "CT": {"cont_code", "合同号", "合同编号"},
    "DEP": {"dept_code", "部门编码"},
    "TEAM": {"team_code", "团队编码"},
}
CODE_RE = re.compile(r"\b(EMP|CUST|CT|DEP|TEAM)-[0-9A-Za-z]+\b")


def read_any(path: str):
    """读一张表 → (文件名, [行dict])。只读表和 csv，够用。"""
    ext = path.rsplit(".", 1)[-1].lower()
    name = os.path.basename(path)
    if ext == "xlsx":
        import openpyxl
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        ws = wb.worksheets[0]
        it = ws.iter_rows(values_only=True)
        try:
            hdr = [str(h).strip() if h is not None else "" for h in next(it)]
        except StopIteration:
            return name, []
        rows = []
        for r in it:
            if all(v is None or str(v).strip() == "" for v in r):
                continue
            rows.append({h: r[i] if i < len(r) else None for i, h in enumerate(hdr)})
        return name, rows
    if ext == "csv":
        raw = open(path, "rb").read()
        for enc in ("utf-8-sig", "utf-8", "gbk", "gb18030"):
            try:
                text = raw.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        import csv
        return name, list(csv.DictReader(io.StringIO(text)))
    return name, None       # json / md / mermaid：先不查


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=r"E:\项目\1\data\v4\raw")
    a = ap.parse_args()

    if not os.path.isdir(a.root):
        print(f"目录还不存在：{a.root}")
        print("（造数还没交回来。等它交回来再跑这个。）")
        return 2

    sheets: dict[str, dict[str, set]] = collections.defaultdict(lambda: collections.defaultdict(set))
    rawrows: dict[str, list] = {}      # 整表原件，验「部门名」这种非编码字段要用
    files = []
    for dirpath, _d, names in os.walk(a.root):
        for n in sorted(names):
            p = os.path.join(dirpath, n)
            files.append(p)
            name, rows = read_any(p)
            if rows is None:
                continue
            rawrows[name] = rows
            for i, row in enumerate(rows):
                for k, v in row.items():
                    if v is None:
                        continue
                    for m in CODE_RE.finditer(str(v)):
                        sheets[name][k].add(m.group(0))

    print(f"扫了 {len(files)} 个文件\n")

    # 每张主表的「全部编码」：表里出现的所有该前缀编码
    pool: dict[str, set] = collections.defaultdict(set)
    for name, cols in sheets.items():
        for col, codes in cols.items():
            for c in codes:
                pool[c.split("-")[0]].add(c)

    print("主表编码数：")
    for name, cols in sorted(sheets.items()):
        n = sum(len(v) for v in cols.values())
        print(f"  {name:34s} {n:5d} 个编码值")
    print()

    bad = 0
    print("外键闭环：")
    for name, cols in sorted(sheets.items()):
        for col, codes in sorted(cols.items()):
            miss = {c for c in codes if c.split("-")[0] in OWNER
                    and not any(c in sheets.get(o, {}).get(c2, set())
                                for o, c2 in _targets(sheets, c))}
            if miss:
                bad += 1
                print(f"  ✗ {name} / {col}: {len(miss)} 个编码找不到主表")
                print(f"     {sorted(miss)[:6]}")
    if not bad:
        print("  ✓ 全部能对上")

    # 部门名 / 人数这类没法用编码查的，单独看一眼
    print()
    roster = next((r for n, r in sheets.items() if "花名册" in n), None)
    orgfile = [p for p in files if "组织架构" in os.path.basename(p)] \
        or [p for p in files if "架构" in os.path.basename(p)]
    if roster is None:
        print("⚠ 没找到花名册（文件名要含「花名册」）")
    else:
        n = max((len(c) for c in roster.values()), default=0)
        print(f"花名册：{n} 个 emp_code")
        if not orgfile:
            print("⚠ 没找到组织架构图（文件名要含「架构」）")
    if any("对照" in os.path.basename(p) for p in files):
        print("部门桥：有「部门编码对照」表")
    elif roster is not None and orgfile:
        # 没有对照表也行——前提是花名册里直接写了部门中文名，两边靠名字 join。
        # 那就不用再查编码，改成真去比一遍名字（12-10：要求交的表没交，但名字能对上）
        rows = next((r for n, r in rawrows.items() if "花名册" in n), [])
        dept_col = next((c for c in (rows[0].keys() if rows else []) if "部门" in str(c)), None)
        if dept_col is None:
            print("⚠ 既没有「部门编码对照」，花名册里也没有部门列——部门这一跳真的断了")
        else:
            roster_depts = {str(r[dept_col]).strip() for r in rows if r.get(dept_col)}
            org_depts = set()
            for p in orgfile:
                try:
                    txt = open(p, encoding="utf-8", errors="replace").read()
                except OSError:
                    continue
                # mermaid 节点：KEY["部门名｜负责人"] → 取「｜」前半
                for t in re.findall(r'\["([^"]+)"\]', txt):
                    head = re.split(r"[｜|]", t)[0].strip()
                    if head:
                        org_depts.add(head)
            # CEO 那个节点是「陈屿｜CEO（兼管产品）」，不是部门；
            # 「王砚 P7｜…」这种是挂在部门下的个人节点，也剔掉
            org_depts = {d for d in org_depts
                         if d in roster_depts or (len(d) > 3 and not re.search(r"\b[PM]\d\b", d))}
            only_r = roster_depts - org_depts
            only_o = org_depts - roster_depts
            print(f"部门桥：没有对照表，改按名字 —— 花名册 {len(roster_depts)} 个部门，架构图 {len(org_depts)} 个")
            if only_r or only_o:
                print(f"  ⚠ 只在花名册：{sorted(only_r)}")
                print(f"  ⚠ 只在架构图：{sorted(only_o)}")
            else:
                print(f"  ✓ 两边部门名完全一致：{sorted(roster_depts)}")
    return 0 if bad == 0 else 1


def _targets(sheets, code):
    """这个编码该在哪些 (表, 列) 里被定义。"""
    prefix = code.split("-")[0]
    want = OWNER.get(prefix)
    if not want:
        return []
    names = ID_COLS.get(prefix, set())
    out = []
    for name, cols in sheets.items():
        if want not in name:
            continue
        for col in cols:
            if col.strip().lower() in names or col.strip().lower() == "code":
                out.append((name, col))
    return out


if __name__ == "__main__":
    sys.exit(main())
