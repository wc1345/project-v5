"""LangChain 版 V5 agent（默认入口）。

结构沿用 V4：MCP 工具 → 原生 function call → 中间件限流 → 结构化答案；
区别只在于工具实现指向 V5 的 describe / search_docs / ask_kg。
"""
from __future__ import annotations

import json
import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from . import agent_v4 as _agent_v4
from . import conversation_v5
from .collector import EvidenceCollector
from .config import LLM_API_KEY, LLM_BASE, LLM_MODEL, require_llm
from .mcp_client import DEFAULT_URL, ToolClient
from retrieval.policy import load_roles

MAX_STEPS = 4
MAX_TOOL_CALLS = 3

_JOBS = ThreadPoolExecutor(max_workers=1, thread_name_prefix="v5-mcp")


class _MCPToolbox:
    def __init__(
        self,
        role: str,
        url: str = DEFAULT_URL,
        collector: EvidenceCollector | None = None,
        employee_id: str = "",
        cache: dict[str, dict[str, Any]] | None = None,
    ):
        self.role = role
        self.url = url
        self.collector = collector
        self.employee_id = employee_id
        self.cache = cache if cache is not None else {}
        self._cli: ToolClient | None = None

    def _ensure(self) -> ToolClient:
        if self._cli is None:
            self._cli = ToolClient(
                url=self.url,
                role=self.role,
                collector=self.collector,
                employee_id=self.employee_id,
                cache=self.cache,
            ).connect()
        return self._cli

    def specs(self) -> list[dict[str, Any]]:
        return _JOBS.submit(self._specs).result()

    def _specs(self) -> list[dict[str, Any]]:
        return self._ensure().tool_specs()

    def call(self, name: str, args: dict[str, Any]) -> str:
        return _JOBS.submit(self._call, name, args).result()

    def _call(self, name: str, args: dict[str, Any]) -> str:
        clean = {key: value for key, value in (args or {}).items() if value is not None}
        return json.dumps(self._ensure().call(name, clean), ensure_ascii=False)

    def call_many(
        self, calls: list[tuple[str, dict[str, Any]]]
    ) -> list[dict[str, Any]]:
        return _JOBS.submit(self._call_many, calls).result()

    def _call_many(
        self, calls: list[tuple[str, dict[str, Any]]]
    ) -> list[dict[str, Any]]:
        clean_calls = [
            (
                name,
                {key: value for key, value in (args or {}).items() if value is not None},
            )
            for name, args in calls
        ]
        return self._ensure().call_many(clean_calls)

    def close(self) -> None:
        if self._cli is not None:
            _JOBS.submit(self._cli.close).result()
            self._cli = None


def _schema_type(spec: dict[str, Any]) -> Any:
    if not isinstance(spec, dict):
        return Any
    if "anyOf" in spec:
        variants = [
            _schema_type(option)
            for option in spec.get("anyOf") or []
            if option.get("type") != "null"
        ]
        variants = [variant for variant in variants if variant is not None]
        if not variants:
            return Any
        first = variants[0]
        return first if all(variant == first for variant in variants) else Any
    kind = spec.get("type")
    if kind == "array":
        item = _schema_type(spec.get("items") or {})
        return list[item] if item is not Any else list
    if kind == "object":
        return dict
    return {
        "string": str,
        "number": float,
        "integer": int,
        "boolean": bool,
    }.get(kind, Any)


def _schema_to_model(name: str, schema: dict[str, Any]) -> Any:
    from pydantic import Field, create_model

    props = schema.get("properties") or {}
    required = set(schema.get("required") or [])
    fields: dict[str, tuple[Any, Any]] = {}
    for key, spec in props.items():
        typ = _schema_type(spec)
        desc = spec.get("description", "")
        optional = Any if typ is Any else typ | None
        if key in required:
            fields[key] = (typ, Field(..., description=desc))
        else:
            fields[key] = (optional, Field(default=None, description=desc))
    return create_model(f"{name}_args", **fields)


