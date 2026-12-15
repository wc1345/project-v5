# -*- coding: utf-8 -*-
"""阶段 3：md 文档切块（小节块 + 文档摘要块）。

输入：D:\\模拟数据\\新数据\\N0_叙事层\\**\\*.md（71 篇）+ 叙事索引.yaml
输出：data/v5/chunks/md_chunks.jsonl

每块带证据锚点：source_file + 起止行号 + 字符区间。
每块带挂接的 entities（来自叙事索引 sections[].entities），后面连图用。
"""
import json
import re
import sys
from collections import Counter
from pathlib import Path

import yaml

DATA = Path(r"D:\模拟数据\新数据")
ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "v5" / "chunks"
MAX_LEN = 800
MIN_LEN = 80


def parse_md(text):
    """按 H2/H3 切；返回 [(heading, body_text, start_line, end_line)]。"""
    lines = text.splitlines()
    secs = []
    cur = {"heading": "__front__", "lines": [], "start": 1}
    for i, ln in enumerate(lines, 1):
        if re.match(r"^#{1,3}\s+", ln):
            if cur["lines"]:
                secs.append((cur["heading"], "\n".join(cur["lines"]).strip(), cur["start"], i - 1))
            cur = {"heading": ln.lstrip("# ").strip(), "lines": [], "start": i}
        else:
            cur["lines"].append(ln)
    if cur["lines"]:
        secs.append((cur["heading"], "\n".join(cur["lines"]).strip(), cur["start"], len(lines)))
    return secs


def split_table(body, limit):
    """表格按行切，每块重复表头（不然切出来的块看不懂哪列是哪列）。"""
    lines = body.splitlines()
    header, rows = lines[:2], lines[2:]
    out, buf = [], []
    base = sum(len(h) for h in header)
    cur = base
    for r in rows:
        if buf and cur + len(r) > limit:
            out.append("\n".join(header + buf))
            buf, cur = [], base
        buf.append(r)
        cur += len(r) + 1
    if buf:
        out.append("\n".join(header + buf))
    return out or [body]


def split_long(body, start_line, limit=MAX_LEN):
    """超长小节按段落切；单段自己就超长时，按句子再切。返回 [(text, start_line, end_line)]。"""
    if len(body) <= limit:
        return [(body, start_line, start_line + body.count("\n"))]
    if body.lstrip().startswith("|"):
        return [(p, start_line, start_line + p.count("\n")) for p in split_table(body, limit)]
    out = []
    paras = [p for p in body.split("\n\n") if p.strip()]
    buf, buf_start, ln = "", start_line, start_line
    for p in paras:
        if len(p) > limit:
            # 单段超长：按句号/分号切
            pieces = re.split(r"(?<=[。！？；])", p)
            for piece in pieces:
                piece = piece.strip()
                if not piece:
                    continue
                if buf and len(buf) + len(piece) > limit:
                    out.append((buf.strip(), buf_start, ln))
                    buf = piece
                else:
                    buf = (buf + piece) if buf else piece
            ln += p.count("\n") + 2
            continue
        if buf and len(buf) + len(p) > limit:
            out.append((buf.strip(), buf_start, ln))
            buf, buf_start = p, ln + 1
        else:
            buf = (buf + "\n\n" + p).strip() if buf else p
        ln += p.count("\n") + 2
    if buf.strip():
        out.append((buf.strip(), buf_start, ln))
    return out


def main():
    idx = yaml.safe_load(open(DATA / "N0_叙事层" / "叙事索引.yaml", encoding="utf-8-sig"))
    docs = idx["documents"]
    OUT.mkdir(parents=True, exist_ok=True)

    all_chunks = []
    stat_len = []
    no_sec_entities = 0

    for d in docs:
        rel = d["file"]
        fp = DATA / rel
        if not fp.exists():
            print("缺文件:", rel)
            continue
        text = fp.read_text(encoding="utf-8")
        doc_id = rel.replace("N0_叙事层/", "").rsplit(".", 1)[0]
        sec_entities = {s["heading"]: s.get("entities", []) for s in d.get("sections", [])}

        # 文档摘要块：标题 + 元信息 + 章节标题 + 开头一段
        title = d.get("title", "")
        heads = [s["heading"] for s in d.get("sections", []) if s["heading"] != "正文"]
        first_body = ""
        for h, body, _, _ in parse_md(text):
            if body and len(body) > 30:
                first_body = re.sub(r"\s+", " ", body)[:160]
                break
        m = re.search(r"参会人：(.+)", text)
        who = f"\n参会人：{m.group(1).strip()}" if m else ""
        summary = f"{title}（{d.get('date','')}，{d.get('type','')}）{who}\n章节：{'；'.join(heads)}\n{first_body}"

        all_chunks.append({
            "chunk_id": f"{doc_id}#doc",
            "doc_id": doc_id,
            "chunk_type": "doc_summary",
            "heading": title,
            "text": summary,
            "source_file": rel,
            "line_start": 1,
            "line_end": 1,
            "entities": d.get("entities") or d.get("people", []),
            "doc_date": d.get("date", ""),
            "doc_type": d.get("type", ""),
        })
        stat_len.append(len(summary))

        # 小节块
        for i, (h, body, ls, le) in enumerate(parse_md(text)):
            if not body:
                continue
            if h == title:
                continue          # H1 底下那截就是会议日期/参会人，摘要块里已经有了
            if len(body) < MIN_LEN and h == "__front__":
                continue
            ents = sec_entities.get(h, [])
            if not ents:
                no_sec_entities += 1
            if len(body) > MAX_LEN:
                for j, (piece, s2, e2) in enumerate(split_long(body, ls)):
                    all_chunks.append({
                        "chunk_id": f"{doc_id}#s{i}-{j}",
                        "doc_id": doc_id, "chunk_type": "section",
                        "heading": h, "text": piece,
                        "source_file": rel, "line_start": s2, "line_end": e2,
                        "entities": ents, "doc_date": d.get("date", ""),
                        "doc_type": d.get("type", ""),
                    })
                    stat_len.append(len(piece))
            else:
                all_chunks.append({
                    "chunk_id": f"{doc_id}#s{i}",
                    "doc_id": doc_id, "chunk_type": "section",
                    "heading": h, "text": body,
                    "source_file": rel, "line_start": ls, "line_end": le,
                    "entities": ents, "doc_date": d.get("date", ""),
                    "doc_type": d.get("type", ""),
                })
                stat_len.append(len(body))

    with open(OUT / "md_chunks.jsonl", "w", encoding="utf-8") as f:
        for c in all_chunks:
            f.write(json.dumps(c, ensure_ascii=False) + "\n")

    stat_len.sort()
    n = len(stat_len)
    print(f"文档 {len(docs)} 篇 → 块 {len(all_chunks)} 个")
    print(f"块长 min {stat_len[0]} / 中位 {stat_len[n//2]} / max {stat_len[-1]}")
    print(f"超长被切开的小节：{sum(1 for c in all_chunks if '-' in c['chunk_id'].split('#s')[-1])}")
    print(f"没有小节级 entities 的块：{no_sec_entities}")
    print(f"输出 {OUT/'md_chunks.jsonl'}")


if __name__ == "__main__":
    sys.exit(main())
