# 已退休（12-06）：评测和网页都改走 `E:/项目/知识图谱/` 那套（retrieval + ask_rules + agent_kg）。
# 这份留着备查，别再改它、也别再拿它出数。
"""agent 层：模型自己决定查几次图，再组织答案。

跟 ask_v2 的区别只有一处——
    ask_v2    一题查一次，规则选关系（便宜、快、可预测）
    这里      模型看第一步结果再决定下一步（多跳、要拆的问题才用得上）

工具就是 retriever 那三个函数，一个不多写。模型层用 requests 直连 DeepSeek，
不装 langchain-openai：这一层要的东西很少，多一个包就多一处会坏的依赖。

用法：
  E:/项目/.venv/Scripts/python.exe src/agent_v2.py "SAM 3 和 SAM 2 有什么区别"
  E:/项目/.venv/Scripts/python.exe src/agent_v2.py --batch data/questions_v2.json
"""
import json, os, re, sys
from typing import TypedDict

import requests
from langgraph.graph import END, StateGraph

import retriever as R

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
HERE = os.path.dirname(os.path.abspath(__file__))

MAX_STEPS = 4          # 再多就不像在查东西，像在转圈


def _env():
    d = {}
    for line in open(os.path.join(os.path.dirname(os.path.dirname(HERE)), ".env"), encoding="utf-8"):
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            d[k.strip()] = v.strip()
    return d


ENV = _env()
API_KEY = ENV.get("DEEPSEEK_API_KEY", "")
API_BASE = ENV.get("DEEPSEEK_BASE", "https://api.deepseek.com")


# ══════════════ 工具：就 retriever 那三个 ══════════════

TOOLS = {
    "search_node": {
        "desc": "把一句人话落到图上的一个节点。返回 name（规范名）或 cands（几个相近的候选）。",
        "args": {"query": "string，通常是问题里那个主体，如「SAM 3」"},
    },
    "expand": {
        "desc": "查一个节点周围一跳的边，每条带原文。rels 可选，只能从这八种里选："
                "CAUSES USES REQUIRES SOLVES HAS_PARAM SUPPORTS COMPARES_WITH PART_OF。",
        "args": {"name": "string，必须先用 search_node 确认过",
                 "rels": "array[string]，可空；空表示全部关系",
                 "query": "string，把用户原话照抄进来，用来给这些边排相关度"},
    },
    "connect": {
        "desc": "查两个节点之间一到两跳的路，带方向。问「A 和 B 什么关系」时用。",
        "args": {"a": "string", "b": "string"},
    },
}


def run_tool(action, args):
    """执行一个工具调用，返回字符串（给模型读）。"""
    try:
        if action == "search_node":
            with R.driver().session() as s:
                return json.dumps(R.resolve(args.get("query", ""), s), ensure_ascii=False)
        if action == "expand":
            # query 传进来就按问句字面重合排；不传就按度数排，排出来的是「这个点最重要」的边，
            # 不是「回答这个问题」的边——A3 就这么被 COMPARES_WITH 挤掉过 USES。
            rows = R.neighbors(args.get("name", ""), args.get("rels") or None,
                               limit=12, q=(args.get("query") or None))
            if not rows:
                return "这个节点在图里没有连边。"
            txt = R.evidence(rows, args.get("name", ""))
            return txt[:2200]
        if action == "connect":
            ps = R.paths(args.get("a", ""), args.get("b", ""), max_hops=2)
            if not ps:
                return "两点之间一到两跳没有路。"
            return R.evidence(ps)[:1800]
        return f"没有这个工具：{action}"
    except Exception as e:
        return f"工具出错：{type(e).__name__}: {e}"


# ══════════════ 模型：requests 直连 ══════════════

SYS = """你在用一张知识图谱回答问题。图是从 Ultralytics 官方文档抽出来的，每条边都带原文。

你有三个工具：
{tools}

每一步只能做一件事，输出一个 JSON：
{{"thought": "一句话，为什么下一步做这个",
 "action": "search_node|expand|connect|answer",
 "args": {{...}},
 "answer": "只有当 action=answer 时填：中文，不超过 120 字，只依据你查到的证据",
 "evidence": ["只有当 action=answer 时填：支撑结论的原文句子，最多 3 条"]}}

规矩：
1. 先 search_node 把问题里的主体落到节点上。认不出就换说法再试一次，还不行就答「图里没有这个概念」。
2. expand 的 name 必须是 search_node 返回过的名字，别自己编。
3. 证据里没有的，不许写。不确定就说不确定。
4. 最多 {max_steps} 步，到点必须答。
5. 问「调小会怎样」「为什么」「靠什么」这种问后果/原理的题，别停在主体上：
   查到它挂着的参数或部件之后，对那个参数/部件再 expand 一次，答案常在那一跳上。
   （B4：RT-DETR 的 HAS_PARAM 指到 num_queries，调小的后果挂在 num_queries 的 CAUSES 上。）
"""


