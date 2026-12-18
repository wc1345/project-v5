"""手写版 V5 agent：保留 V4 的 action/args 循环、步数上限和答案形状。

第一阶段只暴露三个工具：describe / search_docs / ask_kg。提示词里只出现
这三个工具，不把 V4 的 find_rows/aggregate 等未接入能力写进去。
"""
from __future__ import annotations

import json
import os
import re
import sys
from datetime import datetime
from typing import Any, Callable

import requests

from .collector import EvidenceCollector
from .config import LLM_API_KEY, LLM_BASE, LLM_MODEL, require_llm
from .mcp_client import DEFAULT_URL, ToolClient
from retrieval import graph_v5, metrics_v5, tables_v5
from retrieval.policy import load_roles

MAX_STEPS = 4
KEEP_TURNS = 2
API_BASE = LLM_BASE
API_KEY = LLM_API_KEY
API_MODEL = LLM_MODEL


def _seen_text(cat: dict[str, Any]) -> tuple[str, str]:
    visible = cat.get("docs_visible") or {}
    hidden = cat.get("docs_hidden") or []
    shown = list(visible.items())[:40]
    seen = "\n".join(f"- {doc}（{count} 块）" for doc, count in shown) or "- （无）"
    more = cat.get("docs_visible_more") or 0
    if more:
        seen += f"\n- …另有 {more} 份未列出，可用 search_docs 检索。"
    hidden_text = ""
    if hidden:
        hidden_text = "\n**你看不到的（存在，但你没权限）：**\n" + "\n".join(
            f"- {doc}" for doc in hidden
        )
    return seen, hidden_text


def _catalog_text(cat: dict[str, Any]) -> str:
    classes = "｜".join(
        f"{item['cls']} {item['n']}" for item in (cat.get("classes") or [])[:28]
    )
    predicates = "｜".join(
        f"{item['rel']} {item['n']}" for item in (cat.get("predicates") or [])[:18]
    )
    lines = [
        "**图里当前能看到的类（数字是节点数）：**",
        classes or "（无）",
    ]
    if cat.get("hidden_classes"):
        lines.append(f"另有 {cat['hidden_classes']} 个类不在你的可见范围。")
    if predicates:
        lines.extend(["**常见关系（可直接当 what 的参考）：**", predicates])
    lines.append(
        "目录是现场查的；没列到的≠没有。拿不准时先调 describe。"
    )
    return "\n".join(lines)


