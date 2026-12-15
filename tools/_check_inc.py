"""检查 WorkBuddy 交回来的增量数据：A 批（测增量机制）+ B 批（测通用性）。

只读，不改任何文件。逐条对照 docs/增量数据-给WorkBuddy的话.md 里的规格，
输出「过了 / 没过」和实测到的数字——数字比结论有用，他一眼能看出是数据错了还是我查错了。
"""
import json
import csv
import io
import re
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import openpyxl

ROOT = Path(r"E:\项目\1\data\v4")
RAW = ROOT / "raw"
INC = ROOT / "raw_inc"
ODD = ROOT / "raw_odd" / "10_陌生形状"

结果 = []


def ck(名, 过, 实测=""):
    结果.append((名, 过, 实测))
    print(f"{'✓' if 过 else '✗'} {名}{'　' + 实测 if 实测 else ''}")


def read_csv(p: Path):
    """按 UTF-8-BOM → GBK 依次解，返回 (文本, 用的编码)。"""
    b = p.read_bytes()
    for enc in ("utf-8-sig", "gbk", "utf-8"):
        try:
            return b.decode(enc), enc
        except UnicodeDecodeError:
            continue
    return b.decode("utf-8", errors="replace"), "replace"


def rows_xlsx(p: Path, sheet=0):
    wb = openpyxl.load_workbook(p, data_only=True)
    ws = wb.worksheets[sheet]
    out = [[c for c in r] for r in ws.iter_rows(values_only=True)]
    names = [s.title for s in wb.worksheets]
    return out, names


def hdr(rows):
    return [str(c).strip() if c is not None else "" for c in rows[0]]


def num(v):
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).replace(",", "").replace("，", "").strip()
    for unit in ("万元", "元", "万"):
        s = s.replace(unit, "")
    try:
        return float(s)
    except Exception:
        return None


def pdf_text(p: Path) -> tuple[int, int]:
    """(页数, 文字层字数)。用 pymupdf；这机器上没装 pypdf。"""
    import warnings
    warnings.filterwarnings("ignore")
    import fitz
    doc = fitz.open(str(p))
    txt = "".join(pg.get_text() for pg in doc)
    return len(doc), len(txt.strip())


print("=" * 60, "\nA 批 raw_inc\n" + "=" * 60)
A = {
    "01_客户业务/客户清单_2026H2.xlsx": RAW / "01_客户业务/客户清单_2026H2.xlsx",
    "01_客户业务/客户风险台账.csv": RAW / "01_客户业务/客户风险台账.csv",
    "01_客户业务/跟进记录_2026Q4.json": RAW / "01_客户业务/跟进记录_2026Q4.json",
    "03_项目交付/缺陷清单_2026Q4.csv": RAW / "03_项目交付/缺陷清单_2026Q4.csv",
    "04_销售合同/合同清单_2026H2.xlsx": RAW / "04_销售合同/合同清单_2026H2.xlsx",
    "05_人员组织/员工花名册_2026-12.xlsx": RAW / "05_人员组织/员工花名册_2026-12.xlsx",
    "05_人员组织/组织架构_2026-12.mermaid": RAW / "05_人员组织/组织架构_2026-12.mermaid",
    "06_财务资产/月度营收_2026.xlsx": RAW / "06_财务资产/月度营收_2026.xlsx",
}
新文件 = ["02_产品研发/变更说明_2026-12.md", "06_财务资产/GPU账单_2026-12.csv",
          "07_扫描件/合同签署页_新客户_CT-2026-022.pdf",
          "08_Git_Commit日志/code_review_2026-12.log",
          "08_Git_Commit日志/commit_history_2026-12.log"]

ck("A 批 13 份齐", len(list(INC.rglob("*.*"))) == 13,
   f"实测 {len(list(INC.rglob('*.*')))} 份")

