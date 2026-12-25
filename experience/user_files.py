# -*- coding: utf-8 -*-
"""用户文件层（真实域）：用户传给 agent 的文档存到自己的文件库，可按名删。

- 原文落盘：<V5_ROOT>/user_files/<uid>/<file_id><ext>（不入 git）
- 元数据：v5_real.real_user_documents（软删 status=active/deleted）
- 切块/向量：v5_real.real_user_chunks（permission='user:<uid>'，只有本人能搜到；
  dataset='user'）；切法复用 tools/run_real_pipeline._file_chunks（多格式 + 脱敏）
- 审计：v5_real.audit_log（action='file.add' / 'file.delete'）
- 检索：retrieval/real_v5.search 会带上本人的 user chunks；删除即立刻搜不到（chunks 行删掉）
"""
from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import re
import secrets
from pathlib import Path

from . import auth

ROOT = Path(__file__).resolve().parent.parent
TOOLS = ROOT / "tools"
STORAGE = ROOT / "user_files"

DDL = """
CREATE TABLE IF NOT EXISTS real_user_documents (
  file_id text PRIMARY KEY,
  owner_uid text NOT NULL,
  name text NOT NULL,
  ext text,
  path text,
  sha256 text,
  size bigint,
  chars int DEFAULT 0,
  chunk_count int DEFAULT 0,
  status text NOT NULL DEFAULT 'active',
  visibility text NOT NULL DEFAULT 'private',
  created_at timestamptz NOT NULL DEFAULT now(),
  deleted_at timestamptz
);
CREATE TABLE IF NOT EXISTS real_user_chunks (
  chunk_id text PRIMARY KEY,
  file_id text NOT NULL,
  doc_id text NOT NULL,
  chunk_type text,
  heading text,
  text text NOT NULL,
  source_file text,
  doc_date date,
  doc_type text,
  permission text NOT NULL,
  candidate_entities text[],
  dataset text NOT NULL DEFAULT 'user',
  vec vector(1024),
  tokens text,
  tok_len int,
  tsv tsvector
);
CREATE INDEX IF NOT EXISTS ix_real_user_chunks_file ON real_user_chunks(file_id);
CREATE INDEX IF NOT EXISTS ix_real_user_chunks_vec ON real_user_chunks USING hnsw (vec vector_cosine_ops);
CREATE INDEX IF NOT EXISTS ix_real_user_chunks_tsv ON real_user_chunks USING gin (tsv);
"""


def _conn():
    return auth.real_v5_connect(options="-c statement_timeout=15000")


def ensure_schema() -> None:
    conn = _conn()
    try:
        with conn.cursor() as cur:
            cur.execute(DDL)
        conn.commit()
    finally:
        conn.close()


def _audit(uid: str, action: str, target: str, reason: str = "", ok: bool = True) -> None:
    try:
        conn = _conn()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO audit_log (actor, action, target, allowed, reason, domain) "
                    "VALUES (%s,%s,%s,%s,%s,'real')",
                    (str(uid or ""), action, str(target or ""), ok, str(reason or "")[:500]),
                )
            conn.commit()
        finally:
            conn.close()
    except Exception:  # noqa: BLE001
        pass


def _doc_dict(r) -> dict:
    # id, name, size, status, chunk_count, created_at, deleted_at, owner_uid
    return {
        "fileId": r[0], "name": r[1], "size": int(r[2] or 0), "status": r[3],
        "chunks": int(r[4] or 0), "createdAt": r[5].isoformat() if r[5] else None,
        "deletedAt": r[6].isoformat() if r[6] else None, "ownerUid": r[7],
    }


