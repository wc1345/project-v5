"""单跑两题，看完整答案（排查金标对不上时用）。"""
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src_v4"))
import agent_v4 as A

for role, q in [("陈屿", "PD 分离调度骨架是谁引入的"),
                ("陈屿", "谁把向量检索的批量查询合到一起的")]:
    r = A.ask(role, q, verbose=True)
    print(A.render(r))
    print("-" * 70)