# —— 表头必须逐字照抄（改列名等于给了它不该有的适应）
for rel, orig in A.items():
    p = INC / rel
    if not p.exists():
        ck(f"存在 {rel}", False, "缺文件")
        continue
    if p.suffix == ".xlsx":
        new_rows, new_sheets = rows_xlsx(p)
        old_rows, old_sheets = rows_xlsx(orig)
        ck(f"表头一致 {Path(rel).name}", hdr(new_rows) == hdr(old_rows),
           f"新{len(new_rows)-1}行/原{len(old_rows)-1}行"
           if hdr(new_rows) == hdr(old_rows) else f"新{hdr(new_rows)} ≠ 原{hdr(old_rows)}")
    elif p.suffix == ".csv":
        new_txt, new_enc = read_csv(p)
        old_txt, old_enc = read_csv(orig)
        ck(f"表头一致 {Path(rel).name}", new_txt.splitlines()[0] == old_txt.splitlines()[0],
           f"{new_enc} 新{len(new_txt.strip().splitlines())-1}行/原{len(old_txt.strip().splitlines())-1}行")
    elif p.suffix == ".json":
        new = json.loads(p.read_text(encoding="utf-8"))
        old = json.loads(orig.read_text(encoding="utf-8"))


def col(rows, name):
    h = hdr(rows)
    return h.index(name) if name in h else None


# —— 编号接续
r, _ = rows_xlsx(INC / "01_客户业务/客户清单_2026H2.xlsx")
i = col(r, "客户编号")
ids = [str(x[i]).strip() for x in r[1:] if x[i]]
ck("客户编号接续到 CUST-029", "CUST-029" in ids and len(ids) == len(set(ids)),
   f"{len(ids)} 行，末三个 {sorted(ids)[-3:]}")

r, _ = rows_xlsx(INC / "04_销售合同/合同清单_2026H2.xlsx")
i = col(r, "合同号")
cids = [str(x[i]).strip() for x in r[1:] if x[i]]
ck("合同编号接续到 CT-2026-024", "CT-2026-024" in cids and len(cids) == len(set(cids)),
   f"末尾 {sorted(cids)[-3:]}")

# —— 改值：CT-2026-002 金额 260 → 280
ci, ai = col(r, "合同号"), None
for cand in ("合同金额(万元)", "合同金额", "contract_amount"):
    if cand in hdr(r):
        ai = hdr(r).index(cand)
        break
val = [num(x[ai]) for x in r[1:] if str(x[ci]).strip() == "CT-2026-002"]
ck("CT-2026-002 金额改成 280", val and val[0] == 280, f"实测 {val}")

r, _ = rows_xlsx(INC / "05_人员组织/员工花名册_2026-12.xlsx")
i = col(r, "工号")
eids = [str(x[i]).strip() for x in r[1:] if x[i]]
ck("工号接续到 EMP-0090", "EMP-0090" in eids and len(eids) == len(set(eids)),
   f"新增 {len(eids)} 行")

r, _ = rows_xlsx(INC / "06_财务资产/月度营收_2026.xlsx")
h = hdr(r)
mi = next((h.index(c) for c in h if "月" in c), 0)
di = next((h.index(c) for c in h if "确认" in c), None)
dates = [str(x[mi]) for x in r[1:] if x[mi]]
ck("月度营收补到 2026-12", any("2026-12" in d or "12月" in d for d in dates),
   f"末两行 {dates[-2:]}")
if di is not None and all(c is not None for c in h):
    gi = next((h.index(c) for c in h if "毛利" in c), None)
    if gi is not None:
        bad = [(str(x[mi]), num(x[gi]), num(x[di])) for x in r[1:]
               if num(x[gi]) is not None and num(x[di]) is not None and num(x[gi]) > num(x[di])]
        ck("毛利 ≤ 确认收入", not bad, f"{len(r)-1} 行，违例 {bad[:3]}")

# —— GPU 账单
p = INC / "06_财务资产/GPU账单_2026-12.csv"
if p.exists():
    txt, enc = read_csv(p)
    lines = txt.strip().splitlines()
    ck("GPU账单 80 行左右", 70 <= len(lines) - 1 <= 90, f"{len(lines)-1} 行、{enc}")
    cards = {c for ln in lines[1:] for c in ("A100-80G", "H800", "4090", "V100") if c in ln}
    ck("卡型只用 A100-80G / H800", cards <= {"A100-80G", "H800"}, f"出现 {sorted(cards)}")
    ck("GPU 日期在 12 月", all("2026-12" in ln or "2026/12" in ln for ln in lines[1:6]),
       f"样例 {lines[1][:60]}")

