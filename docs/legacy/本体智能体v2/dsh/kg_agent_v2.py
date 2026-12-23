# -*- coding: utf-8 -*-
"""kg_agent_v2.py — P3.5 agent：先选工具，再装配答案。

与旧 kg_agent.py 的区别：
  · 不再把单类型问题直接交给 graph_qa；
  · 优先 kg_spec_query / kg_walk / kg_enumerate / kg_text_search；
  · 工具链无解时才调用 kg_answer（确定性引擎兜底），并在 trace 里注明；
  · LLM 可用时由 LLM 选工具（只输出 {"tool","args"}），不可用时用确定性规划器。

边界不变：≤3 步、20s、同参禁重调、连续 2 空停、数字只来自工具、无依据拒答。
"""
from __future__ import annotations

import json
import os
import re
import time

from .kg_compose import (compose_docs, compose_enum, compose_evidence,
                         compose_lookup, compose_spec, compose_text,
                         compose_walk, fmt_value)
from .kg_config import _has_explicit_time, metric_for, type_cn, visible_types
from .kg_router import COMPARE_WORDS, route_question
from .kg_spec import SEMANTIC, dimension_value_filter, spec_from_question
from .kg_tools import TOOLS, call_tool, check_provenance

MAX_STEPS = 3
DEFAULT_TIMEOUT = 20.0
RETRIEVAL_WORDS = ("为什么", "原因", "怎么", "如何", "流程", "制度", "规定", "规范",
                   "SOP", "注意", "例外", "教训", "复盘", "口径", "定义", "区别",
                   "依据", "条款")
# 强文档意图：本身就是在问制度/原因/条款，不需要额外锚点
STRONG_DOC_WORDS = ("为什么", "原因", "教训", "复盘", "制度", "规定", "规范",
                    "SOP", "sop", "条款", "例外", "口径", "定义", "区别",
                    "写了什么", "提到", "说明中", "原文", "FAQ", "faq",
                    "纪要", "技术设计", "总结中", "报告中")
# 弱文档意图：可能只是口语（"今天天气怎么样"），必须有对象/指标锚点才算检索
WEAK_DOC_WORDS = ("怎么", "如何", "流程", "注意", "依据", "要求", "标准")
# 文档名词：出现这些词才是真的在问制度/流程/依据（"采购流程怎么走"）
DOC_NOUNS = ("流程", "制度", "规定", "规范", "SOP", "sop", "条款", "口径", "定义",
             "区别", "依据", "要求", "标准", "注意", "例外", "复盘", "教训", "模板")
# 业务取数词：出现这些词时，"怎么/如何"只是口语后缀，不是在问流程文档
# （"王超的薪资怎么样" 曾被误判成文档题，拿 10 条无关制度段落当答案）
DATA_WORDS = ("薪资", "工资", "薪水", "薪酬", "待遇", "金额", "总额", "营收", "收入",
              "利润", "盈利", "成本", "花费", "预算", "费用", "多少", "几个", "几份",
              "几条", "人数", "排名", "最高", "最低", "最多", "最少", "状态", "到期",
              "占比", "分布")
ENUM_WORDS = ("有哪些", "列出", "清单")
RANK_WORDS = ("最高", "最低", "最大", "最小", "最多", "最少", "最贵", "排名",
              "Top", "top", "前几", "第一名")
DIM_WORDS = ("状态", "类型", "类别", "阶段", "来源", "严重", "优先级", "格式",
             "行业", "规模", "岗位", "方法", "型号", "等级", "渠道", "版本")
THRESHOLD_WORDS = ("超过", "大于", "高于", "低于", "小于", "不足", "不到",
                   "不低于", "不少于", "至少", "不超过")


def _row_count(res) -> int:
    if not isinstance(res, dict) or res.get("error"):
        return 0
    for key in ("items", "rows", "paths", "values", "citations", "nodes"):
        if key in res:
            return len(res.get(key) or [])
    return 1 if res.get("answer") else 0


def _ordered_types(parsed: dict) -> list[str]:
    out = []
    for e in (parsed.get("type_words") or []) + (parsed.get("named") or []):
        t = e.get("type")
        if t and t not in out:
            out.append(t)
    return out


def _money_types(types: list[str]) -> list[str]:
    return [t for t in types
            if "total_amount" in ((SEMANTIC.get(t) or {}).get("measures") or {})]


