"""LangChain 版 V4 agent（PoC）。

为什么要它：手写循环每加一个能力就要自己改一遍协议（JSON action、步数、强制收尾、
重试），跟外面生态差得越来越远。改成 LangChain 之后，这几件事由框架管：
原生 function calling、步数上限、消息历史、trace。

**先并存，不替换。** 手写版在 agent_v4.py，这份在 lc_agent.py；评测跑通、分不掉，
再把 web.py / eval_run_v4.py 的入口切过来。切换点只有一个：import 哪一家的 ask()。

工具还是走 MCP（mcp_client.ToolClient），因为可见性是按 X-Role 请求头在服务端拦的，
换框架不该动那一层——动了就等于重做权限。

用法：
    python src_v4/lc_agent.py 陈屿 "RSK-0001 是什么风险"
    python src_v4/lc_agent.py --cmp "齐鲁重装这单签了多少钱"    # 两边各跑一次，并排看
"""
from __future__ import annotations

import json
import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))

import agent_v4                                              # noqa: E402
from mcp_client import DEFAULT_URL, ToolClient               # noqa: E402

MAX_STEPS = 4          # 一轮工具调用算一步（手写版也是 4 步，含作答）

_JOBS = ThreadPoolExecutor(max_workers=1, thread_name_prefix="mcp")


class _MCPToolbox:
    """一个线程、一条 MCP 连接、六个工具。

    为什么非要单独一个线程：ToolClient 自己持有一个事件循环（run_until_complete），
    LangGraph 同步 invoke 的时候主线程上跑的是它自己的循环，两边挤在一起会
    「event loop is already running」。把 MCP 关在固定的一根线程里，各跑各的。
    """

    def __init__(self, role: str, url: str = DEFAULT_URL):
        self.role = role
        self.url = url
        self._cli: ToolClient | None = None

    def _ensure(self) -> ToolClient:
        if self._cli is None:
            self._cli = ToolClient(url=self.url, role=self.role).connect()
        return self._cli

    def specs(self) -> list[dict]:
        return _JOBS.submit(self._specs).result()

    def _specs(self) -> list[dict]:
        cli = self._ensure()
        tl = cli._loop.run_until_complete(cli._session.list_tools())
        out = []
        for t in tl.tools:
            # mcp 2.3 起字段名从 inputSchema 改成 input_schema，两种都认
            schema = getattr(t, "inputSchema", None) or getattr(t, "input_schema", None) or {}
            out.append({"name": t.name, "description": t.description or "",
                        "schema": schema})
        return out

    def call(self, name: str, args: dict) -> str:
        return _JOBS.submit(self._call, name, args).result()

    def _call(self, name: str, args: dict) -> str:
        cli = self._ensure()
        # None 一律不发：MCP 那边的签名是 `str = ""` 这种，收到 null 会当校验失败，
        # 一次工具调用就白烧了（12-11 撞到的 ask_kg/search_docs 两个 400）。
        clean = {k: v for k, v in (args or {}).items() if v is not None}
        return json.dumps(cli.call(name, clean), ensure_ascii=False)

    def close(self) -> None:
        if self._cli is not None:
            _JOBS.submit(self._cli.close).result()
            self._cli = None


def _schema_to_model(name: str, schema: dict) -> Any:
    """MCP 的 inputSchema → pydantic 模型，给 StructuredTool 当 args_schema。

    可选参数一律 `默认 None`，然后**在发出去之前把 None 删掉**（见 _MCPToolbox._call）。
    这一步不能省，也不能改成「按类型给默认值」：给 int 默认 0 的话，
    模型只说 `{"q": "..."}` 时会被补上 `k=0 / limit=0`，检索回来是空的——
    12-11 整批评测掉到 5/18 就是这么掉的，一句话都没报错，只是什么都查不到。
    """
    from pydantic import Field, create_model

    props = schema.get("properties") or {}
    required = set(schema.get("required") or [])
    fields: dict[str, tuple] = {}
    for key, spec in props.items():
        t = spec.get("type")
        typ = {"string": str, "number": float, "integer": int,
               "boolean": bool, "array": list, "object": dict}.get(t, str)
        desc = spec.get("description", "")
        if key in required:
            fields[key] = (typ, Field(..., description=desc))
        else:
            fields[key] = (typ | None, Field(default=None, description=desc))
    return create_model(f"{name}_args", **fields)