def _kg_then_docs(box: _MCPToolbox, args: dict[str, Any]) -> str:
    """图谱没事实时自动补一次原文检索（沿用 V4 LC 版的兜底思路）。"""
    result = json.loads(box.call("ask_kg", args))
    if result.get("facts") or result.get("error") in {"ambiguous", "not_visible"}:
        return json.dumps(result, ensure_ascii=False)
    name = str(args.get("name") or result.get("entity", {}).get("name") or "")
    if name:
        hits = json.loads(box.call("search_docs", {"q": name, "k": 4}))
        result["docs_fallback"] = hits.get("hits") or []
        result["note"] = (
            (result.get("note") or "").strip()
            + f" 图谱没有事实，已自动带出原文检索 {len(result['docs_fallback'])} 条（docs_fallback）。"
            "原文可作为依据，别因为图上空就说查不到。"
        ).strip()
    return json.dumps(result, ensure_ascii=False)


def _make_tools(box: _MCPToolbox, allow: list[str]) -> list[Any]:
    from langchain_core.tools import StructuredTool

    tools = []
    for spec in box.specs():
        name = spec["name"]
        if allow and name not in allow:
            continue
        if name == "ask_kg":
            func = lambda **kwargs: _kg_then_docs(box, kwargs)  # noqa: E731
        else:
            func = lambda _name=name, **kwargs: box.call(_name, kwargs)  # noqa: E731
        tools.append(
            StructuredTool.from_function(
                func=func,
                name=name,
                description=spec["description"],
                args_schema=_schema_to_model(name, spec["schema"]),
            )
        )
    return tools


def _answer_schema():
    from pydantic import BaseModel, Field

    class Evidence(BaseModel):
        doc: str = Field(default="", description="文档名或来源名，例如 contracts/HT-0001")
        quote: str = Field(default="", description="从工具结果里原样抄的一句，不许改写")

    class Answer(BaseModel):
        conclusion: str = Field(description="结论：一句话，60 字以内")
        detail: str = Field(default="", description="说明：2—4 句、100—260 字，写清关键数字、对比/趋势、口径、原因或限制；不能只重复结论")
        lean: str = Field(default="", description="倾向：有 / 看不出 / 材料不足，后面跟半句为什么")
        counter: str = Field(default="", description="反向：相反材料；没有就写未见相反材料")
        evidence: list[Evidence] = Field(
            default_factory=list, description="依据，最多两条，原样抄原文"
        )
        missing: str = Field(default="", description="没有的、权限看不到的、对不上的")

    return Answer


def _from_structured(structured: Any) -> dict[str, Any]:
    if structured is None:
        return {}
    get = (
        (lambda key, default=None: structured.get(key, default))
        if isinstance(structured, dict)
        else (lambda key, default=None: getattr(structured, key, default))
    )
    evidence = get("evidence") or []
    out_evidence = []
    for item in evidence:
        if isinstance(item, dict):
            out_evidence.append(
                {"文档": item.get("doc", ""), "原文": item.get("quote", "")}
            )
        else:
            out_evidence.append(
                {
                    "文档": getattr(item, "doc", ""),
                    "原文": getattr(item, "quote", ""),
                }
            )
    return {
        "结论": (get("conclusion") or "").strip(),
        "说明": (get("detail") or get("说明") or "").strip(),
        "倾向": (get("lean") or "").strip(),
        "反向": (get("counter") or "").strip(),
        "依据": out_evidence,
        "没有的": (get("missing") or "").strip(),
    }