def _base_prompt(role: str, cfg: dict[str, Any], cat: dict[str, Any]) -> str:
    seen, hidden = _seen_text(cat)
    tools_all = cfg.get("tools") or []
    ask_enabled = "ask" in tools_all
    generic_enabled = "find_rows" in tools_all or "aggregate" in tools_all
    supported_metrics = "、".join(metrics_v5.supported_for(role)) or "无"
    desc_extra = "传 table 可看该表字段。" if generic_enabled else ""
    tool_lines = [
        f"1. `describe`: 看当前角色能看到的类、关系和文档边界；不确定先调它。{desc_extra}",
        '2. `search_docs`: `{"q": "检索词", "k": 4}`。找原文片段，每条带文档名和 chunk。',
        "   编号（HT-0001、EMP-0001、HF-054）直接写进 q 命中率最高。",
        '3. `ask_kg`: `{"name": "实体名或编号", "what": "收窄词（可空）", "reverse": false}`。',
        "   查某个已知实体的节点属性和相邻关系；问“谁指向它”用 reverse=true。",
        "   返回 facts（subject/rel/object/source）和 entities；有歧义时先看 candidates。",
    ]
    if ask_enabled:
        tool_lines.append(
            f"{len(tool_lines) + 1}. `ask`: `{{\"q\": \"整个问题\"}}`。把指标统计/排名/分布问题交给 V5 语义层；"
            f"当前角色可用：{supported_metrics}。"
            "返回 rows / table / chart / source / note；它不查文档原文，也不查单实体属性。"
        )
        tool_rule = (
            "7. **指标统计先用 `ask`。** 问数量、金额、排名、分布、比率（如营收、Top 客户、\n"
            "   在职人数、合同状态、毛利率、预算执行、API 用量、GPU 利用率）时，直接把整个问题交给 `ask`；\n"
            "   它返回的 rows/table 就是表格口径。\n"
            "   返回 unsupported/denied 时照实说明这个指标或角色权限不可用，不自己写 SQL，\n"
            "   也不要把检索到的几行当成全量统计。"
        )
    elif generic_enabled:
        tool_rule = (
            "7. **当前只有单表通用表格工具。** 需要明细或分组统计时用 find_rows/aggregate；\n"
            "   先 describe(table=表名) 看字段，不能写 SQL、不能跨表，也不要把检索行当全量。"
        )
    else:
        tool_rule = (
            "7. **当前没有表格聚合工具。** 如果问题需要按条件求和/去重计数/分组统计，\n"
            "   而 describe 和 ask_kg 只给类总数或单实体事实，不要拿检索到的几行当全量，\n"
            "   说明需要表格/指标工具（当前角色不可用）或缺什么。只能用工具实际给出的数字。"
        )
    if "find_rows" in tools_all:
        tool_lines.append(
            f"{len(tool_lines) + 1}. `find_rows`: `{{\"table\": \"表名\", \"where\": {{\"列\": \"值\"}}, \"columns\": [\"列\"], \"limit\": 20}}`。\n"
            "   单表只读明细；where 只接受等值条件；用 describe(table=...) 先看字段。"
        )
    if "aggregate" in tools_all:
        tool_lines.append(
            f"{len(tool_lines) + 1}. `aggregate`: `{{\"table\": \"表名\", \"column\": \"列\", \"op\": \"sum|avg|min|max|count\", \"where\": {{}}, \"group_by\": [\"列\"], \"limit\": 20}}`。\n"
            "   单列聚合/分组；不写 SQL、不做跨表连接、不算毛利率/占比/逾期率等比率。"
        )
    if generic_enabled:
        table_names = "、".join(tables_v5.allowed_tables(role)) or "无"
        table_rule = (
            "12. **通用表格工具只做单表列级查询。** 可查表（先 describe(table=表名) 看字段）：\n"
            f"    {table_names}\n"
            "    find_rows 查明细；aggregate 对单列做 count/sum/avg/min/max，"
            "where 只支持等值条件，group_by 最多两个字段。\n"
            "    字段以 describe 返回为准；不在可查表/列里的字段不存在或已脱敏，不要猜。\n"
            "    不写 SQL、不做跨表连接；比率/占比/跨表指标用 ask，ask 不支持就说明缺什么。"
        )
    else:
        table_rule = ""
    if role == "sales":
        table_rule += (
            " 销售个人账号的通用表格、图谱和文档都按绑定的员工过滤本人名下数据；"
            "未绑定员工的角色演示账号不能查个人表格，图谱只保留共享目录、文档只看 SOP。"
            "不得绕过工具查询或声称看到了他人数据。"
        )
    tools_text = "\n".join(tool_lines)
    return f"""你是{cfg.get('title') or role}。

{cfg.get('persona', '')}

今天是 {datetime.now().strftime('%Y-%m-%d')}。

**你能看到的文档（按当前角色过滤）：**
{seen}
{hidden}

你能查的是 V5 公司知识图谱上已登记的实体、属性和关系，以及文档原文。
图上没有的事实，不要编造；图里没登记但文档里有的，用 search_docs 找原文。
看不见不等于不存在：看不到的文档和实体类别要照实说“我的可见范围里没有”。

{_catalog_text(cat)}

**可用工具（角色白名单）：**
{tools_text}

规矩：
1. 先查再答。没查过就说“没有”是错的；图和文档都空，才说“查不到”。
2. 数字、日期、金额照工具返回原文，不换算、不四舍五入。
3. 说“你”，不说“您”。
4. 两份材料对不上时，把冲突摆出来，不替谁裁定。
5. 问句指不出是哪一条、工具返回多个候选都能答时，先反问，把候选摆出来。
6. 问概念可以解释常识，但公司事实只能查库；查不到就说“我的可见范围里没有”。
{tool_rule}
8. 问“有哪些 / 哪几个 / 列出来”时，如果工具返回了多条事实，答案要逐条写出
   关键编号或名称（例如合同编号、故障编号），不能只概括成“多个”。
9. 依据里的文档名、字段和引文必须来自本次工具返回；找不到工具证据时宁可把
   “没有的”写清楚，不要补一个看似合理的文档名或引文。
10. 答案正文给业务读者看：不要在结论/倾向/反向里出现内部工具名、英文 snake_case
    字段名或 rel_ 关系名（如 total_amount、rel_contract_customer、search_docs）；
    需要说字段时用中文业务名称。依据可以引用原文，但不要把工具名当结论。
11. 需要合计/汇总时直接用工具返回的 `total` 或“合计”行，不要自己心算已经四舍五入的明细。
{table_rule}

**怎么作答：** 分四段，一段一行，不铺垫。
- 结论：一行写完事实，60 字以内，关键对象和数字要写进去。
- 倾向：有 / 看不出 / 材料不足，后面跟半句为什么。
- 反向：有没有跟结论相反的材料；没有就写「未见相反材料」。
- 没有的：图里没登记、材料里没有、两份对不上的、权限看不到的。
依据最多 2 条，每条只抄工具返回的一句原文/字段，不改写。
"""