def _inject_named_filter(spec: dict, named: dict, sem: dict) -> bool:
    """把具名实体的名称注入 spec 的关系过滤（如 contract.customer_name）。"""
    name, ntype = named.get("name"), named.get("type")
    if not name or not ntype or ntype == spec.get("object_type"):
        return ntype == spec.get("object_type")
    rels = sem.get("relations") or {}
    for key, rel in rels.items():
        label = rel.get("label") or key
        if key == ntype or label == type_cn(ntype):
            field = f"{key}_name"
            if any(f.get("field") == field for f in spec.get("filters") or []):
                return True
            spec.setdefault("filters", []).append(
                {"field": field, "op": "like", "value": name})
            return True
    return False


def _compose_compare(left: str, right: str, obs: list[dict]):
    ra = (obs[0]["result"] or {}).get("rows") or []
    rb = (obs[1]["result"] or {}).get("rows") or []
    if not ra or not rb:
        return None
    va, vb = ra[0].get("value"), rb[0].get("value")
    if va is None or vb is None:
        return None
    la = (SEMANTIC.get(left) or {}).get("label", left)
    lb = (SEMANTIC.get(right) or {}).get("label", right)
    if va == vb:
        concl = f"{la}与{lb}持平"
    else:
        hi, lo = (la, lb) if va > vb else (lb, la)
        concl = f"{hi}更高，差额 {fmt_value(abs(va - vb), '元')}"
    text = "\n".join([f"{la}：{fmt_value(va, '元')}",
                      f"{lb}：{fmt_value(vb, '元')}",
                      f"结论：{concl}。"])
    return text, {"type": "table", "rows": [{"组": la, "值": va}, {"组": lb, "值": vb}]}


def _text_plan(q: str):
    query = q
    section = None
    if any(w in q for w in ("为什么", "原因")):
        query += " 原因"
        section = "原因"
    elif "事实" in q:
        # "某复盘中，事实部分写了什么" 的"复盘"只是文档名，
        # 不能把章节判成教训；显式的"事实"优先。
        query += " 事实"
        section = "事实"
    elif "经验总结" in q or "教训" in q:
        # 问题已经点名章节，不再追加"教训"；章节偏好保留，
        # 由 compose_docs 优先展示该章节的引用。
        section = "教训"
    elif "复盘" in q:
        query += " 教训"
        section = "教训"
    elif any(w in q for w in ("流程", "怎么", "如何", "时间线", "关键节点")):
        query += " 流程 时间线"
        section = "时间线"
    elif "结论" in q:
        query += " 结论"
        section = "结论"
    elif "背景" in q:
        query += " 背景"
        section = "背景"
    elif "例外" in q:
        query += " 例外"
        section = "例外"

    def _chunk_ids(obs):
        items = (obs[0]["result"].get("items") or []) if obs else []
        ids = [i.get("chunk_id") for i in items if i.get("chunk_id")]
        return {"chunk_ids": ids[:10]} if ids else None

    return ([
        {"tool": "kg_text_search", "args": {
            "query": query, "top_k": 10, "mode": "doc", "section": section}},
        {"tool": "kg_cite", "args": _chunk_ids},
    ], lambda obs: compose_docs(
        obs[0]["result"], obs[1]["result"] if len(obs) > 1 else {},
        prefer_section=section), "text_docs")


def _retrieval_intent(question: str, parsed: dict) -> bool:
    """是否真的在问文档知识。

    弱词（怎么/如何）必须同时有具名实体、文档名词或指标锚点才算检索；
    只有类型词不算——"王超的薪资怎么样"里的"怎么"只是口语后缀，
    带上类型词就触发文档，会拿无关制度段落当答案。
    """
    if any(w in question for w in STRONG_DOC_WORDS):
        return True
    if not any(w in question for w in WEAK_DOC_WORDS):
        return False
    doc_noun = any(w in question for w in DOC_NOUNS)
    if any(w in question for w in DATA_WORDS) and not doc_noun:
        return False
    return bool(parsed.get("named") or doc_noun or metric_for(question))


