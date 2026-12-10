"""向量检索（V3）：给问题、回最相关的几块原文。

表 `v3_chunks` 由 vec_build.py 建好（bge-m3，1024 维，余弦）。跟 V2 的 ul_chunks 互不相干。

用法：
  E:/docling-venv/Scripts/python.exe src_v3/vec_search.py "首 token 的 SLA 是多少"
"""
import os
import re
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = Path(__file__).resolve().parent.parent
DB = os.environ.get("UL_DB", "selfnotes")
TABLE = os.environ.get("VEC_TABLE", "v3_chunks")
MODEL = "BAAI/bge-m3"

_ENC = None


def _encoder():
    global _ENC
    if _ENC is None:
        import torch
        from transformers import AutoModel, AutoTokenizer
        # local_files_only：模型已经在本地缓存里（4.3G），联网只是去问有没有新版本。
        # 不问也能用，问了在没网的时候就卡到超时——12-10 检索就是这么卡死的。
        tok = AutoTokenizer.from_pretrained(MODEL, local_files_only=True)
        model = AutoModel.from_pretrained(MODEL, local_files_only=True)
        model.eval()
        _ENC = (tok, model, torch)
    return _ENC


def embed_query(q: str):
    tok, model, torch = _encoder()
    enc = tok([q], padding=True, truncation=True, max_length=512, return_tensors="pt")
    with torch.no_grad():
        v = model(**enc).last_hidden_state[:, 0]
        v = torch.nn.functional.normalize(v, p=2, dim=1)
    return v[0].tolist()


def search(q: str, k: int = 5, table: str | None = None):
    """返回 [{doc_id, chunk_id, section, text, score}]，score 是余弦相似度（1 - 距离）。

    表名默认 v3_chunks（V3 的行），V4 传 v4_chunks。表名进 SQL 只能拼字符串，
    所以先用正则挡一道，不接受带空格引号的写法。
    """
    import psycopg2
    table = table or TABLE
    if not re.fullmatch(r"[a-z][a-z0-9_]*", table):
        raise ValueError(f"表名不合法：{table!r}")
    vec = embed_query(q)
    conn = psycopg2.connect(dbname=DB, user="postgres")
    try:
        cur = conn.cursor()
        cur.execute(
            f"SELECT doc_id, chunk_id, section, text, 1 - (vec <=> %s::vector) AS score "
            f"FROM {table} ORDER BY vec <=> %s::vector LIMIT %s",
            (vec, vec, k),
        )
        return [{"doc_id": r[0], "chunk_id": r[1], "section": r[2], "text": r[3],
                 "score": round(float(r[4]), 4)} for r in cur.fetchall()]
    finally:
        conn.close()


def format_hits(hits, max_chars: int = 600):
    """拼成模型能读的样子：出处 + 原文片段。"""
    out = []
    for i, h in enumerate(hits, 1):
        text = (h["text"] or "").strip().replace("\n", " ")
        out.append(f"[{i}] {h['doc_id']} · {h['section']}（相似度 {h['score']}）\n    {text[:max_chars]}")
    return "\n".join(out)


if __name__ == "__main__":
    argv = sys.argv[1:]
    tb = None
    if "--table" in argv:
        i = argv.index("--table")
        tb = argv[i + 1]
        del argv[i:i + 2]
    q = " ".join(argv) or "首 token 的 SLA 是多少"
    print(f"（表 {tb or TABLE}）")
    for h in search(q, k=5, table=tb):
        print(f"{h['score']:.3f}  {h['doc_id']} · {h['section']}")
        print("   ", (h["text"] or "")[:160].replace("\n", " "))
