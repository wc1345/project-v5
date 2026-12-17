"""V5 表格适配器（第一阶段只提供目录；find_rows/aggregate 在第二阶段接入）。"""
from __future__ import annotations

import os
from typing import Any

import psycopg2

DB_KW = {
    "dbname": os.getenv("V5_PG_DB", "v5"),
    "user": os.getenv("V5_PG_USER", "postgres"),
    "host": os.getenv("V5_PG_HOST", "127.0.0.1"),
    "port": int(os.getenv("V5_PG_PORT", "5432")),
}
_PASSWORD = os.getenv("V5_PG_PASSWORD")
if _PASSWORD:
    DB_KW["password"] = _PASSWORD

SPECIAL_TABLES = {
    "v5_chunks",
    "entity_registry",
    "alias_evidence",
    "alias_conflicts",
    "entity_candidates",
    "_ingest_log",
    "pipeline_runs",
}


def catalog() -> dict[str, Any]:
    conn = psycopg2.connect(**DB_KW)
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT table_name FROM information_schema.tables
                WHERE table_schema = 'public' AND table_type = 'BASE TABLE'
                ORDER BY table_name
                """
            )
            names = [row[0] for row in cur.fetchall()]
    finally:
        conn.close()
    data_tables = [name for name in names if name not in SPECIAL_TABLES]
    return {
        "enabled": False,
        "phase": 2,
        "base_tables": data_tables,
        "base_table_count": len(data_tables),
        "note": "第一阶段只接文档与图谱；表格明细/聚合工具在第二阶段接入。",
    }