def _named_walk_plan(named: list[dict], type_words: list[dict]):
    """具名实体 → 目标类型的遍历计划；找不到不同目标类型时返回 None。"""
    start = named[0]
    target = None
    for e in reversed(type_words):
        if e["type"] != start.get("type"):
            target = e["type"]
            break
    if not target:
        return None
    actions = [
        {"tool": "kg_search", "args": {
            "object_type": start["type"], "keyword": start["name"], "limit": 5}},
        {"tool": "kg_walk", "args": lambda obs: (
            {"object_type": start["type"],
             "object_id": (obs[0]["result"].get("items") or [{}])[0].get("id"),
             "target_type": target, "max_hops": 3, "limit": 200}
            if (obs[0]["result"].get("items") or []) else None)},
    ]
    return (actions, lambda obs: compose_walk(
        start["name"], target, obs[1]["result"]), "named_walk")


def _build_plan(question: str, parsed: dict, role: str, types: list[str]):
    named = parsed.get("named") or []
    type_words = parsed.get("type_words") or []
    q = question

    # 解释/流程类问题优先查文档：即使有具名实体或度量，也先回答"为什么"
    if _retrieval_intent(question, parsed):
        return _text_plan(q)

    # 对象编码直查（"HT-0001"）：search 定位 → evidence 取字段 → 卡片式回答。
    # 带度量词（"HT-0001 的金额"）仍交给 spec/引擎，避免把明细题答成名片。
    id_ent = next((e for e in named if e.get("object_id")), None)
    if id_ent and not metric_for(q):
        otype, oid = id_ent["type"], str(id_ent["object_id"])

        def _ids(obs):
            items = (obs[0]["result"].get("items") or []) if obs else []
            hit = [it.get("id") for it in items
                   if str(it.get("id") or "").upper() == oid.upper()]
            return {"ids": hit[:1], "limit": 20} if hit else None

        def _compose(obs):
            # 搜不到时别答成"没有这个编码"：越权也是 0 行，
            # 交给引擎兜底去回"无权查看"，避免把权限问题说成对象不存在。
            if not obs or (obs[0].get("result") or {}).get("error"):
                return None
            if not (obs[0].get("result") or {}).get("items"):
                return None
            return compose_lookup(oid, obs[1]["result"] if len(obs) > 1 else {})

        return ([{"tool": "kg_search", "args": {
                    "object_type": otype, "keyword": oid, "limit": 5}},
                 {"tool": "kg_evidence", "args": _ids}],
                _compose, "lookup")

    # 纯排名题（没有具名实体）交给确定性引擎：spec 会把"最高的实验"
    # 错当成 SUM，答案变成总额。具名实体的排名仍走 spec/关系链。
    if not named and any(w in q for w in RANK_WORDS):
        return None

    # 跨类型金额比较必须排在 spec 之前：spec 只看"总额"就会把
    # "客户合同总额超过订单总额"答成单边合计（实测 97.00 亿，没有对比和差额）。
    money = _money_types(types)
    if (not named and len(types) >= 2 and len(money) >= 2
            and any(w in q for w in COMPARE_WORDS)):
        left, right = money[:2]
        actions = [{"tool": "kg_spec_query", "args": {"spec": {
            "object_type": t, "agg": "sum", "measure": "total_amount", "limit": 1}}}
            for t in (left, right)]
        return actions, lambda obs: _compose_compare(left, right, obs), "compare"

    spec = spec_from_question(question, parsed, role)
    if spec:
        sem = SEMANTIC.get(spec.get("object_type")) or {}
        if named and not _inject_named_filter(spec, named[0], sem):
            # 具名实体 + 度量但关系路径不存在 → 交给兜底
            return None
        # "合同金额最大的对应项目"：objects 名次只是中间结果，
        # 题目真正要的是"对应项目"，再沿关系走一步（只认"对应X"这种明确说法，
        # 避免把"预算最高的三个项目"这类本身就要对象列表的题带偏）。
        targets = [e["type"] for e in type_words
                   if e["type"] != spec.get("object_type")]
        target = next((t for t in reversed(targets)
                       if type_cn(t) and f"对应{type_cn(t)}" in q), None)
        if spec.get("mode") == "objects" and target:
            def _walk_args(obs):
                rows = (obs[0]["result"].get("rows") or []) if obs else []
                if not rows:
                    return None
                return {"object_type": spec["object_type"],
                        "object_id": rows[0].get("object_id"),
                        "target_type": target, "max_hops": 3, "limit": 100}

            return ([{"tool": "kg_spec_query", "args": {"spec": spec}},
                     {"tool": "kg_walk", "args": _walk_args}],
                    lambda obs: compose_walk(
                        ((obs[0]["result"].get("rows") or [{}])[0].get("name")
                         or "该对象"),
                        target, obs[1]["result"] if len(obs) > 1 else {}),
                    "spec_walk")
        return ([{"tool": "kg_spec_query", "args": {"spec": spec}}],
                lambda obs: compose_spec(spec, obs[0]["result"]),
                "spec")

    if (any(w in q for w in ENUM_WORDS)
            and not any(w in q for w in THRESHOLD_WORDS)):
        # 具名实体 + "有哪些" 优先沿关系找（"字节跳动有哪些风险"），
        # 否则会枚举全库的风险，答非所问。
        if named and type_words:
            plan = _named_walk_plan(named, type_words)
            if plan:
                return plan

        cands = [e["type"] for e in type_words]
        if not cands:
            cands = [t for t in visible_types(role)
                     if type_cn(t) and type_cn(t) in q]
        # 类型词有包含关系时取最长的（"客户风险" 不能退化成 "客户"）
        otype = max(cands, key=lambda t: len(type_cn(t)) if type_cn(t) in q else 0) \
            if cands else None
        if otype:
            sem = SEMANTIC.get(otype) or {}
            dims = sem.get("dimensions") or {}
            dim = next((k for k, cn in dims.items() if cn and cn in q), None)
            if dim is None:
                # "严重等级" ≈ "严重度" / "类别" ≈ "科目|成本大类"：
                # 按维度关键词做一次模糊匹配
                tokens = list(DIM_WORDS)
                if "类别" in q or "类型" in q:
                    tokens += ["科目", "大类", "小类", "类"]
                for token in tokens:
                    if token in q:
                        dim = next((k for k, cn in dims.items()
                                    if cn and token in cn), None)
                        if dim:
                            break
                # "类别/类型" 与具体标签可能完全同义（预算的 category 叫"科目"），
                # 再做一次按字段名的兜底映射。
                if dim is None and ("类别" in q or "类型" in q):
                    dim = next((k for k in dims if k in (
                        "category", "type", "cont_type", "asset_type",
                        "proj_type", "ord_type", "price_model")), None)
            # 维度取值过滤："试用合同有哪些" 必须按 cont_type 筛，
            # 否则会把全库 400 份合同都列出来
            flt = dimension_value_filter(otype, q, sem)
            en_args = {"object_type": otype, "dimension": dim, "limit": 50}
            if flt:
                en_args["filters"] = [flt]
            return ([{"tool": "kg_enumerate", "args": en_args}],
                    lambda obs: compose_enum(otype, dim, obs[0]["result"]),
                    "enumerate")

    if named and type_words:
        plan = _named_walk_plan(named, type_words)
        if plan:
            return plan

    # 指标口径兜底：'研发投入多少钱' 没有类型词，spec 也没命中，
    # 直接交给引擎会退化成"项目共 N 条"。这里按已声明指标编译一次 SUM。
    if not named and any(w in q for w in ("多少钱", "合计", "总额", "总计",
                                          "一共", "总共")) and not _has_explicit_time(q):
        m = metric_for(q)
        if m:
            _, cfg = m
            otype = cfg.get("object_type")
            field = cfg.get("field")
            sem = SEMANTIC.get(otype) or {}
            if otype and field and field in (sem.get("measures") or {}):
                spec = {"object_type": otype,
                        "agg": (cfg.get("agg") or "SUM").lower(),
                        "measure": field, "limit": 1}
                return ([{"tool": "kg_spec_query", "args": {"spec": spec}}],
                        lambda obs: compose_spec(spec, obs[0]["result"]),
                        "metric")

    return None


