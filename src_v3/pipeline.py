"""P2–P4 一条管线：文档进来，本体出来。

    docs ──①切块──> chunks.jsonl ──②向量入库──> v3_chunks
                                      └──③自由抽取──> triples_raw.jsonl
                                                        └──④本体归纳──> merge_proposal.json
                                                                          └──⑤落本体──> ontology.json

⑤ 之后才是回灌入图（P5，单独一步）——不放在这里，因为重建图会动 Neo4j，
不适合每次跑数据都顺手动一次。

三条规矩：
1. **每步的产物都要能被下一步认出来**，所以每步都报数（文档/块/三元组/关系类）。
2. **不重复花冤枉钱**：产物比输入新就跳过，要重跑加 --force。抽取那步自带 --resume。
3. **失败就停**，不带着半截产物往下走——下游全建在它上面。

用法：
    python src_v3/pipeline.py                 # 从第一步跑到最后
    python src_v3/pipeline.py --from extract  # 从某步开始
    python src_v3/pipeline.py --only induce   # 只跑一步
    python src_v3/pipeline.py --force         # 全部重跑
    python src_v3/pipeline.py --list          # 只看步骤和产物时间
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

# Windows 中文控制台是 GBK，打「✓」这种符号会 UnicodeEncodeError 直接崩掉管线。
# 16:38 就是这么崩的：第⑤步本体都写成功了，死在最后一行 print。
try:
    sys.stdout.reconfigure(errors="replace")
    sys.stderr.reconfigure(errors="replace")
except Exception:
    pass

ROOT = Path(r"E:\项目\1")
SRC = ROOT / "src_v3"
PY = r"E:\项目\.venv\Scripts\python.exe"
V3 = ROOT / "data" / "v3"
DOCS = ROOT / "data" / "company" / "docs"
MANIFEST = V3 / "pipeline_run.json"

STAGES = [
    {"id": "chunk", "name": "①切块", "out": V3 / "chunks.jsonl", "inp": [DOCS],
     "how": "inproc:prep.main"},
    {"id": "vector", "name": "②向量入库", "out": None, "inp": [V3 / "chunks.jsonl"],
     "how": "sub:vec_build.py"},
    {"id": "extract", "name": "③自由抽取", "out": V3 / "triples_raw.jsonl",
     "inp": [V3 / "chunks.jsonl"], "how": "sub:extract_free.py --resume"},
    {"id": "induce", "name": "④本体归纳", "out": V3 / "merge_proposal.json",
     "inp": [V3 / "triples_raw.jsonl"], "how": "inproc:induce_ontology.main"},
    {"id": "apply", "name": "⑤落本体", "out": V3 / "ontology.json",
     "inp": [V3 / "merge_proposal.json"], "how": "inproc:apply_ontology.main"},
]


def newest(paths) -> float:
    t = 0.0
    for p in paths:
        p = Path(p)
        if p.is_dir():
            t = max([t] + [f.stat().st_mtime for f in p.glob("*.md")])
        elif p.exists():
            t = max(t, p.stat().st_mtime)
    return t


def fresh(stage, force: bool) -> bool:
    if force or stage["out"] is None:
        return False
    out = Path(stage["out"])
    if not out.exists():
        return False
    return out.stat().st_mtime >= newest(stage["inp"])


def run_inproc(target: str) -> int:
    mod, fn = target.rsplit(".", 1)          # "induce_ontology.main" 用点分，不是冒号
    sys.path.insert(0, str(SRC))
    m = __import__(mod)
    saved, sys.argv = sys.argv, [mod]        # 子步骤的 main 也解析 argv，别让它看见管线的参数
    try:
        return getattr(m, fn)() or 0
    finally:
        sys.argv = saved


def run_sub(cmd: str) -> int:
    parts = cmd.split()
    script = SRC / parts[0]
    r = subprocess.run([PY, str(script), *parts[1:]], cwd=str(ROOT))
    return r.returncode


def counts() -> dict:
    """每步跑完都报一遍，看得见东西在长。"""
    out: dict = {}
    try:
        out["blocks"] = sum(1 for l in (V3 / "chunks.jsonl").read_text(encoding="utf-8").splitlines() if l.strip())
    except Exception:
        pass
    try:
        rows = [json.loads(l) for l in (V3 / "triples_raw.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
        out["triples"] = len(rows)
        out["rel_names"] = len({r["rel"] for r in rows})
    except Exception:
        pass
    try:
        p = json.loads((V3 / "merge_proposal.json").read_text(encoding="utf-8"))
        out["rel_classes"] = len(p.get("rel") or [])
        out["ent_classes"] = len(p.get("entity_type") or [])
        out["unmerged"] = len(p.get("unmerged") or [])
    except Exception:
        pass
    try:
        import psycopg2
        c = psycopg2.connect(dbname="selfnotes", user="postgres")
        cur = c.cursor()
        cur.execute("SELECT count(*), count(visibility) FROM v3_chunks")
        n, nv = cur.fetchone()
        c.close()
        out["pg_chunks"], out["pg_with_vis"] = n, nv
    except Exception as e:
        out["pg_err"] = type(e).__name__
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="start", default="")
    ap.add_argument("--only", default="")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--list", action="store_true")
    args = ap.parse_args()

    ids = [s["id"] for s in STAGES]
    if args.list:
        for s in STAGES:
            o = s["out"]
            when = (time.strftime("%m-%d %H:%M", time.localtime(o.stat().st_mtime))
                    if o and Path(o).exists() else "（还没有）")
            print(f"{s['id']:8s} {s['name']:8s} 产物 {when}")
        print(f"\n现在：{json.dumps(counts(), ensure_ascii=False)}")
        return 0

    if args.start and args.start not in ids:
        print(f"没有这一步：{args.start}；可选 {ids}")
        return 2
    todo = STAGES
    if args.only:
        todo = [s for s in STAGES if s["id"] == args.only]
    elif args.start:
        todo = STAGES[ids.index(args.start):]

    done, failed = [], None
    for s in todo:
        if fresh(s, args.force):
            print(f"── {s['name']} 跳过：产物比输入新（要重跑加 --force）", flush=True)
            done.append({"id": s["id"], "status": "skipped"})
            continue
        print(f"── {s['name']} 开始 {time.strftime('%H:%M:%S')}", flush=True)
        t0 = time.time()
        rc = run_inproc(s["how"][7:]) if s["how"].startswith("inproc:") else run_sub(s["how"][4:])
        dt = time.time() - t0
        if rc != 0:
            print(f"✗ {s['name']} 退出码 {rc}，停在这里。下游不跑——半截产物比没有更糟。", flush=True)
            done.append({"id": s["id"], "status": f"failed rc={rc}", "sec": round(dt, 1)})
            failed = s["id"]
            break
        print(f"✓ {s['name']} 用了 {dt:.1f}s | {json.dumps(counts(), ensure_ascii=False)}", flush=True)
        done.append({"id": s["id"], "status": "ok", "sec": round(dt, 1)})

    MANIFEST.write_text(json.dumps(
        {"at": time.strftime("%Y-%m-%d %H:%M:%S"), "stages": done,
         "counts": counts(), "failed": failed}, ensure_ascii=False, indent=2), encoding="utf-8")

    if failed:
        return 1
    print("\n管线跑完。下一步是 P5 回灌入图（单独一步，要动 Neo4j）：")
    print("  python src_v3/import_graph_v3.py   # 需要 Neo4j 起着")
    return 0


if __name__ == "__main__":
    sys.exit(main())
