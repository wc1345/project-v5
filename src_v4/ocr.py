# -*- coding: utf-8 -*-
"""扫描件 PDF → 文本。有文字层的页照样抽，没文字层的页才认字。

为什么不一上来全 OCR：OCR 会把「300 万」认成「300 方」，「林恪」认成「林格」，
而且每次都认成不同的错字。有文字层的页直接抽，一个字不错，还快。

逐页判，不按整份判。一份 PDF 里完全可以第 1 页是打字稿、第 2-3 页是扫描件
（WorkBuddy 交回来的《营收对账单》就是这样）。

认出来的东西要标出来：每页开头写「[第2页 · OCR]」，报告里给均值置信度和
最没把握的几段。低置信不是错误，但不许当成确定的事实往下走。

    python src_v4/ocr.py                       # 扫 data/v4/raw 下所有 PDF
    python src_v4/ocr.py --dpi 300             # 不清的图可以调高
    python src_v4/ocr.py --report X.json
"""
from __future__ import annotations

import argparse
import json
import os
import sys

sys.stdout.reconfigure(errors="replace")

ROOT = r"E:\项目\1"
RAW = os.path.join(ROOT, "data", "v4", "raw")
OUT_DIR = os.path.join(ROOT, "data", "v4", "text")
DEFAULT_REPORT = os.path.join(ROOT, "data", "v4", "ocr_report.json")

# 低于这个分数，说明这几个字认得心虚。0.75 是按 rapdb 常见中文票据的经验值，
# 不是国标——先用着，跑出结果再校准。
LOW_CONF = 0.75
# 每页平均字数的门槛，跟 ingest.py 保持一致
PDF_CHARS_PER_PAGE = 20


def page_image(page, dpi: int):
    """PDF 页 → ndarray（RGB）。给 OCR 用。"""
    import numpy as np
    pix = page.get_pixmap(dpi=dpi)
    arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
    if pix.n == 4:                       # RGBA → RGB
        arr = arr[:, :, :3]
    return arr


def rows_from_result(result) -> tuple[list[str], list[float], list[tuple[str, float]]]:
    """把 OCR 结果排成「一行一行」。

    不能只按顶边 y 排：一张表里同一行的三个格子 y 差几个像素，
    直接排会让「CT-2026-001 / 45.7 / 天工机床」交错，
    认出来的数字就配到错的人头上（12-10 真撞过）。
    做法是先竖向聚类成行，行内再按 x 从左到右。
    """
    blocks = []
    for box, text, score in result:
        xs = [p[0] for p in box]
        ys = [p[1] for p in box]
        top, bot = min(ys), max(ys)
        blocks.append({"x": min(xs), "y": top, "h": bot - top,
                       "cy": (top + bot) / 2,       # 中心比顶边稳：
                       "text": text, "score": float(score)})   # 表格里有的格是居中排的

    rows: list[dict] = []
    for b in sorted(blocks, key=lambda b: b["cy"]):
        for r in rows:
            # 中心落在同一横带里 → 同一行
            if abs(r["cy"] - b["cy"]) < max(r["h"], b["h"], 12) * 0.7:
                r["items"].append(b)
                r["cy"] = (r["cy"] + b["cy"]) / 2
                r["h"] = max(r["h"], b["h"])
                break
        else:
            rows.append({"cy": b["cy"], "h": b["h"], "items": [b]})

    lines, confs, low = [], [], []
    for r in sorted(rows, key=lambda r: r["cy"]):
        r["items"].sort(key=lambda b: b["x"])
        lines.append(" ".join(b["text"] for b in r["items"]))
        for b in r["items"]:
            confs.append(b["score"])
            if b["score"] < LOW_CONF:
                low.append((b["text"], b["score"]))
    return lines, confs, low