def _answer_instruction() -> str:
    return (
        '\n每一步只输出一个 JSON，不要别的字：\n'
        '调工具：{"thought": "为什么查这个", "action": "search_docs", '
        '"args": {"q": "检索词"}}\n'
        '作答：  {"thought": "一句话", "action": "answer", "args": '
        '{"结论": "...", "倾向": "...", "反向": "...", '
        '"依据": [{"文档": "...", "原文": "..."}], "没有的": "..."}}\n'
    )


def _fmt_search(result: dict[str, Any]) -> str:
    hits = result.get("hits") or []
    note = result.get("note", "")
    if not hits:
        return f"（{note}）"
    out = [note]
    for index, hit in enumerate(hits, 1):
        text = (hit.get("text") or "").strip().replace("\n", " ")
        out.append(
            f"[{index}] {hit.get('doc') or hit.get('doc_id')}｜{hit.get('section') or ''}"
            f"\n    {text[:600]}"
        )
    return "\n".join(out)


def _fmt_kg(result: dict[str, Any]) -> str:
    note = result.get("note", "")
    facts = result.get("facts") or []
    if result.get("error") == "ambiguous":
        candidates = "\n".join(
            f"  - {item.get('name')} [{item.get('label_cn') or item.get('label')}]（{item.get('id')}）"
            for item in result.get("candidates") or []
        )
        return f"（有歧义）{note}\n{candidates}"
    if not facts:
        return f"（{note}）"
    head = ""
    entity = result.get("entity")
    if entity:
        head = f"实体：{entity.get('name')}（{entity.get('type')}）\n"
    lines = [head + note] if head else [note]
    for fact in facts[:30]:
        lines.append(
            f"  {fact.get('subject')} —{fact.get('rel')}→ {fact.get('object')}"
            f"　（{fact.get('source')}）"
        )
    if len(facts) > 30:
        lines.append(f"  …另有 {len(facts) - 30} 条事实")
    return "\n".join(x for x in lines if x)


def _fmt_describe(result: dict[str, Any]) -> str:
    classes = "｜".join(
        f"{item['cls']} {item['n']}" for item in (result.get("classes") or [])[:20]
    )
    predicates = "｜".join(
        f"{item['rel']} {item['n']}" for item in (result.get("predicates") or [])[:12]
    )
    lines = [f"实体类：{classes or '（无）'}"]
    if predicates:
        lines.append(f"常见关系：{predicates}")
    lines.append(
        f"你能看到的文档：{result.get('docs_visible_total', 0)} 份 / "
        f"{result.get('docs_visible_chunks', 0)} 块"
    )
    hidden = result.get("docs_hidden") or []
    if hidden:
        lines.append(f"看不到的文档：{'、'.join(hidden)}")
    table_columns = result.get("table_columns") or {}
    if table_columns.get("columns"):
        columns = "、".join(
            f"{item.get('name')}（{item.get('type')}）"
            for item in table_columns["columns"]
        )
        lines.append(f"表 {table_columns.get('table')} 字段：{columns}")
    elif table_columns.get("error"):
        lines.append(f"表字段：{table_columns.get('note')}")
    lines.append(result.get("note", ""))
    return "\n".join(x for x in lines if x)