# —— 缺陷 / 风险 / 跟进 编号
for rel, key, want in (("03_项目交付/缺陷清单_2026Q4.csv", "BUG-", "BUG-0079"),
                       ("01_客户业务/客户风险台账.csv", "RSK-", "RSK-0037")):
    txt, _ = read_csv(INC / rel)
    ck(f"{Path(rel).name} 接续到 {want}", want in txt and len(txt.strip().splitlines()) > 0,
       f"{len(txt.strip().splitlines())-1} 行")
txt, _ = read_csv(INC / "01_客户业务/跟进记录_2026Q4.json")
j = json.loads(txt)
recs = j["records"] if isinstance(j, dict) and "records" in j else j
ck("跟进记录接续到 FU-0040", any(str(r.get("id", "")).endswith("FU-0040") for r in recs),
   f"{len(recs)} 条")

# —— code_review / commit
p = INC / "08_Git_Commit日志/code_review_2026-12.log"
if p.exists():
    txt, _ = read_csv(p)
    lines = [ln for ln in txt.strip().splitlines() if ln.strip()]
    prs = [ln.split("PR#")[1].split(" ")[0] for ln in lines if "PR#" in ln]
    ck("code_review 10 条 PR#236–245", len(lines) == 10 and prs and prs[0] == "236",
       f"{len(lines)} 条，PR {prs[:3]}…{prs[-1:] if prs else ''}")
    n = sum(1 for ln in lines if "部署 SOP 对齐" in ln)
    ck("其中 3 条标题是「部署 SOP 对齐」", n == 3, f"实测 {n} 条")
p = INC / "08_Git_Commit日志/commit_history_2026-12.log"
if p.exists():
    txt, _ = read_csv(p)
    lines = [ln for ln in txt.strip().splitlines() if ln.strip()]
    ck("commit 15 条", len(lines) == 15, f"{len(lines)} 条")

# —— 组织架构 / 变更说明 / PDF
p = INC / "05_人员组织/组织架构_2026-12.mermaid"
if p.exists():
    t = p.read_text(encoding="utf-8", errors="replace")
    新人 = ["俞舟", "湛明", "商略", "骆笙"]
    缺 = [n for n in 新人 if n not in t]
    ck("组织架构.mermaid 挂了新入职 4 人", not 缺, f"缺 {缺}" if 缺 else f"{len(t)} 字符")
p = INC / "02_产品研发/变更说明_2026-12.md"
if p.exists():
    t = p.read_text(encoding="utf-8", errors="replace")
    ck("变更说明含 SLA 收到 400ms", "400" in t, t.replace("\n", " ")[:70])
p = INC / "07_扫描件/合同签署页_新客户_CT-2026-022.pdf"
if p.exists():
    try:
        页, 字 = pdf_text(p)
        ck("PDF 是扫描件（文字层应为空）", 字 < 40, f"{页} 页，文字层 {字} 字")
    except Exception as e:
        ck("PDF 能打开", False, f"{type(e).__name__}: {e}")

print("\n" + "=" * 60, "\nB 批 raw_odd/10_陌生形状\n" + "=" * 60)
ck("B 批 15 份齐", len(list(ODD.glob("*.*"))) == 15, f"实测 {len(list(ODD.glob('*.*')))} 份")

p = ODD / "服务协议台账_2026Q4.xlsx"
if p.exists():
    rows, sheets = rows_xlsx(p)
    wb = openpyxl.load_workbook(p)
    merged = [str(r) for ws in wb.worksheets for r in ws.merged_cells.ranges]
    ck("服务协议台账 3 个 sheet", len(sheets) == 3, f"{sheets}")
    ck("第一行是两层表头（有合并单元格）", bool(merged), f"{len(merged)} 个合并区 {merged[:2]}")

