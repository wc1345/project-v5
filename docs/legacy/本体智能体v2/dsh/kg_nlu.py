# -*- coding: utf-8 -*-
"""问题解析层：时间表达式、实体抽取、意图分类、多轮上下文。

从 main.py 拆出（单文件 3200 行已到维护极限）。
"""
from __future__ import annotations

import contextvars
import json
import os
import re
import sqlite3
import time
import urllib.request
from collections import defaultdict
from datetime import date, datetime
from pathlib import Path
from typing import Any
from .kg_config import DISPLAY_RULES, ROLE_CONFIG, display_name
from .kg_store import get_db


# 时间表达 → 结构化
def parse_time(expr: str) -> dict:
    if not expr: return {"year": 2026}  # 默认今年
    expr = expr.lower()
    result = {}
    has_year = False
    if "2025" in expr or "去年" in expr:
        result["year"] = 2025; has_year = True
    elif "2026" in expr or "今年" in expr or "现在" in expr or "当前" in expr:
        result["year"] = 2026; has_year = True
    # 显式没提年份 → 默认 2026（"Q3利润"默认今年Q3）
    if not has_year and not any(w in expr for w in ["所有","全部","全部时间"]):
        result["year"] = 2026
    if "q1" in expr or "一季度" in expr or "第一季度" in expr or "1-3月" in expr: result["quarter"] = "Q1"
    elif "q2" in expr or "二季度" in expr or "第二季度" in expr or "4-6月" in expr: result["quarter"] = "Q2"
    elif "q3" in expr or "三季度" in expr or "第三季度" in expr or "7-9月" in expr: result["quarter"] = "Q3"
    elif "q4" in expr or "四季度" in expr or "第四季度" in expr or "10-12月" in expr: result["quarter"] = "Q4"
    # 单月过滤：此前只解析季度，导致"本月新增线索""2026年9月新增"都按全年算
    if not result.get("quarter"):
        mm = re.search(r"(?<!\d)(\d{1,2})\s*月", expr)
        if mm and 1 <= int(mm.group(1)) <= 12:
            result["month"] = int(mm.group(1))
        elif any(w in expr for w in ("本月", "这个月", "当月")):
            result["month"] = datetime.now().month
    return result


# 实体词 → 对象类型映射
def _load_name_tables() -> dict[str, list[str]]:
    """
    启动时建实体别名索引。
    注意：中文名只在 customer/employee 的 properties.$.name 里，
    其余主数据类（model/product/department/project/incident…）的人类可读名在 name 列，
    所以统一走 display_name() 取名，而不是只读 $.name（旧实现的致命缺陷）。
    """
    cache: dict[str, list[str]] = {}
    targets = ["customer", "employee", "model", "model_version", "product", "product_line",
               "department", "team", "project", "incident", "dataset", "bug", "asset",
               "skill", "doc", "contract", "gpu_pool", "competition_intel", "supplier"]
    con = get_db()
    try:
        for otype in targets:
            rows = con.execute(
                "SELECT object_id, name, properties FROM object_instance "
                "WHERE object_type=? LIMIT 4000", (otype,)
            ).fetchall()
            names: list[str] = []
            for r in rows:
                props = json.loads(r["properties"] or "{}")
                n = display_name(otype, r["object_id"], r["name"], props)
                if n and len(n) >= 2 and n != r["object_id"]:
                    names.append(n)
                # 合同标题、版本摘要里也常被用户直接说起
            if names:
                cache[otype] = names
    finally:
        con.close()
    return cache

# 缓存（懒加载：display_name 依赖第 9 节的 DISPLAY_RULES，不能在模块导入期就调用）
_NAME_TABLES: dict[str, list[str]] = {}


def _name_tables() -> dict[str, list[str]]:
    global _NAME_TABLES
    if not _NAME_TABLES:
        _NAME_TABLES = _load_name_tables()
    return _NAME_TABLES


