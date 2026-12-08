"""把公司文档洗干净切成块（V3）。

从 V2 的 src/prep.py 改过来的，只动三处，其余逻辑原样：
  1. 路径换成 data/company/docs → data/v3/chunks.jsonl
  2. **表格不摘了**。V2 摘表是因为网页表格会把块撑爆；这份数据里表格就是规格
     （SLA、水位线、限流），摘掉等于把事实丢了。
  3. 块上多记 docId / owner / updated / chunk_id —— V3 要能增量，没有 id 就只能全量重建。

切块规则没变：按 ## 切；超 MAX_CHARS 按 ### 再切；短的并回前一块。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MD_DIR = ROOT / "data" / "company" / "docs"
OUT = ROOT / "data" / "v3" / "chunks.jsonl"

MAX_CHARS = 1400
MIN_CHARS = 260

PROVIDER_RE = re.compile(r"^.*provider=(openai|anthropic|gemini|kimi).*$", re.M)
ANCHOR_RE = re.compile(r"\[#\]\(#[^)]*\)")
HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.S)
LINK_ONLY_RE = re.compile(r"^\s*\[[^\]]+\]\([^)]+\)\s*$", re.M)
TABLE_ROW_RE = re.compile(r"^\s*\|.*\|\s*$")
MULTI_NL_RE = re.compile(r"\n{3,}")


def clean(text: str) -> str:
    text = HTML_COMMENT_RE.sub("", text)
    text = PROVIDER_RE.sub("", text)
    text = ANCHOR_RE.sub("", text)
    text = LINK_ONLY_RE.sub("", text)
    text = MULTI_NL_RE.sub("\n\n", text)
    return text.strip()


def split_off_tables(text: str) -> tuple[str, list[str]]:
    """V3 改：表格留着，只数张数。

    V2 是把表格摘出来换成 [tables: N]，因为网页上的表格能把块撑到几千字。
    这份数据里表格本身就是事实（SLA 500ms、水位 85%、上下文 32k），摘掉就没了。
    """
    tables: list[str] = []
    prev = False
    for line in text.split("\n"):
        is_row = bool(TABLE_ROW_RE.match(line))
        if is_row and not prev:
            tables.append("")
        prev = is_row
    return text, tables


def frontmatter(text: str) -> tuple[dict, str]:
    if not text.startswith("---"):
        return {}, text
    parts = text.split("---", 2)
    if len(parts) < 3:
        return {}, text
    meta = {}
    for line in parts[1].strip().split("\n"):
        if ":" in line:
            k, v = line.split(":", 1)
            meta[k.strip()] = v.strip()
    return meta, parts[2].strip()


def chunk_file(path: Path) -> list[dict]:
    raw = path.read_text(encoding="utf-8")
    meta, body = frontmatter(raw)
    slug = path.stem
    body = clean(body)

    # 评论区是网页插件，不是文档内容，整段切掉
    body = re.split(r"^##\s*Comments?\s*\d*\s*$", body, maxsplit=1, flags=re.M)[0]

    # 先按 ## 切
    sections: list[tuple[str, str]] = []
    cur_title = meta.get("title", slug)
    cur: list[str] = []
    for line in body.split("\n"):
        if re.match(r"^##\s+", line):
            if cur:
                sections.append((cur_title, "\n".join(cur).strip()))
            cur_title = re.sub(r"^##\s+", "", line).strip()
            cur = []
        else:
            cur.append(line)
    if cur:
        sections.append((cur_title, "\n".join(cur).strip()))

    chunks: list[dict] = []
    for title, text in sections:
        text, tables = split_off_tables(text)
        text = MULTI_NL_RE.sub("\n\n", text).strip()
        if not text:
            continue
        pieces = [text]
        if len(text) > MAX_CHARS:
            # 按 ### 再切一层
            subs: list[str] = []
            buf: list[str] = []
            for line in text.split("\n"):
                if re.match(r"^###\s+", line) and buf:
                    subs.append("\n".join(buf).strip())
                    buf = [line]
                else:
                    buf.append(line)
            if buf:
                subs.append("\n".join(buf).strip())
            pieces = [s for s in subs if s]

        # 还超长的（没有小标题、纯代码或长段落），按空行硬切
        hard: list[str] = []
        for piece in pieces:
            if len(piece) <= MAX_CHARS * 1.3:
                hard.append(piece)
                continue
            buf = ""
            for para in piece.split("\n\n"):
                if buf and len(buf) + len(para) > MAX_CHARS:
                    hard.append(buf.strip())
                    buf = para
                else:
                    buf = f"{buf}\n\n{para}" if buf else para
            if buf.strip():
                hard.append(buf.strip())
        pieces = hard

        for piece in pieces:
            if len(piece) < 40:
                continue
            chunks.append(
                {
                    "docId": slug,
                    "owner": meta.get("owner", ""),
                    "updated": meta.get("updated", ""),
                    "status": meta.get("status", ""),
                    "url": meta.get("url", ""),
                    "section": title,
                    "text": piece,
                    "tables": len(tables),
                }
            )

    # 合并过短的块
    # V3 改：合短块的规矩放宽了一档。
    # V2 只在同一节里合（网页文档一节动辄上千字）；这份文档整份才八九百字，
    # 一节常常只有一两句，按节切完一半的块不到 150 字，抽关系时上下文不够。
    # 所以同文档内、隔着一节也合，节名用「／」串起来，定位还在。
    MERGE_BELOW = 120
    merged: list[dict] = []
    for c in chunks:
        if merged and len(c["text"]) < MERGE_BELOW:
            prev = merged[-1]
            prev["text"] += "\n\n" + c["text"]
            prev["tables"] += c["tables"]
            if prev["section"] != c["section"]:
                prev["section"] = f"{prev['section']} ／ {c['section']}"
        else:
            merged.append(c)
    for i, c in enumerate(merged, 1):
        c["chunk_id"] = f"{slug}#{i}"
    return merged


def main() -> None:
    files = sorted(MD_DIR.glob("*.md"))
    all_chunks: list[dict] = []
    for f in files:
        cs = chunk_file(f)
        all_chunks.extend(cs)

    OUT.parent.mkdir(parents=True, exist_ok=True)
    with OUT.open("w", encoding="utf-8") as fh:
        for c in all_chunks:
            fh.write(json.dumps(c, ensure_ascii=False) + "\n")

    total = sum(len(c["text"]) for c in all_chunks)
    print(f"页 {len(files)} → 块 {len(all_chunks)}，总字符 {total}")
    print(f"平均块长 {total // max(len(all_chunks), 1)}")
    print(f"输出 {OUT}")


if __name__ == "__main__":
    main()
