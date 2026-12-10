# -*- coding: utf-8 -*-
"""V4 入口分流：一个文件进来，先判断它是什么形状，再决定走哪条通道。

V3 的入口只有一个假设——进来的都是 .md。pipeline.py 里 DOCS 指向 docs 目录，
newest() 也拿 `p.glob("*.md")` 判有没有新东西。所以 V3 只吃文本。

V4 的数据是「一堆什么都有」：xlsx / csv / json / pdf / log / mermaid。
它们不能都走抽取，也不能都走映射。这个文件只做一件事：**分堆，并说清为什么**。

四堆：

    table    xlsx / xlsm / csv / json（读得出表头或记录数组）
             → 映射通道（src_v4/mappers.py）。做之前先查有没有配映射：
               没配的表会被映射器跳过，所以这里就报出来。
    text     md / txt / mermaid / yaml / toml / sh / Dockerfile
             → 切块 → V3 抽取。语义在文字里，只能让模型读。
    log      .log
             → 也走抽取，但按行切：日志一行一条事件，按段落切会把时间戳和内容切开。
    pdf      先看有没有文字层
               pdf_text  有文字层 → 抽文本，之后跟 md 一样
               pdf_scan  没有文字层（图）→ 要 OCR，本轮报出来，不假装能吃
    unknown  认不出就报，不猜。猜错比报错难收拾。

用法：

    python src_v4/ingest.py                          # 扫 data/v4/raw，只出报告
    python src_v4/ingest.py --root E:\\raw\\raw        # 扫别处（参考数据）
    python src_v4/ingest.py --json data/v4/ingest_plan.json   # 把分堆结果落盘

不改动、不搬动任何原始文件。只读。
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import os
import sys
from dataclasses import dataclass, field, asdict

sys.stdout.reconfigure(errors="replace")

ROOT = r"E:\项目\1"
DEFAULT_ROOT = os.path.join(ROOT, "data", "v4", "raw")
MAP_DIR = os.path.join(ROOT, "src_v4", "mappings")

# 扩展名 → 通道。认不出的一律 unknown，靠内容再试一次。
TEXT_EXT = {".md", ".txt", ".mermaid", ".yaml", ".yml", ".toml", ".sh", ".ini", ".cfg", ".conf"}
TABLE_EXT = {".xlsx", ".xlsm", ".csv", ".json"}
LOG_EXT = {".log"}
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".webp"}

# PDF 里「这页算有文字」的门槛：平均每页这么多字以下，当扫描件。
# 20 是按经验定的：一页 12 号字正文通常 500-2000 字，封面也可能只有几十字，
# 但连续多页都不到 20 字，基本就是图。
PDF_CHARS_PER_PAGE = 20


@dataclass
class Item:
    path: str
    name: str
    ext: str
    kind: str                 # table / text / log / pdf_text / pdf_scan / image / unknown
    channel: str              # mapping / extract / ocr / reject
    why: str                  # 为什么这样分（要能被人复核）
    mapping: str = ""         # table 才用：命中的映射 key
    detail: dict = field(default_factory=dict)


def load_mapping_matches() -> list[tuple[str, str]]:
    """(key, match) 列表，用来判断一张表有没有配映射。"""
    out = []
    if not os.path.isdir(MAP_DIR):
        return out
    for f in sorted(os.listdir(MAP_DIR)):
        if not f.endswith(".json"):
            continue
        try:
            d = json.load(open(os.path.join(MAP_DIR, f), encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        for m in d.get("mappings", []):
            out.append((m.get("key", ""), m.get("match", "")))
    return out


def _read_text(path: str) -> str:
    raw = open(path, "rb").read()
    for enc in ("utf-8-sig", "utf-8", "gbk", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def probe_json(path: str) -> tuple[bool, dict]:
    """json 是表还是别的东西：能读出记录数组就是表。"""
    try:
        d = json.loads(_read_text(path))
    except json.JSONDecodeError as e:
        return False, {"error": f"不是合法 json：{e.lineno} 行 {e.msg}"}
    if isinstance(d, list):
        if d and isinstance(d[0], dict):
            return True, {"rows": len(d), "keys": list(d[0])[:8]}
        return False, {"error": "顶层是数组，但元素不是对象"}
    if isinstance(d, dict):
        for k in ("records", "items", "rows", "data", "stages", "positions", "list"):
            v = d.get(k)
            if isinstance(v, list) and (not v or isinstance(v[0], dict)):
                return True, {"rows": len(v), "array_key": k, "keys": list(v[0])[:8] if v else []}
        return False, {"error": "对象里没找到记录数组", "keys": list(d)[:8]}
    return False, {"error": f"顶层是 {type(d).__name__}"}


def probe_csv(path: str) -> tuple[bool, dict]:
    try:
        text = _read_text(path)
        rd = list(csv.reader(io.StringIO(text)))
    except OSError as e:
        return False, {"error": str(e)}
    if not rd:
        return False, {"error": "空文件"}
    widths = [len(r) for r in rd[:50]]
    if max(widths) < 2:
        return False, {"error": "只有一列，不像表", "rows": len(rd)}
    return True, {"rows": len(rd) - 1, "cols": rd[0][:10]}


def probe_xlsx(path: str) -> tuple[bool, dict]:
    try:
        import openpyxl
    except ImportError:
        return False, {"error": "没有 openpyxl（用 E:\\项目\\.venv 的 python）"}
    try:
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    except Exception as e:                      # noqa: BLE001 —— 坏文件也要报得出来
        return False, {"error": f"打不开：{e}"}
    sheets = []
    total_rows = 0
    for ws in wb.worksheets:
        it = ws.iter_rows(values_only=True)
        try:
            hdr = [str(h).strip() for h in next(it) if h is not None]
        except StopIteration:
            continue
        if len(hdr) >= 2:
            n = sum(1 for r in it if any(v not in (None, "") for v in r))
            total_rows += n
            sheets.append({"sheet": ws.title, "rows": n, "cols": hdr[:10]})
    if not sheets:
        return False, {"error": "没有一张表有≥2列的表头"}
    return True, {"sheets": sheets, "rows": total_rows}


def probe_pdf(path: str) -> Item:
    try:
        import pymupdf
    except ImportError:
        try:
            import fitz as pymupdf   # 旧名字，PyMuPDF 还留着
        except ImportError:
            return Item(path, os.path.basename(path), ".pdf", "unknown", "reject",
                        "没有 pymupdf，读都不读就判它是什么，那叫猜")
    try:
        doc = pymupdf.open(path)
    except Exception as e:                      # noqa: BLE001
        return Item(path, os.path.basename(path), ".pdf", "unknown", "reject", f"打不开：{e}")
    pages = len(doc)
    per_page_chars = []
    imgs = 0
    for page in doc:
        per_page_chars.append(len(page.get_text("text").strip()))
        imgs += len(page.get_images(full=True))
    doc.close()
    chars = sum(per_page_chars)
    per = chars / pages if pages else 0
    # 逐页判，不按整份平均：一份 PDF 里可以有「前两页是图、后面是文字」，
    # 平均下来会把它判成一种，另一部分就静默丢了（12-10 发现的坑）。
    empty = [i + 1 for i, n in enumerate(per_page_chars) if n < PDF_CHARS_PER_PAGE]
    detail = {"pages": pages, "chars": chars, "chars_per_page": round(per, 1),
              "images": imgs, "pages_without_text": empty,
              "per_page_chars": per_page_chars[:60]}
    if not empty:
        return Item(path, os.path.basename(path), ".pdf", "pdf_text", "extract",
                    f"有文字层：{pages} 页 / {chars} 字（{per:.0f} 字每页）", detail=detail)
    if len(empty) == pages:
        return Item(path, os.path.basename(path), ".pdf", "pdf_scan", "ocr",
                    f"没有文字层：{pages} 页只有 {chars} 字，图上 {imgs} 张 → 要 OCR", detail=detail)
    return Item(path, os.path.basename(path), ".pdf", "pdf_mixed", "extract+ocr",
                f"混合：{pages} 页里第 {empty} 页没有文字层，其余有 → 有字的抽、没字的等 OCR",
                detail=detail)


def classify(path: str, mappings: list[tuple[str, str]]) -> Item:
    name = os.path.basename(path)
    ext = os.path.splitext(name)[1].lower()

    if ext == ".pdf":
        return probe_pdf(path)

    if ext in TABLE_EXT:
        if ext == ".csv":
            ok, d = probe_csv(path)
        elif ext == ".json":
            ok, d = probe_json(path)
        else:
            ok, d = probe_xlsx(path)
        if not ok:
            return Item(path, name, ext, "unknown", "reject",
                        d.get("error", "读不出表"), detail=d)
        hit = next((k for k, m in mappings if m and m in name), "")
        if hit:
            return Item(path, name, ext, "table", "mapping",
                        f"表：{d.get('rows', '?')} 行", mapping=hit, detail=d)
        return Item(path, name, ext, "table", "mapping",
                    "表，但没配映射——映射器会跳过它，得补一条", detail=d)

    if ext in LOG_EXT:
        lines = _read_text(path).count("\n") + 1
        return Item(path, name, ext, "log", "extract",
                    f"日志 {lines} 行，按行切（按段落切会把时间戳和内容拆开）",
                    detail={"lines": lines})

    if ext in TEXT_EXT:
        n = len(_read_text(path))
        return Item(path, name, ext, "text", "extract", f"文本 {n} 字",
                    detail={"chars": n})

    if ext in IMAGE_EXT:
        return Item(path, name, ext, "image", "ocr", "图片，要 OCR 才能读")

    return Item(path, name, ext, "unknown", "reject",
                f"不认识的扩展名 {ext or '(无)'}——不猜")


def scan(root: str) -> list[Item]:
    mappings = load_mapping_matches()
    items = []
    for dirpath, _dirs, names in os.walk(root):
        for n in sorted(names):
            items.append(classify(os.path.join(dirpath, n), mappings))
    return items


def report(items: list[Item], root: str) -> int:
    print(f"扫了 {root}")
    print(f"共 {len(items)} 个文件\n")

    order = ["table", "text", "log", "pdf_text", "pdf_mixed", "pdf_scan", "image", "unknown"]
    by: dict[str, list[Item]] = {}
    for it in items:
        by.setdefault(it.kind, []).append(it)

    print(f"{'种类':10s} {'个数':>4s}  通道")
    for k in order:
        if k in by:
            ch = sorted({i.channel for i in by[k]})
            print(f"  {k:10s} {len(by[k]):3d}   {'/'.join(ch)}")

    for k in order:
        if k not in by:
            continue
        print(f"\n—— {k} ——")
        for it in by[k]:
            tail = f"  → [{it.mapping}]" if it.mapping else ""
            print(f"  {it.name:34s} {it.why}{tail}")

    no_map = [i for i in by.get("table", []) if not i.mapping]
    if no_map:
        print(f"\n⚠ {len(no_map)} 张表没配映射，会被映射器跳过：")
        for i in no_map:
            print(f"    {i.name}")
    bad = by.get("unknown", [])
    if bad:
        print(f"\n⚠ {len(bad)} 个文件认不出，没有硬塞进任何通道：")
        for i in bad:
            print(f"    {i.name}  {i.why}")
    scan_ = by.get("pdf_scan", []) + by.get("image", [])         + [i for i in by.get("pdf_mixed", []) if i.detail.get("pages_without_text")]
    if scan_:
        print(f"\n⚠ {len(scan_)} 个要 OCR（本轮只报，不吃）：")
        for i in scan_:
            print(f"    {i.name}")
    return 0 if not bad else 1


def extract_pdf_text(path: str) -> tuple[str, dict]:
    """把 PDF 里有文字的那几页抽成纯文本。没文字的页报出来，不装作抽到了。

    用 pdfplumber 抽正文：版面分析比 pymupdf 细，表格能拆出来。
    但表格只报数、不改形状——「PDF 里的表」是另一道题，先不在这里解决。
    """
    try:
        import pdfplumber
    except ImportError:
        raise SystemExit("没有 pdfplumber：pip install pdfplumber")
    out = []
    tables = 0
    empty_pages = []
    with pdfplumber.open(path) as pdf:
        for i, page in enumerate(pdf.pages, start=1):
            t = page.extract_text() or ""
            if not t.strip():
                empty_pages.append(i)      # 这一页是图，抽不到字——要说出来
            out.append(t)
            try:
                tables += len(page.extract_tables())
            except Exception:        # noqa: BLE001 —— 抽表失败不该连累正文
                pass
    return "\n\n".join(s for s in out if s.strip()), {"tables": tables, "empty_pages": empty_pages}


def run_extract_pdf(items: list[Item], dest: str) -> int:
    """pdf_text → data/v4/text/*.txt，之后跟 md 一样进切块和抽取。"""
    import re
    targets = [i for i in items if i.kind in ("pdf_text", "pdf_mixed")]
    if not targets:
        print("没有 pdf_text 类的文件，不用抽。")
        return 0
    os.makedirs(dest, exist_ok=True)
    ok = 0
    for it in targets:
        try:
            text, info = extract_pdf_text(it.path)
        except SystemExit:
            raise
        except Exception as e:       # noqa: BLE001
            print(f"  ✗ {it.name}: 抽失败 {e}")
            continue
        if not text.strip():
            print(f"  ✗ {it.name}: 抽出来是空的（文字层会不会是假的？）")
            continue
        stem = re.sub(r"\.pdf$", "", it.name, flags=re.I)
        dst = os.path.join(dest, stem + ".txt")
        with open(dst, "w", encoding="utf-8") as f:
            f.write(text)
        note = ""
        if info["tables"]:
            note += f"，{info['tables']} 张表（只记数，不改形状）"
        if info["empty_pages"]:
            note += f"，第 {info['empty_pages']} 页没有文字层（要 OCR，这批没吃）"
        print(f"  ✓ {it.name} → {os.path.basename(dst)}  {len(text)} 字{note}")
        ok += 1
    print(f"\n抽了 {ok}/{len(targets)} 份 → {dest}")
    return 0 if ok == len(targets) else 1


def main() -> int:
    ap = argparse.ArgumentParser(description="V4 入口分流：文件 → 通道")
    ap.add_argument("--root", default=DEFAULT_ROOT)
    ap.add_argument("--json", help="把分堆结果写成 json")
    ap.add_argument("--extract-pdf", metavar="DIR",
                    help="把 pdf_text 类的文件抽成 txt 放到这个目录（之后跟 md 一样处理）")
    a = ap.parse_args()

    if not os.path.isdir(a.root):
        print(f"目录不存在：{a.root}")
        return 2
    items = scan(a.root)
    code = report(items, a.root)

    if a.extract_pdf:
        print("\n—— 抽 PDF 文本 ——")
        code = max(code, run_extract_pdf(items, a.extract_pdf))

    if a.json:
        os.makedirs(os.path.dirname(os.path.abspath(a.json)), exist_ok=True)
        payload = {
            "root": a.root,
            "total": len(items),
            "counts": {k: len(v) for k, v in
                       ((k, [i for i in items if i.kind == k]) for k in
                        {i.kind for i in items})},
            "items": [asdict(i) for i in items],
        }
        with open(a.json, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        print(f"\n分堆结果写入 {a.json}")
    return code


if __name__ == "__main__":
    sys.exit(main())
