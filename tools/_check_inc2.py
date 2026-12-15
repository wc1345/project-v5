"""第二遍：查实质，不查规格的字面。

规格上「表头一致、编号接续」都过了，但增量测试真正的考点是另外四件事：
① 老行一个字都没动（只允许指定的那处改值）；② 新行的日期都在 12 月；
③ 金额自洽（GPU：金额 = 卡数 × 时长 × 单价）；④ 扫描件不是空白页。
"""
import csv
import io
import sys
import warnings
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
warnings.filterwarnings("ignore")

import openpyxl

ROOT = Path(r"E:\项目\1\data\v4")
RAW, INC = ROOT / "raw", ROOT / "raw_inc"
ODD = ROOT / "raw_odd" / "10_陌生形状"

结果 = []


def ck(名, 过, 实测=""):
    结果.append((名, 过, 实测))
    print(f"{'✓' if 过 else '✗'} {名}{'　' + 实测 if 实测 else ''}")


def read_csv(p: Path):
    b = p.read_bytes()
    for enc in ("utf-8-sig", "gbk", "utf-8"):
        try:
            return b.decode(enc), enc
        except UnicodeDecodeError:
            continue
    return b.decode("utf-8", errors="replace"), "replace"


def sheet_rows(p: Path, sheet=0):
    wb = openpyxl.load_workbook(p, data_only=True)
    return [tuple(r) for r in wb.worksheets[sheet].iter_rows(values_only=True)]


print("① 老行没被动过")
成对 = ["01_客户业务/客户清单_2026H2.xlsx", "01_客户业务/客户风险台账.csv",
        "03_项目交付/缺陷清单_2026Q4.csv", "04_销售合同/合同清单_2026H2.xlsx",
        "05_人员组织/员工花名册_2026-12.xlsx", "06_财务资产/月度营收_2026.xlsx"]
for rel in 成对:
    new, old = INC / rel, RAW / rel
    if new.suffix == ".xlsx":
        a, b = sheet_rows(old), sheet_rows(new)
    else:
        ta, _ = read_csv(old)
        tb, _ = read_csv(new)
        a = [tuple(r) for r in csv.reader(io.StringIO(ta)) if r]
        b = [tuple(r) for r in csv.reader(io.StringIO(tb)) if r]
    改 = [i for i in range(len(a)) if i >= len(b) or a[i] != b[i]]
    if rel.endswith("合同清单_2026H2.xlsx") and len(改) == 1:
        i = 改[0]
        ck(f"{Path(rel).name}：只改了 1 行（指定那处）", True,
           f"第 {i+1} 行：{a[i][5]}万 → {b[i][5]}万")
    else:
        ck(f"{Path(rel).name}：老行逐行相同", not 改,
           f"原 {len(a)-1} 行 / 新 {len(b)-1} 行" + (f"，改了 {len(改)} 行" if 改 else ""))

print("\n② 新行日期都在 2026-12")


def 查日期(文件, 列, 跳过=0, 只查新行数=None):
    new = INC / 文件
    if not new.exists():
        return
    rows = sheet_rows(new)
    h = [str(c) if c is not None else "" for c in rows[0]]
    i = h.index(列)
    行 = rows[1 + 跳过:]
    值 = [str(r[i]) for r in 行 if r[i]]
    if 只查新行数:
        值 = 值[-只查新行数:]
    不是12 = [v for v in 值 if "2026-12" not in v and "2026/12" not in v]
    ck(f"{Path(文件).name} {列} 都在 12 月", not 不是12,
       f"{len(值)} 个" + (f"，例外 {不是12[:3]}" if 不是12 else ""))


查日期("01_客户业务/客户清单_2026H2.xlsx", "签约日期", 只查新行数=3)
查日期("04_销售合同/合同清单_2026H2.xlsx", "开始日期", 只查新行数=3)
查日期("05_人员组织/员工花名册_2026-12.xlsx", "入职日期", 只查新行数=4)
for f, 列 in (("01_客户业务/客户风险台账.csv", "found_date"), ("03_项目交付/缺陷清单_2026Q4.csv", "found_date")):
    p = INC / f
    txt, _ = read_csv(p)
    rows = list(csv.reader(io.StringIO(txt)))
    h = rows[0]
    if 列 in h:
        i = h.index(列)
        老数 = len(list(csv.reader(io.StringIO(read_csv(RAW / f)[0])))) - 1
        新行 = rows[1 + 老数:]
        值 = [r[i] for r in 新行]
        不是12 = [v for v in 值 if not v.startswith("2026-12") and not v.startswith("2026/12")]
        ck(f"{Path(f).name} 新增 {len(新行)} 行 {列} 都在 12 月", not 不是12,
           f"{值}" if not 不是12 else f"例外 {不是12}")

