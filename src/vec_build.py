"""把切好的文档块编码成向量，入 PostgreSQL（pgvector）。

输入：data/processed/chunks.jsonl（715 块，带 slug / section / text）
输出：表 ul_chunks（id, slug, section, text, vec vector(1024)）
中间产物：data/processed/ul_vecs.npz（记着 index → 向量，入库失败不用重编码）

模型用 BAAI/bge-m3：多语言，中文问题能查到英文文档块——这是这份语料的关键。
（bge-small-zh 对英文文档弱，问「imgsz 能写 (640,480) 吗」会查不到 modes/train.md 那段。）

跑法（要 torch，用 docling-venv）：
  E:/docling-venv/Scripts/python.exe src/vec_build.py
  ... --limit 50        只编码前 50 块，测速度用
  ... --from-cache      直接拿 ul_vecs.npz 入库，不重新编码
"""
import json
import os
import sys
import time
from pathlib import Path

import numpy as np

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "data" / "processed" / "chunks.jsonl"
VECFILE = ROOT / "data" / "processed" / "ul_vecs.npz"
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
    cur.execute("DROP TABLE IF EXISTS ul_chunks")
    cur.execute("""CREATE TABLE ul_chunks (
        id serial PRIMARY KEY, slug text, section text, text text, vec vector(1024))""")
    for r, v in zip(rows, vecs):
        cur.execute("INSERT INTO ul_chunks (slug, section, text, vec) VALUES (%s,%s,%s,%s)",
                    (r["slug"], r.get("section", ""), r["text"], v.tolist()))
    conn.commit()
    cur.execute("CREATE INDEX ul_chunks_vec ON ul_chunks USING hnsw (vec vector_cosine_ops)")
    conn.commit()
    cur.execute("SELECT count(*) FROM ul_chunks")
    print("入库完成：", cur.fetchone()[0], "条", flush=True)
    conn.close()


if __name__ == "__main__":
    main()