def _ask_then_docs(box: "_MCPToolbox", args: dict) -> str:
    """ask 落空就顺带查一遍原文，把两份结果一起交回去。

    为什么要这一刀：模型看到「图里没登记」经常就此收手，直接答「查不到」——
    12-11 整批里 a04 / a13 / a07 都是这么丢的。把「要不要再查一次」从模型手里拿走，
    改成工具内部的固定动作，它拿到的结果里本来就带着原文。

    只改 agent 这一侧的包装，不动 MCP：`ask` 在服务端就该只回答「图上有什么」，
    「查全」是编排的责任。
    """
    r = json.loads(box.call("ask", args))
    if r.get("attrs") or r.get("rows") or r.get("extra"):
        return json.dumps(r, ensure_ascii=False)
    q = args.get("q") or r.get("query") or ""
    hits = json.loads(box.call("search_docs", {"q": q}))
    hits_list = hits.get("hits") or []
    r["docs_fallback"] = hits_list
    r["note"] = ((r.get("note") or "").strip()
                 + f" 图上没登记条目，已自动带出原文检索 {len(hits_list)} 条（docs_fallback）。"
                   "从那里找依据作答，别因为 attrs 是空的就说「查不到」。").strip()
    return json.dumps(r, ensure_ascii=False)


def _make_tools(box: "_MCPToolbox", allow: list[str]) -> list:
    """把 MCP 工具包成 LangChain 工具。白名单按角色卡走，和手写版同一个来源。"""
    from langchain_core.tools import StructuredTool

    tools = []
    for spec in box.specs():
        name = spec["name"]
        if allow and name not in allow:
            continue
        if name == "ask":
            func = lambda **kw: _ask_then_docs(box, kw)              # noqa: E731
        else:
            func = lambda _n=name, **kw: box.call(_n, kw)            # noqa: E731
        tools.append(StructuredTool.from_function(
            func=func,
            name=name,
            description=spec["description"],
            args_schema=_schema_to_model(name, spec["schema"]),
        ))
    return tools


SYS_LC = agent_v4.SYS.split("每一步只输出一个 JSON")[0] + """
工具是原生 function call：要查就直接调，别再输出 JSON 里包一层 action。

**查法（照这个顺序，别自己试一遍再试一遍）：**
0. **`ask` 返回里带 `docs_fallback` 就是「图上没登记，但原文里有」**，直接从那里取依据作答。
   `ask` 说「图里没登记」不等于文档里没有；带了 `docs_fallback` 还答「查不到」，等于没查。
1. **第一手一定用 `ask`**，不要一上来就 search_docs。它认实体、认意图，
   客户→合同→金额这种两跳它自己走；图里没有它会明说。
2. `ask` 说图里没有，才用 `search_docs` 找原文；**一次就够**，换关键词再查算第二次。
3. 「有几行 / 哪些行 / 合计 / 平均」用 `find_rows` / `aggregate`，一次拿全。
4. **一次只调一个工具**，同一个工具同一组参数不要重复调。最多 {max_calls} 次，到上限会被直接打断。

材料够了就停下来，最后一条消息**只输出一个 JSON**，不写别的字：
{{"结论": "一句话，60 字以内", "倾向": "有/看不出/材料不足，半句为什么", "反向": "…", "依据": [{{"文档": "...", "原文": "..."}}], "没有的": "…"}}
"""

MAX_TOOL_CALLS = 3     # 硬上限：查询题最多调三次工具，多出来的由中间件拦下

# 判断题多给几次：验一个说法要横着对两三个来源，3 次不够用。
# 查询题（多少/哪些/谁）一次 ask 就够，给多了它反而到处乱翻。
_JUDGE = re.compile(r"是不是|能不能|够不够|该不该|会不会|值不值|合不合适|要不要|是否|适合|算不算"
                    r"|如何|怎么样|表现|评价|评估|靠不靠谱|行不行|好不好|最近.{0,6}(怎么|如何)")


def _budget(q: str) -> int:
    return 6 if _JUDGE.search(q or "") else MAX_TOOL_CALLS