print("\n③ 金额自洽")
p = INC / "06_财务资产/GPU账单_2026-12.csv"
if p.exists():
    txt, _ = read_csv(p)
    rows = list(csv.DictReader(io.StringIO(txt)))
    坏 = []
    单价 = {}
    for r in rows:
        卡数 = float(r["卡数"])
        时长 = float(r["时长(小时)"])
        单价列 = float(r["单价(元/卡时)"])
        金额 = float(r["金额(元)"])
        if abs(卡数 * 时长 * 单价列 - 金额) > 0.51:
            坏.append((r["日期"], r["卡型"], 金额, round(卡数 * 时长 * 单价列, 2)))
        单价.setdefault(r["卡型"], set()).add(单价列)
    乱价 = {k: sorted(v) for k, v in 单价.items() if len(v) > 1}
    ck(f"GPU {len(rows)} 行，金额 = 卡数×时长×单价", not 坏, f"{len(rows)} 行" + (f"，对不上 {坏[:2]}" if 坏 else ""))
    ck("同卡型单价恒定", not 乱价, f"{ {k: sorted(v)[0] for k, v in 单价.items()} }")

rows = sheet_rows(INC / "06_财务资产/月度营收_2026.xlsx")
h = [str(c) for c in rows[0]]
ic, ir, ig = h.index("合同收入(万元)"), h.index("确认收入(万元)"), h.index("毛利(万元)")
坏 = [(r[0], r[1]) for r in rows[1:]
      if isinstance(r[ig], (int, float)) and isinstance(r[ir], (int, float))
      and (r[ig] > r[ir] or r[ir] > r[ic])]
ck("营收表：毛利 ≤ 确认 ≤ 合同", not 坏, f"{len(rows)-1} 行" + (f"，违例 {坏[:3]}" if 坏 else ""))

print("\n④ 两份 PDF 不是空白")
import fitz  # noqa: E402

for name in ("07_扫描件/合同签署页_新客户_CT-2026-022.pdf",):
    p = INC / name
    doc = fitz.open(str(p))
    图 = sum(len(pg.get_images(full=True)) for pg in doc)
    墨 = sum(len(pg.get_text("words")) for pg in doc)
    ck(f"{name} 有图像内容", 图 >= 1, f"{len(doc)} 页、图片 {图} 张、文字 {墨} 词")

p = ODD / "合同_外部客户_扫描件.pdf"
if p.exists():
    doc = fitz.open(str(p))
    图 = sum(len(pg.get_images(full=True)) for pg in doc)
    ck("B 批扫描件有图像内容", 图 >= 1, f"{len(doc)} 页、图片 {图} 张")

p = ODD / "服务级别报告_2026-11.pdf"
if p.exists():
    doc = fitz.open(str(p))
    t = "".join(pg.get_text() for pg in doc)
    ck("服务级别报告里有一张表（数字成行）", len([ln for ln in t.splitlines() if any(ch.isdigit() for ch in ln)]) >= 4,
       f"{len(t)} 字")

print("\n⑤ B 批无结构文本里的人名和日期")
import re  # noqa: E402

wb = openpyxl.load_workbook(INC / "05_人员组织/员工花名册_2026-12.xlsx", data_only=True)
人名 = {str(r[1]).strip() for r in wb.worksheets[0].iter_rows(values_only=True) if r[1]}
for name in ("2026-W49周报.md", "会议纪要_12月产品评审.txt"):
    p = ODD / name
    t = p.read_text(encoding="utf-8", errors="replace")
    出现 = [n for n in 人名 if n in t]
    日期 = re.findall(r"2026-\d{2}-\d{2}|12月\d{1,2}日|\d{1,2}/\d{1,2}", t)
    ck(f"{name} 带人名和日期", len(出现) >= 2 and bool(日期),
       f"人名 {出现[:4]}、日期 {日期[:3]}")

已过 = sum(1 for _, ok, _ in 结果 if ok)
print(f"\n合计 {len(结果)} 项：过 {已过}，没过 {len(结果) - 已过}")
for 名, ok, 实 in 结果:
    if not ok:
        print(f"  没过 → {名}　{实}")
