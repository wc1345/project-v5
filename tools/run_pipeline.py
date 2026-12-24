# -*- coding: utf-8 -*-
"""V5 数据处理一条龙：按阶段依次跑，每跑完一个阶段就把状态写进 pipeline_runs。

    python tools/run_pipeline.py                 # 从头全跑（约几分钟）
    python tools/run_pipeline.py --list          # 看有哪些阶段
    python tools/run_pipeline.py --start 5_vec   # 从某一阶段开始往后
    python tools/run_pipeline.py --only 8_ontology,9_selfcheck
    python tools/run_pipeline.py --skip 4_pdf
    python tools/run_pipeline.py --resume        # 接着最近一条没跑完的运行继续
    python tools/run_pipeline.py --resume 20261222-160000   # 续指定的一条

约定：
  · 跑之前先把看图服务（graph_view.py）停了——它占着 Kuzu 文件
  · 阶段 5/6/7 都是先建到新表/新目录再原子切换，失败不坏旧数据
  · 每次运行的日志写 data/v5/logs/pipeline_<run_id>.log（续跑沿用同一个文件）
  · 开跑时就往 pipeline_runs 写一条 status='running'（含 planned 阶段列表），
    每完成一个阶段把结果拼进 stages；进程被杀时 DB 里留着 running 和已完成的阶段，
    --resume 就按 planned 里第一个不是 ok 的阶段接着跑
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
# 6_graph_incr 2026-12-24 撤出默认阶段：图只补不删会跟源表越走越远（一份合同新旧两个数并排挂着）。
#   现在图只走全量 6_graph；真要增量就手动 python tools/build_graph_kuzu_incr.py。
STAGES = [
    ("0_sources", "tools/source_manifest.py", "源清单：数据目录 sha256 + new/changed/deleted 差异"),
    ("0_dict", "tools/build_jieba_dict.py", "jieba 用户词典"),
    ("1_schema", "tools/schema_probe.py", "字段级 schema：主键/外键/类型"),
    ("2_pg", "tools/pg_import.py", "业务表导入 PG v5"),
    ("3_md", "tools/chunk_md.py", "N0 叙事 md → 小节/摘要块"),
    ("4_pdf", "tools/parse_pdf.py", "合同 PDF → 文本块"),
    ("4_docs", "tools/parse_docs.py", "docx/xlsx/log → 文本块"),
    ("4_inbox", "tools/inbox_entry.py", "inbox 入口：文件 + 标记对话 → inbox_chunks.jsonl + 候选"),
    ("5_vec", "tools/vec_build_v5.py", "所有块（md/pdf/docs/inbox）编码进 pgvector"),
    ("6_graph", "tools/build_graph_kuzu.py", "Kùzu 建图（实体节点 + 58 类关系边）"),
    ("7_detail", "tools/build_detail_summaries.py", "明细摘要 1,847 条进向量"),
    ("7_permissions", "tools/apply_permissions_v5.py", "权限包 + 文档块 permission 打标（inbox 保留自身）"),
    ("7_fts", "tools/build_fts_v5.py", "关键词索引：jieba 分词 → tsvector + GIN"),
    ("7_registry", "tools/build_registry.py", "注册表 + 别名证据 + 冲突表"),
    ("7_semantic", "tools/semantic_alias.py", "语义别名（bge-m3 相似度 + 规则拦截）"),
    ("8_ontology", "tools/build_ontology.py", "本体版本化（ontology_version）"),
    ("9_selfcheck", "tools/selfcheck_v5.py", "自检回归 16 项（多一条孤儿块检查）"),
    ("10_meta", "tools/write_v5_meta.py", "收尾：提交源清单 + 写 v5_meta 数据版本"),
]
STAGE_MAP = {s[0]: s for s in STAGES}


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


def _pg():
    import psycopg2
    return psycopg2.connect(dbname="v5", user="postgres", host="127.0.0.1")


def _ensure_table(cur):
    cur.execute("""CREATE TABLE IF NOT EXISTS pipeline_runs (
        run_id text primary key, started_at timestamptz, finished_at timestamptz,
        status text, stages jsonb, ontology_version text, git_commit text)""")
    cur.execute("ALTER TABLE pipeline_runs ADD COLUMN IF NOT EXISTS planned jsonb")


def _ontology_version():
    try:
        return json.load(open(ROOT / "ontology" / "v5_ontology.json", encoding="utf-8")).get("ontology_version")
    except Exception:
        return None


def _git_commit():
    try:
        return subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT,
                              capture_output=True, text=True, timeout=10).stdout.strip()
    except Exception:
        return None


def record_start(run_id, started, planned):
    """开跑时先插一条 running，亮出计划跑哪些阶段。"""
    try:
        c = _pg()
        cur = c.cursor()
        _ensure_table(cur)
        cur.execute("""INSERT INTO pipeline_runs
            (run_id, started_at, status, stages, planned, ontology_version, git_commit)
            VALUES (%s,%s,'running','[]'::jsonb,%s,%s,%s)""",
                    (run_id, started, json.dumps(planned, ensure_ascii=False),
                     _ontology_version(), _git_commit()))
        c.commit()
        c.close()
    except Exception as e:
        print("（pipeline_runs 没记上 running：%s）" % str(e)[:80])


def record_stage(run_id, res):
    """一个阶段跑完就把这条结果追加进 stages（每阶段一次提交）。"""
    try:
        c = _pg()
        cur = c.cursor()
        cur.execute("""UPDATE pipeline_runs
                       SET stages = coalesce(stages, '[]'::jsonb) || %s::jsonb
                       WHERE run_id = %s""",
                    (json.dumps([res], ensure_ascii=False), run_id))
        c.commit()
        c.close()
    except Exception as e:
        print("（pipeline_runs 没记上阶段 %s：%s）" % (res.get("stage"), str(e)[:80]))


def record_finish(run_id, finished, status):
    try:
        c = _pg()
        cur = c.cursor()
        cur.execute("UPDATE pipeline_runs SET finished_at=%s, status=%s WHERE run_id=%s",
                    (finished, status, run_id))
        c.commit()
        c.close()
    except Exception as e:
        print("（pipeline_runs 没记上收尾：%s）" % str(e)[:80])


def load_run(run_id=None):
    """取一条没跑完的 run：指定 run_id，或最近一条 running/failed 的。"""
    try:
        c = _pg()
        cur = c.cursor()
        _ensure_table(cur)
        c.commit()
        if run_id:
            cur.execute("SELECT run_id, planned, stages, status FROM pipeline_runs WHERE run_id=%s", (run_id,))
        else:
            cur.execute("""SELECT run_id, planned, stages, status FROM pipeline_runs
                           WHERE status IN ('running','failed') ORDER BY started_at DESC LIMIT 1""")
        row = cur.fetchone()
        c.close()
        return row
    except Exception as e:
        sys.exit("读 pipeline_runs 失败：%s" % str(e)[:120])


def stages_to_resume(row):
    """由一条未完成的 run 算出还要跑哪些阶段：planned 顺序里所有没 ok 的。"""
    run_id, planned, stages_json, status = row
    if not planned:
        planned = [s[0] for s in STAGES]        # 老记录没有 planned
    done = {x.get("stage") for x in (stages_json or []) if x.get("ok")}
    return run_id, [STAGE_MAP[k] for k in planned if k in STAGE_MAP and k not in done]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--only", default="")
    ap.add_argument("--start", default="")
    ap.add_argument("--skip", default="")
    ap.add_argument("--continue-on-error", action="store_true")
    ap.add_argument("--resume", nargs="?", const="", default=None,
                    help="接着一条没跑完的 run 继续；不带值取最近一条 running/failed 的")
    a = ap.parse_args()

    if a.list:
        for k, s, d in STAGES:
            print(f"  {k:12s} {s:32s} {d}")
        return 0

    resumed = a.resume is not None
    if resumed:
        row = load_run(a.resume or None)
        if not row:
            sys.exit("没有可续的管线运行（status=running/failed 的一条都没有）")
        run_id, stages = stages_to_resume(row)
        if not stages:
            print(f"运行 {run_id} 的计划阶段都已完成，没有要续的。")
            return 0
        started = datetime.now().astimezone()      # 这次续跑的时刻（run 的 started_at 不动）
        log_path = LOG_DIR / f"pipeline_{run_id}.log"
        try:
            c = _pg(); cur = c.cursor()
            cur.execute("UPDATE pipeline_runs SET status='running', finished_at=NULL WHERE run_id=%s", (run_id,))
            c.commit(); c.close()
        except Exception as e:
            print("（把 run 改回 running 没记上：%s）" % str(e)[:80])
    else:
        stages = which_stages(a)
        run_id = datetime.now().strftime("%Y%m%d-%H%M%S")
        log_path = LOG_DIR / f"pipeline_{run_id}.log"
        started = datetime.now().astimezone()
        record_start(run_id, started, [s[0] for s in stages])

    LOG_DIR.mkdir(parents=True, exist_ok=True)
    os.environ["V5_PIPELINE_RUN_ID"] = run_id      # 0_sources/10_meta 等阶段子进程读它当 data_version

    if any(s[0] == "6_graph" for s in stages) and not ensure_view_stopped():
        sys.exit(1)

    results = []
    failed = False
    with open(log_path, "a" if resumed else "w", encoding="utf-8") as log:
        head = (f"== 管线运行 {run_id}{'（续跑）' if resumed else ''} | python {PY} | {len(stages)} 个阶段 ==")
        print(head); log.write("\n" + head + "\n" if resumed else head + "\n")
        log.flush()
        for key, script, desc in stages:
            t0 = time.time()
            log.write(f"\n===== {key} {script} =====\n"); log.flush()
            print(f"\n[{key}] {desc} …", flush=True)
            try:
                p = subprocess.run([PY, script], cwd=str(ROOT), capture_output=True,
                                   text=True, encoding="utf-8", errors="replace", timeout=1800)
                out = (p.stdout or "") + (p.stderr or "")
                log.write(out); log.flush()
                ok = p.returncode == 0
                tail = "\n".join(out.strip().splitlines()[-3:])
            except Exception as e:
                ok = False
                tail = str(e)
                log.write("EXCEPTION: " + tail + "\n"); log.flush()
            dt = round(time.time() - t0, 1)
            res = {"stage": key, "ok": ok, "seconds": dt, "tail": tail[-300:]}
            results.append(res)
            record_stage(run_id, res)
            print(f"    {'✓' if ok else '✗'} {dt}s | {tail.splitlines()[-1] if tail else ''}")
            if not ok:
                failed = True
                if not a.continue_on_error:
                    print("   失败，停在这里（--continue-on-error 可继续，或 --resume 从断点续）")
                    break

    finished = datetime.now().astimezone()
    status = "failed" if failed else "ok"
    record_finish(run_id, finished, status)
    print(f"\n== 结束：{status} | 日志 {log_path} ==")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
