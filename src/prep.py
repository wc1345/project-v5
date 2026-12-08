"""把抓下来的 markdown 洗干净切成块。

洗掉的东西：
  - 顶部 provider 切换行（[OpenAI](...provider=openai)[Claude](...)）
  - 标题后面的锚点 [#](#introduction)
  - HTML 注释、纯链接行（整行只有一个链接的）
  - 表格：单独摘出来，正文里用一个占位符替掉，避免表格把块撑爆

切块规则：
  - 按 ## 切；单块超过 MAX_CHARS 就按 ### 再切一次
  - 短于 MIN_CHARS 的并到前一块
  - 块保留来源 slug 和标题路径，供后面挂 evidence
"""
from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MD_DIR = ROOT / "data" / "raw" / "md"
OUT = ROOT / "data" / "processed" / "chunks.jsonl"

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
    """把表格摘出来。连着几行 |...| 算一张表。"""
    lines = text.split("\n")
    body: list[str] = []
    tables: list[str] = []
    buf: list[str] = []
    for line in lines:
        if TABLE_ROW_RE.match(line):
            buf.append(line)
            continue
        if buf:
            tables.append("\n".join(buf))
            buf = []
        body.append(line)
    if buf:
        tables.append("\n".join(buf))
    out = "\n".join(body)
    if tables:
        out += f"\n\n[tables: {len(tables)}]"
    return out, tables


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
                    "slug": slug,
                    "url": meta.get("url", ""),
                    "section": title,
                    "text": piece,
                    "tables": len(tables),
                }
            )

    # 合并过短的块
    merged: list[dict] = []
    for c in chunks:
        if merged and len(c["text"]) < MIN_CHARS and merged[-1]["section"] == c["section"]:
            merged[-1]["text"] += "\n\n" + c["text"]
            merged[-1]["tables"] += c["tables"]
        else:
            merged.append(c)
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
