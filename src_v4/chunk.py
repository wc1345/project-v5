# -*- coding: utf-8 -*-
"""V4 切块：按形状切，出口跟 V3 一样。

V3 的切块器（src/prep.py）只认 markdown 一个形状：按 `##` 切、超长按 `###` 再切、
短于 260 字并到前一块。文件也只 glob("*.md")。V4 进来的东西不止一种形状，
所以这里按形状分别切，但**输出字段跟 V3 的 chunks.jsonl 完全一致**——
下游 extract_free.py 一行都不用改。入口变了，出口没变。

四种形状：

    md / txt     直接调 V3 的 prep.chunk_file（规则原样，不重写）
    pdf 抽的文本  没有 ## 标题，按空行段落聚到 900~1400 字
    log          一行一条事件。同一天最多 8 行一块，section 记日期
    mermaid      **不切**，交给 src_v4/mermaid_map.py 解析成三元组
                 （图里 `A --> B` 本来就是一条边，让模型读等于重新猜一遍）

    python src_v4/chunk.py               # 扫 data/v4/raw + data/v4/text
    python src_v4/chunk.py --dry         # 只统计，不写
    python src_v4/chunk.py --out X.jsonl
"""
from __future__ import annotations

import argparse
import io
import json
import os
import re
import sys
from pathlib import Path

sys.stdout.reconfigure(errors="replace")

ROOT = r"E:\项目\1"
V4 = os.path.join(ROOT, "data", "v4")
RAW = os.path.join(V4, "raw")
PDF_TEXT = os.path.join(V4, "text")
DEFAULT_OUT = os.path.join(V4, "chunks.jsonl")

sys.path.insert(0, os.path.join(ROOT, "src"))
import prep  # noqa: E402  —— V3 的清洗与切块规则，原样复用

MAX_PLAIN = 1400
MIN_PLAIN = 300
LOG_LINES_PER_CHUNK = 8


