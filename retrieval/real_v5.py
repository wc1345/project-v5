# -*- coding: utf-8 -*-
"""真实企业数据独立检索（PG 独立库 v5_real，不查询模拟库 v5）。

- 权限：必须持有 v5_real.real_user_permissions 中的 data:real（真实域账号，独立于模拟权限表）
- 数据：只查 v5_real.real_chunks（13 份真实制度 / 67 块，已脱敏）
- 检索：向量（bge-m3）+ 关键词（tsvector/ts_rank）混合；无命中返回空
- 图谱/本体为独立文件：v5_export/kuzu_real/real.kuzu + ontology/real_ontology.json（见 build_real_graph_kuzu.py）
"""
from __future__ import annotations

import os
import threading
from collections import OrderedDict
from pathlib import Path

os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")

import psycopg2

ROOT = Path(__file__).resolve().parent.parent
REAL_DB = os.environ.get("V5_REAL_PG_DB", "v5_real")
TABLE = "real_chunks"

_LOCK = threading.Lock()
_EMBED_CACHE: "OrderedDict[str, list[float]]" = OrderedDict()
_QMODEL: dict = {}


def _load_env() -> None:
    p = ROOT / ".env"
    if not p.exists():
        return
    for raw in p.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_env()


def _conn():
    return psycopg2.connect(dbname=REAL_DB, user="postgres", host="127.0.0.1", connect_timeout=5)


def authorize(uid: str) -> dict:
    """校验真实域独立权限。无权限抛 PermissionError，不返回任何真实数据。"""
    conn = _conn()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT a.uid, a.display_name, a.dept, a.position "
                "FROM real_user_permissions p JOIN real_accounts a ON a.uid = p.uid "
                "WHERE p.uid = %s AND p.perm = 'data:real' AND a.status = 'active'",
                (uid,),
            )
            row = cur.fetchone()
    finally:
        conn.close()
    if not row:
        raise PermissionError(f"账号 {uid} 没有真实数据域权限 data:real（独立库 {REAL_DB}）")
    return {"uid": row[0], "name": row[1], "dept": row[2], "position": row[3]}


def _embed_query(q: str) -> list[float]:
    key = (q or "").strip()
    if key:
        with _LOCK:
            hit = _EMBED_CACHE.get(key)
            if hit is not None:
                _EMBED_CACHE.move_to_end(key)
                return list(hit)
    with _LOCK:
        tok, model, dev = _QMODEL.get("tok"), _QMODEL.get("model"), _QMODEL.get("dev")
    if tok is None:
        import torch
        from transformers import AutoModel, AutoTokenizer
        mp = os.environ.get("V5_EMBED_MODEL_PATH") or "models/bge-m3"
        p = Path(mp)
        if not p.is_absolute() and (ROOT / p).exists():
            p = ROOT / p
        ref = str(p) if p.exists() else mp
        tok = AutoTokenizer.from_pretrained(ref, local_files_only=True)
        model = AutoModel.from_pretrained(ref, local_files_only=True)
        dev = "cuda" if torch.cuda.is_available() else "cpu"
        model = model.to(dev).eval()
        with _LOCK:
            _QMODEL.update({"tok": tok, "model": model, "dev": dev})
    import torch
    with torch.no_grad():
        enc = tok([q], padding=True, truncation=True, max_length=512, return_tensors="pt").to(dev)
        v = model(**enc).last_hidden_state[:, 0]
        v = torch.nn.functional.normalize(v, p=2, dim=1)
    vec = v[0].cpu().tolist()
    if key:
        with _LOCK:
            _EMBED_CACHE[key] = vec
            _EMBED_CACHE.move_to_end(key)
            while len(_EMBED_CACHE) > int(os.environ.get("V5_EMBED_CACHE_MAX", "256")):
                _EMBED_CACHE.popitem(last=False)
    return vec


