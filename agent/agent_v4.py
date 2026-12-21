"""手写版 V5 agent：保留 V4 的 action/args 循环、步数上限和答案形状。

第一阶段只暴露三个工具：describe / search_docs / ask_kg。提示词里只出现
这三个工具，不把 V4 的 find_rows/aggregate 等未接入能力写进去。
"""
from __future__ import annotations

import json
import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Any, Callable

import requests

from . import conversation_v5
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
            "   在职人数、合同状态、毛利率、预算执行、API 用量、GPU 利用率、产品线服务客户）时，\n"
            "   只要问题属于上方列出的已接入指标，直接把整个问题交给 `ask`；\n"
            "   它返回的 rows/table 就是表格口径。\n"
            "   返回 unsupported/denied 时照实说明这个指标或角色权限不可用，不自己写 SQL，\n"
            "   也不要把检索到的几行当成全量统计。\n"
            "   普通单表分组/求和/明细（如“各产品线的订单总金额”）直接走 `aggregate`/`find_rows`，\n"
            "   不要先猜 `ask` 能答、白白浪费一次调用。"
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
            f"{len(tool_lines) + 1}. `find_rows`: `{{\"table\": \"表名\", \"where\": {{\"列\": \"值\"}}, \"columns\": [\"列\"], \"order_by\": \"排序列\", \"descending\": false, \"limit\": 20}}`。\n"
            "   单表只读明细；where 只接受等值条件；用 describe(table=...) 先看字段；"
            "order_by 必须是可见列，descending=true 表示按该列倒序取前 N 行（空值排最后）。"
            "问「最近 / 最新 / 最大 / 前几名」的明细时先排序，不要只返回状态分布。"
        )
    if "aggregate" in tools_all:
        tool_lines.append(
            f"{len(tool_lines) + 1}. `aggregate`: `{{\"table\": \"表名\", \"column\": \"列\", \"op\": \"sum|avg|min|max|count\", \"where\": {{}}, \"group_by\": [\"列\"], \"limit\": 20}}`。\n"
            "   单列聚合/分组；不写 SQL、不做跨表连接、不算毛利率/占比/逾期率等比率。"
        )
    if "verify" in tools_all:
        tool_lines.append(
            f"{len(tool_lines) + 1}. `verify`: `{{\"claim\": \"要核的说法原样（带数字）\", \"metric\": \"表名.列名 或 指标 key/中文名\", \"where\": {{}}, \"op\": \"count|sum|avg|min|max\"}}`。\n"
            "   按表列或指标重算一个数，和说法里的数字比对；返回 ok / claim_value / table_value / unit / note。"
        )
    if "profile" in tools_all:
        tool_lines.append(
            f"{len(tool_lines) + 1}. `profile`: `{{\"name\": \"实体名或编号\", \"what\": \"收窄字段/关系（可空）\"}}`。\n"
            "   看一个实体的全部一跳档案：属性+出入边按关系分组，适合「这家客户/这个人/这个项目有什么」。"
        )
    if "compare" in tools_all:
        tool_lines.append(
            f"{len(tool_lines) + 1}. `compare`: `{{\"names\": \"实体A,实体B,实体C\", \"dimension\": \"字段/关系名（可空）\"}}`。\n"
            "   把几个实体放在同一维度横向对照；判断「谁更好/差异」先摆同维度参照。"
        )
    if "assess" in tools_all:
        tool_lines.append(
            f"{len(tool_lines) + 1}. `assess`: `{{\"name\": \"实体名或编号\"}}`。\n"
            "   把一个实体能算的跨表维度一次算完（签单/订单/回款/项目/故障/API 等）；只给数、不下结论。"
        )
    if "semantic_query" in tools_all:
        tool_lines.append(
            f"{len(tool_lines) + 1}. `semantic_query`: "
            '`{"metric": "contract_amount", "period": "2026 Q3", "dimension": "产品线", '
            '"filters": {"status": "执行中"}, "limit": 20}`。\n'
            "   通用语义层：指标 + 维度 + 期间 + 过滤，支持比率（毛利率/预算执行率/回款逾期率/API错误率/GPU利用率）；"
            "指标 key、可用维度以工具返回的 note 或 describe 的 metrics 为准。"
        )
    if "link_query" in tools_all:
        tool_lines.append(
            f"{len(tool_lines) + 1}. `link_query`: "
            '`{"start": "字节跳动", "start_table": "customer", "target": "receipt", "hops": 4, '
            '"filters": {}, "limit": 20}` 或显式 '
            '`{"path": "customer->contract->order->invoice->receipt"}`。\n'
            "   按 schema 血缘做 1–5 跳受控关联查询（客户→合同→订单→发票→回款、项目→缺陷/里程碑等）；"
            "只允许当前角色可查表。"
        )
    if "resolve_entity" in tools_all:
        tool_lines.append(
            f"{len(tool_lines) + 1}. `resolve_entity`: "
            '`{"name": "待解析名字/编号/术语", "kind": "可选类别", "context": "可选原句"}`。\n'
            "   解析标准实体/候选/术语口径；status=ambiguous 时带 candidates，"
            "不要猜，直接向用户说明候选并让其点选（适配器会展示可点澄清）。"
        )
    if generic_enabled:
        table_names = "、".join(tables_v5.allowed_tables(role)) or "无"
        table_rule = (
            "12. **通用表格工具只做单表列级查询。** 可查表（先 describe(table=表名) 看字段）：\n"
            f"    {table_names}\n"
            "    find_rows 查明细；aggregate 对单列做 count/sum/avg/min/max，"
            "where 只支持等值条件，group_by 最多两个字段。\n"
            "    问最近签约 / 最近回款 / 最新事件等明细时，用 find_rows 的 order_by + descending=true 按对应日期列倒序取前 N 行；\n"
            "    “哪些、清单、列表”类问题以明细行为主，不要只给分组计数。\n"
            "    用户口语说“最近签收 / 刚签下的合同”且表里没有签收日期 / 签收状态列时，默认按最接近的签署日期字段"
            "（如 contract.sign_date）倒序列出近期合同，并在说明里注明口径；若用户明确指项目验收，再查验收表。"
            "不要因为缺少同名字段就直接说无法回答。\n"
            "    字段以 describe 返回为准；不在可查表/列里的字段不存在或已脱敏，不要猜。\n"
            "    不写 SQL、不做跨表连接；比率/占比/跨表指标用 ask，ask 不支持就说明缺什么。\n"
            "    aggregate 返回的 `unit`（列单位）与 `total`（未分组合计）是表口径，直接用它们写单位和合计，\n"
            "    不要说“工具没标注单位 / 没给合计行”。表格只有部分取值时，按实际返回行写，并说明缺失范围。\n"
            "    图谱里实体没有边不代表业务上不存在：产品线/业务线服务客户、订单金额等文本字段关系，\n"
            "    应通过 aggregate/find_rows 查 contract、order、business_line_mapping 等表。"
        )
    else:
        table_rule = ""
    judgment_rule = ""
    if any(tool in tools_all for tool in ("verify", "profile", "compare", "assess")):
        judgment_rule = (
            "\n13. **判断类问题先把事实算全再下判断。**"
            "「某人/某客户怎么样、有什么」先 `profile` 看全档案；要跨表数字用 `assess`；"
            "要比较多个对象用 `compare` 摆同一维度；要核一个数字/说法用 `verify` 重算并看 `ok`。"
            "assess/compare 只给数不下结论，结论必须由返回的数字/事实支撑；"
            "verify 返回 `ok=false` 时把两边数值和口径差异如实说出来；"
            "实体不在可见范围或字段被脱敏时按 note 说明，不要用常识或估计补数字。"
        )
    if role == "sales":
        table_rule += (
            " 销售个人账号的通用表格、图谱和文档都按绑定的员工过滤本人名下数据；"
            "未绑定员工的角色演示账号不能查个人表格，图谱只保留共享目录、文档只看 SOP。"
            "不得绕过工具查询或声称看到了他人数据。"
        )
    advanced_rule = ""
    if any(tool in tools_all for tool in ("semantic_query", "link_query", "resolve_entity")):
        rules = []
        if "semantic_query" in tools_all:
            rules.append(
                "指标+维度+期间+过滤的统计（含日期区间、跨表比率、按月趋势）优先用 `semantic_query`；"
                "已接入的固定问法仍可用 `ask`，单表明细/聚合用 `find_rows`/`aggregate`。"
            )
        if "link_query" in tools_all:
            rules.append(
                "需要固定多跳链路（客户→合同→订单→发票→回款、项目→缺陷/里程碑/验收、产品线→合同客户）"
                "用 `link_query`，不要自己猜 JOIN；链路被权限拒绝时照实说明。"
            )
        if "resolve_entity" in tools_all:
            rules.append(
                "人物/客户/项目称呼有歧义，或问的是“营收/毛利率”等术语口径时，先用 `resolve_entity`；"
                "返回 ambiguous 或 note 要求确认时，不要硬猜，结论里说明候选让用户点选；"
                "返回 term 时按 terms 里的指标口径继续查询。"
            )
        rules.append(
            "系统预检索里已经给出的证据（同一问题/同一检索词/同一实体）不要重复调用同一工具；"
            "只有需要补充新关键词、新实体或下钻时才再调工具。"
        )
        advanced_rule = "\n\n**补充规则：**\n" + "\n".join(f"- {line}" for line in rules)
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
{table_rule}{judgment_rule}{advanced_rule}