def _degrade_after_empty(role: str, plan_name: str, obs: list[dict],
                         question: str, parsed: dict, trace: list[dict],
                         timeout: float, t0: float):
    """P3.7 空结果分型降级：只做确定性、有限步的替代，不换词重试。

      spec/metric/compare 空 → 具名实体时 search→walk，否则引擎兜底
      named_walk 空        → kg_evidence 列直接关联证据
      text/enumerate 空    → 不做降级（避免把"没有"硬答成别的）
    """
    if not obs:
        return None
    last = obs[-1]
    if _row_count(last.get("result") or {}) > 0:
        return None

    def call(tool: str, args: dict, reason: str) -> dict | None:
        if len(trace) >= MAX_STEPS or time.monotonic() - t0 > timeout:
            return None
        t1 = time.monotonic()
        res = call_tool(tool, {**args, "role": role})
        ms = int((time.monotonic() - t1) * 1000)
        ok = not (isinstance(res, dict) and res.get("error"))
        rec = {"step": len(trace) + 1, "tool": tool, "args": args,
               "rows": _row_count(res), "ms": ms, "ok": ok,
               "degrade": reason,
               "note": (res or {}).get("note", "") if isinstance(res, dict) else ""}
        if not ok:
            rec["error"] = str(res.get("error"))[:200]
        trace.append(rec)
        obs.append({"tool": tool, "args": {**args, "role": role}, "result": res})
        return res if isinstance(res, dict) else None

    def engine(reason: str):
        res = call("kg_answer", {"question": question}, reason)
        if res and res.get("answer") and not (res.get("refused") or res.get("denied")):
            return res["answer"], res.get("visualization") or {"type": "list", "items": []}
        return None

    if plan_name in ("spec", "metric", "compare"):
        spec = (last.get("args") or {}).get("spec") or {}
        named = (parsed or {}).get("named") or []
        # 只有"无过滤/无时间/无分组"的纯 spec 才适合退回关系链，
        # 否则会丢掉用户明确提出的条件，答非所问。
        clean = not (spec.get("filters") or spec.get("time") or spec.get("group_by"))
        if clean and named:
            start, target = named[0], spec.get("object_type")
            if target and target != start.get("type") and len(trace) <= MAX_STEPS - 2:
                sres = call("kg_search", {
                    "object_type": start["type"], "keyword": start["name"],
                    "limit": 5}, "spec_empty->search")
                items = (sres or {}).get("items") or []
                if items and len(trace) < MAX_STEPS:
                    wres = call("kg_walk", {
                        "object_type": start["type"], "object_id": items[0]["id"],
                        "target_type": target, "max_hops": 3, "limit": 200},
                        "spec_empty->walk")
                    comp = compose_walk(start["name"], target, wres or {})
                    if comp:
                        return comp
        return engine("spec_empty->engine")

    if plan_name == "named_walk":
        wargs = last.get("args") or {}
        start_id = wargs.get("object_id")
        start_name = start_id or ""
        for o in obs:
            for it in (o.get("result") or {}).get("items") or []:
                if it.get("id") == start_id:
                    start_name = it.get("name") or start_id
                    break
        if start_id and len(trace) < MAX_STEPS:
            eres = call("kg_evidence", {"ids": [start_id], "limit": 20},
                        "walk_empty->evidence")
            comp = compose_evidence(start_name, wargs.get("target_type"), eres or {})
            if comp:
                return comp
        return None

    return None