def list_files(uid: str, include_deleted: bool = False) -> dict:
    ensure_schema()
    conn = _conn()
    try:
        with conn.cursor() as cur:
            sql = ("SELECT file_id, name, size, status, chunk_count, created_at, deleted_at, owner_uid "
                   "FROM real_user_documents WHERE owner_uid=%s")
            if not include_deleted:
                sql += " AND status='active'"
            cur.execute(sql + " ORDER BY created_at DESC", (str(uid),))
            items = [_doc_dict(r) for r in cur.fetchall()]
        return {"status": "active" if not include_deleted else "all", "items": items}
    finally:
        conn.close()


def add_file(uid: str, name: str, data: bytes, ext: str | None = None) -> dict:
    """存一份用户文件 + 切块/向量进 real_user_chunks（私有，只有 owner 能搜到）。
    稳定性：同 owner 同 sha 的 active 文件直接返回已有的（幂等）；失败清理落盘文件。"""
    import sys
    if str(TOOLS) not in sys.path:
        sys.path.insert(0, str(TOOLS))
    import build_real_pg as BRP
    import run_real_pipeline as RRP
    import jieba

    raw_name = re.sub(r"[\r\n\t\x00]", " ", str(name or "")).strip()
    safe_name = Path(raw_name).name.strip()[:160]
    if not safe_name:
        return {"error": "文件名不能为空"}
    suffix = (ext if ext is not None else Path(safe_name).suffix).lower()
    if not suffix.startswith("."):
        suffix = "." + suffix if suffix else ""
    if suffix not in RRP.SUPPORTED_EXTS:
        return {"error": f"不支持的文件格式：{suffix or '无后缀'}（支持 {', '.join(RRP.SUPPORTED_EXTS)}）"}
    if not data:
        return {"error": "文件内容为空"}
    if len(data) > 80 * 1024 * 1024:
        return {"error": "文件太大（>80MB）"}

    sha = hashlib.sha256(data).hexdigest()
    ensure_schema()
    conn = _conn()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT file_id, name, size, status, chunk_count, created_at, deleted_at, owner_uid "
                        "FROM real_user_documents WHERE owner_uid=%s AND sha256=%s AND status='active' "
                        "ORDER BY created_at DESC LIMIT 1", (str(uid), sha))
            r = cur.fetchone()
            if r:
                d = _doc_dict(r)
                d.update({"ok": True, "duplicate": True})
                return d
    finally:
        conn.close()

    file_id = "uf-" + sha[:10] + "-" + secrets.token_hex(3)
    owner_dir = STORAGE / str(uid)
    owner_dir.mkdir(parents=True, exist_ok=True)
    disk_path = owner_dir / f"{file_id}{suffix}"
    try:
        disk_path.write_bytes(data)
        try:
            pieces, nchars = RRP._file_chunks(disk_path, safe_name)
        except Exception as e:  # noqa: BLE001
            disk_path.unlink(missing_ok=True)
            return {"error": f"解析失败：{type(e).__name__}: {str(e)[:120]}"}
        if not pieces:
            disk_path.unlink(missing_ok=True)
            return {"error": "没能从文件里解析出文本（空文件或格式不支持）"}
        if len(pieces) > 3000:
            disk_path.unlink(missing_ok=True)
            return {"error": "文件切出的块太多（>3000），先别传这么大的"}
        texts = [t for _, _, t in pieces]
        vecs = BRP._encode(texts)

        chunks = []
        for i, ((ct, hd, piece), v) in enumerate(zip(pieces, vecs)):
            toks = BRP._tokenize(piece, jieba)
            chunks.append((
                f"{file_id}#s{i}", file_id, file_id, ct, hd, piece, safe_name,
                f"user:{uid}", "user", "[" + ",".join(f"{x:.6f}" for x in v) + "]",
                " ".join(toks), len(toks),
            ))
        conn = _conn()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """INSERT INTO real_user_documents
                       (file_id, owner_uid, name, ext, path, sha256, size, chars, chunk_count, status)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,'active')""",
                    (file_id, str(uid), safe_name, suffix,
                     str(disk_path.relative_to(ROOT)).replace("\\", "/"),
                     sha, len(data), nchars, len(chunks)),
                )
                from psycopg2.extras import execute_values
                execute_values(cur, """INSERT INTO real_user_chunks
                    (chunk_id, file_id, doc_id, chunk_type, heading, text, source_file, permission,
                     dataset, vec, tokens, tok_len) VALUES %s""", chunks, page_size=200)
                cur.execute("UPDATE real_user_chunks SET tsv = to_tsvector('simple', tokens) WHERE file_id=%s",
                            (file_id,))
                cur.execute("UPDATE real_user_chunks SET doc_type=%s WHERE file_id=%s",
                            (suffix.lstrip('.'), file_id))
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
    except Exception:
        with contextlib.suppress(Exception):
            disk_path.unlink(missing_ok=True)
        raise
    _audit(uid, "file.add", file_id, f"添加文件：{safe_name}（{len(chunks)} 块）")
    return {"ok": True, "fileId": file_id, "name": safe_name, "chunks": len(chunks), "chars": nchars,
            "size": len(data), "status": "active"}


