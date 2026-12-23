# -*- coding: utf-8 -*-
"""kg_agent.py — 慢路径智能体：PLAN → CALL → OBSERVE → DECIDE

【已弃用】生产入口在 kg_agent_v2.py（main.py 只导入 v2）。
本文件仅保留旧行为，供 test_legacy_agent.py 做历史口径对照，勿新增功能。

边界（硬约束，代码里逐条落实）：
  · 最多 3 步（一次工具调用算一步）；
  · 总超时 KG_AGENT_TIMEOUT（默认 20s）；
  · 同一工具 + 同一参数不得重复调用；
  · 连续 2 次空结果 / 报错即终止；
  · 模型的唯一输出是 {"tool": "...", "args": {...}}，绝不生成 SQL；
  · 答案只能由工具返回的数据拼出，取不到就明确拒答，不编造。

说明：P0/P1 沿用确定性版本，保证 44 条智能体契约可复现；
P3 再在此基础上接 LLM 选工具，不改变有界循环与答案边界。
"""
from __future__ import annotations

import json
import os
import re
import time

from .kg_config import type_cn
from .kg_engine import fmt_money, graph_qa
from .kg_llm import _llm_chat, llm_config
from .kg_router import COMPARE_WORDS, route_question
from .kg_spec import SEMANTIC
from .kg_tools import TOOLS, call_tool, validate_args

MAX_STEPS = 3
DEFAULT_TIMEOUT = 20.0
MONEY_FIELD = "total_amount"


# ------------------------------------------------------------
# 基础工具
# ------------------------------------------------------------
def _row_count(res) -> int:
    if not isinstance(res, dict) or res.get("error"):
        return 0
    for key in ("items", "rows", "paths", "nodes"):
        if key in res:
            return len(res.get(key) or [])
    return 1 if res else 0


def _first_item(res) -> dict | None:
    items = (res or {}).get("items") or []
    return items[0] if items else None


def _money_types(types: list[str]) -> list[str]:
    out = []
    for t in types:
        if MONEY_FIELD in ((SEMANTIC.get(t) or {}).get("measures") or {}) and t not in out:
            out.append(t)
    return out


def _fmt(v) -> str:
    try:
        return fmt_money(float(v))
    except (TypeError, ValueError):
        return str(v)


def _refuse(role: str, route: dict, t0: float, reason: str,
            trace: list[dict] | None = None, states: list[str] | None = None) -> dict:
    seq = list(states or [])
    if not seq or seq[-1] != "DECIDE":
        seq.append("DECIDE")
    return {
        "answer": f"抱歉，{reason}。为避免编造，暂不回答。",
        "success": False,
        "refused": True,
        "evidence": [],
        "role": role,
        "route": {"mode": route.get("mode"), "reason": route.get("reason"),
                  "types": route.get("types")},
        "trace": trace or [],
        "states": seq,
        "steps": len(trace or []),
        "elapsed_ms": int((time.monotonic() - t0) * 1000),
    }


# ------------------------------------------------------------
# 主入口
# ------------------------------------------------------------
def ask(question: str, role: str, history: list[dict] | None = None,
        use_llm: bool | None = None) -> dict:
    t0 = time.monotonic()
    route = route_question(question, role, history)

    # 快路径：原有引擎更准更快，直接复用
    if route["mode"] == "fast":
        out = graph_qa(question, role, history)
        out["route"] = {"mode": "fast", "reason": route["reason"], "types": route["types"]}
        out["trace"] = []
        out["states"] = ["FAST", "DECIDE"]
        out["steps"] = 0
        out["elapsed_ms"] = int((time.monotonic() - t0) * 1000)
        out.setdefault("success", bool(out.get("answer")))
        out.setdefault("refused", False)
        return out

    if route["mode"] == "reject":
        return _refuse(role, route, t0, "没有识别到可查询的对象类型")

    template = _pick_template(question, route)
    if template:
        actions, answer_fn, plan_name = template
        out = _execute(role, route, plan_name, actions, answer_fn, t0)
        if out is not None:
            return out

    if use_llm is None:
        use_llm = bool(llm_config().get("enabled"))
    if use_llm:
        out = _run_llm(role, question, route, t0)
        if out is not None:
            return out

    return _refuse(role, route, t0, "当前工具链在 3 步内找不到可靠的取数路径")