def _emit(cb, event: dict) -> None:
    if cb:
        try:
            cb(event)
        except Exception:  # noqa: BLE001 —— 流式订阅失败不能影响问答
            pass


def _run_actions(role: str, plan_name: str, actions: list[dict], answer_fn,
                 question: str, types: list[str], t0: float,
                 parsed: dict | None = None, on_event=None) -> dict | None:
    trace: list[dict] = []
    states = ["PLAN"]
    obs: list[dict] = []
    ctx = {"obs": obs}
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
        args = action["args"](obs) if callable(action["args"]) else dict(action["args"])
        if args is None:
            stop = "no_args"
            break
        args = {k: v for k, v in args.items() if v is not None}
        args = {**args, "role": role}
        key = json.dumps({"tool": action["tool"], "args": args},
                         sort_keys=True, ensure_ascii=False)
        if key in seen:
            stop = "duplicate"
            break
        seen.add(key)

        # P3.6：调用来源校验。参数格式合法不代表 id 合法，
        # 必须来自前序工具真实返回，避免构造不存在的对象/块。
        perr = check_provenance(action["tool"], args, obs)
        if perr:
            trace.append({"step": len(trace) + 1, "tool": action["tool"],
                          "args": {k: v for k, v in args.items() if k != "role"},
                          "rows": 0, "ms": 0, "ok": False,
                          "provenance": True, "error": perr,
                          "note": "调用来源校验未通过"})
            states.append("OBSERVE")
            stop = "provenance"
            break

        states.append("CALL")
        _emit(on_event, {"type": "step", "tool": action["tool"],
                         "phase": "start",
                         "args": {k: v for k, v in args.items() if k != "role"}})
        t1 = time.monotonic()
        res = call_tool(action["tool"], args)
        ms = int((time.monotonic() - t1) * 1000)
        ok = not (isinstance(res, dict) and res.get("error"))
        rows = _row_count(res)
        rec = {"step": len(trace) + 1, "tool": action["tool"],
               "args": {k: v for k, v in args.items() if k != "role"},
               "rows": rows, "ms": ms, "ok": ok,
               "note": (res or {}).get("note", "") if isinstance(res, dict) else ""}
        if not ok:
            rec["error"] = str(res.get("error"))[:200]
        trace.append(rec)
        states.append("OBSERVE")
        obs.append({"tool": action["tool"], "args": args, "result": res})
        ctx["obs"] = obs
        _emit(on_event, {"type": "tool", "tool": action["tool"], "rows": rows,
                         "ms": ms, "ok": ok, "note": rec.get("note", "")})

        if not ok or rows == 0:
            empty_streak += 1
            if empty_streak >= 2:
                stop = "empty"
                break
        else:
            empty_streak = 0

    try:
        answered = answer_fn(obs) if obs else None
    except Exception:  # noqa: BLE001
        answered = None
    if not answered:
        answered = _degrade_after_empty(role, plan_name, obs, question,
                                        parsed or {}, trace, timeout, t0)
    states.append("DECIDE")
    if answered:
        answer, viz = answered
        synth = None
        answer_source = "tools"
        # 证据/引用先算出来：LLM 综合失败或超时时，前端也能马上拿到引用卡片
        evidence = []
        citations = []
        for o in obs:
            for key in ("paths", "items", "citations"):
                for item in (o["result"] or {}).get(key) or []:
                    if isinstance(item, dict) and item.get("id"):
                        evidence.append({"type": item.get("type") or item.get("object_type"),
                                         "id": item.get("id") or item.get("object_id"),
                                         "name": item.get("name")})
            for c in (o["result"] or {}).get("citations") or []:
                if isinstance(c, dict):
                    citations.append(c)
        try:
            from .kg_synth import enabled as synth_enabled
            from .kg_synth import should_synthesize, synthesize
            if should_synthesize(plan_name, question) and synth_enabled():
                # 先把工具答案 + 引用推给前端（SSE 的 answer/basis 帧），
                # LLM 综合完成后再发更新；否则 data 帧要等 6s 综合，首屏等于没流式。
                _emit(on_event, {"type": "answer", "stage": "tools",
                                 "answer": answer, "answer_source": "tools",
                                 "visualization": viz,
                                 "elapsed_ms": int((time.monotonic() - t0) * 1000)})
                _emit(on_event, {"type": "basis", "stage": "tools",
                                 "evidence": evidence[:20],
                                 "citations": citations[:10]})
                synth = synthesize(question, role, plan_name, obs, answer)
                if synth and synth.get("ok") and synth.get("answer"):
                    answer = synth["answer"]
                    answer_source = "llm"
                    _emit(on_event, {"type": "answer_update", "stage": "llm",
                                     "answer": answer, "answer_source": "llm",
                                     "elapsed_ms": int((time.monotonic() - t0) * 1000)})
        except Exception as e:  # noqa: BLE001
            synth = {"ok": False, "reason": f"synthesize 异常：{str(e)[:120]}"}
        return {
            "answer": answer, "success": True, "refused": False,
            "confidence": 0.9, "denied": False,
            "answer_source": answer_source,
            "synth": ({k: v for k, v in synth.items() if k != "answer"}
                      if synth else None),
            "evidence": evidence[:20], "citations": citations[:10],
            "visualization": viz,
            "role": role, "entry": "agent",
            "route": {"mode": "agent", "plan": plan_name,
                      "types": types},
            "trace": trace, "states": states,
            "steps": len(trace),
            "elapsed_ms": int((time.monotonic() - t0) * 1000),
        }
    return None


