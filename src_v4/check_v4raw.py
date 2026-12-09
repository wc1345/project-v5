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
    "HT": "合同清单",
    "DEP": "部门编码对照",
    "TEAM": "部门编码对照",
}
CODE_RE = re.compile(r"\b(EMP|CUST|HT|DEP|TEAM)-[0-9A-Za-z]+\b")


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
    files = []
    for dirpath, _d, names in os.walk(a.root):
        for n in sorted(names):
            p = os.path.join(dirpath, n)
            files.append(p)
            name, rows = read_any(p)
            if rows is None:
                continue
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
    orgfile = [p for p in files if "架构" in os.path.basename(p)]
    if roster is None:
        print("⚠ 没找到花名册（文件名要含「花名册」）")
    else:
        n = max((len(c) for c in roster.values()), default=0)
        print(f"花名册：{n} 个 emp_code")
        if not orgfile:
            print("⚠ 没找到组织架构图（文件名要含「架构」）")
    if not any("对照" in os.path.basename(p) for p in files):
        print("⚠ 没有「部门编码对照」文件——dept_code 到部门名这一跳没有桥，")
        print("   架构图和花名册 join 不上，V4 的部门题会全部答不出。")
    return 0 if bad == 0 else 1


def _targets(sheets, code):
    """这个编码该在哪些 (表, 列) 里被定义。"""
    prefix = code.split("-")[0]
    want = OWNER.get(prefix)
    if not want:
        return []
    out = []
    for name, cols in sheets.items():
        if want not in name:
            continue
        for col in cols:
            if col.lower().endswith("_code") or col.lower() == "code":
                out.append((name, col))
    return out


if __name__ == "__main__":
    sys.exit(main())
