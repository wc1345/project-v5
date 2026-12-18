# -*- coding: utf-8 -*-
"""阶段 4b：docx 9 份 + N0 之外的 md 3 篇 + xlsx 7 份 + log 4 份 + jsonl 6 份（去重）。

- docx / md：按标题切块，表格转文本
- xlsx：每个 sheet 一块起，超长按行切、重复表头
- log：逐行一块（原样保留），每个文件再加一块「摘要块」（行数、状态码分布）
- jsonl：全是表的导出版（子集）→ 不重复入库，只记去重关系

输出：data/v5/chunks/docs_chunks.jsonl + docs_report.json
"""
import json
import re
from collections import Counter
from pathlib import Path

import openpyxl
from docx import Document
from docx.table import Table
from docx.text.paragraph import Paragraph

DATA = Path(r"D:\模拟数据\新数据")
ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "v5" / "chunks"
MAX_LEN = 800

HEAD_RE = re.compile(r"^#{1,3}\s+", re.M)


def table_to_text(rows):
    return "\n".join(" | ".join((str(c) if c is not None else "") for c in r) for r in rows)


# ---------- md（N0 之外的 3 篇） ----------
def md_chunks(rel: str):
    p = DATA / rel
    text = p.read_text(encoding="utf-8")
    lines = text.splitlines()
    title = next((l.lstrip("# ").strip() for l in lines if l.startswith("# ")), p.stem)
    secs, cur = [], {"h": title, "lines": [], "start": 1}
    for i, ln in enumerate(lines, 1):
        if re.match(r"^#{2,3}\s+", ln):
            if cur["lines"]:
                secs.append((cur["h"], "\n".join(cur["lines"]).strip(), cur["start"], i - 1))
            cur = {"h": ln.lstrip("# ").strip(), "lines": [], "start": i}
        elif ln.startswith("# "):
            cur["lines"].append(ln)   # 标题行保留在正文
        else:
            cur["lines"].append(ln)
    if cur["lines"]:
        secs.append((cur["h"], "\n".join(cur["lines"]).strip(), cur["start"], len(lines)))
    doc_id = rel.rsplit(".", 1)[0].replace("N0_叙事层/", "")
    out = []
    for i, (h, body, ls, le) in enumerate(secs):
        if not body.strip():
            continue
        out.append({"chunk_id": f"{doc_id}#s{i}", "doc_id": doc_id, "chunk_type": "section",
                    "heading": h, "text": body[:MAX_LEN] if len(body) <= MAX_LEN else None,
                    "source_file": rel, "line_start": ls, "line_end": le, "entities": [],
                    "doc_date": "", "doc_type": "md_extra"})
    # 超长就按段落粗切
    final = []
    for c in out:
        if c["text"] is not None:
            final.append(c)
        else:
            full = next(b for h, b, ls, le in secs if h == c["heading"] and len(b) > MAX_LEN)
            parts = [full[i:i + MAX_LEN] for i in range(0, len(full), MAX_LEN)]
            for j, t in enumerate(parts):
                d = dict(c); d["text"] = t; d["chunk_id"] = f"{c['chunk_id']}-{j}"
                final.append(d)
    return final


# ---------- docx ----------
def iter_block_items(doc):
    body = doc.element.body
    for child in body.iterchildren():
        if child.tag.endswith("}p"):
            yield Paragraph(child, doc)
        elif child.tag.endswith("}tbl"):
            yield Table(child, doc)


def docx_chunks(rel: str):
    p = DATA / rel
    doc = Document(p)
    title = ""
    secs, cur_h, buf = [], "", []

    def flush():
        nonlocal buf
        if "".join(buf).strip():
            secs.append((cur_h or title, "\n".join(buf).strip()))
        buf = []

    for blk in iter_block_items(doc):
        if isinstance(blk, Paragraph):
            txt = blk.text.strip()
            if not txt:
                continue
            style = blk.style.name if blk.style else ""
            if style == "Title":
                title = txt
                buf.append(txt)
            elif style.startswith("Heading"):
                flush()
                cur_h = txt
            else:
                buf.append(txt)
        else:
            rows = [[c.text.strip() for c in r.cells] for r in blk.rows]
            buf.append(table_to_text(rows))
    flush()

    doc_id = rel.rsplit(".", 1)[0].replace("N0_叙事层/", "")
    out = [{"chunk_id": f"{doc_id}#doc", "doc_id": doc_id, "chunk_type": "doc_summary",
            "heading": title or p.stem, "text": f"{title}（{rel.split('/')[0]}）\n章节：{'；'.join(h for h,_ in secs[:20])}",
            "source_file": rel, "line_start": 1, "line_end": 1, "entities": [],
            "doc_date": "", "doc_type": "docx"}]
    for i, (h, body) in enumerate(secs):
        if len(body) > MAX_LEN:
            parts = [body[k:k + MAX_LEN] for k in range(0, len(body), MAX_LEN)]
            for j, t in enumerate(parts):
                out.append({"chunk_id": f"{doc_id}#s{i}-{j}", "doc_id": doc_id, "chunk_type": "section",
                            "heading": h, "text": t, "source_file": rel, "line_start": None, "line_end": None,
                            "entities": [], "doc_date": "", "doc_type": "docx"})
        else:
            out.append({"chunk_id": f"{doc_id}#s{i}", "doc_id": doc_id, "chunk_type": "section",
                        "heading": h, "text": body, "source_file": rel, "line_start": None, "line_end": None,
                        "entities": [], "doc_date": "", "doc_type": "docx"})
    return out