# 对象编码：HT-0001 / CUST-003 / DOC-FINANCE-0004 这类"字母-数字"编号
_ID_RE = re.compile(r"(?<![A-Za-z0-9])([A-Za-z]{2,12}-\d{2,6})(?![A-Za-z0-9])")


def _object_type_of_id(oid: str) -> str | None:
    """按对象编码反查类型；查不到返回 None（不猜编码含义）。"""
    con = get_db()
    try:
        row = con.execute(
            "SELECT object_type FROM object_instance WHERE object_id=?",
            (oid,)).fetchone()
        return row[0] if row else None
    finally:
        con.close()


def extract_entities(question: str) -> list[dict]:
    """从问题里提取实体：真实名字表（最长优先、命中即消费） + 类型词"""
    entities: list[dict] = []
    q = question.lower()
    mask = q

    # 1. 真实名字表：长名优先，命中后从待匹配文本里抹掉，
    #    避免 "DeepMind Pro" 抢在 "DeepMind Pro V2" 前面（或反过来）
    pairs = sorted(
        ((n, t) for t, names in _name_tables().items() for n in names),
        key=lambda x: -len(x[0]),
    )
    for name, etype in pairs:
        nl = name.lower()
        if len(nl) < 2:
            continue
        if nl.isascii():
            # 纯英文名必须按词边界匹配："DeepMind Pro V2" 不能吃掉
            # "DeepMind Pro v2.0" 里的 "DeepMind Pro v2"，否则会认错模型
            m = re.search(r"(?<![a-z0-9])" + re.escape(nl) + r"(?![a-z0-9.])", mask)
            if not m:
                continue
            start, end = m.span()
        else:
            idx = mask.find(nl)
            if idx < 0:
                continue
            start, end = idx, idx + len(nl)
        entities.append({"type": etype, "name": name, "kind": "named"})
        mask = mask[:start] + "\u3000" * (end - start) + mask[end:]

    # 1.5 对象编码直查：用户直接贴 HT-0001 / CUST-003 时按 ID 反查类型，
    #     否则会被当成"没有识别到对象类型"而拒答。
    for m in _ID_RE.finditer(question):
        oid = m.group(1).upper()
        if any(e.get("object_id") == oid for e in entities):
            continue
        otype = _object_type_of_id(oid)
        if otype:
            entities.append({"type": otype, "name": oid, "kind": "named",
                             "object_id": oid})

    # 2. 硬编码的类型词 → 对象类型
    type_keywords = {
        "commission": "commission", "佣金": "commission",
        "attendance": "attendance_monthly", "考勤": "attendance_monthly",
        "purchase": "purchase_req", "采购": "purchase_req", "采购申请": "purchase_req",
        "training": "training_record", "培训": "training_record", "培训记录": "training_record",
        "meeting": "meeting", "会议": "meeting",
        "opportunity": "opportunity", "机会": "opportunity",
        "lead": "lead", "线索": "lead",
        "proposal": "proposal", "报价": "proposal", "报价单": "proposal",
        "receipt": "receipt", "回款": "receipt",
        "invoice": "invoice", "发票": "invoice",
        "refund": "refund", "退款": "refund",
        "asset": "asset", "资产": "asset",
        "salary": "salary_record", "薪资": "salary_record", "工资": "salary_record",
        "gpu": "gpu_pool", "gpu资源": "gpu_pool",
        "gpu 使用记录": "gpu_usage", "gpu使用记录": "gpu_usage",
        "gpu 使用": "gpu_usage", "gpu使用": "gpu_usage", "使用记录": "gpu_usage",
        # "GPU型号的成本"问的是使用记录按型号分（成本在 cost_amount 上），
        # 不是资源池；比裸 "gpu" 长，优先命中
        "gpu型号": "gpu_usage", "gpu 型号": "gpu_usage", "显卡型号": "gpu_usage",
        "incident": "incident", "事故": "incident", "故障": "incident",
        "运维事件": "incident",
        "sla": "sla_record",
        "experiment": "experiment", "实验": "experiment",
        "dataset": "dataset", "数据集": "dataset",
        "annotation": "annotation_task", "标注": "annotation_task",
        "milestone": "milestone", "里程碑": "milestone",
        "deploy": "deploy_record", "部署": "deploy_record",
        "change": "change_order", "变更": "change_order",
        "test": "test_case", "测试用例": "test_case",
        "loadtest": "loadtest_report", "压测": "loadtest_report",
        "opportunity": "opportunity", "商机": "opportunity",
        "supplier": "supplier", "供应商": "supplier",
        "payment": "payment", "付款": "payment",
        "budget": "budget", "预算": "budget",
        "cost": "cost_record", "成本": "cost_record", "花费": "cost_record",
        "order": "order", "订单": "order",
        "contract": "contract", "合同": "contract",
        "customer": "customer", "客户": "customer",
        "project": "project", "项目": "project",
        "product": "product", "产品": "product", "产品线": "product_line",
        "model": "model", "模型": "model",
        "bug": "bug", "缺陷": "bug",
        "task": "task", "任务": "task",
        "team": "team", "小组": "team",
        "department": "department", "部门": "department",
        "employee": "employee", "员工": "employee",
        "skill": "skill", "技能": "skill",
        "risk": "customer_risk", "风险": "customer_risk",
        "churn": "customer_risk", "流失": "customer_risk",
        "faqs": "faqs", "faq": "faqs",
        "doc": "doc", "文档": "doc", "白皮书": "doc",
        "vendor": "supplier",
        "repo": "git_repo", "代码仓库": "git_repo",
        "commit": "git_commit", "提交": "git_commit",
        "pr": "git_pr", "pull request": "git_pr", "合并请求": "git_pr",
        # P1 补：原先无人可见的 6 个类型，补上说法
        "员工技能": "employee_skill", "技能矩阵": "employee_skill",
        "迭代": "sprint", "sprint": "sprint",
        "云账单": "cloud_bill", "云成本": "cloud_bill", "cloud": "cloud_bill",
        "里程碑": "milestone", "目标日期": "milestone",
        "竞品情报": "competition_intel", "竞品": "competition_intel",
        "竞争情报": "competition_intel",
        # 补表后新增的两类
        "代码评审": "code_review", "评审结果": "code_review",
        "文档版本": "doc_commit", "版本提交": "doc_commit",
        # "法务部有谁""研发中心有哪些人" —— 没有"员工"二字，但问的是人
        # 只加这三个：'人员'/'成员' 会把"人员流动情况""员工最多的部门"带偏
        "有谁": "employee", "哪些人": "employee", "谁在": "employee",
        "什么人": "employee", "有几个人": "employee",
        # "佣金"原先没有类型词映射，导致 spec 无法接管（答成全部状态 739 条）
        "佣金": "commission", "提成": "commission",
    }
    # 长词优先："员工技能" 必须先于 "技能" 命中，否则会落到 skill
    for kw, etype in sorted(type_keywords.items(), key=lambda x: -len(x[0])):
        # 纯 ASCII 关键词（pr/gpu/sla/bug…）必须按词边界匹配，
        # 否则 "DeepMind Pro" 里的 "pr" 会误命中 git_pr（曾导致 conf=0.95 的错答案）
        if kw.isascii():
            m = re.search(r"(?<![a-z0-9])" + re.escape(kw) + r"(?![a-z0-9])", mask)
            if not m:
                continue
            start, end = m.span()
        else:
            idx = mask.find(kw)
            if idx < 0:
                continue
            start, end = idx, idx + len(kw)
        if not any(e["type"] == etype for e in entities):
            entities.append({"type": etype, "name": kw, "kind": "type_word",
                             "pos": start})
        # 命中即消费：否则 "产品线" 之后 "产品" 还会再命中一次，
        # 让"月度营收按产品线"错误落到 product 表
        mask = mask[:start] + "\u3000" * (end - start) + mask[end:]

    # 类型词按在问题里出现的先后排序：agent 取“最后一个类型词”当目标类型
    # （"研发中心的员工参与过哪些项目" → 项目）。字典长度顺序会把它排成员工，
    # 导致答案停在中间跳；具名实体保持原有“长名优先”顺序。
    _type_words = sorted((e for e in entities if e.get("kind") == "type_word"),
                         key=lambda e: e.get("pos", 0))
    entities = _type_words + [e for e in entities if e.get("kind") != "type_word"]

    # 3. 版本号（v2.0 / V1.5）→ model_version 具名实体
    #    "大模型 v2.0 用了什么数据集" 这类问题靠它才能落到具体版本
    if not any(e["type"] == "model_version" for e in entities):
        m = re.search(r"(?<![a-z0-9])v(\d+(?:\.\d+)?)(?![a-z0-9])", q)
        if m:
            entities.append({"type": "model_version", "name": "v" + m.group(1),
                             "kind": "named", "version": "v" + m.group(1)})

    return entities


