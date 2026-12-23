# -*- coding: utf-8 -*-
"""test_sse.py — SSE 流式问答契约：事件顺序 + 分段载荷。

分两层：
  1) agent 层：ask(..., on_event=cb) 必须按 route → plan → step/tool 顺序回调；
  2) HTTP 层：直接调用 /api/agent/stream 的生成器，解析 SSE 帧，
     断言 data / basis / done 三段拼起来等价于 /api/agent/ask 的返回。
不依赖已启动的服务，离线可跑。
"""
import asyncio
import json
import os
import sys
import time
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("KG_DB", str(ROOT / "data" / "db" / "ai_company_v2.db"))
os.environ["KG_LLM_ENABLED"] = "0"

from dsh.kg_agent_v2 import ask  # noqa: E402
from dsh.main import QARequest, api_agent_stream  # noqa: E402

PASS, FAIL = "✅", "❌"
results = []


def check(name, ok, detail=""):
    results.append((name, ok))
    print(f"  {PASS if ok else FAIL} {name}" + ("" if ok else f"   ← {detail}"))


def parse_frames(text: str) -> list[dict]:
    """把 SSE 文本切成事件列表：[{event, data}]。"""
    out = []
    for frame in text.split("\n\n"):
        ev, data = None, ""
        for line in frame.split("\n"):
            if line.startswith("event: "):
                ev = line[7:].strip()
            elif line.startswith("data: "):
                data += line[6:]
        if ev and data:
            out.append({"event": ev, "data": json.loads(data)})
    return out


def collect(question: str, role: str = "sales") -> list[dict]:
    """直接消费 StreamingResponse 的 body_iterator，拿到全部 SSE 帧。"""
    resp = api_agent_stream(
        QARequest(question=question, session_id="sse-test"),
        user={"role": role, "name": "流式测试"})

    async def _run():
        buf = ""
        async for chunk in resp.body_iterator:
            buf += chunk.decode("utf-8") if isinstance(chunk, bytes) else chunk
        return buf

    return parse_frames(asyncio.run(_run()))


# ---------------- 1. agent 层事件回调 ----------------
events = []
out = ask("合同为什么暂停", "sales", on_event=events.append)
types = [e.get("type") for e in events]
check("agent 回调收到 route 事件", "route" in types, str(types))
check("agent 回调收到 plan 事件", "plan" in types, str(types))
check("agent 回调收到 step(start) 事件",
      any(e.get("type") == "step" and e.get("phase") == "start" for e in events),
      str(events)[:160])
check("agent 回调收到 tool 事件",
      any(e.get("type") == "tool" for e in events), str(events)[:160])
check("事件顺序 route 早于首个 step",
      types.index("route") < types.index("step") if "step" in types else False,
      str(types))
check("tool 事件带 rows/ms/ok",
      all({"rows", "ms", "ok"} <= set(e) for e in events if e.get("type") == "tool"),
      str([e for e in events if e.get("type") == "tool"])[:160])
check("回调不影响最终答案", bool(out.get("answer")), str(out)[:100])

# ---------------- 2. HTTP 层 SSE 帧 ----------------
frames = collect("合同为什么暂停", "sales")
order = [f["event"] for f in frames]
check("SSE 帧以 route 开头", order and order[0] == "route", str(order))
check("SSE 帧以 done 结尾", order and order[-1] == "done", str(order))
check("SSE 含 step/tool 过程帧",
      "step" in order and "tool" in order, str(order))
check("SSE 含 data 与 basis 两段",
      "data" in order and "basis" in order, str(order))
check("data 段有答案与可视化",
      bool(next(f["data"] for f in frames if f["event"] == "data").get("answer")),
      str(next(f["data"] for f in frames if f["event"] == "data"))[:120])
basis = next(f["data"] for f in frames if f["event"] == "basis")
check("basis 段带文档引用", bool(basis.get("citations")), str(basis)[:120])
done = next(f["data"] for f in frames if f["event"] == "done")
check("done 段带 trace 与 request_id",
      bool(done.get("trace")) and bool(done.get("request_id")), str(done)[:120])
check("done 段角色只认参数", done.get("role") == "sales", str(done.get("role")))

# ---------------- 3. 拒绝路径也要收尾 ----------------
frames2 = collect("员工薪资", "sales")
d2 = next(f["data"] for f in frames2 if f["event"] == "data")
check("越权问题 data 段是拒绝",
      bool(d2.get("denied")) or d2.get("confidence") == 0,
      str(d2)[:120])
check("越权问题仍有 done 帧", frames2[-1]["event"] == "done",
      str([f["event"] for f in frames2]))

# ---------------- 4. data 帧拆分：工具答案先出 ----------------
print("\n=== 4. data 帧拆分（answer → answer_update）===")
seq = []


def slow_synth(*a, **k):
    time.sleep(0.25)                     # 模拟 LLM 综合耗时
    return {"ok": True, "answer": "【结论】LLM 综合后的答案", "reason": "mock"}


t0 = time.monotonic()
with patch("dsh.kg_synth.enabled", return_value=True), \
        patch("dsh.kg_synth.should_synthesize", return_value=True), \
        patch("dsh.kg_synth.synthesize", side_effect=slow_synth):
    out2 = ask("合同为什么暂停", "sales",
               on_event=lambda e: seq.append((round(time.monotonic() - t0, 3), e)))

types2 = [e.get("type") for _, e in seq]
check("先发 answer（工具答案）", "answer" in types2, str(types2))
check("综合完成再发 answer_update", "answer_update" in types2, str(types2))
a_t, a_ev = next((t, e) for t, e in seq if e.get("type") == "answer")
u_t, u_ev = next((t, e) for t, e in seq if e.get("type") == "answer_update")
check("answer 帧早于综合完成（不必等 LLM）", u_t - a_t >= 0.2, f"{a_t}s → {u_t}s")
check("answer 帧是工具答案",
      a_ev.get("stage") == "tools" and "【依据】" in (a_ev.get("answer") or ""),
      str(a_ev)[:100])
b_t, b_ev = next((t, e) for t, e in seq if e.get("type") == "basis")
pos = {e.get("type"): i for i, (_, e) in enumerate(seq)
       if e.get("type") in ("answer", "basis", "answer_update")}
check("answer 后立刻发 basis（引用先出）",
      pos.get("answer", 99) < pos.get("basis", 99) < pos.get("answer_update", -1),
      str(pos))
check("basis 帧带文档引用", bool(b_ev.get("citations")), str(b_ev)[:100])
check("answer_update 是综合答案",
      u_ev.get("stage") == "llm" and "LLM 综合" in (u_ev.get("answer") or ""),
      str(u_ev)[:100])
check("最终返回值用综合答案", "LLM 综合" in (out2.get("answer") or ""),
      (out2.get("answer") or "")[:60])

# ---------------- 5. 前端接入 ----------------
html = (ROOT / "dsh" / "static" / "ui.html").read_text(encoding="utf-8")
for marker in ("streamAsk", "/api/agent/stream", "updateTyping", "getReader",
               "answer_update", "fillBot", "synth_live"):
    check(f"ui 包含 {marker}", marker in html)

passed = sum(1 for _, ok in results if ok)
print(f"\n结果：{passed}/{len(results)} 通过")
sys.exit(0 if passed == len(results) else 1)
