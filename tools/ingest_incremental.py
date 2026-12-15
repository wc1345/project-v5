# -*- coding: utf-8 -*-
"""增量入口：零散信息（文件 + 被标记的对话）→ 向量 / 别名证据 / 候选。

规则（12-15 定的）：
  · 准入：对话只有 marked=true 的才进；文件放进 data/v5/inbox/ 就等于被标记了
  · 去重：按内容 sha256，处理过的不再进（幂等，跑几次都一样）
  · 新东西只进候选（entity_candidates，status='candidate'），不进 entity_registry、不进图
  · 检索能看到（v5_chunks 里 chunk_type='inbox'），但带标记；算数不算它

跑法：
    python tools/ingest_incremental.py              # 处理 inbox/ 下的文件 + 标记过的对话
    python tools/ingest_incremental.py --stats      # 只看状态
"""
import argparse
import hashlib
import os
import re
import sys
from pathlib import Path

os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")

import psycopg2
from psycopg2.extras import execute_values

ROOT = Path(__file__).resolve().parent.parent
INBOX_DIR = ROOT / "data" / "v5" / "inbox"
MODEL = "BAAI/bge-m3"
BATCH = 16
MAX_LEN = 800
ALLOWED = {".md", ".txt", ".docx", ".pdf", ".xlsx"}
ID_RE = re.compile(r"\b[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)+\b")

DDL = """
CREATE TABLE IF NOT EXISTS inbox_messages (
    id bigserial primary key,
    text text not null,
    source text,                       -- 哪个会话/谁说的
    occurred_at timestamptz,
    received_at timestamptz default now(),
    permission text default 'internal',
    entities text[] default '{}',      -- agent 标出来的实体（可能是新名字）
    marked boolean default false,      -- 只有 marked=true 才准入
    status text default 'pending',     -- pending → queued → done
    hash text unique
);
CREATE TABLE IF NOT EXISTS inbox_items (
    item_id text primary key,          -- file:<sha16> 或 msg:<id>
    kind text not null,                -- file | message
    source text,
    hash text unique,
    file_path text,
    text_content text,
    entities text[] default '{}',
    permission text default 'internal',
    occurred_at timestamptz,
    status text default 'pending',     -- pending → done
    received_at timestamptz default now(),
    processed_at timestamptz,
    note text
);
"""
# 候选表补列（原来只有 name/n/evidence）
CAND_DDL = """
ALTER TABLE entity_candidates ADD COLUMN IF NOT EXISTS status text DEFAULT 'candidate';
ALTER TABLE entity_candidates ADD COLUMN IF NOT EXISTS first_seen timestamptz DEFAULT now();
ALTER TABLE entity_candidates ADD COLUMN IF NOT EXISTS last_seen timestamptz;
"""


def file_text(path: Path) -> str:
    ext = path.suffix.lower()
    if ext in (".md", ".txt"):
        return path.read_text(encoding="utf-8-sig", errors="replace")   # 去掉 BOM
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
    """按段落切，≤ limit 字。"""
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


def encode(texts):
    import numpy as np
    import torch
    from transformers import AutoModel, AutoTokenizer
    tok = AutoTokenizer.from_pretrained(MODEL, local_files_only=True)
    dev = "cuda" if torch.cuda.is_available() else "cpu"
    model = AutoModel.from_pretrained(MODEL, local_files_only=True).to(dev).eval()
    out = []
    with torch.no_grad():
        for i in range(0, len(texts), BATCH):
            b = texts[i:i + BATCH]
            enc = tok(b, padding=True, truncation=True, max_length=512, return_tensors="pt").to(dev)
            v = model(**enc).last_hidden_state[:, 0]
            v = torch.nn.functional.normalize(v, p=2, dim=1)
            out.extend(v.tolist())
    return out