**怎么作答：** 分五段，一段一行，不铺垫。
- 结论：一行写完事实，60 字以内，关键对象和数字要写进去。
- 说明：2—4 句、100—260 字，把关键数字、对比/趋势、口径、原因或影响讲清楚；至少写出一个工具返回的具体数字或事实，不要只重复结论，也不要写空话套话。简单问题也补充一句依据或背景。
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
        '{"结论": "...", "说明": "2—4 句、100—260 字，写清关键数字/对比/口径/限制", '
        '"倾向": "...", "反向": "...", '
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
    if result.get("docs_visible_page"):
        lines.append(
            f"文档目录第 {result.get('docs_visible_page')}/{result.get('docs_visible_pages', 1)} 页"
            f"（每页 {result.get('docs_visible_page_size', 20)} 份；可用 page/page_size 翻页）"
        )
    lines.append(result.get("note", ""))
    return "\n".join(x for x in lines if x)


def _fmt_profile(result: dict[str, Any]) -> str:
    if result.get("error"):
        candidates = result.get("candidates") or []
        extra = ""
        if candidates:
            extra = "\n候选：" + "；".join(
                f"{item.get('name')}（{item.get('label_cn') or item.get('label')}，{item.get('id')}）"
                for item in candidates[:8]
            )
        return f"（工具无法取档案：{result.get('note')}）{extra}"
    lines = [result.get("note", "")]
    groups = result.get("groups") or []
    for group in groups[:20]:
        lines.append(f"【{group.get('rel')}】{group.get('n')} 条")
        for item in (group.get("items") or [])[:10]:
            date = f"（{item.get('date')}）" if item.get("date") else ""
            lines.append(
                f"  {item.get('subject')} —{item.get('rel')}→ {item.get('object')}{date} "
                f"［{item.get('source')}］"
            )
        if len(group.get("items") or []) > 10:
            lines.append(f"  …另有 {len(group['items']) - 10} 条")
    if len(groups) > 20:
        lines.append(f"…另有 {len(groups) - 20} 组关系")
    return "\n".join(x for x in lines if x)


