"""向量检索：一个函数，给问题、回最相关的几块原文。

表 `ul_chunks` 由 vec_build.py 建好（bge-m3，1024 维，余弦）。

用法：
  E:/docling-venv/Scripts/python.exe src/vec_search.py "训练时 imgsz 能写 (640,480) 吗"
  python -c "import vec_search; print(vec_search.search('...'))"
"""
import os
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = Path(__file__).resolve().parent.parent
DB = os.environ.get("UL_DB", "selfnotes")
MODEL = "BAAI/bge-m3"

_ENC = None


def _encoder():
    global _ENC
    if _ENC is None:
        import torch
        from transformers import AutoModel, AutoTokenizer
        tok = AutoTokenizer.from_pretrained(MODEL)
        model = AutoModel.from_pretrained(MODEL)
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


def search(q: str, k: int = 5):
    """返回 [{slug, section, text, score}]，score 是余弦相似度（1 - 距离）。"""
    import psycopg2
    vec = embed_query(q)
    conn = psycopg2.connect(dbname=DB, user="postgres")
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT slug, section, text, 1 - (vec <=> %s::vector) AS score "
            "FROM ul_chunks ORDER BY vec <=> %s::vector LIMIT %s",
            (vec, vec, k),
        )
        return [{"slug": r[0], "section": r[1], "text": r[2], "score": round(float(r[3]), 4)}
                for r in cur.fetchall()]
    finally:
        conn.close()


def format_hits(hits, max_chars: int = 600):
    """拼成模型能读的样子：出处 + 原文片段。"""
    out = []
    for i, h in enumerate(hits, 1):
        text = (h["text"] or "").strip().replace("\n", " ")
        out.append(f"[{i}] {h['slug']} · {h['section']}（相似度 {h['score']}）\n    {text[:max_chars]}")
    return "\n".join(out)


if __name__ == "__main__":
    q = " ".join(sys.argv[1:]) or "训练时 imgsz 能写成 (640, 480) 吗"
    for h in search(q, k=5):
        print(f"{h['score']:.3f}  {h['slug']} · {h['section']}")
        print("   ", (h["text"] or "")[:160].replace("\n", " "))
