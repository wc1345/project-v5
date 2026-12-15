"""量一次问答的时间都花在哪儿：连接、目录、检索、精排、模型往返，各占多少。"""
import json
import sys
import time

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, r"E:\项目\1\src_v4")

from mcp_client import ToolClient  # noqa: E402

URL = "http://127.0.0.1:8765/mcp"
Q = "RSK-0001 是什么风险"


def 计时(标签, fn):
    t = time.time()
    r = fn()
    dt = time.time() - t
    print(f"  {标签:24s} {dt:6.2f}s")
    return dt, r


print("① MCP 侧")
t0 = time.time()
cli = ToolClient(url=URL, role="陈屿").connect()
print(f"  {'连接 + 初始化':22s} {time.time()-t0:6.2f}s")

计时("describe（目录）", lambda: cli.call("describe", {}))
t_ask, r_ask = 计时("ask（图检索+精排）", lambda: cli.call("ask", {"q": Q}))
t_doc, r_doc = 计时("search_docs（向量检索）", lambda: cli.call("search_docs", {"q": Q, "k": 4}))
print(f"     ask 返回：entities {len(r_ask.get('entities') or [])}｜facts {len(r_ask.get('facts') or [])}")

print("\n② 再跑一遍，看有没有缓存作用")
计时("ask 第二次", lambda: cli.call("ask", {"q": Q}))
计时("search_docs 第二次", lambda: cli.call("search_docs", {"q": Q, "k": 4}))
cli.close()

print("\n③ 模型往返本身有多慢")
import agent_v4  # noqa: E402

def 模型(提示, n=1):
    t = time.time()
    out = agent_v4.call_model([{"role": "user", "content": 提示}], force=True)
    return time.time() - t, out

t1, _ = 计时("模型：一句短问（空系统提示）", lambda: 模型("用一句话说你好")[0])
长系统 = "你是助理。" + "规则：" * 200
t2, _ = 计时("模型：带长系统提示", lambda: agent_v4.call_model(
    [{"role": "system", "content": 长系统}, {"role": "user", "content": "用一句话说你好"}], force=True)[0])

print(f"\n④ 估算：一次问答 = MCP 串行三次 + 模型往返")
print(f"   MCP 一遍（describe+ask+docs）= {t0*0+0:.0f} → {sum([0]):.0f}")
print(f"   实际：describe {0:.1f}s + ask {t_ask:.1f}s + docs {t_doc:.1f}s"
      f" ≈ {t_ask + t_doc:.1f}s（不含模型）")
print(f"   模型往返 {min(t1, t2):.1f}s × 2~3 次 = {min(t1,t2)*2:.1f}~{min(t1,t2)*3:.1f}s")