def _find(uid: str, query: str):
    """在 owner 自己的 active 文件里找：先精确 file_id/name，再模糊 name。"""
    q = str(query or "").strip().lower()
    conn = _conn()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT file_id, name, size, status, chunk_count, created_at, deleted_at, owner_uid "
                        "FROM real_user_documents WHERE owner_uid=%s AND status='active' ORDER BY created_at DESC",
                        (str(uid),))
            rows = cur.fetchall()
    finally:
        conn.close()
    if not q:
        return rows
    exact = [r for r in rows if str(r[0]).lower() == q or str(r[1]).lower() == q]
    if exact:
        return exact
    return [r for r in rows if q in str(r[1]).lower() or q in str(r[0]).lower()]


def delete_file(uid: str, query: str = "", file_id: str = "") -> dict:
    """按 file_id 或名字删（软删 + 删掉 chunks，立刻搜不到）。名字含糊就返回候选，不乱删。"""
    ensure_schema()
    target = str(file_id or query or "").strip()
    if not target:
        return {"error": "要给 file_id 或文件名"}
    rows = _find(uid, target)
    if not rows:
        return {"error": f"你的文件库里没有匹配「{target}」的文件"}
    if len(rows) > 1:
        return {"error": f"找到 {len(rows)} 份匹配「{target}」的文件，请指明要删哪一份",
                "candidates": [_doc_dict(r) for r in rows]}
    r = rows[0]
    fid, fname = str(r[0]), str(r[1])
    conn = _conn()
    try:
        with conn.cursor() as cur:
            cur.execute("UPDATE real_user_documents SET status='deleted', deleted_at=now() "
                        "WHERE file_id=%s AND owner_uid=%s", (fid, str(uid)))
            cur.execute("DELETE FROM real_user_chunks WHERE file_id=%s", (fid,))
        conn.commit()
    finally:
        conn.close()
    _audit(uid, "file.delete", fid, f"删除文件：{fname}")
    return {"ok": True, "fileId": fid, "name": fname, "status": "deleted"}


def get_file(uid: str, file_id: str) -> dict | None:
    conn = _conn()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT file_id, owner_uid, name, ext, path, size, chars, chunk_count, status, created_at "
                        "FROM real_user_documents WHERE file_id=%s AND owner_uid=%s", (file_id, str(uid)))
            r = cur.fetchone()
            if not r:
                return None
            out = {"fileId": r[0], "ownerUid": r[1], "name": r[2], "ext": r[3], "path": r[4],
                   "size": r[5], "chars": r[6], "chunkCount": r[7], "status": r[8],
                   "createdAt": r[9].isoformat() if r[9] else None}
            if r[8] == "active" and r[4]:
                p = ROOT / r[4]
                try:
                    out["content_base64"] = base64.b64encode(p.read_bytes()).decode("ascii")
                except Exception:  # noqa: BLE001
                    pass
            return out
    finally:
        conn.close()
