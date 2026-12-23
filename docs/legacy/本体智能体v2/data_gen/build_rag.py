# -*- coding: utf-8 -*-
"""build_rag.py — P4 文档索引：raw/docs → doc/chunk/chunk_fts（rag.db）。

分块：父块 600 字（按章节），子块 180 字、overlap 40；FTS 只索引子块。
分词：jieba + 标题/章节拼入检索串。
"""
from __future__ import annotations

import hashlib
import logging
import re
import sqlite3
from pathlib import Path

import jieba
import yaml

jieba.setLogLevel(logging.ERROR)

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "data" / "raw" / "docs"
RAG = ROOT / "data" / "db" / "rag.db"

PARENT, CHILD, OVERLAP = 600, 180, 40

DDL = """
PRAGMA journal_mode=WAL;
CREATE TABLE doc(
  doc_id TEXT PRIMARY KEY, domain TEXT, doc_type TEXT, title TEXT, path TEXT,
  version TEXT, effective_date TEXT, permission_level TEXT,
  object_refs TEXT, hash TEXT
);
CREATE TABLE chunk(
  chunk_id INTEGER PRIMARY KEY, doc_id TEXT NOT NULL, parent_id INTEGER,
  ordinal INTEGER, level TEXT, section_path TEXT, text TEXT, text_seg TEXT
);
CREATE VIRTUAL TABLE chunk_fts USING fts5(
  text_seg, section_path, tokenize='unicode61'
);
CREATE INDEX idx_doc_perm ON doc(permission_level, domain);
CREATE INDEX idx_chunk_doc ON chunk(doc_id, level);
"""


def seg(text: str) -> str:
    return " ".join(t for t in jieba.cut(text) if t.strip())


def split_front(text: str) -> tuple[dict, str]:
    if not text.startswith("---"):
        return {}, text
    parts = text.split("---", 2)
    if len(parts) < 3:
        return {}, text
    meta = yaml.safe_load(parts[1]) or {}
    return meta, parts[2].lstrip("\n")


def sections(body: str) -> list[tuple[str, str]]:
    out, title, buf = [], "正文", []
    for line in body.splitlines():
        if line.startswith("## "):
            if buf:
                out.append((title, "\n".join(buf).strip()))
            title, buf = line[3:].strip(), []
        elif line.startswith("# "):
            continue
        else:
            buf.append(line)
    if buf:
        out.append((title, "\n".join(buf).strip()))
    return [(t, b) for t, b in out if b]


def main() -> int:
    if RAG.exists():
        RAG.unlink()
    con = sqlite3.connect(RAG)
    con.executescript(DDL)

    files = sorted(DOCS.glob("*/*.md"))
    n_doc = n_parent = n_child = 0
    for p in files:
        raw = p.read_text(encoding="utf-8")
        meta, body = split_front(raw)
        doc_id = meta.get("doc_id") or p.stem
        con.execute(
            "INSERT OR REPLACE INTO doc VALUES (?,?,?,?,?,?,?,?,?,?)",
            (doc_id, meta.get("domain"), meta.get("doc_type"), meta.get("title"),
             str(p.relative_to(ROOT)).replace("\\", "/"), meta.get("version"),
             meta.get("effective_date"), meta.get("permission_level", "internal"),
             yaml.safe_dump(meta.get("object_refs") or [], allow_unicode=True),
             hashlib.sha256(raw.encode("utf-8")).hexdigest()))
        n_doc += 1
        ordinal = 0
        for sec_title, sec_text in sections(body):
            for i in range(0, max(1, len(sec_text)), PARENT):
                parent_text = sec_text[i:i + PARENT]
                ordinal += 1
                cur = con.execute(
                    "INSERT INTO chunk(doc_id,parent_id,ordinal,level,section_path,text,text_seg) "
                    "VALUES (?,?,?,?,?,?,?)",
                    (doc_id, None, ordinal, "parent", sec_title, parent_text,
                     seg(parent_text)))
                parent_id = cur.lastrowid
                n_parent += 1
                step = CHILD - OVERLAP
                for j in range(0, max(1, len(parent_text)), step):
                    child_text = parent_text[j:j + CHILD]
                    if not child_text.strip():
                        continue
                    ordinal += 1
                    cur = con.execute(
                        "INSERT INTO chunk(doc_id,parent_id,ordinal,level,section_path,text,text_seg) "
                        "VALUES (?,?,?,?,?,?,?)",
                        (doc_id, parent_id, ordinal, "child", sec_title, child_text,
                         seg(child_text + " " + sec_title + " " + (meta.get("title") or ""))))
                    cid = cur.lastrowid
                    con.execute(
                        "INSERT INTO chunk_fts(rowid,text_seg,section_path) VALUES (?,?,?)",
                        (cid, seg(child_text + " " + sec_title + " " +
                                  (meta.get("title") or "")), sec_title))
                    n_child += 1
    con.commit()
    con.execute("INSERT INTO chunk_fts(chunk_fts) VALUES('optimize')")
    con.commit()
    con.close()
    print(f"docs={n_doc} parents={n_parent} children={n_child} -> {RAG}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
