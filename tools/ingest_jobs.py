# -*- coding: utf-8 -*-
"""V5 inbox 的小后台：入队 → 4_inbox → 新块向量化 + 关键词索引 → 完成。

表 ingest_jobs（PG v5 库）：
    job_id bigserial primary key
    job_type text, status text (pending/running/done/failed)
    created_at/started_at/finished_at timestamptz
    attempts int, payload jsonb, result jsonb, error text

用法：
    python tools/ingest_jobs.py            # 跑一个 pending job 就退出
    python tools/ingest_jobs.py --loop     # 一直轮询（3 秒一次）
MCP server 的 v5_inbox_add 会调用 enqueue_inbox()；
mcp_server_v5.py 的 main() 起一个后台线程一直 process_one()。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
DB = "v5"
STALE_MINUTES = 10   # running 超过这么久没结束，视作进程中断（重启/被杀），回收
MAX_ATTEMPTS = 3     # 最多允许尝试几次；到顶还卡着/失败就留 failed 等人看

DDL = """
CREATE TABLE IF NOT EXISTS ingest_jobs (
    job_id bigserial primary key,
    job_type text not null default 'inbox',
    status text not null default 'pending',
    created_at timestamptz default now(),
    started_at timestamptz,
    finished_at timestamptz,
    attempts int not null default 0,
    payload jsonb,
    result jsonb,
    error text
);
CREATE INDEX IF NOT EXISTS ix_ingest_jobs_status ON ingest_jobs(status, job_id);
"""


def _conn():
    import psycopg2

    return psycopg2.connect(dbname=DB, user="postgres", host="127.0.0.1", connect_timeout=5)


def ensure_schema() -> None:
    conn = _conn()
    try:
        cur = conn.cursor()
        cur.execute(DDL)
        conn.commit()
    finally:
        conn.close()


def enqueue_inbox(
    text: str,
    *,
    source: str = "agent",
    permission: str = "internal",
    entities: list[str] | None = None,
    occurred_at: str | None = None,
) -> dict:
    """写一条 inbox_messages（marked=true）+ 一条 ingest job；同一文本 hash 去重。"""
    text = (text or "").strip()
    if not text:
        raise ValueError("text 不能为空")
    if len(text) > 20000:
        raise ValueError("text 太长（上限 20000 字）")
    ensure_schema()
    # 允许普通范围，也允许作者私有 inbox:<uid>（v5_inbox_add 写入用）
    perm = str(permission or "internal").strip().lower()
    if perm.startswith("inbox:") and len(perm) > 6:
        pass
    elif perm not in ("internal", "sales", "rd", "admin", "hr"):
        perm = "internal"
    ents = [str(e).strip() for e in (entities or []) if str(e).strip()]
    h = hashlib.sha256(text.encode("utf-8")).hexdigest()

    conn = _conn()
    try:
        cur = conn.cursor()
        # 同一段文字在不同可见范围下不是同一条（作者私有块不能被别人的同文块顶掉）
        cur.execute("SELECT id FROM inbox_messages WHERE hash = %s AND permission = %s", (h, perm))
        row = cur.fetchone()
        duplicate = row is not None
        if row is not None:
            msg_id = int(row[0])
        else:
            cur.execute(
                """INSERT INTO inbox_messages (text, source, occurred_at, permission, entities, marked, status, hash)
                   VALUES (%s,%s,%s,%s,%s,true,'pending',%s) RETURNING id""",
                (text, source or "agent", occurred_at, perm, ents, h),
            )
            msg_id = int(cur.fetchone()[0])

        # 这个 message 已有待跑/在跑的 job 就复用
        cur.execute(
            """SELECT job_id, status FROM ingest_jobs
               WHERE job_type='inbox' AND status IN ('pending','running')
                 AND payload->>'message_id' = %s ORDER BY job_id DESC LIMIT 1""",
            (str(msg_id),),
        )
        jr = cur.fetchone()
        if jr is not None:
            job_id, jstatus = int(jr[0]), jr[1]
        else:
            cur.execute(
                "INSERT INTO ingest_jobs (job_type, status, payload) VALUES ('inbox','pending',%s) RETURNING job_id",
                (json.dumps({"message_id": msg_id}, ensure_ascii=False),),
            )
            job_id, jstatus = int(cur.fetchone()[0]), "pending"
        conn.commit()
        return {"message_id": msg_id, "job_id": job_id, "job_status": jstatus, "duplicate": duplicate}
    finally:
        conn.close()


def _embed_texts(texts: list[str]) -> list[list[float]]:
    """复用 retrieve_v5 的 bge-m3（同 CLS 池化、归一化）；没有就加载一次。"""
    import retrieve_v5
    import torch

    if retrieve_v5._qcache.get("tok") is None:
        retrieve_v5.embed_query(texts[0] if texts else "")
    tok = retrieve_v5._qcache["tok"]
    model = retrieve_v5._qcache["model"]
    dev = retrieve_v5._qcache["dev"]
    out: list[list[float]] = []
    B = 16
    for i in range(0, len(texts), B):
        part = texts[i:i + B]
        enc = tok(part, padding=True, truncation=True, max_length=512, return_tensors="pt").to(dev)
        with torch.no_grad():
            v = model(**enc).last_hidden_state[:, 0]
            v = torch.nn.functional.normalize(v, p=2, dim=1)
        out.extend(v.cpu().tolist())
    return out


def vector_add_missing() -> int:
    """把 inbox_chunks.jsonl 里还没有进 v5_chunks 的块编码插入。返回新增条数。"""
    out_file = ROOT / "data" / "v5" / "chunks" / "inbox_chunks.jsonl"
    if not out_file.exists():
        return 0
    recs = [json.loads(x) for x in out_file.read_text(encoding="utf-8").splitlines() if x.strip()]
    conn = _conn()
    try:
        cur = conn.cursor()
        cur.execute("ALTER TABLE v5_chunks ADD COLUMN IF NOT EXISTS dataset text NOT NULL DEFAULT 'synthetic'")
        cur.execute("SELECT chunk_id FROM v5_chunks")
        existing = {r[0] for r in cur.fetchall()}
        missing = [r for r in recs if r.get("chunk_id") not in existing]
        if not missing:
            return 0
        vecs = _embed_texts([r.get("text") or "" for r in missing])
        from psycopg2.extras import execute_values

        rows = []
        for c, v in zip(missing, vecs):
            rows.append((
                c["chunk_id"], c.get("doc_id"), c.get("chunk_type"), c.get("heading"), c.get("text"),
                c.get("source_file"), c.get("line_start"), c.get("line_end"),
                c.get("entities") or [], c.get("doc_date"), c.get("doc_type"),
                "[" + ",".join(f"{x:.6f}" for x in v) + "]",
                c.get("permission"), c.get("candidate_entities") or [],
                c.get("dataset") or "synthetic",
            ))
        execute_values(
            cur,
            """INSERT INTO v5_chunks
               (chunk_id, doc_id, chunk_type, heading, text, source_file, line_start, line_end,
                entities, doc_date, doc_type, vec, permission, candidate_entities, dataset)
               VALUES %s ON CONFLICT (chunk_id) DO NOTHING""",
            rows,
            page_size=100,
        )
        conn.commit()
        return len(rows)
    finally:
        conn.close()


def _run_script(name: str, timeout: int = 600) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(HERE / name)],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


def recover_stale() -> dict:
    """把 running 超时的 job 回收：attempts < MAX_ATTEMPTS 的退回 pending 重跑；
    attempts 已经到顶的标 failed（不无限重试）。"""
    ensure_schema()
    conn = _conn()
    try:
        cur = conn.cursor()
        cur.execute(
            """UPDATE ingest_jobs SET status='failed', finished_at=now(),
                      error=coalesce(error, '') || %s
               WHERE status='running' AND started_at < now() - (%s * interval '1 minute')
                 AND attempts >= %s""",
            (f"stale: running 超过 {STALE_MINUTES} 分钟未结束（attempts 已到 {MAX_ATTEMPTS}）",
             STALE_MINUTES, MAX_ATTEMPTS),
        )
        n_failed = cur.rowcount
        cur.execute(
            """UPDATE ingest_jobs SET status='pending', started_at=NULL
               WHERE status='running' AND started_at < now() - (%s * interval '1 minute')
                 AND attempts < %s""",
            (STALE_MINUTES, MAX_ATTEMPTS),
        )
        n_back = cur.rowcount
        conn.commit()
        return {"requeued": n_back, "failed": n_failed}
    finally:
        conn.close()


def retry_job(job_id: int) -> dict:
    """把一条 failed 的 job 手动放回 pending（attempts 清零，让后台重新跑）。"""
    ensure_schema()
    conn = _conn()
    try:
        cur = conn.cursor()
        cur.execute(
            """UPDATE ingest_jobs SET status='pending', attempts=0, started_at=NULL,
                      finished_at=NULL, error=NULL
               WHERE job_id=%s AND status='failed'""",
            (int(job_id),),
        )
        ok = cur.rowcount > 0
        conn.commit()
        return {"job_id": int(job_id), "requeued": ok}
    finally:
        conn.close()


def process_one() -> dict | None:
    """取一条 pending job 跑完（没有就返回 None）。"""
    try:
        rec = recover_stale()
        if rec.get("requeued") or rec.get("failed"):
            print("[ingest] stale recovery:", json.dumps(rec, ensure_ascii=False), flush=True)
    except Exception as exc:  # noqa: BLE001 — 回收失败照常往下走
        print("[ingest] recover_stale error", type(exc).__name__, str(exc)[:200], flush=True)
    conn = _conn()
    try:
        cur = conn.cursor()
        cur.execute(
            """UPDATE ingest_jobs SET status='running', started_at=now(), attempts=attempts+1
               WHERE job_id = (SELECT job_id FROM ingest_jobs WHERE status='pending'
                                AND attempts < %s
                                ORDER BY job_id LIMIT 1 FOR UPDATE SKIP LOCKED)
               RETURNING job_id, payload""",
            (MAX_ATTEMPTS,),
        )
        row = cur.fetchone()
        conn.commit()
        if row is None:
            return None
        job_id, payload = int(row[0]), row[1] or {}
        logs = []
        try:
            r1 = _run_script("inbox_entry.py")
            logs.append((r1.stdout or "")[-800:])
            if r1.returncode != 0:
                raise RuntimeError("inbox_entry 失败: " + ((r1.stderr or r1.stdout or "")[-500:]))
            n_added = vector_add_missing()
            r2 = _run_script("build_fts_v5.py")
            logs.append((r2.stdout or "")[-400:])
            if r2.returncode != 0:
                raise RuntimeError("build_fts_v5 失败: " + ((r2.stderr or r2.stdout or "")[-500:]))
            mid = payload.get("message_id")
            if mid is not None:
                cur.execute("UPDATE inbox_messages SET status='done' WHERE id=%s", (mid,))
            result = {"chunks_added": n_added, "log": "\n".join(logs)[-1500:]}
            cur.execute(
                "UPDATE ingest_jobs SET status='done', finished_at=now(), result=%s, error=NULL WHERE job_id=%s",
                (json.dumps(result, ensure_ascii=False), job_id),
            )
            conn.commit()
            return {"job_id": job_id, "status": "done", "chunks_added": n_added}
        except Exception as exc:  # noqa: BLE001
            conn.rollback()
            cur.execute(
                "UPDATE ingest_jobs SET status='failed', finished_at=now(), error=%s WHERE job_id=%s",
                (f"{type(exc).__name__}: {str(exc)[:800]}", job_id),
            )
            mid = payload.get("message_id")
            if mid is not None:
                cur.execute("UPDATE inbox_messages SET status='failed' WHERE id=%s", (mid,))
            conn.commit()
            return {"job_id": job_id, "status": "failed", "error": f"{type(exc).__name__}: {str(exc)[:300]}"}
    finally:
        conn.close()


def loop_forever(interval: float = 3.0) -> None:
    while True:
        try:
            res = process_one()
            if res:
                print("[ingest]", json.dumps(res, ensure_ascii=False), flush=True)
        except Exception as exc:  # noqa: BLE001
            print("[ingest] error", type(exc).__name__, str(exc)[:200], flush=True)
        time.sleep(interval)


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--loop", action="store_true")
    ap.add_argument("--interval", type=float, default=3.0)
    ap.add_argument("--retry", type=int, default=0, help="把一条 failed 的 job 放回 pending")
    a = ap.parse_args(argv)
    if a.retry:
        print(json.dumps(retry_job(a.retry), ensure_ascii=False, default=str))
        return 0
    if a.loop:
        loop_forever(a.interval)
        return 0
    res = process_one()
    print(json.dumps(res, ensure_ascii=False, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
