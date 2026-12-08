"""把可见性写进 v3_chunks，并给每个角色验一遍「能查到什么」。

可见性不在文档里推——owner 是写文档的人，不是能看的人。所以手标一份 visibility.json，
这里只负责灌进去 + 按角色查一遍验证。

跑：
  E:/项目/.venv/Scripts/python.exe src_v3/apply_visibility.py
  ... --check  dept:SRE   只看这个角色能查到哪些块
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import psycopg2

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = Path(__file__).resolve().parent.parent
VIS = ROOT / "data" / "company" / "visibility.json"
DB = "selfnotes"


def load() -> dict:
    v = json.loads(VIS.read_text(encoding="utf-8"))
    return {k: val for k, val in v.items() if not k.startswith("_")}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", default="")
    args = ap.parse_args()

    vis = load()
    conn = psycopg2.connect(dbname=DB, user="postgres")
    cur = conn.cursor()

    if not args.check:
        cur.execute("ALTER TABLE v3_chunks ADD COLUMN IF NOT EXISTS visibility text[]")
        cur.execute("SELECT DISTINCT doc_id FROM v3_chunks")
        docs = [r[0] for r in cur.fetchall()]
        missing = [d for d in docs if d not in vis]
        for d in docs:
            v = vis.get(d, [])
            cur.execute("UPDATE v3_chunks SET visibility=%s WHERE doc_id=%s", (v, d))
        conn.commit()
        cur.execute("SELECT doc_id, visibility, count(*) FROM v3_chunks GROUP BY 1,2 ORDER BY 1")
        print(f"{'文档':34s} 可见性                          块")
        for d, v, n in cur.fetchall():
            print(f"{d[:32]:34s} {str(v):30s} {n}")
        print(f"\n未标注文档: {missing or '无'}")
        conn.close()
        return 1 if missing else 0

    role = args.check
    cur.execute(
        "SELECT doc_id, count(*) FROM v3_chunks "
        "WHERE 'all' = ANY(visibility) OR %s = ANY(visibility) GROUP BY 1 ORDER BY 1", (role,))
    rows = cur.fetchall()
    print(f"角色 {role} 能查到 {sum(n for _, n in rows)} 块，来自 {len(rows)} 份文档：")
    for d, n in rows:
        print(f"  {d}  {n}")
    conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