def _answer_schema():
    """最终答案的形状，交给框架的结构化输出管。

    手写版靠一句提示词求它「只输出这个 JSON」，模型偶尔就把工具返回的那坨结构
    原样塞进「结论」。现在用 create_agent(response_format=...) 定死字段，
    格式不归模型管。字段用英文，中文键名在部分 provider 的 json schema 上会翻车，
    拿回来时再映射成「结论 / 依据 / 没有的」。
    """
    from pydantic import BaseModel, Field

    class Evidence(BaseModel):
        doc: str = Field(default="", description="文档名，例如 客户风险台账.csv、code_review.log")
        quote: str = Field(default="", description="从工具结果里原样抄的一句，不许改写")

    class Answer(BaseModel):
        conclusion: str = Field(description="事实：一句话，60 字以内；不许是 JSON、不许是工具返回值")
        lean: str = Field(default="", description="倾向：三档之一「有 / 看不出 / 材料不足」，后面跟半句为什么")
        counter: str = Field(default="", description="反向：有没有跟结论相反的材料；没有就写「未见相反材料」")
        evidence: list[Evidence] = Field(default_factory=list, description="依据，最多两条，原样抄原文")
        missing: str = Field(default="", description="看不到的、图上没登记的、两份材料对不上的")

    return Answer


def _from_structured(s: Any) -> dict:
    """结构化答案 → 手写版的形状（结论 / 依据 / 没有的）。"""
    if s is None:
        return {}
    get = (lambda k, d=None: s.get(k, d)) if isinstance(s, dict) else (lambda k, d=None: getattr(s, k, d))
    ev = get("evidence") or []
    out_ev = []
    for e in ev:
        if isinstance(e, dict):
            out_ev.append({"文档": e.get("doc", ""), "原文": e.get("quote", "")})
        else:
            out_ev.append({"文档": getattr(e, "doc", ""), "原文": getattr(e, "quote", "")})
    return {"结论": (get("conclusion") or "").strip(),
            "倾向": (get("lean") or "").strip(),
            "反向": (get("counter") or "").strip(),
            "依据": out_ev,
            "没有的": (get("missing") or "").strip()}