def call_model(question, history, steps, force_answer=False):
    tools_txt = "\n".join(f"- {k}: {v['desc']}\n  参数：{json.dumps(v['args'], ensure_ascii=False)}"
                          for k, v in TOOLS.items())
    msgs = [{"role": "system", "content": SYS.format(tools=tools_txt, max_steps=MAX_STEPS)},
            {"role": "user", "content": f"问题：{question}"}]
    for h in history:
        msgs.append(h)
    if force_answer:
        # 走到最后一步还在调工具，答案就会是空的（A4 撞过：4 次工具、0 条证据）。
        msgs.append({"role": "user", "content":
                     "步数到上限了。这一条只能输出 action=answer 的 JSON，用已经查到的证据作答；"
                     "证据不够就直说「图上只查到这些，不够回答」，不要再调工具。"})
    body = {"model": "deepseek-chat", "messages": msgs,
            "response_format": {"type": "json_object"}, "temperature": 0}
    r = requests.post(API_BASE + "/chat/completions",
                      headers={"Authorization": f"Bearer {API_KEY}",
                               "Content-Type": "application/json"},
                      json=body, timeout=90)
    r.raise_for_status()
    txt = r.json()["choices"][0]["message"]["content"]
    try:
        return json.loads(txt)
    except Exception:
        return {"thought": "模型没给合法 JSON", "action": "answer",
                "answer": "（模型输出不是 JSON，这题作废）", "evidence": []}


# ══════════════ 图 ══════════════

class State(TypedDict):
    question: str
    history: list
    steps: list
    answer: str
    evidence: list
    tool_calls: int


def node_llm(st: State):
    force = len(st["steps"]) + 1 >= MAX_STEPS
    d = call_model(st["question"], st["history"], st["steps"], force_answer=force)
    steps = st["steps"] + [d]
    if d.get("action") == "answer" or len(steps) >= MAX_STEPS:
        return {**st, "steps": steps,
                "answer": d.get("answer") or "（没给出答案）",
                "evidence": d.get("evidence") or [],
                "tool_calls": st["tool_calls"]}
    return {**st, "steps": steps}


def node_tools(st: State):
    d = st["steps"][-1]
    action = d.get("action", "")
    out = run_tool(action, d.get("args") or {})
    hist = st["history"] + [
        {"role": "assistant", "content": json.dumps(d, ensure_ascii=False)},
        {"role": "user", "content": f"{action} 的结果：\n{out}"},
    ]
    return {**st, "history": hist, "tool_calls": st["tool_calls"] + 1}


def route(st: State):
    d = st["steps"][-1] if st["steps"] else {}
    if d.get("action") == "answer" or st["tool_calls"] >= MAX_STEPS:
        return END
    return "tools"


def build():
    g = StateGraph(State)
    g.add_node("llm", node_llm)
    g.add_node("tools", node_tools)
    g.set_entry_point("llm")
    g.add_conditional_edges("llm", route, {"tools": "tools", END: END})
    g.add_edge("tools", "llm")
    return g.compile()


_GRAPH = None


def ask(question):
    global _GRAPH
    if _GRAPH is None:
        _GRAPH = build()
    st = _GRAPH.invoke({"question": question, "history": [], "steps": [],
                        "answer": "", "evidence": [], "tool_calls": 0})
    trace = [f"{s.get('action')}({json.dumps(s.get('args') or {}, ensure_ascii=False)})"
             for s in st["steps"] if s.get("action") != "answer"]
    return {"question": question, "answer": st["answer"], "evidence": st["evidence"],
            "tool_calls": st["tool_calls"], "trace": trace}


def main():
    if "--batch" in sys.argv:
        fp = sys.argv[sys.argv.index("--batch") + 1]
        qs = json.load(open(fp, encoding="utf-8"))
        ok = 0
        rows = []
        for q in qs:
            r = ask(q["q"])
            good = bool(r["evidence"]) and r["tool_calls"] > 0
            ok += good
            rows.append((q["id"], good, r))
            print(f"{q['id']} {'✓' if good else '✗'} [{r['tool_calls']} 次工具] {q['q']}")
            print(f"   {r['answer'][:80]}")
            if r["trace"]:
                print(f"   路径：{' → '.join(r['trace'])}")
        print(f"\n{ok}/{len(qs)} 有证据且真查过图；平均工具调用 {sum(len(r['trace']) for _,_,r in rows)/len(rows):.1f} 次")
        no_tool = [i for i, g, r in rows if r["tool_calls"] == 0]
        if no_tool:
            print("没调任何工具就答的题（多半在瞎猜）:", ", ".join(no_tool))
    else:
        q = " ".join(sys.argv[1:]) or "SAM 3 和 SAM 2 有什么区别"
        r = ask(q)
        print("问：", q)
        print("答：", r["answer"])
        for e in r["evidence"][:3]:
            print("  ·", e[:140])
        print(f"工具调用 {r['tool_calls']} 次：{' → '.join(r['trace'])}")


if __name__ == "__main__":
    main()
