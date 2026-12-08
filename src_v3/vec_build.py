"""把 V3 的块编码成向量，入 PostgreSQL（pgvector）。

从 V2 的 src/vec_build.py 改的：路径换到 data/v3，表名换 v3_chunks（不动 ul_chunks），
多存 doc_id / chunk_id / owner / updated——V3 要能增量、要能倒查回人和文档。

输入：data/v3/chunks.jsonl
输出：表 v3_chunks（id, doc_id, chunk_id, owner, updated, section, text, vec vector(1024)）
中间产物：data/v3/v3_vecs.npz

跑法（要 torch，用 docling-venv）：
  set HF_HUB_OFFLINE=1
  E:/docling-venv/Scripts/python.exe src_v3/vec_build.py
"""
import json
import os
import sys
import time
from pathlib import Path

import numpy as np

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "data" / "v3" / "chunks.jsonl"
VECFILE = ROOT / "data" / "v3" / "v3_vecs.npz"
DB = os.environ.get("UL_DB", "selfnotes")
MODEL = "BAAI/bge-m3"
BATCH = 16
MAXLEN = 512


def encode_all(texts):
    import torch
    from transformers import AutoModel, AutoTokenizer

    t0 = time.time()
    tok = AutoTokenizer.from_pretrained(MODEL)
    model = AutoModel.from_pretrained(MODEL)
    model.eval()
    print(f"模型加载 {time.time()-t0:.1f}s", flush=True)

    # 按长度排序再分批：padding 补齐是按批内最长算的，长短短短混着装会白算很多。
    order = sorted(range(len(texts)), key=lambda i: len(texts[i]))
    out = [None] * len(texts)
    t0 = time.time()
    with torch.no_grad():
        for done, i in enumerate(range(0, len(order), BATCH), 1):
            idx = order[i:i + BATCH]
            enc = tok([texts[j] for j in idx], padding=True, truncation=True,
                      max_length=MAXLEN, return_tensors="pt")
            v = model(**enc).last_hidden_state[:, 0]
            v = torch.nn.functional.normalize(v, p=2, dim=1)
            for j, row in zip(idx, v.tolist()):
                out[j] = row
            if done % 5 == 0:
                el = time.time() - t0
                n = min(i + BATCH, len(order))
                print(f"  {n}/{len(texts)}　{el:.0f}s　预计还剩 {el/n*(len(texts)-n)/60:.1f} 分钟", flush=True)
    return np.array(out, dtype=np.float32)


def main():
    args = sys.argv[1:]
    limit = int(args[args.index("--limit") + 1]) if "--limit" in args else None
    from_cache = "--from-cache" in args

    rows = [json.loads(l) for l in open(SRC, encoding="utf-8") if l.strip()]
    if limit:
        rows = rows[:limit]
    print(f"块 {len(rows)} 条", flush=True)

    if from_cache:
        vecs = np.load(VECFILE)["vecs"]
        print("从缓存读向量", vecs.shape, flush=True)
    else:
        vecs = encode_all([r["text"] for r in rows])
        np.savez_compressed(VECFILE, vecs=vecs)
        print(f"向量 {vecs.shape}，写到 {VECFILE}", flush=True)

    import psycopg2
    conn = psycopg2.connect(dbname=DB, user="postgres")
    cur = conn.cursor()
    cur.execute("CREATE EXTENSION IF NOT EXISTS vector")
    cur.execute("DROP TABLE IF EXISTS v3_chunks")
    cur.execute("""CREATE TABLE v3_chunks (
        id serial PRIMARY KEY, doc_id text, chunk_id text, owner text, updated text,
        section text, text text, vec vector(1024))""")
    for r, v in zip(rows, vecs):
        cur.execute(
            "INSERT INTO v3_chunks (doc_id, chunk_id, owner, updated, section, text, vec)"
            " VALUES (%s,%s,%s,%s,%s,%s,%s)",
            (r["docId"], r.get("chunk_id", ""), r.get("owner", ""), r.get("updated", ""),
             r.get("section", ""), r["text"], v.tolist()))
    conn.commit()
    cur.execute("CREATE INDEX v3_chunks_vec ON v3_chunks USING hnsw (vec vector_cosine_ops)")
    conn.commit()
    cur.execute("SELECT count(*) FROM v3_chunks")
    print("入库完成：", cur.fetchone()[0], "条", flush=True)
    conn.close()


if __name__ == "__main__":
    main()
