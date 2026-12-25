# -*- coding: utf-8 -*-
"""真实企业数据独立检索（PG 独立库 v5_real，不查询模拟库 v5）。

- 权限：必须持有 v5_real.real_user_permissions 中的 data:real（真实域账号，独立于模拟权限表）
- 数据：只查 v5_real.real_chunks（13 份真实制度 / 67 块，已脱敏）
- 检索：共用 tools/retrieve_v5.py（向量 + BM25 + 字面锚点 → RRF → 每文档配额 → rerank auto），
  只把库/表/域/权限换成真实域这一套（db=v5_real, table=real_chunks, dataset=real, role=['real']）。
- 图谱：独立文件 v5_export/kuzu_real/real.kuzu + ontology/real_ontology.json。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")

import psycopg2

ROOT = Path(__file__).resolve().parent.parent
TOOLS = ROOT / "tools"
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

REAL_DB = os.environ.get("V5_REAL_PG_DB", "v5_real")
TABLE = "real_chunks"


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


def _rerank_mode(v):
    if v is True or str(v).lower() in ("true", "on", "1", "yes"):
        return True
    if v is False or str(v).lower() in ("false", "off", "0", "no"):
        return False
    return "auto"


def _both(q: str, uid: str, k: int, md: str, rr):
    """公共真实库 + 本人的用户文件库（real_user_chunks）各搜一遍。"""
    import retrieve_v5 as RV  # noqa: PLC0415
    pub = RV.search(q=q, k=k, role=["real"], mode=md, rerank=rr,
                    dataset="real", db=REAL_DB, table=TABLE)
    try:
        priv = RV.search(q=q, k=k, role=[f"user:{uid}"], mode=md, rerank=rr,
                         dataset="user", db=REAL_DB, table="real_user_chunks")
    except Exception:  # noqa: BLE001 — 还没有用户文件表/没上传过：当没有
        priv = []
    return list(pub or []), list(priv or [])


def _merged(pub: list[dict], priv: list[dict], k: int) -> list[dict]:
    by: dict[str, dict] = {}
    for h in list(pub) + list(priv):
        cid = h.get("chunk_id")
        if cid and cid not in by:
            by[cid] = h
    return sorted(by.values(), key=lambda x: -(x.get("score") or 0))[: int(k)]


def search(query: str, uid: str, k: int = 5, mode: str = "hybrid",
           rerank="auto") -> list[dict]:
    """真实域检索：先验 data:real，再调共用的 retrieve_v5（公共库 + 本人 user 文件）。"""
    authorize(uid)
    q = str(query or "").strip()
    if not q:
        return []
    md = str(mode or "hybrid").strip().lower()
    rr = _rerank_mode(rerank)
    if md == "grep":
        pub, priv = _both(q, uid, max(int(k) * 3, 12), "hybrid", rr)
        hits = sorted(pub + priv, key=lambda x: -(x.get("score") or 0))
        terms = [t for t in q.split() if t]
        matched = [h for h in hits if isinstance(h, dict)
                   and all(t in (str(h.get("text") or "") + " " + str(h.get("heading") or ""))
                           for t in terms)]
        return (matched or hits)[: int(k)]
    if md not in ("hybrid", "vec", "kw", "lit"):
        md = "hybrid"
    pub, priv = _both(q, uid, int(k), md, rr)
    return _merged(pub, priv, k)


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
            cur.execute("SELECT to_regclass('public.real_meta')")
            mt = cur.fetchone()[0]
            ver = None
            if mt:
                cur.execute("SELECT data_version FROM real_meta WHERE id=1")
                r = cur.fetchone()
                ver = r[0] if r else None
        return {"db": REAL_DB, "chunks": c, "docs": d, "vec_ok": v, "tsv_ok": t,
                "accounts": a, "data_real_grants": g, "data_version": ver}
    finally:
        conn.close()