def _fmt_compare(result: dict[str, Any]) -> str:
    lines = [result.get("note", "")]
    for col in result.get("cols") or []:
        entity = col.get("entity") or {}
        head = f"〔{entity.get('label_cn') or entity.get('type') or ''}·{entity.get('name') or col.get('name')}〕"
        if col.get("error"):
            lines.append(f"{head} 取不到：{col.get('note') or col.get('error')}")
            continue
        lines.append(f"{head} {col.get('n', 0)} 条事实")
        for group in (col.get("groups") or [])[:10]:
            vals = "；".join(
                f"{item.get('rel')}={item.get('object')}"
                for item in (group.get("items") or [])[:8]
            )
            lines.append(f"  {group.get('rel')}：{vals}")
    return "\n".join(x for x in lines if x)


def _fmt_assess(result: dict[str, Any]) -> str:
    if result.get("error"):
        return f"（工具无法评估：{result.get('note')}）"
    lines = [result.get("note", "")]
    for dim_name, values in (result.get("dims") or {}).items():
        if not isinstance(values, dict):
            lines.append(f"【{dim_name}】{values}")
            continue
        if values.get("status"):
            continue
        parts = []
        for key, value in values.items():
            if isinstance(value, dict):
                parts.append(key + "=" + "，".join(f"{k}:{v}" for k, v in value.items()))
            else:
                parts.append(f"{key}={value}")
        lines.append(f"【{dim_name}】" + "；".join(parts))
    return "\n".join(x for x in lines if x)


