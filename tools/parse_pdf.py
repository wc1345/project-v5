# -*- coding: utf-8 -*-
"""阶段 4a：合同扫描件 PDF（147 份）+ 报告类 PDF（5 份）。

合同：抽要素（编号/甲方/乙方/金额/期限/签署日）→ 和 PG 里 contract 那一行比对
      → 每条「第X条」切一块 + 每份一块「要素块」
报告：5 份都有同名 docx/md 版本 → 不切块（交给 docx/md 那条路），只记录去重关系

输出：
  data/v5/chunks/pdf_contracts.jsonl
  data/v5/chunks/pdf_report.json
"""
import json
import re
import sys
from pathlib import Path

import fitz
import psycopg2

DATA = Path(r"D:\模拟数据\新数据")
ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "v5" / "chunks"
CONTRACT_PDF_DIR = DATA / "S0_主数据" / "合同扫描件"

CN_NUM = "一二三四五六七八九十"
SEC_RE = re.compile(rf"^第[{CN_NUM}]+条\s+.+$", re.M)


# ---------- OCR 兜底 ----------
# 只在「这页几乎没文本、又有图」时用：真扫描件才走 OCR。
# OCR 会认错字（V4 遇到过「300 万」→「300 方」、「林恪」→「林格」），
# 所以 OCR 出来的页要在文本里标出来 [第N页 · OCR]，并在报告里计数。
OCR_MIN_CHARS = 30
_ocr_engine = None


def ocr_engine():
    global _ocr_engine
    if _ocr_engine is None:
        try:
            from rapidocr_onnxruntime import RapidOCR
            _ocr_engine = RapidOCR()
            print("  OCR 引擎：rapidocr_onnxruntime 就绪")
        except Exception as e:
            print("  OCR 引擎不可用：", str(e)[:80])
            _ocr_engine = False
    return _ocr_engine


def page_text(page, pno):
    """返回 (文本, 状态)；状态 None=原生文本，'ocr'=OCR 出来，'need'=要 OCR 但没引擎。"""
    native = page.get_text()
    if len(native.strip()) >= OCR_MIN_CHARS:
        return native, None
    eng = ocr_engine()
    if not eng:
        return native, "need"
    import numpy as np
    pix = page.get_pixmap(dpi=200)
    img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
    if pix.n == 4:
        img = img[:, :, :3]
    res, _ = eng(img)
    txt = "\n".join(x[1] for x in res) if res else ""
    return f"[第{pno}页 · OCR]\n{txt}", "ocr"


def read_pdf_text(path):
    """整份 PDF 的文本 + OCR 页统计。"""
    doc = fitz.open(path)
    parts, ocr_pages, need_pages = [], 0, 0
    for i, pg in enumerate(doc, 1):
        t, st = page_text(pg, i)
        if st == "ocr":
            ocr_pages += 1
        elif st == "need":
            need_pages += 1
        parts.append(t)
    return "".join(parts), {"pages": doc.page_count, "ocr_pages": ocr_pages,
                            "need_ocr_pages": need_pages}


def pg_rows():
    c = psycopg2.connect(dbname="v5", user="postgres", host="127.0.0.1")
    cur = c.cursor()
    cur.execute("""select contract_id, customer_name, total_amount, sign_date,
                          start_date, expiry_date, type, scan_file from contract""")
    out = {r[0]: r for r in cur.fetchall()}
    c.close()
    return out


def clean(text):
    """去掉页眉页脚（'第 1 页 共 2 页'、'本页为电子归档扫描件…'）。"""
    lines = []
    for ln in text.splitlines():
        s = ln.strip()
        if re.match(r"^第\s*\d+\s*页\s*共\s*\d+\s*页$", s):
            continue
        if s == "本页为电子归档扫描件，与纸质原件具有同等效力":
            continue
        if not s:
            continue
        lines.append(ln)
    return "\n".join(lines)


def parse_contract(text, contract_id):
    party = re.search(r"甲方（委托方）：(.+)", text)
    party_b = re.search(r"乙方（受托方）：(.+)", text)
    amt = re.search(r"合同总金额：人民币\s*([\d,]+\.?\d*)\s*元", text)
    period = re.search(r"服务期限自\s*(\d{4}-\d{2}-\d{2})\s*起至\s*(\d{4}-\d{2}-\d{2})\s*止", text)
    sd = re.search(r"签署日期：(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日", text)
    sign = f"{sd.group(1)}-{int(sd.group(2)):02d}-{int(sd.group(3)):02d}" if sd else None
    return {
        "contract_id": contract_id,
        "party_a": party.group(1).strip() if party else None,
        "party_b": party_b.group(1).strip() if party_b else None,
        "amount": float(amt.group(1).replace(",", "")) if amt else None,
        "period_start": period.group(1) if period else None,
        "period_end": period.group(2) if period else None,
        "sign_date": sign,
    }


def reflow(body):
    """把 PDF 折行拼回句子：上一行没以句末标点结尾、下一行也不是新条款时，拼上。"""
    out = []
    for ln in body.splitlines():
        s = ln.strip()
        if not s:
            continue
        cont = (out and not re.search(r"[。；：！？]$", out[-1])
                and not re.match(r"^\d+(\.\d+)?\s", s) and not SEC_RE.match(s))
        if cont:
            out[-1] = out[-1] + s
        else:
            out.append(s)
    return "\n".join(out)