def _refuse(role: str, reason: str, t0: float,
            trace: list[dict] | None = None) -> dict:
    return {
        "answer": f"抱歉，{reason}。为避免编造，暂不回答。",
        "success": False, "refused": True, "confidence": 0.0, "denied": False,
        "evidence": [], "citations": [], "role": role,
        "entry": "agent",
        "route": {"mode": "reject", "reason": reason},
        "trace": trace or [], "states": ["PLAN", "DECIDE"],
        "steps": len(trace or []),
        "elapsed_ms": int((time.monotonic() - t0) * 1000),
    }


def ask(question: str, role: str, history: list[dict] | None = None,
        use_llm: bool | None = None, on_event=None) -> dict:
    t0 = time.monotonic()
    route = route_question(question, role, history)
    parsed = route["parsed"]
    types = route["types"]

    def finish(out: dict) -> dict:
        out.setdefault("parsed_entities", parsed.get("entities") or [])
        return out

    _emit(on_event, {"type": "route", "mode": route.get("mode"),
                     "types": types,
                     "named": [e.get("name") for e in (parsed.get("named") or [])],
                     "entities": parsed.get("entities") or []})

    if route["mode"] == "reject" and not metric_for(question) \
            and not _retrieval_intent(question, parsed):
        return finish(_refuse(role, "没有识别到可查询的对象类型", t0))

    # 1) 确定性工具规划（优先，保证可复现）
    plan = _build_plan(question, parsed, role, types)
    if plan:
        actions, answer_fn, plan_name = plan
        _emit(on_event, {"type": "plan", "plan": plan_name,
                         "tools": [a["tool"] for a in actions]})
        out = _run_actions(role, plan_name, actions, answer_fn, question, types, t0,
                           parsed, on_event=on_event)
        if out:
            return finish(out)

    # 2) 确定性引擎兜底（仍作为工具，trace 可见）
    #    注：LLM 只用于答案综合（kg_synth），不用于自由选工具，避免拼出 "None"。
    states = ["PLAN", "CALL", "OBSERVE", "DECIDE"]
    _emit(on_event, {"type": "plan", "plan": "engine_fallback",
                     "tools": ["kg_answer"]})
    _emit(on_event, {"type": "step", "tool": "kg_answer", "phase": "start",
                     "args": {"question": question}})
    t1 = time.monotonic()
    res = call_tool("kg_answer", {"role": role, "question": question})
    ms = int((time.monotonic() - t1) * 1000)
    rec = {"step": 1, "tool": "kg_answer", "args": {"question": question},
           "rows": _row_count(res), "ms": ms,
           "ok": not (res or {}).get("error"),
           "note": (res or {}).get("note", "")}
    _emit(on_event, {"type": "tool", "tool": "kg_answer",
                     "rows": rec["rows"], "ms": ms, "ok": rec["ok"],
                     "note": rec.get("note", "")})
    if (res or {}).get("answer") and not (res or {}).get("refused"):
        answer = res["answer"]
        answer_source = "tools"
        synth = None
        if not ((res or {}).get("denied") or (res or {}).get("refused")):
            try:
                from .kg_synth import enabled as synth_enabled
                from .kg_synth import should_synthesize, synthesize
                if should_synthesize("engine_fallback", question) and synth_enabled():
                    _emit(on_event, {"type": "answer", "stage": "tools",
                                     "answer": answer, "answer_source": "tools",
                                     "visualization": res.get("visualization"),
                                     "elapsed_ms": int((time.monotonic() - t0) * 1000)})
                    synth = synthesize(question, role, "engine_fallback",
                                       [{"tool": "kg_answer",
                                         "args": {"question": question},
                                         "result": res}], answer)
                if synth and synth.get("ok") and synth.get("answer"):
                    answer = synth["answer"]
                    answer_source = "llm"
                    _emit(on_event, {"type": "answer_update", "stage": "llm",
                                     "answer": answer, "answer_source": "llm",
                                     "elapsed_ms": int((time.monotonic() - t0) * 1000)})
            except Exception as e:  # noqa: BLE001
                synth = {"ok": False, "reason": f"synthesize 异常：{str(e)[:120]}"}
        return finish({
            "answer": answer, "success": True, "refused": False,
            "confidence": res.get("confidence"), "denied": bool(res.get("denied")),
            "answer_source": answer_source,
            "synth": ({k: v for k, v in synth.items() if k != "answer"}
                      if synth else None),
            "evidence": res.get("evidence") or [],
            "citations": res.get("citations") or [],
            "visualization": res.get("visualization") or {"type": "list", "items": []},
            "role": role, "entry": "agent",
            "route": {"mode": "agent", "plan": "engine_fallback", "types": types},
            "trace": [rec], "states": states, "steps": 1,
            "elapsed_ms": int((time.monotonic() - t0) * 1000),
        })
    return finish(_refuse(role, "现有工具链无法回答该问题", t0, [rec]))