# ------------------------------------------------------------
# 状态机：CALL → OBSERVE，最后 DECIDE
# ------------------------------------------------------------
def _execute(role: str, route: dict, plan_name: str, actions: list[dict],
             answer_fn, t0: float) -> dict | None:
    trace: list[dict] = []
    states = ["PLAN"]
    obs: list[dict] = []
    ctx: dict = {"obs": obs}
    seen: set[str] = set()
    empty_streak = 0
    stop = ""
    timeout = float(os.environ.get("KG_AGENT_TIMEOUT") or DEFAULT_TIMEOUT)

    for action in actions:
        if len(trace) >= MAX_STEPS:
            stop = "max_steps"
            break
        if time.monotonic() - t0 > timeout:
            stop = "timeout"
            break
        args = action["args"](ctx) if callable(action["args"]) else dict(action["args"])
        if args is None:
            stop = "no_args"
            break
        args = {**args, "role": role}
        key = json.dumps({"tool": action["tool"], "args": args},
                         sort_keys=True, ensure_ascii=False)
        if key in seen:
            stop = "duplicate"
            break
        seen.add(key)

        states.append("CALL")
        t1 = time.monotonic()
        res = call_tool(action["tool"], args)
        ms = int((time.monotonic() - t1) * 1000)
        ok = not (isinstance(res, dict) and res.get("error"))
        rows = _row_count(res)
        rec = {"step": len(trace) + 1, "tool": action["tool"],
               "args": {k: v for k, v in args.items() if k != "role"},
               "rows": rows, "ms": ms, "ok": ok}
        if not ok:
            rec["error"] = str(res.get("error"))[:200]
        trace.append(rec)
        states.append("OBSERVE")
        obs.append({"tool": action["tool"], "args": args, "result": res})
        ctx["obs"] = obs

        if not ok or rows == 0:
            empty_streak += 1
            if empty_streak >= 2:
                stop = "empty"
                break
        else:
            empty_streak = 0

    states.append("DECIDE")
    answered = answer_fn(ctx) if obs else None
    if answered:
        answer, evidence = answered
        return {
            "answer": answer,
            "success": True,
            "refused": False,
            "evidence": evidence[:20],
            "role": role,
            "route": {"mode": "slow", "reason": route["reason"],
                      "types": route["types"]},
            "plan": plan_name,
            "trace": trace,
            "states": states,
            "steps": len(trace),
            "elapsed_ms": int((time.monotonic() - t0) * 1000),
        }
    reason = {"timeout": "取数超时", "empty": "连续两次没有取到数据",
              "duplicate": "取数路径出现重复调用", "max_steps": "3 步内无法完成"}.get(
        stop, "现有工具无法回答该问题")
    return _refuse(role, route, t0, reason, trace, states)


# ------------------------------------------------------------
# 模板识别（确定性规划，不依赖模型）
# ------------------------------------------------------------
def _pick_template(question: str, route: dict):
    parsed = route["parsed"]
    named = parsed.get("named") or []
    tw = parsed.get("type_words") or []
    q = question

    if (len(route["types"]) >= 2 and any(w in q for w in COMPARE_WORDS)
            and len(_money_types(route["types"])) >= 2):
        return (*_plan_compare(route), "compare")

    if (named and any(k in q for k in ("团队", "小组", "team"))
            and "项目" in q and ("最多" in q or "谁" in q)):
        return (*_plan_dept_team_project(route), "dept_team_project")

    if named and "合同" in q and "项目" in q and any(k in q for k in ("金额", "总额")):
        return (*_plan_customer_contract_project(route), "customer_contract_project")

    if named and tw:
        return (*_plan_named_walk(route), "named_walk")

    return None