def scan_files(cur):
    """把 inbox/ 下新文件登记成 pending 条目。返回新增条数。"""
    INBOX_DIR.mkdir(parents=True, exist_ok=True)
    n = 0
    for p in sorted(INBOX_DIR.iterdir()):
        if not p.is_file() or p.suffix.lower() not in ALLOWED:
            continue
        raw = p.read_bytes()
        h = hashlib.sha256(raw).hexdigest()
        item_id = f"file:{h[:16]}"
        cur.execute("SELECT 1 FROM inbox_items WHERE item_id=%s OR hash=%s", (item_id, h))
        if cur.fetchone():
            continue
        text = file_text(p)
        cur.execute("""INSERT INTO inbox_items (item_id, kind, source, hash, file_path, text_content, note)
                       VALUES (%s,'file',%s,%s,%s,%s,%s)""",
                    (item_id, p.name, h, str(p.relative_to(ROOT)).replace("\\", "/"), text,
                     f"inbox file {p.name}"))
        n += 1
    return n


def queue_messages(cur):
    """被标记的对话 → inbox_items（未处理的）。"""
    cur.execute("""SELECT id, text, source, occurred_at, permission, entities
                   FROM inbox_messages WHERE marked = true AND status = 'pending'""")
    rows = cur.fetchall()
    n = 0
    for mid, text, source, occurred, perm, ents in rows:
        item_id = f"msg:{mid}"
        h = hashlib.sha256((text or "").encode("utf-8")).hexdigest()
        cur.execute("SELECT 1 FROM inbox_items WHERE item_id=%s", (item_id,))
        if not cur.fetchone():
            cur.execute("""INSERT INTO inbox_items (item_id, kind, source, hash, text_content,
                                entities, permission, occurred_at, note)
                           VALUES (%s,'message',%s,%s,%s,%s,%s,%s,%s)""",
                        (item_id, source or f"msg:{mid}", h, text, ents or [], perm or "internal",
                         occurred, f"inbox message {mid}"))
            n += 1
        cur.execute("UPDATE inbox_messages SET status='queued' WHERE id=%s", (mid,))
    return n


def process(cur, item):
    item_id, kind, src, text, ents, perm, occurred = item
    chunks = split_text(text or "")
    if not chunks:
        cur.execute("UPDATE inbox_items SET status='done', processed_at=now(), note='空文本，跳过' WHERE item_id=%s", (item_id,))
        return 0
    vecs = encode(chunks)
    rows = []
    for i, (c, v) in enumerate(zip(chunks, vecs)):
        cid = f"{item_id}#s{i}"
        rows.append((cid, item_id, "inbox", f"inbox · {src}", c, src,
                     None, None, [], (occurred.date().isoformat() if occurred else ""), kind,
                     "[" + ",".join(f"{x:.6f}" for x in v) + "]", perm or "internal"))
    cur.execute("DELETE FROM v5_chunks WHERE doc_id = %s", (item_id,))
    execute_values(cur, """INSERT INTO v5_chunks
        (chunk_id, doc_id, chunk_type, heading, text, source_file, line_start, line_end,
         entities, doc_date, doc_type, vec, permission)
        VALUES %s ON CONFLICT (chunk_id) DO NOTHING""", rows, page_size=100)
    return len(rows)