def split_sections(text):
    """按『第X条』切。返回 [(heading, body)]。"""
    hits = list(SEC_RE.finditer(text))
    if not hits:
        return [("正文", text)]
    out = []
    for i, m in enumerate(hits):
        start = m.end()
        end = hits[i + 1].start() if i + 1 < len(hits) else len(text)
        body = text[start:end].strip()
        # 末尾的 甲方（盖章）/乙方（盖章）不跟最后一条混在一起
        body = re.split(r"\n甲方（盖章）", body)[0].strip()
        out.append((m.group(0).strip(), reflow(body)))
    return out


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    rows = pg_rows()
    pdfs = sorted(CONTRACT_PDF_DIR.glob("*.pdf"))
    chunks = []
    stat = {"pdfs": len(pdfs), "matched": 0, "field_mismatch": [], "parse_missing": []}
    period_diff = 0

    for p in pdfs:
        raw, pinfo = read_pdf_text(p)
        stat.setdefault("ocr_pages", 0)
        stat.setdefault("need_ocr_pages", 0)
        stat["ocr_pages"] += pinfo["ocr_pages"]
        stat["need_ocr_pages"] += pinfo["need_ocr_pages"]
        text = clean(raw)
        m = re.search(r"合同编号：(HT-\d+)", text)
        cid = m.group(1) if m else None
        if not cid or cid not in rows:
            stat["parse_missing"].append(p.name)
            continue
        r = rows[cid]
        el = parse_contract(text, cid)
        # 比对：编号、甲方、金额、签署日
        probs = []
        if el["party_a"] != r[1]:
            probs.append(f"甲方 {el['party_a']} != {r[1]}")
        if el["amount"] is not None and abs(el["amount"] - float(r[2])) > 0.01:
            probs.append(f"金额 {el['amount']} != {r[2]}")
        if el["sign_date"] and el["sign_date"] != str(r[3]):
            probs.append(f"签署日 {el['sign_date']} != {r[3]}")
        if probs:
            stat["field_mismatch"].append({"contract_id": cid, "problems": probs})
        else:
            stat["matched"] += 1
        # 合同有效期(表) vs 服务期限(PDF) 是两回事，只记差异不判错
        if el["period_end"] and el["period_end"] != str(r[5]):
            period_diff += 1

        doc_id = f"contracts/{cid}"
        # 要素块
        elem = (f"合同 {cid}（{r[6]}）｜甲方：{el['party_a']}｜乙方：{el['party_b']}"
                f"｜合同总金额：{el['amount']:,.2f} 元｜签署日期：{el['sign_date']}"
                f"｜合同有效期：{r[4]} 至 {r[5]}｜服务期限：{el['period_start']} 至 {el['period_end']}")
        chunks.append({
            "chunk_id": f"{doc_id}#elem", "doc_id": doc_id, "chunk_type": "contract_elements",
            "heading": "合同要素", "text": elem, "source_file": str(p.relative_to(DATA)).replace("\\", "/"),
            "line_start": None, "line_end": None, "entities": [r[1], r[6]],
            "doc_date": str(r[3]), "doc_type": "contract",
        })
        # 每条一块
        for i, (h, body) in enumerate(split_sections(text)):
            if not body:
                continue
            chunks.append({
                "chunk_id": f"{doc_id}#s{i}", "doc_id": doc_id, "chunk_type": "contract_section",
                "heading": h, "text": body, "source_file": str(p.relative_to(DATA)).replace("\\", "/"),
                "line_start": None, "line_end": None, "entities": [r[1], r[6]],
                "doc_date": str(r[3]), "doc_type": "contract",
            })

    with open(OUT / "pdf_contracts.jsonl", "w", encoding="utf-8") as f:
        for c in chunks:
            f.write(json.dumps(c, ensure_ascii=False) + "\n")

    # 报告类 PDF：去重记录
    others = [p for p in DATA.rglob("*.pdf") if p.parent != CONTRACT_PDF_DIR]
    dedup = []
    for p in others:
        same = [q.name for q in p.parent.glob(p.stem + ".*") if q != p]
        dedup.append({"file": str(p.relative_to(DATA)).replace("\\", "/"),
                      "duplicate_of": same, "skipped": bool(same)})
    stat["report_pdfs"] = dedup
    stat["period_diff_count"] = period_diff
    stat["chunks"] = len(chunks)
    json.dump(stat, open(OUT / "pdf_report.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1)

    print(f"合同 PDF {len(pdfs)} 份，要素全对 {stat['matched']}，有差异 {len(stat['field_mismatch'])}，解析失败 {len(stat['parse_missing'])}")
    print(f"服务期限与合同有效期不同（两回事，不判错）{period_diff} 份")
    for x in stat["field_mismatch"][:5]:
        print("  ", x)
    print(f"切块 {len(chunks)} 个（要素块 {len(pdfs)} + 条款块 {len(chunks)-len(pdfs)}）")
    print("报告类 PDF：", [(d["file"].split("/")[-1], d["skipped"]) for d in dedup])


if __name__ == "__main__":
    sys.exit(main())