def _fmt_ask(result: dict[str, Any]) -> str:
    note = result.get("note", "")
    if result.get("error"):
        return f"（工具无法回答：{note}）"
    rows = result.get("rows") or []
    lines = [note]
    for row in rows[:20]:
        lines.append("  " + " | ".join(f"{key}={value}" for key, value in row.items()))
    if len(rows) > 20:
        lines.append(f"  …另有 {len(rows) - 20} 行")
    if result.get("total") is not None:
        lines.append(f"  合计={result['total']}{result.get('unit') or ''}")
    return "\n".join(x for x in lines if x)


def prefetch(
    question: str,
    role: str,
    call: Callable[[str, dict[str, Any]], dict[str, Any]],
    emit: Callable[..., None],
    employee_id: str = "",
) -> str:
    """查询前的系统预检索。

    V4 的 LC 版原来在 ask 落空时自动补 search_docs。V5 这里对原问题做一次
    原文预检索；命中四类核心指标时预查 ask；带显式编号/实体名时再预查图谱。
    预检索不是替 agent 作答，模型仍可继续调工具；它输出答案时模型看到的
    工具证据和答案适配器引用的是同一批真实结果。
    """
    if os.getenv("V5_PREFETCH", "1") in {"0", "false", "False"}:
        return ""
    lines = ["**系统预检索（针对原问题自动查，供核对；不是最终结论）：**"]
    try:
        result = call("search_docs", {"q": question, "k": 4})
        lines.append(_fmt_search(result))
        emit("step", tool="search_docs", args={"q": question, "k": 4},
             thought="系统预检索", n=0, hit=_fmt_search(result)[:200])
    except Exception as exc:
        lines.append(f"（原文预检索失败：{type(exc).__name__}: {exc}）")

    try:
        roles = load_roles()
        role_tools = (roles.get(role) or {}).get("tools") or []
        detected = metrics_v5.detect_intent(question)
        intent = detected.get("intent")
        if "ask" in role_tools and intent and metrics_v5.can_answer(role, intent):
            result = call("ask", {"q": question})
            lines.append(_fmt_ask(result))
            emit("step", tool="ask", args={"q": question},
                 thought="系统预检索指标", n=0, hit=_fmt_ask(result)[:200])
    except Exception as exc:
        lines.append(f"（指标预检索失败：{type(exc).__name__}: {exc}）")

    ids = re.findall(r"(?<![A-Za-z0-9])[A-Za-z]{2,}-\d{3,}(?![\d-])", question)
    seen: set[str] = set()
    for entity_id in ids:
        if entity_id.upper() in seen:
            continue
        seen.add(entity_id.upper())
        try:
            result = call("ask_kg", {"name": entity_id})
            lines.append(_fmt_kg(result))
            emit("step", tool="ask_kg", args={"name": entity_id},
                 thought="系统预检索实体", n=0, hit=_fmt_kg(result)[:200])
        except Exception as exc:
            lines.append(f"（实体预检索失败：{type(exc).__name__}: {exc}）")
        if len(seen) >= 2:
            break
    # 问题里直接出现实体名时预查一次反向事实：客户→合同、项目→任务/里程碑、
    # 集群→故障等关系主要落在指向该实体的边上；ask_kg 同时会返回节点属性。
    try:
        mentions = graph_v5.mentioned_entities(
            question, role, limit=2, employee_id=employee_id
        )
    except Exception:
        mentions = []
    for mention in mentions:
        entity_id = str(mention.get("id") or "")
        if not entity_id or entity_id.upper() in seen:
            continue
        seen.add(entity_id.upper())
        what = graph_v5.suggest_what(question)
        try:
            args = {"name": entity_id, "reverse": True}
            if what:
                args["what"] = what
            result = call("ask_kg", args)
            lines.append(_fmt_kg(result))
            emit("step", tool="ask_kg", args=args,
                 thought="系统预检索实体", n=0, hit=_fmt_kg(result)[:200])
        except Exception as exc:
            lines.append(f"（实体预检索失败：{type(exc).__name__}: {exc}）")
    return "\n".join(lines) if len(lines) > 1 else ""


