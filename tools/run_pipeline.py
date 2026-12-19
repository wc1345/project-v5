# -*- coding: utf-8 -*-
"""V5 数据处理一条龙：按阶段依次跑，跑完把这次运行记进 pipeline_runs。

    python tools/run_pipeline.py                 # 从头全跑（约几分钟）
    python tools/run_pipeline.py --list          # 看有哪些阶段
    python tools/run_pipeline.py --start 5_vec   # 从某一阶段开始往后
    python tools/run_pipeline.py --only 8_ontology,9_selfcheck
    python tools/run_pipeline.py --skip 4_pdf

约定：
  · 跑之前先把看图服务（graph_view.py）停了——它占着 Kuzu 文件
  · 阶段 6 建图会删掉旧图文件重来；阶段 5 会重建 v5_chunks
  · 每次运行的日志写 data/v5/logs/pipeline_<时间>.log
"""
import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOG_DIR = ROOT / "data" / "v5" / "logs"
PY = sys.executable

# (键, 脚本, 说明)
STAGES = [
    ("0_dict", "tools/build_jieba_dict.py", "jieba 用户词典"),
    ("1_schema", "tools/schema_probe.py", "字段级 schema：主键/外键/类型"),
    ("2_pg", "tools/pg_import.py", "业务表导入 PG v5"),
    ("3_md", "tools/chunk_md.py", "N0 叙事 md → 小节/摘要块"),
    ("4_pdf", "tools/parse_pdf.py", "合同 PDF → 文本块"),
    ("4_docs", "tools/parse_docs.py", "docx/xlsx/log → 文本块"),
    ("4_inbox", "tools/inbox_entry.py", "inbox 入口：文件 + 标记对话 → inbox_chunks.jsonl + 候选"),
    ("5_vec", "tools/vec_build_v5.py", "所有块（md/pdf/docs/inbox）编码进 pgvector"),
    ("6_graph", "tools/build_graph_kuzu.py", "Kùzu 建图（实体节点 + 58 类关系边）"),
    ("6_graph_incr", "tools/build_graph_kuzu_incr.py", "Kùzu 图增量：只补新节点/新边（不重建）"),
    ("7_detail", "tools/build_detail_summaries.py", "明细摘要 1,847 条进向量"),
    ("7_permissions", "tools/apply_permissions_v5.py", "权限包 + 文档块 permission 打标（inbox 保留自身）"),
    ("7_fts", "tools/build_fts_v5.py", "关键词索引：jieba 分词 → tsvector + GIN"),
    ("7_registry", "tools/build_registry.py", "注册表 + 别名证据 + 冲突表"),
    ("7_semantic", "tools/semantic_alias.py", "语义别名（bge-m3 相似度 + 规则拦截）"),
    ("8_ontology", "tools/build_ontology.py", "本体版本化（ontology_version）"),
    ("9_selfcheck", "tools/selfcheck_v5.py", "自检回归 15 项"),
]


def which_stages(args):
    keys = [s[0] for s in STAGES]
    if args.only:
        want = [x.strip() for x in args.only.split(",") if x.strip()]
        bad = [w for w in want if w not in keys]
        if bad:
            sys.exit(f"未知阶段：{bad}；可选：{keys}")
        return [s for s in STAGES if s[0] in want]
    out = STAGES
    if args.start:
        if args.start not in keys:
            sys.exit(f"未知起始阶段 {args.start}；可选：{keys}")
        out = out[keys.index(args.start):]
    skip = set(x.strip() for x in (args.skip or "").split(",") if x.strip())
    return [s for s in out if s[0] not in skip]


def ensure_view_stopped():
    """看 8770 有没有人在听（graph_view 占着图文件）。"""
    import socket
    s = socket.socket()
    s.settimeout(0.5)
    try:
        s.connect(("127.0.0.1", 8770))
        print("！8770 上有看图服务在跑——它会占着 Kuzu 文件。请先关掉 graph_view.py。")
        return False
    except OSError:
        return True
    finally:
        s.close()


def record(run_id, started, finished, status, stage_results):
    """写一次运行到 PG pipeline_runs（失败就只打印，不影响主流程）。"""
    try:
        import psycopg2
        c = psycopg2.connect(dbname="v5", user="postgres", host="127.0.0.1")
        cur = c.cursor()
        cur.execute("""CREATE TABLE IF NOT EXISTS pipeline_runs (
            run_id text primary key, started_at timestamptz, finished_at timestamptz,
            status text, stages jsonb, ontology_version text, git_commit text)""")
        ont = None
        try:
            ont = json.load(open(ROOT / "ontology" / "v5_ontology.json", encoding="utf-8")).get("ontology_version")
        except Exception:
            pass
        try:
            commit = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT,
                                    capture_output=True, text=True, timeout=10).stdout.strip()
        except Exception:
            commit = None
        cur.execute("INSERT INTO pipeline_runs VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (run_id) DO NOTHING",
                    (run_id, started, finished, status, json.dumps(stage_results, ensure_ascii=False),
                     ont, commit))
        c.commit()
        c.close()
    except Exception as e:
        print("（pipeline_runs 没记上：%s）" % str(e)[:80])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--only", default="")
    ap.add_argument("--start", default="")
    ap.add_argument("--skip", default="")
    ap.add_argument("--continue-on-error", action="store_true")
    a = ap.parse_args()

    if a.list:
        for k, s, d in STAGES:
            print(f"  {k:12s} {s:32s} {d}")
        return 0

    stages = which_stages(a)
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    run_id = datetime.now().strftime("%Y%m%d-%H%M%S")
    log_path = LOG_DIR / f"pipeline_{run_id}.log"
    started = datetime.now().astimezone()

    if any(s[0] == "6_graph" for s in stages) and not ensure_view_stopped():
        sys.exit(1)

    results = []
    failed = False
    with open(log_path, "w", encoding="utf-8") as log:
        head = f"== 管线运行 {run_id} | python {PY} | {len(stages)} 个阶段 =="
        print(head); log.write(head + "\n")
        for key, script, desc in stages:
            t0 = time.time()
            log.write(f"\n===== {key} {script} =====\n"); log.flush()
            print(f"\n[{key}] {desc} …", flush=True)
            try:
                p = subprocess.run([PY, script], cwd=str(ROOT), capture_output=True,
                                   text=True, encoding="utf-8", errors="replace", timeout=1800)
                out = (p.stdout or "") + (p.stderr or "")
                log.write(out)
                ok = p.returncode == 0
                tail = "\n".join(out.strip().splitlines()[-3:])
            except Exception as e:
                ok = False
                tail = str(e)
                log.write("EXCEPTION: " + tail + "\n")
            dt = round(time.time() - t0, 1)
            results.append({"stage": key, "ok": ok, "seconds": dt, "tail": tail[-300:]})
            print(f"    {'✓' if ok else '✗'} {dt}s | {tail.splitlines()[-1] if tail else ''}")
            if not ok:
                failed = True
                if not a.continue_on_error:
                    print("   失败，停在这里（--continue-on-error 可继续）")
                    break

    finished = datetime.now().astimezone()
    status = "failed" if failed else "ok"
    record(run_id, started, finished, status, results)
    print(f"\n== 结束：{status} | 日志 {log_path} ==")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
