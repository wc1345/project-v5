# -*- coding: utf-8 -*-
"""阶段 5：把 2,008 块文档切块编码进 PG（pgvector, bge-m3, 1024 维）。

输入：data/v5/chunks/*.jsonl（md + pdf_contracts + docs）
输出：PG v5 库表 v5_chunks（chunk_id 主键, text, vec vector(1024), 锚点字段）

用法：
    python tools/vec_build_v5.py --limit 200   # 先量速度
    python tools/vec_build_v5.py               # 全量
"""
import argparse
import json
import os
import sys
import time
from pathlib import Path

os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")

import numpy as np
import psycopg2
from psycopg2.extras import execute_values

ROOT = Path(__file__).resolve().parent.parent
CHUNK_DIR = ROOT / "data" / "v5" / "chunks"
DB = "v5"
TABLE = "v5_chunks"
LOCAL_MODEL = ROOT / "models" / "bge-m3"
MODEL = os.environ.get("V5_EMBED_MODEL_PATH") or (str(LOCAL_MODEL) if (LOCAL_MODEL / "config.json").exists() else "BAAI/bge-m3")
BATCH = 16
MAXLEN = 512


def load_chunks():
    """四个来源的块一起编码：md / pdf 合同 / docx 等 / inbox 增量入口。"""
    out = []
    for f in ["md_chunks.jsonl", "pdf_contracts.jsonl", "docs_chunks.jsonl", "inbox_chunks.jsonl"]:
        p = CHUNK_DIR / f
        if not p.exists():
            continue          # 没有 inbox 文件也照常跑
        for line in p.read_text(encoding="utf-8").splitlines():
            if line.strip():
                out.append(json.loads(line))
    return out


def encode(texts):
    import torch
    from transformers import AutoModel, AutoTokenizer

    t0 = time.time()
    tok = AutoTokenizer.from_pretrained(MODEL, local_files_only=True)
    dev = "cuda" if torch.cuda.is_available() else "cpu"
    model = AutoModel.from_pretrained(MODEL, local_files_only=True).to(dev)
    model.eval()
    print(f"模型加载 {time.time()-t0:.1f}s  设备 {dev}"
          + (f"（{torch.cuda.get_device_name(0)}）" if dev == "cuda" else ""), flush=True)

    order = sorted(range(len(texts)), key=lambda i: len(texts[i]))
    out = [None] * len(texts)
    t0 = time.time()
    with torch.no_grad():
        for done, i in enumerate(range(0, len(order), BATCH), 1):
            idx = order[i:i + BATCH]
            enc = tok([texts[j] for j in idx], padding=True, truncation=True,
                      max_length=MAXLEN, return_tensors="pt").to(dev)
            v = model(**enc).last_hidden_state[:, 0]
            v = torch.nn.functional.normalize(v, p=2, dim=1)
            for j, row in zip(idx, v.tolist()):
                out[j] = row
            if done % 20 == 0:
                el = time.time() - t0
                n = min(i + BATCH, len(order))
                print(f"  {n}/{len(texts)}  {el:.0f}s  预计还剩 {el/n*(len(texts)-n)/60:.1f} 分钟", flush=True)
    return np.array(out, dtype=np.float32)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--no-write", action="store_true")
    a = ap.parse_args()

    chunks = load_chunks()
    if a.limit:
        chunks = chunks[:a.limit]
    print(f"块 {len(chunks)} 个")
    texts = [c["text"] for c in chunks]
    vecs = encode(texts)
    print(f"编码完 {len(vecs)} 条，用时 {time_total():.1f}s")

    if a.no_write:
        return 0

    conn = psycopg2.connect(dbname=DB, user="postgres", host="127.0.0.1")
    cur = conn.cursor()
    cur.execute("CREATE EXTENSION IF NOT EXISTS vector")
    # 影子表：先建到 v5_chunks_new 并灌完、建好索引，最后一次事务改名换上去。
    # 切换前旧 v5_chunks 照常可读；中途失败/被杀，旧表一点没动，只留一张 _new 残余。
    NEW = TABLE + "_new"
    idx_vec_new = "v5_chunks_new_vec_idx"
    idx_ds_new = "ix_v5_chunks_new_dataset"
    cur.execute(f"DROP TABLE IF EXISTS {NEW}")
    cur.execute(f"""CREATE TABLE {NEW} (
        chunk_id text primary key,
        doc_id text, chunk_type text, heading text, text text,
        source_file text, line_start int, line_end int,
        entities text[], doc_date text, doc_type text,
        vec vector(1024), permission text, candidate_entities text[],
        dataset text not null default 'synthetic',
        tokens text, tok_len int, tsv tsvector
    )""")
    rows = []
    for c, v in zip(chunks, vecs):
        rows.append((
            c["chunk_id"], c.get("doc_id"), c.get("chunk_type"), c.get("heading"), c["text"],
            c.get("source_file"), c.get("line_start"), c.get("line_end"),
            c.get("entities") or [], c.get("doc_date"), c.get("doc_type"),
            "[" + ",".join(f"{x:.6f}" for x in v) + "]", c.get("permission"), c.get("candidate_entities") or [],
            c.get("dataset") or "synthetic",
        ))
    execute_values(cur, f"""INSERT INTO {NEW}
        (chunk_id, doc_id, chunk_type, heading, text, source_file, line_start, line_end,
         entities, doc_date, doc_type, vec, permission, candidate_entities, dataset) VALUES %s""", rows, page_size=200)
    cur.execute(f"CREATE INDEX {idx_vec_new} ON {NEW} USING hnsw (vec vector_cosine_ops)")
    cur.execute(f"CREATE INDEX {idx_ds_new} ON {NEW} (dataset)")
    conn.commit()

    # 原子切换：DROP 旧表 + RENAME 新表在同一个事务里；lock_timeout 防止遇到长查询时无限等
    try:
        cur.execute("SET LOCAL lock_timeout = '10s'")
        cur.execute(f"DROP TABLE IF EXISTS {TABLE}")
        cur.execute(f"ALTER TABLE {NEW} RENAME TO {TABLE}")
        # 索引名跟着旧表名改回来（主键索引是建表时自动叫 v5_chunks_new_pkey 的）
        cur.execute(f"ALTER INDEX {NEW}_pkey RENAME TO {TABLE}_pkey")
        cur.execute(f"ALTER INDEX {idx_vec_new} RENAME TO v5_chunks_vec_idx")
        cur.execute(f"ALTER INDEX {idx_ds_new} RENAME TO ix_v5_chunks_dataset")
        conn.commit()
        print("切换完成：v5_chunks 已指向新表")
    except Exception as e:
        conn.rollback()
        print("！切换失败（旧 v5_chunks 未受影响）：" + str(e).splitlines()[0][:200])
        raise
    cur.execute(f"SELECT count(*) FROM {TABLE}")
    print("入库行数:", cur.fetchone()[0])
    conn.close()
    return 0


_START = time.time()


def time_total():
    return time.time() - _START


if __name__ == "__main__":
    sys.exit(main())