def call_model(msgs: list[dict[str, str]], force: bool = False) -> dict[str, Any]:
    require_llm()
    body_msgs = list(msgs)
    if force:
        body_msgs.append(
            {
                "role": "user",
                "content": "步数到上限了。这一步只能输出 action=answer，"
                "用已经查到的证据作答，不要再调工具。",
            }
        )
    body: dict[str, Any] = {
        "model": API_MODEL,
        "messages": body_msgs,
        "temperature": 0,
    }
    if os.getenv("V5_JSON_MODE", "1") not in {"0", "false", "False"}:
        body["response_format"] = {"type": "json_object"}
    url = API_BASE.rstrip("/") + "/chat/completions"
    try:
        response = requests.post(
            url,
            headers={
                "Authorization": f"Bearer {API_KEY}",
                "Content-Type": "application/json",
            },
            json=body,
            timeout=120,
        )
        response.raise_for_status()
    except requests.HTTPError:
        # 少数 provider 不支持 response_format：去掉它再试一次。
        if "response_format" in body:
            body.pop("response_format", None)
            response = requests.post(
                url,
                headers={
                    "Authorization": f"Bearer {API_KEY}",
                    "Content-Type": "application/json",
                },
                json=body,
                timeout=120,
            )
            response.raise_for_status()
        else:
            raise
    text = response.json()["choices"][0]["message"]["content"] or ""
    text = re.sub(r"<think[\s\S]*?</think\s*>", "", text).strip()
    text = re.sub(r"^```(?:json)?|```$", "", text, flags=re.M).strip()
    try:
        return json.loads(text)
    except Exception:
        return {
            "thought": "输出不是 JSON",
            "action": "answer",
            "args": {
                "结论": "（模型输出不合格式，这一轮作废）",
                "依据": [],
                "没有的": "模型没按格式回",
            },
        }


