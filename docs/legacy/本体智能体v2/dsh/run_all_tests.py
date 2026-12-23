# -*- coding: utf-8 -*-
"""run_all_tests.py — 全量回归入口

多个套件分开跑，最后一个汇总表（qa / security / viz / data / http / p0 /
ontology / build / p25 / semantic / tools / p3 / p35 / p36 / p37 / p4 / p5 / rerank / l5 / g1 / p6 / audit / acceptance /
agent / agentv2 / legacy_agent / sse / mcp / complex）。新增套件只需在 SUITES 里登记。

用法：
  cd D:\\企业本体智能体\\本体智能体v2
  .\\.venv\\Scripts\\python.exe dsh\\run_all_tests.py
  .\\.venv\\Scripts\\python.exe dsh\\run_all_tests.py --only security
"""
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE.replace("dsh", "")) if False else os.path.dirname(HERE)
SUITES = [
    ("qa", "test_qa.py", "问答行为"),
    ("security", "test_security.py", "安全与权限"),
    ("viz", "test_viz.py", "可视化契约"),
    ("data", "test_data.py", "数据自洽"),
    ("http", "test_http.py", "HTTP 冒烟（需服务）"),
    ("p0", "test_p0.py", "数值真值门禁"),
    ("ontology", "test_ontology.py", "本体层契约"),
    ("build", "test_build.py", "P2 构建契约"),
    ("p25", "test_p25.py", "P2.5 业务表回填"),
    ("semantic", "test_semantic.py", "语义层契约"),
    ("tools", "test_tools.py", "工具层闸门"),
    ("p3", "test_p3.py", "P3 语义/工具/agent"),
    ("p35", "test_p35.py", "P3.5 agent 主选工具"),
    ("p36", "test_p36.py", "P3.6 工具调用契约"),
    ("p37", "test_p37.py", "P3.7 空结果分型降级"),
    ("p4", "test_p4.py", "P4 文档通道"),
    ("p5", "test_p5.py", "P5 向量通道"),
    ("rerank", "test_rerank.py", "精排触发规则"),
    ("l5", "test_l5.py", "L5 引用/轨迹"),
    ("g1", "test_g1.py", "G1 语料增量门禁"),
    ("p6", "test_p6.py", "P6 LLM 综合回答"),
    ("audit", "test_audit.py", "审计与健康检查"),
    ("acceptance", "test_acceptance.py", "验收集冒烟"),
    ("agentv2", "test_agent_v2.py", "生产 agent（v2）复杂题"),
    ("legacy_agent", "test_legacy_agent.py", "旧 agent 回归（生产未用）"),
    ("sse", "test_sse.py", "SSE 流式问答"),
    ("mcp", "test_mcp.py", "MCP stdio 工具集"),
    ("complex", "test_complex.py", "复杂题基线（不阻断）"),
]


def main(argv):
    only = None
    if "--only" in argv:
        i = argv.index("--only")
        only = argv[i + 1] if i + 1 < len(argv) else None

    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    env.setdefault("KG_DB", os.path.join(ROOT, "data", "db", "ai_company_v2.db"))

    rows, failed = [], []
    for key, script, desc in SUITES:
        if only and only != key:
            continue
        path = os.path.join(HERE, script)
        print(f"\n{'=' * 72}\n  套件 {key} — {desc}（{script}）\n{'=' * 72}")
        t0 = time.time()
        p = subprocess.run([sys.executable, path], cwd=ROOT, env=env,
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
        out = (p.stdout or "") + (p.stderr or "")
        print(out.rstrip())
        dt = time.time() - t0
        # 从输出里抠 "结果：x/y 通过"
        passed = total = None
        for line in out.splitlines():
            if "结果：" in line and "/" in line:
                try:
                    frac = line.split("结果：")[1].split("通过")[0].strip()
                    a, b = frac.split("/")
                    passed, total = int(a), int(b)
                except ValueError:
                    pass
        rows.append((key, desc, passed, total, dt, p.returncode == 0))
        if p.returncode != 0:
            failed.append(key)

    print(f"\n{'=' * 72}\n  汇总\n{'=' * 72}")
    print(f"  {'套件':<12}{'说明':<14}{'通过':>10}{'耗时':>9}")
    for key, desc, passed, total, dt, ok in rows:
        flag = "✅" if ok else "❌"
        print(f"  {flag} {key:<10}{desc:<12}{str(passed) + '/' + str(total):>10}{dt:>8.1f}s")
    print()
    if failed:
        print(f"  失败套件：{', '.join(failed)}")
        return 1
    print("  全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
