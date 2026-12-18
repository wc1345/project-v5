# -*- coding: utf-8 -*-
"""阶段 7_fts：给 v5_chunks 建关键词索引（jieba 词 + 中文二元组 → tsvector + GIN）。

为什么要在管线里做
------------------
V4 的教训（12-10）：只靠向量，编号类查询（RSK-0001、HT-0003）必挂。
5_vec 只建了 pgvector 的 HNSW 索引，没有任何关键词索引，所以新加这一阶段。

为什么除了 jieba 词还要中文二元组
--------------------------------
jieba 不认识的词会被切碎：用户词典里没有「月报」时，「经营月报」切成 经营/月/报，
查「月报」就撞不上。加上中文二元组（经 营 / 营 月 / 月 报 …）后，
「月报」这个词在两边都能作为二元组命中，不靠词典碰运气。
分词结果存在 `tokens` 列里，给检索侧算 BM25 用（tsvector 只决定能不能命中）。

编号（HT-0003 / GPU-CL-04）在字面锚点那一路单独 ILIKE，不靠分词。

跑法：python tools/build_fts_v5.py
"""
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DICT = ROOT / "data" / "v5" / "dict" / "user_dict.txt"
DB = "v5"
TABLE = "v5_chunks"

_CJK = re.compile(r"[\u4e00-\u9fff]+")
_ALNUM = re.compile(r"[0-9A-Za-z]+")
_TOKEN_OK = re.compile(r"[0-9A-Za-z\u4e00-\u9fff]")


def tokenize(text: str, jieba_mod) -> list[str]:
    """jieba 词（≥2 字）+ 中文二元组 + 字母数字串（≥2 位）。重复保留，给 BM25 算 tf。"""
    text = text or ""
    out: list[str] = []
    for t in jieba_mod.cut(text, HMM=True):
        t = t.strip()
        if len(t) < 2 or not _TOKEN_OK.search(t):
            continue
        out.append(t.lower())
    for run in _CJK.findall(text):
        for i in range(len(run) - 1):
            out.append(run[i:i + 2])
    for m in _ALNUM.findall(text):
        if len(m) >= 2:
            out.append(m.lower())
    return out


def main() -> int:
    t0 = time.time()
    import jieba
    import psycopg2
    from psycopg2.extras import execute_values

    if DICT.exists():
        jieba.load_userdict(str(DICT))
    jieba.initialize()

    conn = psycopg2.connect(dbname=DB, user="postgres", host="127.0.0.1")
    cur = conn.cursor()
    cur.execute(f"ALTER TABLE {TABLE} ADD COLUMN IF NOT EXISTS tokens text")
    cur.execute(f"ALTER TABLE {TABLE} ADD COLUMN IF NOT EXISTS tok_len int")
    cur.execute(f"ALTER TABLE {TABLE} ADD COLUMN IF NOT EXISTS tsv tsvector")
    cur.execute(f"SELECT chunk_id, doc_id, heading, text FROM {TABLE}")
    rows = cur.fetchall()
    print(f"分词 {len(rows)} 块 …", flush=True)

    vals = []
    for cid, doc_id, heading, text in rows:
        src = " ".join(x for x in (doc_id, heading, text) if x)
        toks = tokenize(src, jieba)
        vals.append((cid, " ".join(toks), len(toks)))
    cur.execute("CREATE TEMP TABLE _toks (chunk_id text, toks text, n int) ON COMMIT DROP")
    execute_values(cur, "INSERT INTO _toks (chunk_id, toks, n) VALUES %s", vals, page_size=300)
    cur.execute(f"""
        UPDATE {TABLE} c
           SET tokens = v.toks, tok_len = v.n, tsv = to_tsvector('simple', v.toks)
          FROM _toks v
         WHERE c.chunk_id = v.chunk_id
    """)
    cur.execute(f"DROP INDEX IF EXISTS {TABLE}_tsv_idx")
    cur.execute(f"CREATE INDEX {TABLE}_tsv_idx ON {TABLE} USING gin (tsv)")
    conn.commit()

    cur.execute(f"SELECT count(*) FROM {TABLE} WHERE tsv IS NOT NULL")
    n = cur.fetchone()[0]
    cur.execute(f"SELECT count(*) FROM {TABLE} WHERE tsv @@ to_tsquery('simple', %s)", ("字节跳动 | 月报",))
    print(f"tsv 已建 {n} / {len(rows)} 行；样例命中 {cur.fetchone()[0]} 块；用时 {time.time()-t0:.1f}s")
    conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
