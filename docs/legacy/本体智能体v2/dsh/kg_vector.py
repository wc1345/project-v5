# -*- coding: utf-8 -*-
"""kg_vector.py — pgvector 语义检索（P5）。

依赖：.env 的 PG_DSN（onto 库，已装 vector 扩展）+ EMBED_*。
不可用时返回空结果，由 kg_rag 退化为纯 BM25。
"""
from __future__ import annotations

import os
import sqlite3
from datetime import date
from pathlib import Path

import psycopg

from .kg_config import ROLE_PERM_MAP
from .kg_embed import EmbeddingUnavailable, config, embed_one

ROOT = Path(__file__).resolve().parents[1]
RAG_DB = Path(os.environ.get("KG_RAG_DB", str(ROOT / "data" / "db" / "rag.db")))


def _env() -> dict:
    env = dict(os.environ)
    p = ROOT / ".env"
    if p.exists():
        for line in p.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.strip().startswith("#"):
                k, v = line.split("=", 1)
                env.setdefault(k.strip(), v.strip())
    return env


def _dsn() -> str:
    return os.environ.get("KG_VECTOR_DSN") or _env().get("PG_DSN") or ""


def available() -> bool:
    return bool(_dsn() and config().get("base") and config().get("key"))


def has_index() -> bool:
    if not available():
        return False
    try:
        with psycopg.connect(_dsn(), connect_timeout=3) as pg:
            with pg.cursor() as cur:
                cur.execute("SELECT COUNT(*) FROM rag_chunk_vec")
                return cur.fetchone()[0] > 0
    except Exception:  # noqa: BLE001
        return False


def _meta(chunk_ids: list[int]) -> dict[int, dict]:
    if not chunk_ids:
        return {}
    marks = ",".join("?" * len(chunk_ids))
    con = sqlite3.connect(RAG_DB)
    con.row_factory = sqlite3.Row
    try:
        rows = con.execute(
            "SELECT c.chunk_id, c.doc_id, c.section_path, c.text, "
            "d.title, d.version, d.effective_date, d.permission_level, "
            "d.domain, d.doc_type "
            "FROM chunk c JOIN doc d ON d.doc_id=c.doc_id "
            f"WHERE c.chunk_id IN ({marks})", chunk_ids).fetchall()
        return {r["chunk_id"]: dict(r) for r in rows}
    finally:
        con.close()


def search(role: str, query: str, top_k: int = 20,
           domain: str | None = None, doc_type: str | None = None) -> dict:
    if not available():
        return {"items": [], "note": "embedding 或 PG_DSN 未配置"}
    try:
        qvec = embed_one(query)
    except EmbeddingUnavailable as e:
        return {"items": [], "note": f"embedding 不可用：{e}"}

    vec = "[" + ",".join(f"{x:.6f}" for x in qvec) + "]"
    try:
        with psycopg.connect(_dsn(), connect_timeout=5) as pg:
            with pg.cursor() as cur:
                cur.execute(
                    "SELECT chunk_id, doc_id, section, "
                    "1 - (embedding <=> %s::vector) AS score "
                    "FROM rag_chunk_vec ORDER BY embedding <=> %s::vector LIMIT %s",
                    (vec, vec, max(top_k * 4, top_k)))
                rows = cur.fetchall()
    except Exception as e:  # noqa: BLE001
        return {"items": [], "note": f"pgvector 查询失败：{str(e)[:120]}"}

    levels = set(ROLE_PERM_MAP.get(role, ("public",)))
    meta = _meta([r[0] for r in rows])
    today = date.today().isoformat()
    items = []
    for cid, _doc_id, _section, score in rows:
        m = meta.get(cid)
        if not m:
            continue
        if m["permission_level"] not in levels:
            continue
        if domain and m.get("domain") != domain:
            continue
        if doc_type and m.get("doc_type") != doc_type:
            continue
        text = m.get("text") or ""
        items.append({
            "chunk_id": cid, "doc_id": m["doc_id"],
            "title": m.get("title"), "section": m.get("section_path"),
            "text": text, "snippet": text[:180],
            "score": round(float(score), 4),
            "vec_score": round(float(score), 4),
            "version": m.get("version"), "effective_date": m.get("effective_date"),
            "permission_level": m.get("permission_level"),
            "doc_type": m.get("doc_type"),
            "stale": bool(m.get("effective_date") and m["effective_date"] < today),
            "source": "doc",
        })
    return {"items": items[:top_k], "total": len(items[:top_k]),
            "note": f"向量检索「{query}」命中 {min(len(items), top_k)} 块"}


def stats() -> dict:
    if not available():
        return {"rows": 0}
    try:
        with psycopg.connect(_dsn(), connect_timeout=3) as pg:
            with pg.cursor() as cur:
                cur.execute("SELECT COUNT(*) FROM rag_chunk_vec")
                return {"rows": cur.fetchone()[0]}
    except Exception:  # noqa: BLE001
        return {"rows": 0}