# ---- 模板 1：跨类型比较（合同总额 vs 订单总额）----
def _plan_compare(route: dict):
    q = route["parsed"]["question"]
    # 按问题里的语序排列，答案读起来才和提问一致（合同 vs 订单）
    money = sorted(_money_types(route["types"]),
                   key=lambda t: q.rfind((SEMANTIC.get(t) or {}).get("label", t)))[:2]
    actions = []
    for t in money:
        actions.append({"tool": "kg_spec_query", "args": {
            "spec": {"object_type": t, "agg": "sum",
                     "measure": MONEY_FIELD, "limit": 1}}})

    def answer(ctx):
        if len(ctx["obs"]) < 2:
            return None
        rows_a = (ctx["obs"][0]["result"] or {}).get("rows") or []
        rows_b = (ctx["obs"][1]["result"] or {}).get("rows") or []
        if not rows_a or not rows_b:
            return None
        va, vb = rows_a[0].get("value"), rows_b[0].get("value")
        if va is None or vb is None:
            return None
        la = (SEMANTIC.get(money[0]) or {}).get("label", money[0])
        lb = (SEMANTIC.get(money[1]) or {}).get("label", money[1])
        if va == vb:
            concl = f"{la}总额与{lb}总额持平"
        else:
            hi, lo = (la, lb) if va > vb else (lb, la)
            concl = f"{hi}总额更高，差额 {_fmt(abs(va - vb))}"
        text = "\n".join([
            f"{la}总额：{_fmt(va)}",
            f"{lb}总额：{_fmt(vb)}",
            f"结论：{concl}。",
        ])
        return text, []

    return actions, answer


# ---- 模板 2：部门 → 人数最多团队 → 成员中项目负责人排名 ----
def _plan_dept_team_project(route: dict):
    dept = (route["parsed"].get("named") or [{}])[0].get("name")
    if not dept:
        return [], lambda ctx: None

    def _team_code(ctx):
        rows = ((ctx["obs"][0]["result"] if ctx["obs"] else {}) or {}).get("rows") or []
        if not rows:
            return None
        top = max(r.get("value", 0) for r in rows)
        # 并列时取编码最小的团队，保证离线可复现
        cand = sorted([r for r in rows if r.get("value", 0) == top],
                      key=lambda r: r.get("grp") or "")
        return cand[0].get("grp")

    def _member_ids(ctx):
        if len(ctx["obs"]) < 2:
            return None
        items = (ctx["obs"][1]["result"] or {}).get("items") or []
        ids = [i["id"] for i in items if i.get("id")]
        return ids or None

    actions = [
        {"tool": "kg_spec_query", "args": {
            "spec": {"object_type": "employee", "agg": "count", "group_by": "team_code",
                     "filters": [{"field": "department_name", "op": "like", "value": dept}],
                     "limit": 30}}},
        {"tool": "kg_search", "args": lambda ctx: (
            {"object_type": "employee", "keyword": _team_code(ctx), "limit": 100}
            if _team_code(ctx) else None)},
        {"tool": "kg_spec_query", "args": lambda ctx: (
            {"spec": {"object_type": "project", "agg": "count", "group_by": "manager_emp",
                      "filters": [{"field": "manager_emp", "op": "in",
                                   "value": _member_ids(ctx)}], "limit": 50}}
            if _member_ids(ctx) else None)},
    ]

    def answer(ctx):
        if len(ctx["obs"]) < 3:
            return None
        rows = (ctx["obs"][0]["result"] or {}).get("rows") or []
        members = (ctx["obs"][1]["result"] or {}).get("items") or []
        prows = (ctx["obs"][2]["result"] or {}).get("rows") or []
        if not rows or not members:
            return None
        top = max(r.get("value", 0) for r in rows)
        tied = sorted([r for r in rows if r.get("value", 0) == top],
                      key=lambda r: r.get("grp") or "")
        chosen = tied[0]
        team_name = chosen.get("grp_name") or chosen.get("grp")
        lines = [f"{dept}人数最多的团队：{team_name}（{chosen.get('grp')}），{top} 人"]
        if len(tied) > 1:
            others = "、".join(f"{r.get('grp_name') or r.get('grp')}（{r.get('grp')}）"
                              for r in tied[1:])
            lines[0] += f"；与 {others} 并列"

        name_map = {m["id"]: m.get("name") or m["id"] for m in members}
        if prows:
            pmax = max(r.get("value", 0) for r in prows)
            top_emps = sorted([r for r in prows if r.get("value", 0) == pmax],
                              key=lambda r: r.get("grp") or "")
            who = "、".join(f"{name_map.get(r.get('grp'), r.get('grp'))}（{pmax} 个）"
                           for r in top_emps)
            lines.append(f"该团队中负责项目最多的是：{who}")
        else:
            lines.append("该团队成员目前都没有担任项目经理（项目数为 0）。")
        evidence = [{"type": "employee", "id": m["id"], "name": m.get("name")}
                    for m in members]
        return "\n".join(lines), evidence

    return actions, answer