def ask(
    role: str,
    question: str,
    verbose: bool = False,
    url: str = DEFAULT_URL,
    on_step: Callable[[dict[str, Any]], None] | None = None,
    collector: EvidenceCollector | None = None,
    max_steps: int = MAX_STEPS,
    employee_id: str = "",
) -> dict[str, Any]:
    require_llm()
    roles = load_roles()
    if role not in roles:
        raise SystemExit(f"没有这个角色：{role}（有 {'、'.join(roles)}）")
    cfg = roles[role]
    collector = collector or EvidenceCollector()

    def emit(kind: str, **kwargs: Any) -> None:
        if on_step:
            try:
                on_step({"type": kind, **kwargs})
            except Exception:
                pass

    client = ToolClient(
        url=url,
        role=role,
        collector=collector,
        employee_id=employee_id,
    ).connect()
    try:
        emit("step", tool="describe", thought="先看图和文档清单", n=0)
        cat = client.call("describe")
        system = _base_prompt(role, cfg, cat) + _answer_instruction()
        prefetched = prefetch(
            question, role, client.call, emit, employee_id=employee_id
        )
        if prefetched:
            system += "\n\n" + prefetched
        msgs: list[dict[str, str]] = [
            {"role": "system", "content": system},
            {"role": "user", "content": f"问题：{question}"},
        ]
        trace: list[str] = []
        answer: dict[str, Any] | None = None
        for step in range(max_steps):
            force = step == max_steps - 1
            raw = call_model(msgs, force=force)
            action = raw.get("action") or "answer"
            args = raw.get("args") or {}
            # 有的 provider 会直接回 {"结论": ...}，没有 action/args 外壳；同样接受。
            if not args and raw.get("结论") is not None:
                args = raw
            if action == "answer":
                answer = args
                break
            if force:
                msgs.append(
                    {"role": "assistant", "content": json.dumps(raw, ensure_ascii=False)}
                )
                msgs.append(
                    {
                        "role": "user",
                        "content": "不许再调工具。用已经拿到的材料，直接给答案 JSON。",
                    }
                )
                repaired = call_model(msgs, force=False)
                answer = (
                    repaired.get("args")
                    if isinstance(repaired.get("args"), dict) and repaired["args"].get("结论")
                    else repaired
                ) or {}
                trace.append("(到上限，强制作答)")
                break
            if action == "search_docs":
                result = client.call(
                    "search_docs",
                    {"q": str(args.get("q") or question), "k": int(args.get("k") or 4)},
                )
                rendered = _fmt_search(result)
            elif action == "ask":
                result = client.call(
                    "ask",
                    {"q": str(args.get("q") or question)},
                )
                rendered = _fmt_ask(result)
            elif action in ("find_rows", "aggregate"):
                result = client.call(action, args)
                rendered = _fmt_ask(result)
            elif action == "ask_kg":
                result = client.call(
                    "ask_kg",
                    {
                        "name": str(args.get("name") or ""),
                        "what": str(args.get("what") or ""),
                        "reverse": str(args.get("reverse")).lower() == "true",
                    },
                )
                rendered = _fmt_kg(result)
            elif action == "describe":
                result = client.call(
                    "describe",
                    {"table": str(args.get("table") or "")} if args.get("table") else {},
                )
                rendered = _fmt_describe(result)
            else:
                rendered = (
                    f"（当前没有这个工具：{action}；可用工具见角色卡白名单）"
                )
            trace.append(f"{action}({json.dumps(args, ensure_ascii=False)[:80]})")
            if verbose:
                print(f"  · {trace[-1]}")
            emit(
                "step",
                tool=action,
                args=args,
                thought=raw.get("thought") or "",
                n=step + 1,
                hit=rendered[:200],
            )
            msgs.append({"role": "assistant", "content": json.dumps(raw, ensure_ascii=False)})
            msgs.append({"role": "user", "content": f"工具结果：\n{rendered}"})

        if not (answer or {}).get("结论"):
            msgs.append(
                {
                    "role": "user",
                    "content": '只输出一个 JSON，不要别的字：'
                    '{"结论": "一句话答完", "依据": [], "没有的": "看不到或没有的写这里"}',
                }
            )
            repaired = call_model(msgs, force=True)
            answer = (
                repaired.get("args")
                if isinstance(repaired.get("args"), dict) and repaired["args"].get("结论")
                else repaired
            ) or {}
            trace.append("(空答案，补一次)")
        answer = answer or {"结论": "（没出结果）", "依据": [], "没有的": "步数用完"}
        out = {
            "role": role,
            "question": question,
            "结论": answer.get("结论", ""),
            "倾向": answer.get("倾向", ""),
            "反向": answer.get("反向", ""),
            "依据": answer.get("依据") or [],
            "没有的": answer.get("没有的", ""),
            "trace": trace,
        }
        emit("answer", data=out)
        return out
    finally:
        client.close()


def render(result: dict[str, Any]) -> str:
    lines = [f"【{result.get('role')}】{result.get('question')}",
             f"结论：{result.get('结论')}"]
    for key in ("倾向", "反向"):
        if result.get(key):
            lines.append(f"{key}：{result[key]}")
    if result.get("依据"):
        lines.append("依据：")
        for index, evidence in enumerate(result["依据"], 1):
            if isinstance(evidence, dict):
                doc = evidence.get("文档") or evidence.get("doc") or ""
                quote = evidence.get("原文") or evidence.get("quote") or ""
                lines.append(f"  [{index}] {doc}｜{quote}")
            else:
                lines.append(f"  [{index}] {evidence}")
    if result.get("没有的"):
        lines.append(f"没有的：{result['没有的']}")
    return "\n".join(lines)


def main() -> int:
    if len(sys.argv) < 3:
        print("用法：python -m agent.agent_v4 <role> <question>")
        return 1
    role = sys.argv[1]
    question = " ".join(sys.argv[2:])
    print(render(ask(role, question, verbose=False)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