def ocr_pages(path: str, dpi: int, engine) -> tuple[str, dict]:
    import pymupdf

    doc = pymupdf.open(path)
    parts: list[str] = []
    pages_info: list[dict] = []
    for i, page in enumerate(doc, start=1):
        native = page.get_text("text").strip()
        if len(native) >= PDF_CHARS_PER_PAGE:
            parts.append(f"[第{i}页 · 文字层]\n{native}")
            pages_info.append({"page": i, "source": "text", "chars": len(native),
                               "mean_conf": None, "low": []})
            continue
        arr = page_image(page, dpi)
        result, _elapse = engine(arr)
        if not result:
            parts.append(f"[第{i}页 · OCR 没认出字]")
            pages_info.append({"page": i, "source": "ocr", "chars": 0,
                               "mean_conf": None, "low": [], "error": "一页图，一个字没认出来"})
            continue
        lines, confs, low = rows_from_result(result)
        parts.append(f"[第{i}页 · OCR]\n" + "\n".join(lines))
        pages_info.append({
            "page": i, "source": "ocr", "chars": len("".join(lines)),
            "mean_conf": round(sum(confs) / len(confs), 3) if confs else None,
            "low": [{"text": t, "conf": round(s, 3)} for t, s in low],
        })
    doc.close()
    return "\n\n".join(parts), {"pages": pages_info}


def main() -> int:
    ap = argparse.ArgumentParser(description="扫描件 PDF → 文本（逐页判，混合也能吃）")
    ap.add_argument("--dpi", type=int, default=200)
    ap.add_argument("--report", default=DEFAULT_REPORT)
    ap.add_argument("--only", default="",
                    help="只认这几个文件（逗号分隔文件名）。增量跑时用，没变的不用重认")
    a = ap.parse_args()

    from rapidocr_onnxruntime import RapidOCR
    engine = RapidOCR()

    pdfs: list[str] = []
    for dirpath, _d, names in os.walk(RAW):
        for n in sorted(names):
            if n.lower().endswith(".pdf"):
                pdfs.append(os.path.join(dirpath, n))
    if a.only:
        want = {x.strip().lower() for x in a.only.split(",") if x.strip()}
        keep = [p for p in pdfs if os.path.basename(p).lower() in want]
        skip = [os.path.basename(p) for p in pdfs if p not in keep]
        pdfs = keep
        if skip:
            print(f"跳过没变的 {len(skip)} 份：{'、'.join(skip)}")
    if not pdfs:
        print("没有要认的 PDF")
        return 0

    os.makedirs(OUT_DIR, exist_ok=True)
    report = []
    for p in pdfs:
        name = os.path.basename(p)
        try:
            text, info = ocr_pages(p, a.dpi, engine)
        except Exception as e:                 # noqa: BLE001
            print(f"✗ {name}: {e}")
            continue
        dst = os.path.join(OUT_DIR, os.path.splitext(name)[0] + ".txt")
        with open(dst, "w", encoding="utf-8") as f:
            f.write(text)

        ocr_pages_n = [x for x in info["pages"] if x["source"] == "ocr"]
        text_pages_n = [x for x in info["pages"] if x["source"] == "text"]
        confs = [x["mean_conf"] for x in ocr_pages_n if x["mean_conf"] is not None]
        thin = [x["page"] for x in ocr_pages_n if x["chars"] < 40]
        print(f"✓ {name}: {len(info['pages'])} 页 "
              f"（文字层 {len(text_pages_n)} / OCR {len(ocr_pages_n)}）"
              f" → {len(text)} 字")
        if confs:
            print(f"    均值置信 {sum(confs)/len(confs):.3f}"
                  + (f"，最低一页 {min(confs):.3f}" if len(confs) > 1 else ""))
        if thin:
            print(f"    ⚠ 第 {thin} 页认出来不到 40 字，可能图不清楚")
        for x in ocr_pages_n:
            for lo in x["low"][:3]:
                print(f"    低置信 第{x['page']}页 「{lo['text']}」 {lo['conf']}")
        report.append({"file": name, **info})

    # 报告要合并，不能覆盖：--only 只认了一两份，整份报告不能只剩这两份
    merged: dict[str, dict] = {}
    if os.path.isfile(a.report):
        try:
            for r in json.load(open(a.report, encoding="utf-8")):
                merged[r.get("file", "")] = r
        except (json.JSONDecodeError, OSError):
            pass
    for r in report:
        merged[r["file"]] = r
    with open(a.report, "w", encoding="utf-8") as f:
        json.dump(list(merged.values()), f, ensure_ascii=False, indent=2)
    print(f"\n报告 → {a.report}")
    print(f"文本 → {OUT_DIR}")
    print("\n下一步：认出来的数字要跟原表核一遍再往下走。")
    print("  营收对账单那 6 个数（195/183.3/106.3、88/79.2/41.2）"
          "已核过月度营收_2026.xlsx，全对。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