# ---------- xlsx ----------
def xlsx_chunks(rel: str):
    p = DATA / rel
    wb = openpyxl.load_workbook(p, read_only=True, data_only=True)
    doc_id = rel.rsplit(".", 1)[0].replace("N0_叙事层/", "")
    out = []
    for ws in wb.worksheets:
        rows = [[("" if c is None else str(c)) for c in r] for r in ws.iter_rows(values_only=True)]
        rows = [r for r in rows if any(x.strip() for x in r)]
        if not rows:
            continue
        header, body = rows[0], rows[1:]
        header_line = " | ".join(header)
        # 按行累加到 800 字（表头也算进预算，每块都重复表头）
        buf, i = [], 0
        def flush(buf, i, out):
            if buf:
                text = "\n".join([header_line] + buf)
                out.append({"chunk_id": f"{doc_id}/{ws.title}#{i}", "doc_id": f"{doc_id}/{ws.title}",
                            "chunk_type": "xlsx_table", "heading": f"{p.stem} / {ws.title}",
                            "text": text, "source_file": rel, "line_start": None, "line_end": None,
                            "entities": [], "doc_date": "", "doc_type": "xlsx"})
        for r in body:
            line = " | ".join(r)
            if buf and len(header_line) + 1 + sum(len(x) + 1 for x in buf) + len(line) > MAX_LEN:
                flush(buf, i, out); i += 1; buf = []
            buf.append(line)
        flush(buf, i, out)
    wb.close()
    return out


# ---------- log ----------
KV_RE = re.compile(r'(\w+)=("[^"]*"|\S+)')
LEVEL_RE = re.compile(r"\b(TRACE|DEBUG|INFO|WARN|WARNING|ERROR|FATAL)\b")


def log_chunks(rel: str):
    p = DATA / rel
    lines = [l.rstrip("\n") for l in p.read_text(encoding="utf-8", errors="ignore").splitlines() if l.strip()]
    doc_id = rel.rsplit(".", 1)[0].replace("N0_叙事层/", "")
    out = []
    statuses, reasons, dates, levels = Counter(), Counter(), Counter(), Counter()
    level_lines = []            # (等级, 行号, 原文)
    for i, ln in enumerate(lines, 1):
        kv = dict(KV_RE.findall(ln))
        st = kv.get("status")
        if st:
            statuses[st] += 1
        if kv.get("reason"):
            reasons[kv["reason"].strip('"')] += 1
        m = re.match(r"(\d{4}-\d{2}-\d{2})", ln)
        if m:
            dates[m.group(1)] += 1
        lm = LEVEL_RE.search(ln)
        if lm:
            levels[lm.group(1)] += 1
            level_lines.append((lm.group(1), i, ln))
        out.append({"chunk_id": f"{doc_id}#L{i}", "doc_id": doc_id, "chunk_type": "log_line",
                    "heading": f"{p.name} 第 {i} 行", "text": ln, "source_file": rel,
                    "line_start": i, "line_end": i, "entities": [], "doc_date": "",
                    "doc_type": "log", "fields": kv})
    # 摘要块
    summ = f"{p.name}：共 {len(lines)} 行"
    if statuses:
        summ += "；status 分布 " + "、".join(f"{k}×{v}" for k, v in statuses.most_common())
    if reasons:
        summ += "；reason 分布 " + "、".join(f"{k}×{v}" for k, v in reasons.most_common())
    if dates:
        summ += f"；日期 {sorted(dates)[0]} ~ {sorted(dates)[-1]}"
    if levels:
        summ += "；等级分布 " + "、".join(f"{k}×{v}" for k, v in levels.most_common())
        # 少数等级行（如日志末尾那条 INFO 汇总行）：等级行数 ≤5 且 ≤全篇 20%，原文摘进摘要，
        # 让摘要块自己带着聚合数字，不再只靠一条不起眼的 log_line（Q103 的 L41 就这么丢的）
        major = levels.most_common(1)[0][0]
        rare = [(lv, i, ln) for lv, i, ln in level_lines
                if lv != major and levels[lv] <= 5 and levels[lv] <= len(lines) * 0.2]
        if rare:
            summ += "；少数等级行摘录 " + "；".join(f"第 {i} 行 {ln}" for _, i, ln in rare)
    out.insert(0, {"chunk_id": f"{doc_id}#summary", "doc_id": doc_id, "chunk_type": "log_summary",
                   "heading": p.name, "text": summ, "source_file": rel, "line_start": 1,
                   "line_end": len(lines), "entities": [], "doc_date": "", "doc_type": "log"})
    return out


