# -*- coding: utf-8 -*-
"""阶段 10：收尾——提交源清单 + 写 v5_meta（数据版本指针）。

    python tools/write_v5_meta.py        # 管线阶段 10_meta 调用

做什么：
  1. 读 data/v5/source_manifest_snapshot.json（0_sources 写的本次快照）→ 提交进
     v5_source_manifest：新源插入、变了的更新 sha256、消失的标 status='deleted'；
  2. 写 v5_meta（单行 id=1）：data_version=run_id、本体版本+sha256、源数、块数、文档数、
     本次 diff 数量、时间。
清单只在整轮跑到这里才提交——中途失败，v5_source_manifest 还是上一版。
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
from datetime import datetime
from pathlib import Path

import psycopg2

from common import ROOT
from source_manifest import SNAP, ensure_table as ensure_manifest

META_DDL = """
CREATE TABLE IF NOT EXISTS v5_meta (
    id integer PRIMARY KEY CHECK (id = 1),
    data_version text NOT NULL,
    run_id text,
    ontology_version text,
    ontology_sha text,
    source_count integer,
    chunk_count integer,
    doc_count integer,
    sources_new integer,
    sources_changed integer,
    sources_deleted integer,
    built_at timestamptz NOT NULL DEFAULT now()
)
"""


def _pg():
    return psycopg2.connect(dbname=os.environ.get("V5_PG_DB", "v5"),
                            user=os.environ.get("V5_PG_USER", "postgres"),
                            host=os.environ.get("V5_PG_HOST", "127.0.0.1"),
                            port=int(os.environ.get("V5_PG_PORT", "5432")),
                            connect_timeout=5)


def _notify_cache_clear() -> None:
    """告诉在跑的服务「数据版本变了，清缓存」（没起就跳过；C 类进程内常量清不掉，要重启）。"""
    import urllib.request
    tok = os.environ.get("V5_MCP_TOKEN", "").strip()
    if not tok:
        p = Path.home() / ".v5_mcp_token"
        try:
            if p.exists():
                tok = p.read_text(encoding="utf-8").strip()
        except Exception:  # noqa: BLE001
            tok = ""
    targets = [("mcp", os.environ.get("V5_MCP_CLEAR_URL", "http://127.0.0.1:8771/cache/clear")),
               ("experience", os.environ.get("V5_EXP_CLEAR_URL", "http://127.0.0.1:8787/api/cache/clear"))]
    for name, url in targets:
        try:
            req = urllib.request.Request(url, data=b"{}", method="POST",
                                         headers={"Content-Type": "application/json", "X-V5-Token": tok or ""})
            with urllib.request.urlopen(req, timeout=5) as r:
                body = r.read().decode("utf-8", "replace")[:160]
            print(f"  清缓存 {name}: HTTP {r.status} {body}")
        except Exception as e:  # noqa: BLE001
            print(f"  清缓存 {name} 没成功（没起/不可达）：{type(e).__name__}: {str(e)[:80]}")


def _ontology_info() -> tuple[str | None, str | None]:
    p = ROOT / "ontology" / "v5_ontology.json"
    try:
        raw = p.read_bytes()
        ver = json.loads(raw.decode("utf-8")).get("ontology_version")
        return ver, hashlib.sha256(raw).hexdigest()[:16]
    except Exception:  # noqa: BLE001
        return None, None


def main() -> int:
    snap = None
    if SNAP.exists():
        try:
            snap = json.loads(SNAP.read_text(encoding="utf-8"))
        except Exception as e:  # noqa: BLE001
            print("读源清单快照失败：%s" % str(e)[:160])
    if snap is None:
        print("！没有源清单快照（0_sources 没跑/没写成），只写 v5_meta，不动清单")

    rid = os.environ.get("V5_PIPELINE_RUN_ID") or (snap or {}).get("run_id") or datetime.now().strftime("%Y%m%d-%H%M%S")
    c = _pg()
    cur = c.cursor()
    ensure_manifest(cur)
    cur.execute(META_DDL)

    if snap is not None:
        entries = snap.get("entries") or {}
        up_sql = """INSERT INTO v5_source_manifest
                        (source, sha256, size_bytes, mtime, status, first_seen, last_seen, last_changed_at, last_run_id)
                    VALUES (%s, %s, %s, %s, 'present', now(), now(), now(), %s)
                    ON CONFLICT (source) DO UPDATE SET
                        sha256 = EXCLUDED.sha256,
                        size_bytes = EXCLUDED.size_bytes,
                        mtime = EXCLUDED.mtime,
                        status = 'present',
                        last_seen = now(),
                        last_changed_at = CASE WHEN v5_source_manifest.sha256 IS DISTINCT FROM EXCLUDED.sha256
                                               THEN now() ELSE v5_source_manifest.last_changed_at END,
                        last_run_id = EXCLUDED.last_run_id"""
        for s, v in entries.items():
            mt = v.get("mtime")
            cur.execute(up_sql, (s, v["sha256"], v.get("size"),
                                 (datetime.fromtimestamp(mt).astimezone() if mt else None), rid))
        deleted = snap.get("deleted") or []
        if deleted:
            cur.execute(
                "UPDATE v5_source_manifest SET status='deleted', last_run_id=%s WHERE source = ANY(%s)",
                (rid, deleted),
            )

    cur.execute("SELECT count(*), count(DISTINCT doc_id) FROM v5_chunks")
    chunk_count, doc_count = cur.fetchone()
    ont_ver, ont_sha = _ontology_info()
    src_count = snap.get("count") if snap is not None else None
    n_new = len((snap or {}).get("new") or []) if snap is not None else None
    n_chg = len((snap or {}).get("changed") or []) if snap is not None else None
    n_del = len((snap or {}).get("deleted") or []) if snap is not None else None

    prev = None
    try:
        cur.execute("SELECT data_version, chunk_count, source_count FROM v5_meta WHERE id=1")
        prev = cur.fetchone()
    except Exception:  # noqa: BLE001
        c.rollback()
        cur.execute(META_DDL)

    cur.execute(
        """INSERT INTO v5_meta
               (id, data_version, run_id, ontology_version, ontology_sha,
                source_count, chunk_count, doc_count, sources_new, sources_changed, sources_deleted, built_at)
           VALUES (1, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, now())
           ON CONFLICT (id) DO UPDATE SET
               data_version = EXCLUDED.data_version, run_id = EXCLUDED.run_id,
               ontology_version = EXCLUDED.ontology_version, ontology_sha = EXCLUDED.ontology_sha,
               source_count = EXCLUDED.source_count, chunk_count = EXCLUDED.chunk_count,
               doc_count = EXCLUDED.doc_count, sources_new = EXCLUDED.sources_new,
               sources_changed = EXCLUDED.sources_changed, sources_deleted = EXCLUDED.sources_deleted,
               built_at = now()""",
        (rid, rid, ont_ver, ont_sha, src_count, chunk_count, doc_count, n_new, n_chg, n_del),
    )
    c.commit()
    c.close()

    print(f"v5_meta：data_version={rid} 本体={ont_ver}({ont_sha}) 源={src_count} 块={chunk_count} 文档={doc_count} "
          f"diff 新={n_new} 变={n_chg} 删={n_del}")
    if prev:
        print(f"  上一版：data_version={prev[0]} 块={prev[1]} 源={prev[2]}")
    _notify_cache_clear()
    return 0


if __name__ == "__main__":
    sys.exit(main())
