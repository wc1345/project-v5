"""一条命令自检：现在这个环境，明天能不能开讲。

    E:/项目/.venv/Scripts/python.exe 1/src/health_check.py

只读：不建库、不入库、不调模型、不花钱。每项一个 PASS/FAIL，最后一行给结论。
数变了要当回事：卡片上写的是 1044 节点 / 1035 边（12-06 13:10 定稿）。
图上不是这个数，说明有人重建过图——先确认新图，再改卡片，别拿旧数上台阶。
"""
import json
import os
import socket
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent.parent      # E:\项目
KG = ROOT / "知识图谱"
sys.path.insert(0, str(KG))

NODES, EDGES, NOTES, CHUNKS, EVAL_N = 1044, 1035, 598, 715, 20
results = []


def check(name, fn):
    try:
        ok, detail = fn()
    except Exception as e:  # 连不上、没起、文件坏了，都算这条没过
        ok, detail = False, f"{type(e).__name__}: {e}"
    results.append((name, ok, detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name} — {detail}", flush=True)
    return ok


def f_files():
    need = {
        "1/data/eval/eval_set.jsonl": "评测 20 题",
        "1/docs/评测-2026-12-06.md": "评测报告",
        "1/docs/对照-agent-vs-检索.md": "两入口对照表",
        "1/docs/PPT稿-给做PPT的AI.md": "PPT 稿",
        "1/docs/过程梳理-1203到1206.md": "过程梳理",
        "知识图谱/retrieval.py": "检索层",
        "知识图谱/ask_rules.py": "规则入口",
    }
    miss = [f"{p}（{w}）" for p, w in need.items() if not (ROOT / p).exists()]
    if miss:
        return False, "缺 " + "；".join(miss)
    n = sum(1 for ln in open(ROOT / "1/data/eval/eval_set.jsonl", encoding="utf-8") if ln.strip())
    return n == EVAL_N, f"文件齐，评测集 {n} 题" + ("" if n == EVAL_N else f"（卡片上是 {EVAL_N}）")


def f_pg():
    import psycopg2
    conn = psycopg2.connect(dbname="selfnotes", user="postgres")
    try:
        cur = conn.cursor()
        cur.execute("SELECT count(*) FROM ul_chunks")
        n = cur.fetchone()[0]
    finally:
        conn.close()
    return n == CHUNKS, f"ul_chunks {n} 块" + ("" if n == CHUNKS else f"（卡片上是 {CHUNKS}）")


def f_neo4j():
    import retrieval as R
    conn = R.connect()
    try:
        nodes = conn.run("MATCH (n:UL) RETURN count(n) AS n").single()["n"]
        edges = conn.run("MATCH (:UL)-[r]-() RETURN count(r) AS n").single()["n"] // 2
        notes = conn.run("MATCH (n:Note) RETURN count(n) AS n").single()["n"]
    finally:
        conn.close()
    detail = f"UL {nodes} 节点 / {edges} 边；v1 :Note {notes} 个"
    bad = []
    if edges != EDGES:
        bad.append(f"边 {edges}≠{EDGES}")
    if nodes != NODES:
        bad.append(f"节点 {nodes}≠{NODES}")
    if notes != NOTES:
        bad.append(f"v1 {notes}≠{NOTES}")
    return not bad, detail + ("（" + "，".join(bad) + "）" if bad else "")


def f_resolve():
    import retrieval as R
    conn = R.connect()
    try:
        got = []
        for s in ["SAM 3 能做哪些任务", "训练的时候显存不够怎么办"]:
            got.append(R.resolve(s, conn)["name"] or "（没认出）")
    finally:
        conn.close()
    return all(x != "（没认出）" for x in got), "认出：" + " / ".join(got)


def f_rules():
    import ask_rules
    r = ask_rules.answer("SAM 3 能做哪些任务")
    ok = bool(r.get("ok")) and r.get("n", 0) > 0
    return ok, f"{r.get('name', '?')}，出 {r.get('n', 0)} 条边"


def f_web():
    """网页不是必过的：不起它，规则入口和 agent 也都在。只报状态，不拦。"""
    s = socket.socket()
    s.settimeout(0.5)
    up = s.connect_ex(("127.0.0.1", 8801)) == 0
    s.close()
    return up, "8801 在跑（网页可直接演示）" if up else "8801 没起；要演示网页先起 web_v2.py，不影响讲数"


print(f"自检 E:\项目  {__import__('datetime').datetime.now():%Y-%m-%d %H:%M}")
print("—" * 60)
check("文件齐不齐", f_files)
check("PostgreSQL 向量表", f_pg)
check("Neo4j 图（:UL）", f_neo4j)
check("实体链接（两句话）", f_resolve)
check("规则入口答一问", f_rules)
up, msg = f_web()
print(f"  [{'INFO' if not up else 'PASS'}] 网页 8801 — {msg}")
print("—" * 60)
fails = [n for n, ok, _ in results if not ok]
if not fails:
    print("结论：都能跑。可以讲。")
    sys.exit(0)
print("结论：上面 {} 条没过（{}）。修完再讲。".format(len(fails), "、".join(fails)))
sys.exit(1)
