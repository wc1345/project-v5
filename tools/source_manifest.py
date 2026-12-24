# -*- coding: utf-8 -*-
"""阶段 0：源清单——扫数据目录算 sha256，和上一版清单比对，出 new / changed / deleted。

    python tools/source_manifest.py            # 扫描 + 比对 + 写本次快照（不写库）
    python tools/source_manifest.py --peek     # 只打印比对结果，不写快照

快照：data/v5/source_manifest_snapshot.json（带 run_id = 环境变量 V5_PIPELINE_RUN_ID）。
清单表 v5_source_manifest 只在整条管线收尾（阶段 10_meta）才提交——
半途失败/被杀，旧清单原样保留，下次比对还是对的（Graphify 的 manifest 做法）。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

import psycopg2

from common import ROOT, data_dir

SNAP = ROOT / "data" / "v5" / "source_manifest_snapshot.json"

DDL = """
CREATE TABLE IF NOT EXISTS v5_source_manifest (
    source text PRIMARY KEY,              -- 数据目录下的相对路径（正斜杠）
    sha256 text NOT NULL,
    size_bytes bigint,
    mtime timestamptz,
    status text NOT NULL DEFAULT 'present',   -- present | deleted
    first_seen timestamptz NOT NULL DEFAULT now(),
    last_seen timestamptz NOT NULL DEFAULT now(),
    last_changed_at timestamptz,
    last_run_id text
)
"""


def _pg():
    return psycopg2.connect(dbname=os.environ.get("V5_PG_DB", "v5"),
                            user=os.environ.get("V5_PG_USER", "postgres"),
                            host=os.environ.get("V5_PG_HOST", "127.0.0.1"),
                            port=int(os.environ.get("V5_PG_PORT", "5432")),
                            connect_timeout=5)


def ensure_table(cur) -> None:
    cur.execute(DDL)


def scan_sources() -> dict[str, dict]:
    base = data_dir()
    out: dict[str, dict] = {}
    for p in sorted(base.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(base).as_posix()
        h = hashlib.sha256()
        with p.open("rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        st = p.stat()
        out[rel] = {"sha256": h.hexdigest(), "size": int(st.st_size), "mtime": int(st.st_mtime)}
    return out


def load_prev() -> dict[str, tuple[str, str]]:
    """上一版清单 {source: (sha256, status)}；表不存在就当第一次。"""
    try:
        c = _pg()
        cur = c.cursor()
        ensure_table(cur)
        c.commit()
        cur.execute("SELECT source, sha256, status FROM v5_source_manifest")
        prev = {r[0]: (r[1], r[2]) for r in cur.fetchall()}
        c.close()
        return prev
    except Exception as e:  # noqa: BLE001
        print("（读旧源清单失败，按首次处理：%s）" % str(e).splitlines()[0][:120])
        return {}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--peek", action="store_true", help="只打印差异，不写快照")
    a = ap.parse_args()

    # windows 控制台/文件：强制 utf-8 输出的保护由 pipeline 调起时设 PYTHONIOENCODING
    cur_sources = scan_sources()
    prev = load_prev()

    new = [s for s in cur_sources if s not in prev]
    changed = [s for s in cur_sources if s in prev and prev[s][0] != cur_sources[s]["sha256"]]
    deleted = [s for s in prev if prev[s][1] != "deleted" and s not in cur_sources]
    unchanged = len(cur_sources) - len(new) - len(changed)

    print(f"源清单：{len(cur_sources)} 个文件（新 {len(new)} / 变 {len(changed)} / 删 {len(deleted)} / 未变 {unchanged}）")
    for tag, arr in (("新", new), ("变", changed), ("删", deleted)):
        for s in arr[:10]:
            print(f"  {tag} {s}")
        if len(arr) > 10:
            print(f"  … 还有 {len(arr) - 10} 个{tag}")

    if a.peek:
        return 0

    rid = os.environ.get("V5_PIPELINE_RUN_ID") or datetime.now().strftime("%Y%m%d-%H%M%S")
    snap = {
        "run_id": rid,
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "data_dir": str(data_dir()),
        "count": len(cur_sources),
        "new": new,
        "changed": changed,
        "deleted": deleted,
        "entries": cur_sources,
    }
    SNAP.parent.mkdir(parents=True, exist_ok=True)
    tmp = SNAP.with_name(SNAP.name + f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(snap, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, SNAP)
    print(f"快照已写：{SNAP}（run {rid}）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
