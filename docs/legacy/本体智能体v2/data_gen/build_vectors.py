# -*- coding: utf-8 -*-
"""build_vectors.py — P5：文档子块 embedding → PostgreSQL/pgvector。

输入：data/db/rag.db 的 child chunks
输出：onto 库 rag_chunk_vec（vector(1024) + HNSW）

用法：
  ..\\ai企业\\.venv\\Scripts\\python.exe data_gen\\build_vectors.py
"""
from __future__ import annotations

import os
import sqlite3
import sys
import time
from pathlib import Path

import psycopg

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from dsh.kg_embed import EmbeddingUnavailable, config, embed_texts  # noqa: E402

RAG = ROOT / "data" / "db" / "rag.db"


def dsn() -> str:
    env = {}
    p = ROOT / ".env"
    if p.exists():
        for line in p.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.strip().startswith("#"):
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip()
    return os.environ.get("KG_VECTOR_DSN") or env.get("PG_DSN") or ""


def vec_literal(vec: list[float]) -> str:
    return "[" + ",".join(f"{x:.6f}" for x in vec) + "]"


def main() -> int:
    c = config()
    if not c["dim"]:
        print("EMBED_DIM 未配置")
        return 2
    con = sqlite3.connect(RAG)
    rows = con.execute(
        "SELECT chunk_id, doc_id, section_path, text FROM chunk "
        "WHERE level='child' ORDER BY chunk_id").fetchall()
    con.close()
    if not rows:
        print("rag.db 没有子块，请先跑 build_rag.py")
        return 2

    texts = [r[3] for r in rows]
    print(f"chunks={len(rows)} dim={c['dim']} model={c['model']}")
    t0 = time.time()
    try:
        vecs = embed_texts(texts)
    except EmbeddingUnavailable as e:
        print(f"embedding 不可用：{e}")
        return 2
    print(f"embedded {len(vecs)} in {time.time() - t0:.1f}s")

    with psycopg.connect(dsn()) as pg:
        with pg.cursor() as cur:
            cur.execute("CREATE EXTENSION IF NOT EXISTS vector")
            cur.execute("DROP TABLE IF EXISTS rag_chunk_vec CASCADE")
            cur.execute(f"""
                CREATE TABLE rag_chunk_vec(
                  chunk_id BIGINT PRIMARY KEY,
                  doc_id TEXT NOT NULL,
                  section TEXT,
                  embedding vector({c['dim']}) NOT NULL
                )""")
            data = [(r[0], r[1], r[2], vec_literal(v))
                    for r, v in zip(rows, vecs)]
            cur.executemany(
                "INSERT INTO rag_chunk_vec(chunk_id,doc_id,section,embedding) "
                "VALUES (%s,%s,%s,%s::vector)", data)
            cur.execute(
                "CREATE INDEX rag_chunk_vec_hnsw ON rag_chunk_vec "
                "USING hnsw (embedding vector_cosine_ops)")
            pg.commit()
            cur.execute("SELECT COUNT(*) FROM rag_chunk_vec")
            n = cur.fetchone()[0]
    print(f"pgvector rows={n} -> onto.rag_chunk_vec")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