def ask(role: str, question: str, verbose: bool = True, url: str = DEFAULT_URL,
        max_steps: int = MAX_STEPS, max_calls: int | None = None,
        on_step=None) -> dict:
    """问一个问题，返回的形状跟 agent_v4.ask() 一致（角色/问题/结论/依据/没有的/trace）。

    on_step：可选回调，每走一步喂一个 dict（{"type": "step"/"answer"/"error", ...}），
    和手写版同一个形状，web.py 的 SSE 直接能用（`agent_v4.ask(..., on_step=push)`）。

    调工具的次数是**硬拦**的，靠框架的中间件，不靠提示词求它少调：
      · 超过 max_calls 的调用不执行，回一条「被拦了」，模型改走作答；
      · 模型往返次数也封顶，防止它被拦之后一直重试。
    这两条是量出来的：放开不管，同一道题会调 4~7 次（12-11 实测，手写版 1 次），
    每次都是一次检索加精排，白花时间和钱。
    """
    # 不传就按题型给：判断题 6 次、查询题 3 次（12-13 加，之前一律 3 次）
    max_calls = max_calls or _budget(question)

    from langchain.agents import create_agent
    from langchain.agents.middleware import (ModelCallLimitMiddleware,
                                             ToolCallLimitMiddleware,
                                             ToolErrorMiddleware)
    from langchain_openai import ChatOpenAI

    def _emit(kind: str, **kw) -> None:
        """往 SSE 推一条。回调里抛异常只代表对方不听了（浏览器关了），别打断查询。"""
        if on_step:
            try:
                on_step({"type": kind, **kw})
            except Exception:
                pass

    roles = agent_v4.load_roles()
    if role not in roles:
        raise SystemExit(f"没有这个角色：{role}（有 {'、'.join(roles)}）")
    cfg = roles[role]

    box = _MCPToolbox(role=role, url=url)
    trace: list[str] = []
    msgs: list = []
    text = ""
    try:
        tools = _make_tools(box, cfg.get("tools") or [])
        _emit("step", tool="describe", thought="先看图和文档清单，确认自己能查什么", n=0)
        cat = json.loads(box.call("describe", {}))
        vis = cat.get("docs_visible") or {}
        seen = "\n".join(f"- {d}（{n} 块）" for d, n in vis.items()) or "- （无）"
        hd = cat.get("docs_hidden") or []
        hidden = ("\n**你看不到的（存在，但你没权限）：**\n"
                  + "\n".join(f"- {d}" for d in hd)) if hd else ""
        if cat.get("error"):
            # 图库连不上时 describe 只带回 error 和一句「不等于图是空的」。
            # 这句话不交给模型，它看到的就只是「你能看的文档：（无）」，
            # 于是合理地把「连不上」答成「图里没登记」——12-14 夜里就这么翻的车。
            hidden += ("\n\n**⚠️ 图库这次连不上**（" + str(cat["error"])[:200] + "）。"
                       "本轮你查不到图上的任何东西；这种时候要说「图连不上、这轮没查到」，"
                       "不许说成「图里没登记」或「材料里没有」。")
        system = SYS_LC.format(
            name=role, title=cfg.get("title", ""), persona=cfg.get("persona", ""),
            today=datetime.now().strftime("%Y-%m-%d"), seen=seen, hidden=hidden,
            catalog=agent_v4._catalog_text(cat), max_calls=max_calls)

        llm = ChatOpenAI(model=agent_v4.API_MODEL, base_url=agent_v4.API_BASE,
                         api_key=agent_v4.API_KEY, temperature=0, timeout=90)
        agent = create_agent(
            llm, tools=tools, system_prompt=system,
            middleware=[
                # 超上限的调用不执行，只回一句「被拦了」，模型自己改走作答
                ToolCallLimitMiddleware(run_limit=max_calls, exit_behavior="continue"),
                # 外层保险：模型来回次数也有上限，不然被拦了它还能一直重试。
                # **要留出结构化输出那一次调用**：response_format 是单独一次模型调用，
                # 算得太紧就会在最后一步把答案掐掉，回来是「（空答案）」——
                # 12-11 一轮里六道题空答案就是这么来的（limit 设成 max_calls+2 时）。
                ModelCallLimitMiddleware(run_limit=max_calls + 4, exit_behavior="end"),
                # 工具报错交回给模型，不让一个 400 把整道题打死
                ToolErrorMiddleware(on_error=lambda e: f"工具报错（{type(e).__name__}），"
                                                      f"这次调用作废；换一个工具或直接作答。"),
            ],
            response_format=_answer_schema(),
        )
        # recursion_limit 给得松：装了中间件之后图里节点变多，一跳不再等于一轮。
        # 真正管住次数的是上面两个中间件（工具 ≤max_calls、模型 ≤max_calls+4），
        # 这里只当保险丝，防止它们失灵时转圈。
        #
        # 用 stream 而不是 invoke：每走完一个节点就交一次状态，新出现的 tool_call
        # 立刻推给前端——总时长不变，但人能看到它在查什么，不用干等一个转圈。
        # 顺带的好处：撞上限时手里还有最后一份状态，不至于什么都拿不到。
        seen_calls = 0
        res: dict = {}
        _real = {t.name for t in tools}          # 真工具的名字，用来滤掉结构化输出那个假 tool_call
        try:
            for res in agent.stream({"messages": [("user", f"问题：{question}")]},
                                    config={"recursion_limit": 60},
                                    stream_mode="values"):
                calls = [tc for m in (res.get("messages") or [])
                         for tc in (getattr(m, "tool_calls", None) or [])]
                while seen_calls < len(calls):
                    tc = calls[seen_calls]
                    seen_calls += 1
                    # response_format 会在最后伪装成一次 tool_call（名字叫 Answer），
                    # 那不是查东西，别推到前端去让人以为它在调工具。
                    if tc.get("name") not in _real:
                        continue
                    _emit("step", tool=tc.get("name"), args=tc.get("args") or {},
                          thought="", n=seen_calls)
        except Exception as e:
            trace.append(f"(跑挂了：{type(e).__name__})")
        msgs = res.get("messages") or []
        structured = res.get("structured_response")
        if os.environ.get("V4_LC_DEBUG"):
            print(f"    [debug] 消息 {len(msgs)} 条，structured="
                  f"{'有' if structured else '无'}", file=sys.stderr)
            for m in msgs[-3:]:
                head = (m.content if isinstance(m.content, str) else str(m.content))[:60]
                print(f"      {getattr(m, 'type', '?')} calls="
                      f"{len(getattr(m, 'tool_calls', None) or [])} {head!r}", file=sys.stderr)
    finally:
        box.close()

    ans = _from_structured(structured)
    if not ans.get("结论"):
        # 没拿到结构化答案（这版 provider 上 response_format 实测不生效、
        # 或者图是被中间件 end 掉的）：退回抠最后一段文本。
        if not text:
            for m in reversed(msgs):
                if getattr(m, "type", "") == "ai" and (m.content or ""):
                    text = m.content if isinstance(m.content, str) else str(m.content)
                    break
        ans = _parse((text or "").strip())
    if not (ans.get("结论") or "").strip() or "空答案" in ans.get("结论", ""):
        # 空答案兜底：最后一条 AI 消息只有 tool_calls、没有正文时会走到这儿。
        # 再要一次，不给工具，成本就一次调用——总比交一张空白卷好。
        if msgs:
            bare = llm.invoke(list(msgs) + [("user",
                "现在不能调工具了。用已经拿到和能看到的结果，按这个形状只输出一个 JSON："
                '{"结论": "一句中文话", "依据": [{"文档": "…", "原文": "…"}], "没有的": "…"}')])
            text = bare.content if isinstance(bare.content, str) else str(bare.content)
            ans = _parse(text.strip())
            trace.append("(空答案，补一次)")
    # 只把**真执行过**的调用写进 trace。被打断那次它也说「我要调 find_rows」，
    # 但工具没跑——照着写会把「没查」说成「查了」，比不写更坏。
    执行过 = sum(1 for m in msgs if getattr(m, "type", "") == "tool")
    n = 0
    for m in msgs:
        for tc in getattr(m, "tool_calls", None) or []:
            n += 1
            mark = "" if n <= 执行过 else "（未执行）"
            trace.append(f"{tc.get('name')}({json.dumps(tc.get('args') or {}, ensure_ascii=False)})"
                         f"{mark}")
    text = (text or "").strip()
    concl = ans.get("结论")
    if isinstance(concl, str) and concl.strip().startswith(("{", "[")):
        # 有时它把「结论」写成一段 JSON 文本（把工具结果原样抄进去）
        try:
            concl = json.loads(concl)
        except Exception:
            pass
    if isinstance(concl, dict):
        # 渲染出来是 {..}，看着像机器吐的——摊成「k=v；k=v」。
        concl = "；".join(
            f"{k}={v if not isinstance(v, dict) else '，'.join(f'{k2}{v2}' for k2, v2 in v.items())}"
            for k, v in concl.items())
    elif not isinstance(concl, str):
        concl = "" if concl is None else str(concl)
    ans["结论"] = concl.strip() or text or "（没出结果）"
    out = {"role": role, "question": question, "结论": ans.get("结论", ""),
           "倾向": ans.get("倾向", ""), "反向": ans.get("反向", ""),
           "依据": ans.get("依据") or [], "没有的": ans.get("没有的", ""), "trace": trace}
    if verbose:
        print(f"【{role}】{question}")
        for t in trace:
            print(f"  · {t}")
    _emit("answer", data=out)
    return out


# 和手写版共用同一套渲染，评测/前端拿到的文本形状不变
render = agent_v4.render


def _parse(text: str) -> dict:
    """从最后一段里抠出 JSON。抠不出来就当成「没按格式答」，和手写版一个待遇。"""
    s = text.strip()
    fence = s.find("```")
    if fence >= 0:
        s = s[fence:].split("\n", 1)[-1].split("```")[0]
    i, j = s.find("{"), s.rfind("}")
    if i >= 0 and j > i:
        try:
            return json.loads(s[i:j + 1])
        except Exception:
            pass
    return {"结论": text or "（空答案）", "依据": [], "没有的": "模型没按 JSON 格式回"}


def main() -> None:
    args = sys.argv[1:]
    if not args:
        print(__doc__)
        return
    if args[0] == "--cmp":
        q = " ".join(args[1:])
        old = agent_v4.ask("陈屿", q, verbose=False)
        new = ask("陈屿", q)
        print("\n--- 手写版 ---")
        print(render(old)[:800])
        print("\n--- LangChain 版 ---")
        print(render(new)[:800])
        return
    role, q = args[0], " ".join(args[1:])
    print(render(ask(role, q)))


if __name__ == "__main__":
    main()
