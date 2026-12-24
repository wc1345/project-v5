# -*- coding: utf-8 -*-
"""阶段 4_inbox：inbox 入口——把零散信息变成跟 md/pdf 同格式的 chunk。

入口两种（准入规则）：
  · 文件：data/v5/inbox/ 下（md/txt/docx/pdf/xlsx）—— 放进目录 = 被标记
  · 对话：PG inbox_messages 里 marked = true 的

做的事（只做入口该做的）：
  读文本 → 切成块 → 写 data/v5/chunks/inbox_chunks.jsonl（跟 md_chunks.jsonl 同字段）
  后面 5_vec / 7_registry / 7_semantic 原样处理（它们读 v5_chunks，不区分来源）

  唯一多出来的一步：把 agent 标的 entities 里、注册表没有的名字 → entity_candidates
  （candidate 状态；不进 entity_registry，不进图）

    python tools/inbox_entry.py            # 生成 inbox_chunks.jsonl + 候选
    python tools/inbox_entry.py --stats    # 看队列
"""
import argparse
import hashlib
import json
import os
import re
import sys
from pathlib import Path

import psycopg2

ROOT = Path(__file__).resolve().parent.parent
INBOX_DIR = ROOT / "data" / "v5" / "inbox"
OUT = ROOT / "data" / "v5" / "chunks" / "inbox_chunks.jsonl"
# 临时目录：给 grep 通道留一份 inbox 文件的解析文本（docx/pdf/xlsx 也能 grep）。
# 之后真实数据统一到一个文档目录时，把这个目录转正/改指向即可。
TEXT_TMP_DIR = Path(os.environ.get("V5_TEXT_TMP_DIR") or (ROOT / "data" / "v5" / "tmp_text"))
MAX_LEN = 800
ALLOWED = {".md", ".txt", ".docx", ".pdf", ".xlsx"}

DDL = """
CREATE TABLE IF NOT EXISTS inbox_messages (
    id bigserial primary key,
    text text not null,
    source text,
    occurred_at timestamptz,
    received_at timestamptz default now(),
    permission text default 'internal',
    entities text[] default '{}',
    marked boolean default false,      -- 只有 marked=true 才准入
    status text default 'pending',
    hash text unique
);
CREATE TABLE IF NOT EXISTS inbox_items (
    item_id text primary key,
    kind text not null,
    source text,
    hash text unique,
    file_path text,
    text_content text,
    entities text[] default '{}',
    permission text default 'internal',
    occurred_at timestamptz,
    status text default 'pending',
    received_at timestamptz default now(),
    processed_at timestamptz,
    note text,
    dataset text default 'synthetic'
);
ALTER TABLE inbox_items ADD COLUMN IF NOT EXISTS dataset text DEFAULT 'synthetic';
ALTER TABLE inbox_items ADD COLUMN IF NOT EXISTS review_status text;      -- pending / approved / rejected；NULL=不用审
ALTER TABLE inbox_items ADD COLUMN IF NOT EXISTS reviewed_by text;
ALTER TABLE inbox_items ADD COLUMN IF NOT EXISTS reviewed_at timestamptz;
ALTER TABLE inbox_items ADD COLUMN IF NOT EXISTS review_note text;
ALTER TABLE entity_candidates ADD COLUMN IF NOT EXISTS status text DEFAULT 'candidate';
ALTER TABLE entity_candidates ADD COLUMN IF NOT EXISTS first_seen timestamptz DEFAULT now();
ALTER TABLE entity_candidates ADD COLUMN IF NOT EXISTS last_seen timestamptz;
"""