p = ODD / "客户主数据_2026-12.csv"
if p.exists():
    txt, enc = read_csv(p)
    line1 = txt.strip().splitlines()[0]
    sep = ";" if line1.count(";") > line1.count(",") else ","
    ck("客户主数据是 GBK", enc == "gbk", f"实测编码 {enc}")
    ck("分号分隔", sep == ";", f"用 {sep}")
    ck("金额带千分位", any("," in ln and "," in ln for ln in txt.splitlines()[1:]) and "1," in txt or "0,000" in txt,
       f"样例 {txt.splitlines()[1][:70]}")
    ck("日期是 2026/12/05 这种", "/" in txt and "2026/" in txt, "")
    ck("空值写 N/A", "N/A" in txt, "")

p = ODD / "CRM导出_机会.json"
if p.exists():
    j = json.loads(p.read_text(encoding="utf-8"))
    ok = isinstance(j, dict) and "data" in j and "items" in j["data"] \
        and isinstance(j["data"]["items"], list) and "opportunity" in j["data"]["items"][0]
    ck("CRM 导出是三层嵌套", ok, f"顶层键 {list(j)[:4]}")

p = ODD / "工单导出_2026-12.csv"
if p.exists():
    txt, enc = read_csv(p)
    h = txt.splitlines()[0]
    ck("工单表头是英文 ticket/title/…",
       all(w in h for w in ("ticket", "title", "priority", "reporter", "assignee")), h[:80])

p = ODD / "GitLab导出_merge_requests.csv"
if p.exists():
    txt, enc = read_csv(p)
    lines = txt.strip().splitlines()
    multi = [ln for ln in lines[1:] if ";" in ln]
    ck("reviewers 是多值单元格", len(multi) >= 1, f"{len(multi)}/{len(lines)-1} 行带分号")
    ck("表头是 MR 字段", "reviewers" in lines[0] and "id" in lines[0], lines[0][:70])

p = ODD / "员工入离职_2026-12.xlsx"
if p.exists():
    rows, _ = rows_xlsx(p)
    ck("入离职表是事件流水", hdr(rows) == ["日期", "工号", "姓名", "动作"] or "动作" in hdr(rows),
       f"{hdr(rows)}")

p = ODD / "预算_vs_实际_2026.xlsx"
if p.exists():
    rows, _ = rows_xlsx(p)
    flat = [" ".join(str(c) for c in r if c is not None) for r in rows]
    ck("预算表有合计行", any("合计" in f for f in flat), f"{len(rows)} 行")
    ck("数字带千分位/万元文字", any("万元" in f or ("1," in f) for f in flat), "")

p = ODD / "加班与值班表_2026-12.xlsx"
if p.exists():
    rows, _ = rows_xlsx(p)
    日期 = [str(r[0]) for r in rows[1:] if r[0] and "注" not in str(r[0])]
    跨年 = [d for d in 日期 if d.startswith("2027")]
    ck("加班表跨到 2027 年", bool(跨年), f"{len(日期)} 行，2027 的有 {len(跨年)} 行")

p = ODD / "数据库表结构.sql"
if p.exists():
    t = p.read_text(encoding="utf-8", errors="replace").upper()
    ck("SQL 有 CREATE TABLE", "CREATE TABLE" in t, "")
    ck("SQL 有外键", "FOREIGN KEY" in t or "REFERENCES" in t, "")

p = ODD / "术语表.md"
if p.exists():
    t = p.read_text(encoding="utf-8", errors="replace")
    lack = [w for w in ("SLA", "SLO", "P95", "MR", "JD", "KPI") if w not in t]
    ck("术语表含 SLA/SLO/P95/MR/JD/KPI", not lack, f"缺 {lack}" if lack else "")

for name, 该有 in (("服务级别报告_2026-11.pdf", True), ("合同_外部客户_扫描件.pdf", False)):
    p = ODD / name
    if not p.exists():
        ck(f"存在 {name}", False, "缺文件")
        continue
    try:
        页, 字 = pdf_text(p)
        ck(f"{name} {'有文字层' if 该有 else '是扫描件'}",
           (字 > 200) == 该有, f"{页} 页、文字层 {字} 字")
    except Exception as e:
        ck(f"{name} 能打开", False, f"{type(e).__name__}: {e}")