def classify_intent(question: str) -> str:
    """意图分类（规则法，够快够准，覆盖更多说法）"""
    q = question.lower()

    # 显式排名（Top N / 排名 / 前N）→ ranking
    if any(w in q for w in ["top", "排行", "排名", "榜单", "前5", "前10", "前 5", "前 10"]) \
            or re.search(r"前\s*\d+", q):
        return "ranking"

    # 列表 / 明细 / 盘点 / 漏斗 / 最近 —— 优先于"最高"这类模糊最高级
    #   "客户风险最高的有哪些" 是列举，不该被"最高"抢成营收排名
    if any(w in q for w in ["有哪些", "哪些", "列表", "列出", "清单", "盘点",
                            "漏斗", "明细", "最近", "最新"]):
        return "list"

    # 模糊最高级 → ranking
    if any(w in q for w in ["最多", "最少", "最好", "最高", "最大", "最低", "最差"]):
        return "ranking"

    # 路径/关系
    if any(w in q for w in ["关系","关联","怎么连","什么链","路径","上下游"]): return "path"

    # 对比
    if ("对比" in q) or ("vs" in q) or (("和" in q or "与" in q) and ("哪个" in q or "更好" in q or "更高" in q)): return "compare"

    # 员工人数 / 各部门 —— 但"部门按状态分别有多少"问的是分组，不是人数
    _by_dim = re.search(r"按\s*(\S{1,6}?)\s*(分别|统计|分布|多少|有)", q)
    if (any(w in q for w in ["多少人","人数","几个人","员工数","多少个员工"]) or
            ("部门" in q and ("人数" in q or "有多少" in q))) and not _by_dim:
        return "aggregate_count_emp"

    # Bug 数量 / Bug 分布
    if any(w in q for w in ["bug数","bug 总数","缺陷数量","bug多少","bug总数"]) or \
       ("bug" in q and any(w in q for w in ["分布","按","严重","状态","数量","多少"])):
        return "aggregate_count_bug"

    # 聚合 — 金融
    has_time = any(w in q for w in ["q1","q2","q3","q4","今年","去年","季度","月份","月","年","上半年","下半年"])
    has_finance = any(w in q for w in ["利润","盈利","净利","毛利","营收","收入","赚","多少钱","cost","花费","费用","预算"])
    if has_finance:
        return "aggregate_finance"

    # 聚合 — 时间序列
    if has_time:
        # 试试看有没有具体指标
        if has_finance: return "aggregate_finance"
        if "多少" in q or "总计" in q or "合计" in q: return "aggregate"
        return "aggregate_time"

    # 聚合 — 通用
    if any(w in q for w in ["多少","总计","合计","总额","总量","体积","规模","总和",
                            "平均","总数","总共有","加起来","统计"]):
        return "aggregate"

    # 列表/详情
    if any(w in q for w in ["有哪些","列表","全部","所有","都是什么"]): return "list"

    # 趋势
    if any(w in q for w in ["趋势","变化","增长","下降","对比去年","对比上季度","走势"]): return "trend"

    # 默认 lookup
    return "lookup"