def file_text(path: Path) -> str:
    ext = path.suffix.lower()
    if ext in (".md", ".txt"):
        return path.read_text(encoding="utf-8-sig", errors="replace")
    if ext == ".docx":
        from docx import Document
        d = Document(path)
        parts = [p.text for p in d.paragraphs if p.text.strip()]
        for t in d.tables:
            for r in t.rows:
                parts.append(" | ".join(c.text.strip() for c in r.cells))
        return "\n".join(parts)
    if ext == ".pdf":
        import fitz
        return "\n".join(pg.get_text() for pg in fitz.open(path))
    if ext == ".xlsx":
        import openpyxl
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        out = []
        for ws in wb.worksheets:
            out.append(f"## {ws.title}")
            for r in ws.iter_rows(values_only=True):
                out.append(" | ".join("" if c is None else str(c) for c in r))
        wb.close()
        return "\n".join(out)
    return ""


def split_text(text: str, limit=MAX_LEN):
    """按段落切，每块 ≤ limit 字。"""
    paras = [p.strip() for p in re.split(r"\n\s*\n", text or "") if p.strip()]
    if not paras:
        return []
    out, buf = [], ""
    for p in paras:
        if len(p) > limit:
            for i in range(0, len(p), limit):
                out.append(p[i:i + limit])
            continue
        if buf and len(buf) + 1 + len(p) > limit:
            out.append(buf); buf = p
        else:
            buf = f"{buf}\n{p}" if buf else p
    if buf:
        out.append(buf)
    return out


def scan_files(cur):
    """扫 data/v5/inbox/（递归）。根目录下的文件归 synthetic（老行为）；子目录第一层名字就是 dataset
    （如 inbox/real/制度 规范/xxx.docx → dataset='real'），用来把真实企业数据和拟造数据分开。"""
    INBOX_DIR.mkdir(parents=True, exist_ok=True)
    n = 0
    for p in sorted(INBOX_DIR.rglob("*")):
        if not p.is_file() or p.suffix.lower() not in ALLOWED:
            continue
        rel = p.relative_to(INBOX_DIR).as_posix()
        parts = rel.split("/")
        dataset = parts[0] if len(parts) > 1 else "synthetic"
        raw = p.read_bytes()
        h = hashlib.sha256(raw).hexdigest()
        item_id = f"file:{h[:16]}"
        cur.execute("SELECT 1 FROM inbox_items WHERE item_id=%s OR hash=%s", (item_id, h))
        if cur.fetchone():
            continue
        text = file_text(p)
        cur.execute("""INSERT INTO inbox_items (item_id, kind, source, hash, file_path, text_content, note, dataset)
                       VALUES (%s,'file',%s,%s,%s,%s,%s,%s)""",
                    (item_id, rel, h, str(p.relative_to(ROOT)).replace("\\", "/"), text,
                     f"inbox file {rel}", dataset))
        n += 1
    return n