# ---- 模板 3：客户 → 合同金额汇总 + 对应项目 ----
def _plan_customer_contract_project(route: dict):
    named = (route["parsed"].get("named") or [])[0]
    cname, ctype = named.get("name"), named.get("type")

    actions = [
        {"tool": "kg_search", "args": {"object_type": ctype, "keyword": cname, "limit": 5}},
        {"tool": "kg_spec_query", "args": lambda ctx: (
            {"spec": {"object_type": "contract", "agg": "sum", "measure": MONEY_FIELD,
                      "filters": [{"field": "customer_name", "op": "like",
                                   "value": cname}], "limit": 1}}
            if _first_item((ctx["obs"][0]["result"] if ctx["obs"] else {})) else None)},
        {"tool": "kg_walk", "args": lambda ctx: (
            {"object_type": ctype, "object_id": _first_item(ctx["obs"][0]["result"])["id"],
             "target_type": "project", "max_hops": 2, "limit": 20}
            if _first_item((ctx["obs"][0]["result"] if ctx["obs"] else {})) else None)},
    ]

    def answer(ctx):
        if len(ctx["obs"]) < 3:
            return None
        rows = (ctx["obs"][1]["result"] or {}).get("rows") or []
        paths = (ctx["obs"][2]["result"] or {}).get("paths") or []
        if not rows:
            return None
        total = rows[0].get("value")
        lines = [f"{cname}的合同金额合计：{_fmt(total)}"]
        if paths:
            lines.append(f"按客户归属的对应项目（{len(paths)} 个）：")
            for p in paths[:10]:
                lines.append(f"  · {p.get('name') or p.get('id')}（{p.get('id')}）")
            lines.append("说明：图谱中合同与项目无直接关系，项目按客户关联。")
        else:
            lines.append("图谱中未找到该客户关联的项目。")
        evidence = [{"type": p.get("type"), "id": p.get("id"), "name": p.get("name")}
                    for p in paths]
        return "\n".join(lines), evidence

    return actions, answer


# ---- 模板 4：具名实体 → 多跳目标类型 ----
def _plan_named_walk(route: dict):
    named = (route["parsed"].get("named") or [])[0]
    start_type, start_name = named.get("type"), named.get("name")
    tw = [e for e in (route["parsed"].get("type_words") or [])
          if e["type"] != start_type]
    # type_words 的抽取顺序不保证等于语序，取"在问题里出现位置最靠后"的类型作为目标
    target = None
    if tw:
        target = max(tw, key=lambda e: route["parsed"]["question"].rfind(e["name"]))["type"]
    if not target:
        return [], lambda ctx: None

    actions = [
        {"tool": "kg_search", "args": {"object_type": start_type,
                                       "keyword": start_name, "limit": 5}},
        {"tool": "kg_walk", "args": lambda ctx: (
            {"object_type": start_type, "object_id": _first_item(ctx["obs"][0]["result"])["id"],
             "target_type": target, "max_hops": 3, "limit": 50}
            if _first_item((ctx["obs"][0]["result"] if ctx["obs"] else {})) else None)},
    ]

    def answer(ctx):
        if len(ctx["obs"]) < 2:
            return None
        res = ctx["obs"][1]["result"] or {}
        paths = res.get("paths") or []
        if not paths:
            return None
        lines = [f"从「{start_name}」出发，沿关系找到 {res.get('count', len(paths))} 个"
                 f"「{type_cn(target)}」（最多 3 跳，以下为前 {len(paths[:15])} 个）："]
        for p in paths[:15]:
            lines.append(f"  · {p.get('name') or p.get('id')}（{p.get('id')}）")
        evidence = [{"type": p.get("type"), "id": p.get("id"), "name": p.get("name")}
                    for p in paths]
        return "\n".join(lines), evidence

    return actions, answer


