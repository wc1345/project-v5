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

# 模型本机有缓存，就别去 HuggingFace 拉——12-09 管线跑到这步卡在 ConnectTimeout。
# 换机器、或清过缓存时才联网：set V3_HF_ONLINE=1
if not os.environ.get("V3_HF_ONLINE"):
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")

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
    # 不再 DROP：一 DROP 可见性列就没了（12-09 之前是重建表，管线一跑就把
    # apply_visibility 的成果冲掉）。改成建表 IF NOT EXISTS + 按 chunk_id upsert。
    # 可见性在**入库这一步**顺手算，跟 P10 增量是同一件事。
    cur.execute("""CREATE TABLE IF NOT EXISTS v3_chunks (
        id serial PRIMARY KEY, doc_id text, chunk_id text, owner text, updated text,
        section text, text text, vec vector(1024), visibility text[])""")
    cur.execute("ALTER TABLE v3_chunks ADD COLUMN IF NOT EXISTS visibility text[]")
    # upsert 要求有唯一键；放循环前面建，否则第一次跑就卡在 ON CONFLICT
    try:
        cur.execute("CREATE UNIQUE INDEX IF NOT EXISTS v3_chunks_cid ON v3_chunks (chunk_id)")
    except Exception as e:
        print(f"⚠ 建唯一索引失败（可能有重复 chunk_id），改走先删后插：{type(e).__name__}", flush=True)
        conn.rollback()
        cur.execute("ALTER TABLE v3_chunks ADD COLUMN IF NOT EXISTS visibility text[]")
        cur.execute("DELETE FROM v3_chunks WHERE chunk_id IN %s",
                    (tuple(r.get("chunk_id", "") for r in rows),))
    conn.commit()

    try:
        from pathlib import Path as _P
        import json as _json
        vis = _json.loads((ROOT / "data" / "company" / "visibility.json").read_text(encoding="utf-8"))
        vis = {k: v for k, v in vis.items() if not k.startswith("_")}
    except Exception:
        vis = {}
    missing_vis = 0
    for r, v in zip(rows, vecs):
        tags = vis.get(r["docId"])
        if tags is None:
            missing_vis += 1
            tags = []                      # 默认封闭：新文档没标就不给看，不是默认公开
        cur.execute(
            "INSERT INTO v3_chunks (doc_id, chunk_id, owner, updated, section, text, vec, visibility)"
            " VALUES (%s,%s,%s,%s,%s,%s,%s,%s)"
            " ON CONFLICT (chunk_id) DO UPDATE SET"
            "   doc_id=EXCLUDED.doc_id, owner=EXCLUDED.owner, updated=EXCLUDED.updated,"
            "   section=EXCLUDED.section, text=EXCLUDED.text, vec=EXCLUDED.vec,"
            "   visibility=EXCLUDED.visibility",
            (r["docId"], r.get("chunk_id", ""), r.get("owner", ""), r.get("updated", ""),
             r.get("section", ""), r["text"], v.tolist(), tags))
    # 文档删掉之后残留的块：这一版没有，下一版有；先只报数，不删
    conn.commit()
    cur.execute("CREATE INDEX IF NOT EXISTS v3_chunks_vec ON v3_chunks USING hnsw (vec vector_cosine_ops)")
    cur.execute("SELECT count(*) FROM v3_chunks")
    n = cur.fetchone()[0]
    print(f"入库完成：{n} 条（本次 {len(rows)} 块）", flush=True)
    if missing_vis:
        print(f"⚠ {missing_vis} 块所属文档没有可见性标注，按默认封闭（[]）入库", flush=True)
    conn.close()


if __name__ == "__main__":
    main()