def parse_question(question: str, role: str, chat_history: list[dict] = None) -> dict:
    """完整的问题解析：意图 + 实体 + 时间 + 上下文继承 + 代词消解"""
    intent = classify_intent(question)
    entities = extract_entities(question)
    time_filter = parse_time(question)

    # 上下文继承：从上轮对话提取时间/实体
    inherited = {}
    if chat_history and len(chat_history) >= 2:
        last_user = next((m for m in reversed(chat_history) if m.get("role") == "user"), None)
        if last_user:
            inherited_time = parse_time(last_user.get("content", ""))
            if not time_filter:
                time_filter = inherited_time

    # ---- 代词消解（P1）：它 / 这个模型 / 该客户 / 他们 → 上一轮提到的具名实体 ----
    # 只在"本轮没抽到任何具名实体"且"出现代词"时才继承，避免把无关上下文硬塞进来。
    PRONOUNS = ("它", "他", "她", "他们", "这个模型", "那个模型", "该模型",
                "这个客户", "这家客户", "该客户", "这家公司", "该公司",
                "这个产品", "该产品", "这个项目", "该实验", "上述")
    if chat_history and not any(e.get("kind") == "named" for e in entities):
        if any(p in question for p in PRONOUNS):
            prev_ents: list[dict] = []
            for m in reversed(chat_history):
                if m.get("entities"):
                    prev_ents = m["entities"]
                    break
            for e in prev_ents:
                # 只和"具名实体"去重：类型词（"客户"）已经占了 customer 这个类型，
                # 若按类型比对会把继承来的"字节跳动"挡掉，代词就永远解析不了。
                if e.get("kind") == "named" and not any(
                        x.get("kind") == "named" and x["type"] == e["type"] for x in entities):
                    entities.insert(0, {**e, "inherited_from": "prev_turn"})
                    inherited.setdefault("entities", []).append(e)
            if entities:
                inherited["pronoun_resolved"] = True

    # 代词没有指代对象（没上文 / 上文没实体）→ 记下来，让问答层反问，而不是瞎列一堆
    pronoun_unresolved = bool(
        any(p in question for p in PRONOUNS)
        and not any(e.get("kind") == "named" for e in entities))

    # "销售佣金 / 采购申请 / 培训记录 / 考勤统计" 只有类型词没有具名实体 → 按类型列举；
    # "DeepMind Pro / 字节跳动 / 田超" 是具名实体 → 保持 lookup 精确查找。
    # 例外：问"什么时候到期"是事实性查询，保持 lookup，交给到期策略处理。
    named = [e for e in entities if e.get("kind") == "named"]
    type_words = [e for e in entities if e.get("kind") == "type_word"]
    if intent == "lookup" and not named and type_words:
        if not any(w in question for w in ("到期", "过期", "expiry", "expire")):
            intent = "list"
    # "关联/关系" 是关系型问法，但只有类型词、没有具名实体时，其实是在问某个类型的清单
    if intent == "path" and not named and type_words:
        intent = "list"
    # aggregate 但问的是"多少个" → 保持 aggregate（graph_qa 策略 8 处理）
    # aggregate_time / aggregate_finance 纠正
    if intent == "aggregate_time" and ("金额" in question or "总" in question or "合同" in question):
        intent = "aggregate_finance"

    return {
        "intent": intent,
        "entities": entities,
        "named": named,
        "type_words": type_words,
        "type_hint": type_words[0]["type"] if type_words else None,
        "pronoun_unresolved": pronoun_unresolved,
        "time_filter": time_filter,
        "role": role,
        "inherited": inherited,
        "question": question,
    }