def _keyword(cur, q: str, limit: int) -> list[dict]:
    import jieba
    toks = []
    for t in jieba.cut(q or "", HMM=True):
        t = t.strip()
        if len(t) >= 2:
            toks.append(t)
    # 补充中文二元组，避免专有名词被切碎
    cjk = "".join(ch for ch in q if "\u4e00" <= ch <= "\u9fff")
    for i in range(len(cjk) - 1):
        toks.append(cjk[i:i + 2])
    toks = list(dict.fromkeys(toks))[:16]
    if not toks:
        return []
    tsq = " | ".join("'" + t.replace("'", "") + "'" for t in toks)
    cur.execute(
        f"""SELECT chunk_id, doc_id, title, source_file, heading, text, permission,
                   ts_rank(tsv, to_tsquery('simple', %s)) AS rank
            FROM {TABLE}
            WHERE tsv @@ to_tsquery('simple', %s)
            ORDER BY rank DESC, chunk_id LIMIT %s""", (tsq, tsq, limit),
    )
    out = []
    for r in cur.fetchall():
        out.append({"chunk_id": r[0], "doc_id": r[1], "title": r[2], "source_file": r[3],
                    "heading": r[4], "text": r[5], "permission": r[6], "kw": round(float(r[7] or 0), 4),
                    "routes": ["kw"]})
    return out


def _vector(cur, q: str, limit: int) -> list[dict]:
    vec = _embed_query(q)
    lit = "[" + ",".join(f"{x:.6f}" for x in vec) + "]"
    cur.execute(
        f"""SELECT chunk_id, doc_id, title, source_file, heading, text, permission,
                   1 - (vec <=> %s::vector) AS cos
            FROM {TABLE} WHERE vec IS NOT NULL
            ORDER BY vec <=> %s::vector, chunk_id LIMIT %s""", (lit, lit, limit),
    )
    out = []
    for r in cur.fetchall():
        out.append({"chunk_id": r[0], "doc_id": r[1], "title": r[2], "source_file": r[3],
                    "heading": r[4], "text": r[5], "permission": r[6], "cos": round(float(r[7] or 0), 4),
                    "routes": ["vec"]})
    return out


def search(query: str, uid: str, k: int = 5) -> list[dict]:
    """真实域混合检索；先校验独立权限，只查 v5_real.real_chunks。"""
    authorize(uid)
    conn = _conn()
    try:
        with conn.cursor() as cur:
            kw = _keyword(cur, query, max(k * 4, 12))
            try:
                vec = _vector(cur, query, max(k * 4, 12))
            except Exception:  # noqa: BLE001 — 向量模型不可用时退关键词
                vec = []
    finally:
        conn.close()
    merged: dict[str, dict] = {}
    for route, rows, w in (("kw", kw, 1.0), ("vec", vec, 1.0)):
        for rank, r in enumerate(rows, 1):
            item = merged.setdefault(r["chunk_id"], dict(r, score=0.0, routes=[]))
            item["score"] += w / (60 + rank)
            if route not in item["routes"]:
                item["routes"].append(route)
            if "cos" in r:
                item["cos"] = r.get("cos")
            if "kw" in r:
                item["kw"] = r.get("kw")
    out = sorted(merged.values(), key=lambda x: -x["score"])[:k]
    for x in out:
        x["score"] = round(x["score"], 5)
    return out


def stats() -> dict:
    conn = _conn()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT count(*), count(DISTINCT doc_id), count(vec), count(tsv) FROM real_chunks")
            c, d, v, t = cur.fetchone()
            cur.execute("SELECT count(*) FROM real_accounts")
            a = cur.fetchone()[0]
            cur.execute("SELECT count(*) FROM real_user_permissions WHERE perm='data:real'")
            g = cur.fetchone()[0]
        return {"db": REAL_DB, "chunks": c, "docs": d, "vec_ok": v, "tsv_ok": t,
                "accounts": a, "data_real_grants": g}
    finally:
        conn.close()
