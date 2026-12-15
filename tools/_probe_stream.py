"""验两件事：① lc_agent.ask 的 on_step 推出来的形状对不对；② web.py 默认到底加载哪一版。"""
import os
import subprocess
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src_v4"))

# ① SSE 事件
import lc_agent  # noqa: E402

events = []
out = lc_agent.ask("陈屿", "RSK-0001 是什么风险", verbose=False,
                   on_step=lambda e: events.append(e))
print("推出去的事件：")
for e in events:
    if e["type"] == "step":
        print(f"  step  tool={e.get('tool')} args={str(e.get('args'))[:50]} n={e.get('n')}")
    else:
        print(f"  {e['type']}  结论={(e.get('data') or {}).get('结论', '')[:40]}")
print("返回的结论：", out["结论"][:60])

# ② 两版开关
code = ("import sys; sys.path.insert(0, r'%s');"
        "import web; print(web.AGENT_NAME)") % (ROOT / "src_v4")
for env, label in ((None, "默认（不设 V4_AGENT）"), ("hand", "V4_AGENT=hand")):
    e = dict(os.environ)
    e.pop("V4_AGENT", None)
    if env:
        e["V4_AGENT"] = env
    r = subprocess.run([sys.executable, "-c", code], env=e, capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    print(f"{label:24} -> {(r.stdout or r.stderr).strip().splitlines()[-1] if (r.stdout or r.stderr).strip() else '（无输出）'}")