def _parse_text(text: str) -> dict[str, Any]:
    raw = text.strip()
    fence = raw.find("```")
    if fence >= 0:
        raw = raw[fence:].split("\n", 1)[-1].split("```")[0]
    start, end = raw.find("{"), raw.rfind("}")
    if start >= 0 and end > start:
        try:
            return json.loads(raw[start:end + 1])
        except Exception:
            pass
    # 少数 provider 不执行结构化输出，模型会按提示词回四段标签文本；
    # 把标签文本也当成「V4 答案形状」，不要把它当成废答案。
    label_re = re.compile(
        r"(?m)^\s*(?:[-*]\s*)?(?:\*\*)?(结论|说明|倾向|反向|没有的|依据)(?:\*\*)?\s*[：:]\s*"
    )
    matches = list(label_re.finditer(raw))
    if matches:
        parsed: dict[str, Any] = {}
        for index, match in enumerate(matches):
            key = match.group(1)
            end_pos = matches[index + 1].start() if index + 1 < len(matches) else len(raw)
            value = raw[match.end():end_pos].strip()
            parsed[key] = value
        if parsed.get("结论"):
            if "依据" in parsed:
                parsed["依据"] = [parsed["依据"]]
            return parsed
    return {"结论": text or "（空答案）", "依据": [], "没有的": "模型没按 JSON 格式回"}


def _lc_prompt(base: str, max_calls: int) -> str:
    return (
        base
        + "\n工具是原生 function call：要查就直接调，不要再输出 JSON 里包一层 action。\n"
        + f"同一工具同一组参数不要重复调；查询题最多 {max_calls} 次工具调用，到上限会被拦下。\n"
        + "系统预检索已经是真实工具返回的证据：同一问题/同一检索词/同一实体不要重复调对应工具，"
        + "只有需要补充不同关键词、不同实体或进一步下钻时才再调工具。\n"
        + "材料够了就停下来，最后一条消息只输出一个 JSON（不要别的字）：\n"
        + '{"结论": "一句话，60 字以内", "说明": "2—4 句、100—260 字，写清关键数字、对比/趋势、口径、原因或限制，不能只重复结论", '
        + '"倾向": "有/看不出/材料不足，半句为什么", '
        + '"反向": "…", "依据": [{"文档": "...", "原文": "..."}], "没有的": "…"}\n'
    )