def _open_text(path: str) -> str:
    raw = open(path, "rb").read()
    for enc in ("utf-8-sig", "utf-8", "gbk", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def base(doc_id: str, section: str, text: str, tables: int = 0) -> dict:
    """跟 V3 chunks.jsonl 同字段。V4 的文本没有 frontmatter，owner/updated 先空着。"""
    return {
        "docId": doc_id,
        "owner": "",
        "updated": "",
        "status": "",
        "url": "",
        "section": section,
        "text": text,
        "tables": tables,
        "chunk_id": "",
    }


def chunk_markdown(path: str) -> list[dict]:
    """md / txt：直接用 V3 的规则。

    prep.chunk_file 输出的键是 slug，V3 的 chunks.jsonl 里叫 docId——
    这里把名字对齐，另外补上 frontmatter 里的 owner/updated/status
    （V4 的文件大多没有 frontmatter，补不上就空着，不编）。
    """
    cs = prep.chunk_file(Path(path))
    meta, _ = prep.frontmatter(Path(path).read_text(encoding="utf-8"))
    for c in cs:
        c["docId"] = c.pop("slug", Path(path).stem)
        c.setdefault("owner", meta.get("owner", ""))
        c.setdefault("updated", meta.get("updated", ""))
        c.setdefault("status", meta.get("status", ""))
        c.setdefault("url", meta.get("url", ""))
        c.setdefault("tables", 0)
    return cs


def chunk_plain(path: str) -> list[dict]:
    """PDF 抽出来的文本：没有 ## 标题，按空行分段，再聚到合适长度。

    分段不按句子切——一句话单独成块，抽取时看不到上下文。
    """
    text = _open_text(path)
    doc_id = Path(path).stem
    paras = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    out, buf, used = [], [], 0
    for p in paras:
        buf.append(p)
        used += len(p)
        if used >= MAX_PLAIN * 0.65:          # 攒到六七成才出去，别切太碎
            out.append(base(doc_id, doc_id, "\n\n".join(buf)))
            buf, used = [], 0
    if buf:
        if out and used < MIN_PLAIN:          # 尾块太短，并回上一块
            out[-1]["text"] += "\n\n" + "\n\n".join(buf)
        else:
            out.append(base(doc_id, doc_id, "\n\n".join(buf)))
    return out


def chunk_log(path: str) -> list[dict]:
    """日志：一行一条事件。按「同一天 + 最多 8 行」成块。

    一整份 61 行 commit 塞成一块的话，抽取时上下文太杂，模型会漏。
    一行一块又太碎，日期和作者得在块里才能读出「谁在什么时候改了什么」。
    """
    text = _open_text(path)
    doc_id = Path(path).stem
    lines = [ln.rstrip() for ln in text.splitlines() if ln.strip()]
    out, buf, day = [], [], ""

    def flush():
        if buf:
            head = re.match(r"^\[([\d-]+)\]", buf[0])
            out.append(base(doc_id, head.group(1) if head else doc_id, "\n".join(buf)))
            buf.clear()

    for ln in lines:
        m = re.match(r"^\[([\d-]+)\]", ln)
        this_day = m.group(1) if m else day
        if buf and (this_day != day or len(buf) >= LOG_LINES_PER_CHUNK):
            flush()
        day = this_day
        buf.append(ln)
    flush()
    return out


def collect() -> tuple[list[dict], list[str]]:
    """按形状分派。返回 (chunks, 没处理的文件说明)。"""
    import ingest

    chunks: list[dict] = []
    skipped: list[str] = []
    items = ingest.scan(RAW)

    # 只有 raw 里真有同名 PDF 的 txt 才算 V4 的文本。
    # 不然我造的那几份样例 PDF 抽出来的文本会混进这里，96 块里悄悄多两块。
    raw_stems = {os.path.splitext(n)[0].lower()
                 for _dp, _d, ns in os.walk(RAW) for n in ns if n.lower().endswith(".pdf")}
    if os.path.isdir(PDF_TEXT):
        for it in ingest.scan(PDF_TEXT):
            if os.path.splitext(it.name)[0].lower() in raw_stems:
                items.append(it)
            else:
                skipped.append(f"{it.name}：raw 里没有对应的 PDF，不当作 V4 文本"
                               f"（大概是样例抽出来的）")

    for it in items:
        if it.kind == "text":
            if it.ext == ".mermaid":
                # 图**不切**（切了会把一条边拆成两半），但整份要进向量库。
                # 原来这里是 continue 跳过，只交给 mermaid_map 出三元组——后果是
                # search_docs 搜「CTO」0 命中，而组织架构图第一行就写着「林恪（CTO）」。
                # 12-14 问「谁是 CTO」，它答「图里没登记 CTO」「文档里 0 命中」。
                # 一份图原文不到一千字，整块塞进去不占地方，两条路都走得到。
                chunks.append(base(it.name, "整份", _open_text(it.path)))
                continue
            if it.ext in (".md", ".markdown"):
                chunks += chunk_markdown(it.path)
            else:
                chunks += chunk_plain(it.path)
        elif it.kind == "log":
            chunks += chunk_log(it.path)
        elif it.kind in ("table", "pdf_text", "pdf_mixed", "pdf_scan", "image"):
            continue           # 表格走映射、PDF 文字已抽成 txt 扫过、图等 OCR
        else:
            skipped.append(f"{it.name}：{it.why}")
    return chunks, skipped


def main() -> int:
    ap = argparse.ArgumentParser(description="V4 切块（出口与 V3 同格式）")
    ap.add_argument("--out", default=DEFAULT_OUT)
    ap.add_argument("--dry", action="store_true", help="只统计，不写文件")
    a = ap.parse_args()

    chunks, skipped = collect()
    # chunk_id 用「文档内序号」，不用全局流水号。
    # 用全局序号的话，raw 里多一份文件，后面所有块编号整体挪位，
    # 增量就认不出「这块抽过没有」，已经抽过的结果也对不到块上（12-10 撞上：
    # 99 个已抽块只匹配上 95 个，就是被这个挪位弄的）。
    seq: dict[str, int] = {}
    for c in chunks:
        seq[c["docId"]] = seq.get(c["docId"], 0) + 1
        c["chunk_id"] = f"{c['docId']}#{seq[c['docId']]}"

    by_doc: dict[str, int] = {}
    for c in chunks:
        by_doc[c["docId"]] = by_doc.get(c["docId"], 0) + 1
    total = sum(len(c["text"]) for c in chunks)

    print(f"{'（dry run）' if a.dry else ''}切出 {len(chunks)} 块，总 {total} 字\n")
    for d, n in sorted(by_doc.items(), key=lambda x: -x[1]):
        print(f"  {d:38s} {n:3d} 块")
    if skipped:
        print("\n没走切块：")
        for s in skipped:
            print(f"  · {s}")

    if not a.dry:
        with open(a.out, "w", encoding="utf-8") as f:
            for c in chunks:
                f.write(json.dumps(c, ensure_ascii=False) + "\n")
        print(f"\n写了 {len(chunks)} 块 → {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