def queue_messages(cur):
    cur.execute("""SELECT id, text, source, occurred_at, permission, entities
                   FROM inbox_messages WHERE marked = true AND status = 'pending'""")
    rows = cur.fetchall()
    n = 0
    for mid, text, source, occurred, perm, ents in rows:
        item_id = f"msg:{mid}"
        h = hashlib.sha256((text or "").encode("utf-8")).hexdigest()
        cur.execute("SELECT 1 FROM inbox_items WHERE item_id=%s", (item_id,))
        if not cur.fetchone():
            rs = "pending" if str(perm or "").startswith("inbox:") else "none"
            cur.execute("""INSERT INTO inbox_items (item_id, kind, source, hash, text_content,
                                entities, permission, occurred_at, note, review_status)
                           VALUES (%s,'message',%s,%s,%s,%s,%s,%s,%s,%s)""",
                        (item_id, source or f"msg:{mid}", h, text, ents or [], perm or "internal",
                         occurred, f"inbox message {mid}", rs))
            n += 1
        cur.execute("UPDATE inbox_messages SET status='queued' WHERE id=%s", (mid,))
    return n


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--stats", action="store_true")
    a = ap.parse_args()

    conn = psycopg2.connect(dbname="v5", user="postgres", host="127.0.0.1")
    cur = conn.cursor()
    cur.execute(DDL); conn.commit()

    if a.stats:
        cur.execute("SELECT status, count(*) FROM inbox_items GROUP BY 1")
        print("inbox_items:", cur.fetchall())
        cur.execute("SELECT marked, status, count(*) FROM inbox_messages GROUP BY 1,2")
        print("inbox_messages:", cur.fetchall())
        print("inbox 块:", sum(1 for _ in open(OUT, encoding="utf-8")) if OUT.exists() else 0)
        return 0

    nf = scan_files(cur); conn.commit()
    nm = queue_messages(cur); conn.commit()

    # 所有条目 → 块（全量重写 inbox_chunks.jsonl；条目本体存在 PG 里，不随重建丢）
    # 先读注册表名字：用来判断 entities 里哪些是候选（候选标签要跟着 chunk 走）
    cur.execute("SELECT name FROM entity_registry WHERE name <> ''")
    known_names = {r[0] for r in cur.fetchall()}
    cur.execute("""SELECT item_id, kind, source, text_content, entities, permission, occurred_at,
                          coalesce(dataset, 'synthetic')
                   FROM inbox_items ORDER BY received_at""")
    items = cur.fetchall()
    OUT.parent.mkdir(parents=True, exist_ok=True)
    n_chunks = 0
    with open(OUT, "w", encoding="utf-8") as f:
        for item_id, kind, src, text, ents, perm, occurred, dataset in items:
            # grep 通道的解析文本副本：按源文件相对路径同名 .txt 写到临时目录（docx/pdf/xlsx 等非纯文本才需要）
            if kind == "file" and src and (text or "").strip():
                try:
                    tp = TEXT_TMP_DIR / Path(src).with_suffix(".txt")
                    tp.parent.mkdir(parents=True, exist_ok=True)
                    tp.write_text(text, encoding="utf-8")
                except Exception:  # noqa: BLE001 — 写副本失败不影响入库
                    pass
            cand_names = sorted({str(x).strip() for x in (ents or []) if str(x).strip() and str(x).strip() not in known_names})
            chunks = split_text(text or "")
            for i, c in enumerate(chunks):
                rec = {
                    "chunk_id": f"{item_id}#s{i}", "doc_id": item_id, "chunk_type": "inbox",
                    "heading": f"inbox · {src}", "text": c, "source_file": src,
                    "line_start": None, "line_end": None, "entities": [],
                    "candidate_entities": cand_names,
                    "doc_date": (occurred.date().isoformat() if occurred else ""),
                    "doc_type": kind, "permission": perm or "internal",
                    "dataset": dataset or "synthetic",
                }
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                n_chunks += 1
            cur.execute("UPDATE inbox_items SET status='done', processed_at=now() WHERE item_id=%s", (item_id,))
    conn.commit()

    # 候选：agent 标的新名字（注册表没有的）。n 按条目数重算，跑几次都一样
    cur.execute("SELECT name FROM entity_registry WHERE name <> ''")
    known_names = {r[0] for r in cur.fetchall()}
    cur.execute("SELECT item_id, entities FROM inbox_items WHERE kind='message'")
    from collections import Counter
    cnt, ev = Counter(), {}
    for item_id, ents in cur.fetchall():
        for e in set(str(x).strip() for x in (ents or [])):
            if e and e not in known_names:
                cnt[e] += 1
                ev.setdefault(e, f"{item_id}#s0")
    for name, n in cnt.items():
        cur.execute("""INSERT INTO entity_candidates (name, n, evidence, status, last_seen)
                       VALUES (%s, %s, %s, 'candidate', now())
                       ON CONFLICT (name) DO UPDATE
                         SET n = EXCLUDED.n,
                             evidence = EXCLUDED.evidence,
                             status = CASE WHEN entity_candidates.status = 'confirmed'
                                           THEN 'confirmed' ELSE 'candidate' END,
                             last_seen = now()
                       WHERE entity_candidates.status IS DISTINCT FROM 'confirmed'""",
                    (name, n, ev[name]))
    conn.commit()

    print(f"inbox 入口：新文件 {nf}，新标记消息 {nm}；条目 {len(items)} → 块 {n_chunks}；候选 {len(cnt)}")
    print(f"写出 {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
