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
import re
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
    # local_files_only：缓存里已有模型，联网只是查有没有新版本。
    # 没网的时候这一查会卡到超时（12-10 检索那边就这么卡死的），入库不该依赖网络。
    tok = AutoTokenizer.from_pretrained(MODEL, local_files_only=True)
    # 有卡就用卡：12-11 把这个 venv 的 torch 换成了 cu130 版，550 块编码从几十秒压到几秒。
    # 没卡、或者 torch 是 CPU 版的时候退回 CPU，不因为没 GPU 就跑不起来。
    dev = "cuda" if torch.cuda.is_available() else "cpu"
    model = AutoModel.from_pretrained(MODEL, local_files_only=True).to(dev)
    model.eval()
    print(f"模型加载 {time.time()-t0:.1f}s　设备 {dev}"
          + (f"（{torch.cuda.get_device_name(0)}）" if dev == "cuda" else ""), flush=True)

    # 按长度排序再分批：padding 补齐是按批内最长算的，长短短短混着装会白算很多。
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
            if done % 5 == 0:
                el = time.time() - t0
                n = min(i + BATCH, len(order))
                print(f"  {n}/{len(texts)}　{el:.0f}s　预计还剩 {el/n*(len(texts)-n)/60:.1f} 分钟", flush=True)
    return np.array(out, dtype=np.float32)


def main():
    args = sys.argv[1:]
    limit = int(args[args.index("--limit") + 1]) if "--limit" in args else None
    from_cache = "--from-cache" in args

    def opt(name, default):
        return args[args.index(name) + 1] if name in args else default

    src = Path(opt("--chunks", str(SRC)))
    vecfile = Path(opt("--out", str(VECFILE)))
    table = opt("--table", "v3_chunks")
    if not re.fullmatch(r"[a-z][a-z0-9_]*", table):
        print(f"表名不合法：{table!r}")
        return 1
    # V4 没有可见性标注（那是 V3 的六层体系，V4 这批数据没带）。
    # V3 的规矩是「没标就默认封闭」，照搬会让 V4 检索永远返回空，
    # 所以给一个显式开关，用 all 时必须自己知道自己在干什么。
    vis_default = opt("--visibility-default", "closed")
    if vis_default not in ("all", "closed"):
        print(f"--visibility-default 只能是 all 或 closed，收到 {vis_default!r}")
        return 1
    # 可见性文件也能指定。V4 有自己那两份（文档 visibility_v4.json + 表格
    # visibility_tables.json，合并版 data/v4/visibility_chunks.json）。不指定就还是 V3 那份。
    # 12-11 加这条，是为了让表格行进库时带上它自己的可见性——不带的话 451 块表格
    # 全落到 --visibility-default，合同清单就从向量这条路开了。
    vis_file = opt("--visibility-file", "")

    rows = [json.loads(l) for l in open(src, encoding="utf-8") if l.strip()]
    if limit:
        rows = rows[:limit]
    print(f"块 {len(rows)} 条（{src}）", flush=True)

    if from_cache:
        vecs = np.load(vecfile)["vecs"]
        print("从缓存读向量", vecs.shape, flush=True)
    else:
        vecs = encode_all([r["text"] for r in rows])
        vecfile.parent.mkdir(parents=True, exist_ok=True)
        np.savez_compressed(vecfile, vecs=vecs)
        print(f"向量 {vecs.shape}，写到 {vecfile}", flush=True)

    import psycopg2
    conn = psycopg2.connect(dbname=DB, user="postgres")
    cur = conn.cursor()
    cur.execute("CREATE EXTENSION IF NOT EXISTS vector")
    # 不再 DROP：一 DROP 可见性列就没了（12-09 之前是重建表，管线一跑就把
    # apply_visibility 的成果冲掉）。改成建表 IF NOT EXISTS + 按 chunk_id upsert。
    # 可见性在**入库这一步**顺手算，跟 P10 增量是同一件事。
    cur.execute(f"""CREATE TABLE IF NOT EXISTS {table} (
        id serial PRIMARY KEY, doc_id text, chunk_id text, owner text, updated text,
        section text, text text, vec vector(1024), visibility text[])""")
    cur.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS visibility text[]")
    # upsert 要求有唯一键；放循环前面建，否则第一次跑就卡在 ON CONFLICT
    try:
        cur.execute(f"CREATE UNIQUE INDEX IF NOT EXISTS {table}_cid ON {table} (chunk_id)")
    except Exception as e:
        print(f"⚠ 建唯一索引失败（可能有重复 chunk_id），改走先删后插：{type(e).__name__}", flush=True)
        conn.rollback()
        cur.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS visibility text[]")
        cur.execute(f"DELETE FROM {table} WHERE chunk_id IN %s",
                    (tuple(r.get("chunk_id", "") for r in rows),))
    conn.commit()

    try:
        import json as _json
        vis_path = Path(vis_file) if vis_file else ROOT / "data" / "company" / "visibility.json"
        vis = _json.loads(vis_path.read_text(encoding="utf-8"))
        vis = {k: v for k, v in vis.items() if not k.startswith("_")}
        print(f"可见性读 {vis_path}，{len(vis)} 个 docId", flush=True)
    except Exception as e:
        print(f"⚠ 可见性文件读不到（{e}），全部按 --visibility-default 落", flush=True)
        vis = {}
    missing_vis = 0
    for r, v in zip(rows, vecs):
        tags = vis.get(r["docId"])
        if tags is None:
            missing_vis += 1
            # V3 的规矩是「没标就默认封闭」：新文档没标就不给看，不是默认公开。
            # V4 这批数据根本没带可见性，照搬会让检索永远返回空，所以那一版
            # 用 --visibility-default all 显式开门，跑完会打一行警告。
            tags = ["all"] if vis_default == "all" else []
        cur.execute(
            f"INSERT INTO {table} (doc_id, chunk_id, owner, updated, section, text, vec, visibility)"
            " VALUES (%s,%s,%s,%s,%s,%s,%s,%s)"
            " ON CONFLICT (chunk_id) DO UPDATE SET"
            "   doc_id=EXCLUDED.doc_id, owner=EXCLUDED.owner, updated=EXCLUDED.updated,"
            "   section=EXCLUDED.section, text=EXCLUDED.text, vec=EXCLUDED.vec,"
            "   visibility=EXCLUDED.visibility",
            (r["docId"], r.get("chunk_id", ""), r.get("owner", ""), r.get("updated", ""),
             r.get("section", ""), r["text"], v.tolist(), tags))
    # 文档删掉之后残留的块：这一版没有，下一版有；先只报数，不删
    conn.commit()
    cur.execute(f"CREATE INDEX IF NOT EXISTS {table}_vec ON {table} USING hnsw (vec vector_cosine_ops)")
    cur.execute(f"SELECT count(*) FROM {table}")
    n = cur.fetchone()[0]
    print(f"入库完成：{n} 条（本次 {len(rows)} 块）", flush=True)
    if missing_vis:
        mode = "全开（['all']）" if vis_default == "all" else "封闭（[]）"
        print(f"⚠ {missing_vis} 块所属文档没有可见性标注，按 {mode} 入库", flush=True)
    conn.close()


if __name__ == "__main__":
    main()