def _fmt_link(result: dict[str, Any]) -> str:
    note = result.get("note") or ""
    if result.get("error"):
        candidates = result.get("candidates") or []
        extra = ""
        if candidates:
            extra = "\n候选：" + "；".join(
                f"{item.get('name')}（{item.get('label_cn') or item.get('label')}，{item.get('id')}）"
                for item in candidates[:8]
            )
        return f"（工具无法关联查询：{note}）{extra}"
    lines = [note]
    path_cn = result.get("path_cn") or " → ".join(result.get("path") or []) or ""
    if path_cn:
        lines.append(f"链路：{path_cn}")
    rows = result.get("rows") or []
    for row in rows[:12]:
        lines.append("  " + " | ".join(f"{key}={value}" for key, value in row.items()))
    if len(rows) > 12:
        lines.append(f"  …另有 {len(rows) - 12} 行")
    return "\n".join(x for x in lines if x)


def _fmt_resolve(result: dict[str, Any]) -> str:
    if result.get("error") in {"invalid_request", "query_error"}:
        return f"（实体解析失败：{result.get('note')}）"
    lines = [
        f"状态：{result.get('status')}；解析词：{result.get('query')}"
        + (f"；类型过滤：{result.get('kind')}" if result.get("kind") else "")
    ]
    entity = result.get("entity")
    if entity:
        lines.append(
            f"标准实体：{entity.get('name')}（{entity.get('label_cn') or entity.get('type')}，"
            f"编号 {entity.get('id')}，{entity.get('how')}）"
        )
    candidates = result.get("candidates") or []
    if candidates:
        lines.append(
            "候选："
            + "；".join(
                f"{item.get('name')}（{item.get('label_cn') or item.get('type')}，{item.get('id')}）"
                for item in candidates[:8]
            )
        )
    for term in (result.get("terms") or [])[:5]:
        lines.append(
            f"术语口径：{term.get('title')}（key={term.get('key')}，来源 {term.get('source')}，"
            f"单位 {term.get('unit') or '无'}）"
        )
    if result.get("note"):
        lines.append(str(result.get("note")))
    return "\n".join(x for x in lines if x)


def _fmt_verify(result: dict[str, Any]) -> str:
    if result.get("error"):
        return f"（工具无法核对：{result.get('note')}）"
    lines = [result.get("note", "")]
    lines.append(
        f"ok={result.get('ok')}；说法={result.get('claim_value')}{result.get('claim_unit') or ''}；"
        f"重算={result.get('table_value')}{result.get('unit') or ''}；"
        f"metric={result.get('metric_title') or result.get('metric')}；"
        f"source={result.get('source')}"
    )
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


def _prefetch_render(tool: str, result: dict[str, Any]) -> str:
    if tool == "search_docs":
        return _fmt_search(result)
    if tool == "ask":
        return _fmt_ask(result)
    if tool == "ask_kg":
        return _fmt_kg(result)
    return json.dumps(result, ensure_ascii=False)


def build_prefetch_tasks(
    question: str, role: str, employee_id: str = ""
) -> list[tuple[str, dict[str, Any], str]]:
    """构造预检索任务列表；不执行网络调用，供同一 MCP 会话并发批量执行。"""
    if os.getenv("V5_PREFETCH", "1") in {"0", "false", "False"}:
        return []
    tasks: list[tuple[str, dict[str, Any], str]] = []
    tasks.append(("search_docs", {"q": question, "k": 4}, "系统预检索"))
    try:
        roles = load_roles()
        role_tools = (roles.get(role) or {}).get("tools") or []
        detected = metrics_v5.detect_intent(question)
        intent = detected.get("intent")
        if "ask" in role_tools and intent and metrics_v5.can_answer(role, intent):
            tasks.append(("ask", {"q": question}, "系统预检索指标"))
    except Exception:
        pass

    seen: set[str] = set()
    ids = re.findall(r"(?<![A-Za-z0-9])[A-Za-z]{2,}-\d{3,}(?![\d-])", question)
    for entity_id in ids:
        if entity_id.upper() in seen:
            continue
        seen.add(entity_id.upper())
        tasks.append(("ask_kg", {"name": entity_id}, "系统预检索实体"))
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
        args: dict[str, Any] = {"name": entity_id, "reverse": True}
        what = graph_v5.suggest_what(question)
        if what:
            args["what"] = what
        tasks.append(("ask_kg", args, "系统预检索实体"))
    return tasks


def render_prefetch(
    tasks: list[tuple[str, dict[str, Any], str]],
    results: list[Any],
    emit: Callable[..., None],
) -> str:
    if not tasks:
        return ""
    lines = ["**系统预检索（针对原问题自动查，供核对；不是最终结论）：**"]
    for (tool, args, thought), result in zip(tasks, results):
        if isinstance(result, Exception) or result is None:
            lines.append(
                f"（{tool} 预检索失败：{type(result).__name__ if isinstance(result, Exception) else '无结果'}: {result}）"
            )
            continue
        rendered = _prefetch_render(tool, result)
        lines.append(rendered)
        emit(
            "step",
            tool=tool,
            args=args,
            thought=thought,
            n=0,
            hit=rendered[:200],
        )
    return "\n".join(lines) if len(lines) > 1 else ""