def ask(
    role: str,
    question: str,
    verbose: bool = False,
    url: str = DEFAULT_URL,
    max_steps: int = MAX_STEPS,
    max_calls: int | None = None,
    on_step=None,
    collector: EvidenceCollector | None = None,
    employee_id: str = "",
    history: Any = None,
) -> dict[str, Any]:
    require_llm()
    max_calls = max_calls if max_calls is not None else MAX_TOOL_CALLS
    from langchain.agents import create_agent
    from langchain.agents.middleware import (
        ModelCallLimitMiddleware,
        ToolCallLimitMiddleware,
        ToolErrorMiddleware,
    )
    from langchain_openai import ChatOpenAI

    caller = on_step
    collector = collector or EvidenceCollector()

    def emit(kind: str, **kwargs: Any) -> None:
        if caller:
            try:
                caller({"type": kind, **kwargs})
            except Exception:
                pass

    roles = load_roles()
    if role not in roles:
        raise SystemExit(f"没有这个角色：{role}（有 {'、'.join(roles)}）")
    cfg = roles[role]
    context = conversation_v5.build_context(question, history, role, employee_id)
    effective_question = str(context.get("standalone") or question)
    cache: dict[str, dict[str, Any]] = {}
    box = _MCPToolbox(
        role=role,
        url=url,
        collector=collector,
        employee_id=employee_id,
        cache=cache,
    )
    messages: list[Any] = []
    text = ""
    trace: list[str] = []
    structured: Any = None
    try:
        tools = _make_tools(box, cfg.get("tools") or [])
        emit("step", tool="describe", thought="先看图和文档清单", n=0)
        tasks = _agent_v4.build_prefetch_tasks(effective_question, role, employee_id)
        batch = [("describe", {})] + [(tool, args) for tool, args, _ in tasks]
        responses = box.call_many(batch)
        cat = responses[0] if isinstance(responses[0], dict) else {}
        system = _lc_prompt(_agent_v4._base_prompt(role, cfg, cat), max_calls)
        context_text = conversation_v5.format_prompt(context)
        if context_text:
            system += "\n\n" + context_text
        prefetched = _agent_v4.render_prefetch(tasks, responses[1:], emit)
        if prefetched:
            system += "\n\n" + prefetched
        llm = ChatOpenAI(
            model=LLM_MODEL,
            base_url=LLM_BASE,
            api_key=LLM_API_KEY,
            temperature=0,
            timeout=120,
        )
        agent = create_agent(
            llm,
            tools=tools,
            system_prompt=system,
            middleware=[
                ToolCallLimitMiddleware(run_limit=max_calls, exit_behavior="continue"),
                ModelCallLimitMiddleware(run_limit=max_calls + 4, exit_behavior="end"),
                ToolErrorMiddleware(
                    on_error=lambda exc: (
                        f"工具报错（{type(exc).__name__}），这次调用作废；"
                        "换一个工具或直接作答。"
                    )
                ),
            ],
            response_format=_answer_schema(),
        )
        seen_calls = 0
        result_state: dict[str, Any] = {}
        real_tools = {tool.name for tool in tools}
        user_text = f"问题：{question}"
        if effective_question and effective_question != question:
            user_text += f"\n（结合上文补全后的问题：{effective_question}）"
        try:
            for result_state in agent.stream(
                {"messages": [("user", user_text)]},
                config={"recursion_limit": 60},
                stream_mode="values",
            ):
                calls = [
                    call
                    for message in (result_state.get("messages") or [])
                    for call in (getattr(message, "tool_calls", None) or [])
                ]
                while seen_calls < len(calls):
                    call = calls[seen_calls]
                    seen_calls += 1
                    if call.get("name") not in real_tools:
                        continue
                    emit(
                        "step",
                        tool=call.get("name"),
                        args=call.get("args") or {},
                        thought="",
                        n=seen_calls,
                    )
        except Exception as exc:
            trace.append(f"(跑挂了：{type(exc).__name__})")
        messages = result_state.get("messages") or []
        structured = result_state.get("structured_response")
    finally:
        box.close()

    answer = _from_structured(structured)
    if not answer.get("结论"):
        if not text:
            for message in reversed(messages):
                if getattr(message, "type", "") == "ai" and getattr(message, "content", None):
                    content = message.content
                    text = content if isinstance(content, str) else str(content)
                    break
        answer = _parse_text((text or "").strip())
    if not (answer.get("结论") or "").strip():
        answer = {"结论": "（没出结果）", "依据": [], "没有的": "没有拿到结构化答案"}

    conclusion = answer.get("结论")
    if isinstance(conclusion, str) and conclusion.strip().startswith(("{", "[")):
        try:
            conclusion = json.loads(conclusion)
        except Exception:
            pass
    if isinstance(conclusion, dict):
        conclusion = "；".join(f"{key}={value}" for key, value in conclusion.items())
    elif not isinstance(conclusion, str):
        conclusion = "" if conclusion is None else str(conclusion)
    answer["结论"] = conclusion.strip() or text or "（没出结果）"

    out = {
        "role": role,
        "question": question,
        "结论": answer.get("结论", ""),
        "说明": answer.get("说明", ""),
        "倾向": answer.get("倾向", ""),
        "反向": answer.get("反向", ""),
        "依据": answer.get("依据") or [],
        "没有的": answer.get("没有的", ""),
        "trace": trace,
    }
    if verbose:
        print(f"【{role}】{question}")
        print(json.dumps(out, ensure_ascii=False, indent=2))
    emit("answer", data=out)
    return out


def render(result: dict[str, Any]) -> str:
    return _agent_v4.render(result)


def main() -> int:
    if len(sys.argv) < 3:
        print("用法：python -m agent.lc_agent <role> <question>")
        return 1
    role, question = sys.argv[1], " ".join(sys.argv[2:])
    print(render(ask(role, question)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