def link_entities(cur, item_id, kind, chunks, ents, registry_ids, name2ids):
    """编号 / 全名 → alias_evidence；标记出来的新名字 → entity_candidates。"""
    import jieba
    ev = []
    for i, c in enumerate(chunks):
        cid = f"{item_id}#s{i}"
        for tk in set(ID_RE.findall(c)):
            if tk in registry_ids:
                nid = tk; tp = registry_ids[tk]
                ev.append((tk, nid, tp, "inbox_id", cid, cid, None))
        toks = set(jieba.cut(c))
        for tk in toks:
            if tk in name2ids and len(name2ids[tk]) == 1:
                nid = next(iter(name2ids[tk]))
                ev.append((tk, nid, registry_ids.get(nid, ""), "inbox_name", cid, cid, None))
        if ev:
            execute_values(cur, """INSERT INTO alias_evidence (alias,node_id,type,method,evidence,chunk_id,score)
                                   VALUES %s ON CONFLICT DO NOTHING""", ev, page_size=500)
    # 候选：agent 标了、注册表里没有的名字
    n_cand = 0
    seen = set()
    for e in (ents or []):
        e = str(e).strip()
        if not e or e in seen:
            continue
        seen.add(e)
        if e in name2ids:
            continue
        cur.execute("""INSERT INTO entity_candidates (name, n, evidence, status, last_seen)
                       VALUES (%s, 1, %s, 'candidate', now())
                       ON CONFLICT (name) DO UPDATE
                         SET n = entity_candidates.n + 1,
                             evidence = left(entity_candidates.evidence || ',' || EXCLUDED.evidence, 500),
                             last_seen = now()""",
                    (e, f"{item_id}#s0"))
        n_cand += 1
    return n_cand


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--stats", action="store_true")
    a = ap.parse_args()

    conn = psycopg2.connect(dbname="v5", user="postgres", host="127.0.0.1")
    cur = conn.cursor()
    cur.execute(DDL)
    try:
        cur.execute(CAND_DDL)
    except Exception:
        conn.rollback(); cur.execute(DDL)
    conn.commit()

    if a.stats:
        cur.execute("SELECT status, count(*) FROM inbox_items GROUP BY 1")
        print("inbox_items:", cur.fetchall())
        cur.execute("SELECT marked, status, count(*) FROM inbox_messages GROUP BY 1,2")
        print("inbox_messages:", cur.fetchall())
        cur.execute("SELECT count(*) FROM v5_chunks WHERE chunk_type='inbox'")
        print("inbox 向量块:", cur.fetchone()[0])
        return 0

    # 全量重建（vec_build 会重建 v5_chunks）之后，已处理的条目要补回来
    cur.execute("""UPDATE inbox_items i SET status='pending'
                   WHERE i.status='done'
                     AND NOT EXISTS (SELECT 1 FROM v5_chunks c WHERE c.doc_id = i.item_id)""")
    rebuilt = cur.rowcount
    conn.commit()

    nf = scan_files(cur); conn.commit()
    nm = queue_messages(cur); conn.commit()
    print(f"新登记：文件 {nf} 个，标记消息 {nm} 条" + (f"；重建后补跑 {rebuilt} 条" if rebuilt else ""))

    cur.execute("SELECT item_id, kind, source, text_content, entities, permission, occurred_at "
                "FROM inbox_items WHERE status='pending' ORDER BY received_at")
    pending = cur.fetchall()
    if not pending:
        print("没有待处理的")
        return 0

    # 注册表（一次性读进内存）
    cur.execute("SELECT id, type, name FROM entity_registry WHERE name <> ''")
    registry_ids = {}
    name2ids = {}
    cur.execute("SELECT id, type, name FROM entity_registry")
    for rid, rtype, rname in cur.fetchall():
        registry_ids[rid] = rtype
        if rname:
            name2ids.setdefault(rname, set()).add(rid)

    import jieba
    jieba.load_userdict(str(ROOT / "data" / "v5" / "dict" / "user_dict.txt"))
    jieba.initialize()

    total_chunks = 0; total_cand = 0
    for row in pending:
        item_id = row[0]
        n = process(cur, (row[0], row[1], row[2], row[3], row[4], row[5], row[6]))
        chunks = split_text(row[3] or "")
        nc = link_entities(cur, item_id, row[1], chunks, row[4], registry_ids, name2ids)
        cur.execute("UPDATE inbox_items SET status='done', processed_at=now() WHERE item_id=%s", (item_id,))
        conn.commit()
        total_chunks += n; total_cand += nc
        print(f"  {item_id} → {n} 块，候选 {nc}")
    print(f"完成：本次 {len(pending)} 条，新增向量块 {total_chunks}，候选 {total_cand}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