def prefetch(
    question: str,
    role: str,
    call: Callable[[str, dict[str, Any]], dict[str, Any]],
    emit: Callable[..., None],
    employee_id: str = "",
    parallel_factory: Callable[[EvidenceCollector], Any] | None = None,
    collector: EvidenceCollector | None = None,
) -> str:
    """查询前的系统预检索（兼容入口）；生产路径直接用 build/render + call_many。"""
    tasks = build_prefetch_tasks(question, role, employee_id)
    if not tasks:
        return ""
    results: list[Any] = []
    if parallel_factory and collector is not None and len(tasks) > 1:
        def run_task(tool: str, args: dict[str, Any]):
            local = EvidenceCollector()
            cli = None
            try:
                cli = parallel_factory(local)
                return cli.call(tool, args), local, None
            except Exception as exc:  # noqa: BLE001
                return None, local, exc
            finally:
                if cli is not None:
                    try:
                        cli.close()
                    except Exception:
                        pass

        with ThreadPoolExecutor(
            max_workers=min(4, len(tasks)), thread_name_prefix="v5-prefetch"
        ) as pool:
            futures = [pool.submit(run_task, tool, args) for tool, args, _ in tasks]
            responses = [future.result() for future in futures]
        for result, local, exc in responses:
            if local.calls:
                collector.merge(local)
            results.append(exc if exc is not None else result)
    else:
        for tool, args, _ in tasks:
            try:
                results.append(call(tool, args))
            except Exception as exc:  # noqa: BLE001
                results.append(exc)
    return render_prefetch(tasks, results, emit)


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
    history: Any = None,
) -> dict[str, Any]:
    require_llm()
    roles = load_roles()
    if role not in roles:
        raise SystemExit(f"没有这个角色：{role}（有 {'、'.join(roles)}）")
    cfg = roles[role]
    collector = collector or EvidenceCollector()
    context = conversation_v5.build_context(question, history, role, employee_id)
    effective_question = str(context.get("standalone") or question)
    cache: dict[str, dict[str, Any]] = {}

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
        cache=cache,
    ).connect()
    try:
        emit("step", tool="describe", thought="先看图和文档清单", n=0)
        tasks = build_prefetch_tasks(effective_question, role, employee_id)
        batch = [("describe", {})] + [(tool, args) for tool, args, _ in tasks]
        responses = client.call_many(batch)
        cat = responses[0] if isinstance(responses[0], dict) else {}
        system = _base_prompt(role, cfg, cat) + _answer_instruction()
        context_text = conversation_v5.format_prompt(context)
        if context_text:
            system += "\n\n" + context_text
        prefetched = render_prefetch(tasks, responses[1:], emit)
        if prefetched:
            system += "\n\n" + prefetched
        user_text = f"问题：{question}"
        if effective_question and effective_question != question:
            user_text += f"\n（结合上文补全后的问题：{effective_question}）"
        msgs: list[dict[str, str]] = [
            {"role": "system", "content": system},
            {"role": "user", "content": user_text},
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
            elif action in ("find_rows", "aggregate", "semantic_query"):
                result = client.call(action, args)
                rendered = _fmt_ask(result)
            elif action == "link_query":
                result = client.call(action, args)
                rendered = _fmt_link(result)
            elif action == "resolve_entity":
                result = client.call(action, args)
                rendered = _fmt_resolve(result)
            elif action in ("profile", "compare", "assess", "verify"):
                result = client.call(action, args)
                renderer = {
                    "profile": _fmt_profile,
                    "compare": _fmt_compare,
                    "assess": _fmt_assess,
                    "verify": _fmt_verify,
                }[action]
                rendered = renderer(result)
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
                describe_args: dict[str, Any] = {}
                if args.get("table"):
                    describe_args["table"] = str(args.get("table"))
                if args.get("page"):
                    describe_args["page"] = args.get("page")
                if args.get("page_size"):
                    describe_args["page_size"] = args.get("page_size")
                if args.get("include_docs") is not None:
                    describe_args["include_docs"] = args.get("include_docs")
                result = client.call("describe", describe_args)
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
            "说明": answer.get("说明", ""),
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