for name in ("2026-W49周报.md", "会议纪要_12月产品评审.txt"):
    p = ODD / name
    if p.exists():
        t = p.read_text(encoding="utf-8", errors="replace")
        ck(f"{name} 有内容", len(t) > 300, f"{len(t)} 字")

print("\n" + "=" * 60, "\n跨文件一致性（外键能不能对上）\n" + "=" * 60)

wb = openpyxl.load_workbook(INC / "05_人员组织/员工花名册_2026-12.xlsx", data_only=True)
花名册 = list(wb.worksheets[0].iter_rows(values_only=True))
人名 = {str(r[1]).strip() for r in 花名册[1:] if r[1]}
ck("花名册共多少人", len(人名) >= 90, f"{len(人名)} 人")


def 表头列(rows, *名):
    h = hdr(rows)
    return [h.index(n) for n in 名 if n in h]


def 校验人名(文件名, 名单, 出处):
    缺 = sorted({n for n in 名单 if n and n.strip() and n.strip() not in 人名})
    ck(f"{文件名} 里的人名都在花名册", not 缺,
       f"{len(set(名单))} 个名字，{出处}" + (f"，不在册：{缺[:5]}" if 缺 else ""))


p = ODD / "工单导出_2026-12.csv"
if p.exists():
    txt, _ = read_csv(p)
    rows = list(csv.reader(io.StringIO(txt)))
    h = rows[0]
    ri, ai = h.index("reporter"), h.index("assignee")
    名 = [r[ri] for r in rows[1:]] + [r[ai] for r in rows[1:]]
    校验人名("工单导出", 名, "reporter/assignee")

p = ODD / "GitLab导出_merge_requests.csv"
if p.exists():
    txt, _ = read_csv(p)
    rows = list(csv.reader(io.StringIO(txt)))
    h = rows[0]
    ii, ri2 = h.index("author"), h.index("reviewers")
    名 = [r[ii] for r in rows[1:]]
    名 += [x for r in rows[1:] for x in re.split(r"[;、]", r[ri2]) if x]
    校验人名("GitLab导出", 名, "author/reviewers")

p = ODD / "员工入离职_2026-12.xlsx"
if p.exists():
    rows, _ = rows_xlsx(p)
    i = hdr(rows).index("姓名") if "姓名" in hdr(rows) else 2
    校验人名("员工入离职", [r[i] for r in rows[1:]], "姓名列")

p = ODD / "加班与值班表_2026-12.xlsx"
if p.exists():
    rows, _ = rows_xlsx(p)
    i = hdr(rows).index("姓名") if "姓名" in hdr(rows) else 1
    校验人名("加班与值班表", [r[i] for r in rows[1:] if r[i] and "注" not in str(r[0])], "姓名列")

# 客户编号：B 批主数据里的客户，得在 A 批客户清单里
wb2 = openpyxl.load_workbook(INC / "01_客户业务/客户清单_2026H2.xlsx", data_only=True)
客 = list(wb2.worksheets[0].iter_rows(values_only=True))
客户号 = {str(r[0]).strip() for r in 客[1:] if r[0]}
p = ODD / "客户主数据_2026-12.csv"
if p.exists():
    txt, _ = read_csv(p)
    ids = {ln.split(";")[0].strip() for ln in txt.strip().splitlines()[1:] if ln.strip()}
    ck("客户主数据的客户编号都在清单里", ids <= 客户号, f"{len(ids)} 个，多出 {sorted(ids - 客户号)[:4]}")

# 同一实体多种写法（B 批的规矩 5）
p = ODD / "客户主数据_2026-12.csv"
if p.exists():
    txt, _ = read_csv(p)
    写法 = [w for w in ("恒远制造集团", "恒远制造", "恒远") if w in txt]
    ck("恒远有 2 种以上写法", len(写法) >= 2, f"{写法}")

已过 = sum(1 for _, ok, _ in 结果 if ok)
print(f"\n合计 {len(结果)} 项：过 {已过}，没过 {len(结果) - 已过}")
for 名, ok, 实 in 结果:
    if not ok:
        print(f"  没过 → {名}　{实}")