def _norm_title(s):
    return re.sub(r"[\s#*·]+", "", s or "")


def docx_title(p):
    d = Document(p)
    for para in d.paragraphs:
        if para.style and para.style.name == "Title" and para.text.strip():
            return para.text.strip()
    return ""


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    chunks, report = [], {"md_extra": [], "docx": [], "xlsx": [], "log": [], "jsonl_skipped": []}

    # 所有 md 的标题（用来跟 docx 比：文件名不同、内容同一份的要跳过）
    md_titles = {}
    for p in sorted(DATA.rglob("*.md")):
        first = next((l.lstrip("# ").strip() for l in p.read_text(encoding="utf-8").splitlines()
                      if l.startswith("# ")), "")
        if first:
            md_titles[_norm_title(first)] = str(p.relative_to(DATA)).replace("\\", "/")

    # md 在 N0 之外的
    for rel in ["L3_Agent平台/客户成功案例集.md", "L4_行业解决方案/项目周报_2026-11.md",
                "L4_行业解决方案/验收报告_国家电网巡检一期.md"]:
        cs = md_chunks(rel); chunks += cs; report["md_extra"].append((rel, len(cs)))

    # docx：有同名 md 的、或者标题和某个 md 一样的，跳过（那份内容已经切过）
    skip_docx = {"项目周报_2026-11", "验收报告_国家电网巡检一期"}
    for p in sorted(DATA.rglob("*.docx")):
        rel = str(p.relative_to(DATA)).replace("\\", "/")
        if p.stem in skip_docx:
            report["docx"].append((rel, "跳过（有 md 版本）")); continue
        t = _norm_title(docx_title(p))
        if t and t in md_titles:
            report["docx"].append((rel, f"跳过（同标题 md：{md_titles[t]}）")); continue
        cs = docx_chunks(rel); chunks += cs; report["docx"].append((rel, len(cs)))

    # xlsx
    for p in sorted(DATA.rglob("*.xlsx")):
        rel = str(p.relative_to(DATA)).replace("\\", "/")
        cs = xlsx_chunks(rel); chunks += cs; report["xlsx"].append((rel, len(cs)))

    # log
    for p in sorted(DATA.rglob("*.log")):
        rel = str(p.relative_to(DATA)).replace("\\", "/")
        cs = log_chunks(rel); chunks += cs; report["log"].append((rel, len(cs)))

    # jsonl：全是表的子集 → 跳过
    for p in sorted(DATA.rglob("*.jsonl")):
        n = len(p.read_text(encoding="utf-8").splitlines())
        report["jsonl_skipped"].append((str(p.relative_to(DATA)).replace("\\", "/"), n))

    with open(OUT / "docs_chunks.jsonl", "w", encoding="utf-8") as f:
        for c in chunks:
            f.write(json.dumps(c, ensure_ascii=False) + "\n")
    json.dump(report, open(OUT / "docs_report.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1)

    print("md extra:", report["md_extra"])
    print("docx:", [(a.split('/')[-1], b) for a, b in report["docx"]])
    print("xlsx:", [(a.split('/')[-1], b) for a, b in report["xlsx"]])
    print("log:", [(a.split('/')[-1], b) for a, b in report["log"]])
    print("jsonl skipped:", len(report["jsonl_skipped"]))
    print("总块数:", len(chunks))


if __name__ == "__main__":
    main()
