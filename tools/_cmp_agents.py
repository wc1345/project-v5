"""同一批问题，手写版 vs LangChain 版：耗时、工具调用次数、答得对不对（人工看）。"""
import sys
import time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src_v4"))

import agent_v4  # noqa: E402
import lc_agent  # noqa: E402

QS = [
    ("陈屿", "RSK-0001 是什么风险"),
    ("许白", "PR#192 评审提了几条建议"),
    ("陈屿", "两条产品线加起来毛利多少"),
]

print(f"{'版本':10} {'秒':>6} {'工具':>4}　问题")
for role, q in QS:
    row = []
    t = time.time()
    old = agent_v4.ask(role, q, verbose=False)
    row.append(("手写", time.time() - t, len(old.get("trace") or []), old.get("结论", "")[:60]))
    t = time.time()
    new = lc_agent.ask(role, q, verbose=False)
    row.append(("LC", time.time() - t, len(new.get("trace") or []), new.get("结论", "")[:60]))
    print(f"· {q}")
    for name, sec, n, concl in row:
        print(f"  {name:8} {sec:6.1f} {n:4}　{concl}")