# ------------------------------------------------------------
# 可选：LLM 选工具（只接受 {"tool","args"}，不接受 SQL）
# ------------------------------------------------------------
def _extract_json(text: str | None) -> dict | None:
    if not text:
        return None
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        return None
    try:
        obj = json.loads(m.group(0))
    except json.JSONDecodeError:
        return None
    return obj if isinstance(obj, dict) else None


def _run_llm(role: str, question: str, route: dict, t0: float) -> dict | None:
    tools_text = json.dumps([
        {"name": t["name"], "description": t["description"],
         "inputSchema": t["inputSchema"]} for t in TOOLS
    ], ensure_ascii=False)
    trace: list[dict] = []
    states = ["PLAN"]
    obs: list[dict] = []
    seen: set[str] = set()
    timeout = float(os.environ.get("KG_AGENT_TIMEOUT") or DEFAULT_TIMEOUT)

    for _ in range(MAX_STEPS):
        if time.monotonic() - t0 > timeout:
            states.append("DECIDE")
            return _refuse(role, route, t0, "取数超时", trace, states)
        last = [{"tool": o["tool"], "args": {k: v for k, v in o["args"].items() if k != "role"},
                 "rows": _row_count(o["result"]),
                 "sample": _sample(o["result"])} for o in obs]
        messages = [
            {"role": "system", "content":
             "你是知识图谱取数编排器。只能从给定工具中选一个调用，"
             "严格输出 JSON：{\"tool\":\"工具名\",\"args\":{...}}；"
             "禁止输出 SQL、解释或多余文字。若已有数据足够回答，输出 {\"tool\":\"\",\"args\":{}}。"},
            {"role": "user", "content": json.dumps({
                "question": question, "role": role,
                "工具清单": json.loads(tools_text),
                "已执行": last}, ensure_ascii=False)},
        ]
        obj = _extract_json(_llm_chat(messages, timeout=min(8, timeout)))
        tool = (obj or {}).get("tool")
        if not tool:
            break
        args = {**((obj or {}).get("args") or {}), "role": role}
        if tool not in {t["name"] for t in TOOLS} or validate_args(tool, args):
            break
        key = json.dumps({"tool": tool, "args": args}, sort_keys=True, ensure_ascii=False)
        if key in seen:
            break
        seen.add(key)

        states.append("CALL")
        t1 = time.monotonic()
        res = call_tool(tool, args)
        ms = int((time.monotonic() - t1) * 1000)
        rows = _row_count(res)
        ok = not (isinstance(res, dict) and res.get("error"))
        rec = {"step": len(trace) + 1, "tool": tool,
               "args": {k: v for k, v in args.items() if k != "role"},
               "rows": rows, "ms": ms, "ok": ok}
        if not ok:
            rec["error"] = str(res.get("error"))[:200]
        trace.append(rec)
        states.append("OBSERVE")
        obs.append({"tool": tool, "args": args, "result": res})
        if not ok or rows == 0:
            if sum(1 for o in obs if _row_count(o["result"]) == 0) >= 2:
                break
        if len(trace) >= MAX_STEPS:
            break

    states.append("DECIDE")
    answered = _generic_answer(obs)
    if answered:
        return {
            "answer": answered, "success": True, "refused": False,
            "evidence": [], "role": role,
            "route": {"mode": "slow", "reason": route["reason"], "types": route["types"]},
            "plan": "llm", "trace": trace, "states": states,
            "steps": len(trace), "elapsed_ms": int((time.monotonic() - t0) * 1000),
        }
    return None


def _sample(res) -> list:
    if not isinstance(res, dict):
        return []
    for key in ("rows", "paths", "items"):
        rows = res.get(key) or []
        if rows:
            return rows[:5]
    return []


def _generic_answer(obs: list[dict]) -> str | None:
    """把工具返回的数据原样结构化，不加工、不补全。"""
    for o in reversed(obs):
        rows = _sample(o["result"])
        if not rows:
            continue
        lines = [f"根据工具 {o['tool']} 返回的 {len(rows)} 条结果："]
        for r in rows:
            if "value" in r:
                label = r.get("grp_name") or r.get("grp") or ""
                lines.append(f"  · {label}：{r.get('value')}" if label
                             else f"  · {r.get('value')}")
            else:
                lines.append(f"  · {r.get('name') or r.get('id')}")
        return "\n".join(lines)
    return None
